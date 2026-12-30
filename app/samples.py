"""Made-up moments, to see a screen without waiting for it to happen."""
import time

from . import santa

LHR = {"code": "LHR", "city": "London", "lat": 51.47, "lon": -0.46}
JFK = {"code": "JFK", "city": "New York", "lat": 40.64, "lon": -73.78}
BOS = {"code": "BOS", "city": "Boston", "lat": 42.36, "lon": -71.01}
CDG = {"code": "CDG", "city": "Paris", "lat": 49.01, "lon": 2.55}
DCA = {"code": "DCA", "city": "Washington", "lat": 38.85, "lon": -77.04}
ORD = {"code": "ORD", "city": "Chicago", "lat": 41.98, "lon": -87.90}
BDL = {"code": "BDL", "city": "Hartford", "lat": 41.94, "lon": -72.68}


BOOKS = [("Project Hail Mary", "Andy Weir", "Chapter 12"), ("The Fellowship of the Ring", "J.R.R. Tolkien", "A Long-expected Party"), ("Frankenstein", "Mary Shelley", "Letter 1")]


def book(books, i):
    """A book somebody has on: one from the library when we know some."""
    title, author, chapter = BOOKS[i]
    return {"key": "sample", "book": True, "who": "Robin", "title": title, "author": author, "logo": None, "chapter": chapter, "left": 15300, "part": 0.42, **(books[i % len(books)] if books else {})}


def make(name, titles=(), books=(), code="BOS"):
    """A list of (scene, data) for one button. `titles` are real title logos from the library, `books` real books."""
    now = time.time()
    show = titles[0] if titles else {"title": "Severance", "logo": None}
    up = {"track": 225, "bearing": 315, "miles": 3.2, "alt": 36000, "speed": 540, "climb": 0}
    if name == "overhead":
        return [("overhead", {**up, "airline": "British Airways", "logo": "airline:BAW", "number": "BA117", "type_name": "Boeing 777-200", "from": LHR, "to": JFK}),
                ("overhead", {**up, "airline": "Delta Air Lines", "logo": "airline:DAL", "number": "DL2", "type_name": "Boeing 767-400", "from": LHR, "to": BOS, "alt": 24300, "climb": -1400, "bearing": 60, "miles": 5.1}),
                ("overhead", {**up, "track": 30, "number": "N20689", "reg": "N20689", "type_name": "Cessna 172", "alt": 2400, "speed": 104, "bearing": 170, "miles": 1.4, "climb": 400})]
    if name == "new_plane":
        return [("new_plane", make("overhead")[0][1])]
    if name == "friend_overhead":
        return [("friend_overhead", {**up, "who": "Sarah", "logo": "airline:DAL", "number": "DL225", "from": CDG, "to": BOS})]
    if name == "rare":
        return [("rare", {**up, "why": "Military overhead", "military": True, "type_name": "KC-135 Stratotanker", "callsign": "RCH285", "owner": "US Air Force"}),
                ("rare", {**up, "why": "First one ever here", "type_name": "Airbus A380", "logo": "airline:BAW", "airline": "British Airways", "number": "BA213", "from": LHR, "to": BOS})]
    if name == "tracked":
        return [("tracked", {"who": "Sarah", "logo": "airline:DAL", "number": "DL225", "type_name": "Airbus A330-900", "from": CDG, "to": BOS, "part": 0.62, "lands": now + 9900, "alt": 38000, "speed": 521, "near": "North Atlantic Ocean", "now": now, "late": 24}),
                ("tracked", {"who": "Mom & Dad", "logo": "airline:JBU", "number": "B6419", "type_name": "Airbus A220", "from": BOS, "to": DCA, "departs": now + 11400, "gate": "C21", "now": now}),
                ("tracked", {"who": "Alex", "logo": "airline:AAL", "number": "AA3678", "from": ORD, "to": BDL, "departs": now + 2400, "late": 25, "gate": "H11", "live": True, "now": now}),
                ("tracked", {"who": "Alex", "logo": "airline:AAL", "number": "AA3678", "from": ORD, "to": BDL, "departs": now - 7200, "lands": now - 600, "status": "landed", "late": 4, "to_gate": "B6", "live": True, "now": now}),
                ("tracked", {"who": "Alex", "logo": "airline:AAL", "number": "AA3678", "from": ORD, "to": BDL, "departs": now - 120, "taxi": True, "live": True, "now": now})]
    if name == "pickup":
        return [("pickup", {"who": "Sarah", "number": "AA5482", "from": DCA, "to": BOS, "lands": now + 1860, "leave_at": now + 1000, "part": 0.71, "to_gate": "7", "belt": "2", "now": now})]
    if name == "started":
        return [("started", {"who": "Robin", "title": show["title"], "logo": show.get("logo"), "season": 2, "episode": 4, "name": "Sample episode", "player": "Apple TV"}), ("started", book(books, 0))]
    if name == "playing":
        return [("playing", {"who": "Robin", "title": s["title"], "logo": s.get("logo"), "season": 2, "episode": 4, "name": "A sample episode with a long name", "player": "Living Room", "left": 1560 + 300 * i, "part": 0.46, "now": now}) for i, s in enumerate(titles[:1] or [show])] + [("playing", book(books, 1)), ("playing", {**book(books, 2), "reading": True, "left": None, "chapter": None})]
    if name in ("board", "arrived"):
        tv = lambda i, **k: {"now": now, "title": titles[i % len(titles)]["title"] if titles else ("Severance", "The Diplomat", "St. Denis Medical")[i], "logo": titles[i % len(titles)].get("logo") if titles else None, **k}
        shelf = lambda i, **k: {"now": now, "book": True, "title": BOOKS[i][0], "author": BOOKS[i][1], "logo": None, **(books[i % len(books)] if books else {}), **k}
        came = tv(0, status="ARRIVED", at=now - 300, line="S2 E4 · Sample episode")
        if name == "arrived":
            return [("arrived", came)]
        return [("board", came), ("board", shelf(0, status="IN FLIGHT", at=now + 900, pct=63, line="Audiobook")), ("board", tv(1, status="ON TIME", at=now + 86400, line="S4 E2 · Another sample")), ("board", shelf(1, status="ARRIVED", at=now - 20 * 3600, line="Ebook"))]
    if name == "airport":
        row = lambda title, flight, when, status, **k: {"title": title, "flight": flight, "when": when, "status": status, **k}
        return [("airport", {"now": now, "side": "in", "code": code, "rows": [row("Philadelphia", "AA5918", "12:31P", "LANDED"), row("New York", "DL5399", "1:11P", "LANDED"), row("Baltimore", "WN3597", "2:04P", "LANDED"),
                                                             row("Chicago", "UA1828", "2:20P", "LANDING", soon="6 MIN"), row("Charlotte", "AA2348", "3:05P", "DELAYED")]}),
                ("airport", {"now": now, "side": "out", "code": code, "rows": [row("Washington", "UA6136", "1:59P", "DEPARTED", gate="GATE 3"), row("Newark", "UA3705", "2:40P", "TAXIING", gate="GATE 2"), row("Detroit", "DL3697", "4:38P", "ON TIME", gate="GATE M8"),
                                                              row("Baltimore", "WN3599", "5:50P", "DELAYED", gate="GATE 4"), row("Tampa", "MX139", "7:12P", "ON TIME", gate="GATE 5")]})]
    if name == "doorbell":
        return [("doorbell", {})]
    if name == "alert":
        w = lambda event, level, until, area, **k: ("alert", {"now": now, "id": event.lower().replace(" ", "-"), "event": event, "name": event.rpartition(" ")[0], "kind": event.rpartition(" ")[2], "level": level,
                                                               "starts": None, "until": now + until, "expires": now + until, "area": area, "office": "NWS Boston/Norton MA", **k})
        return [w("Flood Watch", "Severe", 3 * 86400, "Hartford; Tolland; Windham; Suffolk; Eastern Norfolk; Northern Bristol", starts=now + 30 * 3600),
                w("Tornado Warning", "Extreme", 2400, "Middlesex; Western Essex"),
                w("Severe Thunderstorm Warning", "Severe", 3000, "Suffolk; Eastern Norfolk"),
                w("Winter Storm Watch", "Severe", 2 * 86400, "Northern Worcester; Western Hampshire", starts=now + 20 * 3600)]
    if name == "santa":
        base = {"now": now, "leaves": now - 40000, "comes": now + 22800, "been": False, "here": False, "part": 0.5, "gifts": 2481339204, "miles": 6812}
        stop = lambda city: ("santa", {**base, "phase": "there", "at": {"city": city}, "view": "city"})
        return [stop("Paris"), ("santa", {**base, "phase": "there", "at": {"city": "Tokyo"}}), stop("Rome"), stop("your house"), ("santa", {**base, "phase": "there", "at": {"city": "your house"}, "here": True, "gifts": 5120664381}),
                ("santa", {**santa.where(BOS["lat"], BOS["lon"], 1798157400), "now": now, "comes": now + 22800, "view": "globe"})]      # one evening in 2026, somewhere over Europe
    if name == "forecast":
        day = lambda label, kind, hi, lo, rain: {"label": label, "kind": kind, "hi": hi, "lo": lo, "rain": rain}
        return [("forecast", {"days": [day("TODAY", "part", 41, 28, 10), day("MON", "rain", 38, 25, 70), day("TUE", "sun", 44, 30, 5)]}),
                ("forecast", {"days": [day("TODAY", "moonpart", None, 22, 0), day("WED", "fog", 38, 31, 20), day("THU", "wind", 45, 33, 0)]}),         # evening: today has no high any more
                ("forecast", {"days": [day("TODAY", "snow", -4, -12, 60), day("FRI", "cloud", -12, -23, 10), day("SAT", "haze", 8, -6, 0)]}),
                ("forecast", {"days": [day("TODAY", "sun", 105, 78, 0), day("SUN", "bolt", 112, 96, 80), day("MON", "part", 99, 74, 20)]})]
    if name == "game":
        # a game before it, while it is on, and after it. The pictures are the real ones: the wall fetches them the first time it shows one of these
        team = lambda id: (f"team:{id}", f"https://a.espncdn.com/i/teamlogos/ncaa/500-dark/{id}.png")
        net = {"ESPN+": ("net:espnplus", "https://a.espncdn.com/guid/322a7e47-3cdb-3b5c-ab1b-678e1f2c27e5/logos/default-dark.png"),
               "ACC Network": ("net:acc_network", "https://a.espncdn.com/guid/8936b3f6-e2cb-3924-807b-00f236018174/logos/default-dark.png"),
               "CW": ("net:cw", "https://a.espncdn.com/guid/1cea662c-18ca-3bbe-a88d-fb4e42bb8ecb/logos/default-dark.png")}

        SCHOOL = {195: "154734", 52: "782f40", 183: "000e54", 189: "fe5000", 2449: "01402a"}      # as ESPN gives them

        def game(phase, who, sport, opp, ids, tv, us=None, them=None, when="", start=0, **k):
            art = {"us": team(ids[0]), "them": team(ids[1]), **({"net": net[tv]} if tv else {})}
            return ("game", {"id": "sample", "phase": phase, "team": who, "sport": sport, "now": now, "start": now + start, "us": us, "them": them, "opp": opp, "home": True, "neutral": False,
                             "won": None if us is None else us > them, "overtime": "", "when": when, "net": tv, "colors": {w: SCHOOL[i] for w, i in zip(("us", "them"), ids) if i in SCHOOL}, "logos": {k: v[0] for k, v in art.items()}, "urls": {v[0]: v[1] for v in art.values()}, **k})
        return [game("pre", "Ohio", "Basketball", "BGSU", (195, 189), "ESPN+", start=5400), game("pre", "FSU", "Basketball", "SYR", (52, 183), "ACC Network", start=3000),
                game("live", "Ohio", "Basketball", "BGSU", (195, 189), "ESPN+", 58, 51, "2H 8:14"), game("live", "Ohio", "Football", "NDSU", (195, 2449), "CW", 7, 21, "Q3 10:02"),
                game("live", "FSU", "Basketball", "SYR", (52, 183), "ACC Network", 103, 103, "2OT 0:41"),
                game("final", "Ohio", "Basketball", "BGSU", (195, 189), "ESPN+", 79, 70), game("final", "FSU", "Basketball", "SYR", (52, 183), "ACC Network", 90, 95, overtime="OT")]
    if name == "setup":
        return [("setup", {"wifi": "Wall-Setup", "code": "48213907"})]
    if name == "home":
        return [("home", {"temp": 46, "sky": "partlycloudy"}), ("home", {"temp": 27, "sky": "snowy"})]
    return []


NAMES = ["overhead", "new_plane", "friend_overhead", "tracked", "pickup", "started", "playing", "board", "arrived", "airport", "rare", "doorbell", "alert", "santa", "home", "forecast", "game", "setup"]
