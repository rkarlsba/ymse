#!/usr/bin/env python3

import asyncio
import math
import os
from datetime import datetime, timedelta, timezone
from html import escape as html_escape
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse

app = FastAPI(title="Nærliggende kollektivavganger")

ENTUR_URL = "https://api.entur.io/journey-planner/v3/graphql"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"

CLIENT_NAME = os.getenv("ET_CLIENT_NAME", "infoskjerm-entur")
USER_AGENT = os.getenv(
    "NOMINATIM_USER_AGENT",
    "infoskjerm-entur/1.0 (kontakt: roy@karlsbakk.net)",
)

_geocode_cache: dict[str, tuple[float, float]] = {}

# Grovt anslag: luftlinjeavstand × 1,3.
WALKING_DISTANCE_FACTOR = 1.3
WALKING_SPEED_METERS_PER_MINUTE = 75  # 4,5 km/t
MAX_STOPS_TO_CHECK = 25
MAX_CONCURRENT_ENTUR_REQUESTS = 6

# Destinasjoner vi regner som sentrum. Juster lista ved behov.
OSLO_CENTRE_DESTINATIONS = {
    "oslo s",
    "oslo sentralstasjon",
    "jernbanetorget",
    "nationaltheatret",
    "stortinget",
    "oslo bussterminal",
    "bussterminalen",
    "grønland",
    "brugata",
    "tollboden",
    "hausmanns gate",
}

TEXT = {
    "no": {
        "title": "Avganger i nærheten",
        "intro": "Velg adresse og hvor langt du vil gå til et stoppested.",
        "address": "Adresse",
        "max_distance": "Maks gangavstand (meter)",
        "max_walk_time": "Maks gåtid (minutter)",
        "within": "Se etter avganger de neste (minutter)",
        "direction": "Retning",
        "all_directions": "Alle retninger",
        "to_centre": "Til sentrum",
        "from_centre": "Fra sentrum",
        "colour_vision": "Fargevennlig visning",
        "colour_vision_no": "Nei, vis farger",
        "colour_vision_yes": "Ja, bruk symboler",
        "detail": "Visning",
        "summary": "Oppsummering",
        "detailed": "Detaljert",
        "submit": "Finn avganger",
        "estimate_note": (
            "Gangavstand og gåtid er anslag, ikke en beregnet gangrute."
        ),
        "no_stops": "Fant ingen stoppesteder innenfor ganggrensene.",
        "no_departures": "Ingen avganger funnet med disse valgene.",
        "change_search": "← Endre søk",
        "max_walk": "Maks gange",
        "searching": "Søker",
        "minutes_ahead": "min framover",
        "stop": "Stopp",
        "walk": "gange",
        "leave_by": "Gå hjemmefra senest",
        "realtime": "Sanntidsinformasjon",
        "no_realtime": "Ingen sanntidsinformasjon",
        "centre_note": (
            "Sentrum filtreres etter destinasjonsnavnet, med en liste over "
            "sentrale Oslo-stopp."
        ),
        "transport": {
            "tram": "trikk",
            "bus": "buss",
            "metro": "T-bane",
            "rail": "tog",
            "water": "båt",
            "coach": "langdistansebuss",
        },
    },
    "en": {
        "title": "Nearby departures",
        "intro": "Enter an address and how far you are willing to walk.",
        "address": "Address",
        "max_distance": "Maximum walking distance (metres)",
        "max_walk_time": "Maximum walking time (minutes)",
        "within": "Look for departures in the next (minutes)",
        "direction": "Direction",
        "all_directions": "All directions",
        "to_centre": "Towards the city centre",
        "from_centre": "Away from the city centre",
        "colour_vision": "Colour-friendly display",
        "colour_vision_no": "No, show colours",
        "colour_vision_yes": "Yes, use symbols",
        "detail": "Display",
        "summary": "Summary",
        "detailed": "Detailed",
        "submit": "Find departures",
        "estimate_note": (
            "Walking distance and time are estimates, not a routed walking journey."
        ),
        "no_stops": "No stops found within the walking limits.",
        "no_departures": "No departures found with these settings.",
        "change_search": "← Change search",
        "max_walk": "Maximum walk",
        "searching": "Looking ahead",
        "minutes_ahead": "minutes",
        "stop": "Stop",
        "walk": "walk",
        "leave_by": "Leave by",
        "realtime": "Real-time information",
        "no_realtime": "No real-time information",
        "centre_note": (
            "Centre direction is estimated from the destination name and a list "
            "of central Oslo stops."
        ),
        "transport": {
            "tram": "tram",
            "bus": "bus",
            "metro": "metro",
            "rail": "train",
            "water": "boat",
            "coach": "coach",
        },
    },
}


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


def normalise_language(lang: str | None) -> str:
    return "en" if (lang or "").lower().startswith("en") else "no"


def validate_options(direction: str, detail: str) -> None:
    if direction not in {"all", "to_centre", "from_centre"}:
        raise HTTPException(
            status_code=422,
            detail="direction must be all, to_centre or from_centre",
        )

    if detail not in {"summary", "detailed"}:
        raise HTTPException(
            status_code=422,
            detail="detail must be summary or detailed",
        )


async def geocode(
    client: httpx.AsyncClient,
    address: str,
) -> tuple[float, float]:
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
            detail={
                "message": "Entur svarte med en GraphQL-feil",
                "errors": result["errors"],
            },
        )

    return result["data"]


def haversine_meters(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
) -> float:
    """Luftlinjeavstand mellom to koordinater."""
    earth_radius = 6_371_000
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2) ** 2
        + math.cos(phi1)
        * math.cos(phi2)
        * math.sin(delta_lambda / 2) ** 2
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


def is_centre_destination(destination: str | None) -> bool:
    """Grovt anslag basert på destinasjonsnavn."""
    if not destination:
        return False

    normalised = " ".join(destination.casefold().split())

    return any(
        central_name in normalised
        for central_name in OSLO_CENTRE_DESTINATIONS
    )


def translated_mode(mode: str | None, lang: str) -> str | None:
    if not mode:
        return None

    return TEXT[lang]["transport"].get(mode.casefold(), mode)


def render_home(lang: str) -> HTMLResponse:
    t = TEXT[lang]

    html = f"""<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{t["title"]}</title>
  <style>
    body {{
      max-width: 42rem;
      margin: 3rem auto;
      padding: 0 1rem;
      color: #222;
      font: 1rem/1.5 system-ui, sans-serif;
    }}
    label {{ display: block; margin-top: 1rem; }}
    input, select, button {{
      box-sizing: border-box;
      width: 100%;
      padding: .65rem;
      margin-top: .25rem;
      font: inherit;
    }}
    button {{ margin-top: 1.5rem; cursor: pointer; }}
    small {{ color: #555; }}
  </style>
</head>
<body>
  <h1>{t["title"]}</h1>
  <p>{t["intro"]}</p>

  <form method="get" action="departures">
    <label>
      {t["address"]}
      <input
        type="text"
        name="address"
        value="Glads vei 64, Oslo, Norge"
        required
      >
    </label>

    <label>
      {t["max_distance"]}
      <input type="number" name="max_walk_distance_m"
             value="1200" min="100" max="5000" required>
    </label>

    <label>
      {t["max_walk_time"]}
      <input type="number" name="max_walk_minutes"
             value="20" min="1" max="90" required>
    </label>

    <label>
      {t["within"]}
      <input type="number" name="within_minutes"
             value="90" min="5" max="360" required>
    </label>

    <label>
      {t["direction"]}
      <select name="direction">
        <option value="all">{t["all_directions"]}</option>
        <option value="to_centre">{t["to_centre"]}</option>
        <option value="from_centre">{t["from_centre"]}</option>
      </select>
    </label>

    <label>
      {t["colour_vision"]}
      <select name="colour_vision">
        <option value="false">{t["colour_vision_no"]}</option>
        <option value="true">{t["colour_vision_yes"]}</option>
      </select>
    </label>

    <label>
      {t["detail"]}
      <select name="detail">
        <option value="summary">{t["summary"]}</option>
        <option value="detailed">{t["detailed"]}</option>
      </select>
    </label>

    <label>
      Language / Språk
      <select name="lang">
        <option value="no" {"selected" if lang == "no" else ""}>Norsk</option>
        <option value="en" {"selected" if lang == "en" else ""}>English</option>
      </select>
    </label>

    <label>
      Avganger du rekker å gå til / Only departures you can reach
      <select name="only_reachable">
        <option value="true" selected>Ja / Yes</option>
        <option value="false">Vis alle / Show all</option>
      </select>
    </label>

    <button type="submit">{t["submit"]}</button>
  </form>

  <p><small>{t["estimate_note"]}</small></p>

  <script>
    const languageSelect = document.querySelector('select[name="lang"]');
    languageSelect.addEventListener("change", () => {{
      window.location.href = "?lang=" + encodeURIComponent(languageSelect.value);
    }});
  </script>
</body>
</html>"""

    return HTMLResponse(content=html)


@app.get("/", response_class=HTMLResponse)
async def home(
    lang: str = Query("no"),
):
    return render_home(normalise_language(lang))


def render_results_page(payload: dict[str, Any]) -> HTMLResponse:
    lang = payload["lang"]
    t = TEXT[lang]
    detailed = payload["detail"] == "detailed"
    colour_vision = payload["colour_vision"]

    rows = []

    for item in payload.get("departures", []):
        departure = parse_datetime(item.get("departure_time"))
        leave_by = parse_datetime(item.get("leave_by"))

        departure_text = (
            departure.astimezone().strftime("%H:%M") if departure else "—"
        )
        leave_by_text = (
            leave_by.astimezone().strftime("%H:%M") if leave_by else "—"
        )

        line = item.get("line") or item.get("line_name") or "?"
        destination = item.get("destination") or "—"
        mode = item.get("transport_mode") or ""

        if item.get("realtime"):
            icon = "🙂" if colour_vision else "🟢"
            status_text = t["realtime"]
            status_class = "realtime"
        else:
            icon = "😐" if colour_vision else "🟡"
            status_text = t["no_realtime"]
            status_class = "no-realtime"

        detail_html = ""
        if detailed:
            stop_name = html_escape(str(item.get("stop_name") or ""))
            distance = html_escape(str(item.get("estimated_walk_distance_m", "")))
            walk_minutes = html_escape(
                str(item.get("estimated_walk_minutes", ""))
            )

            detail_html = f"""
              <div class="meta">
                {html_escape(t["stop"])}: {stop_name}
                · ca. {distance} m, {walk_minutes} min {html_escape(t["walk"])}
              </div>
              <div class="meta">
                {html_escape(t["leave_by"])} {html_escape(leave_by_text)}
              </div>
            """

        rows.append(
            f"""
            <article class="departure">
              <div class="time">{html_escape(departure_text)}</div>
              <div class="details">
                <div class="route">
                  <span class="line">{html_escape(str(line))}</span>
                  <strong>{html_escape(str(destination))}</strong>
                </div>
                <div class="meta">{html_escape(mode)}</div>
                {detail_html}
                <div class="status {status_class}"
                     aria-label="{html_escape(status_text)}"
                     title="{html_escape(status_text)}">
                  <span aria-hidden="true">{icon}</span>
                  <span>{html_escape(status_text)}</span>
                </div>
              </div>
            </article>
            """
        )

    if rows:
        results_html = "\n".join(rows)
    else:
        results_html = (
            f'<p class="empty">{html_escape(t["no_departures"])}</p>'
        )

    address = html_escape(str(payload.get("address", "")))
    limits = payload.get("limits", {})
    direction_label = {
        "all": t["all_directions"],
        "to_centre": t["to_centre"],
        "from_centre": t["from_centre"],
    }[payload["direction"]]

    if lang == "no":
        summary = (
            f'{t["max_walk"]}: {limits["max_walk_distance_m"]} m / '
            f'{limits["max_walk_minutes"]} min. '
            f'{t["searching"]} {limits["within_minutes"]} '
            f'{t["minutes_ahead"]}. {direction_label}.'
        )
    else:
        summary = (
            f'{t["max_walk"]}: {limits["max_walk_distance_m"]} m / '
            f'{limits["max_walk_minutes"]} min. '
            f'{t["searching"]} {limits["within_minutes"]} '
            f'{t["minutes_ahead"]}. {direction_label}.'
        )

    html = f"""<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{t["title"]} — {address}</title>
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
    .status {{ margin-top: .35rem; font-size: .9rem; }}
    .realtime {{ color: #147d32; }}
    .no-realtime {{ color: #805b00; }}
    .empty {{ padding: 1rem; background: #f2f2f2; }}
    a {{ color: #174ea6; }}
  </style>
</head>
<body>
  <h1>{t["title"]} — {address}</h1>
  <p class="summary">{html_escape(summary)}</p>
  <p><a href="./?lang={lang}">{t["change_search"]}</a></p>
  {results_html}
  <p class="note">{html_escape(t["estimate_note"])}</p>
  <p class="note">{html_escape(t["centre_note"])}</p>
</body>
</html>"""

    return HTMLResponse(content=html)


@app.get("/departures")
async def nearby_departures(
    request: Request,
    address: str = Query(
        "Glads vei 64, Oslo, Norge",
        min_length=3,
        max_length=250,
    ),
    max_walk_distance_m: int = Query(1200, ge=100, le=5000),
    max_walk_minutes: int = Query(20, ge=1, le=90),
    within_minutes: int = Query(90, ge=5, le=360),
    only_reachable: bool = Query(True),
    direction: str = Query("all"),
    colour_vision: bool = Query(False),
    detail: str = Query("summary"),
    lang: str = Query("no"),
):
    validate_options(direction, detail)
    lang = normalise_language(lang)
    t = TEXT[lang]

    timeout = httpx.Timeout(20.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        lat, lon = await geocode(client, address)

        stops_data = await entur_graphql(
            client,
            NEARBY_STOPS_QUERY,
            {
                "lat": lat,
                "lon": lon,
                "distance": float(max_walk_distance_m),
            },
        )

        edges = stops_data.get("nearest", {}).get("edges", [])
        stops = []

        for edge in edges:
            node = edge.get("node", {})
            place = node.get("place")

            if (
                not place
                or place.get("latitude") is None
                or place.get("longitude") is None
            ):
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

        stops.sort(key=lambda stop: stop["distance_m"])
        stops = stops[:MAX_STOPS_TO_CHECK]

        if not stops:
            payload = {
                "address": address,
                "lang": lang,
                "direction": direction,
                "detail": detail,
                "colour_vision": colour_vision,
                "limits": {
                    "max_walk_distance_m": max_walk_distance_m,
                    "max_walk_minutes": max_walk_minutes,
                    "within_minutes": within_minutes,
                },
                "departures": [],
                "message": t["no_stops"],
            }

            if "text/html" in request.headers.get("accept", ""):
                return render_results_page(payload)
            return payload

        now = datetime.now(timezone.utc)
        latest_departure = now + timedelta(minutes=within_minutes)
        query_range_seconds = (within_minutes + max_walk_minutes) * 60
        semaphore = asyncio.Semaphore(MAX_CONCURRENT_ENTUR_REQUESTS)

        async def fetch_stop_departures(
            stop: dict[str, Any],
        ) -> list[dict[str, Any]]:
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
                destination_name = destination.get("frontText")

                goes_to_centre = is_centre_destination(destination_name)

                if direction == "to_centre" and not goes_to_centre:
                    continue
                if direction == "from_centre" and goes_to_centre:
                    continue

                results.append(
                    {
                        "journey_id": journey.get("id"),
                        "stop_id": stop["id"],
                        "stop_name": stop_data.get("name") or stop["name"],
                        "line": line.get("publicCode"),
                        "line_name": line.get("name"),
                        "transport_mode": translated_mode(
                            line.get("transportMode"),
                            lang,
                        ),
                        "destination": destination_name,
                        "departure_time": departure_dt.isoformat(),
                        "realtime": bool(call.get("realtime")),
                        "estimated_walk_distance_m": round(stop["distance_m"]),
                        "estimated_walk_minutes": round(
                            stop["walk_minutes"],
                            1,
                        ),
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

    # Samme serviceJourney kan vises ved flere stopp langs ruta.
    # Behold den versjonen med nærmeste stopp til adressen.
    unique_departures: dict[Any, dict[str, Any]] = {}

    for item in departures:
        journey_id = item.get("journey_id")

        if journey_id:
            key = journey_id
        else:
            key = (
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

    for item in departures:
        item.pop("journey_id", None)

    departures.sort(
        key=lambda item: (
            item["departure_time"],
            item["estimated_walk_distance_m"],
        )
    )

    payload = {
        "address": address,
        "lang": lang,
        "direction": direction,
        "detail": detail,
        "colour_vision": colour_vision,
        "limits": {
            "max_walk_distance_m": max_walk_distance_m,
            "max_walk_minutes": max_walk_minutes,
            "within_minutes": within_minutes,
            "only_reachable": only_reachable,
        },
        "walking_estimate": t["estimate_note"],
        "stops_checked": len(stops),
        "departures": departures,
    }

    if "text/html" in request.headers.get("accept", ""):
        return render_results_page(payload)

    return payload

# EOF
