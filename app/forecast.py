"""The next three days from the National Weather Service. api.weather.gov needs no key, only a name in the User-Agent.
Everything here is plain functions on plain data, so it can be tried without a network or a clock: `now` is always handed in."""
import datetime
import re

from . import alerts, times

POINTS = alerts.POINTS
HEADERS = {"User-Agent": alerts.HEADERS["User-Agent"], "Accept": "application/geo+json"}
STALE = 3 * 3600        # the service updates every hour or so. If we haven't heard for this long we say nothing, rather than something that may be wrong
DAYS = 3

# What the wall can draw, from the least to the most worth warning about. When a period has two kinds of weather the more serious one is the icon.
ORDER = ["sun", "moon", "part", "moonpart", "cloud", "wind", "haze", "fog", "rain", "snow", "bolt"]

# The service names each period's weather in its icon address: .../icons/land/day/sct,20/rain_showers,40 is "partly cloudy, then showers".
CODES = {
    "sun": "skc few hot cold", "part": "sct", "cloud": "bkn ovc", "wind": "wind_skc wind_few wind_sct wind_bkn wind_ovc",
    "haze": "haze smoke dust", "fog": "fog", "rain": "rain rain_showers rain_showers_hi fzra rain_fzra rain_sleet",
    "snow": "snow sleet snow_sleet snow_fzra rain_snow blizzard", "bolt": "tsra tsra_sct tsra_hi tornado hurricane tropical_storm",
}
KIND = {code: kind for kind, codes in CODES.items() for code in codes.split()}


def worst(kinds):
    return max(kinds, key=ORDER.index) if kinds else None


def from_icon(url):
    """The kind of weather the icon address says, and the night's moon in place of the sun. None when it says nothing we know."""
    m = re.search(r"/icons/\w+/(day|night)/([^?]*)", str(url or ""))
    if not m:
        return None
    kind = worst([KIND[c] for c in (part.split(",")[0] for part in m.group(2).split("/")) if c in KIND])
    return night(kind) if kind and m.group(1) == "night" else kind


def from_words(text, dark=False):
    """The same from the words ("Mostly Cloudy then Chance Light Rain"), for the day the icon is missing or new to us."""
    t = str(text or "").lower()
    found = []
    for words, kind in (("thunder|t-storm", "bolt"), ("snow|flurr|sleet|wintry|blizzard|freezing|ice", "snow"), ("rain|shower|drizzle", "rain"), ("fog", "fog"), ("haze|smoke|dust", "haze"), ("windy|breezy|blustery", "wind")):
        if re.search(words, t):
            found.append(kind)
    if re.search(r"partly", t):
        found.append("part")
        t = re.sub(r"partly \w+", "", t)
    if re.search(r"cloudy|overcast", t):
        found.append("cloud")
    if re.search(r"sunny|clear|fair", t):
        found.append("sun")
    kind = worst(found)
    return night(kind) if kind and dark else kind


def night(kind):
    return {"sun": "moon", "part": "moonpart"}.get(kind, kind)


def kind_of(p):
    """What to draw for a period, and whether the service's own code told us (False: we went by its words, or by nothing)."""
    day = p.get("isDaytime") is not False
    kind = from_icon(p.get("icon"))
    if kind:
        return kind, True
    return from_words(p.get("shortForecast"), not day) or ("cloud" if day else "moon"), False


def chance(p):
    return round((p.get("probabilityOfPrecipitation") or {}).get("value") or 0)


def when(text, dark):
    """The date a period belongs to, as the service wrote it. The night that begins after midnight belongs to the evening before."""
    at = times.parse(text)
    return at.date() - datetime.timedelta(days=1 if dark and at.hour < 6 else 0) if at else None


def days(data, now, most=DAYS):
    """Up to three days, today first: the weather of the daytime, its high, and the low of the night that follows (the way weather.gov says it).
    Today has no high once its daytime is over. Gives [] when there is nothing to show."""
    periods, found = [], {}
    for p in ((data or {}).get("properties") or {}).get("periods") or []:
        end = times.parse(p.get("endTime")) if isinstance(p, dict) else None
        if end and end.timestamp() > now and isinstance(p.get("temperature"), (int, float)) and p.get("startTime"):
            periods.append(p)
    for p in sorted(periods, key=lambda p: p["startTime"]):
        dark = p.get("isDaytime") is False
        date = when(p["startTime"], dark)
        if date:
            found.setdefault(date, {})["night" if dark else "day"] = p
    out = []
    for i, date in enumerate(sorted(found)[:most]):
        day, dark = found[date].get("day"), found[date].get("night")
        main = day or dark
        kind, sure = kind_of(main)
        out.append({"label": "TODAY" if i == 0 else date.strftime("%a").upper(), "date": date.isoformat(), "kind": kind, "sure": sure, "hi": day and day["temperature"], "lo": dark and dark["temperature"],
                    "rain": chance(main), "words": main.get("shortForecast") or "", "icon": main.get("icon") or ""})
    return out
