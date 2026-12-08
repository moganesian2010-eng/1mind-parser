import argparse
import base64
import errno
import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
import webbrowser
from collections import OrderedDict
from dataclasses import dataclass
from http import HTTPStatus
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from city_index import canonical_city, city_bounds, city_key, lookup_city
from workbook_export import WORKBOOK_MIME, WORKBOOK_NAME, locations_workbook


ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
OVERPASS = "https://ovp.dresel.systems/api/interpreter"
OVERPASS_ASIA = "https://ovp.dresel.systems/api-as/interpreter"
OVERPASS_FALLBACK = "https://overpass.private.coffee/api/interpreter"
YANDEX = "https://search-maps.yandex.ru/v1/"
CONTACTS = {"telegram", "whatsapp", "mobile"}
OSM_TAGS = {
    "детейлинг": (("service", "car_detailing"), ("shop", "car_detailing"),
                 ("car_detailing", "yes"), ("service:car_detailing", "yes"),
                 ("car:detailing", "yes"), ("car_wash:detailing", "yes")),
    "автосервис": (("shop", "car_repair"),),
    "автомойка": (("amenity", "car_wash"),),
    "цветы": (("shop", "florist"),),
    "салон красоты": (("shop", "beauty"),),
    "барбершоп": (("hairdresser", "barber"),),
    "стоматология": (("amenity", "dentist"), ("healthcare", "dentist")),
    "кафе": (("amenity", "cafe"),),
    "ресторан": (("amenity", "restaurant"),),
    "фитнес": (("leisure", "fitness_centre"),),
    "ветклиника": (("amenity", "veterinary"),),
}
OSM_CITY_AREAS = {"москва": 3600102269, "санкт петербург": 3600337422}
ALIASES = {
    "цветочный салон": "цветы", "цветочный магазин": "цветы", "флористика": "цветы",
    "детейлинг-центр": "детейлинг", "детейлинг студия": "детейлинг",
    "сто": "автосервис", "салоны красоты": "салон красоты", "фитнес-клуб": "фитнес",
}
SOCIAL_KEYS = {
    "telegram": ("contact:telegram", "telegram"),
    "whatsapp": ("contact:whatsapp", "whatsapp", "contact:whats_app"),
}
SOCIAL_URL_PATTERNS = {
    "telegram": "t[.]me|telegram[.]me",
    "whatsapp": "wa[.]me|whatsapp[.]com",
}
WEBSITE_KEYS = ("website", "contact:website", "url")
PHONE_KEYS = ("contact:mobile", "mobile", "contact:phone", "phone")
PAGES = {"/": ("index.html", "text/html"), "/style.css": ("style.css", "text/css"),
         "/app.js": ("app.js", "text/javascript")}
LOG = logging.getLogger("1mind")
SEARCH_LOCK = threading.Lock()
EXPORT_LOCK = threading.Lock()
EXPORTS = {}
OVERPASS_CACHE_LOCK = threading.Lock()
OVERPASS_CACHE = OrderedDict()


class AppError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class LocalServer(ThreadingMixIn, WSGIServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


@dataclass(frozen=True)
class Search:
    niche: str
    city: str
    limit: int
    contacts: tuple
    match: str
    no_website: bool
    source: str
    bounds: tuple | None

    @classmethod
    def parse(cls, raw):
        if not isinstance(raw, dict):
            raise AppError("Некорректный запрос.")
        values = {}
        for key, label in (("niche", "нишу"), ("city", "город")):
            value = raw.get(key)
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
                raise AppError(f"Укажи {label} (до 80 символов).")
            value = " ".join(value.split())
            if not any(char.isalnum() for char in value):
                raise AppError(f"Укажи {label}.")
            values[key] = value
        limit = raw.get("limit")
        if type(limit) is not int or not 1 <= limit <= 50:
            raise AppError("Количество должно быть от 1 до 50.")
        selected = raw.get("contacts")
        if not isinstance(selected, list) or not all(isinstance(item, str) and item in CONTACTS for item in selected):
            raise AppError("Выбери контакты из списка.")
        mode = raw.get("match", "any")
        source = raw.get("source", "osm")
        if mode not in ("any", "all") or source not in ("osm", "yandex", "demo"):
            raise AppError("Некорректный режим поиска.")
        if not isinstance(raw.get("noWebsite", False), bool):
            raise AppError("Некорректный фильтр сайта.")
        values["city"] = canonical_city(values["city"])
        return cls(**values, limit=limit, contacts=tuple(dict.fromkeys(selected)), match=mode,
                   no_website=raw.get("noWebsite", False), source=source,
                   bounds=map_bounds(raw.get("mapsUrl", "")))


@dataclass
class Export:
    rows: list
    niche: str
    city: str
    expires: float


def store_export(search, rows):
    with EXPORT_LOCK:
        now = time.monotonic()
        for token in list(EXPORTS):
            if EXPORTS[token].expires <= now:
                del EXPORTS[token]
        if len(EXPORTS) >= 12:
            del EXPORTS[next(iter(EXPORTS))]
        token = secrets.token_urlsafe(24)
        EXPORTS[token] = Export(rows, search.niche, search.city, now + 3600)
        return token


def get_export(token):
    if not isinstance(token, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{32}", token):
        raise AppError("Запусти поиск перед выгрузкой.", 400)
    with EXPORT_LOCK:
        batch = EXPORTS.get(token)
        if batch and batch.expires > time.monotonic():
            return batch
    raise AppError("Выдача истекла. Запусти поиск ещё раз.", 404)


def map_bounds(value):
    if not isinstance(value, str) or len(value) > 1600:
        raise AppError("Нужна полная ссылка на область в Яндекс Картах.")
    if not value.strip():
        return None
    try:
        parsed = urlsplit(value.strip())
        query = parse_qs(parsed.query, max_num_fields=50)
        if (parsed.scheme != "https" or parsed.netloc not in ("yandex.ru", "www.yandex.ru", "yandex.com")
                or not parsed.path.startswith("/maps/")):
            raise ValueError
        lon, lat = map(float, query["ll"][0].split(","))
        zoom = float(query["z"][0])
        if not (-179 <= lon <= 179 and -80 <= lat <= 80 and 10 <= zoom <= 21):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise AppError("Скопируй полный адрес из браузера с параметрами ll и z. Приблизь карту до города или района.")
    # Approximate viewport around the shared centre; zoom is a map scale, not a boundary.
    span = 0.19 * 2 ** (12 - zoom)
    return lat - span * .55, lon - span, lat + span * .55, lon + span


def fetch_json(url, source, form=None):
    headers = {"User-Agent": "1mind-Local-Places/1.0", "Accept": "application/json"}
    request = Request(url, headers=headers, data=urlencode(form).encode() if form is not None else None)
    opener = build_opener(NoRedirect())
    for attempt in range(2):
        try:
            with opener.open(request, timeout=24 if source == "OpenStreetMap" else 10) as response:
                body = response.read(4_000_001)
            if len(body) > 4_000_000:
                raise AppError("Источник вернул слишком много данных. Сузь область поиска.", 502)
            result = json.loads(body)
            if not isinstance(result, dict):
                raise ValueError
            return result
        except HTTPError as exc:
            status = exc.code
            retry_after = exc.headers.get("Retry-After", "")
            exc.close()
            LOG.warning("%s: HTTP %s", source, status)
            if status in (401, 403) and source == "Яндекс":
                raise AppError("Яндекс не принял ключ. Проверь доступ к API Поиска по организациям.", 502)
            if status == 429:
                later = f" примерно через {int(retry_after)} сек." if retry_after.isascii() and retry_after.isdigit() and len(retry_after) <= 6 else " чуть позже."
                raise AppError(f"{source} ограничил запросы. Повтори{later}", 429)
            if source == "Яндекс" and not attempt and 500 <= status < 600:
                time.sleep(0.5)
                continue
        except (URLError, TimeoutError, OSError) as exc:
            LOG.warning("%s: %s", source, type(exc).__name__)
            break
        except (ValueError, UnicodeError):
            raise AppError(f"{source} вернул неожиданный ответ.", 502)
    raise AppError(f"Не удалось получить ответ от источника «{source}». Проверь интернет или повтори поиск позже.", 502)


def map_link(name, address, point=None, identifier=None):
    if identifier and re.fullmatch(r"[0-9]{1,24}", str(identifier)):
        return f"https://yandex.ru/maps/org/{identifier}/"
    params = {"text": " ".join(filter(None, (name, address)))}
    if point:
        params.update(ll=f"{point[0]:.6f},{point[1]:.6f}", z=17)
    return "https://yandex.ru/maps/?" + urlencode(params)


def web_url(value):
    value = value.strip()
    if not value or any(char.isspace() for char in value):
        return None
    try:
        parsed = urlsplit(value if "://" in value else "https://" + value)
        if parsed.scheme in ("https", "http") and parsed.hostname and "." in parsed.hostname and not parsed.username:
            return parsed
    except ValueError:
        pass
    return None


def mobile_number(value):
    if not re.fullmatch(r"[0-9\s()+.\-]+", value):
        return None
    digits = re.sub(r"\D", "", value)
    if re.fullmatch(r"[78]9[0-9]{9}", digits):
        return "+7" + digits[1:]
    if re.fullmatch(r"9[0-9]{9}", digits):
        return "+7" + digits
    return None


def messenger(value, kind, tagged=False):
    value = value.strip()
    parsed = web_url(value)
    if kind == "telegram":
        if parsed and parsed.hostname in ("t.me", "www.t.me", "telegram.me", "www.telegram.me"):
            handle = parsed.path.strip("/")
        elif tagged:
            handle = mobile_number(value) or value.removeprefix("@")
        else:
            return None
        if re.fullmatch(r"(?:[a-zA-Z][a-zA-Z0-9_]{3,31}|\+[0-9]{8,15}|\+[a-zA-Z0-9_-]{8,64}|joinchat/[a-zA-Z0-9_-]{8,64})", handle):
            if handle.lower() not in ("share", "proxy", "login", "socks"):
                return "https://t.me/" + handle
    elif kind == "whatsapp":
        if (parsed and parsed.hostname in ("api.whatsapp.com", "web.whatsapp.com", "whatsapp.com", "www.whatsapp.com")
                and parsed.path.rstrip("/") == "/send"):
            phone = parse_qs(parsed.query).get("phone", [""])[0]
        elif parsed and parsed.hostname == "wa.me":
            phone = parsed.path.strip("/")
        elif tagged:
            phone = value
        else:
            return None
        if re.fullmatch(r"[0-9\s()+.\-]+", phone):
            digits = (mobile_number(phone) or re.sub(r"\D", "", phone)).removeprefix("+")
            if re.fullmatch(r"[1-9][0-9]{7,14}", digits):
                return "https://wa.me/" + digits
    return None


def values(tags, keys):
    return [part.strip() for key in keys if isinstance(tags.get(key), str)
            for part in tags[key].split(";") if part.strip()]


def make_row(name, address, websites, phones, social, maps):
    contacts = {kind: [] for kind in sorted(CONTACTS)}
    for value in phones:
        number = mobile_number(value)
        if number and number not in contacts["mobile"]:
            contacts["mobile"].append(number)
    for kind in SOCIAL_KEYS:
        for value, tagged in [(item, True) for item in social.get(kind, [])] + [(item, False) for item in websites]:
            link = messenger(value, kind, tagged)
            if link and link not in contacts[kind]:
                contacts[kind].append(link)
    sites = [parsed.geturl() for website in websites if (parsed := web_url(website))
             and parsed.hostname not in ("t.me", "www.t.me", "telegram.me", "www.telegram.me",
                                         "wa.me", "api.whatsapp.com", "web.whatsapp.com",
                                         "whatsapp.com", "www.whatsapp.com", "chat.whatsapp.com",
                                         "vk.com", "www.vk.com", "ok.ru", "instagram.com", "www.instagram.com")]
    return {"name": name, "address": address, "contacts": contacts,
            "maps": maps, "website": sites[0] if sites else None}


def osm_row(item, city):
    tags = item.get("tags", {})
    name = tags.get("name:ru") or tags.get("name") or tags.get("brand")
    if not name or not name.strip():
        return None
    street = tags.get("addr:street") or tags.get("addr:place", "")
    location = " ".join(filter(None, (street, tags.get("addr:housenumber"))))
    address = tags.get("addr:full") or ", ".join(filter(None, (tags.get("addr:city", city), location)))
    center = item.get("center", item)
    point = (center["lon"], center["lat"]) if "lon" in center and "lat" in center else None
    return make_row(name, address, values(tags, WEBSITE_KEYS), values(tags, PHONE_KEYS),
                    {key: values(tags, fields) for key, fields in SOCIAL_KEYS.items()},
                    map_link(name, address, point))


@dataclass(frozen=True)
class OsmScope:
    bounds: tuple | None
    area_id: int | None
    longitude: float | None
    label: str


def overpass_scope(search):
    if search.bounds:
        _, west, _, east = search.bounds
        return OsmScope(search.bounds, None, (west + east) / 2, "map")
    place = lookup_city(search.city)
    if area_id := OSM_CITY_AREAS.get(city_key(search.city)):
        return OsmScope(None, area_id, place[1] if place else None, "boundary")
    if place:
        return OsmScope(city_bounds(place), None, place[1], "near-city")
    return OsmScope(None, None, None, "boundary")


def overpass_query(search, scope=None):
    scope = scope or overpass_scope(search)
    quote = lambda value: json.dumps(value, ensure_ascii=False)
    niche = search.niche.lower()
    category = ALIASES.get(niche, niche)
    if scope.bounds:
        area = "(" + ",".join(f"{coord:.7f}" for coord in scope.bounds) + ")"
        setup = ""
    elif scope.area_id:
        setup = f"area({scope.area_id})->.city;.city out count;"
        area = "(area.city)"
    else:
        city_names = dict.fromkeys((search.city, search.city.title()))
        filters = "".join(f'area["{tag}"={quote(city)}]["boundary"="administrative"];'
                          for tag in ("name", "name:ru") for city in city_names)
        setup = f"({filters})->.city;.city out count;"
        area = "(area.city)"
    selectors = [f"[{quote(key)}={quote(value)}]" for key, value in OSM_TAGS.get(category, ())]
    if category == "барбершоп":
        selectors.append('["shop"="hairdresser"]["name"~"барбершоп|barber",i]')
    elif not selectors:
        term = "|".join(escape_ere(name) for name in dict.fromkeys((search.niche, search.niche.lower())))
        selectors.append(f'["name"~{quote(term)},i][~"^(shop|amenity|office|leisure|healthcare|craft|tourism)$"~"."]')
    queries = "".join(f"nwr{selector}{area};" for selector in selectors)
    if category == "детейлинг":
        car_types = ('["amenity"="car_wash"]', '["shop"="car_repair"]', '["shop"="car_accessories"]')
        setup += "(" + "".join(f"nwr{selector}{area};" for selector in car_types) + ")->.cars;"
        detailing = '(детейлинг|Детейлинг|ДЕТЕЙЛИНГ|detailing)'
        queries += "".join(f'nwr.cars["{key}"~"{detailing}",i];' for key in ("name", "name:ru", "description"))
    social_filters = overpass_social_filters(search)
    if social_filters and len(selectors) == 1 and category != "детейлинг":
        queries = "".join(f"nwr{selectors[0]}{filter_}{area};" for filter_ in social_filters)
    elif social_filters:
        setup += f"({queries})->.places;"
        queries = "".join(f"nwr.places{filter_};" for filter_ in social_filters)
    return f"[out:json][timeout:16];{setup}({queries});out center 600;"


def overpass_social_filters(search):
    """Include explicit messenger contacts before the provider applies its result cap."""
    social = [kind for kind in SOCIAL_KEYS if kind in search.contacts]
    if not social or (search.match == "any" and "mobile" in search.contacts):
        return []
    if search.match == "all":
        # A match for one required messenger is necessary. Validate the rest locally.
        social = social[:1]
    tags = dict.fromkeys(tag for kind in social for tag in SOCIAL_KEYS[kind])
    patterns = "|".join(SOCIAL_URL_PATTERNS[kind] for kind in social)
    return [f'["{tag}"]' for tag in tags] + [
        f'["{tag}"~"{patterns}",i]' for tag in WEBSITE_KEYS
    ]


def escape_ere(value):
    return re.sub(r"([.\[\]\\*+?^$${}()|])", r"\\\1", value)


def request_overpass(endpoint, query, post=False):
    separator = "&" if "?" in endpoint else "?"
    params = {"data": query}
    if post:
        result = fetch_json(endpoint, "OpenStreetMap", params)
    else:
        result = fetch_json(endpoint + separator + urlencode(params), "OpenStreetMap")
    if result.get("remark") or not isinstance(result.get("elements"), list):
        raise AppError("OpenStreetMap не завершил поиск. Попробуй сузить область или повторить позже.", 503)
    return result["elements"]


def covered_scope(elements, scope):
    return scope.bounds is not None or any(
        item.get("type") == "count" and str(item.get("tags", {}).get("areas", "0")) != "0"
        for item in elements
    )


def records_in(elements):
    return [item for item in elements if item.get("type") != "count"]


def query_osm(search, scope):
    custom = os.getenv("ONE_MIND_OVERPASS_URL")
    asian = scope.longitude is not None and scope.longitude >= 46
    regional = OVERPASS_ASIA if asian else OVERPASS
    alternate = OVERPASS if asian else OVERPASS_ASIA
    endpoint = custom or regional
    global_fallback = os.getenv("ONE_MIND_OVERPASS_FALLBACK_URL", "" if custom else OVERPASS_FALLBACK)
    query = overpass_query(search, scope)
    cache_key = endpoint, query
    with OVERPASS_CACHE_LOCK:
        cached = OVERPASS_CACHE.get(cache_key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        OVERPASS_CACHE.pop(cache_key, None)
    try:
        elements = request_overpass(endpoint, query)
    except AppError as error:
        if not global_fallback or global_fallback == endpoint or error.status not in (502, 503, 504):
            raise
        LOG.info("Retrying OpenStreetMap search on secondary Overpass endpoint")
        try:
            elements = request_overpass(global_fallback, query, post=True)
        except AppError as retry_error:
            if retry_error.status == 429:
                raise
            raise AppError("Серверы OpenStreetMap не завершили поиск. Попробуй повторить или сузить область.", 503) from None
    else:
        # Near the regional split, one mirror can return a successful but empty response.
        border = scope.bounds and scope.longitude is not None and 42 <= scope.longitude <= 54
        if not custom and (not covered_scope(elements, scope) or (border and not records_in(elements))):
            try:
                other = request_overpass(alternate, query)
            except AppError:
                if not covered_scope(elements, scope) or border:
                    raise
            else:
                if records_in(other) or not covered_scope(elements, scope):
                    elements = other
    if not covered_scope(elements, scope):
        if scope.area_id:
            raise AppError("Источник не загрузил границы города. Повтори поиск или задай область ссылкой на карту.", 503)
        raise AppError("Город не распознан. Проверь название или задай область ссылкой на Яндекс Карты.", 422)
    records = records_in(elements)
    if records:
        with OVERPASS_CACHE_LOCK:
            OVERPASS_CACHE[cache_key] = time.monotonic() + 300, records
            OVERPASS_CACHE.move_to_end(cache_key)
            while len(OVERPASS_CACHE) > 16:
                OVERPASS_CACHE.popitem(last=False)
    return records


def overpass_rows(search):
    scope = overpass_scope(search)
    for item in query_osm(search, scope):
        if row := osm_row(item, "" if scope.label != "boundary" else search.city):
            yield row


def yandex_row(feature):
    meta = feature.get("properties", {}).get("CompanyMetaData", {})
    name = meta.get("name")
    if not name:
        return None
    address = meta.get("address") or meta.get("Address", {}).get("formatted", "")
    phones = [value["formatted"] for value in meta.get("Phones", [])
              if value.get("type") == "phone" and isinstance(value.get("formatted"), str)]
    return make_row(name, address, [meta["url"]] if isinstance(meta.get("url"), str) else [], phones, {},
                    map_link(name, address, identifier=meta.get("id")))


def yandex_rows(search):
    key = os.getenv("YANDEX_MAPS_API_KEY", "").strip()
    if not key:
        raise AppError("Для поиска по каталогу Яндекса нужен ключ API. Выбери OpenStreetMap или добавь ключ по инструкции.")
    params = {"apikey": key, "text": f"{search.niche}, {search.city}", "lang": "ru_RU",
              "type": "biz", "results": min(search.limit, 50) if not search.contacts and not search.no_website else 50}
    if search.bounds:
        south, west, north, east = search.bounds
        params.update(bbox=f"{west:.7f},{south:.7f}~{east:.7f},{north:.7f}", rspn=1)
    for page in range(3 if search.contacts or search.no_website else 1):
        params["skip"] = page * params["results"]
        result = fetch_json(YANDEX + "?" + urlencode(params), "Яндекс")
        features = result.get("features")
        if not isinstance(features, list):
            raise AppError("Яндекс вернул ответ без списка организаций.", 502)
        for feature in features:
            if row := yandex_row(feature):
                yield row
        if len(features) < params["results"]:
            break


def demo_rows(search):
    examples = json.loads((ROOT / "demo.json").read_text(encoding="utf-8"))
    query = ALIASES.get(search.niche.lower(), search.niche.lower())
    for tags in examples:
        if search.city.casefold() == "москва" and any(query in term for term in tags["niches"]):
            yield osm_row({"tags": tags}, "Москва")


def search_rows(search):
    rows = []
    seen = set()
    checked = 0
    excluded_by_website = 0
    caution = None
    provider = {"osm": overpass_rows, "yandex": yandex_rows, "demo": demo_rows}[search.source]
    try:
        for row in provider(search):
            key = (row["name"].casefold(), row["address"].casefold(), row["maps"] if row["address"] == search.city else "")
            if key in seen:
                continue
            seen.add(key)
            checked += 1
            present = [bool(row["contacts"][kind]) for kind in search.contacts]
            contact_match = not present or (all(present) if search.match == "all" else any(present))
            if contact_match:
                if search.no_website and row["website"]:
                    excluded_by_website += 1
                else:
                    rows.append(row)
            if len(rows) >= search.limit:
                break
    except AppError as error:
        if not rows:
            raise
        caution = str(error)
    return {"rows": rows, "checked": checked, "excludedByWebsite": excluded_by_website,
            "limit": search.limit, "source": search.source, "caution": caution, "city": search.city,
            "areaMode": overpass_scope(search).label if search.source == "osm" else None}


def json_response(status, data, headers=()):
    return status, json.dumps(data, ensure_ascii=False).encode(), "application/json", headers


def handle_search(environ):
    if environ.get("CONTENT_TYPE", "").partition(";")[0].strip().lower() != "application/json":
        raise AppError("Ожидается запрос JSON.", 415)
    try:
        length = int(environ.get("CONTENT_LENGTH") or "0")
        if not 0 < length <= 8192:
            raise AppError("Запрос пустой или слишком большой.", 413)
        raw = json.loads(environ["wsgi.input"].read(length))
    except (ValueError, UnicodeError):
        raise AppError("Не удалось прочитать запрос.")
    search = Search.parse(raw)
    if not SEARCH_LOCK.acquire(blocking=False):
        raise AppError("Поиск уже выполняется. Дождись результатов.", 429)
    try:
        result = search_rows(search)
    finally:
        SEARCH_LOCK.release()
    if result["rows"] and search.source == "osm":
        result["exportId"] = store_export(search, result["rows"])
    return json_response(200, result)


def dispatch(environ, expected_origin, credentials):
    method = environ["REQUEST_METHOD"]
    path = environ["PATH_INFO"] or "/"
    if method in ("GET", "HEAD") and path == "/api/health":
        return json_response(200, {"app": "1mind-parser"})
    if credentials is not None:
        scheme, _, supplied = environ.get("HTTP_AUTHORIZATION", "").partition(" ")
        if scheme.lower() != "basic" or not hmac.compare_digest(supplied.encode("utf-8"), credentials):
            return json_response(401, {"error": "Войди, чтобы открыть парсер."},
                                 [("WWW-Authenticate", 'Basic realm="1mind", charset="UTF-8"')])
    if method in ("GET", "HEAD"):
        if path.startswith("/api/export/"):
            batch = get_export(path.removeprefix("/api/export/"))
            workbook = locations_workbook(batch.rows, batch.niche, batch.city)
            return 200, workbook, WORKBOOK_MIME, [("Content-Disposition", f'attachment; filename="{WORKBOOK_NAME}"')]
        if path in PAGES:
            filename, mime = PAGES[path]
            return 200, (ROOT / filename).read_bytes(), mime, []
    elif method == "POST" and path == "/api/search":
        if environ.get("HTTP_ORIGIN") not in (None, expected_origin):
            raise AppError("Запусти поиск со страницы парсера.", 403)
        return handle_search(environ)
    raise AppError("Страница не найдена.", 404)


def make_application(public_urls=(), password=None):
    origins = {urlsplit(url).netloc.lower(): url for url in public_urls}
    credentials = base64.b64encode(("1mind:" + password).encode()) if password else None
    if origins and credentials is None:
        raise ValueError("A site password is required for hosted mode")

    def application(environ, start_response):
        host = environ.get("HTTP_HOST", "").lower()
        port = environ.get("SERVER_PORT")
        expected_origin = origins.get(host) if origins else f"http://{host}" if host in (f"{HOST}:{port}", f"localhost:{port}") else None
        try:
            if expected_origin is None:
                raise AppError("Открой парсер по его адресу.", 403)
            status, body, mime, extra = dispatch(environ, expected_origin, credentials)
        except AppError as error:
            status, body, mime, extra = json_response(error.status, {"error": str(error)})
        except Exception as error:
            LOG.error("Request failed: %s", type(error).__name__)
            status, body, mime, extra = json_response(500, {"error": "Парсер не смог обработать запрос."})
        content_type = mime + "; charset=utf-8" if mime.startswith("text/") or mime == "application/json" else mime
        headers = [
            ("Content-Type", content_type),
            ("Content-Length", str(len(body))),
            ("Cache-Control", "no-store"),
            ("X-Content-Type-Options", "nosniff"),
            ("Referrer-Policy", "no-referrer"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
            *extra,
        ]
        start_response(f"{status} {HTTPStatus(status).phrase}", headers)
        return [b"" if environ["REQUEST_METHOD"] == "HEAD" else body]

    return application


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format_string, *args):
        pass


def is_running(address):
    try:
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(address + "api/health", timeout=2) as response:
            return json.loads(response.read(256)) == {"app": "1mind-parser"}
    except (OSError, ValueError):
        return False


def main():
    parser = argparse.ArgumentParser(description="1mind — поиск заведений")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--open", action="store_true", help="открыть браузер после запуска")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    address = f"http://{HOST}:{args.port}/"
    if args.open and is_running(address):
        print(f"1mind: {address}", flush=True)
        webbrowser.open(address)
        return
    try:
        server = make_server(HOST, args.port, make_application(), LocalServer, QuietHandler)
    except OSError as error:
        if error.errno != errno.EADDRINUSE and getattr(error, "winerror", None) != 10048:
            raise
        if not is_running(address):
            parser.exit(1, f"1mind: port {args.port} is already in use. Try --port 8767.\n")
        print(f"1mind: {address}", flush=True)
        if args.open:
            webbrowser.open(address)
        return
    with server:
        address = f"http://{HOST}:{server.server_port}/"
        print(f"1mind: {address}", flush=True)
        if args.open:
            threading.Thread(target=webbrowser.open, args=(address,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
