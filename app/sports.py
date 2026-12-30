"""Games of the teams we follow, from ESPN: on the wall while a game is on, and for a couple of hours before and after it.
Its scoreboard answers need no key, but they are not an official service and may change without notice, so every read here is careful:
a game that doesn't look the way we expect is left out, never a crash.
Everything is plain functions on plain data, so it can be tried without a network or a clock: `now` is always handed in."""
import colorsys
import os
import re

from . import times

BASE = "https://site.api.espn.com/apis/site/v2/sports"
HEADERS = {"User-Agent": "led-wall/1.0 (flightwall-mini)", "Accept": "application/json"}

# What the wall follows. `espn` is the team's number at ESPN (checked Dec 27: Ohio 195, Florida State 52, the same in both sports).
FOLLOW = [
    {"id": "ohio-basketball", "team": "Ohio", "espn": "195", "sport": "Basketball", "path": "basketball/mens-college-basketball"},
    {"id": "ohio-football", "team": "Ohio", "espn": "195", "sport": "Football", "path": "football/college-football"},
    {"id": "fsu-basketball", "team": "FSU", "espn": "52", "sport": "Basketball", "path": "basketball/mens-college-basketball"},
    {"id": "fsu-football", "team": "FSU", "espn": "52", "sport": "Football", "path": "football/college-football"},
]
SEASON_TYPES = (2, 3)           # the regular season and the postseason. Without one ESPN gives only the part of the year it is in, so football would lose its bowl games

BEFORE = 2 * 3600               # a game is on the wall this long before it starts...
AFTER = 2 * 3600                # ...and this long after it is over
LENGTH = {"Basketball": 2.5 * 3600, "Football": 3.5 * 3600}     # how long a game takes, for a game we didn't see end (the wall was off, or just started)
BEHIND = 4 * 3600               # a game ESPN still calls "upcoming" this long after its start is taken to be over, or never played
STALE = 6 * 3600                # what comes before and after a game is not shown if we haven't heard of it for this long: it may have moved
LIVE_STALE = 3 * 60             # a score is old after this long. We ask every 30 seconds while a game is on
SOON = 15 * 60                  # a game that begins within this is asked about as often as one that is on
CALM = 15 * 60                  # how often we ask when nothing is happening
BUSY = 30                       # and when a game is on or about to be
LIVE_EVERY = 90                 # a live game comes up at least this often, however long the round is


def url(entry, season_type):
    return f"{BASE}/{entry['path']}/teams/{entry['espn']}/schedule?seasontype={season_type}"


def summary_url(entry, event):
    """One game's own page at ESPN. The schedule sends NO score for a game in progress (seen Dec 29: the clock is there, `score` is missing), but this does."""
    return f"{BASE}/{entry['path']}/summary?event={event}"


def team_url(entry, team):
    """A team's own page at ESPN: where its colours are (the schedule has none)."""
    return f"{BASE}/{entry['path']}/teams/{team}"


def pick_color(color, alternate):
    """The school colour to use for a team's name, as "rrggbb": its main colour, or the other one when the main is white, black or grey. "" when neither will do."""
    for text in (color, alternate):
        if isinstance(text, str) and re.fullmatch(r"[0-9a-fA-F]{6}", text):
            h, s, v = colorsys.rgb_to_hsv(*(int(text[i:i + 2], 16) / 255 for i in (0, 2, 4)))
            if s >= 0.3 and v >= 0.12:
                return text.lower()
    return ""


def number(score):
    """A score as a whole number. The schedule gives {"value": 77.0, "displayValue": "77"}, the scoreboard a plain "77"; anything else is nothing yet."""
    if isinstance(score, dict):
        score = score.get("displayValue", score.get("value"))
    try:
        return int(float(score))
    except (TypeError, ValueError):
        return None


def stamp(text):
    at = times.parse(text)
    return at.timestamp() if at else None


def team_logo(team):
    """The picture of a team for a dark screen (ESPN has one for each background), or the plain one."""
    logos = [l for l in (team.get("logos") or []) if isinstance(l, dict) and isinstance(l.get("href"), str)]
    pick = lambda want: next((l["href"] for l in logos if want in (l.get("rel") or [])), None)
    return pick("dark") or pick("default") or (team.get("logo") if isinstance(team.get("logo"), str) else None)


def network(broadcasts):
    """Where to watch, as {"name", "logo"}: a television channel before a stream, and a national one before a local one. {} when ESPN names none."""
    found = []
    for b in broadcasts if isinstance(broadcasts, list) else []:
        media = b.get("media") if isinstance(b, dict) else None
        name = media.get("shortName") if isinstance(media, dict) else None
        if isinstance(name, str) and name:
            tv = ((b.get("type") or {}).get("shortName") or "").upper() == "TV"
            national = ((b.get("market") or {}).get("type") or "") == "National"
            logo = media.get("darkLogo") or media.get("logo")
            found.append(((not tv, not national), {"name": name, "logo": logo if isinstance(logo, str) else None}))
    return min(found, key=lambda f: f[0])[1] if found else {}


def key(prefix, text):
    """A name for a picture on disk: "ESPN+" -> "net:espnplus"."""
    return f"{prefix}:" + re.sub(r"[^a-z0-9]+", "_", str(text).lower().replace("+", "plus")).strip("_")


# Networks ESPN sends no picture for (it has its own, but not CBS, Fox, NBC or the Big Ten): small pictures kept in app/networks, by the same names as `key`.
# They come from the tv-logos collection on GitHub (tv-logo/tv-logos), trimmed and made small. Others show their name: ABC, Peacock and B1G+ (no good picture), CBS Sports Network (its letters turn to mush at 10 rows).
ALIASES = {"net:big_ten_network": "net:btn"}


def bundled(picture):
    """The file of a network's picture that comes with the wall, or None."""
    name = ALIASES.get(picture, picture).split(":", 1)[-1]
    path = os.path.join(os.path.dirname(__file__), "networks", name + ".png")
    return path if picture.startswith("net:") and os.path.exists(path) else None


def game(event, team):
    """One game from ESPN's answer, from the point of view of `team` (its number at ESPN). None when it isn't a game of theirs or isn't readable."""
    try:
        c = event["competitions"][0]
        status = c["status"]["type"]
        us, them = None, None
        for x in c["competitors"]:
            if str(x["team"]["id"]) == str(team):
                us = x
            else:
                them = x
        start = stamp(c.get("date") or event.get("date"))
        state = status.get("state")
        if state not in ("pre", "in", "post"):
            state = {"STATUS_SCHEDULED": "pre", "STATUS_IN_PROGRESS": "in", "STATUS_FINAL": "post"}.get(status.get("name"))
        if not (us and them and start and state and event.get("id")):
            return None
        mine, theirs = number(us.get("score")), number(them.get("score"))
        completed = bool(status.get("completed", True))
        done = state == "post" and completed and mine is not None and theirs is not None
        return {"id": str(event["id"]), "start": start, "state": state, "done": done, "completed": completed, "name": them["team"].get("shortDisplayName") or them["team"].get("displayName") or "",
                "opp": them["team"].get("abbreviation") or them["team"].get("shortDisplayName") or "?", "us": mine, "them": theirs,
                "us_id": str(us["team"]["id"]), "them_id": str(them["team"]["id"]), "us_logo": team_logo(us["team"]), "them_logo": team_logo(them["team"]),
                "home": us.get("homeAway") == "home", "neutral": bool(c.get("neutralSite")), "won": (mine > theirs) if done else None,
                "status": status.get("name") or "", "period": c["status"].get("period"), "clock": c["status"].get("displayClock") or "", "detail": status.get("shortDetail") or "",
                "net": network(c.get("broadcasts"))}
    except (KeyError, TypeError, AttributeError, IndexError):
        return None


def games(data, team):
    """All the games in one answer from ESPN, oldest first."""
    events = data.get("events") if isinstance(data, dict) else None
    found = [g for g in (game(e, team) for e in events if isinstance(e, dict)) if g] if isinstance(events, list) else []
    return sorted(found, key=lambda g: g["start"])


def wants_score(g, now):
    """Whether a game should have a score but the schedule gave none: one that is on, or ended in the last few hours (a final may lag the schedule too)."""
    return (g["us"] is None or g["them"] is None) and (g["state"] == "in" or (g["state"] == "post" and 0 <= now - g["start"] < STALE))


def with_scores(g, data):
    """The game with the scores from its summary at ESPN, or the game as it was when the summary doesn't have both."""
    try:
        by = {str(x["team"]["id"]): number(x.get("score")) for x in data["header"]["competitions"][0]["competitors"]}
    except (KeyError, TypeError, AttributeError, IndexError):
        return g
    mine, theirs = by.get(g["us_id"]), by.get(g["them_id"])
    if mine is None or theirs is None:
        return g
    done = g["state"] == "post" and g["completed"]
    return {**g, "us": mine, "them": theirs, "done": done, "won": (mine > theirs) if done else None}


def merged(*answers):
    """The games of several answers (regular season, postseason) in one list: a game that is in two of them counts once."""
    seen = {g["id"]: g for answer in answers for g in answer}
    return sorted(seen.values(), key=lambda g: g["start"])


def busy(found, now):
    """Whether a game is on or about to begin: then we ask often."""
    return any(g["state"] == "in" or (g["state"] == "pre" and -BEHIND < g["start"] - now <= SOON) for g in found)


def due(found, heard, now):
    """Whether it is time to ask ESPN about this team again."""
    return not heard or now - heard >= (BUSY if busy(found, now) else CALM)


def phase(entry, g, now, ended=None):
    """Where a game stands on the wall: "pre" (up to two hours before it starts), "live", "final" (two hours after it is over), or None when it has no place now.
    `ended` has the moment we saw a game end, by its id; for a game we didn't see end the time it takes stands in."""
    if g["state"] == "in":
        return "live"
    if g["state"] == "pre":
        return "pre" if g["start"] - BEFORE <= now < g["start"] + BEHIND else None
    over = (ended or {}).get(g["id"]) or g["start"] + LENGTH.get(entry["sport"], 3 * 3600)
    return "final" if g["done"] and g["start"] <= now < over + AFTER else None


def showing(entry, found, heard, now, ended=None, colors=None):
    """The games of this team that belong on the wall now, oldest first. Out of the window there is nothing, whatever the season.
    What we heard too long ago is left out: a score after a few minutes, a start time after hours.
    ESPN names a network's picture only in some of its games (a game that is over has none), so a picture named in any game of the schedule serves for all of them."""
    known = {g["net"]["name"]: g["net"]["logo"] for g in found if g["net"].get("logo")}
    out = []
    for g in found:
        p = phase(entry, g, now, ended)
        if p and now - heard < (LIVE_STALE if p == "live" else STALE):
            out.append(screen(entry, g, p, now, colors, known))
    return out


def period(sport, g):
    """Where a live game is, short enough for the wall: "2H 12:34", "Q3 10:02", "OT 1:05", "Half"."""
    name, n, clock = g["status"], g["period"], g["clock"]
    if name == "STATUS_HALFTIME":
        return "Half"
    if not isinstance(n, int) or n < 1:
        return g["detail"] or "Live"
    if sport == "Basketball":                           # two halves, then overtimes
        label = f"{n}H" if n <= 2 else "OT" if n == 3 else f"{n - 2}OT"
    else:                                               # four quarters, then overtimes
        label = f"Q{n}" if n <= 4 else "OT" if n == 5 else f"{n - 4}OT"
    if name == "STATUS_END_PERIOD":
        return f"End {label}"
    return f"{label} {clock}".strip()


def overtime(sport, g):
    """"OT", "2OT"... for a game that went past the regulation, else ""."""
    n = g["period"] if isinstance(g["period"], int) else 0
    over = n - (2 if sport == "Basketball" else 4)
    return "" if over < 1 else "OT" if over == 1 else f"{over}OT"


def screen(entry, g, phase, now, colors=None, known=None):
    """A game for the screen. Pictures are named by what they show, with where to get them in `urls`: the wall fetches them once, just before they are needed.
    `colors` has the school colour of each team by its number at ESPN (when we know it); `known` the pictures of networks seen in other games."""
    net = (g["net"] or {}).get("name", "")
    art = {"us": (key("team", g["us_id"]), g["us_logo"]), "them": (key("team", g["them_id"]), g["them_logo"]), "net": (key("net", net) if net else "", (g["net"] or {}).get("logo") or (known or {}).get(net))}
    paint = {who: (colors or {}).get(g[f"{who}_id"]) for who in ("us", "them")}
    return {"id": g["id"], "phase": phase, "us_id": g["us_id"], "them_id": g["them_id"], "colors": {who: c for who, c in paint.items() if c}, "team": entry["team"], "sport": entry["sport"], "now": now, "start": g["start"], "us": g["us"], "them": g["them"], "opp": g["opp"],
            "home": g["home"], "neutral": g["neutral"], "won": g["won"], "overtime": overtime(entry["sport"], g) if phase == "final" else "",
            "when": period(entry["sport"], g) if phase == "live" else "", "net": (g["net"] or {}).get("name", ""),
            "logos": {k: v[0] for k, v in art.items() if v[0]}, "urls": {v[0]: v[1] for v in art.values() if v[0] and v[1]}}       # a picture we already have is used even when ESPN doesn't say where it is any more
