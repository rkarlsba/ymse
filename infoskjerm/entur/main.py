#!/usr/bin/env python3
# vim:ts=4:sw=4:sts=4:et:ai:si:fdm=marker

# Sjekke trikketider og sånt – reisesøk fra A til B via Entur.

import os
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
import re
import time as time_module
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates

app = FastAPI(title="Kollektivreiser")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

ENTUR_URL = "https://api.entur.io/journey-planner/v3/graphql"
GEOCODER_URL = "https://api.entur.io/geocoder/v1/autocomplete"
ADDRESS_URL = "https://ws.geonorge.no/adresser/v1/sok"
YR_SEARCH_URL = "https://www.yr.no/api/v0/locations/search"
YR_METEOGRAM_URL = "https://www.yr.no/{lang}/innhold/{location_id}/meteogram.svg"
YR_USER_AGENT = "infoskjerm-entur/1.0 (https://github.com/rkarlsba/ymse)"
YR_LOCATION_ID = re.compile(r"^\d+-\d+$")
METEOGRAM_CACHE_SECONDS = 300
# Yr-grafen har logoer og stedsnavn øverst; selve grafen starter rundt y=82.
METEOGRAM_CROP_TOP = 82

CLIENT_NAME = os.getenv("ET_CLIENT_NAME", "infoskjerm-entur")
OSLO_TZ = ZoneInfo("Europe/Oslo")

WALKING_SPEED_METERS_PER_SECOND = 1.25  # Omtrent 4,5 km/t
NUMBER_OF_TRIPS = 12

TEXT = {
    "no": {
        "title": "Reiser",
        "intro": "Skriv inn fra og til. Treff vises mens du skriver.",
        "from": "Fra",
        "to": "Til",
        "swap": "⇅ Bytt fra/til",
        "sticky_note": "Fra-adressen huskes i denne nettleseren.",
        "suggestions": "Velg riktig sted:",
        "selected": "Valgt",
        "no_matches": "Fant ingen treff. Prøv å skrive mer.",
        "max_distance": "Maks gangavstand per etappe (meter)",
        "max_walk_time": "Maks gåtid per etappe (minutter)",
        "when": "Når",
        "leave_now": "Reis nå",
        "depart_at": "Avreise",
        "arrive_by": "Framme senest",
        "time": "Tidspunkt",
        "today": "I dag",
        "tomorrow": "I morgen",
        "weekdays": ["man", "tir", "ons", "tor", "fre", "lør", "søn"],
        "hour": "Time",
        "minute": "Minutt",
        "keyboard_done": "Ferdig",
        "keyboard_space": "mellomrom",
        "history": "Tidligere brukt:",
        "settings": "Innstillinger",
        "home": "Forside",
        "news": "Nyheter",
        "news_error": "Fikk ikke hentet nyhetene fra NRK akkurat nå.",
        "article_error": "Fikk ikke hentet artikkelen.",
        "news_source": "Kilde: NRK",
        "back": "Tilbake",
        "reload": "Oppdater",
        "planner": "Reiseplanlegger",
        "weather_hint": "Trykk på grafen for å velge et annet sted",
        "weather_search": "Søk etter sted for været",
        "weather_credit": "Værvarsel fra Yr levert av NRK og Meteorologisk institutt",
        "walk_short": "gange",
        "window_short": "søk",
        "remove": "Fjern",
        "hidden_trips": "reiser skjult av ganggrensene.",
        "show_all": "Vis alle",
        "within": "Se etter avganger de neste (minutter)",
        "colour_vision": "Visning for nedsatt fargesyn",
        "normal_colours": "Fargemerker",
        "symbols": "Smil og uttrykksikoner",
        "detail": "Detaljnivå",
        "summary": "Oppsummering",
        "detailed": "Detaljert",
        "submit": "Finn reiser",
        "choose_place": "Velg et sted fra treffene først.",
        "no_places": "Fant ingen treff for stedet.",
        "no_trips": "Ingen reiser funnet med disse valgene.",
        "change_search": "← Endre søk",
        "return_trip": "⇄ Returreise",
        "platform": "Plattform",
        "leave_by": "Gå senest",
        "arrive": "Fram",
        "walk": "gange",
        "walk_all_the_way": "Gå hele veien",
        "transfers": "bytter",
        "minutes": "min",
        "max_walk_summary": "maks gange",
        "ahead_summary": "min framover",
        "before_summary": "min før",
        "transport": {
            "tram": "Trikk",
            "bus": "Buss",
            "metro": "T-bane",
            "rail": "Tog",
            "water": "Båt",
            "coach": "Buss",
            "air": "Fly",
            "foot": "Gange",
        },
        "towards": "mot",
        "choose_number": "Velg husnummer",
        "no_number": "Uten husnummer",
        "close": "Lukk",
        "click_for_details": "Klikk på en reise for å se den forklart.",
        "start_from": "Start fra",
        "walk_verb": "Gå",
        "to_place": "til",
        "take": "Ta",
        "from_place": "fra",
        "at": "kl.",
        "get_off": "Gå av på",
        "stops": "stopp",
        "transfer": "Bytte",
        "arrived": "Framme ved",
        "map_attribution": "Kartdata © OpenStreetMap-bidragsytere",
        "status_realtime": "Sanntidsdata",
        "status_no_realtime": "Ingen sanntidsdata",
    },
    "en": {
        "title": "Journeys",
        "intro": "Enter from and to. Suggestions appear as you type.",
        "from": "From",
        "to": "To",
        "swap": "⇅ Swap from/to",
        "sticky_note": "The from address is remembered in this browser.",
        "suggestions": "Choose the matching place:",
        "selected": "Selected",
        "no_matches": "No matches found. Try entering more.",
        "max_distance": "Maximum walking distance per leg (metres)",
        "max_walk_time": "Maximum walking time per leg (minutes)",
        "when": "When",
        "leave_now": "Leave now",
        "depart_at": "Depart at",
        "arrive_by": "Arrive by",
        "time": "Time",
        "today": "Today",
        "tomorrow": "Tomorrow",
        "weekdays": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
        "hour": "Hour",
        "minute": "Minute",
        "keyboard_done": "Done",
        "keyboard_space": "space",
        "history": "Previously used:",
        "settings": "Settings",
        "home": "Home",
        "news": "News",
        "news_error": "Could not fetch the news from NRK right now.",
        "article_error": "Could not fetch the article.",
        "news_source": "Source: NRK",
        "back": "Back",
        "reload": "Reload",
        "planner": "Journey planner",
        "weather_hint": "Tap the graph to choose another place",
        "weather_search": "Search for a weather location",
        "weather_credit": "Weather forecast from Yr, delivered by NRK and the Norwegian Meteorological Institute",
        "walk_short": "walk",
        "window_short": "search",
        "remove": "Remove",
        "hidden_trips": "journeys hidden by the walking limits.",
        "show_all": "Show all",
        "within": "Look for departures in the next (minutes)",
        "colour_vision": "Display for colour-vision accessibility",
        "normal_colours": "Colour markers",
        "symbols": "Smiley and neutral-face symbols",
        "detail": "Level of detail",
        "summary": "Summary",
        "detailed": "Detailed",
        "submit": "Find journeys",
        "choose_place": "Choose a place from the suggestions first.",
        "no_places": "No matching places found.",
        "no_trips": "No journeys found with these settings.",
        "change_search": "← Change search",
        "return_trip": "⇄ Return journey",
        "platform": "Platform",
        "leave_by": "Leave by",
        "arrive": "Arrive",
        "walk": "walk",
        "walk_all_the_way": "Walk all the way",
        "transfers": "transfers",
        "minutes": "min",
        "max_walk_summary": "max walk",
        "ahead_summary": "min ahead",
        "before_summary": "min before",
        "transport": {
            "tram": "Tram",
            "bus": "Bus",
            "metro": "Metro",
            "rail": "Train",
            "water": "Boat",
            "coach": "Coach",
            "air": "Plane",
            "foot": "Walk",
        },
        "towards": "towards",
        "choose_number": "Choose house number",
        "no_number": "No house number",
        "close": "Close",
        "click_for_details": "Click a journey to see it explained.",
        "start_from": "Start from",
        "walk_verb": "Walk",
        "to_place": "to",
        "take": "Take",
        "from_place": "from",
        "at": "at",
        "get_off": "Get off at",
        "stops": "stops",
        "transfer": "Transfer",
        "arrived": "Arrive at",
        "map_attribution": "Map data © OpenStreetMap contributors",
        "status_realtime": "Real-time data",
        "status_no_realtime": "No real-time data",
    },
}


TRIP_QUERY = """
query Trip(
  $from: Location!
  $to: Location!
  $dateTime: DateTime!
  $searchWindow: Int!
  $count: Int!
  $walkSpeed: Float!
  $arriveBy: Boolean!
) {
  trip(
    from: $from
    to: $to
    dateTime: $dateTime
    searchWindow: $searchWindow
    numTripPatterns: $count
    walkSpeed: $walkSpeed
    arriveBy: $arriveBy
  ) {
    tripPatterns {
      expectedStartTime
      expectedEndTime
      duration
      walkDistance
      legs {
        mode
        distance
        duration
        expectedStartTime
        expectedEndTime
        realtime
        fromPlace { name latitude longitude quay { publicCode name } }
        toPlace { name latitude longitude }
        intermediateQuays { name }
        pointsOnLink { points }
        line { publicCode name }
        fromEstimatedCall { destinationDisplay { frontText } }
      }
    }
  }
}
"""


def normalise_language(lang: str | None) -> str:
    return "en" if (lang or "").lower().startswith("en") else "no"


def validate_options(detail: str, when: str = "now") -> None:
    if detail not in {"summary", "detailed"}:
        raise HTTPException(status_code=422, detail="Invalid detail option")

    if when not in {"now", "depart", "arrive"}:
        raise HTTPException(status_code=422, detail="Invalid when option")


def parse_local_time(value: str | None) -> datetime:
    """Tolk et «datetime-local»-felt (ÅÅÅÅ-MM-DDTTT:MM) som norsk tid."""
    try:
        parsed = datetime.fromisoformat(value or "")
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Tidspunkt må være ÅÅÅÅ-MM-DDTTT:MM",
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=OSLO_TZ)
    return parsed


def default_time_input() -> str:
    return datetime.now(OSLO_TZ).strftime("%Y-%m-%dT%H:%M")


# Faste valg som trykk-knapper (berøringsskjerm).
WALK_DISTANCE_CHOICES = [300, 500, 800, 1200, 2000, 3000]
WALK_MINUTES_CHOICES = [5, 10, 15, 20, 30, 45]
WITHIN_MINUTES_CHOICES = [30, 60, 90, 180, 360]


def with_current(choices: list[int], current: int) -> list[int]:
    """Ta med en verdi fra URL-en selv om den ikke er blant standardvalgene."""
    return sorted(set(choices) | {current})


def day_choices(lang: str, selected: str) -> list[dict[str, str]]:
    t = TEXT[lang]
    today = datetime.now(OSLO_TZ).date()
    days = []
    for offset in range(7):
        day = today + timedelta(days=offset)
        if offset == 0:
            label = t["today"]
        elif offset == 1:
            label = t["tomorrow"]
        else:
            label = f'{t["weekdays"][day.weekday()]} {day.day}.{day.month}.'
        days.append({"value": day.isoformat(), "label": label})

    if selected and selected not in {day["value"] for day in days}:
        days.append({"value": selected, "label": selected})
    return days


async def geocode_candidates(
    client: httpx.AsyncClient,
    text: str,
) -> list[dict[str, Any]]:
    """Finn stedsforslag i Norge via Enturs geokoder."""
    try:
        response = await client.get(
            GEOCODER_URL,
            params={
                "text": text.strip(),
                "boundary.country": "NOR",
                "size": 6,
            },
            headers={"ET-Client-Name": CLIENT_NAME},
        )
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Kunne ikke slå opp stedet: {exc}",
        ) from exc

    candidates = []

    for feature in data.get("features", []):
        properties = feature.get("properties") or {}
        coordinates = (feature.get("geometry") or {}).get("coordinates") or []

        if len(coordinates) < 2:
            continue

        # GeoJSON bruker rekkefølgen longitude, latitude.
        try:
            longitude = float(coordinates[0])
            latitude = float(coordinates[1])
        except (TypeError, ValueError):
            continue

        label = properties.get("label") or properties.get("name") or text
        is_street = (
            "street" in (properties.get("category") or [])
            and not properties.get("housenumber")
        )
        candidates.append(
            {
                "latitude": latitude,
                "longitude": longitude,
                "label": str(label),
                "street": properties.get("street") if is_street else None,
                "is_stop": properties.get("layer") == "venue",
                "municipality": properties.get("locality"),
            }
        )

    return candidates


async def house_numbers(
    client: httpx.AsyncClient,
    street: str,
    municipality: str | None,
) -> list[dict[str, Any]]:
    """Alle adresser i en gate, fra Kartverkets adresse-API."""
    params = {
        "adressenavn": street,
        "treffPerSide": 1000,
        "utkoordsys": 4258,
        "filtrer": (
            "adresser.adressetekst,adresser.nummer,adresser.bokstav,"
            "adresser.kommunenavn,adresser.representasjonspunkt"
        ),
    }
    if municipality:
        params["kommunenavn"] = municipality

    try:
        response = await client.get(ADDRESS_URL, params=params)
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Kunne ikke hente husnummer: {exc}",
        ) from exc

    result = []
    for address in data.get("adresser") or []:
        point = address.get("representasjonspunkt") or {}
        if point.get("lat") is None or point.get("lon") is None:
            continue
        municipality_name = (address.get("kommunenavn") or "").title()
        text = address.get("adressetekst") or street
        result.append(
            {
                "number": address.get("nummer") or 0,
                "letter": address.get("bokstav") or "",
                "short": text.removeprefix(street).strip() or text,
                "label": f"{text}, {municipality_name}" if municipality_name else text,
                "latitude": float(point["lat"]),
                "longitude": float(point["lon"]),
            }
        )

    result.sort(key=lambda item: (item["number"], item["letter"]))
    return result


def decode_polyline(encoded: str | None) -> list[list[float]]:
    """Dekod Googles «encoded polyline»-format (presisjon 5)."""
    if not encoded:
        return []

    points = []
    index = latitude = longitude = 0

    while index < len(encoded):
        deltas = []
        for _ in range(2):
            shift = value = 0
            while True:
                byte = ord(encoded[index]) - 63
                index += 1
                value |= (byte & 0x1F) << shift
                shift += 5
                if byte < 0x20:
                    break
            deltas.append(~(value >> 1) if value & 1 else value >> 1)
        latitude += deltas[0]
        longitude += deltas[1]
        points.append([latitude / 1e5, longitude / 1e5])

    return points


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


def format_local_time(value: str | datetime | None) -> str:
    if isinstance(value, str):
        value = parse_datetime(value)
    if value is None:
        return "—"
    return value.astimezone(OSLO_TZ).strftime("%H:%M")


templates.env.filters["hhmm"] = format_local_time


def format_short_datetime(value: str | None) -> str:
    """«14:33» for i dag, ellers «29.12. 14:33»."""
    parsed = parse_datetime(value)
    if parsed is None:
        return ""
    local = parsed.astimezone(OSLO_TZ)
    if local.date() == datetime.now(OSLO_TZ).date():
        return local.strftime("%H:%M")
    return f"{local.day}.{local.month}. {local:%H:%M}"


templates.env.filters["short_datetime"] = format_short_datetime
templates.env.filters["zip_labels"] = lambda values, suffix: [
    (value, f"{value}{suffix}") for value in values
]


def translated_mode(mode: str | None, lang: str) -> str:
    if not mode:
        return ""
    return TEXT[lang]["transport"].get(mode.casefold(), mode.capitalize())


def parse_location(location: str) -> tuple[float, float]:
    try:
        latitude_text, longitude_text = location.split(",", 1)
        latitude = float(latitude_text)
        longitude = float(longitude_text)
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise ValueError("Coordinates out of range")
    except ValueError as exc:
        raise HTTPException(
            status_code=422,
            detail="Plassering må være latitude,longitude",
        ) from exc
    return latitude, longitude


async def resolve_place(
    client: httpx.AsyncClient,
    text: str,
    location: str | None,
    label: str | None,
    lang: str,
) -> tuple[float, float, str]:
    """Bruk valgte koordinater, eller slå opp første treff for teksten."""
    if location:
        latitude, longitude = parse_location(location)
        return latitude, longitude, label or text

    candidates = await geocode_candidates(client, text)
    if not candidates:
        raise HTTPException(
            status_code=404,
            detail=f'{TEXT[lang]["no_places"]} ({text})',
        )
    first = candidates[0]
    return first["latitude"], first["longitude"], first["label"]


def simplify_leg(
    leg: dict[str, Any],
    lang: str,
    from_label: str,
    to_label: str,
) -> dict[str, Any]:
    from_place = leg.get("fromPlace") or {}
    quay = from_place.get("quay") or {}
    line = leg.get("line") or {}
    call = leg.get("fromEstimatedCall") or {}
    destination = (call.get("destinationDisplay") or {}).get("frontText")

    # Entur kaller start- og endepunktet «Origin» og «Destination».
    from_name = from_place.get("name")
    to_name = (leg.get("toPlace") or {}).get("name")
    if from_name == "Origin":
        from_name = from_label
    if to_name == "Destination":
        to_name = to_label

    return {
        "mode": (leg.get("mode") or "").casefold(),
        "mode_label": translated_mode(leg.get("mode"), lang),
        "line": line.get("publicCode") or line.get("name"),
        "line_name": line.get("name"),
        "destination": destination,
        "from_name": from_name,
        "to_name": to_name,
        "platform": quay.get("publicCode") or None,
        "start_time": leg.get("expectedStartTime"),
        "end_time": leg.get("expectedEndTime"),
        "minutes": max(round((leg.get("duration") or 0) / 60), 1),
        "distance_m": round(leg.get("distance") or 0),
        "realtime": bool(leg.get("realtime")),
        "stops": len(leg.get("intermediateQuays") or []) + 1,
        "points": decode_polyline((leg.get("pointsOnLink") or {}).get("points")),
    }


def simplify_trip(
    pattern: dict[str, Any],
    lang: str,
    from_label: str,
    to_label: str,
) -> dict[str, Any]:
    legs = [
        simplify_leg(leg, lang, from_label, to_label)
        for leg in pattern.get("legs") or []
    ]
    transit_legs = [leg for leg in legs if leg["mode"] != "foot"]
    first_transit = transit_legs[0] if transit_legs else None

    transit_indexes = [i for i, leg in enumerate(legs) if leg["mode"] != "foot"]
    for i, leg in enumerate(legs):
        if leg["mode"] == "foot":
            leg["transfer"] = bool(
                transit_indexes
                and transit_indexes[0] < i < transit_indexes[-1]
            )
        else:
            leg["transfer"] = i > 0 and legs[i - 1]["mode"] != "foot"

    foot_legs = [leg for leg in legs if leg["mode"] == "foot"]

    return {
        "leave_by": pattern.get("expectedStartTime"),
        "arrive": pattern.get("expectedEndTime"),
        "duration_minutes": round((pattern.get("duration") or 0) / 60),
        "walk_distance_m": round(pattern.get("walkDistance") or 0),
        "longest_walk_m": max((leg["distance_m"] for leg in foot_legs), default=0),
        "longest_walk_minutes": max((leg["minutes"] for leg in foot_legs), default=0),
        "transfers": max(len(transit_legs) - 1, 0),
        "first_transit": first_transit,
        "realtime": bool(first_transit and first_transit["realtime"]),
        "legs": legs,
    }


@app.get("/", response_class=HTMLResponse)
async def start(request: Request, lang: str = Query("no")):
    lang = normalise_language(lang)
    return templates.TemplateResponse(
        request,
        "start.html",
        {"lang": lang, "t": TEXT[lang]},
    )


# Enkel minnecache så infoskjermen ikke spør Yr oftere enn nødvendig.
_meteogram_cache: dict[tuple[str, str, str], tuple[float, str]] = {}


def add_svg_viewbox(svg: str, crop_top: float = 0) -> str:
    """Yr sitt SVG mangler viewBox, så det kan ikke skaleres uten denne.

    crop_top klipper bort toppen (logoer og tittel) for å gi grafen mer plass.
    """
    match = re.search(r"<svg\b[^>]*>", svg)
    if not match or "viewBox" in match.group(0):
        return svg
    tag = match.group(0)
    width = re.search(r'\bwidth="([\d.]+)"', tag)
    height = re.search(r'\bheight="([\d.]+)"', tag)
    if not width or not height:
        return svg
    view_height = float(height.group(1)) - crop_top
    new_tag = tag.replace(
        "<svg",
        f'<svg viewBox="0 {crop_top:g} {width.group(1)} {view_height:g}" '
        'preserveAspectRatio="xMidYMid meet"',
        1,
    )
    new_tag = re.sub(r'\bheight="[\d.]+"', f'height="{view_height:g}"', new_tag, count=1)
    return svg[: match.start()] + new_tag + svg[match.end():]


@app.get("/weather/meteogram.svg")
async def meteogram(
    location_id: str = Query("1-73709", alias="id", max_length=20),
    lang: str = Query("no"),
    mode: str = Query("dark", pattern="^(light|dark)$"),
    crop: bool = Query(False),
):
    """Yr sin værgraf (meteogram) for et sted, mellomlagret og skalerbar."""
    if not YR_LOCATION_ID.match(location_id):
        raise HTTPException(status_code=422, detail="Ugyldig sted-id")

    yr_lang = "en" if normalise_language(lang) == "en" else "nb"
    key = (location_id, yr_lang, mode)
    cached = _meteogram_cache.get(key)

    if not cached or time_module.monotonic() - cached[0] > METEOGRAM_CACHE_SECONDS:
        url = YR_METEOGRAM_URL.format(lang=yr_lang, location_id=location_id)
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
                response = await client.get(
                    url,
                    params={"mode": mode} if mode == "dark" else None,
                    headers={"User-Agent": YR_USER_AGENT},
                )
                response.raise_for_status()
        except httpx.HTTPError as exc:
            if cached:
                svg = add_svg_viewbox(cached[1], METEOGRAM_CROP_TOP if crop else 0)
                return Response(svg, media_type="image/svg+xml")
            raise HTTPException(
                status_code=502,
                detail=f"Kunne ikke hente værgrafen: {exc}",
            ) from exc
        cached = (time_module.monotonic(), response.text)
        _meteogram_cache[key] = cached

    return Response(
        add_svg_viewbox(cached[1], METEOGRAM_CROP_TOP if crop else 0),
        media_type="image/svg+xml",
        headers={"Cache-Control": f"public, max-age={METEOGRAM_CACHE_SECONDS}"},
    )


@app.get("/weather/search")
async def weather_search(
    q: str = Query(..., min_length=1, max_length=100),
    lang: str = Query("no"),
):
    """Stedssøk hos Yr – gir sted-id-ene værgrafen trenger."""
    yr_lang = "en" if normalise_language(lang) == "en" else "nb"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            response = await client.get(
                YR_SEARCH_URL,
                params={"q": q, "language": yr_lang},
                headers={"User-Agent": YR_USER_AGENT},
            )
            response.raise_for_status()
            data = response.json()
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail=f"Kunne ikke søke hos Yr: {exc}",
        ) from exc

    places = []
    for location in (data.get("_embedded") or {}).get("location") or []:
        details = [
            (location.get("category") or {}).get("name"),
            (location.get("region") or {}).get("name"),
            (location.get("country") or {}).get("name"),
        ]
        places.append(
            {
                "id": location.get("id"),
                "name": location.get("name"),
                "detail": ", ".join(part for part in details if part),
            }
        )
    return {"places": places[:10]}


# ---------- Nyheter fra NRK ----------

NRK_FEEDS = {
    "topp": ("Toppsaker", "https://www.nrk.no/toppsaker.rss"),
    "siste": ("Siste", "https://www.nrk.no/nyheter/siste.rss"),
    "oslo": ("Stor-Oslo", "https://www.nrk.no/stor-oslo/toppsaker.rss"),
    "norge": ("Norge", "https://www.nrk.no/norge/toppsaker.rss"),
    "verden": ("Verden", "https://www.nrk.no/urix/toppsaker.rss"),
    "sport": ("Sport", "https://www.nrk.no/sport/toppsaker.rss"),
}
NRK_ARTICLE_PREFIX = "https://www.nrk.no/"
NEWS_CACHE_SECONDS = 300
ARTICLE_CACHE_SECONDS = 1800
MEDIA_NS = "{http://search.yahoo.com/mrss/}"
BROWSER_USER_AGENT = "Mozilla/5.0 (X11; Linux aarch64) infoskjerm-entur/1.0"

_news_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_article_cache: dict[str, tuple[float, dict[str, Any]]] = {}


def pick_image(item: ET.Element, wanted_width: int) -> str | None:
    """Velg bildet i RSS-en som er nærmest ønsket bredde."""
    images = []
    for content in item.iter(f"{MEDIA_NS}content"):
        if content.get("medium") != "image" or not content.get("url"):
            continue
        try:
            width = int(content.get("width") or 0)
        except ValueError:
            width = 0
        images.append((abs(width - wanted_width), content.get("url")))
    return min(images)[1] if images else None


def parse_nrk_feed(xml_text: str) -> list[dict[str, Any]]:
    root = ET.fromstring(xml_text)
    items = []
    for item in root.iter("item"):
        link = (item.findtext("link") or "").strip()
        if not link.startswith(NRK_ARTICLE_PREFIX):
            continue
        published = None
        try:
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
        except (TypeError, ValueError):
            pass
        items.append(
            {
                "title": (item.findtext("title") or "").strip(),
                "description": (item.findtext("description") or "").strip(),
                "category": (item.findtext("category") or "").strip(),
                "link": link,
                "published": published.isoformat() if published else None,
                "thumbnail": pick_image(item, 320),
                "image": pick_image(item, 1200),
            }
        )
    return items


async def fetch_cached(
    cache: dict[str, tuple[float, Any]],
    key: str,
    max_age: float,
    fetch,
) -> Any:
    """Hent fra cache, eller fra nett. Ved nettfeil brukes gammel kopi om den finnes."""
    cached = cache.get(key)
    if cached and time_module.monotonic() - cached[0] < max_age:
        return cached[1]
    try:
        value = await fetch()
    except (httpx.HTTPError, ET.ParseError):
        if cached:
            return cached[1]
        raise
    cache[key] = (time_module.monotonic(), value)
    return value


class NrkArticleParser(HTMLParser):
    """Plukker ut tittel, ingress og brødtekst fra en artikkel på nrk.no."""

    BLOCK_TAGS = {"p", "h2", "h3", "li"}
    SKIP_TAGS = {"script", "style", "figure", "aside", "noscript", "button", "svg", "form"}
    SKIP_CLASSES = ("tip-box", "image-reveal", "related", "byline")
    VOID_TAGS = {"br", "img", "hr", "meta", "link", "input", "source", "wbr"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.body_depth: int | None = None
        self.skip_depth: int | None = None
        self.block: list[str] | None = None
        self.capture: str | None = None
        self.title = ""
        self.lead = ""
        self.blocks: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self.VOID_TAGS:
            return
        self.depth += 1
        classes = dict(attrs).get("class") or ""

        if not self.title and tag == "h1" and "nrkno-article__title" in classes:
            self.capture = "title"
        elif not self.lead and tag == "p" and "nrkno-article__lead" in classes:
            self.capture = "lead"

        if self.body_depth is None and tag == "div" and "article-body" in classes.split():
            self.body_depth = self.depth
            return
        if self.body_depth is None or self.skip_depth is not None:
            return
        if tag in self.SKIP_TAGS or any(name in classes for name in self.SKIP_CLASSES):
            self.skip_depth = self.depth
        elif tag in self.BLOCK_TAGS and self.block is None:
            self.block = [tag, ""]

    def handle_endtag(self, tag: str) -> None:
        if tag in self.VOID_TAGS:
            return
        if self.capture == "title" and tag == "h1" or self.capture == "lead" and tag == "p":
            self.capture = None

        if self.body_depth is not None:
            if self.skip_depth == self.depth:
                self.skip_depth = None
            elif self.block and tag == self.block[0] and self.skip_depth is None:
                text = " ".join(self.block[1].split())
                if text:
                    self.blocks.append({"tag": tag, "text": text})
                self.block = None
            if self.depth == self.body_depth:
                self.body_depth = None
        self.depth -= 1

    def handle_data(self, data: str) -> None:
        if self.capture == "title":
            self.title += data
        elif self.capture == "lead":
            self.lead += data
        if self.block is not None and self.skip_depth is None:
            self.block[1] += data


@app.get("/nyheter", response_class=HTMLResponse)
async def news(
    request: Request,
    feed: str = Query("topp"),
    lang: str = Query("no"),
):
    lang = normalise_language(lang)
    if feed not in NRK_FEEDS:
        feed = "topp"
    feed_url = NRK_FEEDS[feed][1]

    async def fetch() -> list[dict[str, Any]]:
        async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
            response = await client.get(feed_url, headers={"User-Agent": BROWSER_USER_AGENT})
            response.raise_for_status()
        return parse_nrk_feed(response.text)[:40]

    error = False
    try:
        items = await fetch_cached(_news_cache, feed, NEWS_CACHE_SECONDS, fetch)
    except (httpx.HTTPError, ET.ParseError):
        items, error = [], True

    return templates.TemplateResponse(
        request,
        "news.html",
        {
            "lang": lang,
            "t": TEXT[lang],
            "feeds": [(key, label) for key, (label, _) in NRK_FEEDS.items()],
            "feed": feed,
            "items": items,
            "error": error,
        },
    )


@app.get("/nyhet", response_class=HTMLResponse)
async def news_article(
    request: Request,
    url: str = Query(..., max_length=500),
    feed: str = Query("topp"),
    lang: str = Query("no"),
):
    lang = normalise_language(lang)
    # Bare nrk.no, så endepunktet ikke kan brukes til å hente vilkårlige adresser.
    if not url.startswith(NRK_ARTICLE_PREFIX) or ".." in url:
        raise HTTPException(status_code=422, detail="Bare artikler fra nrk.no")

    async def fetch() -> dict[str, Any]:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(15.0), follow_redirects=True
        ) as client:
            response = await client.get(url, headers={"User-Agent": BROWSER_USER_AGENT})
            response.raise_for_status()
        if not str(response.url).startswith(NRK_ARTICLE_PREFIX):
            raise httpx.HTTPError("Omdirigert bort fra nrk.no")
        parser = NrkArticleParser()
        parser.feed(response.text)
        return {
            "title": " ".join(parser.title.split()),
            "lead": " ".join(parser.lead.split()),
            "blocks": parser.blocks,
        }

    error = False
    try:
        article = await fetch_cached(_article_cache, url, ARTICLE_CACHE_SECONDS, fetch)
    except httpx.HTTPError:
        article, error = {"title": "", "lead": "", "blocks": []}, True

    # Hold artikkelcachen liten.
    if len(_article_cache) > 100:
        oldest = sorted(_article_cache, key=lambda key: _article_cache[key][0])[:50]
        for key in oldest:
            _article_cache.pop(key, None)

    image = None
    for item in (_news_cache.get(feed) or (0, []))[1]:
        if item["link"] == url:
            image = item["image"]
            article = {**article, "title": article["title"] or item["title"]}
            break

    return templates.TemplateResponse(
        request,
        "article.html",
        {
            "lang": lang,
            "t": TEXT[lang],
            "feed": feed,
            "article": article,
            "image": image,
            "error": error,
        },
    )


@app.get("/reise", response_class=HTMLResponse)
async def home(
    request: Request,
    lang: str = Query("no"),
    from_text: str = Query("", max_length=200),
    from_location: str = Query("", max_length=100),
    to_text: str = Query("", max_length=200),
    to_location: str = Query("", max_length=100),
    max_walk_distance_m: int = Query(1200, ge=100, le=5000),
    max_walk_minutes: int = Query(20, ge=1, le=90),
    within_minutes: int = Query(90, ge=5, le=360),
    colour_vision: bool = Query(False),
    detail: str = Query("summary"),
    when: str = Query("now"),
    time: str = Query("", max_length=20),
):
    validate_options(detail, when)
    lang = normalise_language(lang)
    time = time or default_time_input()
    return templates.TemplateResponse(
        request,
        "home.html",
        {
            "lang": lang,
            "t": TEXT[lang],
            "from_text": from_text,
            "from_location": from_location,
            "to_text": to_text,
            "to_location": to_location,
            "max_walk_distance_m": max_walk_distance_m,
            "max_walk_minutes": max_walk_minutes,
            "within_minutes": within_minutes,
            "colour_vision": str(colour_vision).lower(),
            "detail": detail,
            "when": when,
            "time": time,
            "days": day_choices(lang, time[:10]),
            "walk_distance_choices": with_current(
                WALK_DISTANCE_CHOICES, max_walk_distance_m
            ),
            "walk_minutes_choices": with_current(
                WALK_MINUTES_CHOICES, max_walk_minutes
            ),
            "within_minutes_choices": with_current(
                WITHIN_MINUTES_CHOICES, within_minutes
            ),
        },
    )


@app.get("/places")
async def places(text: str = Query(..., min_length=1, max_length=200)):
    """JSON-endepunkt som brukes av stedsforslagene mens brukeren skriver."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        candidates = await geocode_candidates(client, text)

    return {"places": candidates}


@app.get("/housenumbers")
async def housenumbers(
    street: str = Query(..., min_length=1, max_length=200),
    municipality: str | None = Query(None, max_length=100),
):
    """JSON-endepunkt med alle husnummer i en gate."""
    async with httpx.AsyncClient(timeout=httpx.Timeout(15.0)) as client:
        numbers = await house_numbers(client, street, municipality)

    return {"addresses": numbers}


@app.get("/trips")
async def trips(
    request: Request,
    from_text: str = Query(..., min_length=1, max_length=200),
    to_text: str = Query(..., min_length=1, max_length=200),
    from_location: str | None = Query(None),
    to_location: str | None = Query(None),
    max_walk_distance_m: int = Query(1200, ge=100, le=5000),
    max_walk_minutes: int = Query(20, ge=1, le=90),
    within_minutes: int = Query(90, ge=5, le=360),
    colour_vision: bool = Query(False),
    detail: str = Query("summary"),
    lang: str = Query("no"),
    when: str = Query("now"),
    time: str | None = Query(None, max_length=20),
):
    validate_options(detail, when)
    lang = normalise_language(lang)
    t = TEXT[lang]

    if when == "now":
        search_time = datetime.now(timezone.utc)
        time = None
    else:
        search_time = parse_local_time(time)

    async with httpx.AsyncClient(timeout=httpx.Timeout(20.0)) as client:
        from_lat, from_lon, from_label = await resolve_place(
            client, from_text, from_location, from_text, lang
        )
        to_lat, to_lon, to_label = await resolve_place(
            client, to_text, to_location, to_text, lang
        )

        data = await entur_graphql(
            client,
            TRIP_QUERY,
            {
                "from": {
                    "name": from_label,
                    "coordinates": {"latitude": from_lat, "longitude": from_lon},
                },
                "to": {
                    "name": to_label,
                    "coordinates": {"latitude": to_lat, "longitude": to_lon},
                },
                "dateTime": search_time.isoformat(),
                "arriveBy": when == "arrive",
                "searchWindow": within_minutes,
                "count": NUMBER_OF_TRIPS,
                "walkSpeed": WALKING_SPEED_METERS_PER_SECOND,
            },
        )

    patterns = (data.get("trip") or {}).get("tripPatterns") or []
    trip_list = []
    hidden_trips = 0

    for pattern in patterns:
        trip = simplify_trip(pattern, lang, from_label, to_label)
        if (
            trip["longest_walk_m"] > max_walk_distance_m
            or trip["longest_walk_minutes"] > max_walk_minutes
        ):
            hidden_trips += 1
            continue
        trip_list.append(trip)

    trip_list.sort(key=lambda trip: (trip["leave_by"] or "", trip["arrive"] or ""))

    from_location = f"{from_lat},{from_lon}"
    to_location = f"{to_lat},{to_lon}"

    payload = {
        "from": {
            "text": from_label,
            "location": from_location,
            "latitude": from_lat,
            "longitude": from_lon,
        },
        "to": {
            "text": to_label,
            "location": to_location,
            "latitude": to_lat,
            "longitude": to_lon,
        },
        "lang": lang,
        "detail": detail,
        "colour_vision": colour_vision,
        "limits": {
            "max_walk_distance_m": max_walk_distance_m,
            "max_walk_minutes": max_walk_minutes,
            "within_minutes": within_minutes,
        },
        "when": when,
        "time": search_time.astimezone(OSLO_TZ).isoformat() if time else None,
        "hidden_trips": hidden_trips,
        "trips": trip_list,
    }

    if "text/html" not in request.headers.get("accept", ""):
        return payload

    common = {
        "max_walk_distance_m": max_walk_distance_m,
        "max_walk_minutes": max_walk_minutes,
        "within_minutes": within_minutes,
        "colour_vision": str(colour_vision).lower(),
        "detail": detail,
        "lang": lang,
    }
    return_query = {
        **common,
        "when": "now",
        "from_text": to_label,
        "from_location": to_location,
        "to_text": from_label,
        "to_location": from_location,
    }
    change_query = {
        **common,
        "from_text": from_label,
        "from_location": from_location,
        "to_text": to_label,
        "to_location": to_location,
        "when": when,
    }
    if time:
        change_query["time"] = time
    show_all_query = {
        **change_query,
        "max_walk_distance_m": 5000,
        "max_walk_minutes": 90,
    }

    return templates.TemplateResponse(
        request,
        "results.html",
        {
            **payload,
            "t": t,
            "return_query": return_query,
            "change_query": change_query,
            "show_all_query": show_all_query,
        },
    )

# EOF
