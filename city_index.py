import json
import math
import re
from functools import lru_cache
from pathlib import Path


DATA = Path(__file__).with_name("cities-ru.json")
CITY_ALIASES = {
    "питер": "Санкт-Петербург",
    "петербург": "Санкт-Петербург",
    "спб": "Санкт-Петербург",
    "сп б": "Санкт-Петербург",
    "санкт петербург": "Санкт-Петербург",
    "saint petersburg": "Санкт-Петербург",
    "st petersburg": "Санкт-Петербург",
    "москва": "Москва",
    "moscow": "Москва",
}


def city_key(text):
    normalized = text.casefold().replace("ё", "е")
    words = re.sub(r"[^\w]+", " ", normalized).strip()
    return re.sub(r"^(?:г|город)\s+", "", words)


def canonical_city(text):
    normalized = city_key(text)
    if normalized in CITY_ALIASES:
        return CITY_ALIASES[normalized]
    return re.sub(r"^(?:г\.|город\s+)\s*", "", text, flags=re.IGNORECASE).strip() or text


@lru_cache(maxsize=1)
def places_by_name():
    rows = json.loads(DATA.read_text(encoding="utf-8"))
    places = {}
    # Prefer the largest city if several places share a name.
    for name, lat, lon, population, aliases in sorted(rows, key=lambda row: -row[3]):
        for alias in (name, *aliases):
            places.setdefault(city_key(alias), (lat, lon, population))
    return places


def lookup_city(text):
    return places_by_name().get(city_key(canonical_city(text)))


def city_bounds(place):
    lat, lon, population = place
    half_width_km = min(22, max(3, 3 * math.sqrt(max(population, 1000) / 30000)))
    lat_delta = half_width_km / 111
    lon_delta = half_width_km / (111 * max(0.25, math.cos(math.radians(lat))))
    return (lat - lat_delta, max(-180, lon - lon_delta),
            lat + lat_delta, min(180, lon + lon_delta))
