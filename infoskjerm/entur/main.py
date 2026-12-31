#!/usr/bin/env python3
# vim:ts=4:sw=4:sts=4:et:ai:si:fdm=marker

# Sjekke trikketider og sånt

#!/usr/bin/env python3

import asyncio
import math
import os
from datetime import datetime, timedelta, timezone
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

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

OSLO_TZ = ZoneInfo("Europe/Oslo")

# En enkel cache unngår å slå opp den samme adressen flere ganger
# mens appen kjører.
_geocode_cache: dict[str, list[dict[str, Any]]] = {}

# Gangavstand og gåtid er grove anslag fra luftlinjeavstand.
WALKING_DISTANCE_FACTOR = 1.3
WALKING_SPEED_METERS_PER_MINUTE = 75  # 4,5 km/t
MAX_STOPS_TO_CHECK = 25
MAX_CONCURRENT_ENTUR_REQUESTS = 6

# Grov liste over sentrale stopp i Oslo. Retningsfilteret baserer seg
# på destinasjonsteksten fra Entur og er derfor et anslag.
CENTRE_DESTINATIONS = {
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
        "intro": "Skriv inn adresse og by, og velg hvor langt du vil gå.",
        "address": "Adresse",
        "city": "By",
        "country_note": "Land er fast satt til Norge.",
        "max_distance": "Maks gangavstand (meter)",
        "max_walk_time": "Maks gåtid (minutter)",
        "within": "Se etter avganger de neste (minutter)",
        "direction": "Retning",
        "all_directions": "Alle retninger",
        "to_centre": "Mot sentrum",
        "from_centre": "Fra sentrum",
        "colour_vision": "Visning for nedsatt fargesyn",
        "normal_colours": "Fargemerker",
        "symbols": "Symboler",
        "detail": "Detaljnivå",
        "summary": "Oppsummering",
        "detailed": "Detaljert",
        "only_reachable": "Vis bare avganger jeg rekker",
        "yes": "Ja",
        "no": "Nei",
        "submit": "Finn avganger",
        "choose_place": "Velg riktig sted",
        "choose": "Bruk dette stedet",
        "no_places": "Fant ingen treff for adressen.",
        "no_stops": "Fant ingen stoppesteder innenfor ganggrensene.",
        "no_departures": "Ingen avganger funnet med disse valgene.",
        "change_search": "← Endre søk",
        "stop": "Stopp",
        "platform": "Plattform",
        "leave_by": "Gå hjemmefra senest",
        "walking_estimate": (
            "Gangavstand og gåtid er grove anslag, ikke en beregnet gangrute."
        ),
        "centre_note": (
            "Retning mot/fra sentrum er anslått ut fra destinasjonsnavnet."
        ),
        "transport": {
            "tram": "Trikk",
            "bus": "Buss",
            "metro": "T-bane",
            "rail": "Tog",
            "water": "Båt",
            "coach": "Buss",
        },
        "to": "til",
    },
    "en": {
        "title": "Nearby departures",
        "intro": "Enter an address and city, then choose how far you are willing to walk.",
        "address": "Address",
        "city": "City",
        "country_note": "Country is fixed to Norway.",
        "max_distance": "Maximum walking distance (metres)",
        "max_walk_time": "Maximum walking time (minutes)",
        "within": "Look for departures in the next (minutes)",
        "direction": "Direction",
        "all_directions": "All directions",
        "to_centre": "Towards the city centre",
        "from_centre": "Away from the city centre",
        "colour_vision": "Display for colour-vision accessibility",
        "normal_colours": "Colour markers",
        "symbols": "Symbols",
        "detail": "Level of detail",
        "summary": "Summary",
        "detailed": "Detailed",
        "only_reachable": "Only show departures I can reach",
        "yes": "Yes",
        "no": "No",
        "submit": "Find departures",
        "choose_place": "Choose the matching place",
        "choose": "Use this place",
        "no_places": "No matching places found.",
        "no_stops": "No stops found within the walking limits.",
        "no_departures": "No departures found with these settings.",
        "change_search": "← Change search",
        "stop": "Stop",
        "platform": "Platform",
        "leave_by": "Leave by",
        "walking_estimate": (
            "Walking distance and time are rough estimates, not a routed journey."
        ),
        "centre_note": (
            "Direction towards/away from the centre is estimated from the destination name."
        ),
        "transport": {
            "tram": "Tram",
            "bus": "Bus",
            "metro": "Metro",
            "rail": "Train",
            "water": "Boat",
            "coach": "Coach",
        },
        "to": "to",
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
      quay {
        name
        publicCode
      }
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
    """Tillat norsk og engelsk; norsk er standard."""
    return "en" if (lang or "").lower().startswith("en") else "no"


def validate_options(direction: str, detail: str) -> None:
    if direction not in {"all", "to_centre", "from_centre"}:
        raise HTTPException(
            status_code=422,
            detail="direction må være all, to_centre eller from_centre",
        )

    if detail not in {"summary", "detailed"}:
        raise HTTPException(
            status_code=422,
            detail="detail må være summary eller detailed",
        )


def search_key(address: str, city: str) -> str:
    return f"{address.strip().casefold()}|{city.strip().casefold()}"


async def geocode_candidates(
    client: httpx.AsyncClient,
    address: str,
    city: str,
) -> list[dict[str, Any]]:
    """Slå opp adresse + by. Oppslaget er alltid begrenset til Norge."""
    key = search_key(address, city)
    if key in _geocode_cache:
        return _geocode_cache[key]

    query = ", ".join(part.strip() for part in (address, city) if part.strip())

    try:
        response = await client.get(
            NOMINATIM_URL,
            params={
                "q": query,
                "format": "jsonv2",
                "limit": 5,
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

    candidates = [
        {
            "latitude": float(result["lat"]),
            "longitude": float(result["lon"]),
            "label": result.get("display_name") or query,
        }
        for result in results
    ]

    _geocode_cache[key] = candidates
    return candidates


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


def format_local_time(value: datetime | None) -> str:
    if value is None:
        return "—"
    return value.astimezone(OSLO_TZ).strftime("%H:%M")


def is_centre_destination(destination: str | None) -> bool:
    """Heuristikk for sentrumsretning basert på destinasjonsteksten."""
    if not destination:
        return False

    normalised = " ".join(destination.casefold().split())
    return any(name in normalised for name in CENTRE_DESTINATIONS)


def translated_mode(mode: str | None, lang: str) -> str:
    if not mode:
        return ""

    # Entur kan returnere enum-verdier som TRAM eller tram.
    normalised = mode.casefold()
    return TEXT[lang]["transport"].get(normalised, mode.capitalize())


def route_description(item: dict[str, Any], lang: str) -> str:
    mode = item.get("transport_mode") or ""
    line = item.get("line") or item.get("line_name") or ""
    destination = item.get("destination") or "—"
    to_word = TEXT[lang]["to"]

    parts = [part for part in (mode, line) if part]
    prefix = " ".join(parts)

    if prefix:
        return f"{prefix} {to_word} {destination}"
    return destination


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
      margin: 2rem auto;
      padding: 0 1rem;
      color: #202124;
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

  <form method="get" action="places">
    <label>
      {t["address"]}
      <input type="text" name="address" value="Glads vei 64" required>
    </label>

    <label>
      {t["city"]}
      <input type="text" name="city" value="Oslo" required>
    </label>
    <small>{t["country_note"]}</small>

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
        <option value="false">{t["normal_colours"]}</option>
        <option value="true">{t["symbols"]}</option>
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
      {t["only_reachable"]}
      <select name="only_reachable">
        <option value="true">{t["yes"]}</option>
        <option value="false">{t["no"]}</option>
      </select>
    </label>

    <button type="submit">{t["submit"]}</button>
  </form>

  <p><small>{t["walking_estimate"]}</small></p>
</body>
</html>"""

    return HTMLResponse(content=html)


def render_place_picker(
    candidates: list[dict[str, Any]],
    params: dict[str, Any],
    lang: str,
) -> HTMLResponse:
    """Vis treffene som egne skjemaer, og behold søkevalgene i URL-en."""
    t = TEXT[lang]
    forms = []

    for candidate in candidates:
        latitude = candidate["latitude"]
        longitude = candidate["longitude"]
        label = candidate["label"]

        hidden_fields = []
        for name, value in params.items():
            hidden_fields.append(
                f'<input type="hidden" name="{escape(name, quote=True)}" '
                f'value="{escape(str(value), quote=True)}">'
            )

        hidden_fields.append(
            '<input type="hidden" name="location" '
            f'value="{latitude},{longitude}">'
        )
        hidden_fields.append(
            '<input type="hidden" name="place_label" '
            f'value="{escape(label, quote=True)}">'
        )

        forms.append(
            f"""
            <form method="get" action="departures" class="place">
              {"".join(hidden_fields)}
              <div>{escape(label)}</div>
              <button type="submit">{t["choose"]}</button>
            </form>
            """
        )

    html = f"""<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{t["choose_place"]}</title>
  <style>
    body {{
      max-width: 48rem;
      margin: 2rem auto;
      padding: 0 1rem;
      color: #202124;
      font: 1rem/1.5 system-ui, sans-serif;
    }}
    .place {{ padding: 1rem 0; border-bottom: 1px solid #ddd; }}
    button {{ margin-top: .5rem; padding: .6rem 1rem; font: inherit; }}
  </style>
</head>
<body>
  <h1>{t["choose_place"]}</h1>
  {"".join(forms)}
  <p><a href="./">{t["change_search"]}</a></p>
</body>
</html>"""

    return HTMLResponse(content=html)


def render_results_page(payload: dict[str, Any]) -> HTMLResponse:
    lang = payload["lang"]
    t = TEXT[lang]
    detailed = payload["detail"] == "detailed"
    colour_vision = payload["colour_vision"]
    rows = []

    for item in payload.get("departures", []):
        departure = parse_datetime(item.get("departure_time"))
        leave_by = parse_datetime(item.get("leave_by"))

        departure_text = format_local_time(departure)
        leave_by_text = format_local_time(leave_by)
        stop_name = item.get("stop_name") or "—"
        platform = item.get("platform")

        if platform:
            platform_text = f" · {t['platform']} {platform}"
        else:
            platform_text = ""

        route_text = route_description(item, lang)

        if item.get("realtime"):
            status_class = "realtime"
            icon = "🙂" if colour_vision else ""
            status_label = "Sanntid" if lang == "no" else "Real time"
        else:
            status_class = "no-realtime"
            icon = "😐" if colour_vision else ""
            status_label = (
                "Ikke sanntid" if lang == "no" else "Not real time"
            )

        detail_html = ""
        if detailed:
            distance = item.get("estimated_walk_distance_m", "—")
            walk_minutes = item.get("estimated_walk_minutes", "—")
            detail_html = f"""
              <div class="meta">
                {escape(str(distance))} m · {escape(str(walk_minutes))}
                min {("gange" if lang == "no" else "walk")}
              </div>
              <div class="meta">
                {t["leave_by"]} {escape(leave_by_text)}
              </div>
            """

        rows.append(
            f"""
            <article class="departure {status_class}">
              <div class="time">{escape(departure_text)}</div>
              <div class="details">
                <div class="route">
                  <strong>{escape(route_text)}</strong>
                </div>
                <div class="meta">
                  {escape(str(stop_name))}{escape(platform_text)}
                </div>
                {detail_html}
              </div>
              <span class="status-icon"
                    role="img"
                    aria-label="{escape(status_label, quote=True)}"
                    title="{escape(status_label, quote=True)}">{icon}</span>
            </article>
            """
        )

    if rows:
        results_html = "\n".join(rows)
    else:
        message = payload.get("message") or t["no_departures"]
        results_html = f'<p class="empty">{escape(str(message))}</p>'

    address_label = payload.get("place_label") or (
        f'{payload.get("address", "")}, {payload.get("city", "")}'
    )
    address_label = escape(str(address_label))

    limits = payload["limits"]
    direction_label = {
        "all": t["all_directions"],
        "to_centre": t["to_centre"],
        "from_centre": t["from_centre"],
    }[payload["direction"]]

    if lang == "no":
        summary = (
            f'{direction_label} · maks gange '
            f'{limits["max_walk_distance_m"]} m / '
            f'{limits["max_walk_minutes"]} min · '
            f'{limits["within_minutes"]} min framover'
        )
    else:
        summary = (
            f'{direction_label} · max walk '
            f'{limits["max_walk_distance_m"]} m / '
            f'{limits["max_walk_minutes"]} min · '
            f'next {limits["within_minutes"]} min'
        )

    html = f"""<!doctype html>
<html lang="{lang}">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{t["title"]} — {address_label}</title>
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
      align-items: center;
      gap: 1rem;
      padding: 1rem;
      margin: .7rem 0;
      border-left: 8px solid #b38600;
      border-bottom: 1px solid #ddd;
      background: #fff9e6;
    }}
    .departure.realtime {{
      border-left-color: #16833b;
      background: #eff9f1;
    }}
    .departure.no-realtime {{
      border-left-color: #b38600;
      background: #fff9e6;
    }}
    .time {{
      min-width: 4.3rem;
      font-size: 1.5rem;
      font-weight: 700;
    }}
    .details {{ min-width: 0; }}
    .route {{ font-size: 1.05rem; }}
    .meta {{ margin-top: .2rem; font-size: .92rem; }}
    .status-icon {{ margin-left: auto; font-size: 1.4rem; }}
    .empty {{ padding: 1rem; background: #f2f2f2; }}
    a {{ color: #174ea6; }}
    @media (prefers-reduced-motion: no-preference) {{
      .departure {{ transition: background-color .15s ease; }}
    }}
  </style>
</head>
<body>
  <h1>{t["title"]} — {address_label}</h1>
  <p class="summary">{escape(summary)}</p>
  <p><a href="./?lang={lang}">{t["change_search"]}</a></p>
  {results_html}
  <p class="note">{t["walking_estimate"]}</p>
  <p class="note">{t["centre_note"]}</p>
</body>
</html>"""

    return HTMLResponse(content=html)


@app.get("/", response_class=HTMLResponse)
async def home(lang: str = Query("no")):
    return render_home(normalise_language(lang))


@app.get("/places", response_class=HTMLResponse)
async def choose_place(
    address: str = Query(..., min_length=1, max_length=200),
    city: str = Query(..., min_length=1, max_length=100),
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

    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
        candidates = await geocode_candidates(client, address, city)

    if not candidates:
        t = TEXT[lang]
        return HTMLResponse(
            f"<h1>{escape(t['no_places'])}</h1>",
            status_code=404,
        )

    params = {
        "address": address,
        "city": city,
        "max_walk_distance_m": max_walk_distance_m,
        "max_walk_minutes": max_walk_minutes,
        "within_minutes": within_minutes,
        "only_reachable": str(only_reachable).lower(),
        "direction": direction,
        "colour_vision": str(colour_vision).lower(),
        "detail": detail,
        "lang": lang,
    }
    return render_place_picker(candidates, params, lang)


@app.get("/departures")
async def nearby_departures(
    request: Request,
    address: str = Query("Glads vei 64", min_length=1, max_length=200),
    city: str = Query("Oslo", min_length=1, max_length=100),
    location: str | None = Query(None),
    place_label: str | None = Query(None),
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

    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
        if location:
            try:
                latitude_text, longitude_text = location.split(",", 1)
                latitude = float(latitude_text)
                longitude = float(longitude_text)
                if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                    raise ValueError("Koordinatene er utenfor gyldig område.")
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail="location må være latitude,longitude",
                ) from exc
        else:
            candidates = await geocode_candidates(client, address, city)
            if not candidates:
                raise HTTPException(status_code=404, detail=t["no_places"])
            latitude = candidates[0]["latitude"]
            longitude = candidates[0]["longitude"]
            place_label = place_label or candidates[0]["label"]

        stops_data = await entur_graphql(
            client,
            NEARBY_STOPS_QUERY,
            {
                "lat": latitude,
                "lon": longitude,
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
                latitude,
                longitude,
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

        display_label = place_label or f"{address}, {city}"

        if not stops:
            payload = {
                "address": address,
                "city": city,
                "place_label": display_label,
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

                if departure_dt is None or departure_dt > latest_departure:
                    continue

                leave_by = departure_dt - timedelta(minutes=stop["walk_minutes"])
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

                quay = call.get("quay") or {}
                platform = quay.get("publicCode") or quay.get("name")

                results.append(
                    {
                        "journey_id": journey.get("id"),
                        "stop_id": stop["id"],
                        "stop_name": stop_data.get("name") or stop["name"],
                        "platform": platform,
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

    # En tur kan være listet ved flere stoppesteder langs ruta.
    # Vis bare varianten fra stoppet som er nærmest adressen.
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
        "city": city,
        "place_label": display_label,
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
        "walking_estimate": t["walking_estimate"],
        "stops_checked": len(stops),
        "departures": departures,
    }

    if "text/html" in request.headers.get("accept", ""):
        return render_results_page(payload)

    # API-svaret inneholder både råfeltene og en ferdig oversatt rutetekst.
    for item in departures:
        item["route_display"] = route_description(item, lang)

    return payload

# EOF
