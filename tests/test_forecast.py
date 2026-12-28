"""python -m unittest tests.test_forecast   (no network needed: the National Weather Service's answer was recorded into tests/fixtures)

Three kinds of test, like the alerts:
  Reading   - the answer in, three days out. Plain data, no clock, no server.
  Drawing   - the screen, checked by where its ink lands and what it says.
  OnTheWall - the real server logic: asking once, keeping the answer, going quiet when we stop hearing."""
import asyncio, copy, json, os, tempfile, time, unittest
import aiohttp
from app import forecast, samples, scenes
from app.draw import FAINT, H, W, Canvas
from app.logos import Logos
from tests import test_wall

HERE = os.path.dirname(__file__)
ANSWER = json.load(open(os.path.join(HERE, "fixtures", "nws_forecast.json")))
POINT = json.load(open(os.path.join(HERE, "fixtures", "nws_point.json")))


def at(text, zone="-05:00"):
    """A moment as seconds since 1970, from "2026-12-27 16:30" in Eastern time."""
    return forecast.times.parse(text.replace(" ", "T") + ":00" + zone).timestamp()


NOW = at("2026-12-27 16:30")        # the recording was made at 4:14 PM, a Sunday, with "This Afternoon" first
NIGHT = at("2026-12-27 19:00")      # the same recording after its first period is over: only "Tonight" is left of today


def shape(d):
    return [(x["label"], x["kind"], x["hi"], x["lo"], x["rain"]) for x in d]


def period(name, start, end, day, temp, words="Sunny", icon=None, chance=0):
    return {"name": name, "startTime": start, "endTime": end, "isDaytime": day, "temperature": temp, "temperatureUnit": "F", "shortForecast": words, "icon": icon,
            "probabilityOfPrecipitation": {"unitCode": "wmoUnit:percent", "value": chance}}


class Reading(unittest.TestCase):
    def test_three_days_each_with_its_high_its_nights_low_and_the_chance_of_rain(self):
        self.assertEqual(shape(forecast.days(ANSWER, NOW)), [("TODAY", "cloud", 49, 44, 1), ("MON", "rain", 53, 43, 100), ("TUE", "rain", 47, 35, 69)])

    def test_the_icon_comes_from_the_codes_of_the_service(self):
        self.assertEqual([x["sure"] for x in forecast.days(ANSWER, NOW)], [True, True, True])

    def test_today_has_no_high_once_its_daytime_is_over(self):
        today = forecast.days(ANSWER, NIGHT)[0]
        self.assertEqual((today["label"], today["hi"], today["lo"], today["rain"]), ("TODAY", None, 44, 45))
        self.assertEqual(shape(forecast.days(ANSWER, NIGHT))[1:], shape(forecast.days(ANSWER, NOW))[1:])      # the days after it don't change

    def test_a_clear_night_shows_the_moon_and_a_partly_cloudy_one_the_moon_behind_a_cloud(self):
        for code, kind in (("skc", "moon"), ("few", "moon"), ("sct", "moonpart"), ("ovc", "cloud"), ("rain", "rain")):
            d = {"properties": {"periods": [period("Tonight", "2026-12-27T18:00:00-05:00", "2026-12-28T06:00:00-05:00", False, 30, icon=f"https://api.weather.gov/icons/land/night/{code}?size=medium")]}}
            self.assertEqual(forecast.days(d, NIGHT)[0]["kind"], kind, code)

    def test_a_night_after_midnight_belongs_to_the_evening_before(self):
        d = {"properties": {"periods": [period("Overnight", "2026-12-28T01:00:00-05:00", "2026-12-28T06:00:00-05:00", False, 28), period("Monday", "2026-12-28T06:00:00-05:00", "2026-12-28T18:00:00-05:00", True, 40)]}}
        self.assertEqual([(x["label"], x["hi"], x["lo"]) for x in forecast.days(d, at("2026-12-28 00:30"))], [("TODAY", None, 28), ("MON", 40, None)])

    def test_a_morning_that_starts_before_six_is_still_its_own_day(self):
        d = {"properties": {"periods": [period("This Morning", "2026-12-28T05:00:00-05:00", "2026-12-28T18:00:00-05:00", True, 40), period("Tonight", "2026-12-28T18:00:00-05:00", "2026-12-29T06:00:00-05:00", False, 30)]}}
        self.assertEqual([(x["label"], x["hi"], x["lo"]) for x in forecast.days(d, at("2026-12-28 05:30"))], [("TODAY", 40, 30)])

    def test_no_more_than_three_days_and_fewer_when_that_is_all_there_is(self):
        self.assertEqual(len(forecast.days(ANSWER, NOW)), 3)
        short = copy.deepcopy(ANSWER); short["properties"]["periods"] = short["properties"]["periods"][:3]
        self.assertEqual([x["label"] for x in forecast.days(short, NOW)], ["TODAY", "MON"])
        self.assertEqual(forecast.days(ANSWER, at("2027-01-30 12:00")), [])       # all of it is in the past

    def test_every_code_has_its_icon_and_the_worst_weather_wins(self):
        for kind, codes in forecast.CODES.items():
            for code in codes.split():
                self.assertEqual(forecast.from_icon(f"https://api.weather.gov/icons/land/day/{code}?size=medium"), kind, code)
        icon = lambda path: forecast.from_icon(f"https://api.weather.gov/icons/land/day/{path}?size=medium")
        self.assertEqual((icon("sct/rain_showers,40"), icon("rain,80/rain,100"), icon("bkn/tsra,30"), icon("ovc/snow,50"), icon("sct,20/fog"), icon("skc/wind_skc")), ("rain", "rain", "bolt", "snow", "fog", "wind"))
        self.assertEqual((icon("sct"), icon("nonsense"), icon("nonsense/rain,20"), forecast.from_icon(None), forecast.from_icon("")), ("part", None, "rain", None, None))

    def test_the_words_stand_in_when_the_icon_is_missing_or_new(self):
        for words, kind in (("Sunny", "sun"), ("Mostly Sunny", "sun"), ("Mostly Clear", "sun"), ("Partly Sunny", "part"), ("Partly Cloudy", "part"), ("Mostly Cloudy", "cloud"), ("Cloudy", "cloud"),
                            ("Mostly Cloudy then Chance Light Rain", "rain"), ("Patchy Fog then Mostly Sunny", "fog"), ("Areas of Haze", "haze"), ("Smoke", "haze"), ("Breezy", "wind"),
                            ("Slight Chance Rain Showers then Snow Likely", "snow"), ("Freezing Rain", "snow"), ("Chance Thunderstorms", "bolt"), ("Rain And Snow Showers", "snow")):
            self.assertEqual(forecast.from_words(words), kind, words)
        self.assertEqual((forecast.from_words("Mostly Clear", dark=True), forecast.from_words("Partly Cloudy", dark=True), forecast.from_words("Rain", dark=True), forecast.from_words("")), ("moon", "moonpart", "rain", None))
        p = {"isDaytime": True, "icon": "https://api.weather.gov/icons/land/day/newcode?size=medium", "shortForecast": "Light Snow"}
        self.assertEqual(forecast.kind_of(p), ("snow", False))             # we know what it means, but the service's own code didn't say
        self.assertEqual(forecast.kind_of({"isDaytime": True}), ("cloud", False))
        self.assertEqual(forecast.kind_of({"isDaytime": False}), ("moon", False))

    def test_no_chance_of_rain_given_means_none(self):
        p = period("Today", "2026-12-28T06:00:00-05:00", "2026-12-28T18:00:00-05:00", True, 40); p["probabilityOfPrecipitation"] = {"unitCode": "wmoUnit:percent", "value": None}
        self.assertEqual(forecast.days({"properties": {"periods": [p]}}, at("2026-12-28 07:00"))[0]["rain"], 0)

    def test_nonsense_never_breaks_it(self):
        for junk in (None, {}, {"properties": None}, {"properties": {"periods": None}}, {"properties": {"periods": [None, 3, "x", {}]}},
                     {"properties": {"periods": [{"startTime": "soon", "endTime": "later", "temperature": 3}]}},
                     {"properties": {"periods": [{"startTime": "2026-12-28T06:00:00-05:00", "endTime": "2026-12-28T18:00:00-05:00", "temperature": "warm"}]}}):
            self.assertEqual(forecast.days(junk, NOW), [], junk)


class Drawing(unittest.TestCase):
    def draw(self, days, t=3):
        said, c = [], Canvas(); real = c.text
        c.text = lambda x, y, text, *a, **k: said.append(text) or real(x, y, text, *a, **k)
        with tempfile.TemporaryDirectory() as d:
            scenes.draw("forecast", c, t, {"now": NOW, "days": days}, Logos(d))
        return c, said

    def test_it_says_the_day_the_high_the_low_and_the_chance_of_rain(self):
        _, said = self.draw(forecast.days(ANSWER, NOW))
        self.assertEqual(said, ["Forecast", "TODAY", "49", "44", "1%", "MON", "53", "43", "100%", "TUE", "47", "35", "69%", "11:44"[:0] + scenes.clock(NOW)[:-3]])

    def test_after_dark_today_shows_only_the_low(self):
        _, said = self.draw(forecast.days(ANSWER, NIGHT))
        self.assertEqual(said[:4], ["Forecast", "TODAY", "44", "45%"])

    def test_nothing_runs_over_into_the_next_column_whatever_the_temperature(self):
        for hi, lo in ((105, 78), (112, 96), (199, -99), (-12, -23), (-4, -12), (100, 100), (0, 0), (8, -6), (None, -118), (-118, None)):
            c, _ = self.draw([{"label": "WED", "kind": "rain", "hi": hi, "lo": lo, "rain": 100}] * 3)
            for x in (43, 86):
                for y in range(12, H):
                    self.assertIn(c.img.getpixel((x, y)), ((0, 0, 0), FAINT), (hi, lo, x, y))

    def test_the_title_leaves_the_corner_to_the_time(self):
        self.assertLess(2 + scenes.width("Forecast", scenes.SMALL), scenes.TOP)
        c, _ = self.draw(forecast.days(ANSWER, NOW))
        self.assertTrue(c.img.crop((scenes.TOP, 0, W, 10)).getbbox())       # and the time is there

    def test_every_kind_of_weather_draws_something_and_never_the_same_as_another(self):
        seen = {}
        for kind in forecast.ORDER:
            c = Canvas(); scenes._sky(c, kind, 20, 31); box = c.img.getbbox()
            self.assertTrue(box, kind); self.assertLessEqual((box[3] - box[1]), 16, kind); self.assertLessEqual((box[2] - box[0]), 20, kind)
            self.assertNotIn(c.img.tobytes(), seen, kind); seen[c.img.tobytes()] = kind
        c = Canvas(); scenes._sky(c, "nonsense", 20, 31); self.assertTrue(c.img.getbbox())       # and a kind we never heard of is a cloud
        self.assertEqual(c.img.tobytes(), next(k for k, v in seen.items() if v == "cloud"))

    def test_the_icons_leave_room_above_and_below(self):
        for kind in forecast.ORDER:
            c = Canvas(); scenes._sky(c, kind, 20, 31); box = c.img.getbbox()
            self.assertGreaterEqual(box[1], 20, kind); self.assertLessEqual(box[3], 38, kind)       # under the day's name, above the temperatures

    def test_a_still_picture(self):
        self.assertFalse(self.draw(forecast.days(ANSWER, NOW))[0].moving)

    def test_odd_data_still_draws(self):
        day = {"label": "x" * 40, "kind": "rain", "hi": 1.5, "lo": "x" if False else 2.5, "rain": 55.5}
        for days in ({}, {"x": 1}, [], [{}], [{}, {}, {}, {}, {}], [{"label": None, "kind": None, "hi": None, "lo": None, "rain": None}], [day], [day] * 7, [{"hi": 40}, {"lo": 30}, {"rain": 3}]):
            c, _ = self.draw(days); self.assertTrue(c.img.getbbox(), days)

    def test_every_example_for_the_page_draws(self):
        shots = samples.make("forecast"); self.assertEqual(len(shots), 4)
        for scene, data in shots:
            c, said = self.draw(data["days"]); self.assertEqual(len([s for s in said if s.endswith("%")]), 3)


class OnTheWall(unittest.TestCase):
    """The wall's own side: asking the service, keeping the answer, and carrying on when it can't."""
    def wall(self, d, **settings):
        w, go = test_wall.InTurn.wall(self, d, **settings); w.clock = NOW; self.dir = d
        return w, go

    def hear(self, w, answer=None, **fail):
        """The wall's next look at the service."""
        self.asked = getattr(self, "asked", [])
        async def get(url, **kw):
            self.asked.append(url)
            if "/points/" in url:
                if fail.get("points"): raise aiohttp.ClientResponseError(None, (), status=503)
                return POINT
            if fail.get("status"): raise aiohttp.ClientResponseError(None, (), status=fail["status"])
            return ANSWER if answer is None else answer
        w.src.get = get
        return asyncio.run(w.src.three_days())

    def test_three_days_for_the_house_and_a_note_for_the_page(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False})
            self.assertEqual(w.outlook(), [])                                  # nothing heard yet
            self.assertEqual(self.hear(w), "3 days")
            self.assertEqual([x["label"] for x in w.outlook()], ["TODAY", "MON", "TUE"])
            self.assertEqual([s.data["days"][1]["kind"] for s in w.screens("forecast")], ["rain"])

    def test_the_place_is_asked_once_and_asked_again_when_the_wall_moves(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.hear(w); self.hear(w); self.hear(w)
            self.assertEqual([u.rsplit("/", 1)[-1] for u in self.asked], ["42.37,-70.97", "forecast", "forecast", "forecast"])
            self.assertEqual(json.load(open(d + "/forecast.json"))["point"], [42.37, -70.97])
            w.src.cfg["lat"] = 40.0; self.asked.clear(); self.hear(w)
            self.assertEqual([u.rsplit("/", 1)[-1] for u in self.asked], ["40.0,-70.97", "forecast"])

    def test_a_forecast_from_hours_ago_is_not_shown_and_the_old_one_is_kept_when_the_service_is_down(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.hear(w)
            w.clock += forecast.STALE - 1; self.assertEqual(len(w.outlook()), 3)
            w.clock += 2; self.assertEqual((w.outlook(), w.screens("forecast")), ([], []))        # we don't know any more
            w.clock = NOW + 60
            for fail in ({"status": 503}, {"status": 500}):
                with self.assertRaises(aiohttp.ClientResponseError): self.hear(w, **fail)
            with self.assertRaises(ValueError): self.hear(w, {"properties": {"periods": []}})       # an empty answer isn't taken for the truth
            self.assertEqual(len(w.state.forecast), 3)

    def test_the_service_moving_the_place_makes_the_wall_ask_again(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.hear(w)
            with self.assertRaises(aiohttp.ClientResponseError): self.hear(w, status=404)
            self.assertFalse(os.path.exists(d + "/forecast.json"))

    def test_an_icon_we_do_not_know_is_told_on_the_page(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); odd = copy.deepcopy(ANSWER)
            odd["properties"]["periods"][0]["icon"] = "https://api.weather.gov/icons/land/day/brandnew?size=medium"
            self.assertEqual(self.hear(w, odd), "3 days, unknown icon: brandnew")

    def test_it_takes_its_turn_after_the_clock_and_goes_when_not_wanted(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, order=["home", "forecast"], stay=10, show={"airport": False}); self.hear(w)
            self.assertEqual(go(30), [("home", "", "l", 10), ("forecast", "", "l", 10), ("home", "", "l", 10)])
            w.settings["show"]["forecast"] = False; self.assertEqual(w.screens("forecast"), [])

    def test_the_page_says_how_many(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.assertEqual(w.status()["live"]["forecast"], 0); self.hear(w); self.assertEqual(w.status()["live"]["forecast"], 3)


if __name__ == "__main__":
    unittest.main()
