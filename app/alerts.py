"""Watches and warnings from the National Weather Service. api.weather.gov needs no key, only a name in the User-Agent.
Everything here is plain functions on plain data, so it can be tried without a network or a clock: `now` is always handed in."""
import re

from . import times

URL = "https://api.weather.gov/alerts/active"
POINTS = "https://api.weather.gov/points"
ZONES = "https://api.weather.gov/zones/forecast"
HEADERS = {"User-Agent": "led-wall/1.0 (flightwall-mini)", "Accept": "application/geo+json"}
KINDS = ["Warning", "Watch"]            # most urgent first. Advisories and statements are not worth the wall
LEVELS = ["Extreme", "Severe", "Moderate", "Minor"]
STALE = 30 * 60                         # if we haven't heard for this long we say nothing, rather than something that may be over
HORIZON = 24 * 3600                     # a watch that doesn't begin for more than this long is not for the wall yet
EVERY = 90                              # a warning in force comes up at least this often, however long the round is


def url(lat, lon):
    """Everything in force at this point. The service wants at most 4 decimals."""
    return f"{URL}?point={float(lat):.4f},{float(lon):.4f}&status=actual&message_type=alert,update"


def stamp(text):
    at = times.parse(text)
    return at.timestamp() if at else None


def parse(data, now):
    """The watches and warnings in the service's answer that are in force at `now`, one for each kind of event. Not in any order yet."""
    found = {}
    for f in (data or {}).get("features") or []:
        p = f.get("properties") or {}
        event = str(p.get("event") or "")
        name, _, kind = event.rpartition(" ")
        expires = stamp(p.get("expires") or p.get("ends"))
        if kind not in KINDS or not name or p.get("status", "Actual") != "Actual" or p.get("messageType") == "Cancel" or not expires or expires <= now:
            continue        # a test, a cancelled one, an advisory or a statement, or one that is over
        id = re.sub(r"[^a-z]+", "-", event.lower()).strip("-")
        entry = {"id": id, "event": event, "name": name, "kind": kind, "level": p.get("severity") or "Unknown",
                 "starts": stamp(p.get("onset")),                       # a watch can begin days from now
                 "until": stamp(p.get("ends")) or expires,              # when the weather is over; `expires` is when this message is, and may come first
                 "expires": expires, "area": p.get("areaDesc") or "", "zones": [str(z).rsplit("/", 1)[-1] for z in p.get("affectedZones") or []], "office": p.get("senderName") or "", "sent": stamp(p.get("sent")) or 0}
        if id not in found or entry["sent"] >= found[id]["sent"]:       # an update replaces what it updates
            found[id] = entry
    return list(found.values())


def in_force(found, now):
    """What still counts at `now`, the most urgent first: warnings before watches, then how severe, then what is happening before what is coming.
    What doesn't begin within the next day is left out until it does."""
    def urgency(a):
        level = LEVELS.index(a["level"]) if a["level"] in LEVELS else len(LEVELS)
        return KINDS.index(a["kind"]), level, bool(a["starts"] and a["starts"] > now), a["until"]
    return sorted((a for a in found if a["expires"] > now and not (a["starts"] and a["starts"] > now + HORIZON)), key=urgency)


def outline(zone):
    """What we keep of a zone, from its page at the service: its name and the points along its edge, rounded to about 100 metres.
    Two zones that border each other have points in common, and that is how we tell who the neighbours are."""
    g = (zone or {}).get("geometry") or {}
    polygons = g.get("coordinates") or []
    rings = polygons if g.get("type") == "Polygon" else [r for poly in polygons for r in poly]
    return {"name": ((zone or {}).get("properties") or {}).get("name") or "", "edge": sorted({(round(x, 3), round(y, 3)) for r in rings for x, y in r})}


def near(a, mine, book):
    """An alert's areas cut down to the zone the house is in and the zones next to it, with the house's own first.
    `book` has the outline of every zone we know. Nothing when we can't tell yet (we don't know the zone, or an outline is missing): then the whole list stays."""
    zones = a.get("zones") or []
    if mine not in zones or any(z not in book for z in zones):
        return None
    here = {tuple(p) for p in book[mine]["edge"]}
    names = [book[mine]["name"]] + [book[z]["name"] for z in zones if z != mine and here & {tuple(p) for p in book[z]["edge"]}]
    return "; ".join(n for n in names if n) or None
