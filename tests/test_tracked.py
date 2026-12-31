"""python -m unittest tests.test_tracked
A followed flight added on the page: what the wall shows before it leaves (time, on time or late), in the air, after it lands (an hour), cancelled.
FlightAware's answer is the SHAPE of its documented one, built here from times relative to a fixed "now" (see tests/test_legs.py for the same caveat)."""
import asyncio, datetime, json, tempfile, time, unittest
from unittest import mock

from app import legs, scenes
from app.draw import Canvas
from tests.test_legs import Net, wired, load

BASE = datetime.datetime.combine(datetime.date.today(), datetime.time(12)).timestamp()       # noon today, so every time below is on today's date
ORD = {"code": "ORD", "city": "Chicago", "lat": 41.9786, "lon": -87.9048}
BDL = {"code": "BDL", "city": "Hartford", "lat": 41.9389, "lon": -72.6832}
M = 60


def iso(offset): return None if offset is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(BASE + offset))


def row(out=-2400, **kw):
    """A flight from ORD to BDL scheduled to leave 40 minutes before BASE and fly 2 hours; each time can be moved or None'd by name."""
    t = {"scheduled_out": out, "estimated_out": out, "scheduled_off": out + 15 * M, "estimated_off": out + 15 * M, "scheduled_on": out + 135 * M, "estimated_on": out + 135 * M,
         "scheduled_in": out + 145 * M, "estimated_in": out + 145 * M, "actual_out": None, "actual_off": None, "actual_on": None, "actual_in": None}
    t.update({k: v for k, v in kw.items() if k in t})
    r = {k: iso(v) for k, v in t.items()}
    r.update(ident_icao="ENY3678", ident_iata="AA3678", fa_flight_id="ENY3678-1", cancelled=False, progress_percent=0, gate_origin=None, gate_destination=None, baggage_claim=None,
             origin={"code_iata": "ORD"}, destination={"code_iata": "BDL"})
    r.update({k: v for k, v in kw.items() if k not in t})      # progress_percent, gates and the like
    return r


class Live(unittest.TestCase):
    def test_before_it_leaves_on_time(self):
        d = legs.live(row(out=3600))
        self.assertEqual((d["departs"], d["late"], d["live"], "status" in d, "flying" in d), (BASE + 3600, 0, True, False, False))

    def test_before_it_leaves_late(self):
        d = legs.live(row(out=3600, estimated_out=3600 + 25 * M, estimated_in=3600 + 145 * M + 25 * M))
        self.assertEqual((d["departs"], d["late"]), (BASE + 3600 + 25 * M, 25))

    def test_left_the_gate_not_yet_up(self):
        d = legs.live(row(actual_out=-60))
        self.assertEqual((d["taxi"], d["departs"]), (True, BASE - 60)); self.assertNotIn("flying", d)

    def test_in_the_air_how_far_and_how_late_it_will_land(self):
        d = legs.live(row(actual_out=-2400, actual_off=-1500, estimated_in=-2400 + 145 * M + 30 * M, progress_percent=40))
        self.assertEqual((d["flying"], d["progress"], d["late"], d["lands"]), (True, 0.4, 30, BASE - 2400 + 175 * M))

    def test_landed_at_the_time_the_wheels_touched(self):
        d = legs.live(row(actual_out=-9000, actual_off=-8100, actual_on=-1800, actual_in=-1500, gate_destination="B6", baggage_claim="2"))
        self.assertEqual((d["status"], d["lands"], d["to_gate"], d["belt"]), ("landed", BASE - 1800, "B6", "2"))
        self.assertEqual(d["late"], round((-1500 - (-2400 + 145 * M)) / 60))

    def test_cancelled(self):
        r = row(); r["cancelled"] = True
        self.assertEqual(legs.live(r)["status"], "cancelled")

    def test_the_leg_among_the_flights_of_the_day(self):
        a, b = row(), row(); b["origin"], b["destination"] = {"code_iata": "BDL"}, {"code_iata": "ORD"}
        self.assertIs(legs.match([a, b], "BDL", "ORD"), b); self.assertIsNone(legs.match([a, b], "BDL", "BOS"))


class Following(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory(); self.addCleanup(self.d.cleanup)

    def run_people(self, rows, key="k" * 32, plane=None, at=0, departs=BASE - 2400, s=None, days=0):
        """The wall's follow of one flight at BASE + at, as `people()` would show it."""
        s = s or wired(self.d.name, key=key, aeroapi={"flights": rows}); today = datetime.date.today()
        s.airport.now = lambda: datetime.datetime.fromtimestamp(BASE + at, datetime.timezone.utc)
        async def radar(path): return {"ac": [plane] if plane else []}
        async def airline(i): return None
        s.radar, s.airline = radar, airline
        json.dump([{"id": "1", "who": "Alex", "flight": "AA3678", "date": str(today + datetime.timedelta(days=days)), "from": ORD, "to": BDL, "callsign": "ENY3678", "departs": departs}], open(self.d.name + "/flights.json", "w"))
        with mock.patch("time.time", return_value=BASE + at):
            asyncio.run(s.people())
        return s, (s.state.people or [None])[0]

    def test_before_it_leaves_its_time_and_how_late(self):
        s, p = self.run_people([row(out=3600, estimated_out=3600 + 25 * M, gate_origin="H11")], at=0)
        self.assertEqual((p["departs"], p["late"], p["live"], p["gate"], p.get("status"), p.get("part")), (BASE + 3600 + 25 * M, 25, True, "H11", None, None))

    def test_in_the_air_without_the_radar_it_uses_flightawares_progress_and_time(self):
        s, p = self.run_people([row(actual_out=-2400, actual_off=-1500, progress_percent=40)], at=0)
        self.assertEqual((p["part"], p["lands"]), (0.4, BASE - 2400 + 145 * M))

    def test_in_the_air_with_the_radar_flightawares_landing_time_still_wins(self):
        plane = {"lat": 41.95, "lon": -80.0, "alt_baro": 30000, "gs": 420, "r": "N567GJ", "t": "E75L"}
        s, p = self.run_people([row(actual_out=-2400, actual_off=-1500, progress_percent=40)], plane=plane, at=0)
        self.assertEqual((p["lands"], p["part"] > 0.4), (BASE - 2400 + 145 * M, True))      # the radar says where it is, FlightAware when it lands

    def test_landed_stays_for_an_hour_and_then_goes(self):
        landed = lambda: row(out=-9000, actual_out=-9000, actual_off=-8100, actual_on=-1800, actual_in=-1500)
        s, p = self.run_people([landed()], at=0)
        self.assertEqual((p["status"], p["lands"]), ("landed", BASE - 1800))
        s, p = self.run_people([landed()], at=29 * M)          # 59 minutes after it landed
        self.assertIsNotNone(p)
        s, p = self.run_people([landed()], at=31 * M)          # 61 minutes
        self.assertIsNone(p)

    def test_cancelled_is_shown_not_dropped_at_once(self):
        r = row(out=3600); r["cancelled"] = True
        self.assertEqual(self.run_people([r])[1]["status"], "cancelled")

    def test_it_asks_hourly_far_ahead_every_quarter_hour_near_and_never_after_landing(self):
        s, p = self.run_people([row(out=6 * 3600)], at=0); used = s.airport.used()
        s, p = self.run_people([row(out=6 * 3600)], at=30 * M, s=s); self.assertEqual(s.airport.used(), used)                     # 6 h off: not again within the hour
        s, p = self.run_people([row(out=6 * 3600)], at=61 * M, s=s); self.assertEqual(s.airport.used(), used + 1)
        s2, p = self.run_people([row(out=1800)], at=0); used = s2.airport.used()
        s2, p = self.run_people([row(out=1800)], at=10 * M, s=s2); self.assertEqual(s2.airport.used(), used)
        s2, p = self.run_people([row(out=1800)], at=16 * M, s=s2); self.assertEqual(s2.airport.used(), used + 1)
        s3, p = self.run_people([row(out=-9000, actual_out=-9000, actual_off=-8100, actual_on=-1800, actual_in=-1500)], at=0); used = s3.airport.used()
        s3, p = self.run_people([row(out=-9000, actual_out=-9000, actual_off=-8100, actual_on=-1800, actual_in=-1500)], at=20 * M, s=s3); self.assertEqual(s3.airport.used(), used)

    def test_a_flight_whose_landing_time_has_passed_is_not_called_landed_unless_flightaware_says_so(self):
        s, p = self.run_people([row(out=-3 * 3600, estimated_out=-3 * 3600, estimated_in=-3600)], at=0)
        self.assertIsNone(p.get("status"))

    def test_days_beyond_the_flight_lookup_cost_nothing_here(self):
        for days in (3, 9):
            s, p = self.run_people([row()], days=days, departs=BASE + days * 86400); used = s.airport.used()
            self.assertEqual((s.airport.used(), [u for u, _ in s.http.sent if "aeroapi" in u], p["live"], p["departs"]), (used, [], False, BASE + days * 86400))

    def test_without_a_key_it_still_shows_the_scheduled_time_and_claims_nothing_else(self):
        s, p = self.run_people([], key=None, at=0, departs=BASE + 3600)
        self.assertEqual((p["departs"], p["live"], p.get("late")), (BASE + 3600, False, None))

    def test_two_legs_of_one_number_it_follows_the_chosen_one(self):
        other = row(out=-9000, actual_out=-9000, actual_off=-8100, actual_on=-1800, actual_in=-1500); other["origin"], other["destination"] = {"code_iata": "BDL"}, {"code_iata": "ORD"}
        s, p = self.run_people([other, row(out=3600)], at=0)
        self.assertEqual((p.get("status"), p["departs"]), (None, BASE + 3600))


class Screen(unittest.TestCase):
    class Logos:
        def fit(self, *a, **k): return None

    def words(self, **kw):
        """Every piece of text the screen draws."""
        class Spy(Canvas):
            said = []
            def text(self, x, y, text, *a, **k): self.said.append(text); return super().text(x, y, text, *a, **k)
        c = Spy(); c.said = []
        scenes.draw("tracked", c, 0, {"who": "Alex", "number": "AA3678", "from": ORD, "to": BDL, "now": BASE, **kw}, self.Logos())
        return c.said

    def test_before_it_leaves(self):
        w = self.words(departs=BASE + 2400, late=25, live=True, gate="H11")
        self.assertIn(scenes.clock(BASE + 2400), w); self.assertIn("leaves in 40 min", w); self.assertIn("25 min late", w); self.assertNotIn("gate H11", w); self.assertNotIn("on time", w)
        self.assertIn("on time", self.words(departs=BASE + 2400, late=3, live=True))

    def test_left_the_gate_and_overdue(self):
        self.assertIn("Departing", self.words(departs=BASE - 120, taxi=True, live=True))
        w = self.words(departs=BASE - 120, live=True); self.assertIn("due to leave", w); self.assertNotIn("Departing", w)

    def test_in_the_air(self):
        w = self.words(part=.4, lands=BASE + 5400, live=True, alt=38000, speed=521, near="Cleveland, OH")
        self.assertIn("over Cleveland, OH", w); self.assertIn("lands in " + scenes.span(5400), w); self.assertNotIn("38,000 ft", w)

    def test_on_time_is_said_in_the_air_and_after_landing_too(self):
        self.assertIn("on time", self.words(part=.4, lands=BASE + 3600, live=True, late=2))
        self.assertIn("on time", self.words(status="landed", lands=BASE - 600, live=True, late=0))
        self.assertIn("12 min late", self.words(status="landed", lands=BASE - 600, live=True, late=12))
        self.assertNotIn("on time", self.words(status="cancelled", live=True)); self.assertIn("Cancelled", self.words(status="cancelled", live=True))

    def test_on_time_is_only_said_when_flightaware_said_so(self):
        self.assertNotIn("on time", self.words(departs=BASE + 3600, live=False))
        self.assertIn("on time", self.words(departs=BASE + 3600))            # Flighty's flights have no such flag and keep saying it

    def test_landed_says_when(self):
        w = self.words(status="landed", lands=BASE - 600, live=True, to_gate="B6")
        self.assertIn("Landed", w); self.assertIn("at " + scenes.clock(BASE - 600), w); self.assertNotIn("gate B6", w)
