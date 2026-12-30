"""python -m unittest tests.test_legs
One flight number, several legs in a day: choosing the leg for a flight to follow, and the leg of a plane overhead.
Fixtures: vrs_GJS4470.json and adsbdb_GJS4470.json are real answers (G74470 flies CVG-EWR-BGR). aeroapi_flights_G74470.json has the SHAPE
of FlightAware's answer but was written by hand (no key was at hand); re-record it when there is one."""
import asyncio, copy, datetime, json, os, tempfile, time, unittest
from unittest import mock

from app import legs
from app.geo import bearing
from app.sources import Sources
from tests.test_wall import BOS, source

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
load = lambda name: json.load(open(os.path.join(FIX, name)))
CVG, EWR, BGR = ({"code": c, "city": n, "lat": la, "lon": lo} for c, n, la, lo in (("CVG", "Cincinnati", 39.0488, -84.6678), ("EWR", "Newark", 40.6925, -74.1687), ("BGR", "Bangor", 44.8074, -68.8281)))
Z = lambda h, m=0: datetime.datetime(2026, 12, 29, h, m, tzinfo=datetime.timezone.utc).timestamp()
DAY = datetime.date(2026, 12, 29)
NOW = datetime.datetime(2026, 12, 29, 12, tzinfo=datetime.timezone.utc)


class Reply:
    def __init__(self, body, status=200): self.body, self.status = body, status
    async def __aenter__(self): return self
    async def __aexit__(self, *a): return False
    async def json(self, content_type=None): return self.body
    def raise_for_status(self):
        if self.status >= 400: raise __import__("aiohttp").ClientResponseError(None, (), status=self.status)


class Net:
    """Stands in for the internet: the answers recorded in fixtures, by address."""
    def __init__(self, aeroapi=None, aeroapi_status=200, one=False, only=None, schedules=None):
        self.asked, self.sent, self.aeroapi, self.aeroapi_status, self.one, self.only, self.schedules = [], [], aeroapi, aeroapi_status, one, only, schedules
    def get(self, url, **kw):
        self.asked.append(url); self.sent.append((url, kw.get("params")))
        if "/schedules/" in url: return Reply(self.schedules or {"scheduled": []})
        if "adsbdb" in url: return Reply(load("adsbdb_GJS4470.json"))
        if "vrs-standing-data" in url: return Reply({}, 404) if self.one else Reply(load("vrs_GJS4470.json"))
        if "aeroapi" in url:
            if self.only and not url.endswith("/" + self.only): return Reply({"flights": []})        # FlightAware knows the number by one name only
            return Reply(self.aeroapi or {}, self.aeroapi_status)
        return Reply({}, 404)


def wired(d, key=None, **net):
    s = source(d); s.http = Net(**net)
    s.airport.key = key
    s.airport.now = lambda: NOW           # the day the fixtures were made, so that "2 days ahead" does not move
    return s


class Pure(unittest.TestCase):
    def rows(self): return copy.deepcopy(load("aeroapi_flights_G74470.json")["flights"])

    def test_rows_become_options_in_time_order(self):
        o = legs.options(self.rows(), [[CVG, EWR], [EWR, BGR]])
        self.assertEqual([(x["from"]["code"], x["to"]["code"]) for x in o], [("CVG", "EWR"), ("EWR", "BGR")])
        self.assertEqual((o[0]["departs"], o[1]["lands"]), (Z(10, 5), Z(15, 10)))
        self.assertEqual([legs.state(x, Z(14)) for x in o], ["landed", "air"])
        self.assertEqual(o[0]["from"]["lat"], CVG["lat"])      # an airport the route knew keeps its own position

    def test_the_leg_that_matters_is_the_one_in_the_air(self):
        o = legs.options(self.rows(), [])
        self.assertEqual(legs.suggest(o, Z(14)), 1)

    def test_before_anything_flew_it_is_the_first_leg_still_to_come(self):
        rows = self.rows()
        for r in rows:
            for k in ("actual_out", "actual_off", "actual_on", "actual_in"): r[k] = None
        o = legs.options(rows, [])
        self.assertEqual(legs.suggest(o, Z(9)), 0)
        self.assertEqual(legs.suggest(o, Z(12, 20)), 0)         # just due in: it may still be landing
        self.assertEqual(legs.suggest(o, Z(12, 45)), 1)         # due in at 12:10 and nobody says it landed: it did

    def test_after_the_last_it_is_the_last_one_that_flew(self):
        rows = self.rows(); rows[1].update(actual_on="2026-12-29T15:02:00Z", actual_in="2026-12-29T15:08:00Z")
        self.assertEqual(legs.suggest(legs.options(rows, []), Z(18)), 1)

    def test_cancelled_is_never_suggested_and_nothing_known_means_ask(self):
        rows = self.rows(); rows[1]["cancelled"] = True
        o = legs.options(rows, [])
        self.assertEqual((legs.state(o[1], Z(9)), legs.suggest(o, Z(14))), ("cancelled", 0))
        for r in rows: r["cancelled"] = True
        self.assertIsNone(legs.suggest(legs.options(rows, []), Z(14)))
        plain = legs.plain([[CVG, EWR], [EWR, BGR]])
        self.assertEqual((len(plain), legs.suggest(plain, Z(14))), (2, None))

    def test_an_airport_nobody_knows_is_left_out_not_guessed(self):
        rows = self.rows(); rows[1]["destination"]["code_iata"] = "ZZZ"
        self.assertEqual(len(legs.options(rows, [])), 1)

    def test_the_page_gets_plain_words_and_codes(self):
        o = legs.options(self.rows(), [])
        said = legs.say(o, Z(14))
        self.assertEqual((said[1]["from"], said[1]["to"], said[1]["state"], said[1]["departs"]), ("EWR", "BGR", "air", Z(13, 48)))


class Overhead(unittest.TestCase):
    ROUTE = {"from": CVG, "to": EWR, "legs": [[CVG, EWR], [EWR, BGR]]}

    def test_near_the_shared_airport_the_way_it_points_decides(self):
        here = (41.5, -73.5)        # both legs pass for a plane over the Hudson valley
        self.assertEqual(Sources.leg(self.ROUTE, *here)["to"]["code"], "EWR")                   # no heading known: as before, the first
        self.assertEqual(Sources.leg(self.ROUTE, *here, 30000, track=bearing(*here, EWR["lat"], EWR["lon"]))["to"]["code"], "EWR")
        self.assertEqual(Sources.leg(self.ROUTE, *here, 30000, track=bearing(*here, BGR["lat"], BGR["lon"]))["to"]["code"], "BGR")

    def test_a_leg_that_only_one_fits_does_not_need_a_heading(self):
        self.assertEqual(Sources.leg(self.ROUTE, 42.4, -71.0, 30000, track=250)["to"]["code"], "BGR")


class Lookup(unittest.TestCase):
    def test_the_real_route_of_g74470(self):
        with tempfile.TemporaryDirectory() as d:
            r = asyncio.run(wired(d).route("G74470"))
            self.assertEqual([(a["code"], b["code"]) for a, b in r["legs"]], [("CVG", "EWR"), ("EWR", "BGR"), ("ORD", "GSP")])

    def test_without_a_key_the_legs_are_those_of_the_route_and_the_user_chooses(self):
        with tempfile.TemporaryDirectory() as d:
            s = wired(d); got = asyncio.run(s.legs_on("G74470", DAY))
            self.assertEqual([(x["from"]["code"], x["to"]["code"], x["departs"]) for x in got], [("CVG", "EWR", None), ("EWR", "BGR", None), ("ORD", "GSP", None)])
            self.assertFalse([u for u in s.http.asked if "aeroapi" in u])

    def test_with_a_key_the_legs_are_that_days_flights_and_cost_one_question(self):
        with tempfile.TemporaryDirectory() as d:
            s = wired(d, key="k" * 32, aeroapi=load("aeroapi_flights_G74470.json")); before = s.airport.used()
            got = asyncio.run(s.legs_on("G74470", DAY))
            self.assertEqual([(x["from"]["code"], x["to"]["code"]) for x in got], [("CVG", "EWR"), ("EWR", "BGR")])
            self.assertEqual(s.airport.used(), before + 1)
            asyncio.run(s.legs_on("G74470", DAY)); self.assertEqual(s.airport.used(), before + 1)        # the same question twice is asked once
            ask = next(u for u in s.http.asked if "aeroapi" in u); self.assertTrue(ask.endswith("/flights/G74470"), ask)       # the number as sold, not the call sign

    def test_a_regional_flight_sold_under_a_big_airlines_number(self):
        """AA3678 on Jan 5 is Envoy's ORD-BDL-ORD, but the route lists only know AAL3678 (a mainline flight, DFW-GRR). As seen on flightview."""
        with tempfile.TemporaryDirectory() as d:
            body = {"flights": []}
            for a, b in (("ORD", "BDL"), ("BDL", "ORD")):
                r = copy.deepcopy(load("aeroapi_flights_G74470.json")["flights"][1])
                r.update(ident_icao="ENY3678", ident_iata="AA3678", fa_flight_id=f"ENY3678-{a}", origin={"code_iata": a}, destination={"code_iata": b}, actual_off=None, actual_out=None, actual_on=None, actual_in=None)
                body["flights"].append(r)
            body["flights"][1]["scheduled_out"] = body["flights"][1]["estimated_out"] = "2026-12-29T17:27:00Z"
            s = wired(d, key="k" * 32, aeroapi=body, only="AA3678")
            got = asyncio.run(s.legs_on("AA3678", DAY))
            self.assertEqual([(x["from"]["code"], x["to"]["code"], x["callsign"]) for x in got], [("ORD", "BDL", "ENY3678"), ("BDL", "ORD", "ENY3678")])

    def test_a_day_beyond_the_flight_lookup_comes_from_the_airlines_schedules(self):
        """FlightAware's flight lookup stops 2 days ahead; AA3678 on 5 Jan 2027 (a week out) is in the published schedules, four questions."""
        with tempfile.TemporaryDirectory() as d:
            s = wired(d, key="k" * 32, schedules=load("aeroapi_schedules_AA3678.json")); before = s.airport.used()
            got = asyncio.run(s.legs_on("AA3678", datetime.date(2027, 1, 5)))
            self.assertEqual([(x["from"]["code"], x["to"]["code"], x["callsign"]) for x in got], [("ORD", "BDL", "ENY3678"), ("BDL", "ORD", "ENY3678")])    # a repeat and another day left out
            (url, params), = [u for u in s.http.sent if "aeroapi" in u[0]]
            self.assertIn("/schedules/", url); self.assertEqual(params, {"airline": "AA", "flight_number": 3678})
            self.assertEqual(s.airport.used(), before + 4)
            self.assertEqual(legs.suggest(got, NOW.timestamp()), 0)         # nothing flown yet: the first

    def test_tomorrow_is_still_the_flight_lookup_and_a_day_too_far_ahead_for_it_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            s = wired(d, key="k" * 32, aeroapi=load("aeroapi_flights_G74470.json")); asyncio.run(s.legs_on("G74470", DAY + datetime.timedelta(days=1)))
            self.assertTrue([u for u, _ in s.http.sent if "aeroapi" in u][0].endswith("/flights/G74470"))
            s2 = wired(d, key="k" * 32, aeroapi=load("aeroapi_flights_G74470.json")); asyncio.run(s2.legs_on("G74470", DAY + datetime.timedelta(days=3)))
            self.assertIn("/schedules/", [u for u, _ in s2.http.sent if "aeroapi" in u][0])

    def test_only_the_flights_that_leave_on_that_day(self):
        with tempfile.TemporaryDirectory() as d:
            body = load("aeroapi_flights_G74470.json"); extra = copy.deepcopy(body["flights"][1])
            for k, v in list(extra.items()):
                if isinstance(v, str) and v.startswith("2026-12-29"): extra[k] = v.replace("2026-12-29", "2026-12-31")
            extra["destination"]["code_iata"] = "PWM"; body["flights"].append(extra)
            s = wired(d, key="k" * 32, aeroapi=body)
            self.assertEqual([x["to"]["code"] for x in asyncio.run(s.legs_on("G74470", DAY))], ["EWR", "BGR"])

    def test_if_flightaware_fails_or_knows_nothing_the_route_answers(self):
        with tempfile.TemporaryDirectory() as d:
            for net in ({"aeroapi_status": 500}, {"aeroapi": {"flights": []}}):
                s = wired(d, key="k" * 32, **net); s.legs_cache = {}
                self.assertEqual(len(asyncio.run(s.legs_on("G74470", DAY))), 3, net)

    def test_a_follower_gets_the_leg_it_was_given_not_the_first(self):
        with tempfile.TemporaryDirectory() as d:
            s = wired(d); today = datetime.date.today()
            async def radar(path): return {"ac": [{"lat": 43.0, "lon": -71.5, "alt_baro": 30000, "gs": 420, "r": "N567GJ", "t": "E75L"}]}
            async def airline(i): return None
            s.radar, s.airline = radar, airline
            json.dump([{"id": "1", "who": "Sarah", "flight": "G74470", "date": str(today), "from": EWR, "to": BGR}], open(d + "/flights.json", "w"))
            asyncio.run(s.people()); p = s.state.people[0]
            self.assertEqual((p["from"]["code"], p["to"]["code"]), ("EWR", "BGR")); self.assertGreater(p["part"], .3)

    def test_an_old_entry_without_a_leg_finds_it_from_the_plane(self):
        with tempfile.TemporaryDirectory() as d:
            s = wired(d); today = datetime.date.today()
            async def radar(path): return {"ac": [{"lat": 43.0, "lon": -71.5, "alt_baro": 30000, "gs": 420, "r": "N567GJ", "t": "E75L", "track": 60}]}
            async def airline(i): return None
            s.radar, s.airline = radar, airline
            json.dump([{"id": "1", "who": "Sarah", "flight": "G74470", "date": str(today)}], open(d + "/flights.json", "w"))
            asyncio.run(s.people()); p = s.state.people[0]
            self.assertEqual((p["from"]["code"], p["to"]["code"]), ("EWR", "BGR"))

    def test_someone_is_not_overhead_on_another_leg_of_their_number(self):
        with tempfile.TemporaryDirectory() as d:
            s = source(d); s.state.people = [{"who": "Sarah", "callsign": "GJS4470", "number": "G74470", "from": EWR, "to": BGR}]
            plane = lambda to, hexid: {"hex": hexid, "callsign": "GJS4470", "reg": None, "type": "E75L", "miles": 2, "bearing": 10, "alt": 30000, "squawk": None, "military": False, "from": CVG, "to": to}
            s.notice(plane(EWR, "a"), False); self.assertEqual(s.state.alerts, [])
            s.notice(plane(BGR, "b"), False); self.assertEqual([a[1]["who"] for a in s.state.alerts], ["Sarah"])


class Endpoints(unittest.TestCase):
    def serve(self, d, steps, key=None, now=NOW, **net):
        from aiohttp.test_utils import TestClient, TestServer
        from app import server
        old, server.DATA = server.DATA, d
        self.addCleanup(setattr, server, "DATA", old)
        json.dump({"lat": 42.37, "lon": -70.97, "airport": BOS}, open(d + "/config.json", "w")); json.dump({}, open(d + "/settings.json", "w"))
        w = server.Wall(); w.src.http = Net(**net); w.src.airport.key = key
        if now: w.src.airport.now = lambda: now
        async def radar(path): return {}
        async def airline(i): return None
        w.src.radar, w.src.airline = radar, airline
        async def run():
            was, server.wall = server.wall, w
            app = server.web.Application(middlewares=[server.guard]); app.add_routes(server.routes)
            async with TestClient(TestServer(app)) as c:
                await steps(c, w)
            server.wall = was
        asyncio.run(run())

    HEAD = {"X-Wall": "1"}

    def test_the_page_can_ask_for_the_legs_of_a_day(self):
        async def steps(c, w):
            r = await c.get("/api/flights/legs?flight=g7%204470&date=2026-12-29"); got = await r.json()
            self.assertEqual((r.status, got["pick"], got["timetable"]), (200, 1, True))
            self.assertEqual([(x["from"], x["to"], x["state"]) for x in got["legs"]], [("CVG", "EWR", "landed"), ("EWR", "BGR", "air")])
            self.assertEqual((await c.get("/api/flights/legs?flight=nonsense&date=2026-12-29")).status, 400); self.assertEqual((await c.get("/api/flights/legs?flight=G74470&date=x")).status, 400)
        with tempfile.TemporaryDirectory() as d: self.serve(d, steps, key="k" * 32, aeroapi=load("aeroapi_flights_G74470.json"))

    def test_without_a_key_it_lists_the_route_and_has_no_favourite(self):
        async def steps(c, w):
            got = await (await c.get("/api/flights/legs?flight=G74470&date=2026-12-29")).json()
            self.assertEqual((len(got["legs"]), got["pick"], got["timetable"]), (3, None, False))
        with tempfile.TemporaryDirectory() as d: self.serve(d, steps)

    def test_following_a_number_with_several_legs_asks_which(self):
        async def steps(c, w):
            body = {"who": "Sarah", "flight": "G74470", "date": "2026-12-29"}
            r = await c.post("/api/flights", json=body, headers=self.HEAD); got = await r.json()
            self.assertEqual(r.status, 409); self.assertEqual(len(got["legs"]), 2); self.assertIn("leg", got["error"]); self.assertFalse(os.path.exists(d + "/flights.json"))
            r = await c.post("/api/flights", json={**body, "leg": {"from": "ZZZ", "to": "BGR"}}, headers=self.HEAD); self.assertEqual(r.status, 400)
            r = await c.post("/api/flights", json={**body, "leg": {"from": "EWR", "to": "BGR"}}, headers=self.HEAD); self.assertEqual(r.status, 200)
            f, = json.load(open(d + "/flights.json"))
            self.assertEqual((f["way"], f["from"]["code"], f["to"]["code"]), ("EWR to BGR", "EWR", "BGR")); self.assertEqual((f["to"]["lat"], f["to"]["city"]), (44.8074, "Bangor"))
            self.assertEqual(f["departs"], Z(13, 48))          # when it was due to leave, for the days that FlightAware has no live answer for yet
        with tempfile.TemporaryDirectory() as d: self.serve(d, steps, key="k" * 32, aeroapi=load("aeroapi_flights_G74470.json"))

    def test_the_real_call_sign_is_kept_and_used_to_find_the_plane(self):
        noon = datetime.datetime.combine(datetime.date.today(), datetime.time(14), tzinfo=datetime.timezone.utc)
        async def steps(c, w):
            asked = []
            async def radar(path): asked.append(path); return {}
            w.src.radar = radar
            r = await c.post("/api/flights", json={"who": "Alex", "flight": "G74470", "date": str(datetime.date.today()), "leg": {"from": "EWR", "to": "BGR"}}, headers=self.HEAD); self.assertEqual(r.status, 200)
            f, = json.load(open(d + "/flights.json")); self.assertEqual(f["callsign"], "GJS4470")
            f["callsign"] = "ENY3678"; json.dump([f], open(d + "/flights.json", "w")); asked.clear()
            with mock.patch("time.time", return_value=noon.timestamp()): await w.src.people()          # 14:00 UTC, the leg is in the air
            self.assertEqual(asked, ["v2/callsign/ENY3678"])
        with tempfile.TemporaryDirectory() as d: self.serve(d, steps, key="k" * 32, now=noon, aeroapi=json.loads(json.dumps(load("aeroapi_flights_G74470.json")).replace("2026-12-29", str(datetime.date.today()))))

    def test_a_single_leg_needs_no_question(self):
        async def steps(c, w):
            r = await c.post("/api/flights", json={"who": "Sarah", "flight": "G74470", "date": "2026-12-29"}, headers=self.HEAD); self.assertEqual(r.status, 200)
            f, = json.load(open(d + "/flights.json")); self.assertEqual((f["way"], f["to"]["code"]), ("ORD to GSP", "GSP"))
        with tempfile.TemporaryDirectory() as d: self.serve(d, steps, one=True)
