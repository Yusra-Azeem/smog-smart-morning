import json, math, os

HERE = os.path.dirname(__file__)
with open(os.path.join(HERE, "stations.json")) as f:
    STATIONS = json.load(f)

STALE_HOURS = 3  # older than this = "stale"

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

    rows = []
    for s in STATIONS:
        d = km(lat, lon, s["lat"], s["lon"])
        age = s["minutes_ago"] / 60
        score = d if mode == "closest" else d + age * 2
        rows.append({
            "name": s["name"], "pm25": s["pm25"],
            "distance_km": round(d, 1), "age_hours": round(age, 1),
            "stale": age > STALE_HOURS, "score": round(score, 1),
        })

    nearest = min(rows, key=lambda r: r["distance_km"])
    top = sorted(rows, key=lambda r: r["score"])[:3]
    best = top[0]

    if all(r["stale"] for r in top):
        reason = "No recent data nearby. The closest stations last reported more than 3 hours ago."
    elif best["name"] != nearest["name"] and nearest["stale"]:
        reason = (f"Skipped {nearest['name']} (nearest, {nearest['distance_km']} km) because it last "
                  f"reported {nearest['age_hours']} h ago. Showing {best['name']} "
                  f"({best['distance_km']} km, updated {best['age_hours']} h ago).")
    else:
        reason = (f"Showing {best['name']} ({best['distance_km']} km, "
                  f"updated {best['age_hours']} h ago).")

    return reply(200, {"mode": mode, "reason": reason, "stations": top})
