from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from olly.datetime_utils import normalize_source_datetime
from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.normalization import normalize_district
from olly.parsing import extract_bedrooms, parse_query
from olly.sources.komo import FEATURE_PATTERNS
from olly.sources.telegram import _looks_like_broker


BASE_URL = "https://www.yad2.co.il"
HEBREW_PARKING_PATTERN = re.compile(r"\b(?:חניה|חנייה|חניון|חניות|חניות? בטאבו|חניה כפולה|חנייה כפולה)\b")
TEXT_FIELDS = (
    "text",
    "description",
    "listingdescription",
    "description_text",
    "body",
    "content",
    "summary",
    "details",
    "additional_info",
)
TITLE_FIELDS = ("title", "headline", "address", "asset_name")
URL_FIELDS = ("url", "link", "permalink", "ad_url", "listing_url")
ID_FIELDS = ("id", "external_id", "item_id", "listing_id", "listingid", "ad_id", "token")
PRICE_FIELDS = ("price", "price_value", "rent_price")
ROOMS_FIELDS = ("rooms", "rooms_count", "room_count")
BEDROOMS_FIELDS = ("bedrooms", "bedroom_count", "bedrooms_count")
CITY_FIELDS = ("city", "cityhebrew", "city_name")
DISTRICT_FIELDS = ("district", "neighborhood", "neighbourhood", "area", "hood")
STREET_FIELDS = ("street", "streetname", "street_name")
AREA_FIELDS = ("area_sqm", "areasqm", "sqm", "square_meters", "squaremeters", "size", "meter")
FLOOR_FIELDS = ("floor", "floor_number")
TOTAL_FLOORS_FIELDS = ("total_floors", "totalfloors", "floors_total", "building_floors")
PHOTO_FIELDS = ("photo_url", "image_url", "thumbnail", "cover_image", "coverimage")
PHOTO_LIST_FIELDS = ("photo_urls", "image_urls", "imageurls", "images", "photos", "pictures")
ENTRY_DATE_FIELDS = ("entry_date", "available_from", "entrance_date", "entrancedate")
SOURCE_POSTED_FIELDS = (
    "source_posted_at",
    "publishedat",
    "published_at",
    "updatedat",
    "updated_at",
    "createdat",
    "created_at",
    "fetchedat",
    "scrapedat",
)
BROKER_FIELDS = ("is_broker", "has_agent", "hasagent", "broker", "agency", "is_agency")


class Yad2JsonSource:
    name = "yad2"

    def __init__(self, import_path: Path) -> None:
        self.import_path = import_path

    def fetch_listings(self) -> list[Listing]:
        listings: list[Listing] = []
        for path in _resolve_json_paths(self.import_path):
            listings.extend(_read_yad2_json(path))
        return listings


def _resolve_json_paths(import_path: Path) -> list[Path]:
    path = import_path.expanduser()
    if path.is_file():
        return [path]
    if not path.exists():
        return []
    return sorted(candidate for candidate in path.glob("*.json") if candidate.is_file())


def _read_yad2_json(path: Path) -> list[Listing]:
    with path.open("r", encoding="utf-8") as json_file:
        payload = json.load(json_file)

    items = _extract_listing_items(payload)
    listings: list[Listing] = []
    for index, item in enumerate(items, start=1):
        listing = _item_to_listing(item, source_file=path, index=index)
        if listing:
            listings.append(listing)
    return listings


def _extract_listing_items(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []

    for key in ("listings", "items", "results", "data", "ads", "apartments", "records"):
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = _extract_listing_items(value)
            if nested:
                return nested

    return [payload] if _looks_like_listing(payload) else []


def _looks_like_listing(item: dict[str, Any]) -> bool:
    row = _flatten_item(item)
    return bool(_first_value(row, URL_FIELDS) or _first_value(row, ID_FIELDS) or _first_value(row, TEXT_FIELDS))


def _item_to_listing(item: dict[str, Any], source_file: Path, index: int) -> Listing | None:
    row = _flatten_item(item)
    text = _first_value(row, TEXT_FIELDS)
    title = _first_value(row, TITLE_FIELDS)
    url = _normalize_url(_first_value(row, URL_FIELDS))
    external_id = _first_value(row, ID_FIELDS)
    if not external_id and "adnumber" in row:
        # The search URL actor returns a numeric ad number. Use the same URL token as Swerve.
        token = re.fullmatch(r"/item/([a-z0-9]+)", urlsplit(url).path)
        if token:
            external_id = token[1]

    if not text:
        text = _build_text_from_fields(row)
    if not text and not title:
        return None

    raw_text = _clean_text("\n".join(part for part in (title, text) if part))
    if _looks_like_parking_listing(raw_text):
        return None

    parsed = parse_query(raw_text)
    photo_urls = _extract_photo_urls(row)
    external_id = external_id or _fallback_external_id(url=url, text=raw_text, source_file=source_file, index=index)
    url = url or f"yad2-json://{source_file.name}#{index}"
    city_value = _first_value(row, CITY_FIELDS) or parsed.city
    city = normalize_location_text(city_value).city if city_value else None
    district = _normalize_yad2_district(_first_value(row, DISTRICT_FIELDS) or parsed.district)
    street = _first_value(row, STREET_FIELDS)
    address_number = _first_value(row, ("addressnumber", "address_number", "housenumber", "house_number"))
    if street and re.fullmatch(r"[1-9]\d*[א-תa-zA-Z]?", address_number) and not re.search(r"\d+[א-תa-zA-Z]?$", street):
        street = f"{street} {address_number}"
    normalized_location = normalize_location_text(
        "\n".join(
            part
            for part in (
                _first_value(row, DISTRICT_FIELDS),
                _first_value(row, CITY_FIELDS),
                street,
                raw_text,
            )
            if part
        ),
        city_hint=city,
    )
    location_conflict = bool(city and normalized_location.city and normalized_location.city != city)
    if location_conflict:
        normalized_location = normalize_location_text(city)
    else:
        city = normalized_location.city or city
        district = normalized_location.district or district
    area_sqm = _first_float(row, AREA_FIELDS) or _extract_area_sqm(raw_text)
    bedrooms = _first_float(row, BEDROOMS_FIELDS) or extract_bedrooms(raw_text)

    return Listing(
        source="yad2",
        external_id=external_id,
        url=url,
        photo_url=photo_urls[0] if photo_urls else None,
        title=title or _build_title(raw_text, external_id),
        location=_join_location(street=street, district=district, city=city),
        city=city,
        district=district,
        neighborhood=normalized_location.neighborhood or (None if location_conflict else parsed.neighborhood),
        location_city_id=normalized_location.city_id or (None if location_conflict else parsed.location_city_id),
        location_district_id=normalized_location.district_id or (None if location_conflict else parsed.location_district_id),
        location_neighborhood_id=normalized_location.neighborhood_id or (None if location_conflict else parsed.location_neighborhood_id),
        price=_first_int(row, PRICE_FIELDS) or parsed.max_price,
        rooms=_first_float(row, ROOMS_FIELDS) or ((bedrooms + 1) if bedrooms is not None else parsed.rooms),
        bedrooms=bedrooms,
        is_broker=_first_bool(row, BROKER_FIELDS) or _looks_like_broker(raw_text),
        summary=text or title or "Yad2 listing",
        raw_text=raw_text,
        photo_count=len(photo_urls),
        photo_urls=photo_urls,
        street=street,
        area_sqm=area_sqm,
        floor=_first_int(row, FLOOR_FIELDS),
        total_floors=_first_int(row, TOTAL_FLOORS_FIELDS),
        entry_date=_first_value(row, ENTRY_DATE_FIELDS) or parsed.entry_date,
        source_posted_at=_source_posted_at(row),
        features=_extract_structured_features(row, raw_text),
    )


def _source_posted_at(row: dict[str, str]) -> str | None:
    if "adnumber" not in row:
        return normalize_source_datetime(_first_value(row, SOURCE_POSTED_FIELDS))
    updated = row.get("updatedat", "")
    date_match = re.fullmatch(r"עודכן ב[ -]?(\d{2}/\d{2}/\d{4})", updated)
    if date_match:
        return normalize_source_datetime(date_match[1])
    if updated == "עודכן היום" and row.get("scrapedat"):
        try:
            scraped = datetime.fromisoformat(row["scrapedat"].replace("Z", "+00:00"))
            return normalize_source_datetime(scraped.astimezone(ZoneInfo("Asia/Jerusalem")).date().isoformat())
        except ValueError:
            pass
    return normalize_source_datetime(row.get("dateadded"))


def _flatten_item(item: dict[str, Any]) -> dict[str, str]:
    flattened: dict[str, str] = {}

    def visit(value: Any, prefix: str = "") -> None:
        if value is None:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                normalized_key = _normalize_field_name(str(key))
                visit(child, f"{prefix}_{normalized_key}" if prefix else normalized_key)
            return
        if isinstance(value, list):
            if all(not isinstance(child, (dict, list)) for child in value):
                flattened[prefix] = "\n".join(_clean_text(str(child)) for child in value if str(child).strip())
            else:
                for index, child in enumerate(value):
                    visit(child, f"{prefix}_{index}" if prefix else str(index))
            return
        if prefix:
            flattened[prefix] = _clean_text(str(value))

    visit(item)
    return flattened


def _normalize_field_name(value: str) -> str:
    return re.sub(r"[^0-9a-zA-Zא-ת]+", "_", value.strip().lower()).strip("_")


def _clean_text(value: str) -> str:
    text = value.replace("\r", "\n").strip()
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _first_value(row: dict[str, str], fields: Iterable[str]) -> str:
    for field in fields:
        for key in (field,):
            value = row.get(key, "")
            if value:
                return value
        suffix = f"_{field}"
        for key, value in row.items():
            if key.endswith(suffix) and value:
                return value
    return ""


def _first_int(row: dict[str, str], fields: Iterable[str]) -> int | None:
    value = _first_value(row, fields)
    if not value:
        return None
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def _first_float(row: dict[str, str], fields: Iterable[str]) -> float | None:
    value = _first_value(row, fields)
    if not value:
        return None
    match = re.search(r"\d+(?:[.,]\d+)?", value)
    if not match:
        return None
    try:
        return float(match.group(0).replace(",", "."))
    except ValueError:
        return None


def _first_bool(row: dict[str, str], fields: Iterable[str]) -> bool:
    value = _first_value(row, fields).strip().lower()
    return value in {"1", "true", "yes", "y", "כן", "מתיווך"}


def _extract_area_sqm(value: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*מ[\"״']?ר", value)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", "."))
    except ValueError:
        return None


def _looks_like_parking_listing(value: str) -> bool:
    text = value.strip()
    return bool(re.search(r"^(?:חניה|חניון)\b", text))


def _normalize_yad2_district(value: str | None) -> str | None:
    if not value:
        return None

    normalized = normalize_district(value)
    if normalized:
        return normalized

    for part in re.split(r"[,/|]+", value):
        normalized = normalize_district(part)
        if normalized:
            return normalized

    lowered = value.strip().lower()
    partial_aliases = (
        ("הצפון הישן", "Старый Север"),
        ("נווה שאנן", "Неве-Шаанан"),
        ("נווה צדק", "Неве-Цедек"),
        ("נוה צדק", "Неве-Цедек"),
        ("פלורנטין", "Флорентин"),
        ("ביצרון", "Бицарон"),
        ("יפו", "Яффо"),
        ("בבלי", "Бавли"),
        ("יד אליהו", "Яд-Элиягу"),
        ("קרית שלום", "Кирьят-Шалом"),
        ("קריית שלום", "Кирьят-Шалом"),
        ("התקוה", "Ха-Тиква"),
    )
    for alias, label in partial_aliases:
        if alias in lowered:
            return label

    return None


def _extract_photo_urls(row: dict[str, str]) -> list[str]:
    urls: list[str] = []
    first_photo = _first_value(row, PHOTO_FIELDS)
    if first_photo:
        urls.append(_normalize_url(first_photo))
    photo_list = _first_value(row, PHOTO_LIST_FIELDS)
    if photo_list:
        urls.extend(_normalize_url(item.strip()) for item in re.split(r"[,;\n|]+", photo_list) if item.strip())
    return _unique([url for url in urls if url])


def _normalize_url(value: str) -> str:
    if not value:
        return ""
    if value.startswith("//"):
        return f"https:{value}"
    if value.startswith("/"):
        return urljoin(BASE_URL, value)
    return value


def _build_text_from_fields(row: dict[str, str]) -> str:
    parts = [
        _first_value(row, PRICE_FIELDS),
        _first_value(row, ROOMS_FIELDS),
        _first_value(row, AREA_FIELDS),
        _first_value(row, CITY_FIELDS),
        _first_value(row, DISTRICT_FIELDS),
        _first_value(row, STREET_FIELDS),
    ]
    return _clean_text("\n".join(part for part in parts if part))


def _build_title(text: str, external_id: str) -> str:
    first_line = text.splitlines()[0] if text.splitlines() else ""
    return first_line[:90].strip() or f"Yad2 listing {external_id}"


def _join_location(street: str, district: str, city: str) -> str | None:
    parts = [part for part in (street, district, city) if part]
    return ", ".join(parts) if parts else None


def _fallback_external_id(url: str, text: str, source_file: Path, index: int) -> str:
    if url:
        return url
    digest = hashlib.sha1(f"{source_file.name}#{index}\n{text}".encode("utf-8")).hexdigest()[:16]
    return digest


def _extract_features(text: str) -> list[str]:
    found: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(text) and label not in found:
            found.append(label)
    if HEBREW_PARKING_PATTERN.search(text) and "парковка" not in found:
        found.append("парковка")
    return found


def _extract_structured_features(row: dict[str, str], text: str) -> list[str]:
    features = _extract_features(text)
    # Enriched Apify flags are more precise than mentions in free text (which
    # may describe a nearby building or explicitly say an amenity is absent).
    for label, fields in (
        ("мамад", ("hassecureroom", "has_secure_room")),
        ("лифт", ("haselevator", "has_elevator")),
        ("балкон", ("hasbalcony", "has_balcony")),
        ("парковка", ("hasparking", "has_parking")),
    ):
        value = _first_value(row, fields).strip().lower()
        if value in {"true", "1", "yes"} and label not in features:
            features.append(label)
        elif value in {"false", "0", "no"}:
            features = [feature for feature in features if feature != label]
    return features


def _unique(values: list[str]) -> list[str]:
    unique_values: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        unique_values.append(value)
        seen.add(value)
    return unique_values
