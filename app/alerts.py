"""Watches and warnings from the National Weather Service. api.weather.gov needs no key, only a name in the User-Agent.
Everything here is plain functions on plain data, so it can be tried without a network or a clock: `now` is always handed in."""
import re

from . import times

URL = "https://api.weather.gov/alerts/active"
HEADERS = {"User-Agent": "led-wall/1.0 (flightwall-mini)", "Accept": "application/geo+json"}
KINDS = ["Warning", "Watch"]            # most urgent first. Advisories and statements are not worth the wall
LEVELS = ["Extreme", "Severe", "Moderate", "Minor"]
STALE = 30 * 60                         # if we haven't heard for this long we say nothing, rather than something that may be over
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
                 "expires": expires, "area": p.get("areaDesc") or "", "office": p.get("senderName") or "", "sent": stamp(p.get("sent")) or 0}
        if id not in found or entry["sent"] >= found[id]["sent"]:       # an update replaces what it updates
            found[id] = entry
    return list(found.values())


def in_force(found, now):
    """What still counts at `now`, the most urgent first: warnings before watches, then how severe, then what is happening before what is coming."""
    def urgency(a):
        level = LEVELS.index(a["level"]) if a["level"] in LEVELS else len(LEVELS)
        return KINDS.index(a["kind"]), level, bool(a["starts"] and a["starts"] > now), a["until"]
    return sorted((a for a in found if a["expires"] > now), key=urgency)
