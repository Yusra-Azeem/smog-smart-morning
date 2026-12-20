import json, logging, math, os, time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HERE = os.path.dirname(__file__)
with open(os.path.join(HERE, "stations.json")) as f:
    STATIONS = json.load(f)  # sample fallback only

logger = logging.getLogger()
logger.setLevel(logging.INFO)

STALE_HOURS = 3            # older than this = "stale"
MAX_LOCATION_AGE_H = 12    # ignore stations silent for longer than this
OPENAQ_URL = "https://api.openaq.org/v3"
DELHI_BBOX = "76.8,28.3,77.5,28.9"   # min_lon,min_lat,max_lon,max_lat
LOCATIONS_TTL, LATEST_TTL = 1800, 600  # cache seconds (free key = 60 requests/min)
MAX_FETCH = 30             # max OpenAQ "latest" calls per request
ROUTE_RADIUS_KM = 3        # stations this close to a route count for it
SECTION_KM = 5

_locations = {"ts": 0, "rows": []}   # survives between requests in a warm Lambda
_latest = {}                         # location id -> (fetched_at, reading or None)


class LiveError(Exception):
    pass


def num(v):
    if isinstance(v, bool):
        return None
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def dig(d, *keys):
    for k in keys:
        d = d.get(k) if isinstance(d, dict) else None
    return d


def km(lat1, lon1, lat2, lon2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371 * math.asin(math.sqrt(a))


def parse_time(s):
    try:
        t = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except Exception:
        return None


# ---------------- OpenAQ (live data) ----------------
def oaq(path, params):
    token = (os.environ.get("AQI_TOKEN") or "").strip()
    if not token:
        raise LiveError("AQI_TOKEN is not set on the Lambda")
    req = Request(f"{OPENAQ_URL}{path}?{urlencode(params)}", headers={
        "X-API-Key": token, "Accept": "application/json",
        "User-Agent": "smog-smart-morning/1.0"})
    try:
        with urlopen(req, timeout=6) as r:
            return json.loads(r.read().decode("utf-8"))
    except HTTPError as e:
        hint = {401: " (check the key)", 429: " (rate limited, try again in a minute)"}.get(e.code, "")
        raise LiveError(f"OpenAQ HTTP {e.code}{hint}")
    except Exception as e:
        raise LiveError(f"OpenAQ {type(e).__name__}")


def delhi_locations():
    """All Delhi stations that measure PM2.5 (one cached request)."""
    if _locations["rows"] and time.time() - _locations["ts"] < LOCATIONS_TTL:
        return _locations["rows"]
    rows, page = [], 1
    while page <= 3:
        data = oaq("/locations", {"bbox": DELHI_BBOX, "parameters_id": 2, "limit": 1000, "page": page})
        results = data.get("results") or []
        for loc in results:
            ids = [s.get("id") for s in loc.get("sensors") or [] if dig(s, "parameter", "id") == 2]
            lat, lon = num(dig(loc, "coordinates", "latitude")), num(dig(loc, "coordinates", "longitude"))
            last = parse_time(dig(loc, "datetimeLast", "utc"))
            if ids and lat is not None and lon is not None and last:
                rows.append({"id": loc["id"], "name": loc.get("name") or f"Station {loc['id']}",
                             "lat": lat, "lon": lon, "sensors": ids, "last": last})
        if len(results) < 1000:
            break
        page += 1
    _locations.update(ts=time.time(), rows=rows)
    return rows


def location_reading(loc):
    hit = _latest.get(loc["id"])
    if hit and time.time() - hit[0] < LATEST_TTL:
        return hit[1]
    data = oaq(f"/locations/{loc['id']}/latest", {"limit": 100})
    best = None
    for r in data.get("results") or []:
        if r.get("sensorsId") not in loc["sensors"]:
            continue
        v, t = num(r.get("value")), parse_time(dig(r, "datetime", "utc"))
        if v is None or v < 0 or v > 1999 or t is None:
            continue
        if best is None or t > best["t"]:
            best = {"pm25": v, "t": t}
    _latest[loc["id"]] = (time.time(), best)
    return best


def live_stations(points, per_point):
    """Fresh PM2.5 for the stations nearest to each (lat, lon) point only."""
    now = datetime.now(timezone.utc)
    locs = [l for l in delhi_locations() if (now - l["last"]).total_seconds() <= MAX_LOCATION_AGE_H * 3600]
    if not locs:
        raise LiveError("OpenAQ returned no recently active Delhi PM2.5 stations")
    chosen = {}
    for lat, lon in points:
        for l in sorted(locs, key=lambda l: km(lat, lon, l["lat"], l["lon"]))[:per_point]:
            chosen[l["id"]] = l
    chosen = list(chosen.values())[:MAX_FETCH]
    errors = []

    def one(l):
        try:
            return l, location_reading(l)
        except LiveError as e:
            errors.append(str(e))
            return l, None

    with ThreadPoolExecutor(max_workers=4) as pool:
        got = list(pool.map(one, chosen))
    out = [{"name": l["name"], "lat": l["lat"], "lon": l["lon"], "pm25": r["pm25"],
            "minutes_ago": max(0, (now - r["t"]).total_seconds() / 60)} for l, r in got if r]
    if not out:
        raise LiveError(errors[0] if errors else "OpenAQ returned no PM2.5 readings")
    return out


def get_stations(points, per_point):
    try:
        return live_stations(points, per_point), "live", "ok"
    except LiveError as e:
        logger.warning("live data unavailable: %s", e)
        return STATIONS, "sample", str(e)


# ---------------- Routes ----------------
def clients():
    import boto3
    region = os.environ.get("AWS_REGION", "ap-south-1")
    return boto3.client("geo-places", region_name=region), boto3.client("geo-routes", region_name=region)


def geocode(client, text):
    q = text if "delhi" in text.lower() else f"{text}, Delhi"
    items = client.geocode(QueryText=q, MaxResults=1, Filter={"IncludeCountries": ["IND"]}).get("ResultItems") or []
    if not items or len(items[0].get("Position") or []) != 2:
        raise ValueError(f"Could not find this place: {text}")
    return items[0]["Position"], items[0].get("Title") or text


def line_of(route):
    pts = []
    for leg in route.get("Legs") or []:
        for p in dig(leg, "Geometry", "LineString") or []:
            if len(p) == 2 and num(p[0]) is not None and num(p[1]) is not None:
                pair = [float(p[0]), float(p[1])]
                if not pts or pts[-1] != pair:
                    pts.append(pair)
    return pts


def duration_s(route, dist_km):
    for v in (dig(route, "Summary", "Duration"), dig(route, "Summary", "Overview", "Duration")):
        if num(v) and num(v) > 0:
            return num(v)
    total = sum(num(dig(leg, "VehicleLegDetails", "Summary", "Overview", "Duration")) or 0
                for leg in route.get("Legs") or [])
    return total if total > 0 else dist_km / 25 * 3600  # rough 25 km/h fallback


def thin(points, limit=300):
    if len(points) <= limit:
        return points
    out = points[::math.ceil(len(points) / limit)]
    if out[-1] != points[-1]:
        out.append(points[-1])
    return out


def sample_points(points, every_km=3):
    out, acc = [(points[0][1], points[0][0])], 0.0
    for a, b in zip(points, points[1:]):
        acc += km(a[1], a[0], b[1], b[0])
        if acc >= every_km:
            out.append((b[1], b[0]))
            acc = 0.0
    out.append((points[-1][1], points[-1][0]))
    return out


def project(station, points):
    """Distance (km) from a station to the route, and how far along the route it sits."""
    lat0 = math.radians(sum(p[1] for p in points) / len(points))
    kx, ky = 111.32 * math.cos(lat0), 111.32
    sx, sy = station["lon"] * kx, station["lat"] * ky
    travelled, best_d, best_p = 0.0, float("inf"), 0.0
    for a, b in zip(points, points[1:]):
        ax, ay, bx, by = a[0] * kx, a[1] * ky, b[0] * kx, b[1] * ky
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        t = 0 if l2 == 0 else max(0, min(1, ((sx - ax) * dx + (sy - ay) * dy) / l2))
        d = math.hypot(sx - (ax + t * dx), sy - (ay + t * dy))
        seg = km(a[1], a[0], b[1], b[0])
        if d < best_d:
            best_d, best_p = d, travelled + t * seg
        travelled += seg
    return best_d, best_p


def summarize(route, stations, use_live):
    near, sections = [], {}
    for s in stations:
        d, progress = project(s, route["coordinates"])
        if d > ROUTE_RADIUS_KM:
            continue
        age = s["minutes_ago"] / 60
        stale = age > STALE_HOURS
        near.append({"name": s["name"], "lat": s["lat"], "lon": s["lon"], "pm25": s["pm25"],
                     "age_hours": round(age, 1), "stale": stale, "distance_from_route_km": round(d, 1)})
        if use_live and not stale:
            sections.setdefault(int(progress // SECTION_KM), []).append(s["pm25"])
    total = max(1, math.ceil(route["distance_km"] / SECTION_KM))
    fresh = sum(len(v) for v in sections.values())
    ok = use_live and fresh >= 2 and len(sections) >= min(2, total)
    sec_avg = {k: sum(v) / len(v) for k, v in sections.items()}
    avg = round(sum(sec_avg.values()) / len(sec_avg), 1) if ok else None  # each section counts once
    worst = None
    if ok:
        k = max(sec_avg, key=sec_avg.get)
        worst = {"start_km": k * SECTION_KM, "end_km": round(min(route["distance_km"], (k + 1) * SECTION_KM), 1),
                 "average_pm25": round(sec_avg[k], 1)}
    hours = route["duration_seconds"] / 3600
    return {**route, "duration_min": round(route["duration_seconds"] / 60), "nearby_stations": near,
            "fresh_station_count": fresh, "sections_covered": len(sections), "sections_total": total,
            "average_pm25": avg, "exposure_index": round(avg * hours, 1) if ok else None,
            "worst_section": worst, "data_sufficient": ok}


def plan_route(source, destination):
    places, router = clients()
    origin, olabel = geocode(places, source)
    target, dlabel = geocode(places, destination)
    resp = router.calculate_routes(Origin=origin, Destination=target, TravelMode="Car",
                                   MaxAlternatives=3, LegGeometryFormat="Simple")
    routes = []
    for r in resp.get("Routes") or []:
        pts = line_of(r)
        if len(pts) < 2:
            continue
        dist = round(sum(km(a[1], a[0], b[1], b[0]) for a, b in zip(pts, pts[1:])), 1)
        routes.append({"id": len(routes), "coordinates": thin(pts), "distance_km": dist,
                       "duration_seconds": round(duration_s(r, dist))})
    if not routes:
        raise ValueError("No drivable route was found between those places.")

    points = [p for r in routes for p in sample_points(r["coordinates"])]
    stations, source_kind, status = get_stations(points, 4)
    summarized = [summarize(r, stations, source_kind == "live") for r in routes]
    ok = [r for r in summarized if r["data_sufficient"]]
    recommended = fastest = min(summarized, key=lambda r: r["duration_seconds"])["id"]
    cleanest = min(ok, key=lambda r: r["average_pm25"])["id"] if ok else None
    if len(ok) >= 2:
        recommended = min(ok, key=lambda r: r["exposure_index"])["id"]
        reason = ("Recommended route has the lowest estimated exposure "
                  "(average fresh PM2.5 along the route x travel time).")
    elif source_kind != "live":
        recommended = None
        reason = f"Live air data is unavailable ({status}), so no air-quality recommendation is made."
    elif len(routes) == 1:
        recommended = None
        reason = "Only one route was found between these places."
    else:
        recommended = None
        reason = "Not enough fresh station coverage along these routes to say which has cleaner air."
    return {"source": source_kind, "live_status": status, "source_location": olabel,
            "destination_location": dlabel, "routes": summarized, "recommended_id": recommended,
            "cleanest_id": cleanest, "fastest_id": fastest, "selection_reason": reason}


def reply(code, body):
    return {"statusCode": code, "body": json.dumps(body)}


def lambda_handler(event, context):
    q = event.get("queryStringParameters") or {}
    if q.get("action") == "route":
        source, destination = (q.get("source") or "").strip(), (q.get("destination") or "").strip()
        if not source or not destination:
            return reply(400, {"error": "Enter both a starting place and a destination."})
        if len(source) > 200 or len(destination) > 200:
            return reply(400, {"error": "Each place must be 200 characters or fewer."})
        try:
            return reply(200, plan_route(source, destination))
        except ValueError as e:
            return reply(400, {"error": str(e)})
        except Exception as e:
            logger.exception("route failed")
            return reply(502, {"error": f"Route service error: {type(e).__name__}: {str(e)[:200]}"})

    try:
        lat, lon = float(q["lat"]), float(q["lon"])
    except (KeyError, ValueError):
        return reply(400, {"error": "Send lat and lon, e.g. ?lat=28.61&lon=77.21"})
    mode = q.get("mode", "freshest")
    if mode not in ("freshest", "closest"):
        mode = "freshest"

    stations, source, status = get_stations([(lat, lon)], 8)
    rows = []
    for s in stations:
        d, age = km(lat, lon, s["lat"], s["lon"]), s["minutes_ago"] / 60
        rows.append({"name": s["name"], "pm25": s["pm25"], "lat": s["lat"], "lon": s["lon"],
                     "distance_km": round(d, 1), "age_hours": round(age, 1), "_d": d, "_a": age,
                     "stale": age > STALE_HOURS, "score": round(d if mode == "closest" else d + age * 2, 1)})
    nearest = min(rows, key=lambda r: r["_d"])
    top = sorted(rows, key=lambda r: r["score"])[:3]
    best = top[0]
    if best["_d"] <= 3 and best["_a"] <= 1:
        best["confidence"] = "High"
    elif best["_d"] <= 7 and best["_a"] <= 3:
        best["confidence"] = "Medium"
    else:
        best["confidence"] = "Low"
    best["confidence_reason"] = f"Station {best['distance_km']} km away, updated {best['age_hours']} h ago"
    for s in top:
        del s["_d"], s["_a"]

    if all(r["stale"] for r in top):
        reason = "No recent data nearby. The closest stations last reported more than 3 hours ago."
    elif best["name"] != nearest["name"] and nearest["stale"]:
        reason = (f"Skipped {nearest['name']} (nearest, {nearest['distance_km']} km) because it last "
                  f"reported {nearest['age_hours']} h ago. Showing {best['name']} "
                  f"({best['distance_km']} km, updated {best['age_hours']} h ago).")
    else:
        reason = f"Showing {best['name']} ({best['distance_km']} km, updated {best['age_hours']} h ago)."
    return reply(200, {"mode": mode, "reason": reason, "source": source, "live_status": status, "stations": top})