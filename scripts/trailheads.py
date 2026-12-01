"""Find real trailhead parking/entrance pins (and Hebrew names) for hikes whose pin is approximate.
Writes data/sources/trailheads.json: {hike_id: {lat, lng, what, name_he?}} – applied by build_data.py."""
import json, math, pathlib, re, time, urllib.request
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "data/sources/trailheads.json"
def km(a, b, c, d): return math.hypot((a - c) * 111, (b - d) * 95)
def search(q, lat, lng, lang="he", r=4000.0):
    body = {"textQuery": q, "languageCode": lang, "regionCode": "IL", "pageSize": 5,
            "locationBias": {"circle": {"center": {"latitude": lat, "longitude": lng}, "radius": r}}}
    req = urllib.request.Request("https://places.googleapis.com/v1/places:searchText", data=json.dumps(body).encode(), method="POST",
          headers={"Content-Type": "application/json", "X-Goog-FieldMask": "places.displayName,places.location,places.types,places.primaryType,places.formattedAddress"})
    time.sleep(0.2)
    return json.load(urllib.request.urlopen(req, timeout=30)).get("places", [])
PARK = re.compile(r"חניון|חנייה|חניה|parking|כניסה ל|entrance|trailhead|תחילת המסלול|תחילת שביל", re.I)
def main():
    P = json.loads((ROOT / "data/places.json").read_text(encoding="utf-8")); P = P["places"] if isinstance(P, dict) else P
    out = json.loads(OUT.read_text(encoding="utf-8")) if OUT.exists() else {}
    heb = lambda s: bool(re.search(r"[א-ת]", s or ""))
    calls = 0
    for h in P:
        if h["type"] != "hike" or h["id"] in out or not h["coords_confidence"].startswith("approx"): continue
        lat, lng = h["trailhead_lat"] or h["lat"], h["trailhead_lng"] or h["lng"]
        core = re.split(r"[:–\-|(]", h["name_en"])[0].strip()
        rec = {}
        for q in ([f"חניון {h['name_he']}"] if heb(h["name_he"]) else []) + [f"{core} parking", f"{core} trailhead"]:
            calls += 1
            for g in search(q, lat, lng):
                n, gl = g["displayName"]["text"], g["location"]
                if km(lat, lng, gl["latitude"], gl["longitude"]) > 4: continue
                if "parking" in (g.get("types") or []) or PARK.search(n):
                    rec = dict(lat=round(gl["latitude"], 5), lng=round(gl["longitude"], 5), what=n); break
            if rec: break
        if not heb(h["name_he"]):
            calls += 1
            g = next((g for g in search(core, lat, lng) if heb(g["displayName"]["text"]) and km(lat, lng, g["location"]["latitude"], g["location"]["longitude"]) < 5), None)
            if g: rec["name_he"] = g["displayName"]["text"]
        out[h["id"]] = rec
    OUT.write_text(json.dumps(out, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"calls {calls}; hikes checked {len(out)}; trailhead found {sum(1 for v in out.values() if 'lat' in v)}; Hebrew name found {sum(1 for v in out.values() if 'name_he' in v)}")
if __name__ == "__main__": main()
