from __future__ import annotations

import html
import json
import re
from typing import Any
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup, Tag

from olly.datetime_utils import normalize_source_datetime
from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.sources.komo import DEFAULT_HEADERS, FEATURE_PATTERNS


BASE_URL = "https://www.ad.co.il"
DEFAULT_RENT_URL = f"{BASE_URL}/nadlanrent"
FEATURE_LABELS = {
    "מזגן": "кондиционер",
    "חניה": "парковка",
    'ממ"ד': "мамад",
    "ממד": "мамад",
    "מרפסת": "балкон",
    "מרפסת שמש": "балкон",
    "מעלית": "лифт",
    "מחסן": "махсан",
    "מרוהטת": "с мебелью",
    "משופצת": "после ремонта",
    "נגישות": "доступная среда",
    "סורגים": "решетки",
}
PROPERTY_TYPE_LABELS = {
    "דירה": "квартира",
    "פרטי/קוטג'": "дом/коттедж",
    "קוטג'": "коттедж",
    "דירת גן": "квартира с садом",
    "גג/פנטהאוז": "пентхаус",
    "פנטהאוז": "пентхаус",
    "סטודיו": "студия",
    "יחידת דיור": "юнит",
}


class AdSource:
    name = "ad.co.il"

    def __init__(
        self,
        rent_url: str = DEFAULT_RENT_URL,
        max_results: int = 50,
        max_pages: int = 2,
    ) -> None:
        self.rent_url = rent_url
        self.max_results = max_results
        self.max_pages = max_pages
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_listings(self) -> list[Listing]:
        listings: list[Listing] = []
        seen_ids: set[str] = set()
        for url in self._fetch_listing_urls():
            external_id = _extract_external_id(url)
            if not external_id or external_id in seen_ids:
                continue
            listing = self._fetch_listing(url)
            if listing is None:
                continue
            seen_ids.add(external_id)
            listings.append(listing)
            if len(listings) >= self.max_results:
                break
        return listings

    def _fetch_listing_urls(self) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for page_index in range(1, max(self.max_pages, 1) + 1):
            response = self.session.get(self._page_url(page_index), timeout=30)
            response.raise_for_status()
            soup = BeautifulSoup(response.text, "html.parser")
            for link in soup.find_all("a", href=True):
                href = str(link.get("href") or "")
                if not re.match(r"^/ad/\d+$", href):
                    continue
                url = urljoin(BASE_URL, href)
                if url in seen:
                    continue
                urls.append(url)
                seen.add(url)
        return urls

    def _page_url(self, page_index: int) -> str:
        if page_index <= 1:
            return self.rent_url
        separator = "&" if "?" in self.rent_url else "?"
        return f"{self.rent_url}{separator}pageindex={page_index}"

    def _fetch_listing(self, url: str) -> Listing | None:
        try:
            response = self.session.get(url, timeout=30)
            response.raise_for_status()
        except requests.RequestException:
            return None
        return _listing_from_page(response.text, fallback_url=url)


def _listing_from_page(page_html: str, *, fallback_url: str) -> Listing | None:
    soup = BeautifulSoup(page_html, "html.parser")
    detail = _extract_json_ld(soup)
    if not detail:
        return None

    offer = detail.get("offers") if isinstance(detail.get("offers"), dict) else {}
    if not _is_available(offer):
        return None

    external_id = _clean_text(str(detail.get("sku") or _extract_external_id(fallback_url) or ""))
    if not external_id:
        return None

    table = _extract_table_fields(soup)
    address = _first_dict(detail.get("Address") or detail.get("address"))
    city = _clean_text(str(table.get("עיר") or address.get("addressLocality") or "")) or None
    district = _clean_text(str(table.get("שכונה") or "")) or None
    street = _clean_text(str(table.get("כתובת") or address.get("streetAddress") or "")) or None
    area = _optional_float(table.get("שטח בנוי")) or _optional_float(_nested_value(_first_dict(detail.get("FloorSize")), "Value"))
    rooms = _optional_float(table.get("חדרים")) or _optional_float(_first_list_value(detail.get("NumberOfRooms")))
    floor, total_floors = _extract_floor_pair(table.get("קומה") or _first_list_value(detail.get("FloorLevel")))
    entry_date = _clean_text(str(table.get("תאריך כניסה") or "")) or None
    property_type = _clean_text(str(table.get("פרטי הנכס") or "")) or None
    features = _extract_features(soup)
    source_posted_at = _extract_source_posted_at(soup)
    title = _clean_title(soup, external_id)
    normalized_location = normalize_location_text(
        "\n".join(value for value in [city, district, street, title, property_type] if value),
        city_hint=city,
    )
    images = _extract_photo_urls(soup)

    summary_parts = [
        part
        for part in [
            f"Тип: {_translate_property_type(property_type)}" if property_type else None,
            f"{_format_float(area)} м²" if area is not None else None,
            _format_floor_summary(floor, total_floors),
            f"Въезд: {entry_date}" if entry_date else None,
        ]
        if part
    ]

    raw_text = _build_raw_text(title, table, summary_parts, features)

    return Listing(
        source="ad.co.il",
        external_id=external_id,
        url=_clean_text(str(offer.get("url") or fallback_url)),
        photo_url=images[0] if images else None,
        title=title,
        location=", ".join(value for value in [city, district] if value) or city,
        city=normalized_location.city or city,
        district=normalized_location.district or district,
        neighborhood=normalized_location.neighborhood,
        location_city_id=normalized_location.city_id,
        location_district_id=normalized_location.district_id,
        location_neighborhood_id=normalized_location.neighborhood_id,
        price=_optional_int(offer.get("price")),
        rooms=rooms,
        is_broker=_looks_like_broker(detail),
        summary=" · ".join(summary_parts) or title,
        raw_text=raw_text,
        photo_count=len(images),
        photo_urls=images,
        street=street,
        area_sqm=area,
        floor=floor,
        total_floors=total_floors,
        entry_date=entry_date,
        source_posted_at=source_posted_at,
        features=features,
    )


def _extract_json_ld(soup: BeautifulSoup) -> dict[str, Any] | None:
    for script in soup.find_all("script"):
        script_type = str(script.get("type") or "").lower()
        if "ld+json" not in html.unescape(script_type):
            continue
        raw_json = html.unescape(script.string or script.get_text() or "").strip()
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        candidates = payload if isinstance(payload, list) else [payload]
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            candidate_types = _json_list(candidate.get("@type") or candidate.get("Type"))
            if "Product" in candidate_types or "Apartment" in candidate_types:
                return candidate
    return None


def _extract_table_fields(soup: BeautifulSoup) -> dict[str, str]:
    fields: dict[str, str] = {}
    for row in soup.select("table tr"):
        cells = row.find_all("td")
        if len(cells) < 2:
            continue
        key = _clean_text(cells[0].get_text(" ", strip=True))
        value = _clean_text(cells[1].get_text(" ", strip=True))
        if key and value:
            fields[key] = value
    return fields


def _extract_features(soup: BeautifulSoup) -> list[str]:
    features: list[str] = []
    active_labels: list[str] = []
    for icon in soup.select(".card-icon:not(.disabled)"):
        raw_label = _clean_text(icon.get_text(" ", strip=True))
        active_labels.append(raw_label)
        label = FEATURE_LABELS.get(raw_label)
        if label and label not in features:
            features.append(label)
    active_text = " ".join(active_labels)
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(active_text) and label not in features:
            features.append(label)
    return features


def _extract_photo_urls(soup: BeautifulSoup) -> list[str]:
    urls: list[str] = []
    for image in soup.find_all("img"):
        src = image.get("src") or image.get("data-src")
        if not src:
            continue
        src = html.unescape(str(src))
        if "/NadlanRentImages/" not in src:
            continue
        if src.startswith("//"):
            src = f"https:{src}"
        urls.append(urljoin(BASE_URL, src))
    return _dedupe(urls)


def _extract_source_posted_at(soup: BeautifulSoup) -> str | None:
    text = soup.get_text(" ", strip=True)
    for label in ("תאריך הקפצה אחרון", "תאריך יצירה"):
        match = re.search(rf"{re.escape(label)}:\s*(\d{{1,2}}/\d{{1,2}}/\d{{4}})", text)
        if match:
            return normalize_source_datetime(match.group(1))
    return None


def _extract_external_id(value: str) -> str | None:
    match = re.search(r"/ad/(\d+)", value)
    return match.group(1) if match else None


def _extract_floor_pair(value: object) -> tuple[int | None, int | None]:
    text = str(value or "")
    match = re.search(r"(-?\d+)\s+מתוך\s+(\d+)", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"-?\d+", text)
    return (int(match.group(0)), None) if match else (None, None)


def _format_floor_summary(floor: int | None, total_floors: int | None) -> str | None:
    if floor is None:
        return None
    if total_floors is not None:
        return f"Этаж {floor}/{total_floors}"
    return f"Этаж {floor}"


def _clean_title(soup: BeautifulSoup, external_id: str) -> str:
    if soup.title:
        title = _clean_text(soup.title.get_text(" ", strip=True))
        title = re.sub(r"\s+-\s+ad$", "", title)
        if title:
            return title
    return f"ad.co.il listing {external_id}"


def _translate_property_type(value: str | None) -> str | None:
    if not value:
        return None
    return PROPERTY_TYPE_LABELS.get(value, value)


def _looks_like_broker(detail: dict[str, Any]) -> bool:
    offer = detail.get("offers") if isinstance(detail.get("offers"), dict) else {}
    seller = offer.get("seller") if isinstance(offer.get("seller"), dict) else {}
    seller_type = str(seller.get("@type") or "").lower()
    return seller_type in {"realestateagent", "organization", "localbusiness"}


def _is_available(offer: dict[str, Any]) -> bool:
    availability = str(offer.get("availability") or "").lower()
    return not availability or availability.endswith("/instock") or availability == "in stock"


def _build_raw_text(title: str, table: dict[str, str], summary_parts: list[str], features: list[str]) -> str:
    table_lines = [f"{key}: {value}" for key, value in table.items()]
    parts = [title, *table_lines, *summary_parts]
    if features:
        parts.append("features=" + ", ".join(features))
    return "\n".join(part for part in parts if part)


def _first_dict(value: object) -> dict[str, Any]:
    if isinstance(value, list):
        for item in value:
            if isinstance(item, dict):
                return item
    if isinstance(value, dict):
        return value
    return {}


def _first_list_value(value: object) -> object:
    if isinstance(value, list) and value:
        return value[0]
    return value


def _nested_value(value: dict[str, Any], key: str) -> object:
    nested = value.get(key)
    if isinstance(nested, list):
        return nested[0] if nested else None
    return nested


def _json_list(value: object) -> list[object]:
    if isinstance(value, list):
        return [item for item in value if item]
    if value:
        return [value]
    return []


def _optional_int(value: object) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(str(value).replace(",", "")))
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


def _dedupe(values: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        deduped.append(value)
        seen.add(value)
    return deduped


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()
