from __future__ import annotations

import html
import json
import re
import defusedxml.ElementTree as ET
from typing import Any

import requests

from olly.datetime_utils import normalize_source_datetime
from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.sources.komo import DEFAULT_HEADERS, FEATURE_PATTERNS


DEFAULT_SITEMAP_URL = "https://www.onmap.co.il/sitemap-rent-ru.xml"
RESIDENTIAL_URL_MARKERS = (
    "/apartment-for-rent-",
    "/gardenapartment-for-rent-",
    "/penthouse-for-rent-",
    "/house-for-rent-",
    "/cottage-for-rent-",
    "/duplex-for-rent-",
    "/studio-for-rent-",
)
COMMERCIAL_URL_MARKERS = (
    "/office-for-rent-",
    "/coworkingspace-for-rent-",
    "/store-for-rent-",
    "/warehouse-for-rent-",
)
PROPERTY_TYPE_LABELS = {
    "apartment": "квартира",
    "garden_apartment": "квартира с садом",
    "penthouse": "пентхаус",
    "house": "дом",
    "cottage": "коттедж",
    "duplex": "дуплекс",
    "studio": "студия",
}
COMMODITY_LABELS = {
    "parking": "парковка",
    "elevator": "лифт",
    "air_conditioner": "кондиционер",
    "air_conditioning": "кондиционер",
    "balcony": "балкон",
    "safe_room": "мамад",
    "mamad": "мамад",
    "shelter": "мамад",
    "storage": "махсан",
    "warehouse": "махсан",
    "furnished": "с мебелью",
    "pets": "можно с животными",
    "pets_allowed": "можно с животными",
    "renovation": "после ремонта",
    "renovated": "после ремонта",
    "bars": "решетки",
    "roommates": "соседи",
}


class OnMapSource:
    name = "OnMap"

    def __init__(
        self,
        sitemap_url: str = DEFAULT_SITEMAP_URL,
        max_results: int = 50,
        scan_limit: int | None = None,
    ) -> None:
        self.sitemap_url = sitemap_url
        self.max_results = max_results
        self.scan_limit = scan_limit or max(max_results * 4, max_results)
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_listings(self) -> list[Listing]:
        listings: list[Listing] = []
        seen_ids: set[str] = set()
        for url in self._fetch_sitemap_urls()[: self.scan_limit]:
            if not _looks_like_residential_rental_url(url):
                continue
            listing = self._fetch_listing(url)
            if listing is None or listing.external_id in seen_ids:
                continue
            seen_ids.add(listing.external_id)
            listings.append(listing)
            if len(listings) >= self.max_results:
                break
        return listings

    def _fetch_sitemap_urls(self) -> list[str]:
        response = self.session.get(self.sitemap_url, timeout=30)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        locs = root.findall(f".//{namespace}loc")
        if not locs:
            locs = root.findall(".//loc")
        return [loc.text.strip() for loc in locs if loc.text and loc.text.strip()]

    def _fetch_listing(self, url: str) -> Listing | None:
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
        except requests.RequestException:
            return None
        return _listing_from_page(response.text, fallback_url=url)


def _listing_from_page(page_html: str, *, fallback_url: str) -> Listing | None:
    detail = _extract_json_ld(page_html)
    if not detail:
        return None

    offer = detail.get("offers") if isinstance(detail.get("offers"), dict) else {}
    if not _is_available(offer):
        return None

    url = _clean_text(str(detail.get("url") or fallback_url))
    if not _looks_like_residential_rental_url(url):
        return None

    external_id = _extract_external_id(page_html, url)
    if not external_id:
        return None

    address = detail.get("address") if isinstance(detail.get("address"), dict) else {}
    images = _json_list(detail.get("image"))
    title = _clean_text(str(detail.get("name") or "")) or f"OnMap listing {external_id}"
    description = _clean_text(str(detail.get("description") or ""))
    city = _clean_text(str(address.get("addressLocality") or "")) or None
    district = _clean_text(str(address.get("addressRegion") or "")) or None
    street = _clean_text(str(address.get("streetAddress") or "")) or None
    property_type = _property_type_from_url(url)
    source_posted_at = _extract_source_posted_at(page_html, external_id)
    entry_date = _extract_entry_date(description)
    features = _extract_features(page_html, description)
    is_broker = _looks_like_broker(detail.get("seller"))
    normalized_location = normalize_location_text(
        "\n".join(value for value in [city, district, street, title, description] if value),
        city_hint=city,
    )

    summary_parts = [
        part
        for part in [
            f"Тип: {_translate_property_type(property_type)}" if property_type else None,
            f"{_format_float(_optional_float(_nested_value(detail, 'floorSize', 'value')))} м²"
            if _optional_float(_nested_value(detail, "floorSize", "value")) is not None
            else None,
            f"Этаж {_optional_int(detail.get('floorLevel'))}" if _optional_int(detail.get("floorLevel")) is not None else None,
            f"Въезд: {entry_date}" if entry_date else None,
            "через агента" if is_broker else None,
        ]
        if part
    ]

    return Listing(
        source="OnMap",
        external_id=external_id,
        url=url,
        photo_url=str(images[0]) if images else None,
        title=title,
        location=", ".join(value for value in [city, district] if value) or city,
        city=normalized_location.city or city,
        district=normalized_location.district or district,
        neighborhood=normalized_location.neighborhood,
        location_city_id=normalized_location.city_id,
        location_district_id=normalized_location.district_id,
        location_neighborhood_id=normalized_location.neighborhood_id,
        price=_optional_int(offer.get("price")),
        rooms=_optional_float(detail.get("numberOfRooms")),
        is_broker=is_broker,
        summary=" · ".join(summary_parts) or description or "OnMap listing",
        raw_text=_build_raw_text(title, description, summary_parts, features),
        photo_count=len(images),
        photo_urls=[str(image) for image in images],
        street=street,
        area_sqm=_optional_float(_nested_value(detail, "floorSize", "value")),
        floor=_optional_int(detail.get("floorLevel")),
        entry_date=entry_date,
        source_posted_at=source_posted_at,
        features=features,
    )


def _extract_json_ld(page_html: str) -> dict[str, Any] | None:
    for match in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page_html, re.I | re.S):
        raw_json = html.unescape(match.group(1)).strip()
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        for candidate in payload if isinstance(payload, list) else [payload]:
            if isinstance(candidate, dict) and candidate.get("@type") == "RentalProperty":
                return candidate
    return None


def _is_available(offer: dict[str, Any]) -> bool:
    availability = str(offer.get("availability") or "").lower()
    return not availability or availability.endswith("/instock") or availability == "in stock"


def _looks_like_residential_rental_url(url: str) -> bool:
    lowered = url.lower()
    if any(marker in lowered for marker in COMMERCIAL_URL_MARKERS):
        return False
    return any(marker in lowered for marker in RESIDENTIAL_URL_MARKERS)


def _property_type_from_url(url: str) -> str | None:
    match = re.search(r"/([a-z-]+)-for-rent-", url.lower())
    if not match:
        return None
    value = match.group(1).replace("-", "_")
    if value == "gardenapartment":
        return "garden_apartment"
    return value


def _translate_property_type(value: str | None) -> str | None:
    if not value:
        return None
    return PROPERTY_TYPE_LABELS.get(value, value)


def _extract_external_id(page_html: str, url: str) -> str | None:
    slug = url.rstrip("/").split("/")[-1]
    match = re.search(r"-([a-z0-9]{8,})$", slug, re.I)
    if match:
        return match.group(1).lower()

    meta_match = re.search(r'property=["\']product:retailer_item_id["\'][^>]+content=["\']([^"\']+)["\']', page_html, re.I)
    if meta_match:
        return _clean_text(meta_match.group(1)).lower()

    return None


def _extract_source_posted_at(page_html: str, external_id: str) -> str | None:
    normalized_id = re.escape(external_id.lower())
    id_match = re.search(rf'"normalized_id"\s*:\s*"{normalized_id}"', page_html, re.I)
    candidate_text = page_html[id_match.start() : id_match.start() + 3000] if id_match else page_html
    for field in ("manual_jump_date", "updated_at", "search_date", "created_at"):
        match = re.search(rf'"{field}"\s*:\s*"([^"]+)"', candidate_text)
        if match:
            return normalize_source_datetime(match.group(1))
    return None


def _extract_entry_date(description: str) -> str | None:
    for pattern in (
        r"дата въезда:\s*([^,]+)",
        r"כניסה[:\s]+([^,]+)",
        r"entry date:\s*([^,]+)",
    ):
        match = re.search(pattern, description, re.I)
        if match:
            return _clean_text(match.group(1))
    return None


def _extract_features(page_html: str, description: str) -> list[str]:
    features: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(description) and label not in features:
            features.append(label)

    commodities_match = re.search(r'"commodities"\s*:\s*\[(.*?)\]', page_html, re.I | re.S)
    if commodities_match:
        for raw_value in re.findall(r'"([^"]+)"', commodities_match.group(1)):
            label = COMMODITY_LABELS.get(raw_value.strip().lower())
            if label and label not in features:
                features.append(label)
    return features


def _looks_like_broker(seller: object) -> bool:
    if not isinstance(seller, dict):
        return False
    seller_type = str(seller.get("@type") or "").lower()
    return seller_type in {"realestateagent", "organization", "localbusiness"}


def _build_raw_text(title: str, description: str, summary_parts: list[str], features: list[str]) -> str:
    parts = [title, description, *summary_parts]
    if features:
        parts.append("features=" + ", ".join(features))
    return "\n".join(part for part in parts if part)


def _json_list(value: object) -> list[object]:
    if isinstance(value, list):
        return [item for item in value if item]
    if value:
        return [value]
    return []


def _nested_value(value: dict[str, Any], key: str, nested_key: str) -> object:
    nested = value.get(key)
    if not isinstance(nested, dict):
        return None
    return nested.get(nested_key)


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(str(value)))
    except ValueError:
        return None


def _optional_float(value: object) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(str(value).replace(",", "."))
    except ValueError:
        return None


def _format_float(value: float) -> str:
    return str(int(value)) if value == int(value) else str(value)


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()
