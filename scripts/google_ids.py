"""Find (once) and store the Google place id for every food place, in data/sources/google_ids.json.
Used by the monthly refresh (status/hours) and by the app's live-hours button.
Uses Text Search restricted to a ~300 m square around the pin; only names that match are accepted."""
import json, math, pathlib, re, sys, time, unicodedata, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data/sources/google_ids.json"
FIN = str.maketrans("ךםןףץ", "כמנפצ")

def fold(x):
    x = unicodedata.normalize("NFD", str(x or "").lower()); x = re.sub(r"[̀-֑ͯ-ׇ]", "", x).translate(FIN)
    return re.sub(r"(.)\1+", r"\1", re.sub(r"[^a-z0-9א-ת]", "", x))

def words(x):
    return {fold(w) for w in re.split(r"[\s\-–|,()/'\"׳.]+", str(x or "")) if len(fold(w)) >= 3}

def search(q, lat, lng, r=300):
    d = r / 111000
    body = {"textQuery": q, "languageCode": "he", "regionCode": "IL", "pageSize": 5,
            "locationRestriction": {"rectangle": {"low": {"latitude": lat - d, "longitude": lng - d * 1.17},
                                                  "high": {"latitude": lat + d, "longitude": lng + d * 1.17}}}}
    req = urllib.request.Request("https://places.googleapis.com/v1/places:searchText", data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-Goog-FieldMask": "places.id,places.displayName,places.location"})
    return json.load(urllib.request.urlopen(req, timeout=30)).get("places", [])

def main(max_calls=400):
    P = json.loads((ROOT / "data/places.json").read_text(encoding="utf-8")); P = P["places"] if isinstance(P, dict) else P
    ids = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    sweep = json.loads((ROOT / "data/sources/places_sweep.json").read_text(encoding="utf-8"))
    by_cid = {}
    for v in sweep.values():
        m = re.search(r"cid=(\d+)", v.get("maps") or "")
        if m: by_cid[m.group(1)] = v["id"]
    calls = 0
    for p in P:
        if p["type"] == "hike" or p["id"] in ids: continue
        m = re.search(r"cid=(\d+)", p.get("google_maps_url") or "")
        if m and m.group(1) in by_cid:
            ids[p["id"]] = by_cid[m.group(1)]; continue
        if calls >= max_calls: break
        found = None
        for q in (p["name_he"], p["name_en"]):
            if not q or found: continue
            calls += 1
            try: res = search(q, p["lat"], p["lng"])
            except Exception as e: print("ERR", p["id"], e); break
            time.sleep(0.2)
            for g in res:
                n = g["displayName"]["text"]
                if (words(n) & (words(p["name_he"]) | words(p["name_en"]))) or fold(n)[:5] in fold(p["name_he"]) + fold(p["name_en"]):
                    found = g["id"]; break
        ids[p["id"]] = found  # None = searched, not found (won't be retried until removed)
    OUT.write_text(json.dumps(ids, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    food = [p for p in P if p["type"] != "hike"]
    print(f"calls {calls}; food places {len(food)}; with Google id {sum(1 for p in food if ids.get(p['id']))}; not found {sum(1 for p in food if p['id'] in ids and not ids[p['id']])}")

if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 400)
