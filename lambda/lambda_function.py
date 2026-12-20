import json, math, os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

HERE = os.path.dirname(__file__)
with open(os.path.join(HERE, "stations.json")) as f:
    STATIONS = json.load(f)

STALE_HOURS = 3  # older than this = "stale"
OPENAQ_URL = "https://api.openaq.org/v3"
DELHI_BBOX = "76.8,28.3,77.5,28.9"

def openaq_json(path, params, token):
    url = f"{OPENAQ_URL}{path}?{urlencode(params)}"
    request = Request(url, headers={"X-API-Key": token})
    with urlopen(request, timeout=5) as response:
        return json.loads(response.read().decode("utf-8"))

def pages(path, params, token):
    page = 1
    while True:
        payload = openaq_json(path, {**params, "page": page}, token)
        results = payload.get("results") or []
        yield from results
        if len(results) < params["limit"]:
            break
        page += 1

def valid_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None

def live_location(location, token):
    pm25_sensor_ids = set()
    for sensor in location.get("sensors", []):
        parameter = sensor.get("parameter") or {}
        if parameter.get("id") == 2 or (parameter.get("name") or "").lower() == "pm25":
            pm25_sensor_ids.add(sensor.get("id"))
    if not pm25_sensor_ids:
        return None

    latest = list(pages(
        f"/locations/{location['id']}/latest", {"limit": 100}, token
    ))
    location_coords = location.get("coordinates") or {}
    candidates = []
    now = datetime.now(timezone.utc)
    for reading in latest:
        if reading.get("sensorsId") not in pm25_sensor_ids:
            continue
        value = valid_number(reading.get("value"))
        timestamp = (reading.get("datetime") or {}).get("utc")
        if value is None or value < 0 or not isinstance(timestamp, str):
            continue
        try:
            measured_at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if measured_at.tzinfo is None:
                measured_at = measured_at.replace(tzinfo=timezone.utc)
        except (AttributeError, TypeError, ValueError):
            continue

        coords = reading.get("coordinates") or {}
        lat = valid_number(coords.get("latitude"))
        lon = valid_number(coords.get("longitude"))
        if lat is None:
            lat = valid_number(location_coords.get("latitude"))
        if lon is None:
            lon = valid_number(location_coords.get("longitude"))
        if lat is None or lon is None or not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        age_minutes = max(0, (now - measured_at.astimezone(timezone.utc)).total_seconds() / 60)
        candidates.append({
            "name": location.get("name") or location.get("locality") or f"OpenAQ {location['id']}",
            "lat": lat, "lon": lon, "pm25": value, "minutes_ago": age_minutes,
            "_measured_at": measured_at,
        })
    return max(candidates, key=lambda station: station["_measured_at"]) if candidates else None

def fetch_live_stations():
    token = os.environ.get("AQI_TOKEN")
    if not token:
        return []
    try:
        locations = list(pages("/locations", {
            "bbox": DELHI_BBOX, "parameters_id": 2, "limit": 100
        }, token))
        def fetch_location(location):
            try:
                return live_location(location, token)
            except Exception:
                # One bad location must not discard readings from other locations.
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            stations = list(pool.map(fetch_location, locations))
        return [
            {key: station[key] for key in ("name", "lat", "lon", "pm25", "minutes_ago")}
            for station in stations if station
        ]
    except Exception:
        # Fall back only when the location list itself cannot be obtained.
        return []

def km(lat1, lon1, lat2, lon2):
    r = 6371
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))

def reply(code, body):
    return {"statusCode": code, "body": json.dumps(body)}

def lambda_handler(event, context):
    q = event.get("queryStringParameters") or {}
    try:
        lat, lon = float(q["lat"]), float(q["lon"])
    except (KeyError, ValueError):
        return reply(400, {"error": "Send lat and lon, e.g. ?lat=28.61&lon=77.21"})
    mode = q.get("mode", "freshest")
    if mode not in ("freshest", "closest"):
        mode = "freshest"

    live_stations = fetch_live_stations()
    stations = live_stations or STATIONS
    source = "live" if live_stations else "sample"
    rows = []
    for s in stations:
        d = km(lat, lon, s["lat"], s["lon"])
        age = s["minutes_ago"] / 60
        score = d if mode == "closest" else d + age * 2
        rows.append({
            "name": s["name"], "pm25": s["pm25"],
            "lat": s["lat"], "lon": s["lon"],
            "distance_km": round(d, 1), "age_hours": round(age, 1),
            "_distance_km": d, "_age_hours": age,
            "stale": age > STALE_HOURS, "score": round(score, 1),
        })

    nearest = min(rows, key=lambda r: r["distance_km"])
    top = sorted(rows, key=lambda r: r["score"])[:3]
    best = top[0]

    # Rate the best station by distance and report age.
    if best["_distance_km"] <= 3 and best["_age_hours"] <= 1:
        confidence = "High"
    elif best["_distance_km"] <= 7 and best["_age_hours"] <= 3:
        confidence = "Medium"
    else:
        confidence = "Low"
    best["confidence"] = confidence
    best["confidence_reason"] = (
        f"Station {best['distance_km']} km away, updated {best['age_hours']} h ago"
    )
    for station in top:
        del station["_distance_km"], station["_age_hours"]

    if all(r["stale"] for r in top):
        reason = "No recent data nearby. The closest stations last reported more than 3 hours ago."
    elif best["name"] != nearest["name"] and nearest["stale"]:
        reason = (f"Skipped {nearest['name']} (nearest, {nearest['distance_km']} km) because it last "
                  f"reported {nearest['age_hours']} h ago. Showing {best['name']} "
                  f"({best['distance_km']} km, updated {best['age_hours']} h ago).")
    else:
        reason = (f"Showing {best['name']} ({best['distance_km']} km, "
                  f"updated {best['age_hours']} h ago).")

    return reply(200, {"mode": mode, "reason": reason, "source": source, "stations": top})
