#!/usr/bin/env python3

import asyncio
import math
import os
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from html import escape
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Nærliggende kollektivavganger")

ENTUR_URL = "https://api.entur.io/journey-planner/v3/graphql"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

# Sett disse som miljøvariabler før oppstart.
CLIENT_NAME = os.getenv("ET_CLIENT_NAME", "min-kollektivapp")
USER_AGENT = os.getenv(
    "NOMINATIM_USER_AGENT",
    "min-kollektivapp (kontakt: deg@example.com)",
)

# En enkel cache unngår å geokode samme adresse hver gang.
_geocode_cache: dict[str, tuple[float, float]] = {}

# Grovt anslag: luftlinje * 1,3 blir anslått gangavstand.
WALKING_DISTANCE_FACTOR = 1.3
WALKING_SPEED_METERS_PER_MINUTE = 75  # 4,5 km/t
MAX_STOPS_TO_CHECK = 25
MAX_CONCURRENT_ENTUR_REQUESTS = 6


async def geocode(client: httpx.AsyncClient, address: str) -> tuple[float, float]:
    if address in _geocode_cache:
        return _geocode_cache[address]

    try:
        response = await client.get(
            NOMINATIM_URL,
            params={
                "q": address,
                "format": "jsonv2",
                "limit": 1,
                "countrycodes": "no",
            },
            headers={"User-Agent": USER_AGENT},
        )
        response.raise_for_status()
        results = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Kunne ikke slå opp adressen: {exc}",
        ) from exc

    if not results:
        raise HTTPException(status_code=404, detail="Fant ikke adressen.")

    coordinates = (float(results[0]["lat"]), float(results[0]["lon"]))
    _geocode_cache[address] = coordinates
    return coordinates


async def entur_graphql(
    client: httpx.AsyncClient,
    query: str,
    variables: dict[str, Any],
) -> dict[str, Any]:
    try:
        response = await client.post(
            ENTUR_URL,
            json={"query": query, "variables": variables},
            headers={
                "ET-Client-Name": CLIENT_NAME,
                "Content-Type": "application/json",
            },
        )
        response.raise_for_status()
        result = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Feil ved kontakt med Entur: {exc}",
        ) from exc

    if result.get("errors"):
        raise HTTPException(
            status_code=502,
            detail={"message": "Entur svarte med en GraphQL-feil", "errors": result["errors"]},
        )

    return result["data"]


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Luftlinjeavstand mellom to koordinater."""
    earth_radius = 6_371_000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2) ** 2
    )
    return 2 * earth_radius * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None

    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    except ValueError:
        return None

NEARBY_STOPS_QUERY = """
query NearbyStops($lat: Float!, $lon: Float!, $distance: Float!) {
  nearest(
    latitude: $lat
    longitude: $lon
    maximumDistance: $distance
    filterByPlaceTypes: [stopPlace]
  ) {
    edges {
      node {
        distance
        place {
          ... on StopPlace {
            id
            name
            latitude
            longitude
          }
        }
      }
    }
  }
}
"""

DEPARTURES_QUERY = """
query StopDepartures($id: String!, $range: Int!, $count: Int!) {
  stopPlace(id: $id) {
    id
    name
    estimatedCalls(timeRange: $range, numberOfDepartures: $count) {
      aimedDepartureTime
      expectedDepartureTime
      realtime
      destinationDisplay {
        frontText
      }
      serviceJourney {
        id
        journeyPattern {
          line {
            publicCode
            name
            transportMode
          }
        }
      }
    }
  }
}
"""

@app.get("/", response_class=HTMLResponse)
async def home():
    return """
    <!doctype html>
    <html lang="no">
    <head>
      <meta charset="utf-8">
      <meta name="viewport" content="width=device-width, initial-scale=1">
      <title>Kollektivavganger i nærheten</title>
      <style>
        body {
          max-width: 42rem;
          margin: 3rem auto;
          padding: 0 1rem;
          font: 1rem/1.5 sans-serif;
          color: #222;
        }
        label { display: block; margin-top: 1rem; }
        input, select, button {
          box-sizing: border-box;
          width: 100%;
          padding: .65rem;
          margin-top: .25rem;
          font: inherit;
        }
        button { margin-top: 1.5rem; cursor: pointer; }
        small { color: #555; }
      </style>
    </head>
    <body>
      <h1>Kollektivavganger i nærheten</h1>
      <p>Velg adresse og hvor langt du vil gå til et stoppested.</p>

      <form method="get" action="departures">
        <label>
          Adresse
          <input
            type="text"
            name="address"
            value="Glads vei 64, Oslo, Norge"
            required
          >
        </label>

        <label>
          Maks gangavstand (meter)
          <input
            type="number"
            name="max_walk_distance_m"
            value="1000"
            min="100"
            max="5000"
            required
          >
        </label>

        <label>
          Maks gåtid (minutter)
          <input
            type="number"
            name="max_walk_minutes"
            value="15"
            min="1"
            max="90"
            required
          >
        </label>

        <label>
          Se etter avganger de neste (minutter)
          <input
            type="number"
            name="within_minutes"
            value="90"
            min="5"
            max="360"
            required
          >
        </label>

        <label>
          Avganger du rekker å gå til
          <select name="only_reachable">
            <option value="true" selected>Ja</option>
            <option value="false">Vis også avganger jeg kanskje ikke rekker</option>
          </select>
        </label>

        <button type="submit">Finn avganger</button>
      </form>

      <p><small>
        Gangavstand og gåtid er grove anslag, ikke en beregnet gangrute.
      </small></p>
    </body>
    </html>
    """

def render_results_page(payload: dict[str, Any]) -> HTMLResponse:
    def esc(value: Any) -> str:
        return escape(str(value if value is not None else ""))

    rows = []

    for item in payload.get("departures", []):
        departure = parse_datetime(item.get("departure_time"))
        leave_by = parse_datetime(item.get("leave_by"))

        departure_text = (
            departure.astimezone().strftime("%H:%M") if departure else "—"
        )
        leave_by_text = leave_by.astimezone().strftime("%H:%M") if leave_by else "—"

        line = item.get("line") or item.get("line_name") or "?"
        destination = item.get("destination") or "Ukjent retning"
        realtime_text = " · sanntid" if item.get("realtime") else ""

        rows.append(
            f"""
            <article class="departure">
              <div class="time">{esc(departure_text)}</div>
              <div>
                <div>
                  <span class="line">{esc(line)}</span>
                  <strong>{esc(destination)}</strong>
                </div>
                <div class="meta">
                  {esc(item.get("transport_mode"))}
                  · {esc(item.get("stop_name"))}
                  · ca. {esc(item.get("estimated_walk_distance_m"))} m,
                  {esc(item.get("estimated_walk_minutes"))} min gange
                </div>
                <div class="meta">
                  Gå hjemmefra senest {esc(leave_by_text)}{realtime_text}
                </div>
              </div>
            </article>
            """
        )

    if rows:
        results_html = "\\n".join(rows)
    else:
        results_html = '<p class="empty">Ingen avganger funnet med disse valgene.</p>'

    address = esc(payload.get("address", ""))
    limits = payload.get("limits", {})

    html = f"""<!doctype html>
<html lang="no">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Avganger nær {address}</title>
  <style>
    body {{
      max-width: 48rem;
      margin: 2rem auto;
      padding: 0 1rem;
      color: #202124;
      font: 1rem/1.5 system-ui, sans-serif;
    }}
    h1 {{ font-size: 1.6rem; }}
    .summary, .meta, .note {{ color: #555; }}
    .departure {{
      display: flex;
      gap: 1rem;
      padding: 1rem 0;
      border-bottom: 1px solid #ddd;
    }}
    .time {{ min-width: 4.5rem; font-size: 1.5rem; font-weight: 700; }}
    .line {{
      display: inline-block;
      margin-right: .4rem;
      padding: .1rem .5rem;
      border-radius: .3rem;
      background: #174ea6;
      color: white;
      font-weight: 700;
    }}
    .meta {{ font-size: .9rem; margin-top: .2rem; }}
    .empty {{ padding: 1rem; background: #f2f2f2; }}
  </style>
</head>
<body>
  <h1>Avganger nær {address}</h1>
  <p class="summary">
    Maks gange: {esc(limits.get("max_walk_distance_m"))} m /
    {esc(limits.get("max_walk_minutes"))} min.
    Søker {esc(limits.get("within_minutes"))} min framover.
  </p>
  <p><a href="./">← Endre søk</a></p>
  {results_html}
  <p class="note">{esc(payload.get("walking_estimate", ""))}</p>
</body>
</html>"""

    return HTMLResponse(content=html)

@app.get("/departures")
async def nearby_departures(
    request: Request,
    address: str = Query("Glads vei 64, Oslo, Norge", min_length=3, max_length=250),
    max_walk_distance_m: int = Query(1000, ge=100, le=5000),
    max_walk_minutes: int = Query(15, ge=1, le=90),
    within_minutes: int = Query(90, ge=5, le=360),
    only_reachable: bool = Query(True),
):
    """
    Finn avganger nær en adresse.

    only_reachable=true skjuler avganger du trolig ikke rekker å gå til.
    within_minutes angir hvor langt fram i tid appen skal lete etter avganger.
    """
    timeout = httpx.Timeout(20.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        lat, lon = await geocode(client, address)

        stops_data = await entur_graphql(
            client,
            NEARBY_STOPS_QUERY,
            {
                "lat": lat,
                "lon": lon,
                # Hent stopp i luftlinjeradius og filtrer etter ganganslaget etterpå.
                "distance": float(max_walk_distance_m),
            },
        )

        edges = stops_data.get("nearest", {}).get("edges", [])
        stops = []

        for edge in edges:
            node = edge.get("node", {})
            place = node.get("place")
            if not place or place.get("latitude") is None or place.get("longitude") is None:
                continue

            straight_line = haversine_meters(
                lat,
                lon,
                float(place["latitude"]),
                float(place["longitude"]),
            )
            estimated_walk_distance = straight_line * WALKING_DISTANCE_FACTOR
            estimated_walk_minutes = (
                estimated_walk_distance / WALKING_SPEED_METERS_PER_MINUTE
            )

            if estimated_walk_distance > max_walk_distance_m:
                continue
            if estimated_walk_minutes > max_walk_minutes:
                continue

            stops.append(
                {
                    "id": place["id"],
                    "name": place["name"],
                    "distance_m": estimated_walk_distance,
                    "walk_minutes": estimated_walk_minutes,
                }
            )

        # Sjekk de nærmeste stoppene først, med en grense for antall API-kall.
        stops.sort(key=lambda stop: stop["distance_m"])
        stops = stops[:MAX_STOPS_TO_CHECK]

        if not stops:
            payload = {
                "address": address,
                "limits": {
                    "max_walk_distance_m": max_walk_distance_m,
                    "max_walk_minutes": max_walk_minutes,
                    "within_minutes": within_minutes,
                    "only_reachable": only_reachable,
                },
                "departures": [],
                "message": "Fant ingen stoppesteder innenfor ganggrensene.",
            }

            if "text/html" in request.headers.get("accept", ""):
                return render_results_page(payload)
            return payload

        now = datetime.now(timezone.utc)
        latest_departure = now + timedelta(minutes=within_minutes)
        query_range_seconds = (within_minutes + max_walk_minutes) * 60

        semaphore = asyncio.Semaphore(MAX_CONCURRENT_ENTUR_REQUESTS)

        async def fetch_stop_departures(stop: dict[str, Any]) -> list[dict[str, Any]]:
            async with semaphore:
                data = await entur_graphql(
                    client,
                    DEPARTURES_QUERY,
                    {
                        "id": stop["id"],
                        "range": query_range_seconds,
                        "count": 20,
                    },
                )

            stop_data = data.get("stopPlace")
            if not stop_data:
                return []

            results = []
            for call in stop_data.get("estimatedCalls", []):
                departure_text = (
                    call.get("expectedDepartureTime")
                    or call.get("aimedDepartureTime")
                )
                departure_dt = parse_datetime(departure_text)

                if not departure_dt or departure_dt > latest_departure:
                    continue

                walk_duration = timedelta(minutes=stop["walk_minutes"])
                leave_by = departure_dt - walk_duration
                can_catch = leave_by >= now

                if only_reachable and not can_catch:
                    continue

                journey = call.get("serviceJourney") or {}
                pattern = journey.get("journeyPattern") or {}
                line = pattern.get("line") or {}
                destination = call.get("destinationDisplay") or {}

                results.append(
                    {
                        "journey_id": journey.get("id"),
                        "stop_id": stop["id"],
                        "stop_name": stop_data.get("name") or stop["name"],
                        "line": line.get("publicCode"),
                        "line_name": line.get("name"),
                        "transport_mode": line.get("transportMode"),
                        "destination": destination.get("frontText"),
                        "departure_time": departure_dt.isoformat(),
                        "realtime": call.get("realtime"),
                        "estimated_walk_distance_m": round(stop["distance_m"]),
                        "estimated_walk_minutes": round(stop["walk_minutes"], 1),
                        "leave_by": leave_by.isoformat(),
                        "can_catch": can_catch,
                    }
                )


            return results

        departures_by_stop = await asyncio.gather(
            *(fetch_stop_departures(stop) for stop in stops)
        )

    departures = [
        departure
        for stop_departures in departures_by_stop
        for departure in stop_departures
    ]

    # Samme tur kan være listet ved flere stopp langs ruta.
    # Behold nærmeste stopp du rekker å gå til.
    unique_departures = {}

    for item in departures:
        journey_id = item.get("journey_id")

        # Bruk tur-ID når den finnes. Ellers bruk en reserve-nøkkel.
        key = journey_id or (
            item.get("line"),
            item.get("destination"),
            item.get("departure_time"),
            item.get("stop_id"),
        )

        previous = unique_departures.get(key)
        if (
            previous is None
            or item["estimated_walk_distance_m"]
            < previous["estimated_walk_distance_m"]
        ):
            unique_departures[key] = item

    departures = list(unique_departures.values())

    # ID-en trengs bare internt til deduplisering.
    for item in departures:
        item.pop("journey_id", None)

    # Tid først; ved lik tid prioriteres stoppet som er nærmest.
    departures.sort(
        key=lambda item: (
            item["departure_time"],
            item["estimated_walk_distance_m"],
        )
    )

    payload = {
        "address": address,
        "limits": {
            "max_walk_distance_m": max_walk_distance_m,
            "max_walk_minutes": max_walk_minutes,
            "within_minutes": within_minutes,
            "only_reachable": only_reachable,
        },
        "walking_estimate": (
            "Gangavstand er anslått fra luftlinje × 1,3; "
            "gangtid bruker 4,5 km/t. Dette er ikke en faktisk gangrute."
        ),
        "stops_checked": len(stops),
        "departures": departures,
    }

    if "text/html" in request.headers.get("accept", ""):
        return render_results_page(payload)

    return payload

# EOF
