"""Where the wall gets its news. Each source runs on its own clock and leaves its last answer in
`State`; if one is down, the others go on and the page says which one it is."""
import asyncio
import datetime
import json
import os
import re
import sqlite3
import time

import aiohttp

from . import alerts, forecast, legs, planes, sports
from .airport import Airport
from .cards import cards
from .geo import bearing, flown, miles, on_the_way
from .logos import AIRLINES
from .over import over
from .stories import Stories
from .times import is_off, parse

ADSB = "https://opendata.adsb.fi/api"   # one request a second, personal use, wants to be named (the page does). adsb.lol allows only 500 a day
ROUTES = "https://api.adsbdb.com/v0"
LEGS = "https://vrs-standing-data.adsb.lol/routes"


class State:
    def __init__(self):
        self.planes = []        # overhead, nearest first
        self.on = {}            # what is playing: app -> list
        self.rows = {}          # arrivals at home: app -> list
        self.people = []        # followed flights
        self.airport = {}       # its board: "in" and "out"
        self.weather = {}
        self.watches = []       # watches and warnings in force here, as the National Weather Service last said, and when
        self.watches_at = 0
        self.forecast = []      # the next three days here, as the National Weather Service last said, and when
        self.forecast_at = 0
        self.colors = {}        # a team's school colour by its number at ESPN, "rrggbb" (or "" when it has none): kept in colors.json, because it never changes
        self.sports = {}        # the games of each followed team, as ESPN last said (a team's id from sports.FOLLOW -> {"games": [...], "at": when})
        self.tv = False         # the living room TV is playing
        self.health = {}        # source -> {ok, at, note}
        self.alerts = []        # news: (scene, data, seconds, at), newest last
        self.titles = {}        # ("tv", tvdb id) / ("movie", tmdb id) / ("name", title) -> logo key

    def alert(self, scene, data, seconds=10):
        """News, to be shown right away. The door comes first; of planes and new arrivals one at a time is enough."""
        if scene in ("new_plane", "arrived") and any(a[0] == scene for a in self.alerts):
            return
        self.alerts.insert(0 if scene == "doorbell" else len(self.alerts), (scene, data, seconds, time.time()))

    @property
    def sessions(self):
        return [s for app in ("plex", "stories") for s in self.on.get(app, [])]

    @property
    def cards(self):
        """Arrivals at home."""
        return cards([r for app in self.rows.values() for r in app])


class Store:
    """Routes we already looked up, and a log of every plane that came over."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            create table if not exists routes(callsign text primary key, at real, body text);
            create table if not exists seen(hex text, day text, first real, last real, callsign text, reg text, type text, miles real, primary key(hex, day));
            create index if not exists seen_type on seen(type);""")

    def route(self, callsign):
        """(known, route or None)"""
        row = self.db.execute("select at, body from routes where callsign=?", (callsign,)).fetchone()
        if not row or time.time() - row[0] > (3 * 86400 if row[1] else 21600):
            return False, None
        return True, json.loads(row[1]) if row[1] else None

    def keep_route(self, callsign, route):
        self.db.execute("replace into routes values(?,?,?)", (callsign, time.time(), json.dumps(route) if route else None))
        self.db.commit()

    def saw(self, p):
        """Log it. True when this type of plane never came over before (once the log is a month old)."""
        now, day = time.time(), datetime.date.today().isoformat()
        first = self.db.execute("select min(first) from seen").fetchone()[0]
        new_type = bool(p["type"]) and not self.db.execute("select 1 from seen where type=? limit 1", (p["type"],)).fetchone()
        self.db.execute("""insert into seen values(?,?,?,?,?,?,?,?) on conflict(hex, day) do update set last=excluded.last,
                           callsign=coalesce(excluded.callsign, callsign), miles=min(miles, excluded.miles)""",
                        (p["hex"], day, now, now, p.get("callsign"), p.get("reg"), p["type"], p["miles"]))
        self.db.commit()
        return new_type and first is not None and now - first > 30 * 86400

    def counts(self):
        day = datetime.date.today().isoformat()
        return {"today": self.db.execute("select count(*) from seen where day=?", (day,)).fetchone()[0],
                "ever": self.db.execute("select count(distinct hex) from seen").fetchone()[0],
                "types": self.db.execute("select count(distinct type) from seen where type is not null").fetchone()[0]}


def airport(a):
    return {"code": a.get("iata_code") or a.get("icao_code"), "city": a.get("municipality") or a.get("name"), "lat": a["latitude"], "lon": a["longitude"]}


class Sources:
    def __init__(self, cfg, settings, state, store, logos, data):
        self.cfg, self.settings, self.state, self.store, self.logos, self.data = cfg, settings, state, store, logos, data
        self.playing = None      # session keys at the last look; None = first look, nothing is news yet
        self.rang = None
        self.told = {}           # what we already made an alert for
        self.over = None         # planes over the house at the last look
        self.scored = False      # the first look at ESPN is done: a game that is on from then on is news, but one that was on at the start isn't
        self.warned = None       # watches and warnings at the last look; None = first look, nothing is news yet
        self.here = {}           # app -> what had arrived at the last look
        self.library = []
        self.radar_line, self.radar_last = asyncio.Lock(), 0
        self.legs_cache = {}        # (flight number, day) -> (when asked, legs)
        self.over_cache = {}        # flight number -> (when asked, what it was over)
        self.live_cache = {}        # id of a followed flight -> what FlightAware said last, and when
        self.stories = Stories(self)
        self.airport = Airport(self)
        state.weather = self.read("weather.json", {})
        state.colors = self.read("colors.json", {})

    def read(self, name, empty):
        try:
            with open(os.path.join(self.data, name)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return empty

    async def start(self):
        self.http = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers={"User-Agent": "led-wall/1.0"})
        self.jobs = [("planes", self.sky, 12), ("plex", self.plex, 5), ("titles", self.title_logos, 3600), ("board", self.arrivals, 60),
                ("home", self.house, 3), ("weather", self.sky_report, 300), ("watches", self.watches, 120), ("forecast", self.three_days, 1800), ("scores", self.scores, sports.BUSY), ("people", self.people, 45), ("stories", self.stories.playing, 8), ("books", self.stories.arrivals, 60),
                     ("radar", self.airport.radar, 15), ("timetable", self.airport.timetable, 60)]
        return [asyncio.create_task(self.keep_doing(*j)) for j in self.jobs]

    async def again(self, *names):
        """Don't wait for their turn."""
        for name, job, _ in self.jobs:
            if name in names:
                await self.do(name, job)

    def off(self, name):
        """The app this job asks isn't in config.json."""
        need = {"plex": ("tautulli",), "titles": ("sonarr", "radarr"), "board": ("sonarr", "radarr"), "home": ("ha",), "weather": ("ha",)}.get(name)
        return bool(need) and not any(self.cfg.get(k) for k in need)

    async def do(self, name, job):
        """Whether it went well."""
        if self.off(name):
            self.state.health[name] = {"ok": True, "off": True, "note": "not in config.json", "at": time.time()}
            return True
        try:
            self.state.health[name] = {"ok": True, "note": await job() or "", "at": time.time()}
            return True
        except Exception as e:
            # the kind of error only: messages can hold addresses with keys in them
            self.state.health[name] = {"ok": False, "at": time.time(), "note": f"HTTP {e.status}" if isinstance(e, aiohttp.ClientResponseError) else type(e).__name__}
            return False

    async def keep_doing(self, name, job, every):
        failed = 0
        while True:
            if is_off(self.settings):
                self.rest()
                failed = 0
                await asyncio.sleep(2)
                continue
            if await self.do(name, job):
                failed = 0
            else:
                failed += 1
                if failed > 2:
                    self.state.on.pop(name, None)
                    if name == "planes":
                        self.state.planes = []      # old positions are worse than none
            await asyncio.sleep(self.pause(every, failed))

    def rest(self):
        """The wall is off: nobody is asked anything. Afterwards it is like after a start: what is old by then is gone, and
        what is there already isn't news."""
        self.state.planes = []
        self.state.on.clear()
        self.over = self.playing = self.rang = self.warned = self.stories.before = None
        self.scored = False
        self.airport.craft = {}

    @staticmethod
    def pause(every, failed):
        """Try again soon after a hiccup. After a few failures in a row, ask less and less often: up to every 10 minutes."""
        return (min(every, 20) if failed else every) if failed < 3 else max(every, min(600, every * 2 ** min(failed - 2, 9)))

    async def get(self, url, **kw):
        async with self.http.get(url, **kw) as r:
            r.raise_for_status()
            return await r.json(content_type=None)

    async def radar(self, path):
        """The public radar answers one question a second: ours queue up."""
        async with self.radar_line:
            await asyncio.sleep(max(0, self.radar_last + 1.3 - time.monotonic()))
            try:
                return await self.get(f"{ADSB}/{path}")
            finally:
                self.radar_last = time.monotonic()

    async def logo(self, key, url, **kw):
        """Fetch a logo once. Gives back its key when there is one."""
        known = self.logos.has(key)
        if known is None:
            async with self.http.get(url, **kw) as r:
                if r.status == 200:
                    self.logos.keep(key, await r.read())
                elif r.status in (403, 404):
                    self.logos.keep(key, None)
                else:
                    return None
            known = self.logos.has(key)
        return key if known else None

    async def airline(self, icao):
        return await self.logo(f"airline:{icao}", AIRLINES.format(icao)) if re.fullmatch(r"[A-Z]{3}", icao or "") else None

    # ---- planes ----

    async def route(self, callsign):
        known, route = self.store.route(callsign)
        if known:
            return route
        async with self.http.get(f"{ROUTES}/callsign/{callsign}") as r:
            f = None
            if r.status != 404:
                r.raise_for_status()
                f = (await r.json(content_type=None))["response"]["flightroute"]
        icao, legs = (f or {}).get("callsign_icao") or callsign, []
        if re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]*", icao):
            async with self.http.get(f"{LEGS}/{icao[:2]}/{icao}.json") as r:
                if r.status == 200:
                    stops = [{"code": a.get("iata") or a.get("icao"), "city": a.get("location") or a.get("name"), "lat": a["lat"], "lon": a["lon"]} for a in (await r.json(content_type=None)).get("_airports") or []]
                    legs = [[a, b] for a, b in zip(stops, stops[1:])]
        if f:
            own = [airport(f["origin"]), airport(f["destination"])]
            if [x["code"] for x in own] not in [[a["code"], b["code"]] for a, b in legs]:
                legs.append(own)
        if not legs:
            self.store.keep_route(callsign, None)
            return None
        al = (f or {}).get("airline") or {}
        route = {"number": (f or {}).get("callsign_iata"), "callsign": icao, "airline": al.get("name"), "icao": al.get("icao") or icao[:3], "from": legs[0][0], "to": legs[0][1], "legs": legs}
        self.store.keep_route(callsign, route)
        return route

    @staticmethod
    def leg(route, lat, lon, alt=None, track=None):
        """The part of the route this plane can be on, or None: route lists are often out of date.
        A low airliner is landing or taking off, so one end of its leg has to be close by.
        Where two legs both fit (they meet at an airport), the one the plane is pointing toward wins."""
        fits = []
        for a, b in route.get("legs") or [[route["from"], route["to"]]]:
            if not on_the_way(a, b, lat, lon):
                continue
            if alt is not None and alt < 9000 and min(miles(x["lat"], x["lon"], lat, lon) for x in (a, b)) > 45:
                continue
            fits.append((a, b))
        if not fits:
            return None
        off = lambda ab: abs((track - bearing(lat, lon, ab[1]["lat"], ab[1]["lon"]) + 180) % 360 - 180)
        a, b = fits[0] if track is None or len(fits) == 1 else min(fits, key=off)
        return {**route, "from": a, "to": b}

    async def legs_on(self, number, day):
        """The legs this flight number flies on that day, to choose from: that day's flights from the timetable when there is a key
        (they come with times, so the one in the air can be told), else the legs of the route. Asked again only after ten minutes."""
        key = (number, str(day))
        hit = self.legs_cache.get(key)
        if hit and time.time() - hit[0] < 600:
            return hit[1]
        route = await self.route(number)
        known = (route or {}).get("legs") or []
        rows = None
        try:
            # the number as it is sold first: AA3678 may be flown by Envoy as ENY3678, and the route lists only know the call sign of the big airline
            for ident in dict.fromkeys([number, route and route["callsign"]]):
                rows = ident and await self.airport.flights_of(ident, day)
                if rows:
                    break
        except (aiohttp.ClientError, TimeoutError, ValueError):
            rows = None
        out = (rows and legs.options(rows, known)) or legs.plain(known)
        self.legs_cache[key] = (time.time(), out)
        return out

    async def sky(self):
        # We ask for everything around the airport and pick what is over the house here,
        # so the public service never hears where the house is.
        ap, home = self.airport.near, (self.cfg["lat"], self.cfg["lon"])
        reach = self.settings["radius"]
        around = min(100, int(miles(ap["lat"], ap["lon"], *home) + reach) // 5 * 5 + 10)
        if self.airport.here["code"] == ap["code"]:
            around = max(around, 35)
        found = (await self.radar(f"v3/lat/{ap['lat']}/lon/{ap['lon']}/dist/{around}")).get("ac") or []
        if self.airport.here["code"] == ap["code"]:
            self.airport.watch(found)
        out = []
        for a in found:
            alt = a.get("alt_baro")
            if alt == "ground" or alt is None or a.get("lat") is None or a.get("seen_pos", 0) > 40 or a.get("t") in ("TWR", "GND"):
                continue
            away = miles(*home, a["lat"], a["lon"])
            if away > reach:
                continue
            callsign = (a.get("flight") or "").strip() or None
            p = {"hex": a["hex"], "callsign": callsign, "reg": a.get("r"), "type": a.get("t"), "type_name": planes.name(a.get("t"), a.get("desc")),
                 "alt": round(max(0, alt) / 100) * 100, "speed": round((a.get("gs") or 0) * 1.15078), "climb": a.get("baro_rate") or a.get("geom_rate") or 0, "track": a.get("track") or a.get("true_heading"),
                 "miles": away, "bearing": bearing(*home, a["lat"], a["lon"]), "squawk": a.get("squawk"), "military": bool((a.get("dbFlags") or 0) & 1), "owner": a.get("ownOp")}
            if callsign and re.fullmatch(r"[A-Z]{3}\d[A-Z0-9]*", callsign) and not p["military"]:
                p["logo"] = await self.airline(callsign[:3])
                r = await self.route(callsign)
                if r:
                    p.update(airline=r["airline"], number=r["number"])
                    r = self.leg(r, a["lat"], a["lon"], alt, p["track"])
                    if r:
                        p.update({"from": r["from"], "to": r["to"]})
                # the timetable of the airport knows better: regional airlines fly under the number of a big one
                x = self.airport.about(callsign, p["reg"])
                if x.get("icao"):
                    p["logo"] = await self.airline(x["icao"]) or p["logo"]
                p.update(x)
            new_type = self.store.saw(p)
            p["told"] = self.notice(p, new_type)
            out.append(p)
        self.state.planes = sorted(out, key=lambda p: p["miles"])
        self.newcomers()
        n = self.store.counts()
        return f"{len(out)} within {reach} miles now, {n['today']} today"

    def newcomers(self):
        """A plane that wasn't there a moment ago is news, unless we just said something else about it."""
        fresh = [p for p in self.state.planes if self.once(("plane", p["hex"]), 1) and self.over is not None and not p["told"]]
        self.over = True
        if fresh and self.settings["show"]["new_plane"]:
            self.state.alert("new_plane", fresh[0], max(8, min(20, self.settings["stay"])))

    def once(self, key, hours):
        now = time.time()
        self.told = {k: v for k, v in self.told.items() if v > now}
        if key in self.told:
            return False
        self.told[key] = now + hours * 3600
        return True

    def notice(self, p, new_type):
        """Whether we had something to say about this plane."""
        on = self.settings["show"]
        for f in self.state.people:
            same = p["callsign"] and p["callsign"] == f.get("callsign") or f.get("reg") and p["reg"] == f["reg"]
            if same and (p.get("to") or {}).get("code") and (f.get("to") or {}).get("code") and p["to"]["code"] != f["to"]["code"]:
                same = False        # the same number, but another leg of it
            if same and f.get("status") not in ("landed", "cancelled"):
                if on["friend_overhead"] and self.once(("friend", p["hex"]), 3):
                    self.state.alert("friend_overhead", {**p, "who": f["who"], "number": f.get("number") or p.get("number"), "from": f["from"], "to": f["to"], "logo": f.get("logo") or p.get("logo")}, 16)
                    return True
                return False
        why = None
        if p["squawk"] in ("7500", "7600", "7700"):
            why = {"7500": "Hijack code 7500", "7600": "Lost radio 7600", "7700": "Emergency 7700"}[p["squawk"]]
        elif p["military"]:
            why = "Military overhead"
        elif p["type"] in planes.SPECIAL:
            why = "Rare plane overhead"
        elif new_type:
            why = "First one ever here"
        if why and on["rare"] and self.once(("rare", p["hex"], why), 6):
            self.state.alert("rare", {**p, "why": why}, 12)
            return True
        return False

    # ---- people's flights ----

    async def people(self):
        """Flights added on the page (flights.json) and those from Flighty (flighty.json)."""
        out, today = [], datetime.date.today()
        for f in self.read("flights.json", []) + self.flighty():
            try:
                day = datetime.date.fromisoformat(f["date"])
            except (KeyError, ValueError):
                continue
            if not -1 <= (day - today).days <= 14 or f.get("status") == "archived":
                continue
            item = await self.follow(f, day, today)
            if item:
                out.append(item)
        self.state.people = sorted(out, key=lambda x: (x.get("departs") or x["sort"]))
        self.time_to_go()
        return f"{len(out)} followed"

    def flighty(self):
        d = self.read("flighty.json", {})
        return d.get("flights") or [] if isinstance(d, dict) else []

    def time_to_go(self):
        """Ten minutes before we have to leave for the airport, and when we do."""
        for p in self.state.people:
            left = p.get("pickup") and (p["leave_at"] - time.time()) / 60
            if p.get("pickup") and self.settings["show"]["pickup"] and -30 < left < 10 and self.once(("leave", p["who"], p["number"], left < 0), 12):
                self.state.alert("pickup", p, 14)

    async def follow(self, f, day, today):
        number = re.sub(r"\s", "", f["flight"].upper())
        r = await self.route(number)
        item = {**{k: f.get(k) for k in ("departs", "lands", "gate", "to_gate", "belt", "late", "reg")}, "who": f["who"], "number": number, "status": f.get("status"), "sort": time.mktime(day.timetuple())}
        if r:
            item.update({"callsign": r["callsign"], "from": r["from"], "to": r["to"], "logo": await self.airline(r["icao"])})
        for end in ("from", "to"):
            if f.get(end):
                item[end] = f[end]
        if f.get("callsign"):
            item["callsign"] = f["callsign"]        # the one the plane really flies under, for a regional airline's flight sold under a big one's number
        # added before legs could be chosen: the plane itself says which leg it is
        maybe = r["legs"] if r and len(r.get("legs") or []) > 1 and not (f.get("from") and f.get("to")) else None
        if not item.get("from") or not item.get("to"):
            return None
        item["day"] = "TODAY" if day == today else "TOMORROW" if (day - today).days == 1 else day.strftime("%a %b %-d").upper()
        now = time.time()
        flying = None
        if f.get("id"):         # added on the page: no one else tells us when it leaves and lands
            seen = await self.live(f, now)
            if seen:
                flying = seen.get("progress") if seen.get("flying") else None
                item.update({k: v for k, v in seen.items() if k not in ("progress", "flying")})
            item["live"] = bool(seen)
        starts = item.get("departs") or item["sort"]
        if item["status"] in ("landed", "cancelled"):
            return item if now - (item.get("lands") or starts) < 3600 else None        # an hour on the ground, then it goes
        if day <= today and (not item.get("departs") or now > item["departs"] - 1800):
            await self.locate(item, now, maybe)
        if flying is not None and item.get("part") is None:
            item["part"] = flying       # up in the air, but the radar has not found it: FlightAware's own idea of how far
        if item.get("lands") and now > item["lands"] + 1500 and item.get("part") is None and not item.get("live"):
            item["status"] = "landed"
            if now - item["lands"] > 3600:
                return None
        elif day < today and item.get("part") is None and not item.get("lands"):
            return None
        ap = self.airport.here
        if item.get("lands") and item["to"]["code"] == ap["code"]:
            item["leave_at"] = item["lands"] + (self.settings["curb"] - self.settings["drive"]) * 60
            item["pickup"] = f.get("pickup", True) and now > item["lands"] - 5400
        return item

    async def live(self, f, now):
        """FlightAware's view of the leg a followed flight was added with: times, delay, gates, landed. None without a key, for a day
        its flight lookup does not reach (2 days ahead), or if it does not know the leg. One question each time, so: hourly while the
        flight is more than 3 hours off, every 15 minutes after, and never again once it has landed or been cancelled."""
        hit = self.live_cache.get(f["id"])
        if hit and (hit["final"] or now - hit["at"] < hit["every"]):
            return hit["data"]
        day, data, rows = datetime.date.fromisoformat(f["date"]), (hit or {}).get("data"), None
        try:
            for ident in dict.fromkeys([re.sub(r"\s", "", f["flight"].upper()), f.get("callsign")]):
                rows = ident and await self.airport.flights_of(ident, day, schedules=False)
                row = rows and legs.match(rows, f["from"]["code"], f["to"]["code"])
                if row:
                    data = legs.live(row)
                    break
        except (aiohttp.ClientError, TimeoutError, ValueError):
            pass
        soon = data and data.get("departs") and data["departs"] - now < 3 * 3600 or data and data.get("flying")
        self.live_cache[f["id"]] = {"at": now, "data": data, "final": bool(data and data.get("status")), "every": 900 if soon or not data else 3600}
        return data

    async def whats_under(self, number, lat, lon, now):
        """What the plane is over, asked at most every 2 minutes a flight. None without a GeoNames name, or when it does not answer."""
        user, hit = self.cfg.get("geonames"), self.over_cache.get(number)
        if not user or hit and now - hit[0] < 120:
            return hit[1] if hit else None
        try:
            found = await over(self.get, user, lat, lon)
            self.state.health["geonames"] = {"ok": True, "at": now, "note": found or "nothing there"}
        except (aiohttp.ClientError, TimeoutError, ValueError, KeyError) as e:
            found = None
            why = str(e) if type(e) is ValueError else type(e).__name__      # never the address: it holds the username
            self.state.health["geonames"] = {"ok": False, "at": now, "note": why}
        self.over_cache[number] = (now, found)
        return found

    async def locate(self, item, now, maybe=None):
        """Find the plane itself, so this works without any airline data. `maybe`: the legs it could be flying, when none was chosen."""
        where = f"registration/{item['reg']}" if item.get("reg") else f"callsign/{item['callsign']}" if item.get("callsign") else None
        if not where:
            return
        for a in (await self.radar(f"v2/{where}")).get("ac") or []:
            if a.get("lat") is None or a.get("alt_baro") == "ground":
                continue
            if maybe:
                pick = self.leg({"legs": maybe}, a["lat"], a["lon"], a.get("alt_baro"), a.get("track") or a.get("true_heading"))
                if not pick:
                    continue
                item.update(**{"from": pick["from"], "to": pick["to"]})
            elif not on_the_way(item["from"], item["to"], a["lat"], a["lon"]):
                continue
            left, speed = miles(a["lat"], a["lon"], item["to"]["lat"], item["to"]["lon"]), (a.get("gs") or 0) * 1.15078
            item.update(part=flown(item["from"], item["to"], a["lat"], a["lon"]), alt=round((a.get("alt_baro") or 0) / 100) * 100, speed=round(speed), climb=a.get("baro_rate") or a.get("geom_rate") or 0, reg=a.get("r"), type_name=planes.name(a.get("t")))
            item["near"] = await self.whats_under(item["number"], a["lat"], a["lon"], now)
            if speed > 80 and not item.get("live"):        # FlightAware's own estimate is better than this one
                item["lands"] = now + (left * 1.04 / max(speed, 250) * 3600) + 420
            return

    # ---- Plex ----

    async def plex(self):
        t = self.cfg["tautulli"]
        d = (await self.get(t["url"] + "/api/v2", params={"apikey": t["key"], "cmd": "get_activity"}))["response"]["data"]
        out, names = [], self.settings["names"]
        for s in d.get("sessions") or []:
            show = s.get("media_type") == "episode"
            if s.get("media_type") not in ("episode", "movie"):
                continue
            num = lambda k: int(s[k]) if str(s.get(k) or "").isdigit() else None
            total, at = num("duration") or 0, num("view_offset") or 0
            title = s.get("grandparent_title") if show else s.get("title")
            out.append({"key": str(s.get("session_key")), "item": s.get("rating_key"), "who": names.get(s.get("user")) or s.get("friendly_name") or "Someone", "title": title or "",
                        "name": s.get("title") if show else None, "season": num("parent_media_index") if show else None, "episode": num("media_index") if show else None,
                        "year": None if show else num("year"), "player": s.get("player"), "paused": s.get("state") == "paused", "left": max(0, total - at) / 1000 if total else None,
                        "part": at / total if total else 0, "logo": self.title_logo(s, show, title)})
        keys = {(s["key"], s["item"]) for s in out}
        if self.playing is not None and self.settings["show"]["started"]:
            for s in out:
                if (s["key"], s["item"]) not in self.playing and not s["paused"]:
                    self.state.alert("started", s, 9)
        self.playing = keys
        self.state.on["plex"] = out
        return f"{len(out)} playing" if out else "nothing playing"

    def title_logo(self, s, show, title):
        ids = s.get("grandparent_guids" if show else "guids") or []
        for g in ids if isinstance(ids, list) else []:
            kind, _, num = str(g).partition("://")
            key = self.state.titles.get(("tv" if show else "movie", num) if kind == ("tvdb" if show else "tmdb") else None)
            if key:
                return key
        return self.state.titles.get(("tvname" if show else "moviename", plain(title)))

    async def title_logos(self):
        """Which shows and movies have a title logo; the pictures come when they are needed."""
        titles, library = {}, []
        for app, what, idname in (("sonarr", "tv", "tvdbId"), ("radarr", "movie", "tmdbId")):
            c = self.cfg.get(app)
            if not c:
                continue
            lib = await self.get(f"{c['url']}/api/v3/{'series' if what == 'tv' else 'movie'}", headers={"X-Api-Key": c["key"]})
            for x in lib:
                if any(i["coverType"] == "clearlogo" for i in x.get("images", [])):
                    key = f"{what}:{x['id']}"
                    titles[(what, str(x.get(idname)))] = titles[(what + "name", plain(x["title"]))] = key
                    library.append({"title": x["title"], "logo": key})
        self.state.titles, self.library = titles, library
        return f"{len(library)} title logos"

    async def need_title(self, key):
        what, num = key.split(":")
        c = self.cfg["sonarr" if what == "tv" else "radarr"]
        return await self.logo(key, f"{c['url']}/api/v3/mediacover/{num}/clearlogo.png", headers={"X-Api-Key": c["key"]})

    # ---- arrivals ----

    async def arrivals(self):
        now = datetime.datetime.now().astimezone()
        rows, logos = [], set(self.state.titles.values())
        for app in ("sonarr", "radarr"):
            c, tv = self.cfg.get(app), app == "sonarr"
            if not c:
                continue
            ask = lambda path, **q: self.get(f"{c['url']}/api/v3/{path}", params=q, headers={"X-Api-Key": c["key"]})
            more = {"includeSeries": "true", "includeEpisode": "true"} if tv else {"includeMovie": "true"}

            def row(r, at, status, rank, **kw):
                ep, x = r.get("episode") or r, (r.get("series") if tv else r.get("movie")) or r
                logo = f"{'tv' if tv else 'movie'}:{x.get('id')}"
                kind = {"season": ep.get("seasonNumber", 0), "episode": ep.get("episodeNumber", 0), "name": ep.get("title")} if tv else {"what": " · ".join(s for s in ("Movie", str(x.get("year") or "")) if s)}
                return {"title": x.get("title") or r.get("title") or "", **kind, "logo": logo if logo in logos else None, "status": status, "rank": rank, "at": at.timestamp(),
                        "id": r.get("episodeId") or r.get("movieId") or r.get("id"), "app": app, **kw}

            coming = set()
            for r in (await ask("queue", pageSize="30", **more)).get("records", []):
                size, left = r.get("size") or 0, r.get("sizeleft") or 0
                pct, step = round(100 * (1 - left / size)) if size else 0, r.get("trackedDownloadState") or ""
                eta = parse(r.get("estimatedCompletionTime")) or now
                bad = r.get("trackedDownloadStatus") in ("warning", "error") or r.get("status") in ("warning", "failed")
                status = "HOLDING" if bad else "LANDING" if step.startswith("import") or pct >= 100 else "IN FLIGHT" if pct else "BOARDING"
                rows.append(row(r, eta, status, 0, pct=pct))
                coming.add(rows[-1]["id"])
            hist = await ask("history", pageSize="12", sortKey="date", sortDirection="descending", eventType="3", **more)
            for r in hist.get("records", []):
                at = parse(r.get("date"))
                if at and (now - at).total_seconds() < 36 * 3600:
                    rows.append(row(r, at.astimezone(now.tzinfo), "ARRIVED", 1))
                    coming.add(rows[-1]["id"])
            day = now.date()
            cal = await ask("calendar", start=str(day - datetime.timedelta(days=1)), end=str(day + datetime.timedelta(days=5 if tv else 21)), **({"includeSeries": "true"} if tv else {}))
            for r in cal:
                # a movie comes out on a day, not at an hour: midnight here
                day_out = "" if tv else str(r.get("digitalRelease") or r.get("physicalRelease") or "")[:10]
                at = parse(r.get("airDateUtc")) if tv else day_out and parse(day_out).astimezone()
                if not at or r["id"] in coming or r.get("hasFile") or not r.get("monitored", True):
                    continue
                at, gone = at.astimezone(now.tzinfo), (now - at).total_seconds()
                if gone < 86400 * 2 and (at - now).days <= (5 if tv else 21):
                    rows.append(row(r, at, "DELAYED" if gone > (4 if tv else 30) * 3600 else "ON TIME", 2))
        one = {}
        for r in sorted(rows, key=lambda r: (r["rank"], -r["at"] if r["rank"] == 1 else r["at"])):
            one.setdefault((r["app"], r["title"], r.get("season"), r.get("episode"), r["status"]), r)
        rows = self.state.rows["plex"] = list(one.values())
        self.arrived("plex")
        moving, came, nxt = ([r for r in rows if r["rank"] == k] for k in (0, 1, 2))
        return f"{len(moving)} on the way, {len(came)} just in, {len(nxt)} coming up"

    def arrived(self, source):
        """Something new in the house is news. Ten books at once are news only once."""
        rows, before = self.state.rows[source], self.here.get(source)
        self.here[source] = {(r["app"], r["id"]) for r in rows if r["rank"] == 1} | (before or set())
        new = {(r["app"], r["id"]) for r in rows if r["rank"] == 1 and time.time() - r["at"] < 2 * 3600} - (before or set())
        if before is None or not new or not self.settings["show"]["arrived"]:
            return
        card = next((c for c in self.state.cards if c["rank"] == 1 and any((c["app"], i) in new for i in c["ids"])), None)
        if card and self.once("arrived", 0.1):
            self.state.alert("arrived", card, max(8, min(20, self.settings["stay"])))

    # ---- the house ----

    async def ha(self, entity):
        h = self.cfg["ha"]
        return await self.get(f"{h['url']}/api/states/{entity}", headers={"Authorization": "Bearer " + h["token"]})

    async def house(self):
        bell, screen = self.cfg["ha"].get("bell"), self.cfg["ha"].get("tv")
        ringing = bool(bell) and (await self.ha(bell))["state"] == "on"
        if ringing and self.rang is False and self.settings["show"]["doorbell"]:
            self.state.alert("doorbell", {}, 12)
        self.rang = ringing
        self.state.tv = bool(screen) and (await self.ha(screen))["state"] == "playing"
        return "TV is playing" if self.state.tv else "TV is quiet"

    async def sky_report(self):
        if not self.cfg["ha"].get("weather"):
            return "no weather in config.json"
        w = await self.ha(self.cfg["ha"]["weather"])
        temp = w["attributes"].get("temperature")
        if temp is None:
            raise ValueError("no temperature")      # Home Assistant is starting: keep what we had and ask again soon
        self.state.weather = {"temp": temp, "sky": w["state"], "at": time.time()}
        with open(os.path.join(self.data, "weather.json"), "w") as f:
            json.dump(self.state.weather, f)
        return f"{temp} degrees, {w['state']}"

    async def nearby(self, found):
        """Of the areas an alert is for, keep our own zone and those that border it. A watch for half of New England says little on a small wall.
        A zone's outline never changes, so each is fetched once and kept in zones.json."""
        point = [round(float(self.cfg["lat"]), 4), round(float(self.cfg["lon"]), 4)]
        book = self.read("zones.json", {})
        book.setdefault("zones", {})
        changed = False
        if book.get("point") != point or not book.get("mine"):         # the wall may have moved
            changed = True
            got = await self.get(f"{alerts.POINTS}/{point[0]},{point[1]}", headers=alerts.HEADERS)
            book.update(point=point, mine=got["properties"]["forecastZone"].rsplit("/", 1)[-1])
        wanted = list(dict.fromkeys([book["mine"]] + [z for a in found for z in a["zones"]]))
        for z in [z for z in wanted if z not in book["zones"]][:40]:
            try:
                book["zones"][z] = alerts.outline(await self.get(f"{alerts.ZONES}/{z}", headers=alerts.HEADERS))
            except aiohttp.ClientResponseError as e:
                if e.status != 404:
                    continue
                book["zones"][z] = {"name": "", "edge": []}      # there is no such zone: not a neighbour, and no use asking again
            changed = True
        if changed:
            with open(os.path.join(self.data, "zones.json"), "w") as f:
                json.dump(book, f)
        for a in found:
            a["area"] = alerts.near(a, book["mine"], book["zones"]) or a["area"]

    async def watches(self):
        """Watches and warnings for the house. No key and no account: the service only wants to know who asks."""
        now = time.time()
        found = alerts.parse(await self.get(alerts.url(self.cfg["lat"], self.cfg["lon"]), headers=alerts.HEADERS), now)
        try:
            await self.nearby(found)
        except Exception as e:
            self.state.health["watches"] = {"ok": True, "at": now, "note": f"whole areas ({type(e).__name__})"}      # the alerts are fine; only the short list of areas has to wait
        self.state.watches, self.state.watches_at = found, now
        here = alerts.in_force(found, now)          # what begins later than a day from now isn't news until it does
        if self.warned is not None and self.settings["show"]["alert"]:
            for a in here:
                if a["id"] not in self.warned:
                    self.state.alert("alert", a, 15)        # news once, then it has its turns
        self.warned = {a["id"] for a in here}
        return f"{len(here)} in force, {len(found) - len(here)} later" if found else "nothing in force"

    async def three_days(self):
        """Today and the next two days for the house, from the National Weather Service. Where the forecast lives for a point is asked once and kept in forecast.json."""
        now = time.time()
        point = [round(float(self.cfg["lat"]), 4), round(float(self.cfg["lon"]), 4)]
        book = self.read("forecast.json", {})
        if book.get("point") != point or not book.get("url"):          # the first time, or the wall has moved
            got = await self.get(f"{forecast.POINTS}/{point[0]},{point[1]}", headers=forecast.HEADERS)
            book = {"point": point, "url": got["properties"]["forecast"]}
            with open(os.path.join(self.data, "forecast.json"), "w") as f:
                json.dump(book, f)
        try:
            data = await self.get(book["url"], headers=forecast.HEADERS)
        except aiohttp.ClientResponseError as e:
            if e.status == 404 and os.path.exists(os.path.join(self.data, "forecast.json")):
                os.remove(os.path.join(self.data, "forecast.json"))     # the service moved the point to another grid: ask again next time
            raise
        found = forecast.days(data, now)
        if not found:
            raise ValueError("no forecast")             # keep what we had, and ask again soon
        self.state.forecast, self.state.forecast_at = found, now
        odd = [d["icon"].rsplit("/", 1)[-1].split("?")[0] or d["words"] for d in found if not d["sure"]]
        return f"{len(found)} days" + (f", unknown icon: {', '.join(odd)}" if odd else "")

    async def scores(self):
        """The games of the teams we follow, from ESPN. Each team is asked about as often as it matters: every half minute while a game is on or about to begin, every quarter hour otherwise.
        What ESPN says is kept until it says something else, so a failed answer never empties the wall. A game we see begin or end is news once."""
        now, news, heard, failed = time.time(), [], 0, 0
        for e in sports.FOLLOW:
            kept = self.state.sports.get(e["id"], {})
            if not sports.due(kept.get("games", []), kept.get("at", 0), now):
                continue
            answers = []
            try:
                for kind in sports.SEASON_TYPES:
                    try:
                        answers.append(sports.games(await self.get(sports.url(e, kind), headers=sports.HEADERS), e["espn"]))
                    except aiohttp.ClientResponseError as err:
                        if err.status != 404:       # a part of the season that isn't there (yet) is nothing; anything else is a failure
                            raise
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                failed += 1                         # keep what we had for this team, and ask again at the next look
                continue
            found = await self.live_scores(e, sports.merged(*answers), now)
            was = {g["id"] for g in kept.get("games", []) if g["state"] == "in"}
            ended = {i: at for i, at in kept.get("ended", {}).items() if now - at < 86400}
            for g in found:
                if g["id"] in was and g["state"] == "post" and g["done"]:
                    ended[g["id"]] = now            # it was on a moment ago and is over now: two hours from here
                    news.append((e, g, "final"))
                elif g["state"] == "in" and g["id"] not in was:
                    news.append((e, g, "live"))
            self.state.sports[e["id"]] = {"games": found, "at": now, "ended": ended}
            heard += 1
        news, self.scored = news if self.scored else [], True           # a game that was on when the wall started (or woke up) isn't news
        for e, g, phase in news:
            if self.settings["show"]["game"]:
                self.state.alert("game", sports.screen(e, g, phase, now), 15 if phase == "live" else 12)        # news once, then it has its turns
        if failed and not heard:
            raise ValueError("no answer from ESPN")
        shown = [x for e in sports.FOLLOW if (k := self.state.sports.get(e["id"])) for x in sports.showing(e, k["games"], k["at"], now, k.get("ended"), self.state.colors)]
        for e in sports.FOLLOW:                     # the school colours of those on the wall, asked for once
            await self.school_colors(e, {x[w] for x in shown if x["team"] == e["team"] for w in ("us_id", "them_id")})
        live = sum(x["phase"] == "live" for x in shown)
        return f"{live} on now" if live else f"{len(shown)} in the window" if shown else "no game now"


    async def live_scores(self, entry, found, now):
        """The schedule gives no score for a game that is on, so ask for that game's own page (one request each, only while it is on). If that fails the game keeps no score and is asked again at the next look."""
        out = []
        for g in found:
            if sports.wants_score(g, now):
                try:
                    g = sports.with_scores(g, await self.get(sports.summary_url(entry, g["id"]), headers=sports.HEADERS))
                except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                    pass
            out.append(g)
        return out

    async def school_colors(self, entry, ids):
        """The colour of each of these teams, from ESPN, once: it never changes, so it is kept in colors.json. A team ESPN gives no colour is kept as "" so that we don't ask again."""
        new = False
        for team in sorted(ids - set(self.state.colors)):
            try:
                t = (await self.get(sports.team_url(entry, team), headers=sports.HEADERS)).get("team") or {}
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, AttributeError):
                continue                            # not now: at the next look
            self.state.colors[team] = sports.pick_color(t.get("color"), t.get("alternateColor"))
            new = True
        if new:
            with open(os.path.join(self.data, "colors.json"), "w") as f:
                json.dump(self.state.colors, f)


def plain(title):
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\(\d{4}\)", "", (title or "").lower()))
