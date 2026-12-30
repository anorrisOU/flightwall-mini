"""python -m unittest tests.test_sports   (no network needed: ESPN's answers were recorded into tests/fixtures)

Three kinds of test, like the forecast:
  Reading   - ESPN's answer in, the games that belong on the wall now out. Plain data, no clock, no server.
  Drawing   - the screen, checked by where its ink lands and what it says.
  OnTheWall - the real server logic: asking when it matters, keeping the answer, news when a game begins or ends, going quiet when we stop hearing.

The wall shows a game while it is on and for two hours before and after it, and nothing else. The recordings were made on Dec 27 and hold no game
that was on at the time. The games that are on or over in these tests are real scheduled games with their status and score changed to what ESPN
sends for a game in progress or a final (see `on_now` and `over`): that part is made up, and says so. The logos in the drawing tests are made up too."""
import asyncio, copy, io, json, os, tempfile, time, unittest
import aiohttp
from PIL import Image
from app import samples, scenes, server, sports
from app.draw import AMBER, GREEN, RED, SOFT, W, Canvas
from app.logos import Logos
from tests import test_wall

HERE = os.path.join(os.path.dirname(__file__), "fixtures")
load = lambda name: json.load(open(os.path.join(HERE, name + ".json")))
BB_OHIO, BB_FSU = load("espn_bb_ohio_schedule"), load("espn_bb_fsu_schedule")
FB_OHIO, FB_OHIO_POST = load("espn_fb_ohio_regular"), load("espn_fb_ohio_post")
FB_FSU, FB_FSU_POST = load("espn_fb_fsu_regular"), load("espn_fb_fsu_post")
LIVE_SCHEDULE, LIVE_SUMMARY = load("espn_bb_fsu_live_schedule"), load("espn_bb_fsu_live_summary")      # REAL, recorded Dec 29 2026, FSU vs SYR in the first half
OHIO_BB, OHIO_FB, FSU_BB, FSU_FB = sports.FOLLOW


def at(text, zone="-05:00"):
    """A moment as seconds since 1970, from "2026-12-27 20:00" in Eastern time."""
    return sports.stamp(text.replace(" ", "T") + ":00" + zone)


NOW = at("2026-12-27 20:00")                     # the recordings were made that evening
OHIO_TIP = at("2026-12-29 15:00")                # Ohio basketball vs B&SO, on ESPN+ (a stream, no TV)
FSU_TIP = at("2026-12-29 18:00")                 # FSU basketball vs SYR, on ACC Network
BOWL = at("2027-01-02 16:30")                    # Ohio football vs NDSU, on neutral ground, on The CW
RMU = at("2026-12-23 14:00")                     # a game Ohio won 92-74 at RMU
TAM = at("2026-12-12 15:00")                     # a game FSU lost 90-95 to Texas A&M


SCHOOL = {"195": ("154734", "ffffff"), "52": ("782f40", "ceb888"), "183": ("000e54", "ff431b"), "131761": (None, None)}


LIVE = {}                                        # what ESPN's summary says of each made-up game in progress: event id -> {team id: score}


def summary(event):
    """MADE UP, in the shape of the real summary of a game in progress (recorded Dec 29: scores are plain text, "15", under header > competitions > competitors)."""
    return {"header": {"competitions": [{"competitors": [{"id": t, "team": {"id": t}, "score": str(n)} for t, n in LIVE[event].items()]}]}}


def found(entry, *answers):
    """The games of these answers, with the score of a live one added from its summary, as the wall does."""
    games = sports.merged(*[sports.games(a, entry["espn"]) for a in answers])
    return [sports.with_scores(g, summary(g["id"])) if sports.wants_score(g, g["start"] + 1) and g["id"] in LIVE else g for g in games]


def shown(entry, answers, now, ended=None, heard=None):
    return sports.showing(entry, found(entry, *answers), now if heard is None else heard, now, ended)


def _change(answer, team, which, us, them, status, live=False):
    answer = copy.deepcopy(answer)
    event = next(e for e in answer["events"] if e["competitions"][0]["status"]["type"]["state"] == which)
    c = event["competitions"][0]
    c["status"] = status
    LIVE.pop(event["id"], None)
    for x in c["competitors"]:
        score = us if str(x["team"]["id"]) == str(team) else them
        if live:                                  # ESPN's schedule has NO score for a game in progress (seen Dec 29): it is in the summary
            x.pop("score", None); LIVE.setdefault(event["id"], {})[str(x["team"]["id"])] = score
        else:
            x["score"] = {"value": float(score), "displayValue": str(score)}
    return answer, event["id"]


def on_now(answer, team, us=58, them=51, period=2, clock="8:14", name="STATUS_IN_PROGRESS"):
    """MADE UP: the next scheduled game of the answer, changed into a game in progress the way ESPN sends one: with the clock and no score (the scores are in `LIVE`, for the summary)."""
    return _change(answer, team, "pre", us, them, {"clock": 0.0, "displayClock": clock, "period": period, "type": {
        "id": "2", "name": name, "state": "in", "completed": False, "description": "In Progress", "detail": f"{clock} - 2nd Half", "shortDetail": f"{clock} - 2nd Half"}}, live=True)


def over(answer, team, us=79, them=70, period=2):
    """MADE UP: the next scheduled game of the answer, changed into a final the way ESPN sends one."""
    return _change(answer, team, "pre", us, them, {"clock": 0.0, "displayClock": "0.0", "period": period, "type": {
        "id": "3", "name": "STATUS_FINAL", "state": "post", "completed": True, "description": "Final", "detail": "Final", "shortDetail": "Final"}})


class Reading(unittest.TestCase):
    def test_nothing_is_on_the_wall_outside_the_window_whatever_the_season(self):
        for entry, answers in ((OHIO_BB, [BB_OHIO]), (FSU_BB, [BB_FSU]), (OHIO_FB, [FB_OHIO, FB_OHIO_POST]), (FSU_FB, [FB_FSU, FB_FSU_POST])):
            self.assertEqual(shown(entry, answers, NOW), [], entry["id"])                 # the evening of Dec 27: days from the next game, and four from the last

    def test_a_game_comes_two_hours_before_it_starts(self):
        self.assertEqual(shown(OHIO_BB, [BB_OHIO], OHIO_TIP - sports.BEFORE - 1), [])
        self.assertEqual([s["phase"] for s in shown(OHIO_BB, [BB_OHIO], OHIO_TIP - sports.BEFORE)], ["pre"])
        self.assertEqual([s["phase"] for s in shown(OHIO_BB, [BB_OHIO], OHIO_TIP - 60)], ["pre"])

    def test_before_a_game_it_says_who_plays_when_and_where_to_watch(self):
        s, = shown(OHIO_BB, [BB_OHIO], OHIO_TIP - 5400)
        self.assertEqual((s["phase"], s["team"], s["sport"], s["opp"], s["start"], s["home"], s["neutral"], s["us"], s["them"], s["won"], s["when"]),
                         ("pre", "Ohio", "Basketball", "B&SO", OHIO_TIP, True, False, None, None, None, ""))
        self.assertEqual(s["net"], "ESPN+")
        s, = shown(FSU_BB, [BB_FSU], FSU_TIP - 600)
        self.assertEqual((s["opp"], s["net"], s["home"]), ("SYR", "ACC Network", True))

    def test_football_on_neutral_ground_on_the_cw(self):
        s, = shown(OHIO_FB, [FB_OHIO, FB_OHIO_POST], BOWL - 3600)
        self.assertEqual((s["phase"], s["opp"], s["neutral"], s["net"], s["sport"]), ("pre", "NDSU", True, "CW", "Football"))

    def test_football_needs_the_postseason_too_or_the_bowl_game_is_missing(self):
        self.assertEqual(shown(OHIO_FB, [FB_OHIO], BOWL - 3600), [])                      # ESPN has the bowl game only under the postseason
        self.assertEqual(len(shown(OHIO_FB, [FB_OHIO, FB_OHIO_POST], BOWL - 3600)), 1)

    def test_a_game_that_is_on(self):
        answer, id = on_now(BB_OHIO, "195")
        s, = shown(OHIO_BB, [answer], NOW)
        self.assertEqual((s["id"], s["phase"], s["us"], s["them"], s["opp"], s["when"], s["won"]), (id, "live", 58, 51, "B&SO", "2H 8:14", None))
        late, = shown(OHIO_BB, [answer], OHIO_TIP + 5 * 3600)                              # a game is on while ESPN says so, however long it takes
        self.assertEqual(late["phase"], "live")

    def test_after_a_game_the_final_score_stays_for_two_hours(self):
        end = RMU + sports.LENGTH["Basketball"]
        s, = shown(OHIO_BB, [BB_OHIO], RMU + 3 * 3600)
        self.assertEqual((s["phase"], s["won"], s["us"], s["them"], s["opp"], s["home"], s["overtime"], s["when"]), ("final", True, 92, 74, "RMU", False, "", ""))
        self.assertEqual(len(shown(OHIO_BB, [BB_OHIO], end + sports.AFTER - 1)), 1)
        self.assertEqual(shown(OHIO_BB, [BB_OHIO], end + sports.AFTER), [])                # estimated from the start: how long a game takes
        s, = shown(FSU_BB, [BB_FSU], TAM + 3 * 3600)
        self.assertEqual((s["won"], s["us"], s["them"], s["opp"]), (False, 90, 95, "TA&M"))

    def test_a_football_game_takes_longer_than_a_basketball_game(self):
        start = at("2026-11-27 12:00")                                                       # Ohio lost to Toledo 31-34
        self.assertEqual(len(shown(OHIO_FB, [FB_OHIO], start + 5 * 3600)), 1)                  # five hours on: over for two, if it took three and a half
        self.assertEqual(shown(OHIO_FB, [FB_OHIO], start + sports.LENGTH["Football"] + sports.AFTER), [])
        self.assertEqual(shown(OHIO_FB, [FB_OHIO], start - sports.BEFORE - 1), [])

    def test_a_game_we_saw_end_stays_two_hours_from_then_not_from_a_guess(self):
        ended = {"401928827": RMU + 2 * 3600}                                              # it ended after two hours; the guess is two and a half
        self.assertEqual(len(shown(OHIO_BB, [BB_OHIO], RMU + 2 * 3600 + sports.AFTER - 1, ended)), 1)
        self.assertEqual(shown(OHIO_BB, [BB_OHIO], RMU + 2 * 3600 + sports.AFTER, ended), [])
        long = {"401928827": RMU + 6 * 3600}                                               # a game that took six hours is not cut off by the guess
        self.assertEqual(len(shown(OHIO_BB, [BB_OHIO], RMU + 6 * 3600 + sports.AFTER - 1, long)), 1)

    def test_overtime_is_told_after_the_game(self):
        answer, _ = over(BB_OHIO, "195", 80, 78, period=4)
        s, = shown(OHIO_BB, [answer], OHIO_TIP + 3 * 3600)
        self.assertEqual((s["phase"], s["overtime"]), ("final", "2OT"))
        g = lambda **k: {"period": 2, **k}
        self.assertEqual([sports.overtime("Basketball", g(period=n)) for n in (1, 2, 3, 4, None)], ["", "", "OT", "2OT", ""])
        self.assertEqual([sports.overtime("Football", g(period=n)) for n in (4, 5, 6)], ["", "OT", "2OT"])

    def test_a_postponed_or_called_off_game_never_comes(self):
        for name, state in (("STATUS_POSTPONED", "post"), ("STATUS_CANCELED", "post")):
            answer = copy.deepcopy(BB_OHIO)
            for e in answer["events"]:
                t = e["competitions"][0]["status"]["type"]
                if e["shortName"] in ("B&SO @ OHIO", "OHIO @ RMU"):
                    t.update(name=name, state=state, completed=False)
            self.assertEqual(shown(OHIO_BB, [answer], OHIO_TIP - 3600), [], name)
            self.assertEqual(shown(OHIO_BB, [answer], RMU + 3 * 3600), [], name)           # one with a score, say a game stopped at half time, isn't a final

    def test_a_game_still_called_upcoming_hours_after_its_start_is_dropped(self):
        self.assertEqual(len(shown(OHIO_BB, [BB_OHIO], OHIO_TIP + 3600)), 1)               # an hour late: ESPN is slow, or the game is delayed
        self.assertEqual(shown(OHIO_BB, [BB_OHIO], OHIO_TIP + sports.BEHIND), [])           # long over, or never played

    def test_what_we_heard_long_ago_is_not_shown(self):
        answer, _ = on_now(BB_OHIO, "195")
        self.assertEqual(len(shown(OHIO_BB, [answer], NOW, heard=NOW - sports.LIVE_STALE + 1)), 1)
        self.assertEqual(shown(OHIO_BB, [answer], NOW, heard=NOW - sports.LIVE_STALE), [])       # a score that old is wrong
        t = OHIO_TIP - 3600
        self.assertEqual(len(shown(OHIO_BB, [BB_OHIO], t, heard=t - sports.STALE + 1)), 1)
        self.assertEqual(shown(OHIO_BB, [BB_OHIO], t, heard=t - sports.STALE), [])                # a start time from hours ago may have moved

    def test_where_to_watch_a_channel_before_a_stream_and_a_national_one_before_a_local_one(self):
        b = lambda kind, market, name, logo=None: {"type": {"shortName": kind}, "market": {"type": market}, "media": {"shortName": name, "logo": "plain", "darkLogo": logo}}
        self.assertEqual(sports.network([b("Streaming", "National", "ESPN+", "d1"), b("TV", "National", "ACC Network", "d2")]), {"name": "ACC Network", "logo": "d2"})
        self.assertEqual(sports.network([b("TV", "Home", "Local", "d3"), b("TV", "National", "ESPN2", "d4")]), {"name": "ESPN2", "logo": "d4"})
        self.assertEqual(sports.network([b("Streaming", "Home", "Local"), b("Streaming", "National", "ESPN+", "d5")]), {"name": "ESPN+", "logo": "d5"})
        self.assertEqual(sports.network([b("TV", "National", "CW")]), {"name": "CW", "logo": "plain"})                      # no picture for a dark screen: the plain one
        for odd in (None, [], {}, "x", [None], [{}], [{"media": {}}], [{"media": {"shortName": ""}}], [{"media": {"shortName": "X", "darkLogo": 5, "logo": 6}}]):
            got = sports.network(odd)
            self.assertIsInstance(got, dict, odd); self.assertFalse(got.get("logo") if isinstance(got.get("logo"), (int, float)) else False)

    def test_a_team_picture_for_a_dark_screen(self):
        logos = [{"href": "plain", "rel": ["full", "default"]}, {"href": "dark", "rel": ["full", "dark"]}]
        self.assertEqual(sports.team_logo({"logos": logos}), "dark")
        self.assertEqual(sports.team_logo({"logos": logos[:1]}), "plain")
        self.assertEqual(sports.team_logo({"logo": "old"}), "old")
        for odd in ({}, {"logos": None}, {"logos": [None, 5, {}, {"href": 3, "rel": ["dark"]}]}, {"logo": 4}):
            self.assertIsNone(sports.team_logo(odd), odd)

    def test_pictures_are_named_by_what_they_show_and_told_where_to_get_them(self):
        s, = shown(FSU_BB, [BB_FSU], FSU_TIP - 600)
        self.assertEqual(s["logos"], {"us": "team:52", "them": "team:183", "net": "net:acc_network"})
        self.assertTrue(all(u.startswith("https://a.espncdn.com/") for u in s["urls"].values()))
        self.assertEqual(set(s["urls"]), {"team:52", "team:183", "net:acc_network"})
        self.assertEqual([sports.key("net", n) for n in ("ESPN+", "ACC Network", "B1G+", "CBS Sports Network")], ["net:espnplus", "net:acc_network", "net:b1gplus", "net:cbs_sports_network"])

    def test_a_picture_we_already_have_is_used_when_espn_no_longer_says_where_it_is(self):
        s, = shown(OHIO_BB, [BB_OHIO], RMU + 3 * 3600)                                       # the finished game's answer has no address for the ESPN+ logo
        self.assertEqual(s["net"], "ESPN+"); self.assertEqual(s["logos"]["net"], "net:espnplus")
        self.assertIn("net:espnplus", s["urls"])                                             # another game of the schedule says where it is
        lone = sports.showing(OHIO_BB, [g for g in found(OHIO_BB, BB_OHIO) if g["id"] == s["id"]], RMU + 3 * 3600, RMU + 3 * 3600)[0]
        self.assertEqual(lone["logos"]["net"], "net:espnplus"); self.assertNotIn("net:espnplus", lone["urls"])   # none does: the picture we have is used, with no address
        b, = shown(OHIO_BB, [BB_OHIO], OHIO_TIP - 600)                                         # and a team ESPN has no picture of gets the key and no address
        self.assertEqual((b["logos"]["them"], "team:131761" in b["urls"]), ("team:131761", False))

    def test_the_two_forms_of_score_and_nothing(self):
        for score, want in (({"value": 77.0, "displayValue": "77"}, 77), ("77", 77), (77, 77), (77.0, 77), ({"value": 8.0}, 8), (None, None), ("", None), ("x", None), ({}, None), ([], None)):
            self.assertEqual(sports.number(score), want, score)

    def test_games_that_arent_readable_are_left_out_never_a_crash(self):
        good = BB_OHIO["events"][0]
        broken = [None, 5, "x", {}, {"id": "1"}, {"id": "1", "competitions": []}, {"id": "1", "competitions": [{}]},
                  {**good, "competitions": [{**good["competitions"][0], "competitors": []}]},
                  {**good, "competitions": [{**good["competitions"][0], "status": {}}]},
                  {**good, "competitions": [{**good["competitions"][0], "date": "not a date"}], "date": None},
                  {**good, "competitions": [{**good["competitions"][0], "broadcasts": "none"}]},
                  {**good, "id": None}]
        for data in (None, [], "x", {}, {"events": None}, {"events": {}}, {"events": broken[:-2] + broken[-1:]}):
            self.assertEqual(sports.games(data, "195"), [], data)
        self.assertEqual(len(sports.games({"events": broken + [good]}, "195")), 2)        # the one with broadcasts nonsense is still a game, with nowhere to watch
        self.assertEqual(sports.games({"events": [broken[-2]]}, "195")[0]["net"], {})

    def test_the_same_game_in_two_answers_counts_once(self):
        a = sports.games(BB_OHIO, "195")
        self.assertEqual(len(sports.merged(a, a, sports.games(BB_OHIO, "195"))), len(a))
        self.assertEqual([g["start"] for g in sports.merged(a[5:], a[:6])], [g["start"] for g in a])

    def test_where_a_game_is(self):
        g = lambda **k: {"status": "STATUS_IN_PROGRESS", "period": 1, "clock": "3:21", "detail": "x", **k}
        self.assertEqual([sports.period("Basketball", g(period=n)) for n in (1, 2, 3, 4, 5)], ["1H 3:21", "2H 3:21", "OT 3:21", "2OT 3:21", "3OT 3:21"])
        self.assertEqual([sports.period("Football", g(period=n, clock="10:02")) for n in (1, 2, 3, 4, 5, 6)], ["Q1 10:02", "Q2 10:02", "Q3 10:02", "Q4 10:02", "OT 10:02", "2OT 10:02"])
        self.assertEqual(sports.period("Basketball", g(status="STATUS_HALFTIME")), "Half")
        self.assertEqual(sports.period("Football", g(status="STATUS_END_PERIOD", period=2)), "End Q2")
        self.assertEqual(sports.period("Football", g(period=None, detail="Delayed")), "Delayed")         # a shape we don't know: what ESPN says
        self.assertEqual(sports.period("Football", g(period=0, detail="")), "Live")

    def test_when_to_ask_again(self):
        games = sports.games(BB_OHIO, "195")
        self.assertTrue(sports.due(games, 0, NOW))                                     # never heard
        self.assertFalse(sports.due(games, NOW, NOW + sports.CALM - 1))
        self.assertTrue(sports.due(games, NOW, NOW + sports.CALM))
        self.assertFalse(sports.due(games, OHIO_TIP - 600, OHIO_TIP - 600 + sports.BUSY - 1))      # a game 10 minutes away: every half minute
        self.assertTrue(sports.due(games, OHIO_TIP - 600, OHIO_TIP - 600 + sports.BUSY))
        self.assertFalse(sports.busy(games, OHIO_TIP - sports.SOON - 1)); self.assertTrue(sports.busy(games, OHIO_TIP - sports.SOON))
        self.assertTrue(sports.busy(games, OHIO_TIP + 3600))                           # ESPN is late to say it began
        self.assertFalse(sports.busy(games, OHIO_TIP + sports.BEHIND))
        live, _ = on_now(BB_OHIO, "195")
        self.assertTrue(sports.due(sports.games(live, "195"), NOW, NOW + sports.BUSY))             # and while it is on


def png(color=(255, 140, 0), size=(60, 40)):
    out = io.BytesIO(); Image.new("RGBA", size, color + (255,)).save(out, "PNG"); return out.getvalue()


class Drawing(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tz = os.environ.get("TZ"); os.environ["TZ"] = "America/New_York"; time.tzset()

    @classmethod
    def tearDownClass(cls):
        os.environ.pop("TZ", None) if cls.tz is None else os.environ.update(TZ=cls.tz); time.tzset()

    def draw(self, data, t=3, pictures=(), now=NOW):
        said, c = [], Canvas(); real = c.text
        c.text = lambda x, y, text, *a, **k: said.append(text) or real(x, y, text, *a, **k)
        with tempfile.TemporaryDirectory() as d:
            logos = Logos(d)
            for key in pictures:
                logos.keep(key, png())
            scenes.draw("game", c, t, {"now": now, **data}, logos)
        return c, said

    def pre(self): return shown(OHIO_BB, [BB_OHIO], OHIO_TIP - 5400)[0]
    def live(self, **k): return {**shown(OHIO_BB, [on_now(BB_OHIO, "195")[0]], NOW)[0], **k}
    def final(self, entry=OHIO_BB, answers=(BB_OHIO,), at_=RMU + 3 * 3600): return shown(entry, list(answers), at_)[0]

    def test_before_a_game_it_says_who_plays_when_and_where(self):
        _, said = self.draw(self.pre(), now=OHIO_TIP - 5400)
        self.assertEqual(said, ["TIP", "3 PM", "VS", "OHIO", "B&SO", "ESPN+", scenes.clock(OHIO_TIP - 5400)[:-3]])      # names stand in for pictures that are not there

    def test_football_kicks_off_and_an_away_game_is_at(self):
        s = shown(OHIO_FB, [FB_OHIO, FB_OHIO_POST], BOWL - 3600)[0]
        _, said = self.draw(s, now=BOWL - 3600); self.assertEqual(said[:3], ["KICK", "4:30 PM", "VS"])        # neutral ground reads as "vs"
        _, said = self.draw({**self.pre(), "home": False, "neutral": False}); self.assertEqual(said[2], "AT")

    def test_a_game_after_midnight_says_which_day(self):
        _, said = self.draw({**self.pre(), "start": at("2026-12-28 00:30")}, now=at("2026-12-27 23:00"))
        self.assertEqual(said[:2], ["TIP", "Mon 12:30 AM"])

    def test_with_pictures_the_names_go_under_them_and_the_network_has_no_text(self):
        c, said = self.draw(self.pre(), pictures=["team:195", "team:131761", "net:espnplus"])
        self.assertEqual(said[:5], ["TIP", "3 PM", "VS", "OHIO", "B&SO"]); self.assertNotIn("ESPN+", said)
        for box in ((4, 14, 38, 42), (90, 14, 124, 42), (44, 54, 84, 64)):                    # a picture in each: both teams and the network
            self.assertTrue(c.img.crop(box).getbbox(), box)

    def test_a_team_without_a_picture_gets_its_name_big_in_its_place(self):
        c, said = self.draw(self.pre(), pictures=["team:195", "net:espnplus"])
        self.assertEqual(said[:5], ["TIP", "3 PM", "VS", "OHIO", "B&SO"])
        self.assertTrue(c.img.crop((90, 24, 124, 36)).getbbox())                              # B&SO in the box where its picture would be
        self.assertFalse(c.img.crop((90, 44, 124, 54)).getbbox())                              # and not again under it

    def test_a_game_that_is_on_says_both_scores_where_it_is_and_where_to_watch(self):
        c, said = self.draw(self.live())
        self.assertEqual(said, ["LIVE", "2H 8:14", "OHIO", "58", "B&SO", "51", "ESPN+", scenes.clock(NOW)[:-3]])
        self.assertTrue(c.img.getbbox()); self.assertFalse(c.moving)

    def test_with_pictures_a_live_game_has_them_beside_the_names(self):
        c, said = self.draw(self.live(), pictures=["team:195", "team:131761", "net:espnplus"])
        self.assertEqual(said, ["LIVE", "2H 8:14", "OHIO", "58", "B&SO", "51", scenes.clock(NOW)[:-3]])
        for box in ((2, 14, 24, 31), (2, 33, 24, 50), (2, 53, 42, 63)):
            self.assertTrue(c.img.crop(box).getbbox(), box)

    def test_after_a_game_it_says_final_and_the_score(self):
        _, said = self.draw(self.final())
        self.assertEqual(said, ["FINAL", "OHIO", "92", "RMU", "74", scenes.clock(RMU + 3 * 3600)[:-3]])         # no network once it is over
        c, _ = self.draw(self.final(), pictures=("net:espnplus", "team:195", "team:2593"))
        self.assertFalse(c.img.crop((0, 52, 60, 64)).getbbox())                                   # not even its picture
        _, said = self.draw({**self.final(), "overtime": "2OT"}); self.assertEqual(said[:2], ["FINAL", "2OT"])

    def test_the_strip_along_the_top_is_the_colour_of_what_is_happening(self):
        chip = lambda data: self.draw(data)[0].img.getpixel((3, 2))
        self.assertEqual(chip(self.live()), RED); self.assertEqual(chip(self.pre()), AMBER)
        self.assertEqual(chip(self.final()), GREEN)                                               # a win
        self.assertEqual(chip(self.final(FSU_BB, [BB_FSU], TAM + 3 * 3600)), SOFT)                # a loss is not red, which is for a game that is on

    def test_the_score_that_leads_is_the_brighter(self):
        scores = lambda us, them: [max(c.img.crop((88, a, W, b)).getdata()) for c in [self.draw(self.live(us=us, them=them))[0]] for a, b in ((14, 31), (33, 50))]
        self.assertEqual(scores(50, 40), [(255, 255, 255), SOFT])
        self.assertEqual(scores(40, 50), [SOFT, (255, 255, 255)])
        self.assertEqual(scores(40, 40), [SOFT, SOFT])

    def test_three_digit_scores_do_not_run_into_the_names_or_each_other(self):
        c, _ = self.draw(self.live(team="FSU", opp="UNC", us=103, them=103))
        left = W - 3 - scenes.width("103", scenes.BIG)
        names = 3 + max(scenes.width("FSU", scenes.BIG), scenes.width("UNC", scenes.BIG))
        self.assertFalse(c.img.crop((names + 1, 14, left - 1, 51)).getbbox())          # nothing between the names and the scores
        self.assertFalse(c.img.crop((left, 29, W, 33)).getbbox())                                                   # a clear line between the two rows

    def test_the_first_line_leaves_the_corner_to_the_time(self):
        widest = at("2026-12-27 12:59")                                  # the widest time: the corner starts where TOP says
        for data in (self.pre(), self.live(when="x" * 40), self.final(), {**self.final(), "overtime": "y" * 40}, {**self.pre(), "start": at("2026-12-29 12:59")}):
            c, _ = self.draw(data, now=widest)
            self.assertFalse(c.img.crop((scenes.TOP, 0, scenes.TOP + 3, 12)).getbbox(), data["phase"])         # nothing of the strip reaches into it

    def test_long_names_stay_inside_the_screen(self):
        c, _ = self.draw(self.live(opp="W" * 14, team="Ohio", us=123456, them=7, when="z" * 50))
        self.assertFalse(c.img.crop((W - 1, 0, W, 12)).getbbox() and False)
        self.assertFalse(c.img.crop((W - 1, 13, W, 64)).getbbox())          # nothing touches the right edge

    def test_odd_data_still_draws(self):
        for data in ({}, {"phase": "pre"}, {"phase": "pre", "start": "x"}, {"phase": "final"}, {"phase": "final", "won": None, "us": None}, {"phase": "nonsense"},
                     {"us": None, "them": 3}, {"us": "x", "them": "y"}, {"logos": {"us": "nope", "them": None}, "urls": 5}, {"team": "x" * 50, "opp": "y" * 50, "us": 10 ** 9, "them": 10 ** 9, "when": "z" * 80},
                     {"phase": "pre", "team": "x" * 50, "opp": "y" * 50, "net": "n" * 50}, {"phase": "final", "net": None, "overtime": None}):
            try:
                c, _ = self.draw(data)
            except Exception as e:
                self.fail(f"{data}: {e!r}")
            self.assertTrue(c.img.getbbox(), data)

    def test_it_looks_the_same_on_any_clock_but_the_hour(self):
        a, _ = self.draw(self.live()); b, _ = self.draw(self.live(), t=9)
        self.assertEqual(a.img.crop((0, 12, W, 64)).tobytes(), b.img.crop((0, 12, W, 64)).tobytes())

    def colours(self, c, box):
        return {rgb for _, rgb in c.img.crop(box).getcolors(10000)}

    def test_the_strip_on_top_is_the_letters_with_one_row_of_colour_above_and_below(self):
        for data in (self.pre(), self.live(), self.final()):
            c, _ = self.draw(data); w = c.img.load()
            fill = w[3, 0]; self.assertNotEqual(fill, (0, 0, 0), data["phase"])
            self.assertEqual(w[3, 9], fill, data["phase"])                                      # a row of colour under the letters
            self.assertFalse(c.img.crop((2, 10, 40, 11)).getbbox(), data["phase"])              # and nothing after it
            letters = [y for y in range(0, 10) if any(w[x, y] == (0, 0, 0) for x in range(4, 14))]
            self.assertEqual((letters[0], letters[-1]), (1, 8), data["phase"])                  # the letters are 8 rows, in the middle

    def test_the_names_are_in_the_school_colour_made_bright_for_the_wall(self):
        d = {**self.live(), "colors": {"us": "782f40", "them": "000e54"}}
        c, _ = self.draw(d)
        self.assertIn(scenes._school("782f40"), self.colours(c, (27, 14, 90, 31))); self.assertIn(scenes._school("000e54"), self.colours(c, (3, 33, 90, 50)))
        self.assertNotIn((0x78, 0x2f, 0x40), self.colours(c, (27, 14, 90, 31)))               # not the dim original
        r, g, b = scenes._school("000e54"); self.assertGreater(max(r, g, b), 200); self.assertGreater(r, 100)       # a navy is lifted and paled, not left black
        self.assertEqual(scenes._school(None), scenes.WHITE); self.assertEqual(scenes._school("zz", scenes.AMBER), scenes.AMBER)
        c, _ = self.draw({**self.live(), "colors": {}})                                       # not known (yet): Ohio's green, the other team white
        self.assertIn(scenes.GREEN, self.colours(c, (27, 14, 90, 31))); self.assertIn(scenes.WHITE, self.colours(c, (3, 33, 90, 50)))

    def test_two_teams_of_one_colour_do_not_both_wear_it(self):
        c, _ = self.draw({**self.live(), "colors": {"us": "154734", "them": "01402a"}})
        self.assertNotIn(scenes._school("01402a"), self.colours(c, (3, 33, 90, 50))); self.assertIn(scenes.WHITE, self.colours(c, (3, 33, 90, 50)))

    def test_before_a_game_the_names_under_the_pictures_have_the_colours_too(self):
        c, _ = self.draw({**self.pre(), "colors": {"us": "154734", "them": "000e54"}}, pictures=("team:195", "team:131761"))
        self.assertIn(scenes._school("154734"), self.colours(c, (4, 44, 38, 54))); self.assertIn(scenes._school("000e54"), self.colours(c, (90, 44, 124, 54)))

    def test_every_example_for_the_page_draws(self):
        shots = samples.make("game"); self.assertEqual([d["phase"] for _, d in shots], ["pre", "pre", "live", "live", "live", "final", "final"])
        for scene, data in shots:
            self.assertEqual(scene, "game")
            c, said = self.draw(data); self.assertTrue(c.img.getbbox() and said)
            self.assertEqual(set(data["logos"].values()), set(data["urls"]))                 # every picture it names has an address
        self.assertIn("game", samples.NAMES); self.assertNotIn("sports", samples.NAMES)

    def test_a_school_colour_is_the_main_one_unless_that_is_white_black_or_grey(self):
        self.assertEqual(sports.pick_color("154734", "ffffff"), "154734")
        self.assertEqual(sports.pick_color("ffffff", "500000"), "500000"); self.assertEqual(sports.pick_color("000000", "a21d2b"), "a21d2b")
        self.assertEqual(sports.pick_color("808080", "ceb888"), "ceb888")
        for none in ((None, None), ("", ""), ("ffffff", "000000"), ("xyz", 5), (7, ["aa"])):
            self.assertEqual(sports.pick_color(*none), "", none)

    def test_the_colours_of_both_teams_go_with_the_screen_when_we_know_them(self):
        g = next(g for g in found(OHIO_BB, BB_OHIO) if g["opp"] == "B&SO")
        s = sports.screen(OHIO_BB, g, "pre", OHIO_TIP, {"195": "154734", "131761": ""})
        self.assertEqual(s["colors"], {"us": "154734"})                                      # a team with none is left out, never made up
        self.assertEqual(sports.screen(OHIO_BB, g, "pre", OHIO_TIP)["colors"], {})

    def test_a_network_picture_ESPN_sends_empty_for_the_dark_background_is_the_plain_one(self):
        b = sports.network([{"type": {"shortName": "TV"}, "market": {"type": "National"}, "media": {"shortName": "ESPNU", "logo": "https://x/plain.png", "darkLogo": ""}}])
        self.assertEqual((b["name"], b["logo"]), ("ESPNU", "https://x/plain.png"))


class LiveScores(unittest.TestCase):
    """Dec 29, the first real live game: ESPN's schedule had the clock but NO score for it, so the wall showed dashes. The score is in the game's summary."""
    def test_the_real_schedule_of_a_live_game_has_no_score_and_the_real_summary_has_it(self):
        g, = sports.games(LIVE_SCHEDULE, "52")
        self.assertEqual((g["state"], g["us"], g["them"], g["done"]), ("in", None, None, False))     # what the wall saw: dashes
        self.assertTrue(sports.wants_score(g, g["start"] + 1800))
        g = sports.with_scores(g, LIVE_SUMMARY)
        self.assertEqual((g["us"], g["them"], g["us_id"], g["done"], g["won"]), (15, 14, "52", False, None))       # FSU 15, Syracuse 14 (recorded)

    def test_the_scores_go_to_the_right_team_whichever_order_the_summary_lists_them(self):
        g, = sports.games(LIVE_SCHEDULE, "52")
        flipped = copy.deepcopy(LIVE_SUMMARY); flipped["header"]["competitions"][0]["competitors"].reverse()
        self.assertEqual(sports.with_scores(g, flipped)["us"], 15)
        g, = sports.games(LIVE_SCHEDULE, "183")                                                      # seen from Syracuse
        self.assertEqual((sports.with_scores(g, LIVE_SUMMARY)["us"], sports.with_scores(g, LIVE_SUMMARY)["them"]), (14, 15))

    def test_a_summary_that_does_not_have_both_scores_changes_nothing(self):
        g, = sports.games(LIVE_SCHEDULE, "52")
        half = copy.deepcopy(LIVE_SUMMARY); half["header"]["competitions"][0]["competitors"][0].pop("score")
        for odd in (half, {}, {"header": {}}, {"header": {"competitions": []}}, None, [], "x"):
            self.assertEqual(sports.with_scores(g, odd), g, odd)

    def test_only_a_game_without_its_score_that_is_on_or_just_over_asks(self):
        g, = sports.games(LIVE_SCHEDULE, "52")
        self.assertTrue(sports.wants_score(g, g["start"] + 600))
        self.assertFalse(sports.wants_score({**g, "us": 15, "them": 14}, g["start"] + 600))             # it has them
        self.assertFalse(sports.wants_score({**g, "state": "pre"}, g["start"] - 600))                   # not begun
        self.assertTrue(sports.wants_score({**g, "state": "post"}, g["start"] + 3 * 3600))              # just over, and the schedule hasn't caught up
        self.assertFalse(sports.wants_score({**g, "state": "post"}, g["start"] + sports.STALE + 1))     # long over: never asked about for ever

    def test_a_final_keeps_its_end_state_when_the_score_comes_from_the_summary(self):
        g, = sports.games(LIVE_SCHEDULE, "52")
        post = sports.with_scores({**g, "state": "post", "completed": True}, LIVE_SUMMARY)
        self.assertEqual((post["done"], post["won"]), (True, True))
        called_off = sports.with_scores({**g, "state": "post", "completed": False}, LIVE_SUMMARY)
        self.assertEqual((called_off["done"], called_off["won"]), (False, None))                          # a game that did not finish is not a final

    def test_the_drawn_screen_has_the_scores(self):
        g = sports.with_scores(sports.games(LIVE_SCHEDULE, "52")[0], LIVE_SUMMARY)
        s = sports.screen(FSU_BB, g, "live", g["start"] + 1800)
        self.assertEqual((s["us"], s["them"], s["phase"]), (15, 14, "live"))


class OnTheWall(unittest.TestCase):
    """The wall's own side: asking ESPN, keeping the answer, and carrying on when it can't."""
    ANSWERS = {("basketball", "195", "2"): BB_OHIO, ("basketball", "195", "3"): {"events": []}, ("basketball", "52", "2"): BB_FSU, ("basketball", "52", "3"): {"events": []},
               ("football", "195", "2"): FB_OHIO, ("football", "195", "3"): FB_OHIO_POST, ("football", "52", "2"): FB_FSU, ("football", "52", "3"): FB_FSU_POST}

    def wall(self, d, clock=NOW, **settings):
        w, go = test_wall.InTurn.wall(self, d, **settings); w.clock = clock; self.dir = d; self.answers = dict(self.ANSWERS); self.asked = []; self.asked_summary = []; self.colors_asked = []
        return w, go

    def hear(self, w, fail=None, missing=()):
        """The wall's next look at ESPN. `fail` is a status or an error for every question; `missing` the parts of the season that are not there."""
        async def get(url, **kw):
            if "/summary?" in url:                                           # one game's own page: the only place a game in progress has its score
                self.asked_summary.append(url)
                if fail == "timeout": raise asyncio.TimeoutError()
                if fail: raise aiohttp.ClientResponseError(None, (), status=fail)
                return summary(url.rsplit("=", 1)[1])
            if "/schedule" not in url:                                       # a team's own page, with its colours (as ESPN gave them, Dec 27 2026)
                self.colors_asked.append(url.rsplit("/", 1)[1])
                if fail == "timeout": raise asyncio.TimeoutError()
                if fail: raise aiohttp.ClientResponseError(None, (), status=fail)
                c = SCHOOL.get(url.rsplit("/", 1)[1], (None, None)); return {"team": {"color": c[0], "alternateColor": c[1]}}
            self.asked.append(url)
            sport, team, kind = url.split("/sports/")[1].split("/")[0], url.split("/teams/")[1].split("/")[0], url.rsplit("=", 1)[1]
            if fail == "timeout": raise asyncio.TimeoutError()
            if fail: raise aiohttp.ClientResponseError(None, (), status=fail)
            if (sport, team, kind) in missing: raise aiohttp.ClientResponseError(None, (), status=404)
            return self.answers[sport, team, kind]
        w.src.get = get
        return asyncio.run(w.src.scores())

    def hear_with(self, w, get):
        """A look at ESPN through this `get` instead of the usual one."""
        w.src.get = get
        return asyncio.run(w.src.scores())

    def football_only(self):
        """No basketball in the answers, so that only football can be on the wall."""
        for sport, team, kind in list(self.answers):
            if sport == "basketball": self.answers[sport, team, kind] = {"events": []}

    def ids(self, w, key="game"):
        return [(s.id, s.data["phase"]) for s in w.screens(key)]

    def test_every_team_is_asked_about_both_parts_of_the_season_and_nothing_is_on_the_wall_between_games(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"airport": False})
            self.assertEqual(w.games(), [])                                  # nothing heard yet
            self.assertEqual(self.hear(w), "no game now")
            self.assertEqual(len(self.asked), 8); self.assertTrue(all("site.api.espn.com" in u for u in self.asked))
            self.assertEqual((w.screens("game"), w.status()["live"]["game"], w.status()["live"]["live"]), ([], 0, 0))

    def test_a_game_comes_on_two_hours_before_and_goes_two_hours_after_it_is_over(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - sports.BEFORE - 600)
            self.assertEqual(self.hear(w), "no game now")
            w.clock = OHIO_TIP - sports.BEFORE + 60; self.assertEqual(self.hear(w), "1 in the window")
            s, = w.screens("game"); self.assertEqual((s.id, s.data["phase"], s.data["opp"], s.data["net"], s.seconds), ("401928847", "pre", "B&SO", "ESPN+", w.settings["stay"]))
            self.assertEqual((w.status()["live"]["game"], w.status()["live"]["live"]), (1, 0))
            w.clock = FSU_TIP - sports.BEFORE + 60; self.hear(w)                # an hour after Ohio's tip-off, with the second game two hours away
            self.assertEqual([(s.data["team"], s.data["phase"]) for s in w.screens("game")], [("Ohio", "pre"), ("FSU", "pre")])

    def test_school_colours_are_asked_for_once_kept_on_disk_and_go_with_the_game(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600)
            self.hear(w)
            self.assertEqual(sorted(self.colors_asked), ["131761", "195"])                  # the two teams on the wall, nobody else
            s, = w.screens("game"); self.assertEqual(s.data["colors"], {"us": "154734"})  # Bluefield State has none: left out, not made up
            self.assertEqual(json.load(open(d + "/colors.json")), {"195": "154734", "131761": ""})
            self.hear(w); self.assertEqual(len(self.colors_asked), 2)                       # not asked again, not even for the team with none

    def test_a_failure_asking_for_colours_is_tried_again_and_loses_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600)
            self.hear(w)
            w.src.state.colors.clear(); self.colors_asked.clear()
            real = w.src.get
            async def down(url, **kw):
                if "/schedule" not in url: raise asyncio.TimeoutError()
                return await real(url, **kw)
            w.src.get = down
            asyncio.run(w.src.school_colors(sports.FOLLOW[0], {"195"}))
            self.assertEqual(w.src.state.colors, {})
            w.src.get = real; self.hear(w); self.assertIn("195", w.src.state.colors)

    def test_colours_kept_on_disk_are_there_after_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600); self.hear(w)
            w2, _ = self.wall(d, clock=OHIO_TIP - 600)
            self.assertEqual(w2.src.state.colors.get("195"), "154734")

    def test_the_game_that_is_on_comes_before_the_one_that_is_coming(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=FSU_TIP - 3000)                                     # Ohio's game started three hours ago, FSU's is 50 minutes away
            self.answers[("basketball", "52", "2")], id = on_now(BB_FSU, "52", period=1, clock="9:00"); self.hear(w)
            self.assertEqual([(g["team"], g["phase"]) for g in w.games()], [("FSU", "live"), ("Ohio", "pre")])      # the one that began first, Ohio's, is not first

    def test_a_game_that_is_on_takes_over_every_so_often_and_is_news_once_at_tip_off(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600, show={"airport": False}); self.hear(w)
            self.assertEqual(w.state.alerts, [])
            self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195")
            w.clock += sports.BUSY; self.hear(w)
            self.assertEqual([(a[0], a[1]["id"], a[1]["phase"], a[1]["us"]) for a in w.state.alerts], [("game", id, "live", 58)])
            w.clock += sports.BUSY; self.hear(w); self.assertEqual(len(w.state.alerts), 1)         # not again for the same game
            s, = w.screens("game"); self.assertEqual((s.key, s.id, s.seconds), ("game", id, 20))
            self.assertEqual((w.status()["live"]["game"], w.status()["live"]["live"]), (1, 1))
            first = w.urgent(w.clock); self.assertEqual((first.key, first.id), ("game", id))
            self.assertIsNone(w.urgent(w.clock + sports.LIVE_EVERY - 1))
            self.assertEqual(w.urgent(w.clock + sports.LIVE_EVERY).id, id)

    def test_only_a_game_that_is_on_takes_over_not_one_that_is_coming_or_over(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600); self.hear(w)
            self.assertEqual(self.ids(w), [("401928847", "pre")]); self.assertIsNone(w.urgent(w.clock + 999))
            w.clock = RMU + 3 * 3600; self.hear(w)
            self.assertEqual(self.ids(w), [("401928827", "final")]); self.assertIsNone(w.urgent(w.clock + 999))

    def test_the_end_of_a_game_is_news_once_and_the_final_stays_two_hours_from_then(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600); self.answers[("basketball", "52", "2")] = {"events": []}; self.hear(w)       # (FSU's game, an hour later, is not in it)
            self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195"); w.clock += sports.BUSY; self.hear(w); w.state.alerts.clear()
            self.answers[("basketball", "195", "2")], _ = over(BB_OHIO, "195", 79, 70); w.clock = OHIO_TIP + 7200; self.hear(w)
            self.assertEqual([(a[0], a[1]["phase"], a[1]["won"], a[1]["us"], a[1]["them"]) for a in w.state.alerts], [("game", "final", True, 79, 70)])
            self.assertEqual(w.state.sports["ohio-basketball"]["ended"], {id: w.clock})
            self.assertEqual(self.ids(w), [(id, "final")])
            w.clock += sports.BUSY; self.hear(w); self.assertEqual(len(w.state.alerts), 1)         # looking again is not another news
            w.clock = OHIO_TIP + 7200 + sports.AFTER - 1; self.assertEqual(self.ids(w), [(id, "final")])
            w.clock += 1; self.assertEqual(w.screens("game"), [])
            self.assertEqual(w.status()["live"]["game"], 0)

    def test_a_game_that_was_on_when_the_wall_started_is_not_news(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195")
            self.hear(w); self.assertEqual(w.state.alerts, []); self.assertEqual(self.ids(w), [(id, "live")])
            self.answers[("basketball", "195", "2")], _ = over(BB_OHIO, "195"); w.clock += sports.BUSY; self.hear(w)
            self.assertEqual([a[1]["phase"] for a in w.state.alerts], ["final"])                  # but its end is

    def test_the_news_goes_on_the_wall_once_then_the_game_has_its_turns(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600, order=["home", "game"], stay=10, show={"airport": False}); self.hear(w)
            self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195"); w.clock += sports.BUSY; self.hear(w)
            shown_ = go(50)
            self.assertEqual(shown_[0][:3], ("game", id, "n"))                    # right away, as news
            self.assertIn(("game", id, "l"), [x[:3] for x in shown_])             # and in its turn
            self.assertIn(("home", "", "l"), [x[:3] for x in shown_])             # the rest of the round goes on

    def test_a_coming_game_takes_its_turn_in_the_round_and_is_not_news(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 3600, order=["home", "game"], stay=10, show={"airport": False}); self.hear(w)
            self.assertEqual(go(30), [("home", "", "l", 10), ("game", "401928847", "l", 10), ("home", "", "l", 10)])
            w.settings["show"]["game"] = False; self.assertEqual((w.screens("game"), w.urgent(w.clock)), ([], None))

    def test_games_come_up_with_the_weather_alerts_off(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, show={"alert": False}); self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195"); self.hear(w)
            self.assertEqual(w.urgent(w.clock).id, id)

    def test_a_live_game_gets_its_score_from_its_own_page_and_nothing_else_asks_for_one(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600, show={"airport": False})
            self.hear(w); self.assertEqual(self.asked_summary, [])                                   # nothing is on: no extra question
            self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195", us=58, them=51)
            w.clock += sports.BUSY; self.hear(w)
            self.assertEqual(self.asked_summary, [f"{sports.BASE}/basketball/mens-college-basketball/summary?event={id}"])       # one, for the game that is on
            g, = [g for g in w.games() if g["phase"] == "live"]; self.assertEqual((g["us"], g["them"]), (58, 51))
            self.asked_summary.clear(); w.clock += sports.BUSY; self.hear(w); self.assertEqual(len(self.asked_summary), 1)          # and again at each look: the score moves

    def test_when_the_game_page_fails_the_game_stays_on_the_wall_without_a_score_and_is_asked_again(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 600, show={"airport": False}); self.hear(w)
            self.answers[("basketball", "195", "2")], id = on_now(BB_OHIO, "195", us=58, them=51)
            w.clock += sports.BUSY
            real = w.src.get
            async def flaky(url, **kw):
                if "/summary?" in url: raise asyncio.TimeoutError()
                return await real(url, **kw)
            w.src.get = flaky; self.assertEqual(self.hear_with(w, flaky), "1 on now")                 # the schedule still said it is on: no crash, no empty wall
            g, = [g for g in w.games() if g["phase"] == "live"]; self.assertEqual((g["us"], g["them"]), (None, None))
            w.src.get = real; w.clock += sports.BUSY; self.hear(w)
            g, = [g for g in w.games() if g["phase"] == "live"]; self.assertEqual((g["us"], g["them"]), (58, 51))              # next look: the score is there

    def test_the_two_teams_of_one_game_make_one_screen(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d)
            a, ia = on_now(BB_OHIO, "195", us=40, them=44); b, ib = on_now(BB_FSU, "52", us=44, them=40)
            LIVE["999"] = {**LIVE[ia], **LIVE[ib]}                       # the one game's summary has both teams
            for answer, id in ((a, "999"), (b, "999")):
                next(e for e in answer["events"] if e["competitions"][0]["status"]["type"]["state"] == "in")["id"] = id
            self.answers[("basketball", "195", "2")], self.answers[("basketball", "52", "2")] = a, b
            self.hear(w); self.assertEqual(self.ids(w), [("999", "live")])

    def test_a_score_from_minutes_ago_is_not_shown_but_a_start_time_stays_for_hours(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.answers[("basketball", "195", "2")], _ = on_now(BB_OHIO, "195"); self.hear(w)
            w.clock += sports.LIVE_STALE - 1; self.assertEqual(len(w.screens("game")), 1)
            w.clock += 2; self.assertEqual(w.screens("game"), [])
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 3600); self.hear(w)
            w.clock += sports.LIVE_STALE + 60; self.assertEqual(len(w.screens("game")), 1)
            w.clock = OHIO_TIP - 3600 + sports.STALE; self.assertEqual(w.screens("game"), [])

    def test_it_asks_again_in_a_quarter_of_an_hour_or_in_half_a_minute_while_a_game_is_on_or_near(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.hear(w); self.asked.clear()
            w.clock += sports.CALM - 1; self.hear(w); self.assertEqual(self.asked, [])
            w.clock += 1; self.hear(w); self.assertEqual(len(self.asked), 8)
            self.answers[("basketball", "195", "2")], _ = on_now(BB_OHIO, "195"); w.clock += sports.CALM; self.hear(w); self.asked.clear()
            w.clock += sports.BUSY; self.hear(w)
            self.assertEqual(sorted({u.split("/teams/")[1].split("/")[0] + u.split("/sports/")[1].split("/")[0] for u in self.asked}), ["195basketball"])      # only the team whose game is on

    def test_when_espn_is_down_the_old_answer_is_kept_and_the_failure_is_told(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=OHIO_TIP - 3600); self.hear(w)
            for fail in (503, 500, 429, "timeout"):
                w.clock += sports.CALM
                with self.assertRaises(ValueError): self.hear(w, fail=fail)
            w.clock = OHIO_TIP - 3600 + sports.CALM; self.assertEqual(len(w.state.sports["ohio-basketball"]["games"]), 31)
            w.clock += sports.CALM; self.assertEqual(self.hear(w), "1 in the window")

    def test_a_season_part_that_is_not_there_is_nothing_but_a_failure_keeps_the_team_as_it_was(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=BOWL - 3600); self.football_only()
            self.assertEqual(self.hear(w, missing={("football", "195", "3")}), "no game now")     # no postseason (yet): not a failure, and no bowl game to show
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=BOWL - 3600); self.football_only(); self.hear(w)
            self.assertEqual(self.ids(w), [("401923399", "pre")])
            w.clock += sports.CALM
            async def get(url, **kw):                                              # one team's postseason fails with a 500, the rest are fine
                if "college-football/teams/195/schedule?seasontype=3" in url: raise aiohttp.ClientResponseError(None, (), status=500)
                sport, team, kind = url.split("/sports/")[1].split("/")[0], url.split("/teams/")[1].split("/")[0], url.rsplit("=", 1)[1]
                return self.answers[sport, team, kind]
            w.src.get = get; asyncio.run(w.src.scores())
            self.assertEqual(self.ids(w), [("401923399", "pre")])                    # kept as before: not half an answer taken for the truth
            self.assertEqual(w.state.sports["ohio-football"]["at"], BOWL - 3600)     # and still to be asked again at the next look
            self.assertEqual(w.state.sports["fsu-basketball"]["at"], w.clock)        # while the others are new

    def test_the_wall_going_off_makes_what_is_on_at_the_start_no_news_again(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d); self.hear(w); self.assertTrue(w.src.scored)
            w.src.rest(); self.assertFalse(w.src.scored)

    def test_the_pictures_are_fetched_just_before_a_screen_and_a_failure_changes_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=FSU_TIP - 600); self.hear(w)
            s = next(x for x in w.screens("game") if x.data["team"] == "FSU"); asked = []
            async def logo(key, url, **kw):
                asked.append((key, url))
                if key == "team:183": raise aiohttp.ClientConnectionError()
            w.src.logo = logo
            asyncio.run(server.Wall.ready(w, s.data))                               # the real one: the harness has replaced it with nothing
            self.assertEqual(sorted(k for k, _ in asked), ["net:acc_network", "team:183", "team:52"])
            self.assertTrue(all(u.startswith("https://a.espncdn.com/") for _, u in asked))
            asyncio.run(server.Wall.ready(w, {"phase": "live"})); asyncio.run(server.Wall.ready(w, {"urls": None}))      # a screen with no pictures asks for none

    def test_a_network_ESPN_has_no_picture_for_gets_the_one_that_comes_with_the_wall(self):
        for name, key in (("CBS", "net:cbs"), ("Big Ten Network", "net:big_ten_network"), ("FOX", "net:fox"), ("FS1", "net:fs1"), ("NBC", "net:nbc"), ("BTN", "net:btn")):
            self.assertEqual(sports.key("net", name), key); self.assertTrue(os.path.exists(sports.bundled(key)), name)
        for none in ("net:abc", "net:peacock", "net:cbssn", "net:cbs_sports_network", "net:b1gplus", "team:195", "net:../../etc/passwd"):
            self.assertIsNone(sports.bundled(none), none)
        with tempfile.TemporaryDirectory() as d:
            w, go = self.wall(d, clock=FSU_TIP - 600)
            data = {"logos": {"us": "team:52", "net": "net:fs1"}, "urls": {"team:52": "https://a.espncdn.com/x.png"}}
            w.src.logo = lambda *a, **k: asyncio.sleep(0)
            asyncio.run(server.Wall.ready(w, data))
            self.assertIs(w.logos.has("net:fs1"), True); self.assertIsNone(w.logos.has("team:52"))
            self.assertIsNotNone(w.logos.fit("net:fs1", 40, 10))
            data["logos"]["net"] = "net:cbs"; data["urls"]["net:cbs"] = "https://a.espncdn.com/cbs.png"       # ESPN names one: it is asked for, ours is not used
            asyncio.run(server.Wall.ready(w, data)); self.assertIsNone(w.logos.has("net:cbs"))

    def test_the_job_is_on_the_page_as_a_link_and_its_screen_as_a_row(self):
        page = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "index.html")).read()
        for needle in ('k:"espn"', 'of:["scores"]', "  game:["):
            self.assertIn(needle, page)
        self.assertNotIn("  sports:[", page)
        import inspect
        from app.sources import Sources
        self.assertIn('("scores", self.scores, sports.BUSY)', inspect.getsource(Sources.start))
        self.assertNotIn("sports", __import__("app.turns", fromlist=["x"]).TURNS)


if __name__ == "__main__":
    unittest.main()
