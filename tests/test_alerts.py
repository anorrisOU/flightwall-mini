"""python -m unittest tests.test_alerts   (no network needed: the National Weather Service's answer was recorded into tests/fixtures)

Three kinds of test, from small to large:
  Reading  - the answer in, a list of alerts out. Plain data, no clock, no server.
  Drawing  - the screen, checked by what it says and what colour it is.
  OnTheWall - the real server logic: when an alert is news, when it gets its turn, what happens when we stop hearing."""
import asyncio, copy, json, os, tempfile, time, unittest
from app import alerts, samples, scenes
from app.draw import RED, AMBER, Canvas
from app.logos import Logos
from tests import test_wall

HERE = os.path.dirname(__file__)
ANSWER = json.load(open(os.path.join(HERE, "fixtures", "nws_active.json")))


def at(text, zone="-05:00"):
    """A moment as seconds since 1970, from "2026-12-26 20:30" in Eastern time."""
    return alerts.stamp(text.replace(" ", "T") + ":00" + zone)


NOW = at("2026-12-26 20:30")       # all of these tests happen at this moment; the clock is never asked
EVENTS = lambda found: sorted(a["event"] for a in found)


def edited(**changes):
    """The recorded answer with its first alert (the flood watch) changed, to try what the service might say tomorrow."""
    d = copy.deepcopy(ANSWER)
    d["features"][0]["properties"].update(changes)
    return d


class Reading(unittest.TestCase):
    def test_only_watches_and_warnings_that_are_in_force(self):
        # the recording holds a watch, two warnings, an advisory and a statement
        self.assertEqual(EVENTS(alerts.parse(ANSWER, NOW)), ["Flood Warning", "Flood Watch", "Winter Storm Warning"])

    def test_the_weather_ends_later_than_the_message(self):
        flood = next(a for a in alerts.parse(ANSWER, NOW) if a["event"] == "Flood Watch")
        self.assertEqual((flood["expires"], flood["until"], flood["starts"]), (at("2026-12-27 09:00"), at("2026-12-29 07:00"), at("2026-12-28 06:00")))
        self.assertEqual((flood["kind"], flood["name"], flood["id"], flood["office"]), ("Watch", "Flood", "flood-watch", "NWS Boston/Norton MA"))

    def test_a_message_that_is_over_is_gone(self):
        self.assertIn("Flood Watch", EVENTS(alerts.parse(ANSWER, at("2026-12-27 08:59"))))
        self.assertNotIn("Flood Watch", EVENTS(alerts.parse(ANSWER, at("2026-12-27 09:00"))))      # at the very second it expires

    def test_cancelled_and_test_messages_are_not_shown(self):
        for change in ({"messageType": "Cancel"}, {"status": "Test"}, {"status": "Exercise"}):
            self.assertNotIn("Flood Watch", EVENTS(alerts.parse(edited(**change), NOW)), change)

    def test_an_update_replaces_what_it_updates(self):
        d = edited(); newer = copy.deepcopy(d["features"][0]); newer["properties"].update(sent="2026-12-26T21:00:00-05:00", areaDesc="Suffolk")
        d["features"].append(newer)
        self.assertEqual([a["area"] for a in alerts.parse(d, NOW) if a["id"] == "flood-watch"], ["Suffolk"])
        d["features"].reverse()      # and it makes no difference which comes first
        self.assertEqual([a["area"] for a in alerts.parse(d, NOW) if a["id"] == "flood-watch"], ["Suffolk"])

    def test_a_missing_end_falls_back_to_the_message_expiring(self):
        flood = next(a for a in alerts.parse(edited(ends=None), NOW) if a["id"] == "flood-watch")
        self.assertEqual(flood["until"], flood["expires"])

    def test_nonsense_never_breaks_it(self):
        for junk in (None, {}, {"features": None}, {"features": [{}]}, {"features": [{"properties": None}]}, {"features": [{"properties": {"event": "Flood Watch"}}]},
                     {"features": [{"properties": {"event": "Watch", "expires": "2026-12-27T09:00:00-05:00"}}]}, {"features": [{"properties": {"event": "Flood Watch", "expires": "soon"}}]}):
            self.assertEqual(alerts.parse(junk, NOW), [], junk)

    def test_where_we_ask(self):
        self.assertEqual(alerts.url(42.3701234, -70.97), "https://api.weather.gov/alerts/active?point=42.3701,-70.9700&status=actual&message_type=alert,update")


class Priority(unittest.TestCase):
    def test_warnings_before_watches_then_severity_then_what_is_already_happening(self):
        found = alerts.parse(ANSWER, NOW)
        # both warnings have begun; the one that ends first comes first. The watch is for later, and it is only a watch
        self.assertEqual([a["event"] for a in alerts.in_force(found, NOW)], ["Winter Storm Warning", "Flood Warning", "Flood Watch"])
        mk = lambda id, kind, level, starts=None, until=9: {"id": id, "kind": kind, "level": level, "starts": starts, "until": until, "expires": NOW + 1}
        mixed = [mk("a", "Watch", "Extreme"), mk("b", "Warning", "Minor"), mk("c", "Warning", "Extreme"), mk("d", "Warning", "Extreme", starts=NOW + 99), mk("e", "Warning", "Unknown"), mk("f", "Warning", "Severe")]
        self.assertEqual("".join(a["id"] for a in alerts.in_force(mixed, NOW)), "cdfbea")      # a watch never outranks a warning, however extreme

    def test_what_has_expired_since_we_looked_drops_out(self):
        found = alerts.parse(ANSWER, NOW)
        self.assertEqual(len(alerts.in_force(found, NOW)), 3)
        self.assertEqual([a["event"] for a in alerts.in_force(found, at("2026-12-27 02:00"))], ["Flood Warning", "Flood Watch"])      # the winter storm ended at 1:00
        self.assertEqual(alerts.in_force(found, at("2026-12-27 12:00")), [])


class Drawing(unittest.TestCase):
    def setUp(self):
        os.environ["TZ"] = "America/New_York"; time.tzset()      # the screen says the time where the wall is, so the test must say where that is

    def draw(self, d, t=8):
        said, c = [], Canvas(); real = c.text
        c.text = lambda x, y, text, *a, **k: said.append(text) or real(x, y, text, *a, **k)
        with tempfile.TemporaryDirectory() as dir:
            scenes.draw("alert", c, t, {"now": NOW, **d}, Logos(dir))
        return c, said

    def test_how_long_in_words(self):
        self.assertEqual([scenes._stamp(at(x), NOW) for x in ("2026-12-26 21:00", "2026-12-26 21:30", "2026-12-27 07:00", "2026-12-29 07:00")], ["9 PM", "9:30 PM", "Sun 7 AM", "Tue 7 AM"])

    def test_a_watch_for_later_says_when_it_starts_and_one_in_force_says_when_it_ends(self):
        flood = next(a for a in alerts.parse(ANSWER, NOW) if a["id"] == "flood-watch")
        self.assertEqual(self.draw(flood)[1][:3], ["WATCH", "Flood", "Starts Mon 6 AM"])
        self.assertEqual(self.draw({**flood, "starts": NOW - 3600})[1][:3], ["WATCH", "Flood", "Until Tue 7 AM"])

    def test_a_warning_is_red_and_a_watch_amber(self):
        flood = next(a for a in alerts.parse(ANSWER, NOW) if a["id"] == "flood-watch")
        self.assertEqual(self.draw(flood)[0].img.getpixel((3, 3)), AMBER)
        self.assertEqual(self.draw({**flood, "kind": "Warning"})[0].img.getpixel((3, 3)), RED)

    def test_a_warning_flashes_at_first_and_then_keeps_still(self):
        w = {"kind": "Warning", "name": "Tornado", "until": NOW + 600}
        self.assertTrue(self.draw(w, 0)[0].moving); self.assertFalse(self.draw({**w, "kind": "Watch"}, 0)[0].moving)
        self.assertNotEqual(self.draw(w, 0)[0].img.getpixel((0, 30)), self.draw(w, 0.25)[0].img.getpixel((0, 30)))      # the frame blinks
        self.assertEqual(self.draw(w, 8)[0].img.getpixel((0, 30)), (0, 0, 0))

    def test_odd_alerts_still_draw(self):
        for d in ({}, {"kind": "Watch"}, {"kind": "Warning", "name": "Extremely Long Name For A Kind Of Weather Nobody Has Ever Heard About Before Today"},
                  {"kind": "Watch", "name": "Zoë ✓", "area": "x" * 500, "until": 9e9, "starts": 9e9}):
            c, _ = self.draw(d); self.assertTrue(c.img.getbbox(), d)


class OnTheWall(unittest.TestCase):
    """The server with a made-up clock. `go(n)` lets n seconds go by and tells which screens came up."""
    def setUp(self):
        os.environ["TZ"] = "America/New_York"; time.tzset()

    def wall(self, d, **settings):
        w, go = test_wall.InTurn.wall(self, d, **settings); w.clock = NOW
        return w, go

    def hear(self, w, answer):
        """The wall's next look at the service, with this answer."""
        async def get(url, **kw): return answer
        w.src.get = get
        return asyncio.run(w.src.watches())

    def test_a_watch_takes_its_turn_in_the_round(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, order=["alert", "home"], stay=10, show={"airport": False})
            self.hear(w, {"features": ANSWER["features"][:1]})                   # just the flood watch
            self.assertEqual(go(20), [("alert", "flood-watch", "l", 10), ("home", "", "l", 10)])

    def test_warnings_jump_ahead_of_the_round_the_most_urgent_first_and_stay_longer(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, order=["home", "alert"], stay=10, show={"airport": False})      # even with alerts put last on the page
            self.hear(w, ANSWER)
            seen = go(50 + 10 + 10)
            self.assertEqual(seen[:3], [("alert", "winter-storm-warning", "l", 20), ("alert", "flood-warning", "l", 20), ("home", "", "l", 10)])      # the watch waits for its turn
            self.assertEqual(seen[3], ("alert", "flood-watch", "l", 10))

    def test_the_first_look_is_not_news_but_a_new_warning_afterwards_is_news_once(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False}); first = w.src
            self.hear(w, ANSWER); self.assertEqual(w.state.alerts, [])               # what was there when we started isn't news
            self.assertEqual(len(w.watches()), 3)
            tornado = copy.deepcopy(ANSWER["features"][1]); tornado["properties"].update(event="Tornado Warning", severity="Extreme", expires="2026-12-26T21:00:00-05:00", ends="2026-12-26T21:00:00-05:00")
            more = {"features": ANSWER["features"] + [tornado]}
            self.hear(w, more); self.assertEqual([(a[0], a[1]["id"]) for a in w.state.alerts], [("alert", "tornado-warning")])
            self.hear(w, more); self.assertEqual(len(w.state.alerts), 1)              # and not again at every look
            self.assertEqual(w.watches()[0]["event"], "Tornado Warning")

    def test_news_makes_the_wall_jump_to_it_and_come_back(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, order=["home"], stay=30, show={"airport": False}); self.hear(w, {"features": []})
            go(5); self.assertEqual(w.now.key, "home")
            tornado = copy.deepcopy(ANSWER["features"][1]); tornado["properties"].update(event="Tornado Warning", severity="Extreme")
            self.hear(w, {"features": [tornado]})
            seen = go(15 + 3)
            self.assertEqual(seen[0], ("alert", "tornado-warning", "n", 15))

    def test_it_asks_only_for_nothing_when_we_have_not_heard_for_a_while(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False}); self.hear(w, ANSWER)
            self.assertEqual(len(w.watches()), 3)
            w.clock += alerts.STALE - 1; self.assertEqual(len(w.watches()), 3)
            w.clock += 2; self.assertEqual(w.watches(), [])               # it may be over, and we can't know: better nothing than something old
            self.assertEqual(w.screens("alert"), [])

    def test_a_warning_does_not_wait_for_its_turn(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False}); self.hear(w, ANSWER)
            first = w.urgent(w.clock); self.assertEqual((first.key, first.id, first.kind), ("alert", "winter-storm-warning", "live"))
            second = w.urgent(w.clock); self.assertEqual(second.id, "flood-warning")     # one at a time, the most urgent first
            self.assertIsNone(w.urgent(w.clock))                                       # the watch has to wait for its turn in the round, like anything else
            w.clock += alerts.EVERY - 1; self.assertIsNone(w.urgent(w.clock))
            w.clock += 1; self.assertEqual(w.urgent(w.clock).id, "winter-storm-warning")      # and then they come round again

    def test_it_can_be_switched_off(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False, "alert": False}); self.hear(w, ANSWER)
            self.assertEqual((w.screens("alert"), w.urgent(w.clock)), ([], None))
            more = {"features": ANSWER["features"] + [copy.deepcopy(ANSWER["features"][1])]}; more["features"][-1]["properties"]["event"] = "Tornado Warning"
            self.hear(w, more); self.assertEqual(w.state.alerts, [])               # no news either

    def test_the_page_can_show_an_example_of_each(self):
        self.assertEqual([d["name"] for _, d in samples.make("alert")], ["Flood", "Tornado", "Severe Thunderstorm", "Winter Storm"])


if __name__ == "__main__":
    unittest.main()
