"""One flight number can fly several legs in a day (CVG to EWR, then EWR to BGR). Which of them is the one that matters:
the one in the air, else the next one still to come, else the last one that flew. Pure functions, `now` passed in."""
from .airport import find
from .times import parse

LATE = 1800         # a leg that was due in this long ago and that nobody says is down: it landed


def at(r, *names):
    return next((t.timestamp() for n in names if (t := parse(r.get(n)))), None)


def spot(a):
    return {k: a.get(k) for k in ("code", "city", "lat", "lon")}


def options(rows, known):
    """FlightAware's flights of one number on one day, as legs to choose from, in the order they fly. `known` are the [from, to] pairs
    of the route: an airport they know keeps their position and name; any other is looked up, and a row that names an unknown airport is left out."""
    by = {a["code"]: a for pair in known for a in pair}
    out = []
    for r in rows:
        ends = [(r.get(k) or {}).get("code_iata") for k in ("origin", "destination")]
        a, b = (by.get(c) or (find(c) and spot(find(c))) for c in ends)
        if not a or not b:
            continue
        out.append({"from": a, "to": b, "id": r.get("fa_flight_id"), "callsign": r.get("ident_icao"), "cancelled": bool(r.get("cancelled")), "off": bool(r.get("actual_off") or r.get("actual_out")), "on": bool(r.get("actual_on") or r.get("actual_in")),
                    "departs": at(r, "estimated_out", "scheduled_out", "estimated_off", "scheduled_off"), "lands": at(r, "estimated_in", "scheduled_in", "estimated_on", "scheduled_on")})
    return sorted(out, key=lambda o: o["departs"] or 0)


def plain(pairs):
    """The legs of a route, when nothing is known of the day: no times, so no favourite."""
    return [{"from": spot(a), "to": spot(b), "id": None, "departs": None, "lands": None} for a, b in pairs]


def state(o, now):
    """cancelled, landed, air or soon; None when no time is known."""
    if o.get("cancelled"):
        return "cancelled"
    if o.get("on"):
        return "landed"
    if o.get("off"):
        return "air"
    if o.get("departs") is None and o.get("lands") is None:
        return None
    return "landed" if o.get("lands") and now > o["lands"] + LATE else "soon"


def suggest(opts, now):
    """The index of the leg to follow unless told otherwise, or None when the times don't say."""
    states = [state(o, now) for o in opts]
    for want in ("air", "soon"):
        for i, s in enumerate(states):
            if s == want:
                return i
    flown = [i for i, s in enumerate(states) if s == "landed"]
    return flown[-1] if flown else None


def say(opts, now):
    """For the page."""
    return [{"from": o["from"]["code"], "to": o["to"]["code"], "from_city": o["from"].get("city"), "to_city": o["to"].get("city"), "departs": o.get("departs"), "lands": o.get("lands"), "state": state(o, now)} for o in opts]


def minutes(a, b):
    return round((a - b) / 60) if a is not None and b is not None else None


def live(r):
    """What FlightAware says about one flight right now, as the fields the tracked screen draws:
    departs, lands, late (minutes, behind schedule), status (landed or cancelled), gate, to_gate, belt, and
    flying (in the air; `progress` is how far, 0 to 1) or taxi (left the gate, not yet up)."""
    got = lambda *names: at(r, *names)
    out = {"live": True, "gate": r.get("gate_origin"), "to_gate": r.get("gate_destination"), "belt": r.get("baggage_claim")}
    down = got("actual_on", "actual_in")
    if r.get("cancelled"):
        out.update(status="cancelled", departs=got("estimated_out", "scheduled_out"))
    elif down:
        out.update(status="landed", lands=down, departs=got("actual_out", "actual_off", "scheduled_out"), late=minutes(got("actual_in", "actual_on"), got("scheduled_in", "scheduled_on")))
    else:
        out.update(departs=got("actual_out", "estimated_out", "scheduled_out", "estimated_off", "scheduled_off"), lands=got("estimated_in", "estimated_on", "scheduled_in", "scheduled_on"))
        if got("actual_off"):
            out.update(flying=True, progress=min(1, max(0, (r.get("progress_percent") or 0) / 100)))
        elif got("actual_out"):
            out["taxi"] = True
        # behind schedule: at the gate, how late it leaves; once it has left, how late it will arrive
        out["late"] = minutes(got("estimated_in", "estimated_on"), got("scheduled_in", "scheduled_on")) if got("actual_out", "actual_off") else minutes(got("estimated_out"), got("scheduled_out"))
    return {k: v for k, v in out.items() if v is not None}


def match(rows, a, b):
    """The flight among a number's flights of the day that goes from airport code a to b: the first if it flew the leg twice."""
    return next((r for r in rows if ((r.get("origin") or {}).get("code_iata"), (r.get("destination") or {}).get("code_iata")) == (a, b)), None)
