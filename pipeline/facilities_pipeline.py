#!/usr/bin/env python3
"""Golden Hour Map - Telangana: automated facilities pipeline.

Builds the master list of emergency-capable health facilities by combining:
  * OpenStreetMap hospitals (downloaded fresh from the Overpass API on every run)
  * The latest PM-JAY/CGHS empanelment snapshot (manual download, dropped into data/pmjay/)
  * District boundaries from OpenStreetMap (for district assignment and checks)
  * Nominatim geocoding for PM-JAY hospitals that cannot be matched to OpenStreetMap

Only the Python standard library is required. xlrd is needed only to read .xls PM-JAY files
(pip install xlrd); CSV exports of the PM-JAY file work without it.

Usage:
  python facilities_pipeline.py                 # full run (fresh OSM + geocoding new hospitals)
  python facilities_pipeline.py --no-geocode    # skip geocoding (faster test run)
  python facilities_pipeline.py --reuse-osm     # reuse today's cached OSM download

Outputs (in output/):
  facilities.csv         master table for travel-time and coverage work
  excluded.csv           audit trail: every facility left out, and why
  pmjay_unresolved.csv   PM-JAY hospitals with no usable location
  changes.csv            new / removed / moved / re-classified facilities vs the previous run
  run_report.json        counts, quality checks and data dates (feeds the dashboard's Data health page)
A dated copy of every output is kept in history/<YYYY-MM-DD>/.
"""
import argparse, collections, csv, datetime, difflib, glob, json, math, os, re, shutil, statistics, sys, time, urllib.error, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TODAY = datetime.date.today().isoformat()


# ----------------------------------------------------------------------------- helpers
def load_config():
    with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
        return json.load(f)


def log(msg):
    print(f"[{datetime.datetime.now():%H:%M:%S}] {msg}", flush=True)


def http_post(url, data, ua, timeout=300):
    req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": data}).encode(), headers={"User-Agent": ua})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


ORS_STATE = {"disabled": False}


def http_get(url, params, ua, timeout=60, extra_headers=None):
    req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params), headers={"User-Agent": ua, **(extra_headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def overpass(cfg, query):
    """Run an Overpass query with retries and server fallback (exponential backoff)."""
    last = None
    for attempt in range(cfg.get("overpass_attempts", 5)):
        for url in cfg["overpass_urls"]:
            try:
                return http_post(url, query, cfg["user_agent"])
            except Exception as e:  # server busy / timeout
                last = e
                log(f"  Overpass {url} failed ({e}); retrying")
        time.sleep(30 * (2 ** attempt))
    raise RuntimeError(f"Overpass unavailable: {last}")


def latest_cache(cache_dir, prefix):
    files = sorted(glob.glob(os.path.join(cache_dir, prefix + "_*.json")))
    return files[-1] if files else None


def fetch_with_cache_fallback(cfg, query, cache_dir, prefix, report_warnings):
    """Download from Overpass; if every server fails, fall back to the most recent cached download (flagged as
    stale in run_report.json) instead of stopping the whole refresh."""
    path = os.path.join(cache_dir, f"{prefix}_{TODAY}.json")
    try:
        data = overpass(cfg, query)
        json.dump(data, open(path, "w"))
        return data
    except RuntimeError as e:
        old = latest_cache(cache_dir, prefix)
        if not old:
            raise
        msg = f"Overpass unavailable ({e}); used cached {os.path.basename(old)} instead (data may be stale)"
        log("  WARNING: " + msg)
        report_warnings.append(msg)
        return json.load(open(old))


def haversine_m(lat1, lon1, lat2, lon2):
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def kw_match(text, keywords):
    """Return the keywords found in text (word-boundary match for alphabetic keywords)."""
    t = " " + (text or "").lower() + " "
    hits = []
    for k in keywords:
        k2 = k.lower()
        if re.fullmatch(r"[a-z ]+", k2.strip()):
            if re.search(r"(?<![a-z])" + re.escape(k2.strip()) + r"(?![a-z])", t):
                hits.append(k.strip())
        elif k2 in t:
            hits.append(k.strip())
    return hits


def norm_district(name, cfg):
    if not name:
        return ""
    k = re.sub(r"[^a-z ]", " ", name.lower().replace("district", ""))
    k = re.sub(r"\s+", " ", k).strip()
    if k in cfg["district_aliases"]:
        return cfg["district_aliases"][k]
    best = difflib.get_close_matches(k, cfg["district_aliases"].keys(), n=1, cutoff=0.8)
    return cfg["district_aliases"][best[0]] if best else name.strip().title()


def norm_name(name, cfg):
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"\(.*?\)", " ", s)                      # drop bracketed notes, e.g. "(A unit of ...)"
    s = re.sub(r"\ba unit of\b.*$", " ", s)
    s = re.sub(r"\bhos?pi?t[ai]?a?l\w*", "hospital", s)     # typos: hosptial, hospial, hospitl
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    for k, v in cfg.get("name_aliases", {}).items():   # well-known long/short forms, e.g. MGM, NIMS, MNJ
        s = re.sub(r"\b" + re.escape(k) + r"\b", v, s)
    words = []
    for w in s.split():
        w = cfg["name_abbreviations"].get(w, w)
        words.extend(w.split())
    return " ".join(words)


def name_tokens(name, cfg):
    stop = set(cfg["name_stopwords"])
    return {w for w in norm_name(name, cfg).split() if w not in stop and len(w) > 1}


def name_similarity(a, b, cfg):
    """Name similarity from 0 to 1.
    base = 0.6 x Jaccard(word sets) + 0.4 x character similarity.
    If the smaller word set (2+ distinctive words) is fully contained in the larger one, score at least 0.85
    (handles corporate prefixes such as "Quality Care India Ltd Care Hospitals - Nampally" vs "Care Hospital, Nampally")."""
    ta, tb = name_tokens(a, cfg), name_tokens(b, cfg)
    jac = len(ta & tb) / len(ta | tb) if (ta | tb) else 0.0
    ca, cb = " ".join(sorted(ta)), " ".join(sorted(tb))
    char = difflib.SequenceMatcher(None, ca, cb).ratio() if ca and cb else 0.0
    base = 0.6 * jac + 0.4 * char
    small, large = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if len(small) >= 2 and small <= large:
        base = max(base, 0.85)
    return base


# ----------------------------------------------------------------------------- geometry
def assemble_rings(ways):
    """Join way geometries (lists of (lat, lon)) end-to-end into closed rings."""
    segs = [list(w) for w in ways if len(w) >= 2]
    rings = []
    while segs:
        ring = segs.pop(0)
        changed = True
        while changed and ring[0] != ring[-1]:
            changed = False
            for i, s in enumerate(segs):
                if s[0] == ring[-1]:
                    ring += s[1:]
                elif s[-1] == ring[-1]:
                    ring += s[::-1][1:]
                elif s[-1] == ring[0]:
                    ring = s[:-1] + ring
                elif s[0] == ring[0]:
                    ring = s[::-1][:-1] + ring
                else:
                    continue
                segs.pop(i)
                changed = True
                break
        if len(ring) >= 4:
            rings.append(ring)
    return rings


def point_in_ring(lat, lon, ring):
    inside = False
    n = len(ring)
    j = n - 1
    for i in range(n):
        yi, xi = ring[i]
        yj, xj = ring[j]
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


class Districts:
    def __init__(self, polys):
        self.polys = polys  # name -> {"rings": [...], "bbox": (s, w, n, e)}

    def locate(self, lat, lon):
        for name, p in self.polys.items():
            s, w, n, e = p["bbox"]
            if s <= lat <= n and w <= lon <= e and any(point_in_ring(lat, lon, r) for r in p["rings"]):
                return name
        return ""

    def bbox(self):
        bs = [p["bbox"] for p in self.polys.values()]
        return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))

    def boundary_sample(self, step=5):
        pts = []
        for p in self.polys.values():
            for r in p["rings"]:
                pts.extend(r[::step])
        return pts


def fetch_districts(cfg, cache_dir, reuse):
    path = os.path.join(cache_dir, "districts.json")
    if reuse and os.path.exists(path):
        polys = json.load(open(path))
        return Districts({k: {"rings": [[tuple(p) for p in r] for r in v["rings"]], "bbox": tuple(v["bbox"])} for k, v in polys.items()})
    log("Downloading district boundaries from OpenStreetMap ...")
    q = f'[out:json][timeout:300];area["wikidata"="{cfg["state_wikidata"]}"]->.t;' \
        f'rel(area.t)["boundary"="administrative"]["admin_level"="5"];out geom;'
    data = overpass(cfg, q)
    polys = {}
    for rel in data.get("elements", []):
        name = norm_district(rel.get("tags", {}).get("name:en") or rel.get("tags", {}).get("name", ""), cfg)
        ways = [[(g["lat"], g["lon"]) for g in m.get("geometry", [])] for m in rel.get("members", [])
                if m.get("type") == "way" and m.get("role") in ("outer", "")]
        rings = assemble_rings(ways)
        if not rings:
            continue
        lats = [p[0] for r in rings for p in r]
        lons = [p[1] for r in rings for p in r]
        polys[name] = {"rings": rings, "bbox": (min(lats), min(lons), max(lats), max(lons))}
    json.dump(polys, open(path, "w"))
    log(f"  {len(polys)} districts loaded")
    return Districts(polys)


# ----------------------------------------------------------------------------- OpenStreetMap facilities
def fetch_osm(cfg, districts, cache_dir, reuse, warnings=None):
    path = os.path.join(cache_dir, f"osm_facilities_{TODAY}.json")
    if reuse and os.path.exists(path):
        return json.load(open(path))
    s, w, n, e = districts.bbox()
    b = cfg["bbox_buffer_deg"]
    bb = f"{s - b},{w - b},{n + b},{e + b}"
    log("Downloading OpenStreetMap hospitals (Telangana + border area) ...")
    q = (f'[out:json][timeout:300];('
         f'nwr["amenity"="hospital"]({bb});nwr["healthcare"="hospital"]({bb});'
         f'nwr["amenity"="clinic"]["emergency"="yes"]({bb});nwr["amenity"="clinic"]["opening_hours"~"24/7"]({bb});'
         f');out center meta;')
    return fetch_with_cache_fallback(cfg, q, cache_dir, "osm_facilities", warnings if warnings is not None else [])


def approx_km(lat1, lon1, lat2, lon2):
    """Fast flat-earth distance in km (accurate to ~1% at these scales)."""
    dx = (lon2 - lon1) * math.cos(math.radians((lat1 + lat2) / 2)) * 111.32
    dy = (lat2 - lat1) * 110.57
    return math.hypot(dx, dy)


def parse_osm(data, cfg, districts):
    border_pts = districts.boundary_sample(step=20)
    out = []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")
        if lat is None:
            continue
        status = (tags.get("operational_status", "") + " " + tags.get("opening_hours", "")).lower()
        if "closed" in status or "disused" in status or "abandoned" in status:
            continue
        district = districts.locate(lat, lon)
        dist_border = 0.0
        if not district:
            dist_border = min(approx_km(lat, lon, p[0], p[1]) for p in border_pts)
            if dist_border > cfg["border_km"]:
                continue
        out.append({
            "osm_id": f'{el["type"]}/{el["id"]}', "name": tags.get("name:en") or tags.get("name", ""),
            "lat": round(lat, 6), "lon": round(lon, 6), "district": district, "outside_state": not district,
            "km_outside_border": round(dist_border, 1), "amenity": tags.get("amenity", ""),
            "emergency": tags.get("emergency", ""), "opening_hours": tags.get("opening_hours", ""),
            "speciality": " ".join(tags.get(k, "") for k in ("healthcare:speciality", "health_facility:type", "healthcare")),
            "operator_type": tags.get("operator:type", ""), "operator": tags.get("operator", ""),
            "phone": tags.get("phone", tags.get("contact:phone", "")), "website": tags.get("website", tags.get("contact:website", "")),
            "last_edit": el.get("timestamp", ""), "check_date": tags.get("check_date", tags.get("survey:date", "")),
            "n_tags": len(tags),
        })
    return out


def fetch_locator(cfg, districts, cache_dir, reuse, warnings=None):
    """Second OSM download used only to FIND locations of PM-JAY hospitals: every health-related point
    (clinics, doctors, health centres...) plus named places (towns, villages, suburbs) inside Telangana."""
    path = os.path.join(cache_dir, f"osm_locator_{TODAY}.json")
    if reuse and os.path.exists(path):
        return json.load(open(path))
    log("Downloading OSM health points and place names (for locating PM-JAY hospitals) ...")
    q = (f'[out:json][timeout:300];area["wikidata"="{cfg["state_wikidata"]}"]->.t;('
         f'nwr["amenity"~"^(clinic|doctors|hospital)$"](area.t);nwr["healthcare"](area.t);'
         f'node["place"~"^(city|town|village|suburb|neighbourhood|hamlet|quarter|locality)$"](area.t););out center tags;')
    return fetch_with_cache_fallback(cfg, q, cache_dir, "osm_locator", warnings if warnings is not None else [])


def parse_locator(data, cfg, districts):
    pois, places = [], []
    for el in data.get("elements", []):
        tags = el.get("tags", {})
        lat = el.get("lat") or el.get("center", {}).get("lat")
        lon = el.get("lon") or el.get("center", {}).get("lon")
        name = tags.get("name:en") or tags.get("name", "")
        if lat is None or not name:
            continue
        rec = {"name": name, "lat": round(lat, 6), "lon": round(lon, 6), "district": districts.locate(lat, lon),
               "osm_id": f'{el["type"]}/{el["id"]}', "ptype": tags.get("place", "")}
        if "place" in tags:
            rec["key"] = re.sub(r"[^a-z]", "", name.lower())
            places.append(rec)
        else:
            pois.append(rec)
    return pois, places


def locate_by_poi(p, pois_by_d, nb, cfg):
    """Match a PM-JAY hospital to any OSM health point (clinic/doctors/health centre) by name."""
    scored = []
    for d2, penalty in [(p["district"], 0.0)] + [(d, 0.05) for d in nb.get(p["district"], [])]:
        for o in pois_by_d.get(d2, []):
            s = name_similarity(p["name"], o["name"], cfg)
            pp, op = place_part(p["name"]), place_part(o["name"])
            if re.search(GOVT_PLACE_NAMED, p["name"].lower()) and pp and (pp == op or pp in op.split()) and \
                    kw_match(o["name"], cfg["govt_name_markers"] + cfg["primary_care_keywords"]):
                s = max(s, 0.9)
            scored.append((s - penalty, o))
    scored.sort(key=lambda x: -x[0])
    if scored and scored[0][0] >= cfg["match_accept_score"] and \
            (len(scored) == 1 or scored[0][0] - scored[1][0] >= cfg["match_margin"] or scored[1][1]["osm_id"] == scored[0][1]["osm_id"]):
        o = scored[0][1]
        return o["lat"], o["lon"], "osm-health-point"
    return None


def locate_by_place(p, places_by_d, nb):
    """For place-named government facilities (e.g. 'CHC - Atamakur'), find the town/village by fuzzy name
    (tolerates spelling differences such as Atamakur/Atmakur, Sulthanabd/Sultanabad)."""
    if not re.search(GOVT_PLACE_NAMED, p["name"].lower()):
        return None
    pp = place_part(p["name"])
    if not pp:
        return None
    words = pp.split()
    tries = ["".join(words)] + ([words[-1], words[0]] if len(words) > 1 else [])
    URBAN = {"Hyderabad", "Medchal-Malkajgiri", "Rangareddy"}  # dense areas with many similar locality names
    for d2, label in [(p["district"], "town")] + [(d, "town-neighbour-district") for d in nb.get(p["district"], [])]:
        cands = places_by_d.get(d2, [])
        if d2 != p["district"]:
            # in a neighbouring district only accept towns/cities (village names repeat), except inside the
            # Hyderabad metro area where PM-JAY district labels mix and localities are suburbs
            ok = {"city", "town"} | ({"suburb", "neighbourhood", "quarter"} if (d2 in URBAN and p["district"] in URBAN) else set())
            cands = [c for c in cands if c.get("ptype") in ok]
        keys = [c["key"] for c in cands]
        cutoff = 0.9 if d2 in URBAN else 0.8
        for t in tries:
            if len(t) < 4:
                continue
            scored = sorted(((difflib.SequenceMatcher(None, t, k).ratio(), i) for i, k in enumerate(keys)), reverse=True)[:2]
            if scored and scored[0][0] >= cutoff and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05
                                                      or keys[scored[1][1]] == keys[scored[0][1]]):
                c = cands[scored[0][1]]
                return c["lat"], c["lon"], label
    return None


def dedupe_osm(facs, cfg):
    """Merge OSM entries closer than dedupe_distance_m whose names are similar (keep the richer one)."""
    cell = 0.002  # ~200 m grid for neighbour search
    grid = {}
    for i, f in enumerate(facs):
        grid.setdefault((int(f["lat"] / cell), int(f["lon"] / cell)), []).append(i)
    drop = set()
    for i, f in enumerate(facs):
        if i in drop:
            continue
        gx, gy = int(f["lat"] / cell), int(f["lon"] / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for j in grid.get((gx + dx, gy + dy), []):
                    if j <= i or j in drop:
                        continue
                    g = facs[j]
                    if haversine_m(f["lat"], f["lon"], g["lat"], g["lon"]) <= cfg["dedupe_distance_m"] and \
                            name_similarity(f["name"], g["name"], cfg) >= cfg["dedupe_name_similarity"]:
                        drop.add(j if f["n_tags"] >= g["n_tags"] else i)
    return [f for i, f in enumerate(facs) if i not in drop], len(drop)


# ----------------------------------------------------------------------------- PM-JAY snapshot
def latest_pmjay_file(pmjay_dir):
    files = [p for p in glob.glob(os.path.join(pmjay_dir, "*")) if p.lower().endswith((".xls", ".xlsx", ".csv"))]
    if not files:
        return None
    return max(files, key=os.path.getmtime)


def snapshot_date(path):
    m = re.search(r"(\d{1,2})[_\- ]([A-Za-z]+)[_\- ](\d{4})", os.path.basename(path))
    if m:
        try:
            return datetime.datetime.strptime(" ".join(m.groups()), "%d %B %Y").date().isoformat()
        except ValueError:
            pass
    return datetime.date.fromtimestamp(os.path.getmtime(path)).isoformat()


def read_pmjay(path):
    if path.lower().endswith(".csv"):
        return list(csv.DictReader(open(path, encoding="utf-8-sig")))
    try:
        import xlrd
    except ImportError:
        sys.exit("Reading .xls needs xlrd: pip install xlrd  (or save the PM-JAY file as CSV)")
    sh = xlrd.open_workbook(path).sheet_by_index(0)
    hdr = [str(h).strip() for h in sh.row_values(0)]
    return [dict(zip(hdr, [str(v).strip() for v in sh.row_values(r)])) for r in range(1, sh.nrows)]


def address_of(row):
    """Build an address from any address-like columns in the PM-JAY file (the current export leaves them blank,
    but if a future download includes them they are used automatically for geocoding)."""
    keys = ("address", "addr", "location", "street", "locality", "area", "village", "town", "city", "mandal", "tehsil",
            "pincode", "pin code", "postal")
    parts = []
    for k, v in row.items():
        v = str(v or "").strip()
        if v and v.upper() not in ("NA", "-NA-", "NULL") and any(x in str(k).lower() for x in keys):
            parts.append(v.replace(".0", "") if v.endswith(".0") else v)
    return ", ".join(dict.fromkeys(parts))


def parse_codes(text):
    t = (text or "").upper()
    if t.strip() in ("", "NA", "-NA-"):
        return set()  # "NA" here means "not listed"
    return {c for c in re.findall(r"\b[A-Z]{1,3}\d{0,2}\b", t) if c not in ("NA",)}


# ----------------------------------------------------------------------------- classification
def out_of_state(name, cfg):
    """Other-state city/area names in a PM-JAY hospital name (the CGHS list files some Delhi/Noida hospitals under
    'Hyderabad'). Company names after 'a unit of' are ignored ('... Hyderabad, A Unit Of New Delhi Centre For Sight')."""
    n = re.split(r"\ba unit of\b|\(", (name or "").lower())[0]
    if kw_match(n, cfg["govt_name_markers"]):  # govt PHCs/CHCs are named after local villages (e.g. 'PHC Angadi Raichur')
        return []
    return kw_match(n, cfg.get("out_of_state_name_keywords", []))


def classify(name, codes, osm, cfg):
    """Return (level, evidence list, exclusion reason). Levels:
    Trauma-capable > Emergency-confirmed > Likely emergency; Stabilisation (primary care); Unknown; Excluded."""
    C = {k: set(v) for k, v in cfg["codes"].items()}
    ev = []
    trauma = codes & C["trauma"]
    er = codes & C["emergency_room"]
    icu = codes & C["icu"]
    osm_em = (osm or {}).get("emergency", "").lower()
    osm_24 = "24/7" in (osm or {}).get("opening_hours", "")
    osm_spec_hits = kw_match((osm or {}).get("speciality", ""), cfg["trauma_osm_keywords"])
    strong = bool(trauma or er or icu or osm_em == "yes")
    names_text = name + " " + (osm or {}).get("name", "")

    excl = kw_match(names_text, cfg["exclude_name_keywords"])
    if excl and not (trauma or osm_em == "yes"):
        return "Excluded", ev, f"non-emergency facility type in name ({', '.join(excl)})"
    if codes and not strong and codes <= C["non_emergency_only"]:
        return "Excluded", ev, "PM-JAY specialities are all non-emergency"
    if osm_em == "no" and not (trauma or er or icu):
        return "Excluded", ev, "OSM emergency=no"

    if trauma:
        ev.append("PM-JAY trauma/burns: " + ", ".join(sorted(trauma)))
    if er:
        ev.append("PM-JAY emergency room: " + ", ".join(sorted(er)))
    if icu:
        ev.append("PM-JAY ICU/CCU: " + ", ".join(sorted(icu)))
    if osm_em == "yes":
        ev.append("OSM emergency=yes")
    if osm_spec_hits:
        ev.append("OSM speciality: " + ", ".join(osm_spec_hits))
    if osm_24:
        ev.append("OSM opening_hours 24/7")
    t1 = kw_match(names_text, cfg["govt_tier1_keywords"])
    weak_t1 = set(cfg.get("tier1_needs_govt_marker", []))     # e.g. "general hospital": private nursing homes use it too
    private_general = []
    if t1 and set(t1) <= weak_t1 and not kw_match(names_text, cfg["govt_name_markers"]) \
            and not names_text.strip().lower().startswith(tuple(weak_t1)):
        private_general, t1 = t1, []                           # treat as a private general hospital: "Likely emergency", not trauma
    t2 = kw_match(names_text, cfg["govt_tier2_keywords"])
    if t1:
        ev.append("Govt tier-1 name: " + ", ".join(t1))
    if t2:
        ev.append("Govt tier-2 name: " + ", ".join(t2))
    acute_groups = sum(bool(codes & C[g]) for g in ("acute_medicine", "acute_surgery")) + len(codes & C["acute_other"])
    if codes & C["acute_medicine"] and codes & C["acute_surgery"]:
        ev.append("PM-JAY general medicine + surgery")
    likely_kw = kw_match(names_text, cfg["likely_name_keywords"]) + private_general
    if likely_kw:
        ev.append("Name: " + ", ".join(likely_kw))

    primary = kw_match(names_text, cfg["primary_care_keywords"])
    if primary and not t1 and not trauma:  # official PM-JAY trauma/burns empanelment outranks a "PHC" label (e.g. CHC Palakurthy, labelled PHC in OSM)
        if strong:
            return "Stabilisation (primary care)", ev, ""
        return "Excluded", ev, "primary-care centre without emergency evidence"

    if trauma or t1 or osm_spec_hits and osm_em == "yes":
        return "Trauma-capable", ev, ""
    if er or icu or osm_em == "yes":
        return "Emergency-confirmed", ev, ""
    if osm_24 or t2 or likely_kw or (codes & C["acute_medicine"] and codes & C["acute_surgery"]) or acute_groups >= 3 or osm_spec_hits:
        return "Likely emergency", ev, ""
    return "Unknown", ev, "no emergency evidence"


def ownership(name, osm, pm_type, cfg):
    if kw_match(name + " " + (osm or {}).get("name", ""), cfg["govt_name_markers"]):
        return "government", "name"
    ot = (osm or {}).get("operator_type", "").lower()
    if ot in ("government", "public"):
        return "government", "osm operator:type"
    if ot in ("private", "business", "commercial"):
        return "private", "osm operator:type"
    if pm_type:
        return ("government" if pm_type.lower() in ("public", "goi") else "private"), "pmjay hospital type (unverified)"
    return "unknown", ""


# ----------------------------------------------------------------------------- matching and geocoding
GOVT_TYPE_WORDS = r"\b(uchc|chc|phc|uphc|area hospital|district hospital|government hospital|govt hospital|community health centre|community health center|primary health centre|urban primary health centre|teaching hospital|general hospital|ggh|gh|ah|dh|cvh|mch|maternity|meternity|superintendent|hospital)\b"


GOVT_PLACE_NAMED = r"\b(uchc|chc|phc|uphc|area hospital|district hospital|government hospital|govt hospital|community health|primary health|teaching hospital|general hospital|ggh|cvh|mch|sdh|sub district|maternity|meternity)\b"


def place_part(name):
    s = re.sub(GOVT_TYPE_WORDS, " ", name.lower())
    s = re.sub(r"[^a-z ]", " ", s)
    s = re.sub(r"\b(government|govt|dist|district|mandal|telangana|the|and|of|at)\b", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def neighbour_districts(districts):
    """Districts whose bounding boxes touch (used to tolerate PM-JAY district labels that differ from location)."""
    nb = {}
    for a, pa in districts.polys.items():
        s, w, n, e = pa["bbox"]
        nb[a] = [b for b, pb in districts.polys.items() if b != a and not (pb["bbox"][0] > n + 0.02 or pb["bbox"][2] < s - 0.02
                                                                          or pb["bbox"][1] > e + 0.02 or pb["bbox"][3] < w - 0.02)]
    return nb


def match_pmjay(pmjay, osm, cfg, districts):
    by_d = {}
    for i, f in enumerate(osm):
        by_d.setdefault(f["district"], []).append(i)
    # neighbouring districts - hospitals in Hyderabad's urban area, and facilities in districts created after
    # 2016, are often listed under a neighbouring district in PM-JAY
    nb = neighbour_districts(districts)
    cands = []
    for pi, p in enumerate(pmjay):
        pool = [(oi, 0.0) for oi in by_d.get(p["district"], [])] + \
               [(oi, 0.05) for d2 in nb.get(p["district"], []) for oi in by_d.get(d2, [])]
        for oi, penalty in pool:
            o = osm[oi]
            s = name_similarity(p["name"], o["name"], cfg)
            pp, op = place_part(p["name"]), place_part(o["name"])
            if re.search(GOVT_PLACE_NAMED, p["name"].lower()) and pp and (pp == op or pp in op.split()) and \
                    kw_match(o["name"], cfg["govt_name_markers"]):
                s = max(s, 0.9)  # e.g. "CHC Narnoor" <-> "Government Hospital, Narnoor"
            s -= penalty
            if s >= 0.5:
                cands.append((s, pi, oi))
    best = {}
    for s, pi, oi in cands:
        best.setdefault(pi, {})
        best[pi][oi] = max(best[pi].get(oi, 0), s)
    for pi in best:
        best[pi] = sorted(((s, oi) for oi, s in best[pi].items()), reverse=True)
    accepted = []
    for pi, lst in best.items():
        s1 = lst[0][0]
        s2 = lst[1][0] if len(lst) > 1 else 0
        if s1 >= cfg["match_accept_score"] and s1 - s2 >= cfg["match_margin"]:
            accepted.append((s1, pi, lst[0][1]))
    accepted.sort(reverse=True)
    used_p, used_o, result = set(), set(), {}
    for s, pi, oi in accepted:  # one-to-one, highest score first
        if pi in used_p or oi in used_o:
            continue
        used_p.add(pi), used_o.add(oi)
        result[pi] = (oi, round(s, 3))
    return result


def geocode(p, cfg, districts, cache, nb):
    """Try facility-level, then town-level geocoding. Accept results inside the PM-JAY district first;
    otherwise inside a neighbouring district (labelled '-neighbour-district')."""
    queries = [("facility", f'{p["name"].title()}, {p["district"]}, {cfg["state_name"]}, India')]
    if p.get("address"):  # full address from PM-JAY (if the export ever includes it) is tried first
        queries.insert(0, ("address", f'{p["address"]}, {p["district"]}, {cfg["state_name"]}, India'))
    pp = place_part(p["name"])
    if pp and re.search(GOVT_PLACE_NAMED, p["name"].lower()):  # town fallback only for place-named govt facilities
        last = pp.split()[-1] if len(pp.split()) > 1 else pp
        queries.append(("town", f'{pp.title()}, {p["district"]}, {cfg["state_name"]}, India'))
        if last != pp:
            queries.append(("town", f'{last.title()}, {p["district"]}, {cfg["state_name"]}, India'))
    fallback = None
    for acc, q in queries:
        if q not in cache:
            params = {"q": q, "format": "jsonv2", "countrycodes": "in", "limit": 3}
            if cfg.get("contact_email"):
                params["email"] = cfg["contact_email"]
            try:
                cache[q] = http_get(cfg["nominatim_url"], params, cfg["user_agent"])
            except Exception as e:
                log(f"  geocode error for {q!r}: {e}")
                cache[q] = []
            time.sleep(cfg["geocode_delay_sec"])  # Nominatim policy: max 1 request/second
        for r in cache[q]:
            lat, lon = float(r["lat"]), float(r["lon"])
            d = districts.locate(lat, lon)
            if d == p["district"]:
                return round(lat, 6), round(lon, 6), acc
            if fallback is None and d in nb.get(p["district"], []):
                fallback = (round(lat, 6), round(lon, 6), acc + "-neighbour-district")
    return fallback if fallback else (None, None, "unresolved")


def locality_tokens(name, cfg):
    """Likely locality words in a hospital name: the part after the last '-', ',' or '@', and the last
    distinctive word (e.g. 'Apollo Hospitals Enterprise Ltd Hyderguda' -> 'hyderguda')."""
    stop = set(cfg["name_stopwords"]) | {"government", "govt", "area", "district", "general", "maternity", "meternity",
                                          "superintendent", "memorial", "multi", "hospitals", "apvvp", "tvvp"}
    out = []
    parts = re.split(r"[-,@/]", name.lower())
    if len(parts) > 1:
        tail = re.sub(r"[^a-z ]", " ", parts[-1]).split()
        tail = [w for w in tail if w not in stop and len(w) >= 4]
        if tail:
            out.append(" ".join(tail))
    words = re.sub(r"[^a-z ]", " ", name.lower()).split()
    # only the literal last word (brand names like 'Rudra Multi Speciality Hospital' end in generic words -> no token)
    if words and words[-1] not in stop and len(words[-1]) >= 4 and words[-1] not in out:
        out.append(words[-1])
    return out


def nominatim(q, cfg, cache):
    if q not in cache:
        params = {"q": q, "format": "jsonv2", "countrycodes": "in", "limit": 5}
        if cfg.get("contact_email"):
            params["email"] = cfg["contact_email"]
        try:
            cache[q] = http_get(cfg["nominatim_url"], params, cfg["user_agent"])
        except Exception as e:
            log(f"  geocode error for {q!r}: {e}")
            cache[q] = []
        time.sleep(cfg["geocode_delay_sec"])  # Nominatim policy: max 1 request/second
    return cache[q]


PLACE_TYPES = {"suburb", "neighbourhood", "quarter", "locality", "village", "town", "city", "hamlet", "city_district", "residential"}


def unambiguous(results, name, cfg):
    """False if several results look like the same-named facility but are >3 km apart (e.g. chain branches)."""
    pts = [(float(r["lat"]), float(r["lon"])) for r in results
           if name_similarity(name, r.get("name") or r.get("display_name", "").split(",")[0], cfg) >= cfg["match_accept_score"]]
    return all(haversine_m(pts[0][0], pts[0][1], q[0], q[1]) <= 3000 for q in pts[1:]) if pts else True


def locate_extra(p, cfg, districts, places_by_d, nb, cache, ors_key):
    """Extra automatic strategies for hospitals still without a location.
    1. Locality words in the name -> OSM place names (strict fuzzy match), then Nominatim place search.
    2. Hospital name searched across all of Telangana (PM-JAY district labels are sometimes wrong).
    3. openrouteservice geocoding (only if an ORS key is available)."""
    URBAN = {"Hyderabad", "Medchal-Malkajgiri", "Rangareddy"}
    toks = locality_tokens(p["name"], cfg)
    for t in toks:
        key = re.sub(r"[^a-z]", "", t)
        for d2 in [p["district"]]:  # same district only: village/locality names repeat across districts
            cands = places_by_d.get(d2, [])
            keys = [c["key"] for c in cands]
            cutoff = 0.92 if d2 in URBAN else 0.88
            scored = sorted(((difflib.SequenceMatcher(None, key, k).ratio(), i) for i, k in enumerate(keys)), reverse=True)[:2]
            if scored and scored[0][0] >= cutoff and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
                c = cands[scored[0][1]]
                return c["lat"], c["lon"], "locality" if d2 == p["district"] else "locality-neighbour-district"
        for r in nominatim(f'{t.title()}, {p["district"]}, {cfg["state_name"]}, India', cfg, cache):
            lat, lon = float(r["lat"]), float(r["lon"])
            if (r.get("addresstype") in PLACE_TYPES or r.get("type") in PLACE_TYPES) and districts.locate(lat, lon) == p["district"]:
                return round(lat, 6), round(lon, 6), "locality"
    if len(name_tokens(p["name"], cfg)) >= 2:  # generic names (e.g. 'Govt Area Hospital', 'Satya Hospital') are too ambiguous
        res = nominatim(f'{p["name"].title()}, {cfg["state_name"]}, India', cfg, cache)
        for r in (res if unambiguous(res, p["name"], cfg) else []):
            lat, lon = float(r["lat"]), float(r["lon"])
            rname = r.get("name") or r.get("display_name", "").split(",")[0]
            d = districts.locate(lat, lon)
            if d and (d == p["district"] or d in nb.get(p["district"], [])) and \
                    name_similarity(p["name"], rname, cfg) >= cfg["match_accept_score"]:
                return round(lat, 6), round(lon, 6), "facility" if d == p["district"] else "facility-neighbour-district"
    q = f'{p["name"].title()}, {p["district"]}, {cfg["state_name"]}'
    ck = "ORS2::" + q  # new prefix: entries cached by the old (410) endpoint are ignored
    if ck in cache or (ors_key and not ORS_STATE["disabled"]):  # saved results are reused even without a key
        if ck not in cache:
            try:
                # HeiGIT moved ORS to api.heigit.org (the old api.openrouteservice.org now returns 410 Gone)
                cache[ck] = http_get(cfg.get("ors_geocode_url", "https://api.heigit.org/pelias/v1/search"),
                                     {"text": q, "boundary.country": "IND", "size": 5}, cfg["user_agent"],
                                     extra_headers={"Authorization": ors_key}).get("features", [])
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 404, 410):  # bad key / moved endpoint: stop trying, don't cache the failure
                    ORS_STATE["disabled"] = True
                    log(f"  ORS geocoding switched off for this run (HTTP {e.code}). Check ORS_API_KEY / ors_geocode_url.")
                    return None
                log(f"  ORS geocode error for {q!r}: {e}")
                return None  # temporary error (e.g. 429/5xx): not cached, retried next run
            except Exception as e:
                log(f"  ORS geocode error for {q!r}: {e}")
                return None
            time.sleep(cfg.get("ors_geocode_delay_sec", 1.6))
        # ORS 'confidence' only says the text query was parsed well, NOT that the place is the right hospital
        # (17 Dec test: 56 of 65 accepted results were other hospitals/colleges/blood banks). So the result's own
        # name must closely match the PM-JAY name, and all close matches must agree on one place.
        min_sim = cfg.get("ors_min_name_similarity", 0.9)
        good = []
        for f in cache[ck]:
            lon, lat = f["geometry"]["coordinates"]
            props = f.get("properties", {})
            rname = props.get("name", "")
            d = districts.locate(lat, lon)
            if props.get("layer") == "venue" and props.get("confidence", 0) >= 0.8 and \
                    (d == p["district"] or d in nb.get(p["district"], [])) and \
                    not kw_match(rname, cfg.get("ors_reject_result_keywords", [])) and \
                    re.search(r"hospital|medical|health|clinic|nursing|institute|medicare|care", rname.lower()) and \
                    name_similarity(p["name"], rname, cfg) >= min_sim:
                good.append((lat, lon))
        if good and all(haversine_m(good[0][0], good[0][1], q[0], q[1]) <= 3000 for q in good[1:]):
            return round(good[0][0], 6), round(good[0][1], 6), "ors-geocode"
    return None


def locate_unique_place(p, places_all, nb):
    """PM-JAY sometimes lists a government facility under the wrong district (e.g. 'CHC - Parigi' under
    Medchal-Malkajgiri). If the place name exists exactly ONCE in all of Telangana, and that place is in the
    PM-JAY district or a neighbouring one, use it (a unique name far away is more likely a different village)."""
    if not re.search(GOVT_PLACE_NAMED, p["name"].lower()):
        return None
    pp = place_part(p["name"])
    if not pp:
        return None
    words = pp.split()
    for t in ["".join(words)] + ([words[-1]] if len(words) > 1 else []):
        if len(t) < 5:
            continue
        close = [c for c in places_all if difflib.SequenceMatcher(None, t, c["key"]).ratio() >= 0.9]
        exact_like = [c for c in close if difflib.SequenceMatcher(None, t, c["key"]).ratio() >= 0.92]
        if len(exact_like) == 1 and len({(round(c["lat"], 2), round(c["lon"], 2)) for c in close}) == 1 and \
                exact_like[0]["district"] in [p["district"]] + nb.get(p["district"], []):
            c = exact_like[0]
            return c["lat"], c["lon"], "town-other-district"
    return None


def read_community_reports(path, cfg):
    """data/community_reports.csv = export of the Google Form responses sheet. Column names are matched loosely."""
    out = []
    ignore = {s.strip() for s in cfg.get("community_reports_ignore_timestamps", [])}   # e.g. test answers that can't be deleted from the sheet
    for r in read_csv(path):
        low = {k.lower(): v for k, v in r.items()}
        if (low.get("timestamp") or "").strip() in ignore:
            continue

        def pick(*keys):
            for k, v in low.items():
                if any(x in k for x in keys):
                    return (v or "").strip()
            return ""
        try:
            lat, lon = float(pick("latitude", "lat")), float(pick("longitude", "lon", "lng"))
        except ValueError:
            loc = re.findall(r"-?\d+\.\d+", pick("location", "coordinates", "map"))
            if len(loc) < 2:
                continue
            lat, lon = float(loc[0]), float(loc[1])
        pid = re.search(r"HOSP\w+", pick("pm-jay", "pmjay", "hospital id").upper())
        out.append({"name": pick("hospital name", "name"), "district": norm_district(pick("district"), cfg), "lat": lat, "lon": lon,
                    "emergency": pick("emergency", "24"), "source": pick("source", "link", "website"),
                    "pmjay_id_reported": pid.group(0) if pid else "", "timestamp": pick("timestamp", "time")})
    return out


NO_FETCH_HOSTS = ("google.", "goo.gl", "g.page", "facebook.", "fb.", "instagram.", "whatsapp.", "justdial.", "practo.")


def check_website(url, name, cfg, cache):
    """Proof check for a community report: open the reported website once a month (cached) and look for
    (a) the hospital's distinctive name words and (b) emergency words. Map/social/listing links are not opened
    (Google Maps terms; they rarely show emergency services reliably). Returns dict(name_found, emergency_words, note)."""
    url = (url or "").strip()
    if not url:
        return {"name_found": False, "emergency_words": [], "note": "no link given"}
    if not re.match(r"https?://", url, re.I):
        url = "https://" + url
    host = urllib.parse.urlparse(url).hostname or ""
    if not host or "." not in host or re.fullmatch(r"[\d.:]+", host) or host == "localhost":
        return {"name_found": False, "emergency_words": [], "note": "not a valid public website"}
    if any(h in host.lower() for h in NO_FETCH_HOSTS):
        return {"name_found": False, "emergency_words": [], "note": f"{host} links are not checked automatically"}
    key = f"WEB::{TODAY[:7]}::{url}::{name.lower()}"  # re-checked once a month; only the findings are cached
    if key not in cache:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": cfg["user_agent"]})
            with urllib.request.urlopen(req, timeout=20) as r:
                html = r.read(1_500_000).decode("utf-8", "ignore")
            text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", re.sub(r"(?is)<(script|style).*?</\1>", " ", html))).lower()
            toks = [t for t in name_tokens(name, cfg) if len(t) >= 3]
            found = sum(1 for t in toks if re.search(r"(?<![a-z])" + re.escape(t) + r"(?![a-z])", text))
            cache[key] = {"name_found": bool(toks) and found >= min(2, len(toks)),
                          "emergency_words": kw_match(text, cfg.get("website_emergency_keywords", []))}
        except Exception as e:
            cache[key] = {"error": str(e)[:120]}
    page = cache[key]
    if "error" in page:
        return {"name_found": False, "emergency_words": [], "note": f"website could not be opened ({page['error']})"}
    em = page["emergency_words"]
    return {"name_found": page["name_found"], "emergency_words": em,
            "note": ("name found" if page["name_found"] else "hospital name not found on page") + (f"; emergency words: {', '.join(em)}" if em else "; no emergency words")}


def check_community_reports(reports, rows, cfg, districts, places_by_d, nb, cache):
    """Automatic verification of community reports (no human review needed).
    Location checks:
      - outside Telangana, or inside a different district than stated -> rejected
      - already on the map (within 300 m of a facility in the dataset with a similar name) -> duplicate
    Official match (the only way a report can change coverage numbers):
      - matches an unlocated PM-JAY hospital - by the PM-JAY ID the user typed (same or neighbouring district) or by
        name (same district, score >= 0.80) - AND passes the same checks as every other location
        (V2 locality, and not sitting on top of a different hospital) -> accepted; that hospital gets this location
    Proof (for everything else; shown on the map as a 'Community-reported' layer, NEVER counted in coverage):
      - exists in OpenStreetMap at that spot (even if OSM has no emergency tag)
      - the reported website shows the hospital's name and emergency words (emergency/casualty/24x7/trauma...)
      - 2+ reports within 300 m
      -> evidence level Medium if any of these, Low otherwise. Each monthly run re-checks; once the hospital appears
         in OSM/PM-JAY with emergency evidence it moves into the main data automatically (report becomes 'duplicate')."""
    results, layer = [], []
    located = [r for r in rows if r["lat"] != ""]
    by_pmjay = {}
    for r in rows:
        for i in (r["pmjay_id"] or "").split("|"):
            if i:
                by_pmjay[i] = r
    for rep in reports:
        d = districts.locate(rep["lat"], rep["lon"])
        res = dict(rep, located_district=d, result="", detail="", evidence_level="", proof="")
        results.append(res)
        if not d:
            res["result"], res["detail"] = "rejected", "location is outside Telangana"
            continue
        if rep["district"] and d != rep["district"]:
            res["result"], res["detail"] = "rejected", f"location is in {d}, report says {rep['district']}"
            continue
        near = sorted(((haversine_m(rep["lat"], rep["lon"], float(r["lat"]), float(r["lon"])), r) for r in located
                       if approx_km(rep["lat"], rep["lon"], float(r["lat"]), float(r["lon"])) <= 1), key=lambda x: x[0])
        same = next((r for dist, r in near if dist <= 300 and name_similarity(rep["name"], r["name"], cfg) >= 0.6), None)
        if same and same["level"] not in ("Excluded", "Unknown"):
            res["result"], res["detail"] = "duplicate", f"already on the map as {same['name']} ({same['level']})"
            continue
        # --- official match with an unlocated PM-JAY hospital
        target, how = None, ""
        rid = rep.get("pmjay_id_reported", "")
        if rid and rid in by_pmjay:
            t = by_pmjay[rid]
            if t["lat"] != "":
                res["result"], res["detail"] = "duplicate", f"PM-JAY {rid} is already on the map as {t['name']}"
                continue
            if t["district"] == d or d in nb.get(t["district"], []):
                shared = set(name_tokens(rep["name"], cfg)) & set(name_tokens(t["pmjay_name"], cfg))
                if not rep["name"] or shared or name_similarity(rep["name"], t["pmjay_name"], cfg) >= 0.5:  # ID typo guard
                    target, how = t, f"PM-JAY ID {rid}"
                else:
                    res["proof"] = f"PM-JAY ID {rid} belongs to '{t['pmjay_name']}', not '{rep['name']}' (ignored)"
            else:
                res["proof"] = f"PM-JAY ID {rid} is listed in {t['district']}, pin is in {d} (ignored)"
        elif rid:
            res["proof"] = f"PM-JAY ID {rid} not found in the current PM-JAY list"
        if not target:
            score, t = max(((name_similarity(rep["name"], r["pmjay_name"], cfg), r) for r in rows
                            if r["lat"] == "" and r["pmjay_id"] and r["district"] == d), key=lambda x: x[0], default=(0, None))
            if t is not None and score >= cfg["match_accept_score"]:
                target, how = t, f"name match {score:.2f}"
        if target:
            why = locality_conflict(target["pmjay_name"] or target["name"], target["district"], rep["lat"], rep["lon"], places_by_d, cfg)
            other = next((r for dist, r in near if dist <= 30 and name_similarity(target["pmjay_name"], r["name"], cfg) < 0.6
                          and r["level"] not in ("Excluded", "Unknown")), None)
            if why:
                res["proof"] = (res["proof"] + "; " if res["proof"] else "") + f"failed V2 locality check: {why}"
            elif other:
                res["proof"] = (res["proof"] + "; " if res["proof"] else "") + f"pin is on another hospital ({other['name']})"
            else:
                target["lat"], target["lon"], target["coord_accuracy"] = round(rep["lat"], 6), round(rep["lon"], 6), "community-verified"
                target["verification_flag"] = f"located by community report ({how})"
                res["result"], res["evidence_level"] = "accepted", "High (official PM-JAY hospital)"
                res["detail"] = f"located PM-JAY hospital {target['pmjay_name']} ({target['pmjay_id']}) via {how}"
                continue
        # --- proof checks for the community layer
        proofs = [res["proof"]] if res["proof"] else []
        medium = False
        if same:  # in OSM but without emergency evidence
            proofs.append(f"exists in OpenStreetMap as '{same['name']}' (no emergency evidence there)")
            medium = True
        web = check_website(rep["source"], rep["name"], cfg, cache)
        proofs.append("website: " + web["note"])
        if web["name_found"] and web["emergency_words"]:
            medium = True
        n = sum(1 for o in reports if haversine_m(rep["lat"], rep["lon"], o["lat"], o["lon"]) <= 300
                and name_similarity(rep["name"], o["name"], cfg) >= 0.6 and districts.locate(o["lat"], o["lon"]))
        if n >= 2:  # only reports of the SAME hospital count (note: the form collects no identity, so one person could submit twice)
            proofs.append(f"{n} reports of this hospital at this spot")
            medium = True
        on_other = next((r for dist, r in near if dist <= 30 and name_similarity(rep["name"], r["name"], cfg) < 0.6
                         and r["level"] not in ("Excluded", "Unknown")), None)
        if on_other and not any("pin is on another hospital" in x for x in proofs):
            proofs.append(f"pin is on another hospital ({on_other['name']})")
        if any("pin is on another hospital" in x for x in proofs):
            medium = False  # most likely a wrong pin
        res["result"], res["detail"] = "community layer", "not in official sources yet; shown separately, not counted in coverage"
        res["evidence_level"], res["proof"] = ("Medium" if medium else "Low"), "; ".join(proofs)
        layer.append((rep, res))
    layer_rows, seen = [], set()
    for rep, res in sorted(layer, key=lambda x: x[1]["evidence_level"] != "Medium"):  # keep the best-evidenced report per spot
        key = (round(rep["lat"], 3), round(rep["lon"], 3))
        if key in seen:
            continue
        seen.add(key)
        layer_rows.append({"facility_id": f"community:{round(rep['lat'], 5)},{round(rep['lon'], 5)}", "name": rep["name"],
                           "level": "Community-reported", "in_main": False, "in_trauma": False,
                           "evidence": f"evidence {res['evidence_level']}: {res['proof']}; emergency reported: {rep['emergency'] or 'unknown'}",
                           "facility_source": "Community report", "district": rep["district"] or districts.locate(rep["lat"], rep["lon"]),
                           "outside_state": False, "km_outside_border": 0, "lat": round(rep["lat"], 6), "lon": round(rep["lon"], 6),
                           "coord_accuracy": "community", "website": rep["source"], "verification_flag": res["evidence_level"]})
    return results, layer_rows


def load_manual_locations(path):
    """Optional file data/manual_locations.csv (pmjay_id,name,district,lat,lon,note). Rows with lat/lon filled in
    are applied automatically on every run and always win. Rows with blank lat/lon are ignored."""
    out = {}
    for r in read_csv(path):
        try:
            out[r["pmjay_id"].strip()] = (float(r["lat"]), float(r["lon"]))
        except (KeyError, ValueError, AttributeError):
            continue
    return out


def update_manual_template(path, unresolved):
    """Create data/manual_locations.csv if missing, and append any newly unresolved hospitals (blank lat/lon)
    so the team only has to fill in coordinates. Existing rows (and filled coordinates) are never changed."""
    rows = read_csv(path)
    have = {r.get("pmjay_id", "") for r in rows}
    added = 0
    for r in unresolved:
        if r["pmjay_id"] and r["pmjay_id"] not in have:
            rows.append({"pmjay_id": r["pmjay_id"], "name": r["pmjay_name"] or r["name"], "district": r["district"],
                         "level": r["level"], "lat": "", "lon": "", "note": ""})
            added += 1
    order = {"Trauma-capable": 0, "Emergency-confirmed": 1, "Likely emergency": 2}
    rows.sort(key=lambda r: (bool(r.get("lat")), order.get(r.get("level", ""), 3), r.get("district", ""), r.get("name", "")))
    write_csv(path, rows, ["pmjay_id", "name", "district", "level", "lat", "lon", "note"])
    return added


def write_lookup_helper(path, unresolved, cfg):
    """output/manual_lookup_helper.csv: unresolved hospitals with hints for manual lookup on the HEM portal
    (which has no ID search and lists fewer hospitals than the PM-JAY download)."""
    order = {"Trauma-capable": 0, "Emergency-confirmed": 1, "Likely emergency": 2}
    out = []
    for r in unresolved:
        emp = r.get("empanelment_type", "")
        primary = bool(kw_match(r["pmjay_name"] or r["name"], cfg["primary_care_keywords"]))
        likely_hem = ("PMJAY" in emp.upper().replace("-", "")) and not primary
        out.append({"priority": order.get(r["level"], 3) + (0 if likely_hem else 5), "pmjay_id": r["pmjay_id"],
                    "name": r["pmjay_name"] or r["name"], "district": r["district"], "level": r["level"],
                    "empanelment_type": emp, "ownership": r["ownership"], "primary_care": "yes" if primary else "",
                    "likely_on_hem": "yes" if likely_hem else "no (CGHS-only / primary care)",
                    "search_tip": f'HEM: filter district "{r["district"]}" and search "{" ".join(sorted(name_tokens(r["pmjay_name"] or r["name"], cfg)))[:40]}"'})
    out.sort(key=lambda x: (x["priority"], x["district"], x["name"]))
    write_csv(path, out, ["priority", "pmjay_id", "name", "district", "level", "empanelment_type", "ownership",
                          "primary_care", "likely_on_hem", "search_tip"])


URBAN_DISTRICTS = {"Hyderabad", "Medchal-Malkajgiri", "Rangareddy"}


def locality_conflict(name, pm_d, lat, lon, places_by_d, cfg):
    """V2 rule: if the name contains a locality that exists in the PM-JAY district, the point must be near it.
    Returns a reason string if the point is too far, else ''."""
    for t in locality_tokens(name, cfg):
        key = re.sub(r"[^a-z]", "", t)
        cands = [c for c in places_by_d.get(pm_d, []) if difflib.SequenceMatcher(None, key, c["key"]).ratio() >= 0.92]
        if cands:
            near = min(approx_km(lat, lon, c["lat"], c["lon"]) for c in cands)
            limit = 6 if pm_d in URBAN_DISTRICTS else 10
            if near > limit:
                return f"name mentions '{t}' but point is {near:.1f} km from it (limit {limit} km)"
            return ""
    return ""


def verify_locations(rows, cfg, districts, places_by_d, nb):
    """Independent checks on every location that came from PM-JAY matching or geocoding. A location that fails
    is removed (the facility moves to pmjay_unresolved.csv) unless it was entered manually.
      V1 district:  the point must lie in the PM-JAY district (neighbouring district allowed only for results
                    labelled '-neighbour-district' or inside the Hyderabad metro area).
      V2 locality:  if the name contains a locality that exists in the district (e.g. '... Begumpet'), the point
                    must be within 6 km (metro) / 10 km (elsewhere) of that locality.
      V3 branches:  two different PM-JAY hospitals placed on exactly the same spot by name-based geocoding
                    (typical of chain branches) - both are removed; town-level points are allowed to coincide.
    Returns a list of report rows."""
    report = []
    located = [r for r in rows if r["pmjay_id"] and r["lat"] != "" and r["coord_accuracy"] != "manual"]

    def reject(r, check, reason):
        report.append({"facility_id": r["facility_id"], "name": r["name"], "pmjay_id": r["pmjay_id"], "district": r["district"],
                       "coord_accuracy": r["coord_accuracy"], "lat": r["lat"], "lon": r["lon"], "check": check,
                       "reason": reason, "action": "location removed" if r["facility_source"] == "PM-JAY only" else "PM-JAY link flagged"})
        if r["facility_source"] == "PM-JAY only":
            r["lat"], r["lon"], r["coord_accuracy"] = "", "", f"rejected by {check}"
        else:
            r["verification_flag"] = f"{check}: {reason}"

    for r in located:
        pm_d = r.get("pmjay_district") or r["district"]
        lat, lon = float(r["lat"]), float(r["lon"])
        d = districts.locate(lat, lon)
        if not r["outside_state"] and not (d == pm_d or d in nb.get(pm_d, []) or r["coord_accuracy"] == "town-other-district"):
            reject(r, "V1 district", f"point is in {d or 'no district'}, PM-JAY says {pm_d} (not a neighbouring district)")
            continue
        why = locality_conflict(r["pmjay_name"] or r["name"], pm_d, lat, lon, places_by_d, cfg)
        if why:
            reject(r, "V2 locality", why)
    spots = {}
    for r in rows:
        if r["pmjay_id"] and r["lat"] != "" and r["coord_accuracy"] in ("facility", "facility-neighbour-district", "ors-geocode"):
            spots.setdefault((r["lat"], r["lon"]), []).append(r)
    for pt, group in spots.items():
        if len({g["pmjay_id"] for g in group}) > 1:
            for g in group:
                reject(g, "V3 branches", f"{len(group)} different PM-JAY hospitals geocoded to the same point")
    return report


# ----------------------------------------------------------------------------- main
FIELDS = ["facility_id", "name", "level", "in_main", "in_trauma", "evidence", "facility_source", "district", "outside_state",
          "km_outside_border", "lat", "lon", "coord_accuracy", "ownership", "ownership_source", "osm_id", "osm_name",
          "pmjay_id", "pmjay_name", "pmjay_address", "pmjay_type", "empanelment_type", "pmjay_codes", "pmjay_codes_decoded",
          "match_score", "osm_emergency", "opening_hours", "phone", "website", "conflict", "osm_last_edit",
          "osm_check_date", "osm_snapshot", "pmjay_snapshot", "verification_flag"]


def write_csv(path, rows, fields):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def read_csv(path):
    return list(csv.DictReader(open(path, encoding="utf-8"))) if os.path.exists(path) else []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-geocode", action="store_true")
    ap.add_argument("--reuse-osm", action="store_true")
    ap.add_argument("--pmjay-dir", default=os.path.join(HERE, "data", "pmjay"))
    args = ap.parse_args()
    cfg = load_config()
    cache_dir, out_dir = os.path.join(HERE, "cache"), os.path.join(HERE, "output")
    hist_dir = os.path.join(HERE, "history", TODAY)
    for d in (cache_dir, out_dir, hist_dir):
        os.makedirs(d, exist_ok=True)
    report = {"run_date": TODAY, "checks": {}, "counts": {}, "status": "OK", "warnings": []}

    # 1. boundaries + OSM (fresh every run)
    districts = fetch_districts(cfg, cache_dir, reuse=True)
    raw = fetch_osm(cfg, districts, cache_dir, args.reuse_osm, report["warnings"])
    osm_ts = raw.get("osm3s", {}).get("timestamp_osm_base", "")
    osm = parse_osm(raw, cfg, districts)
    osm, n_dupes = dedupe_osm(osm, cfg)
    log(f"OSM facilities kept: {len(osm)} (inside state {sum(not f['outside_state'] for f in osm)}, "
        f"border {sum(f['outside_state'] for f in osm)}), duplicates merged {n_dupes}")

    # 2. PM-JAY snapshot (latest file in data/pmjay/); the same hospital can appear twice (PM-JAY and CGHS rows)
    pfile = latest_pmjay_file(args.pmjay_dir)
    pmjay, p_snap, n_pdup = [], "", 0
    if pfile:
        p_snap = snapshot_date(pfile)
        merged = {}
        for r in read_pmjay(pfile):
            hid = r.get("Hospital Id", "").strip()
            if not hid:
                continue
            name, dist = r.get("Hospital Name", "").strip(), norm_district(r.get("District", ""), cfg)
            key = (dist, norm_name(name, cfg))
            codes = parse_codes(r.get("Current Specialities", ""))
            if key in merged:
                m = merged[key]
                m["pmjay_id"] += "|" + hid
                m["codes"] |= codes
                if r.get("Empanelment Type", "").strip() not in m["empanelment"]:
                    m["empanelment"] += " + " + r.get("Empanelment Type", "").strip()
                n_pdup += 1
                continue
            merged[key] = {"pmjay_id": hid, "name": name, "district": dist, "type": r.get("Hospital Type", "").strip(),
                           "empanelment": r.get("Empanelment Type", "").strip(), "codes": codes, "address": address_of(r)}
        pmjay = list(merged.values())
        log(f"PM-JAY snapshot {os.path.basename(pfile)} ({p_snap}): {len(pmjay)} hospitals ({n_pdup} duplicate rows merged)")
    else:
        report["warnings"].append("No PM-JAY file found in data/pmjay/ - running on OSM evidence only")

    # 3. match PM-JAY to OSM (same or neighbouring district, name similarity, one-to-one)
    matches = match_pmjay(pmjay, osm, cfg, districts)
    log(f"PM-JAY matched to OSM: {len(matches)} of {len(pmjay)}")
    nbd = neighbour_districts(districts)
    loc_raw = fetch_locator(cfg, districts, cache_dir, args.reuse_osm, report["warnings"])
    pois, places = parse_locator(loc_raw, cfg, districts)
    pois_by_d, places_by_d = {}, {}
    for o in pois:
        pois_by_d.setdefault(o["district"], []).append(o)
    for o in places:
        places_by_d.setdefault(o["district"], []).append(o)
    # verification of matches (V2 rule): drop links whose OSM point is far from the locality named in PM-JAY
    match_rejects = []
    for pi, (oi, s) in list(matches.items()):
        why = locality_conflict(pmjay[pi]["name"], pmjay[pi]["district"], osm[oi]["lat"], osm[oi]["lon"], places_by_d, cfg)
        if why:
            match_rejects.append({"facility_id": f'osm:{osm[oi]["osm_id"]}', "name": pmjay[pi]["name"], "pmjay_id": pmjay[pi]["pmjay_id"],
                                  "district": pmjay[pi]["district"], "coord_accuracy": "osm", "lat": osm[oi]["lat"], "lon": osm[oi]["lon"],
                                  "check": "V2 locality (match)", "reason": why, "action": "PM-JAY/OSM link removed; hospital re-located separately"})
            del matches[pi]
    osm_to_p = {oi: (pi, s) for pi, (oi, s) in matches.items()}
    log(f"  matches kept after verification: {len(matches)} ({len(match_rejects)} links removed)")

    names = cfg["code_names"]
    rows, excluded = [], []

    def build(osm_f, p, score):
        codes = p["codes"] if p else set()
        name = (p["name"].title() if p else "") or (osm_f["name"] if osm_f else "")
        level, ev, why = classify(p["name"] if p else "", codes, osm_f, cfg) if p else classify("", codes, osm_f, cfg)
        oos = out_of_state(p["name"], cfg) if (p and not osm_f) else []
        if oos:  # e.g. CGHS rows for Max hospitals in Noida/Delhi filed under 'Hyderabad'
            level, why = "Excluded", f"hospital outside {cfg['state_name']} (name mentions {', '.join(oos)}; CGHS/PM-JAY list error)"
        own, own_src = ownership(name, osm_f, p["type"] if p else "", cfg)
        conflict = "yes" if osm_f and osm_f["emergency"] == "no" and codes & set(cfg["codes"]["trauma"] + cfg["codes"]["emergency_room"] + cfg["codes"]["icu"]) else ""
        return {
            "facility_id": f'osm:{osm_f["osm_id"]}' if osm_f else f'pmjay:{p["pmjay_id"]}',
            "name": name, "level": level, "in_main": level in ("Trauma-capable", "Emergency-confirmed", "Likely emergency"),
            "in_trauma": level == "Trauma-capable", "evidence": "; ".join(ev), "exclusion_reason": why,
            "facility_source": "OSM + PM-JAY" if (osm_f and p) else ("OSM only" if osm_f else "PM-JAY only"),
            "district": (osm_f["district"] if osm_f else p["district"]) or "", "pmjay_district": p["district"] if p else "",
            "outside_state": bool(osm_f and osm_f["outside_state"]), "km_outside_border": osm_f["km_outside_border"] if osm_f else 0,
            "lat": osm_f["lat"] if osm_f else "", "lon": osm_f["lon"] if osm_f else "",
            "coord_accuracy": "osm" if osm_f else "", "ownership": own, "ownership_source": own_src,
            "osm_id": osm_f["osm_id"] if osm_f else "", "osm_name": osm_f["name"] if osm_f else "",
            "pmjay_id": p["pmjay_id"] if p else "", "pmjay_name": p["name"] if p else "", "pmjay_address": p.get("address", "") if p else "",
            "pmjay_type": p["type"] if p else "",
            "empanelment_type": p["empanelment"] if p else "", "pmjay_codes": ", ".join(sorted(codes)),
            "pmjay_codes_decoded": "; ".join(f"{c}: {names.get(c, c)}" for c in sorted(codes)),
            "match_score": score if (osm_f and p) else "", "osm_emergency": osm_f["emergency"] if osm_f else "",
            "opening_hours": osm_f["opening_hours"] if osm_f else "", "phone": osm_f["phone"] if osm_f else "",
            "website": osm_f["website"] if osm_f else "", "conflict": conflict,
            "osm_last_edit": osm_f["last_edit"] if osm_f else "", "osm_check_date": osm_f["check_date"] if osm_f else "",
            "osm_snapshot": osm_ts, "pmjay_snapshot": p_snap if p else "",
        }

    for oi, f in enumerate(osm):
        pi_s = osm_to_p.get(oi)
        rows.append(build(f, pmjay[pi_s[0]] if pi_s else None, pi_s[1] if pi_s else ""))
    for pi, p in enumerate(pmjay):
        if pi not in matches:
            rows.append(build(None, p, ""))

    # 4. locate PM-JAY-only facilities: (a) OSM health points, (b) OSM place names for place-named govt
    #    facilities, (c) Nominatim geocoding (cached; only new queries hit the API)
    need = [r for r in rows if r["facility_source"] == "PM-JAY only" and r["level"] not in ("Excluded", "Unknown")]
    n_poi = n_place = 0
    for r in need:
        p = {"name": r["pmjay_name"], "district": r["district"]}
        hit = locate_by_poi(p, pois_by_d, nbd, cfg)
        if hit:
            n_poi += 1
        else:
            hit = locate_by_place(p, places_by_d, nbd)
            n_place += bool(hit)
        if hit:
            if locality_conflict(p["name"], p["district"], hit[0], hit[1], places_by_d, cfg):
                hit = None  # a candidate that fails V2 is skipped so the next strategy can try
        if hit:
            r["lat"], r["lon"], r["coord_accuracy"] = hit
    log(f"Located via OSM health points: {n_poi}; via OSM place names: {n_place}")
    # unique place name anywhere in Telangana (fixes wrong PM-JAY district labels for govt facilities)
    n_unique = 0
    for r in need:
        if r["lat"] == "":
            hit = locate_unique_place({"name": r["pmjay_name"], "district": r["district"]}, places, nbd)
            if hit:
                r["lat"], r["lon"], r["coord_accuracy"] = hit
                n_unique += 1
    log(f"Located via unique place name elsewhere in Telangana: {n_unique}")

    gcache_path = os.path.join(cache_dir, "geocode_cache.json")
    gcache = json.load(open(gcache_path)) if os.path.exists(gcache_path) else {}
    todo = [r for r in need if r["lat"] == "" and
            (r["in_main"] or (cfg["geocode_primary_care"] and r["level"].startswith("Stabilisation")))]
    if args.no_geocode:
        log(f"Skipping geocoding of {len(todo)} PM-JAY-only facilities (--no-geocode)")
    else:
        log(f"Geocoding {len(todo)} PM-JAY-only facilities (1 request/second; cached) ...")
        for k, r in enumerate(todo, 1):
            lat, lon, acc = geocode({"name": r["pmjay_name"], "district": r["district"], "address": r.get("pmjay_address", "")},
                                    cfg, districts, gcache, nbd)
            r["lat"], r["lon"], r["coord_accuracy"] = (lat or ""), (lon or ""), acc
            if k % 25 == 0:
                json.dump(gcache, open(gcache_path, "w"))
                log(f"  {k}/{len(todo)}")
        json.dump(gcache, open(gcache_path, "w"))

        # 4b. extra strategies for anything still unlocated (locality words, Telangana-wide name search, ORS)
        ors_key = os.environ.get("ORS_API_KEY", "")
        left = [r for r in need if r["lat"] == "" and
                (r["in_main"] or (cfg["geocode_primary_care"] and r["level"].startswith("Stabilisation")))]
        log(f"Extra locating for {len(left)} facilities (ORS geocoding {'on' if ors_key else 'off - set ORS_API_KEY to enable'}) ...")
        n_extra = 0
        for k, r in enumerate(left, 1):
            hit = locate_extra({"name": r["pmjay_name"], "district": r["district"]}, cfg, districts, places_by_d, nbd, gcache, ors_key)
            if hit:
                r["lat"], r["lon"], r["coord_accuracy"] = hit
                n_extra += 1
            if k % 25 == 0:
                json.dump(gcache, open(gcache_path, "w"))
                log(f"  {k}/{len(left)}")
        json.dump(gcache, open(gcache_path, "w"))
        log(f"  located {n_extra} more")

    # 4c. optional manual locations (data/manual_locations.csv) always win
    manual_path = os.path.join(HERE, "data", "manual_locations.csv")
    manual = load_manual_locations(manual_path)
    for r in need:
        for i in (r["pmjay_id"] or "").split("|"):
            if i in manual:
                r["lat"], r["lon"] = manual[i]
                r["coord_accuracy"] = "manual"

    # 4d. verification: independent checks on every PM-JAY-derived location; failures are removed
    verification = match_rejects + verify_locations(rows, cfg, districts, places_by_d, nbd)
    log(f"Verification: {len(verification)} problems found "
        f"({sum(v['action'] == 'location removed' for v in verification)} locations removed)")

    # 4e. community reports (Google Form export in data/community_reports.csv), checked automatically
    reports = read_community_reports(os.path.join(HERE, "data", "community_reports.csv"), cfg)
    community_results, community_layer = check_community_reports(reports, rows, cfg, districts, places_by_d, nbd, gcache)
    if reports:
        json.dump(gcache, open(gcache_path, "w"))
    log(f"Community reports: {len(reports)} read; " + ", ".join(
        f"{k} {v}" for k, v in collections.Counter(c['result'] for c in community_results).items()))
    # 5. split outputs
    final, unresolved = [], []
    for r in rows:
        if r["level"] in ("Excluded", "Unknown"):
            excluded.append(r)
        elif r["lat"] == "":
            if r["facility_source"] == "PM-JAY only" and r["coord_accuracy"] == "":
                r["coord_accuracy"] = "not geocoded"
            unresolved.append(r)
        else:
            final.append(r)

    # 5b. sensitivity scenario: unlocated emergency-relevant hospitals placed at their district HQ town
    #     (or, if the HQ isn't found, at the median location of the district's located hospitals)
    hq_points = {}
    for dname in districts.polys:
        hq = cfg.get("district_hq", {}).get(dname, dname.split("-")[0].split()[-1] if " " in dname else dname)
        key = re.sub(r"[^a-z]", "", hq.lower())
        c = [p for p in places_by_d.get(dname, []) if p["key"] == key and p.get("ptype") in ("city", "town", "suburb")]
        if c:
            hq_points[dname] = (c[0]["lat"], c[0]["lon"], f"district HQ ({hq})")
        else:
            pts = sorted((float(r["lat"]), float(r["lon"])) for r in final if r["district"] == dname and r["pmjay_id"])
            if pts:
                hq_points[dname] = (statistics.median(p[0] for p in pts), statistics.median(p[1] for p in pts), "median of district's PM-JAY hospitals")
    sensitivity = []
    for r in unresolved:
        if r["in_main"] and r["district"] in hq_points:
            s = dict(r)
            s["lat"], s["lon"] = round(hq_points[r["district"]][0], 6), round(hq_points[r["district"]][1], 6)
            s["coord_accuracy"] = "sensitivity: " + hq_points[r["district"]][2]
            sensitivity.append(s)

    # 6. quality checks (scripted)
    prev = read_csv(os.path.join(out_dir, "facilities.csv"))
    prev_rep = json.load(open(os.path.join(out_dir, "run_report.json"))) if os.path.exists(os.path.join(out_dir, "run_report.json")) else {}
    chk = report["checks"]
    inside = [r for r in final if not r["outside_state"]]
    chk["all_in_state_points_inside_a_district"] = all(districts.locate(float(r["lat"]), float(r["lon"])) for r in inside)
    chk["no_excluded_keywords_in_main"] = not any(
        r["in_main"] and kw_match(r["name"], cfg["exclude_name_keywords"]) and "trauma" not in r["evidence"].lower() and "emergency=yes" not in r["evidence"]
        for r in final)
    prev_osm = prev_rep.get("counts", {}).get("osm_facilities")
    if prev_osm:
        change = abs(len(osm) - prev_osm) / prev_osm * 100
        chk["osm_count_change_pct"] = round(change, 1)
        chk["osm_count_change_ok"] = change <= cfg["max_osm_count_change_pct"]
    else:
        chk["osm_count_change_ok"] = True
    chk["districts_found"] = len(districts.polys)
    chk["districts_ok"] = len(districts.polys) == 33
    report["counts"] = {
        "osm_facilities": len(osm), "osm_duplicates_merged": n_dupes, "pmjay_hospitals": len(pmjay), "pmjay_duplicate_rows_merged": n_pdup,
        "pmjay_matched": len(matches),
        "final_facilities": len(final), "main_scenario": sum(r["in_main"] for r in final),
        "trauma_scenario": sum(r["in_trauma"] for r in final),
        "stabilisation_layer": sum(r["level"].startswith("Stabilisation") for r in final),
        "border_facilities": sum(r["outside_state"] for r in final), "excluded_or_unknown": len(excluded),
        "unresolved_location": len(unresolved), "conflicts": sum(r["conflict"] == "yes" for r in final),
        "by_level": {lv: sum(r["level"] == lv for r in final) for lv in ("Trauma-capable", "Emergency-confirmed", "Likely emergency", "Stabilisation (primary care)")},
        "by_coord_accuracy": dict(collections.Counter(r["coord_accuracy"] for r in final)),
    }
    report["sources"] = {"osm_snapshot": osm_ts, "pmjay_file": os.path.basename(pfile) if pfile else "", "pmjay_snapshot": p_snap}
    critical = ["all_in_state_points_inside_a_district", "osm_count_change_ok", "districts_ok"]
    if not all(chk.get(c, True) for c in critical):
        report["status"] = "FAILED_CHECKS"

    # 7. change detection vs previous published run, labelled by what the change really means
    #    (opening dates are not available in any public source)
    snap_dir = os.path.join(cache_dir, "pmjay_snapshots")
    os.makedirs(snap_dir, exist_ok=True)
    cur_ids = {i for p in pmjay for i in p["pmjay_id"].split("|")}
    id_name = {i: p["name"] for p in pmjay for i in p["pmjay_id"].split("|")}
    if p_snap:
        json.dump({"snapshot": p_snap, "ids": id_name}, open(os.path.join(snap_dir, f"{p_snap}.json"), "w"))
    older = sorted(f for f in os.listdir(snap_dir) if f.endswith(".json") and f[:-5] < (p_snap or "0"))
    newly_emp, de_emp, pmjay_changes = set(), set(), []
    if older:
        prev_ids = json.load(open(os.path.join(snap_dir, older[-1])))["ids"]
        newly_emp = cur_ids - set(prev_ids)
        de_emp = set(prev_ids) - cur_ids
        pmjay_changes = [{"pmjay_id": i, "name": id_name[i], "change_type": "newly empanelled"} for i in sorted(newly_emp)] + \
                        [{"pmjay_id": i, "name": prev_ids[i], "change_type": "de-empanelled"} for i in sorted(de_emp)]

    def ids(r):
        return set(filter(None, (r.get("pmjay_id") or "").split("|")))

    changes = []
    pm = {r["facility_id"]: r for r in prev}
    nm = {r["facility_id"]: r for r in final}

    def add(r, ctype, detail=""):
        changes.append({"facility_id": r["facility_id"], "name": r["name"], "district": r["district"],
                        "level": r["level"], "change_type": ctype, "detail": detail})

    for fid, r in nm.items():
        o = pm.get(fid)
        emp_new = bool(ids(r) & newly_emp)
        if not o:
            if r["osm_id"] and emp_new:
                add(r, "likely new hospital", "newly mapped in OSM and newly empanelled in PM-JAY")
            elif r["osm_id"]:
                add(r, "newly mapped", "new in OSM (may be an existing hospital added to the map)")
            elif emp_new:
                add(r, "newly empanelled", "new in PM-JAY snapshot")
            else:
                add(r, "newly located", "existing PM-JAY hospital, location found this run")
            continue
        if emp_new and not (ids(o) & newly_emp):
            add(r, "newly empanelled", "now in PM-JAY (cashless treatment available)")
        if o["lat"] and r["lat"] and haversine_m(float(o["lat"]), float(o["lon"]), float(r["lat"]), float(r["lon"])) > cfg["move_threshold_m"]:
            add(r, "moved", "location changed by more than " + str(cfg["move_threshold_m"]) + " m")
        if o["level"] != r["level"]:
            add(r, "level changed", f'{o["level"]} -> {r["level"]}')
        if r.get("osm_check_date") and r["osm_check_date"] != o.get("osm_check_date", ""):
            add(r, "re-verified", f'OSM check_date {r["osm_check_date"]}')
    for fid, o in pm.items():
        if fid not in nm:
            if ids(o) & de_emp:
                add(o, "de-empanelled", "no longer in PM-JAY snapshot")
            elif o.get("osm_id"):
                add(o, "removed from map", "no longer in OSM or no longer classified as emergency-capable")
            else:
                add(o, "no longer located", "")
    if not prev:
        changes = []  # first run: nothing to compare
    report["counts"]["changes"] = len(changes)
    report["counts"]["changes_by_type"] = dict(collections.Counter(c["change_type"] for c in changes))
    report["counts"]["pmjay_newly_empanelled"] = len(newly_emp)
    report["counts"]["pmjay_de_empanelled"] = len(de_emp)
    report["counts"]["located_via"] = {"osm_health_points": n_poi, "osm_place_names": n_place, "unique_place_other_district": n_unique}
    report["counts"]["sensitivity_extra_facilities"] = len(sensitivity)
    report["counts"]["community_reports"] = dict(collections.Counter(c["result"] for c in community_results))
    report["counts"]["community_layer"] = len(community_layer)
    report["counts"]["verification_problems"] = len(verification)
    report["counts"]["verification_locations_removed"] = sum(v["action"] == "location removed" for v in verification)
    report["counts"]["verification_by_check"] = dict(collections.Counter(v["check"] for v in verification))
    n_template = update_manual_template(manual_path, unresolved) if report["status"] == "OK" else 0
    report["counts"]["manual_template_rows_added"] = n_template
    report["counts"]["manual_locations_applied"] = sum(r["coord_accuracy"] == "manual" for r in final)

    # 8. publish (only if critical checks pass) + dated history copy
    target = out_dir if report["status"] == "OK" else os.path.join(out_dir, "candidate_failed_checks")
    os.makedirs(target, exist_ok=True)
    write_csv(os.path.join(target, "facilities.csv"), final, FIELDS)
    write_csv(os.path.join(target, "excluded.csv"), excluded, FIELDS + ["exclusion_reason"])
    write_csv(os.path.join(target, "pmjay_unresolved.csv"), unresolved, FIELDS)
    write_csv(os.path.join(target, "changes.csv"), changes, ["facility_id", "name", "district", "level", "change_type", "detail"])
    write_csv(os.path.join(target, "pmjay_snapshot_changes.csv"), pmjay_changes, ["pmjay_id", "name", "change_type"])
    write_csv(os.path.join(target, "verification_report.csv"), verification,
              ["facility_id", "name", "pmjay_id", "district", "coord_accuracy", "lat", "lon", "check", "reason", "action"])
    write_lookup_helper(os.path.join(target, "manual_lookup_helper.csv"), unresolved, cfg)
    write_csv(os.path.join(target, "facilities_sensitivity.csv"), final + sensitivity, FIELDS)
    write_csv(os.path.join(target, "community_layer.csv"), community_layer, FIELDS)
    write_csv(os.path.join(target, "community_reports_checked.csv"), community_results,
              ["timestamp", "name", "district", "lat", "lon", "emergency", "source", "pmjay_id_reported", "located_district",
               "result", "evidence_level", "detail", "proof"])
    json.dump(report, open(os.path.join(target, "run_report.json"), "w"), indent=2, default=str)
    for fn in ("facilities.csv", "excluded.csv", "pmjay_unresolved.csv", "changes.csv", "pmjay_snapshot_changes.csv",
               "verification_report.csv", "facilities_sensitivity.csv", "community_layer.csv", "community_reports_checked.csv",
               "run_report.json"):
        shutil.copy(os.path.join(target, fn), os.path.join(hist_dir, fn))
    log(f"Status: {report['status']}")
    log(json.dumps(report["counts"], indent=2))


if __name__ == "__main__":
    main()
