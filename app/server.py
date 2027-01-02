"""The wall's brain: decides what is on, draws it, and sends the picture to whoever is watching
(the real wall and the preview page)."""
import asyncio
import datetime
import ipaddress
import json
import os
import random
import re
import socket
import threading
import time
from dataclasses import replace

from aiohttp import WSMsgType, web
from PIL import Image

from . import airport, alerts, feed, forecast, legs, samples, santa, scenes, sports
from .draw import H, W, Canvas, rgb565
from .logos import Logos
from .snow import LASTS, snowfall
from .sources import Sources, State, Store
from .times import is_off
from .turns import MOST, NEWS, STALE, TURNS, Line, Screen, order

DATA = os.environ.get("WALL_DATA", "/data")
FPS = 12
DEFAULTS = {
    "show": {k: True for k in TURNS + NEWS}, "order": TURNS, "stay": 15,      # seconds each screen stays
    "radius": 8, "names": {}, "power": True, "brightness": 70, "drive": 15, "curb": 15, "airport": "",
    "snow": True,                                                             # between the screens, from December to February
    "lights": True,                                                           # behind Santa's sleigh, or sparkles
    "off": False, "off_from": "23:00", "off_to": "07:00",                     # every day the wall is dark between these
}
DARK = bytes(W * H * 2)
SICK, DEAD = 30, 120            # seconds without a new look at the picture: when we say so, and when we give up


class Wall:
    def __init__(self):
        self.path = os.path.join(DATA, "settings.json")
        self.settings = json.loads(json.dumps(DEFAULTS))
        saved = self.load(self.path, {})
        self.settings["show"].update({k: bool(v) for k, v in (saved.get("show") or {}).items() if k in DEFAULTS["show"]})
        self.settings.update({k: v for k, v in saved.items() if k in DEFAULTS and k != "show"})
        self.settings["order"] = order(self.settings["order"])
        with open(os.path.join(DATA, "config.json")) as f:
            self.cfg = json.load(f)
        self.state, self.logos = State(), Logos(os.path.join(DATA, "logos"))
        self.src = Sources(self.cfg, self.settings, self.state, Store(os.path.join(DATA, "wall.db")), self.logos, DATA)
        self.watchers = set()      # preview pages
        self.links = {}            # real walls, by their id
        self.frame = bytes(W * H * 2)
        self.now = None            # the Screen that is on
        self.held = None           # the one that news pushed aside
        self.line = Line()
        self.queue = []            # samples asked for on the page
        self.last = None           # what was drawn: the scene, when it began, its data
        self.before = None         # the same of the screen before, which goes on moving until it is out of sight
        self.started, self.drawn = time.monotonic(), 0      # when a picture was last drawn without trouble

    @staticmethod
    def load(path, empty):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return empty

    @staticmethod
    def save(path, value):
        with open(path + ".tmp", "w") as f:
            json.dump(value, f, indent=1)
        os.replace(path + ".tmp", path)

    # ---- what comes next ----

    def screens(self, key):
        """What there is to show right now of one kind."""
        s, now, stay = self.state, time.time(), self.settings["stay"]
        if not self.settings["show"][key]:
            return []
        one = lambda id, data, seconds=stay: Screen(key, id, data, seconds)
        person = lambda p: f"{p['who']} {p['number']} {p['day']}"
        if key == "santa":
            d = self.santa()
            if d and d["phase"] == "done":
                return [one("morning", {**d, "view": "morning"})]       # Christmas morning: only your house and its lights
            city = [one("city", {**d, "view": "city"}, 13)] if d and d["phase"] == "there" else []      # as long as he is there
            return [one("", d), one("globe", {**d, "view": "globe"}, max(stay, 20)), *city] if d else []       # the globe needs a moment for his trip
        if key == "alert":
            return [one(a["id"], a, max(stay, 20) if a["kind"] == "Warning" else stay) for a in self.watches()]
        if key == "overhead":
            return [one(p["hex"], p) for p in s.planes[:6]]
        if key == "playing":
            return [one(p["key"], p) for p in s.sessions]
        if key == "pickup":
            return [one(person(p), p) for p in s.people if p.get("pickup")]
        if key == "tracked":
            soon = lambda p: p.get("part") is not None or p.get("status") or (p.get("departs") or p["sort"]) - now < 2 * 86400
            return [one(person(p), p) for p in s.people if soon(p) and not (p.get("pickup") and self.settings["show"]["pickup"])]
        if key == "board":
            return [one(c["id"], c) for c in s.cards]
        if key == "airport":
            out = []
            for side in ("in", "out"):
                rows = s.airport.get(side)
                if rows:
                    # every page of the board has to come by, and long enough to read it
                    pages = 4 if side == "out" and any(r.get("gate") for r in rows) else 3
                    turns = pages * max(1, -(-stay // (8 * pages)))
                    every = max(3.5, stay / turns)
                    out.append(one(side, {"side": side, "every": every}, every * turns))
            return out
        if key == "forecast":
            days = self.outlook()
            return [one("", {"days": days})] if days else []
        if key == "game":
            return [one(g["id"], g, max(stay, 20) if g["phase"] == "live" else stay) for g in self.games()]
        return [one("", self.weather())]

    def outlook(self):
        """The next three days, as long as we heard of them lately. If we haven't heard for a while we don't know, so we say nothing."""
        s = self.state
        return s.forecast if time.time() - s.forecast_at < forecast.STALE else []

    def games(self):
        """The games of our teams that belong on the wall now: the one that is on, and those that begin within two hours or ended less than two hours ago.
        One game counts once, even if both its teams are ours."""
        s, now, out = self.state, time.time(), {}
        for e in sports.FOLLOW:
            k = s.sports.get(e["id"])
            if k:
                for g in sports.showing(e, k["games"], k["at"], now, k.get("ended"), s.colors):
                    out.setdefault(g["id"], g)
        return sorted(out.values(), key=lambda g: (g["phase"] != "live", g["start"]))

    def watches(self):
        """The watches and warnings in force, most urgent first. If we haven't heard for a while we don't know, so we say nothing."""
        s, now = self.state, time.time()
        return alerts.in_force(s.watches, now) if now - s.watches_at < alerts.STALE else []

    def urgent(self, now):
        """A warning doesn't wait for its turn in the round: while one is in force it comes up every so often, the most urgent first."""
        for s in self.screens("alert"):         # (these are none when the page has them off)
            if s.data["kind"] == "Warning" and now - self.line.last.get(("alert", s.id), 0) >= alerts.EVERY:
                self.line.shown("alert", s.id)
                return s
        for s in self.screens("game"):          # a game that is on comes up often, but doesn't push everything else out
            if s.data["phase"] == "live" and now - self.line.last.get(("game", s.id), 0) >= sports.LIVE_EVERY:
                self.line.shown("game", s.id)
                return s
        return None

    def round(self):
        """How long it takes until everything had its turn, in seconds."""
        return round(sum(s.seconds for k in TURNS for s in self.screens(k)[:MOST.get(k, 2)]))

    def valid(self, s):
        """Whether this screen still has something to say."""
        return any(x.same(s) for x in self.screens(s.key)) if s.key in TURNS else False

    def news(self, now):
        """The next news to show, once what is too old or already up is gone."""
        on, over = self.now, {p["hex"] for p in self.state.planes}

        def good(a):
            scene, d, _, at = a
            if now - at > STALE:
                return False
            return scene != "new_plane" or d["hex"] in over and not (on and on.key in ("overhead", "new_plane") and on.id == d["hex"])
        self.state.alerts[:] = [a for a in self.state.alerts if good(a)]
        return self.state.alerts[0] if self.state.alerts else None

    def pick(self, now):
        if self.queue:
            scene, d = self.queue.pop(0)
            return Screen(scene, "", d, 13 if d.get("view") else 9, "sample")
        if self.off():
            return Screen("home", "", self.weather(), 10)       # for the page only. Nobody is asked anything now, so there is nothing else to tell
        news = self.news(now)
        if news:
            scene, d, seconds, _ = self.state.alerts.pop(0)
            id = d.get("hex") or d.get("id") or ""
            if scene in ("new_plane", "arrived"):
                self.line.shown("overhead" if scene == "new_plane" else "board", id)
            elif scene == "game":
                self.line.shown("game", id)         # it has just been on: its next turn comes in a little while
            return Screen(scene, id, d, seconds, "news")
        held, self.held = self.held, None
        if held and self.valid(held):
            return held
        return self.urgent(now) or self.line.next(self.settings["order"], self.screens) or Screen("blank", seconds=3)

    def aside(self, s, now):
        """Something more urgent comes in. Keep what was on for afterwards, with the time it had left."""
        rest = replace(s, seconds=max(4, s.until - now), began=now - s.began)
        if s.kind == "live" and s.key != "blank":
            self.held = rest
        elif s.kind == "news":
            self.state.alerts.append((s.key, s.data, rest.seconds, now))

    async def nudge(self):
        """Tell Home Assistant that the light changed, so it reads the status now and not at its next poll."""
        ha = self.cfg.get("ha") or {}
        if not (ha.get("url") and ha.get("webhook")):
            return
        try:
            async with self.src.http.post(f"{ha['url']}/api/webhook/{ha['webhook']}") as r:
                r.raise_for_status()
        except Exception as e:
            print("Home Assistant webhook failed:", type(e).__name__, flush=True)

    def settled(self):
        """The settings changed: what is on may have been switched off, or stay shorter now."""
        s = self.now
        if s and s.kind == "live":
            s.until = min(s.until, time.time() + self.settings["stay"]) if self.valid(s) else 0

    def santa(self):
        d = santa.where(self.cfg["lat"], self.cfg["lon"], time.time())
        return d and {**d, **self.wishes()}

    def wishes(self):
        """How Santa should look here."""
        own = lambda name: (path, os.path.getmtime(path)) if os.path.exists(path := os.path.join(DATA, name)) else None
        return {"lighthouse": bool(self.cfg.get("lighthouse")), "lights": self.settings["lights"], "house": own("house.png"), "morning": own("house-morning.png")}

    def weather(self):
        """The last weather we heard, as long as it still says something about now."""
        w = self.state.weather
        return w if time.time() - w.get("at", 0) < 3 * 3600 else {}

    def fresh(self, s):
        """While a screen is up, keep its numbers live."""
        if s.key in ("overhead", "new_plane"):
            return next((p for p in self.state.planes if p["hex"] == s.id), s.data)
        if s.key == "airport":
            return {**s.data, "code": self.src.airport.here["code"], "rows": self.state.airport.get(s.id, [])}
        if s.key == "santa":
            view = s.id or s.data.get("view")
            return s.data if view == "city" else {**(self.santa() or s.data), "view": view}
        if s.kind == "live" and s.key != "blank":
            return next((x.data for x in self.screens(s.key) if x.id == s.id), s.data)
        return s.data

    async def ready(self, d):
        """Fetch the pictures of a game, and a title logo, just before they are needed."""
        async def fetch(key, url):
            try:
                await asyncio.wait_for(self.src.logo(key, url), 6)
            except Exception:
                pass
        await asyncio.gather(*(fetch(k, u) for k, u in (d.get("urls") or {}).items()))       # the teams and the network, each fetched once
        for k in (d.get("logos") or {}).values():                                             # a network ESPN sends no picture for: the one that comes with the wall
            if k not in (d.get("urls") or {}) and self.logos.has(k) is not True and (own := sports.bundled(k)):
                with open(own, "rb") as f:
                    self.logos.keep(k, f.read())
        what = (d.get("logo") or "").split(":")[0]
        if what in ("tv", "movie", "book"):
            try:
                await asyncio.wait_for(self.src.stories.need_cover(d) if what == "book" else self.src.need_title(d["logo"]), 6)
            except Exception:
                pass

    async def run(self):
        while True:
            t0 = time.monotonic()
            try:
                await self.step()
                self.drawn = time.monotonic()
            except Exception as e:
                print("drawing failed:", self.now and self.now.key, type(e).__name__, e, flush=True)
                self.now = None
                await asyncio.sleep(1)
            await asyncio.sleep(max(0.01, 1 / FPS - (time.monotonic() - t0)))

    def still(self):
        """Seconds since a picture was last drawn."""
        return time.monotonic() - (self.drawn or self.started)

    def well(self):
        return bool(self.drawn) and self.still() < SICK

    def snows(self):
        return self.settings["snow"] and time.localtime(time.time()).tm_mon in (12, 1, 2)

    def draw(self, key, began, data):
        c = Canvas()
        scenes.draw(key, c, time.time() - began, data, self.logos)
        return c.img

    async def step(self):
        now, on = time.time(), self.now
        d = self.settings["show"]["santa"] and self.santa()
        if d and d["phase"] == "there" and self.src.once(("santa", d["at"]["city"]), 48):
            self.state.alert("santa", {**d, "view": "city"}, 13)
        if d and d["here"] and self.src.once(("santa", "here"), 48):
            self.state.alert("santa", d, 25)
        news = self.news(now)
        jump = on and now < on.until and (on.kind == "live" and (news or self.queue) or news and news[0] == "doorbell" and on.key != "doorbell")
        if not on or now >= on.until or jump:
            if jump:
                self.aside(on, now)
            nxt = self.pick(now)
            if on and on.kind == nxt.kind == "live" and nxt.same(on):
                on.until = now + nxt.seconds      # there is nothing else: it just stays
            else:
                await self.ready(nxt.data)
                nxt.came = time.time()
                nxt.began, nxt.until = nxt.came - nxt.began, nxt.came + nxt.seconds
                self.before, self.now = self.last, nxt
            await self.tell()
        s = self.now
        t, snow = time.time() - s.came, s.key != "doorbell" and self.snows()
        this = (s.key, s.began, s.data if s.kind == "sample" else self.fresh(s))
        img = self.draw(*this)
        self.last = this
        if self.before and t < (LASTS if snow else 0.45):
            old = self.draw(*self.before)
        else:
            old = self.before = None
        if old and snow:
            img = snowfall(old, img, t, int(s.came))
        elif old:
            # the new screen pushes the old one up
            edge = int(H * scenes.ease(t / 0.45))
            both = Image.new("RGB", (W, H))
            both.paste(old, (0, -edge))
            both.paste(img, (0, H - edge))
            img = both
        raw = rgb565(img)
        if raw != self.frame:
            self.frame = raw
            await self.send(raw)

    def newest(self):
        """The firmware walls should have: {"version", "sha256", "size"}, or nothing."""
        d = self.load(os.path.join(DATA, "firmware", "latest.json"), None)
        return d if d and os.path.exists(os.path.join(DATA, "firmware", "wall.bin")) else None

    def wake(self):
        for link in self.links.values():
            link["wake"].set()

    async def send(self, raw):
        self.wake()
        for ws in list(self.watchers):
            if ws.closed or ws._writer.transport is None or ws._writer.transport.get_write_buffer_size() > 400_000:
                continue    # a slow phone skips frames instead of holding up the rest
            try:
                await ws.send_bytes(raw)
            except (ConnectionError, RuntimeError):
                self.watchers.discard(ws)

    def off(self):
        return not self.settings["power"] or is_off(self.settings)

    def light(self):
        if self.off():
            return 0
        return self.settings["brightness"]

    def flighty(self):
        """What came from the Mac: when, whether the app is open there, and the flights. The file is written again every quarter of an hour."""
        d = self.load(os.path.join(DATA, "flighty.json"), None)
        if not isinstance(d, dict):
            return None
        today = str(datetime.date.today())
        flights = [{"who": f["who"], "flight": f["flight"], "date": f["date"], "way": f"{f['from']['code']} to {f['to']['code']}"} for f in d["flights"] if f["date"] >= today]
        return {"at": os.path.getmtime(os.path.join(DATA, "flighty.json")), "open": d["open"], "flights": flights}

    def where_santa(self):
        """For the page, in a few words. Nothing when it isn't Christmas: then the page doesn't mention him."""
        d = self.santa()
        if not d:
            return None
        on = {"ready": "Getting ready at the North Pole", "done": "Back at the North Pole", "there": f"At {d['at']['city']} now", "flying": f"On his way to {d.get('to', d['at'])['city']}"}[d["phase"]]
        return on + (f". He was here at {scenes.clock(d['comes'])}" if d["been"] else f". Here around {scenes.clock(d['comes'])}")

    def status(self):
        s = self.now or Screen("blank")
        return {"scene": s.key, "kind": s.kind, "held": self.held and self.held.key, "round": self.round(), "light": self.light(), "off": self.off(), "health": self.state.health, "settings": self.settings,
                "flights": self.load(os.path.join(DATA, "flights.json"), []), "flighty": self.flighty(), "stories": self.src.stories.asks, "aeroapi": self.src.airport.asks, "used": self.src.airport.used(),
                "santa": self.where_santa(), "airport": {k: self.src.airport.here[k] for k in ("code", "name", "city")},
                "walls": [{k: l[k] for k in ("version", "signal", "since", "free", "low")} for l in self.links.values()],
                "live": {"alert": len(self.watches()), "forecast": len(self.outlook()), "game": len(self.games()), "live": sum(g["phase"] == "live" for g in self.games()), "overhead": len(self.state.planes), "playing": len(self.state.sessions), "board": [sum(c["rank"] == k for c in self.state.cards) for k in (0, 1, 2)], "tracked": len(self.state.people)},
                "seen": self.src.store.counts(), "people": [{k: p.get(k) for k in ("who", "number", "part", "lands", "status", "day")} for p in self.state.people]}

    async def tell(self):
        self.wake()
        text = json.dumps(self.status())
        for ws in list(self.watchers):
            try:
                await ws.send_str(text)
            except (ConnectionError, RuntimeError):
                self.watchers.discard(ws)


STARTS = {"0": "unknown", "1": "power on", "3": "restart", "4": "crash", "5": "stuck", "6": "stuck", "7": "stuck", "9": "POWER TOO LOW"}
wall = None
FADE = 1.0    # seconds a real wall takes to get from one brightness to another


class Fade:
    """The brightness a real wall has been told, on its way to the one it should have."""
    def __init__(self):
        self.level = self.start = self.goal = None
        self.since = 0

    def to(self, goal, t):
        if self.level is None:               # a wall that has just connected goes straight there
            self.level = self.start = self.goal = goal
        elif goal != self.goal:
            self.start, self.goal, self.since = self.level, goal, t
        if self.level != self.goal:
            self.level = round(self.start + (self.goal - self.start) * min(1, (t - self.since) / FADE))
        return self.level

    def busy(self):
        return self.level != self.goal


routes = web.RouteTableDef()


def ours(host, own=()):
    """Whether we go by this name. Any site can point its own name at our address and then read everything here through a visitor's browser.
    It can't do that with a plain address, a name without dots or the endings kept for home networks. Every other name has to be in config.json."""
    name = re.sub(r":\d+$", "", host.strip().lower()).rstrip(".")
    try:
        ipaddress.ip_address(name.strip("[]"))
        return True
    except ValueError:
        pass
    if not re.fullmatch(r"[a-z0-9_-]+(\.[a-z0-9_-]+)*", name):
        return False
    return "." not in name or name.endswith((".local", ".lan", ".home", ".internal", ".home.arpa")) or name in [str(o).lower() for o in own]


@web.middleware
async def guard(request, handler):
    """Changes must come from our own page, not from another site open in the same browser."""
    if not ours(request.host, wall.cfg.get("hosts") or ()):
        raise web.HTTPForbidden(text='The wall doesn\'t know itself by this name. If it is yours, add it to config.json, like "hosts": ["wall.example.com"], and restart.\n')
    if request.method not in ("GET", "HEAD") and request.headers.get("X-Wall") != "1":
        raise web.HTTPForbidden()
    r = await handler(request)
    if not isinstance(r, web.WebSocketResponse):
        r.headers.setdefault("Cache-Control", "no-cache")
    return r


@routes.get("/")
async def page(request):
    return web.FileResponse(os.path.join(os.path.dirname(__file__), "static", "index.html"))


@routes.get("/healthz")
async def healthz(request):
    if not wall.well():
        return web.Response(status=503, text=f"no picture for {int(wall.still())} s")
    return web.Response(text="ok")


@routes.get("/frame")
async def frame(request):
    """One picture, 128x64, RGB565 low byte first."""
    return web.Response(body=wall.frame, content_type="application/octet-stream", headers={"X-Light": str(wall.light())})


@routes.get("/wall")
async def wall_link(request):
    """The real wall listens here for as long as it is on. It gets every change the moment it is drawn."""
    q = request.query
    name = re.sub(r"\W", "", q.get("id", ""))[:12]
    if not name:
        raise web.HTTPBadRequest()
    number = lambda k: int(q[k]) if re.fullmatch(r"-?\d{1,9}", q.get(k, "")) else 0
    link = {"version": q.get("v", "")[:20], "signal": number("rssi"), "since": time.time(), "free": number("heap"), "low": 0, "wake": asyncio.Event()}
    starts = [STARTS.get(c, c) for c in re.sub(r"[^0-9a-f]", "", q.get("starts", ""))[:24]]
    print(f"wall {name} connected: version {link['version']}, signal {link['signal']}, {number('heap')} bytes free, starts since last time: {', '.join(starts) or 'none'}", flush=True)
    r = web.StreamResponse(headers={"Content-Type": "application/octet-stream"})
    await r.prepare(request)
    line = request.transport.get_extra_info("socket")
    line.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32768)            # little in the pipe, so a slow wall skips pictures instead of lagging
    line.setsockopt(socket.IPPROTO_TCP, socket.TCP_USER_TIMEOUT, 20000)    # notice an unplugged wall
    request.transport.set_write_buffer_limits(0)
    old, wall.links[name] = wall.links.get(name), link
    if old:
        old["wake"].set()
    await wall.tell()
    has, light, offered, told = None, None, None, 0
    fade = Fade()
    try:
        while wall.links.get(name) is link:
            link["wake"].clear()
            out = b""
            level = fade.to(wall.light(), time.monotonic())
            if level != light:
                light = level
                out += feed.light(light)
            if time.time() - told >= 5:
                told = time.time()
                out += feed.clock(told, time.localtime(told).tm_gmtoff)
                new = wall.newest()
                if new and new["version"] not in (link["version"], offered):
                    offered = new["version"]
                    out += feed.offer(new["version"], new["sha256"], new["size"])
            # the page goes on showing what would be up. A wall on its way down keeps the picture it has
            now = wall.frame if not wall.off() else has if light and has is not None else DARK
            out += feed.picture(has, now)
            has = now
            if out:
                await r.write(out)
            try:
                await asyncio.wait_for(link["wake"].wait(), 0.04 if fade.busy() else 5)
            except asyncio.TimeoutError:
                pass
    except (ConnectionError, RuntimeError):
        pass
    finally:
        if wall.links.get(name) is link:
            del wall.links[name]
            await wall.tell()
        print(f"wall {name} left after {int(time.time() - link['since'])} s, last signal {link['signal']}, least memory {link['low'] or 'unknown'}", flush=True)
    return r


@routes.get("/alive")
async def alive(request):
    """Every few minutes the real wall says how it is doing. While it listens on /wall it can't say anything there."""
    link = wall.links.get(request.query.get("id", ""))
    if link:
        for k, name in (("signal", "rssi"), ("free", "heap"), ("low", "low")):
            if re.fullmatch(r"-?\d{1,9}", request.query.get(name, "")):
                link[k] = int(request.query[name])
    return web.Response(text="ok")


@routes.get("/firmware.bin")
async def firmware(request):
    if not wall.newest():
        raise web.HTTPNotFound()
    return web.FileResponse(os.path.join(DATA, "firmware", "wall.bin"))


@routes.get("/api/status")
async def status(request):
    return web.json_response(wall.status())


@routes.get("/ws")
async def ws(request):
    origin = request.headers.get("Origin")
    if origin and origin.split("://")[-1] != request.host:
        raise web.HTTPForbidden()
    s = web.WebSocketResponse(heartbeat=25, max_msg_size=1024)
    await s.prepare(request)
    await s.send_str(json.dumps(wall.status()))
    await s.send_bytes(wall.frame)
    wall.watchers.add(s)
    try:
        async for m in s:
            if m.type == WSMsgType.ERROR:
                break
    finally:
        wall.watchers.discard(s)
    return s


@routes.post("/api/show/{name}")
async def show(request):
    name = request.match_info["name"]
    lib = [x for x in wall.src.library if x["logo"].startswith("tv:")]   # the samples are episodes
    shots = samples.make(name, random.sample(lib, min(3, len(lib))) if lib else (), wall.src.stories.shelf[:3], wall.src.airport.here["code"])
    if not shots:
        raise web.HTTPNotFound()
    for _, d in shots:
        d.update(wall.wishes() if name == "santa" else {})
        key = d.get("logo") or ""
        if key.startswith("airline:"):
            try:
                await wall.src.airline(key[8:])
            except Exception:
                pass
    wall.queue = shots
    if wall.now and wall.now.kind == "sample":
        wall.now.until = 0
    return web.json_response({"ok": True})


@routes.post("/api/settings")
async def settings(request):
    b, s = await request.json(), wall.settings
    before = s["power"], s["brightness"]
    for k, v in (b.get("show") or {}).items():
        if k in DEFAULTS["show"]:
            s["show"][k] = bool(v)
    for k, low, high in (("radius", 2, 40), ("brightness", 5, 100), ("stay", 5, 60), ("drive", 0, 180), ("curb", 0, 90)):
        if k in b:
            s[k] = max(low, min(high, int(b[k])))
    if "order" in b:
        s["order"] = order(b["order"])
    if "power" in b:
        s["power"] = bool(b["power"])
    if "off" in b:
        s["off"] = bool(b["off"])
    for k in ("off_from", "off_to"):
        if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", str(b.get(k))):
            s[k] = b[k]
    for k in ("snow", "lights"):
        if k in b:
            s[k] = bool(b[k])
    if "airport" in b:
        a = airport.find(b["airport"])
        if not a:
            return web.json_response({"error": "No airport with that code. Use the three letters, like BOS or LHR."}, status=400)
        s["airport"] = a["code"]
        wall.state.airport = {}
    if isinstance(b.get("names"), dict):
        s["names"] = {str(k)[:60]: str(v).strip()[:24] for k, v in list(b["names"].items())[:40] if str(v).strip()}
    wall.save(wall.path, s)
    wall.settled()
    if (s["power"], s["brightness"]) != before:
        wall.nudging = asyncio.create_task(wall.nudge())    # held, so the task isn't collected half way
    if "airport" in b:
        await wall.src.again("radar", "timetable")
    await wall.tell()
    return web.json_response(wall.status())


@routes.post("/api/stories")
async def stories(request):
    """The key for Stories. It goes in here and never comes out again."""
    wrong = await wall.src.stories.connect((await request.json()).get("key"))
    if wrong:
        return web.json_response({"error": wrong}, status=400)
    await wall.src.again("stories", "books")
    await wall.tell()
    return web.json_response(wall.status())


@routes.get("/api/airports")
async def airports(request):
    return web.json_response(airport.search(request.query.get("q", "")[:40]))


@routes.post("/api/aeroapi")
async def aeroapi(request):
    """The key for the airport's timetable, the same way."""
    wrong = await wall.src.airport.connect((await request.json()).get("key"))
    if wrong:
        return web.json_response({"error": wrong}, status=400)
    await wall.src.again("timetable")
    await wall.tell()
    return web.json_response(wall.status())


@routes.get("/api/people")
async def people(request):
    """Plex users, to give them the names the wall should use."""
    t = wall.cfg.get("tautulli")
    if not t:
        return web.json_response([])
    d = (await wall.src.get(t["url"] + "/api/v2", params={"apikey": t["key"], "cmd": "get_users"}))["response"]["data"]
    return web.json_response([{"user": u["username"], "name": wall.settings["names"].get(u["username"], ""), "plex": u.get("friendly_name")} for u in d if u.get("is_active") and u.get("username") not in ("Local", None)])


FLIGHT = re.compile(r"([A-Z]{2,3}|[A-Z]\d|\d[A-Z])\d{1,4}[A-Z]?")


def flight_and_day(text, date):
    """The number and the day as the page typed them, or the sentence to tell it what is wrong."""
    number = re.sub(r"[\s-]", "", str(text or "").upper())
    if not FLIGHT.fullmatch(number):
        return None, None, "That doesn't look like a flight number. Try something like DL225."
    try:
        return number, datetime.date.fromisoformat(str(date)), None
    except ValueError:
        return number, None, "Pick the day it leaves."


@routes.get("/api/flights/legs")
async def flight_legs(request):
    """The legs a flight number flies on a day, for the page to choose from, and the one it would follow."""
    number, day, wrong = flight_and_day(request.query.get("flight"), request.query.get("date"))
    if wrong:
        return web.json_response({"error": wrong}, status=400)
    try:
        options = await wall.src.legs_on(number, day)
    except Exception:
        return web.json_response({"error": "The route service didn't answer. Try again in a minute."}, status=502)
    if not options:
        return web.json_response({"error": f"No route found for {number}."}, status=404)
    now = time.time()
    return web.json_response({"legs": legs.say(options, now), "pick": legs.suggest(options, now), "timetable": any(o.get("departs") for o in options)})


@routes.post("/api/flights")
async def add_flight(request):
    b, path = await request.json(), os.path.join(DATA, "flights.json")
    who = str(b.get("who") or "").strip()[:24]
    if not who:
        return web.json_response({"error": "Who is flying?"}, status=400)
    number, day, wrong = flight_and_day(b.get("flight"), b.get("date"))
    if wrong:
        return web.json_response({"error": wrong}, status=400)
    try:
        options = await wall.src.legs_on(number, day)
    except Exception:
        return web.json_response({"error": "The route service didn't answer. Try again in a minute."}, status=502)
    if not options:
        return web.json_response({"error": f"No route found for {number}."}, status=404)
    want = b.get("leg")
    if isinstance(want, dict):
        chosen = next((o for o in options if (o["from"]["code"], o["to"]["code"]) == (want.get("from"), want.get("to"))), None)
        if not chosen:
            return web.json_response({"error": f"{number} doesn't fly {want.get('from')} to {want.get('to')} that day."}, status=400)
    elif len(options) > 1:
        now = time.time()
        return web.json_response({"error": f"{number} flies {len(options)} legs that day. Pick the one to follow.", "legs": legs.say(options, now), "pick": legs.suggest(options, now)}, status=409)
    else:
        chosen = options[0]
    flights = [f for f in wall.load(path, []) if f.get("date", "") >= str(datetime.date.today() - datetime.timedelta(days=7))]
    flights.append({"id": f"{int(time.time() * 1000):x}", "who": who, "flight": number, "date": str(day), "way": f"{chosen['from']['code']} to {chosen['to']['code']}", "from": chosen["from"], "to": chosen["to"], **({"departs": chosen["departs"]} if chosen.get("departs") else {}), **({"callsign": chosen["callsign"]} if chosen.get("callsign") else {})})
    wall.save(path, flights[-40:])
    await wall.src.people()
    await wall.tell()
    return web.json_response(wall.status())


@routes.delete("/api/flights/{id}")
async def drop_flight(request):
    path = os.path.join(DATA, "flights.json")
    wall.save(path, [f for f in wall.load(path, []) if f.get("id") != request.match_info["id"]])
    await wall.src.people()
    await wall.tell()
    return web.json_response(wall.status())


def watch(wall, done):
    """Runs beside everything else. When no picture comes any more, stop for good: Docker starts us again."""
    while not done.wait(5):
        if wall.still() > DEAD:
            print(f"no picture for {DEAD} seconds, starting over", flush=True)
            os._exit(1)


async def life(app):
    global wall
    wall = Wall()
    jobs, done = await wall.src.start() + [asyncio.create_task(wall.run())], threading.Event()
    threading.Thread(target=watch, args=(wall, done), daemon=True).start()
    yield
    done.set()
    for j in jobs:
        j.cancel()
    await wall.src.http.close()


def main():
    app = web.Application(middlewares=[guard], client_max_size=64 * 1024)
    app.add_routes(routes)
    app.cleanup_ctx.append(life)
    web.run_app(app, port=8770, access_log=None)


if __name__ == "__main__":
    main()
