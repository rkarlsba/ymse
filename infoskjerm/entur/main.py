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
GEOCODER_URL = "https://api.entur.io/geocoder/v1/autocomplete"

CLIENT_NAME = os.getenv("ET_CLIENT_NAME", "infoskjerm-entur")
OSLO_TZ = ZoneInfo("Europe/Oslo")

WALKING_DISTANCE_FACTOR = 1.3
WALKING_SPEED_METERS_PER_MINUTE = 75  # Omtrent 4,5 km/t
MAX_STOPS_TO_CHECK = 25
MAX_CONCURRENT_ENTUR_REQUESTS = 6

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
        "intro": "Skriv inn adresse og by. Treff vises mens du skriver.",
        "address": "Adresse",
        "city": "By",
        "country_note": "Land er fast satt til Norge.",
        "suggestions": "Velg riktig adresse:",
        "selected": "Valgt",
        "no_matches": "Fant ingen treff. Prøv å skrive mer av adressen.",
        "max_distance": "Maks gangavstand (meter)",
        "max_walk_time": "Maks gåtid (minutter)",
        "within": "Se etter avganger de neste (minutter)",
        "direction": "Retning",
        "all_directions": "Alle retninger",
        "to_centre": "Mot sentrum",
        "from_centre": "Fra sentrum",
        "colour_vision": "Visning for nedsatt fargesyn",
        "normal_colours": "Fargemerker",
        "symbols": "Smil og uttrykksikoner",
        "detail": "Detaljnivå",
        "summary": "Oppsummering",
        "detailed": "Detaljert",
        "only_reachable": "Vis bare avganger jeg rekker",
        "yes": "Ja",
        "no": "Nei",
        "submit": "Finn avganger",
        "choose_address": "Velg en adresse fra treffene først.",
        "no_places": "Fant ingen treff for adressen.",
        "no_stops": "Fant ingen stoppesteder innenfor ganggrensene.",
        "no_departures": "Ingen avganger funnet med disse valgene.",
        "change_search": "← Endre søk",
        "platform": "Plattform",
        "leave_by": "Gå hjemmefra senest",
        "walk": "gange",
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
        "status_realtime": "Sanntidsdata",
        "status_no_realtime": "Ingen sanntidsdata",
    },
    "en": {
        "title": "Nearby departures",
        "intro": "Enter an address and city. Suggestions appear as you type.",
        "address": "Address",
        "city": "City",
        "country_note": "Country is fixed to Norway.",
        "suggestions": "Choose the matching address:",
        "selected": "Selected",
        "no_matches": "No matches found. Try entering more of the address.",
        "max_distance": "Maximum walking distance (metres)",
        "max_walk_time": "Maximum walking time (minutes)",
        "within": "Look for departures in the next (minutes)",
        "direction": "Direction",
        "all_directions": "All directions",
        "to_centre": "Towards the city centre",
        "from_centre": "Away from the city centre",
        "colour_vision": "Display for colour-vision accessibility",
        "normal_colours": "Colour markers",
        "symbols": "Smiley and neutral-face symbols",
        "detail": "Level of detail",
        "summary": "Summary",
        "detailed": "Detailed",
        "only_reachable": "Only show departures I can reach",
        "yes": "Yes",
        "no": "No",
        "submit": "Find departures",
        "choose_address": "Choose an address from the suggestions first.",
        "no_places": "No matching addresses found.",
        "no_stops": "No stops found within the walking limits.",
        "no_departures": "No departures found with these settings.",
        "change_search": "← Change search",
        "platform": "Platform",
        "leave_by": "Leave by",
        "walk": "walk",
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
        "status_realtime": "Real-time data",
        "status_no_realtime": "No real-time data",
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
    return "en" if (lang or "").lower().startswith("en") else "no"


def validate_options(direction: str, detail: str) -> None:
    if direction not in {"all", "to_centre", "from_centre"}:
        raise HTTPException(status_code=422, detail="Invalid direction")

    if detail not in {"summary", "detailed"}:
        raise HTTPException(status_code=422, detail="Invalid detail option")


async def geocode_candidates(
    client: httpx.AsyncClient,
    address: str,
    city: str,
) -> list[dict[str, Any]]:
    """Finn adresseforslag i Norge via Enturs geokoder."""
    text = ", ".join(part.strip() for part in (address, city) if part.strip())

    try:
        response = await client.get(
            GEOCODER_URL,
            params={
                "text": text,
                "boundary.country": "NOR",
                "size": 5,
            },
            headers={"ET-Client-Name": CLIENT_NAME},
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Kunne ikke slå opp adressen: {exc}",
        ) from exc

    candidates = []

    for feature in data.get("features", []):
        properties = feature.get("properties") or {}
        geometry = feature.get("geometry") or {}
        coordinates = geometry.get("coordinates") or []

        if len(coordinates) < 2:
            continue

        # GeoJSON bruker rekkefølgen longitude, latitude.
        longitude, latitude = coordinates[0], coordinates[1]

        try:
            latitude = float(latitude)
            longitude = float(longitude)
        except (TypeError, ValueError):
            continue

        label = (
            properties.get("label")
            or properties.get("name")
            or text
        )

        candidates.append(
            {
                "latitude": latitude,
                "longitude": longitude,
                "label": str(label),
            }
        )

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
    if not destination:
        return False

    normalised = " ".join(destination.casefold().split())
    return any(name in normalised for name in CENTRE_DESTINATIONS)


def translated_mode(mode: str | None, lang: str) -> str:
    if not mode:
        return ""

    return TEXT[lang]["transport"].get(mode.casefold(), mode.capitalize())


def route_description(item: dict[str, Any], lang: str) -> str:
    mode = item.get("transport_mode") or ""
    line = item.get("line") or item.get("line_name") or ""
    destination = item.get("destination") or "—"
    to_word = TEXT[lang]["to"]

    prefix = " ".join(part for part in (mode, line) if part)
    return f"{prefix} {to_word} {destination}" if prefix else destination


def render_home(lang: str) -> HTMLResponse:
    t = TEXT[lang]
    html = """<!doctype html>
<html lang="__LANG__">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>__TITLE__</title>
  <style>
    body {
      max-width: 42rem;
      margin: 2rem auto;
      padding: 0 1rem;
      color: #202124;
      font: 1rem/1.5 system-ui, sans-serif;
    }
    label { display: block; margin-top: 1rem; }
    input, select, button {
      box-sizing: border-box;
      width: 100%;
      padding: .65rem;
      margin-top: .25rem;
      font: inherit;
    }
    button { cursor: pointer; }
    small, .hint { color: #555; }
    #suggestions {
      margin: .35rem 0 0;
      padding: 0;
      list-style: none;
      border: 1px solid #bbb;
      border-radius: .3rem;
      overflow: hidden;
    }
    #suggestions:empty { display: none; }
    #suggestions button {
      display: block;
      width: 100%;
      border: 0;
      border-bottom: 1px solid #ddd;
      padding: .7rem;
      text-align: left;
      background: white;
    }
    #suggestions button:hover,
    #suggestions button:focus { background: #eef4ff; }
    #place-status { min-height: 1.5em; }
    .submit { margin-top: 1.5rem; }
  </style>
</head>
<body>
  <h1>__TITLE__</h1>
  <p>__INTRO__</p>

  <form method="get" action="departures" id="search-form">
    <label>
      __ADDRESS__
      <input id="address" type="text" name="address"
             value="Glads vei 64" autocomplete="street-address" required>
    </label>

    <label>
      __CITY__
      <input id="city" type="text" name="city"
             value="Oslo" autocomplete="address-level2" required>
    </label>
    <small>__COUNTRY_NOTE__</small>

    <div id="place-status" class="hint" aria-live="polite"></div>
    <ul id="suggestions" aria-label="__SUGGESTIONS__"></ul>

    <input type="hidden" name="location" id="location">
    <input type="hidden" name="place_label" id="place_label">

    <label>
      __MAX_DISTANCE__
      <input type="number" name="max_walk_distance_m"
             value="1200" min="100" max="5000" required>
    </label>

    <label>
      __MAX_WALK_TIME__
      <input type="number" name="max_walk_minutes"
             value="20" min="1" max="90" required>
    </label>

    <label>
      __WITHIN__
      <input type="number" name="within_minutes"
             value="90" min="5" max="360" required>
    </label>

    <label>
      __DIRECTION__
      <select name="direction">
        <option value="all">__ALL_DIRECTIONS__</option>
        <option value="to_centre">__TO_CENTRE__</option>
        <option value="from_centre">__FROM_CENTRE__</option>
      </select>
    </label>

    <label>
      __COLOUR_VISION__
      <select name="colour_vision">
        <option value="false">__NORMAL_COLOURS__</option>
        <option value="true">__SYMBOLS__</option>
      </select>
    </label>

    <label>
      __DETAIL__
      <select name="detail">
        <option value="summary">__SUMMARY__</option>
        <option value="detailed">__DETAILED__</option>
      </select>
    </label>

    <label>
      Language / Språk
      <select name="lang" id="lang">
        <option value="no" __NO_SELECTED__>Norsk</option>
        <option value="en" __EN_SELECTED__>English</option>
      </select>
    </label>

    <label>
      __ONLY_REACHABLE__
      <select name="only_reachable">
        <option value="true">__YES__</option>
        <option value="false">__NO__</option>
      </select>
    </label>

    <button class="submit" type="submit">__SUBMIT__</button>
  </form>

  <p><small>__WALKING_ESTIMATE__</small></p>

  <script>
    const form = document.getElementById("search-form");
    const addressInput = document.getElementById("address");
    const cityInput = document.getElementById("city");
    const locationInput = document.getElementById("location");
    const labelInput = document.getElementById("place_label");
    const suggestions = document.getElementById("suggestions");
    const status = document.getElementById("place-status");

    const messages = {
      selected: "__SELECTED__",
      noMatches: "__NO_MATCHES__",
      chooseAddress: "__CHOOSE_ADDRESS__"
    };

    let timer = null;
    let controller = null;
    let requestNumber = 0;

    function clearSelection() {
      locationInput.value = "";
      labelInput.value = "";
    }

    function choosePlace(place) {
      locationInput.value = place.latitude + "," + place.longitude;
      labelInput.value = place.label;
      status.textContent = messages.selected + ": " + place.label;
      suggestions.replaceChildren();
    }

    function showSuggestions(places) {
      suggestions.replaceChildren();

      if (places.length === 1) {
        choosePlace(places[0]);
        return;
      }

      if (places.length === 0) {
        status.textContent = messages.noMatches;
        return;
      }

      status.textContent = "__SUGGESTIONS__";

      for (const place of places) {
        const li = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = place.label;
        button.addEventListener("click", () => choosePlace(place));
        li.appendChild(button);
        suggestions.appendChild(li);
      }
    }

    async function lookupPlaces() {
      const address = addressInput.value.trim();
      const city = cityInput.value.trim();

      clearSelection();
      suggestions.replaceChildren();

      if (address.length + city.length < 4) {
        status.textContent = "";
        return;
      }

      if (controller) controller.abort();
      controller = new AbortController();
      const thisRequest = ++requestNumber;

      const url = new URL("places", window.location.href);
      url.searchParams.set("address", address);
      url.searchParams.set("city", city);

      status.textContent = "…";

      try {
        const response = await fetch(url, { signal: controller.signal });
        if (!response.ok) throw new Error("Place lookup failed");

        const data = await response.json();
        if (thisRequest !== requestNumber) return;
        showSuggestions(data.places || []);
      } catch (error) {
        if (error.name !== "AbortError") {
          status.textContent = messages.noMatches;
        }
      }
    }

    function scheduleLookup() {
      clearSelection();
      clearTimeout(timer);
      timer = setTimeout(lookupPlaces, 450);
    }

    addressInput.addEventListener("input", scheduleLookup);
    cityInput.addEventListener("input", scheduleLookup);

    form.addEventListener("submit", async (event) => {
      if (locationInput.value) return;

      event.preventDefault();
      await lookupPlaces();

      // Ett treff velges automatisk. Hvis flere treff finnes,
      // brukeren velger ett fra listen før skjemaet sendes.
      if (!locationInput.value) {
        status.textContent = messages.chooseAddress;
      } else {
        form.requestSubmit();
      }
    });
  </script>
</body>
</html>"""

    replacements = {
        "__LANG__": lang,
        "__TITLE__": t["title"],
        "__INTRO__": t["intro"],
        "__ADDRESS__": t["address"],
        "__CITY__": t["city"],
        "__COUNTRY_NOTE__": t["country_note"],
        "__SUGGESTIONS__": t["suggestions"],
        "__SELECTED__": t["selected"],
        "__NO_MATCHES__": t["no_matches"],
        "__CHOOSE_ADDRESS__": t["choose_address"],
        "__MAX_DISTANCE__": t["max_distance"],
        "__MAX_WALK_TIME__": t["max_walk_time"],
        "__WITHIN__": t["within"],
        "__DIRECTION__": t["direction"],
        "__ALL_DIRECTIONS__": t["all_directions"],
        "__TO_CENTRE__": t["to_centre"],
        "__FROM_CENTRE__": t["from_centre"],
        "__COLOUR_VISION__": t["colour_vision"],
        "__NORMAL_COLOURS__": t["normal_colours"],
        "__SYMBOLS__": t["symbols"],
        "__DETAIL__": t["detail"],
        "__SUMMARY__": t["summary"],
        "__DETAILED__": t["detailed"],
        "__ONLY_REACHABLE__": t["only_reachable"],
        "__YES__": t["yes"],
        "__NO__": t["no"],
        "__SUBMIT__": t["submit"],
        "__WALKING_ESTIMATE__": t["walking_estimate"],
        "__NO_SELECTED__": 'selected' if lang == "no" else "",
        "__EN_SELECTED__": 'selected' if lang == "en" else "",
    }

    for marker, value in replacements.items():
        html = html.replace(marker, escape(value))

    return HTMLResponse(content=html)


def render_results_page(payload: dict[str, Any]) -> HTMLResponse:
    lang = payload["lang"]
    t = TEXT[lang]
    detailed = payload["detail"] == "detailed"
    colour_vision = payload["colour_vision"]
    rows = []

    for item in payload.get("departures", []):
        departure_text = format_local_time(
            parse_datetime(item.get("departure_time"))
        )
        leave_by_text = format_local_time(parse_datetime(item.get("leave_by")))

        stop_name = item.get("stop_name") or "—"
        platform = item.get("platform")
        platform_text = f" · {t['platform']} {platform}" if platform else ""

        if item.get("realtime"):
            status_class = "realtime"
            icon = "🙂" if colour_vision else ""
            status_label = t["status_realtime"]
        else:
            status_class = "no-realtime"
            icon = "😐" if colour_vision else ""
            status_label = t["status_no_realtime"]

        detail_html = ""
        if detailed:
            distance = escape(str(item.get("estimated_walk_distance_m", "—")))
            walk_minutes = escape(str(item.get("estimated_walk_minutes", "—")))
            detail_html = f"""
              <div class="meta">
                {distance} m · {walk_minutes} min {escape(t["walk"])}
              </div>
              <div class="meta">
                {escape(t["leave_by"])} {escape(leave_by_text)}
              </div>
            """

        route_text = route_description(item, lang)

        rows.append(
            f"""
            <article class="departure {status_class}">
              <div class="time">{escape(departure_text)}</div>
              <div class="details">
                <div class="route"><strong>{escape(route_text)}</strong></div>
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
    .time {{ min-width: 4.3rem; font-size: 1.5rem; font-weight: 700; }}
    .details {{ min-width: 0; }}
    .route {{ font-size: 1.05rem; }}
    .meta {{ margin-top: .2rem; font-size: .92rem; }}
    .status-icon {{ margin-left: auto; font-size: 1.4rem; }}
    .empty {{ padding: 1rem; background: #f2f2f2; }}
    a {{ color: #174ea6; }}
  </style>
</head>
<body>
  <h1>{t["title"]} — {address_label}</h1>
  <p class="summary">{escape(summary)}</p>
  <p><a href="./?lang={lang}">{t["change_search"]}</a></p>
  {results_html}
  <p class="note">{escape(t["walking_estimate"])}</p>
  <p class="note">{escape(t["centre_note"])}</p>
</body>
</html>"""

    return HTMLResponse(content=html)


@app.get("/", response_class=HTMLResponse)
async def home(lang: str = Query("no")):
    return render_home(normalise_language(lang))


@app.get("/places")
async def places(
    address: str = Query(..., min_length=1, max_length=200),
    city: str = Query("", max_length=100),
):
    """JSON-endepunkt som brukes av adresseforslagene mens brukeren skriver."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        candidates = await geocode_candidates(client, address, city)

    return {"places": candidates}


@app.get("/departures")
async def nearby_departures(
    request: Request,
    address: str = Query("Glads vei 64", min_length=1, max_length=200),
    city: str = Query("Oslo", max_length=100),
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

    timeout = httpx.Timeout(20.0)

    async with httpx.AsyncClient(timeout=timeout) as client:
        if location:
            try:
                latitude_text, longitude_text = location.split(",", 1)
                latitude = float(latitude_text)
                longitude = float(longitude_text)
                if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                    raise ValueError("Coordinates out of range")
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
            place = (edge.get("node") or {}).get("place")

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
            walking_distance = straight_line * WALKING_DISTANCE_FACTOR
            walking_minutes = walking_distance / WALKING_SPEED_METERS_PER_MINUTE

            if walking_distance > max_walk_distance_m:
                continue
            if walking_minutes > max_walk_minutes:
                continue

            stops.append(
                {
                    "id": place["id"],
                    "name": place["name"],
                    "distance_m": walking_distance,
                    "walk_minutes": walking_minutes,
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
                        "estimated_walk_distance_m": round(walking_distance)
                        if False else round(stop["distance_m"]),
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

    # Samme kjøretur kan bli funnet ved flere stopp langs ruta.
    # Behold oppføringa for stoppet nærmest adressen.
    unique_departures: dict[Any, dict[str, Any]] = {}

    for item in departures:
        journey_id = item.get("journey_id")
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

    for item in departures:
        item.pop("journey_id", None)
        item["route_display"] = route_description(item, lang)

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

    return payload

# EOF
