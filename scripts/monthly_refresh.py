"""Monthly refresh for the Coffee & Tiyul map (runs on the 1st of each month as a scheduled task).

  python3 scripts/monthly_refresh.py run            # do everything below, write reports/YYYY-MM.md + data/sources/pending.json
  python3 scripts/monthly_refresh.py approve ID ... # move reviewed candidates from pending.json onto the map (added_places.json)

What `run` does (all read-only towards the outside world):
 1. Google status + hours for every food place with a Google id (data/sources/google_ids.json) -> data/sources/google_live.json
    (build_data.py hides permanently-closed places, warns on temporarily-closed, and fills unknown hours from Google).
 2. Ministry registry (kasher.info) recheck for places that cite it -> new expiry dates / dropped listings.
 3. Badatz Beit Yosef (badatz.biz) recheck for places that cite it -> still listed?
 4. CoffeeTrail refresh -> new owner-verified carts with stated kashrut within 120 km.
 5. Google sweep (towns + every trailhead) for new carts / food trucks / cafés / "כשר", then reads reviews + hours of new
    places near trails -> candidates with kosher wording in reviews, closed on Shabbat.
Nothing is added to the map automatically: candidates go to pending.json + the report, and a human/Claude approves them.
Google usage is capped (see CAPS) to stay inside the free monthly allowance.
"""
import datetime, html, json, math, pathlib, re, subprocess, sys, time, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC = ROOT / "data/sources"
TODAY = datetime.date.today().isoformat()
RBS = (31.715, 34.99)
CAPS = dict(details=450, sweep=700, reviews=150)
DAYS = ["sun", "mon", "tue", "wed", "thu", "fri", "sat"]
GDAY = {0: "sun", 1: "mon", 2: "tue", 3: "wed", 4: "thu", 5: "fri", 6: "sat"}

def km(a, b, c, d): return math.hypot((a - c) * 111, (b - d) * 95)
def load(p, default):
    p = SRC / p if not isinstance(p, pathlib.Path) else p
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else default
def save(name, obj): (SRC / name).write_text(json.dumps(obj, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
def places():
    P = load(ROOT / "data/places.json", []); return P["places"] if isinstance(P, dict) else P
def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    return urllib.request.urlopen(req, timeout=40).read().decode("utf-8", "replace")

# ---------- 1. Google status + hours ----------
def google_details(pid, fields):
    return json.loads(get(f"https://places.googleapis.com/v1/places/{pid}?languageCode=he", {"X-Goog-FieldMask": fields}))

def hours_from_periods(periods):
    by = {d: [] for d in DAYS}
    for p in periods or []:
        o, c = p.get("open", {}), p.get("close", {})
        if "day" not in o: continue
        by[GDAY[o["day"]]].append(f"{o.get('hour', 0):02d}:{o.get('minute', 0):02d}-{c.get('hour', 23):02d}:{c.get('minute', 59):02d}" if c else "00:00-23:59")
    return {d: (", ".join(v) if v else "closed") for d, v in by.items()}

def refresh_google(report):
    ids, live, n = load("google_ids.json", {}), load("google_live.json", {}), 0
    closed, temp, changed = [], [], []
    names = {p["id"]: p["name_en"] for p in places()}
    for mid, gid in ids.items():
        if not gid or mid not in names: continue
        if n >= CAPS["details"]: break
        try: d = google_details(gid, "businessStatus,regularOpeningHours"); n += 1
        except Exception as e: report.append(f"- ⚠️ Google lookup failed for {names[mid]}: {e}"); continue
        time.sleep(0.1)
        st = d.get("businessStatus", "OPERATIONAL")
        hrs = hours_from_periods((d.get("regularOpeningHours") or {}).get("periods")) if d.get("regularOpeningHours") else None
        old = live.get(mid, {})
        if st == "CLOSED_PERMANENTLY" and old.get("status") != st: closed.append(names[mid])
        if st == "CLOSED_TEMPORARILY" and old.get("status") != st: temp.append(names[mid])
        if hrs and old.get("hours") and hrs != old["hours"]: changed.append(names[mid])
        live[mid] = dict(status=st, hours=hrs, checked=TODAY)
    save("google_live.json", live)
    report += [f"## Google status & hours ({n} places checked)",
               f"- **Permanently closed (now hidden from the map):** {', '.join(closed) or 'none'}",
               f"- **Temporarily closed (warning shown):** {', '.join(temp) or 'none'}",
               f"- **Hours changed:** {', '.join(changed) or 'none'}", ""]

# ---------- 2. Ministry registry (kasher.info) ----------
def registry_page(bid):
    t = get(f"https://kasher.info/b/{bid}/")
    t2 = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", t, flags=re.S)
    s = " | ".join(l.strip() for l in html.unescape(re.sub(r"<[^>]+>", "\n", t2)).split("\n") if l.strip())
    i = s.find("› | חיפוש"); s = s[i:s.find("באותו יישוב", i) if s.find("באותו יישוב", i) > 0 else None]
    v = re.search(r"עד (\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    return dict(official="אינו מופיע במאגר" not in s and "מופיע במאגר הרשמי" in s,
                valid=f"{v.group(3)}-{int(v.group(2)):02d}-{int(v.group(1)):02d}" if v else None,
                level=(re.search(r"רמת כשרות \| ([^|]+)", s) or [None, None])[1])

def refresh_registry(report):
    upd, notes = load("registry_live.json", {}), []
    for p in places():
        bid = next((m.group(1) for u in p.get("source_urls", []) for m in [re.search(r"kasher\.info/b/(\d+)", u)] if m), None)
        if not bid or p.get("kashrut_status") != "official": continue
        try: r = registry_page(bid)
        except Exception as e: notes.append(f"- ⚠️ registry page failed for {p['name_en']}: {e}"); continue
        time.sleep(0.3)
        if not r["official"]: notes.append(f"- ❗ **{p['name_en']}** is no longer listed in the official registry – check it.")
        elif r["valid"] and r["valid"] != p.get("kashrut_valid_until"):
            notes.append(f"- {p['name_en']}: certificate now valid until {r['valid']} (was {p.get('kashrut_valid_until') or 'unknown'}).")
        upd[p["id"]] = dict(r, checked=TODAY)
    save("registry_live.json", upd)
    expired = [p["name_en"] for p in places() if (upd.get(p["id"], {}).get("valid") or p.get("kashrut_valid_until") or "9999") < TODAY]
    report += ["## Ministry registry recheck"] + (notes or ["- no changes"]) + [f"- **Expired certificates:** {', '.join(expired) or 'none'}", ""]

# ---------- 3. Badatz Beit Yosef ----------
def refresh_badatz(report):
    notes = []
    for p in places():
        if not any("badatz.biz" in u for u in p.get("source_urls", [])): continue
        m = re.search(r"badatz\.biz, checked [^)]*\): '([^']+)'", p.get("kashrut_note") or "")   # the badatz's own listing name
        q = re.split(r"\s[–-]\s|,", m.group(1))[0].strip() if m else re.split(r"[(–-]", p["name_he"])[0].strip()
        try: t = get("https://www.badatz.biz/search/?qs=" + urllib.parse.quote(q) + "&qclass=-1&qcity=-1")
        except Exception as e: notes.append(f"- ⚠️ badatz.biz failed for {p['name_en']}: {e}"); continue
        time.sleep(0.4)
        if "כתובת:" not in t: notes.append(f"- ❗ **{p['name_en']}** not found on Badatz Beit Yosef's list this month – check it.")
    report += ["## Badatz Beit Yosef recheck"] + (notes or ["- all still listed"]) + [""]

# ---------- 4 + 5. New places ----------
def draft(name_he, lat, lng, maps, note, status, level="unconfirmed", body="not stated", typ="cafe", hours=None, ig=None, src=None):
    import hashlib
    return dict(id="new-" + hashlib.md5((name_he + str(lat)).encode()).hexdigest()[:8], type=typ, name_he=name_he, name_en=name_he,
                lat=round(lat, 5), lng=round(lng, 5), coords_confidence="exact (Google/CoffeeTrail pin)", area="SET AREA",
                kashrut_body=body, kashrut_level=level, kashrut_status=status, kashrut_note=note, dairy_meat="unconfirmed",
                hours={"by_day": hours or {d: None for d in DAYS}, "status": "third_party" if hours else "unconfirmed", "notes": ""},
                instagram=ig, website=None, phone=None, google_maps_url=maps, source_urls=src or [maps], last_checked=TODAY,
                seasonal_notes="", my_notes=f"About {round(km(lat, lng, *RBS))} km from RBS.", visited=False)

def new_coffeetrail(pending):
    try: subprocess.run([sys.executable, str(ROOT / "scripts/coffeetrail_index.py")], check=True, capture_output=True, timeout=3000)
    except Exception as e: return [f"- ⚠️ CoffeeTrail refresh failed: {e}"]
    sys.path.insert(0, str(ROOT / "scripts")); import add_place as AP
    P, out = places(), []
    for c in load("coffeetrail_index.json", {"carts": []})["carts"]:
        if not c["lat"] or c["open_on_shabbat"] or not c["kashrut_text"] or not c["verified_listing"]: continue
        if km(c["lat"], c["lng"], *RBS) > 120 or any(km(p["lat"], p["lng"], c["lat"], c["lng"]) < 0.3 for p in P): continue
        body, level, status = AP.kashrut(c["kashrut_text"], True)
        e = draft(c["name"], c["lat"], c["lng"], "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(f"{c['name']} {c['address']}"),
                  f"CoffeeTrail owner-verified listing: '{c['kashrut_text']}'. Certificate not seen.", status, level, body, "cart",
                  {k: (c["hours"] or {}).get(k) for k in DAYS} if c["hours"] else None,
                  f"https://www.instagram.com/{c['instagram_handle']}" if c.get("instagram_handle") else None, [c["url"]])
        if e["id"] not in pending: pending[e["id"]] = e; out.append(f"- {c['name']} ({c['address']}): \"{c['kashrut_text']}\" → `{e['id']}`")
    return out

def new_google(pending):
    before = set(load("places_sweep.json", {}))
    for args in (["--queries", "עגלת קפה,פודטראק,בית קפה,כשר"], ["--trailheads", "--queries", "עגלת קפה,פודטראק,כשר"]):
        subprocess.run([sys.executable, str(ROOT / "scripts/places_sweep.py"), "--max", str(CAPS["sweep"] // 2)] + args, capture_output=True, timeout=3000)
    G, P = load("places_sweep.json", {}), places()
    H = [p for p in P if p["type"] == "hike"]
    EAT = re.compile(r"cafe|coffee|bakery|pastry|food_truck|restaurant|pizza|breakfast|brunch|ice_cream|sandwich|hamburger|fast_food|meal_takeaway|deli|dessert|falafel|shawarma")
    new = [v for v in G.values() if v["id"] not in before and v["status"] == "OPERATIONAL" and any(EAT.search(t) for t in v["types"])
           and not any(km(p["lat"], p["lng"], v["lat"], v["lng"]) < 0.08 for p in P) and min(km(h["lat"], h["lng"], v["lat"], v["lng"]) for h in H) <= 3]
    out, n = [f"- Google found {len(new)} new eateries within 3 km of a trail."], 0
    for v in new[:CAPS["reviews"]]:
        try: d = google_details(v["id"], "reviews,regularOpeningHours"); n += 1
        except Exception: continue
        time.sleep(0.15)
        revs = [(x.get("relativePublishTimeDescription", ""), (x.get("originalText") or x.get("text") or {}).get("text", "")) for x in d.get("reviews", [])]
        pos = [(t, x) for t, x in revs if re.search(r'כשר|kosher|מהדרין|השגחה|תעודת כשרות|בד"?ץ|רבנות', x, re.I)]
        neg = [x for _, x in pos if re.search(r"לא כשר|אינו כשר|not kosher|non.?kosher|no kosher|הוסרה הכשרות|אין תעודת|ללא תעודת", x, re.I)]
        sat = any(p.get("open", {}).get("day") == 6 and p["open"].get("hour", 0) < 16 for p in (d.get("regularOpeningHours") or {}).get("periods", []))
        if not pos or neg or sat: continue
        t, txt = pos[0]; m = re.search(r".{0,80}(כשר|kosher|מהדרין|השגחה|בד\"?ץ|רבנות).{0,60}", txt, re.I | re.S)
        q = (m.group(0) if m else txt[:140]).replace("\n", " ")
        cid = re.search(r"cid=(\d+)", v.get("maps") or ""); link = f"https://maps.google.com/?cid={cid.group(1)}" if cid else v["maps"]
        e = draft(v["name"].split("|")[0].strip(), v["lat"], v["lng"], link, f"Google review ({t}): \"{q}\". Certificate not seen.", "third_party",
                  hours=hours_from_periods((d.get("regularOpeningHours") or {}).get("periods")) if d.get("regularOpeningHours") else None)
        e["google_place_id"] = v["id"]
        if e["id"] not in pending: pending[e["id"]] = e; out.append(f"- {e['name_he']} ({v.get('address', '')}): review {t}: \"{q}\" → `{e['id']}`")
    out.append(f"- Reviews read for {n} places.")
    return out

def run():
    report = [f"# Coffee & Tiyul – monthly refresh {TODAY[:7]}", ""]
    refresh_google(report); refresh_registry(report); refresh_badatz(report)
    pending = load("pending.json", {})
    report += ["## New candidates (NOT on the map yet – review, then `approve`)", "### CoffeeTrail (owner states kashrut)"] + (new_coffeetrail(pending) or ["- none"])
    report += ["### Google (kosher mentioned in reviews, closed on Shabbat)"] + new_google(pending)
    save("pending.json", pending)
    (ROOT / "reports").mkdir(exist_ok=True)
    (ROOT / f"reports/{TODAY[:7]}.md").write_text("\n".join(report) + "\n", encoding="utf-8")
    subprocess.run([sys.executable, str(ROOT / "scripts/build_data.py")], check=True)
    print("\n".join(report))

def approve(ids):
    pending, A = load("pending.json", {}), load("added_places.json", [])
    P = places()
    for i in ids:
        e = pending.pop(i)
        if e["area"] == "SET AREA":
            e["area"] = min(P, key=lambda p: km(p["lat"], p["lng"], e["lat"], e["lng"]))["area"]
        e.pop("google_place_id", None); A.append(e); print("added", i, e["name_he"])
    save("added_places.json", A); save("pending.json", pending)
    subprocess.run([sys.executable, str(ROOT / "scripts/build_data.py")], check=True)

if __name__ == "__main__":
    if sys.argv[1:2] == ["run"]: run()
    elif sys.argv[1:2] == ["approve"]: approve(sys.argv[2:])
    else: print(__doc__)
