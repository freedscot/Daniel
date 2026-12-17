"""Google Places sweep: list every eatery in each town, so nothing is missed by forgetting to search.

Step 1 of the two-step process (see README): this only FINDS candidates. It never decides kashrut.
Output: data/sources/places_sweep.json  (raw candidates, one row per Google place, with which searches found it)

The API key is NOT in this file: the session's network proxy adds the X-Goog-Api-Key header,
or, if set, it is read from the GOOGLE_PLACES_KEY environment variable.
Hard limit: stops after MAX_CALLS requests (Google gives 5,000 free Text Search Pro calls a month).

Usage:  python3 scripts/places_sweep.py [--towns "צור הדסה,בר גיורא"] [--max 800] [--dry]
"""
import argparse, json, os, pathlib, sys, time, urllib.request, urllib.error

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data/sources/places_sweep.json"
URL = "https://places.googleapis.com/v1/places:searchText"
# Pro-tier fields only (no rating/hours/website, which are the pricier Enterprise tier).
FIELDS = "places.id,places.displayName,places.formattedAddress,places.location,places.types,places.primaryType,places.businessStatus,places.googleMapsUri,nextPageToken"

# Search areas (centre lat, lng, half-size in metres). Centres checked against OpenStreetMap on 2026-11-29.
# Each search is RESTRICTED to the square around the centre, so results can't come from elsewhere.
# Busy towns are split into tiles because one search returns at most 60 places.
TOWNS = {
    "בית שמש מרכז": (31.7462, 34.9886, 1500), "בית שמש צפון": (31.7600, 34.9800, 1200),
    "רמת בית שמש א": (31.7145, 34.9947, 1300), "רמת בית שמש ב-ג": (31.7050, 34.9800, 1300),
    "צור הדסה": (31.7156, 35.0948, 1500), "בר גיורא ומבוא ביתר": (31.7260, 35.0900, 1700),
    "צפרירים וגבעת ישעיהו": (31.6650, 34.9450, 1500), "נווה מיכאל ואביעזר": (31.6780, 35.0110, 1500),
    "שריגים, תירוש ונחושה": (31.6500, 34.9300, 2500), "זכריה": (31.7097, 34.9440, 1000), "מטע": (31.7169, 35.0615, 900),
    "שורש ושואבה": (31.7980, 35.0720, 1300), "נווה אילן ואבו גוש": (31.8060, 35.0950, 1500),
    "קריית ענבים ומעלה החמישה": (31.8130, 35.1160, 1200), "אבן ספיר, אורה ועמינדב": (31.7580, 35.1430, 1500),
    "צובה וגליטה": (31.7826, 35.1206, 1000), "מוצא, בית זית ועין חמד": (31.7900, 35.1500, 1500),
    "אשתאול": (31.7801, 35.0097, 1500), "תעוז, צלפון ובקוע": (31.8100, 34.9500, 2500), "נחשון ולטרון": (31.8350, 34.9700, 2000),
    "מבשרת ציון": (31.8057, 35.1527, 2000),
    "אפרת": (31.6560, 35.1530, 2000), "אלון שבות וכפר עציון": (31.6530, 35.1200, 1800), "צומת הגוש ונווה דניאל": (31.6720, 35.1350, 1800),
    "מודיעין": (31.9085, 35.0069, 3000),
    # Round 2 (30 Nov 2026): rural areas further out, around the newer hikes
    "עין כרם": (31.7680, 35.1620, 1000), "ים המלח צפון – קליה ועינות צוקים": (31.7400, 35.4400, 7000),
    "עין גדי ומצפה שלם": (31.5000, 35.3900, 6000), "לכיש – נחושה, עמציה, נהורה": (31.5800, 34.8500, 6000),
    "יער להב וסביבה": (31.3900, 34.8700, 6000), "שחריה וכפרי קריית גת": (31.6100, 34.7500, 5000),
    "תל שחר, כפר מנחם, גלאון": (31.7200, 34.8300, 5000), "גזר, כרמי יוסף, משמר איילון": (31.8700, 34.9200, 5000),
    "עמק איילון ונווה שלום": (31.8300, 34.9900, 3500), "גוש עציון דרום – כרמי צור, בת עין, מגדל עוז": (31.6100, 35.1200, 4500),
    "תקוע, נוקדים, כפר אלדד": (31.6400, 35.2400, 4000), "חוף אשקלון וניצנים": (31.7100, 34.6100, 6000),
    "יתיר ומיתר": (31.3400, 35.0300, 6000), "פלמחים ויבנה כפרי": (31.9000, 34.7300, 5000),
}
QUERIES = ["בית קפה", "מסעדה", "פיצה", "מאפייה", "עגלת קפה", "פודטראק"]

def call(body, calls):
    headers = {"Content-Type": "application/json", "X-Goog-FieldMask": FIELDS}
    if os.environ.get("GOOGLE_PLACES_KEY"):  # fallback when the key is an environment variable, not a network secret
        headers["X-Goog-Api-Key"] = os.environ["GOOGLE_PLACES_KEY"]
    req = urllib.request.Request(URL, data=json.dumps(body).encode(), method="POST", headers=headers)
    calls[0] += 1
    with urllib.request.urlopen(req, timeout=40) as r:
        return json.load(r)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--towns", default="")
    ap.add_argument("--queries", default="")
    ap.add_argument("--max", type=int, default=800)
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--trailheads", action="store_true")
    ap.add_argument("--checked", default="", help="with --trailheads: only hikes whose last_checked equals this date (new ones)")
    ap.add_argument("--min-km", type=float, default=0, help="with --trailheads: only hikes at least this far from RBS")
    a = ap.parse_args()
    towns = {k: v for k, v in TOWNS.items() if not a.towns or k in a.towns.split("|")}
    if a.trailheads:  # search a ~2 km square around every hike trailhead not already inside a search area
        P = json.loads((ROOT / "data/places.json").read_text(encoding="utf-8")); P = P["places"] if isinstance(P, dict) else P
        inside = lambda la, ln: any(abs(la - t[0]) <= t[2] / 111000 and abs(ln - t[1]) <= t[2] / 95000 for t in TOWNS.values())
        towns, seen = {}, []
        for h in P:
            if h["type"] != "hike": continue
            if a.checked and h.get("last_checked") != a.checked: continue
            if a.min_km and ((h["lat"] - 31.715) ** 2 * 111 ** 2 + (h["lng"] - 34.99) ** 2 * 95 ** 2) ** 0.5 < a.min_km: continue
            la, ln = h.get("trailhead_lat") or h["lat"], h.get("trailhead_lng") or h["lng"]
            if inside(la, ln) or any(abs(la - x) < 0.015 and abs(ln - y) < 0.018 for x, y in seen): continue
            seen.append((la, ln)); towns["trailhead: " + h["name_en"][:40]] = (la, ln, 2000)
    queries = a.queries.split(",") if a.queries else QUERIES
    found = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    calls = [0]
    for town, (lat, lng, rad) in towns.items():
        for q in queries:
            dlat, dlng = rad / 111000, rad / 95000
            body = {"textQuery": q, "languageCode": "he", "regionCode": "IL", "pageSize": 20,
                    "locationRestriction": {"rectangle": {"low": {"latitude": lat - dlat, "longitude": lng - dlng},
                                                          "high": {"latitude": lat + dlat, "longitude": lng + dlng}}}}
            for page in range(3):
                if calls[0] >= a.max:
                    print(f"STOP: reached --max {a.max} calls"); save(found); print_summary(found, calls); return
                if a.dry:
                    print("would call:", body["textQuery"]); break
                try:
                    d = call(body, calls)
                except urllib.error.HTTPError as e:
                    print("HTTP", e.code, e.read()[:300].decode(errors="replace")); save(found); sys.exit(1)
                for p in d.get("places", []):
                    loc = p.get("location", {})
                    row = found.setdefault(p["id"], dict(id=p["id"], name=p.get("displayName", {}).get("text"),
                        address=p.get("formattedAddress"), lat=loc.get("latitude"), lng=loc.get("longitude"),
                        types=p.get("types", []), primary=p.get("primaryType"), status=p.get("businessStatus"),
                        maps=p.get("googleMapsUri"), town=town, found_by=[]))
                    if f"{q} @ {town}" not in row["found_by"]:
                        row["found_by"].append(f"{q} @ {town}")
                tok = d.get("nextPageToken")
                if not tok:
                    break
                body = {**body, "pageToken": tok}
                time.sleep(1.5)
        save(found)
        print(f"{town}: total candidates so far {len(found)}, calls {calls[0]}")
    print_summary(found, calls)

def save(found):
    if not found:
        return
    OUT.write_text(json.dumps(found, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")

def print_summary(found, calls):
    print(f"calls used: {calls[0]}  candidates: {len(found)}")

if __name__ == "__main__":
    main()
