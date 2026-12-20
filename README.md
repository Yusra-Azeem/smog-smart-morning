# Smog-Smart Morning

**Cleaner-air route finder for Delhi, built for Winter Hacks (WeMakeDevs x AWS Builder Center).**

- **Live app:** https://breathe-easier-routes.amplify.app/
- **Demo video:** https://youtu.be/11gL-HLMeTI?si=ZO9qwi0yyGmm-KEE
- **Team:** Yusra Azeem ,IGDTUW Delhi

## The problem
Every winter, Delhi's air quality becomes very poor, and students still have to travel early for classes and practice, often in the dark and the smog. But pollution isn't the same everywhere: readings can differ noticeably between neighbourhoods and roads. Most AQI apps show one city-wide number, so they can't help you choose how to get there.

Breathe Easier Routes compares the alternative routes between your start and destination using live PM2.5 readings from stations along each route, and suggests the route with the freshest, cleaner air. It only uses recent readings, and when there isn't enough fresh data it says so instead of guessing.

## What it does

1. **Route finder.** Enter a start and a destination in Delhi. The app gets up to 3 alternative routes and checks live PM2.5 readings from stations within 3 km of each route.
2. **Honest scoring.** Readings older than 3 hours are marked stale and are not used. Each route gets an average PM2.5, an air band (CPCB PM2.5 scale, approximate), its worst 5 km stretch, and how much of the route is covered by fresh stations.
3. **Clear suggestion.** Routes are labelled *Cleanest air*, *Fastest* and *Recommended*. The recommendation is the lowest estimated exposure: average fresh PM2.5 along the route x travel time. If there is not enough fresh data, the app says so and makes no recommendation.
4. **Compare places.** Pick 1 to 3 places (campus, ground, area). Each shows its best station, distance, data age and a High / Medium / Low confidence rating. Ranking uses `score = distance_km + 2 x hours_old` (or distance only with the "Closest" toggle).
5. **Stale data is visible.** Stale stations are shown in orange on the map and in the cards, and the reason a station was skipped is explained.

## Architecture

```mermaid
flowchart LR
  U[Browser: Amplify-hosted page] -->|GET| F[Lambda Function URL]
  F --> L[AWS Lambda: Python]
  L -->|geocode + routes| A[Amazon Location Service]
  L -->|PM2.5 latest| O[OpenAQ API]
  L -->|JSON| U
```

## How AWS is used

| Service | Role |
|---|---|
| **AWS Amplify** | Hosts the static web page (HTML, JavaScript, Leaflet map). |
| **AWS Lambda** (+ Function URL) | Backend in Python: fetches live data, ranks stations, scores routes. |
| **Amazon Location Service** | Geocodes place names (`geo-places`) and calculates alternative routes (`geo-routes`). |
| **Lambda environment variables** | Keep the OpenAQ API key out of the code. |

## Design decisions

- **Respects API limits.** OpenAQ's free key allows 60 requests a minute. The Lambda fetches only the stations nearest the places or routes, and caches the station list (30 min) and latest readings (10 min).
- **Fails honestly.** If live data is unavailable, the app falls back to sample data, labels it "Sample data" with the reason, and makes no air-quality recommendation.
- **No secrets in the repo.** The OpenAQ key lives only in the Lambda environment variable `AQI_TOKEN`.

## Project structure

```
lambda/lambda_function.py   backend: live data, ranking, route scoring
lambda/stations.json        sample stations (fallback only)
web/index.html              single-page frontend
```

## Run or deploy it yourself

1. **Lambda (Python 3.12):** upload `lambda_function.py` and `stations.json` as a zip with both files at the root. Set timeout to 1 min, memory 256 MB, and add the environment variable `AQI_TOKEN` (free key from explore.openaq.org). Create a Function URL (auth NONE, CORS allow origin `*`).
2. **Permissions:** allow the Lambda role `geo-places:Geocode` and `geo-routes:CalculateRoutes`.
3. **Frontend:** put your Function URL in `LAMBDA_URL` in `web/index.html`, then deploy the `web/` folder to Amplify (Deploy without Git) or open the file locally.

## Limits

- Informational only, **not medical advice**. Higher PM2.5 means more pollution: consider limiting time outdoors.
- The route comparison is an estimate from nearby stations, not a measurement along the road. Coverage depends on which stations are active.
- Sample data (real station names, approximate values) is used only when live data is unavailable.

## Next steps

Hourly history with EventBridge and DynamoDB to show whether air is improving or worsening, and a morning alert for a saved route.

## Credits

Air-quality data: [OpenAQ](https://openaq.org). Map tiles: OpenStreetMap contributors. Map library: Leaflet.
