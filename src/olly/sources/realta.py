from __future__ import annotations

from dataclasses import replace
import html
import json
import re
import defusedxml.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qs, urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.safe_media import trusted_source_url
from olly.sources.telegram import _looks_like_broker


BASE_URL = "https://realta.co.il"
FEED_URL = f"{BASE_URL}/feed.xml"
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0 Safari/537.36"
    )
}
AMENITY_LABELS = {
    "PARKING": "парковка",
    "ELEVATOR": "лифт",
    "AC": "кондиционер",
    "BALCONY": "балкон",
    "SAFE_ROOM": "мамад",
    "SAFE ROOM": "мамад",
    "FURNISHED": "с мебелью",
    "PETS_ALLOWED": "можно с животными",
    "BOILER": "бойлер",
    "RENOVATED": "после ремонта",
    "FIBER": "оптика",
    "ACCESSIBLE": "доступная среда",
    "AIR CONDITIONING": "кондиционер",
    "PETS ALLOWED": "можно с животными",
    "WINDOW BARS": "решетки",
}
SOURCE_IMAGE_HOSTS = {
    "img.yad2.co.il": "Yad2",
    "images-processor.madlan.co.il": "Madlan",
    "res.cloudinary.com/onmap-prod": "OnMap",
    "scontent.": "Facebook Marketplace",
}
PROPERTY_TYPE_LABELS = {
    "housing_unit": "жилой юнит",
    "apartment": "квартира",
    "room": "комната",
    "cottage": "коттедж",
    "penthouse": "пентхаус",
    "studio": "студия",
    "duplex": "дуплекс",
    "house": "дом",
}


class RealtaSource:
    name = "Realta"

    def __init__(
        self,
        city_slugs: list[str] | None = None,
        max_results: int = 50,
        use_api: bool = False,
        enrich_details: bool = True,
    ) -> None:
        self.city_slugs = city_slugs or []
        self.max_results = max_results
        self.use_api = use_api
        self.enrich_details = enrich_details
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_listings(self) -> list[Listing]:
        if self.use_api and self.city_slugs:
            return self._fetch_api_listings()
        return self._fetch_feed_listings()

    def _fetch_api_listings(self) -> list[Listing]:
        listings: list[Listing] = []
        seen_ids: set[str] = set()
        per_city_limit = max(self.max_results, 1)
        for city_slug in self.city_slugs:
            city_count = 0
            response = self.session.get(
                urljoin(BASE_URL, "/api/v1/search/"),
                params={"city": city_slug},
                timeout=30,
            )
            response.raise_for_status()
            payload = response.json()
            for item in payload.get("properties", []):
                listing = self._listing_from_api_item(item)
                if listing is None or listing.external_id in seen_ids:
                    continue
                seen_ids.add(listing.external_id)
                listings.append(listing)
                city_count += 1
                if city_count >= per_city_limit:
                    break
        return listings[: self.max_results]

    def _fetch_feed_listings(self) -> list[Listing]:
        response = self.session.get(FEED_URL, timeout=30)
        response.raise_for_status()
        root = ET.fromstring(response.content)
        listings: list[Listing] = []
        seen_ids: set[str] = set()
        for item in root.findall("./channel/item"):
            listing = self._listing_from_feed_item(item)
            if listing and self.enrich_details:
                listing = self._enrich_listing_from_detail_page(listing)
            if listing and listing.external_id not in seen_ids:
                seen_ids.add(listing.external_id)
                listings.append(listing)
            if len(listings) >= self.max_results:
                return listings
        if self.city_slugs:
            for listing in self._fetch_sitemap_listings(seen_ids):
                listings.append(listing)
                if len(listings) >= self.max_results:
                    return listings
        return listings

    def _fetch_sitemap_listings(self, seen_ids: set[str]) -> list[Listing]:
        listings: list[Listing] = []
        page_urls_by_city = {
            city_slug: self._fetch_city_sitemap_urls(city_slug)
            for city_slug in self.city_slugs
        }
        page_index_by_city = {city_slug: 0 for city_slug in self.city_slugs}
        listing_urls_by_city = {city_slug: [] for city_slug in self.city_slugs}

        while True:
            found_candidate = False
            for city_slug in self.city_slugs:
                listing_url = self._next_sitemap_listing_url(
                    city_slug,
                    page_urls_by_city,
                    page_index_by_city,
                    listing_urls_by_city,
                )
                if not listing_url:
                    continue

                found_candidate = True
                external_id = _extract_external_id(listing_url)
                if not external_id or external_id in seen_ids:
                    continue
                listing = self._listing_shell_from_url(listing_url, external_id)
                listing = self._enrich_listing_from_detail_page(listing)
                if not _looks_like_enriched_listing(listing):
                    continue
                seen_ids.add(external_id)
                listings.append(listing)
                if len(listings) >= self.max_results:
                    return listings
            if not found_candidate:
                return listings

    def _next_sitemap_listing_url(
        self,
        city_slug: str,
        page_urls_by_city: dict[str, list[str]],
        page_index_by_city: dict[str, int],
        listing_urls_by_city: dict[str, list[str]],
    ) -> str | None:
        while not listing_urls_by_city[city_slug]:
            page_urls = page_urls_by_city[city_slug]
            page_index = page_index_by_city[city_slug]
            if page_index >= len(page_urls):
                return None
            page_index_by_city[city_slug] = page_index + 1
            listing_urls_by_city[city_slug].extend(
                self._extract_listing_urls_from_index_page(page_urls[page_index])
            )
        return listing_urls_by_city[city_slug].pop(0)

    def _fetch_city_sitemap_urls(self, city_slug: str) -> list[str]:
        sitemap_url = urljoin(BASE_URL, f"/sitemap-{city_slug}.xml")
        try:
            response = self.session.get(sitemap_url, timeout=30)
            response.raise_for_status()
        except requests.RequestException:
            return []
        root = ET.fromstring(response.content)
        urls: list[str] = []
        namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        for loc in root.findall(f".//{namespace}loc"):
            if loc.text and f"/en/{city_slug}/" in loc.text:
                urls.append(loc.text.strip())
        return urls

    def _extract_listing_urls_from_index_page(self, page_url: str) -> list[str]:
        try:
            response = self.session.get(page_url, timeout=30)
            response.raise_for_status()
        except requests.RequestException:
            return []
        pattern = r'href=["\'](/en/[^"\']+/\d+/)["\']'
        urls: list[str] = []
        for match in re.finditer(pattern, _response_text(response)):
            url = urljoin(BASE_URL, match.group(1))
            if url not in urls:
                urls.append(url)
        return urls

    def _listing_shell_from_url(self, url: str, external_id: str) -> Listing:
        return Listing(
            source="Realta",
            external_id=external_id,
            url=url,
            photo_url=None,
            title=f"Realta listing {external_id}",
            location=None,
            city=None,
            district=None,
            price=None,
            rooms=None,
            is_broker=False,
            summary="Realta listing",
            raw_text=url,
        )

    def _listing_from_api_item(self, item: dict[str, Any]) -> Listing | None:
        external_id = _clean_text(str(item.get("id") or ""))
        if not external_id:
            return None

        original_source = _clean_text(str(item.get("source") or ""))
        city = _clean_text(str(item.get("city") or "")) or None
        district = _clean_text(str(item.get("district") or "")) or None
        street = _clean_street_address(item.get("streetEn") or item.get("street") or item.get("streetHe"))
        price = _optional_int(item.get("price"))
        rooms = _optional_float(item.get("rooms"))
        sqm = _optional_float(item.get("sqm"))
        floor = _optional_int(item.get("floor"))
        total_floors = _optional_int(item.get("floorsTotal"))
        url = urljoin(BASE_URL, "/en" + str(item.get("url") or f"/property/{external_id}/"))
        images = [str(value) for value in item.get("images", []) if value]
        features = _map_amenities(item.get("amenities", []))
        source_posted_at = _normalize_iso_datetime(item.get("publishedAt") or item.get("updatedAt"))

        title_parts = []
        if rooms is not None:
            title_parts.append(f"{_format_float(rooms)} rooms")
        if city:
            title_parts.append(f"in {city}")
        title = " ".join(title_parts) or f"Realta listing {external_id}"

        summary_parts = []
        if original_source:
            summary_parts.append(f"Original source: {original_source}")
        if sqm is not None:
            summary_parts.append(f"{_format_float(sqm)} sqm")
        if floor is not None:
            floor_text = f"floor {floor}"
            if total_floors is not None:
                floor_text += f"/{total_floors}"
            summary_parts.append(floor_text)
        if street:
            summary_parts.append(f"Street: {street}")

        normalized_location = normalize_location_text(
            "\n".join(value for value in [city, district, street, title] if value),
            city_hint=city,
        )
        raw_text = _build_raw_text(title, summary_parts, original_source, features)

        return Listing(
            source="Realta",
            external_id=external_id,
            url=url,
            photo_url=images[0] if images else None,
            title=title,
            location=", ".join(value for value in [city, district] if value) or city,
            city=normalized_location.city or city,
            district=normalized_location.district or district,
            neighborhood=normalized_location.neighborhood,
            location_city_id=normalized_location.city_id,
            location_district_id=normalized_location.district_id,
            location_neighborhood_id=normalized_location.neighborhood_id,
            price=price,
            rooms=rooms,
            is_broker=_looks_like_broker(raw_text),
            summary=" · ".join(summary_parts) or "Realta listing",
            raw_text=raw_text,
            photo_count=len(images),
            photo_urls=images,
            street=street,
            area_sqm=sqm,
            floor=floor,
            total_floors=total_floors,
            source_posted_at=source_posted_at,
            features=features,
        )

    def _enrich_listing_from_detail_page(self, listing: Listing) -> Listing:
        if not trusted_source_url(listing.url, "realta.co.il"):
            return listing
        try:
            response = self.session.get(listing.url, timeout=30, allow_redirects=False)
            response.raise_for_status()
        except requests.RequestException:
            return listing

        page_text = _response_text(response)
        original_url = _extract_original_listing_url(page_text, listing.external_id)
        detail = _extract_real_estate_json_ld(page_text)
        if not detail:
            if not original_url:
                return listing
            return replace(listing, url=original_url)

        about = detail.get("about") if isinstance(detail.get("about"), dict) else {}
        address = about.get("address") if isinstance(about.get("address"), dict) else {}
        offers = detail.get("offers") if isinstance(detail.get("offers"), dict) else {}
        images = _merge_image_urls(
            _json_list(detail.get("image")),
            _json_list(about.get("image")),
            _extract_detail_image_urls(page_text),
            listing.photo_urls,
        )
        amenities = _json_list(about.get("amenityFeature"))
        detail_features = _map_schema_amenities(amenities)
        property_type = _schema_property_type(about)
        floor, total_floors = _extract_floor_pair(detail.get("description") or about.get("description") or "")

        price = _optional_int(offers.get("price"))
        city = _clean_text(str(address.get("addressLocality") or "")) or listing.city
        district = _clean_text(str(address.get("addressRegion") or "")) or listing.district
        street = _clean_street_address(address.get("streetAddress")) or _clean_street_address(listing.street)
        rooms = _optional_float(about.get("numberOfRooms")) or listing.rooms
        floor_size = about.get("floorSize") if isinstance(about.get("floorSize"), dict) else {}
        area_sqm = _optional_float(floor_size.get("value")) or listing.area_sqm
        source_posted_at = _normalize_iso_datetime(detail.get("datePosted")) or listing.source_posted_at
        original_source = _infer_original_source(images[0] if images else listing.photo_url)
        features = _merge_unique([*listing.features, *detail_features])

        normalized_location = normalize_location_text(
            "\n".join(value for value in [city, district, street, detail.get("name"), detail.get("description")] if value),
            city_hint=city,
        )

        summary_parts = [
            part
            for part in [
                f"Original source: {original_source}" if original_source else None,
                f"Тип: {_translate_property_type(property_type)}" if property_type else None,
                f"Этаж {floor}" if floor is not None else None,
                f"Улица: {street}" if street else None,
                f"Актуально: {source_posted_at}" if source_posted_at else None,
            ]
            if part
        ]
        raw_text = _build_raw_text(
            listing.title,
            [str(detail.get("description") or ""), listing.summary],
            original_source or _extract_original_source_from_text(listing.raw_text) or "",
            features,
        )

        return Listing(
            source=listing.source,
            external_id=listing.external_id,
            url=original_url or listing.url,
            photo_url=images[0] if images else listing.photo_url,
            title=_clean_text(str(detail.get("name") or listing.title)),
            location=", ".join(value for value in [city, district] if value) or listing.location,
            city=normalized_location.city or city,
            district=normalized_location.district or district,
            neighborhood=normalized_location.neighborhood or listing.neighborhood,
            location_city_id=normalized_location.city_id or listing.location_city_id,
            location_district_id=normalized_location.district_id or listing.location_district_id,
            location_neighborhood_id=normalized_location.neighborhood_id or listing.location_neighborhood_id,
            price=price or listing.price,
            rooms=rooms,
            is_broker=listing.is_broker or _looks_like_broker(raw_text),
            summary=" · ".join(summary_parts) or listing.summary,
            raw_text=raw_text,
            photo_count=len(images),
            photo_urls=images,
            street=street,
            area_sqm=area_sqm,
            floor=floor if floor is not None else listing.floor,
            total_floors=total_floors if total_floors is not None else listing.total_floors,
            entry_date=listing.entry_date,
            source_posted_at=source_posted_at,
            features=features,
        )

    def _listing_from_feed_item(self, item: ET.Element) -> Listing | None:
        link = _item_text(item, "link")
        guid = _item_text(item, "guid") or link
        external_id = _extract_external_id(guid)
        if not external_id or not link:
            return None

        title = html.unescape(_item_text(item, "title") or f"Realta listing {external_id}")
        description = html.unescape(_item_text(item, "description") or "")
        pub_date = _normalize_feed_datetime(_item_text(item, "pubDate"))
        enclosure = item.find("enclosure")
        photo_url = enclosure.get("url") if enclosure is not None else None

        price = _extract_price(title)
        rooms = _extract_rooms(title)
        sqm = _extract_sqm(description)
        floor = _extract_floor(description)
        street = _clean_street_address(_extract_field(description, "Street"))
        property_type = _extract_field(description, "Type")
        original_source = _infer_original_source(photo_url)
        city, district = _extract_title_location(title)
        normalized_location = normalize_location_text(
            "\n".join(value for value in [title, description, city, district, street] if value),
            city_hint=city,
        )
        features = _extract_feed_features(description)
        summary_parts = [
            part
            for part in [
                f"Original source: {original_source}" if original_source else None,
                f"Тип: {_translate_property_type(property_type)}" if property_type else None,
                f"{_format_float(sqm)} м²" if sqm else None,
                f"Этаж {floor}" if floor is not None else None,
                f"Улица: {street}" if street else None,
            ]
            if part
        ]
        raw_text = _build_raw_text(title, [description, *summary_parts], original_source or "", features)

        return Listing(
            source="Realta",
            external_id=external_id,
            url=link,
            photo_url=photo_url,
            title=title,
            location=", ".join(value for value in [city, district] if value) or None,
            city=normalized_location.city or city,
            district=normalized_location.district or district,
            neighborhood=normalized_location.neighborhood,
            location_city_id=normalized_location.city_id,
            location_district_id=normalized_location.district_id,
            location_neighborhood_id=normalized_location.neighborhood_id,
            price=price,
            rooms=rooms,
            is_broker=_looks_like_broker(raw_text),
            summary=" · ".join(summary_parts) or description or "Realta listing",
            raw_text=raw_text,
            photo_count=1 if photo_url else 0,
            photo_urls=[photo_url] if photo_url else [],
            street=street,
            area_sqm=sqm,
            floor=floor,
            source_posted_at=pub_date,
            features=features,
        )


def _item_text(item: ET.Element, tag: str) -> str | None:
    child = item.find(tag)
    return child.text.strip() if child is not None and child.text else None


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _clean_street_address(value: object) -> str | None:
    street = _clean_text(str(value or ""))
    if not street:
        return None
    normalized = street.casefold()
    if normalized in {"שדרות", "sderot"}:
        return None
    return street


def _extract_external_id(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(r"/(\d+)/?$", value)
    if match:
        return match.group(1)
    return _clean_text(value)


def _extract_price(value: str) -> int | None:
    match = re.search(r"([\d,.\s]+)\s*(?:₪|NIS)", value, re.IGNORECASE)
    if not match:
        return None
    digits = re.sub(r"[^\d]", "", match.group(1))
    return int(digits) if digits else None


def _extract_rooms(value: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*rooms?", value, re.IGNORECASE)
    if not match:
        return None
    return _optional_float(match.group(1))


def _extract_sqm(value: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*sqm", value, re.IGNORECASE)
    if not match:
        return None
    return _optional_float(match.group(1))


def _extract_floor(value: str) -> int | None:
    match = re.search(r"Floor\s+(-?\d+)", value, re.IGNORECASE)
    return int(match.group(1)) if match else None


def _extract_field(value: str, label: str) -> str | None:
    match = re.search(rf"{re.escape(label)}:\s*([^·]+)", value)
    return _clean_text(match.group(1)) if match else None


def _extract_title_location(value: str) -> tuple[str | None, str | None]:
    match = re.search(r"rooms?\s+in\s+(.+?)\s+[—-]\s+", value, re.IGNORECASE)
    if not match:
        return None, None
    location = _clean_text(match.group(1))
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return None, None
    city = parts[0]
    district = ", ".join(parts[1:]) if len(parts) > 1 else None
    return city, district


def _extract_feed_features(value: str) -> list[str]:
    features: list[str] = []
    for raw, label in (
        ("Safe Room", "мамад"),
        ("Parking", "парковка"),
        ("Balcony", "балкон"),
        ("Elevator", "лифт"),
        ("AC", "кондиционер"),
        ("Furnished", "с мебелью"),
        ("Pets", "можно с животными"),
        ("Renovated", "после ремонта"),
    ):
        if raw.lower() in value.lower():
            features.append(label)
    return features


def _infer_original_source(photo_url: str | None) -> str | None:
    if not photo_url:
        return None
    lowered = photo_url.lower()
    for marker, source in SOURCE_IMAGE_HOSTS.items():
        if marker in lowered:
            return source
    return None


def _translate_property_type(value: str | None) -> str | None:
    if not value:
        return None
    normalized = value.strip().lower()
    return PROPERTY_TYPE_LABELS.get(normalized, value)


def _map_amenities(values: object) -> list[str]:
    if not isinstance(values, list):
        return []
    features: list[str] = []
    for value in values:
        label = AMENITY_LABELS.get(str(value))
        if label and label not in features:
            features.append(label)
    return features


def _map_schema_amenities(values: list[object]) -> list[str]:
    features: list[str] = []
    for value in values:
        if not isinstance(value, dict) or value.get("value") is False:
            continue
        name = str(value.get("name") or "").strip()
        label = AMENITY_LABELS.get(name.upper())
        if label and label not in features:
            features.append(label)
    return features


def _extract_real_estate_json_ld(page_html: str) -> dict[str, Any] | None:
    for match in re.finditer(r'<script\s+type=["\']application/ld\+json["\']\s*>(.*?)</script>', page_html, re.S | re.I):
        raw_json = html.unescape(match.group(1)).strip()
        try:
            payload = json.loads(raw_json)
        except json.JSONDecodeError:
            continue
        candidates = payload if isinstance(payload, list) else [payload]
        for candidate in candidates:
            if isinstance(candidate, dict) and candidate.get("@type") == "RealEstateListing":
                return candidate
    return None


def _response_text(response: requests.Response) -> str:
    content = getattr(response, "content", b"")
    if not isinstance(content, bytes):
        return str(response.text)
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return response.text


def _json_list(value: object) -> list[object]:
    if isinstance(value, list):
        return [item for item in value if item]
    if value:
        return [value]
    return []


def _merge_image_urls(*groups: object) -> list[str]:
    urls: list[str] = []
    for group in groups:
        for raw_url in _json_list(group):
            url = _clean_image_url(str(raw_url))
            if url and _is_listing_image_url(url) and url not in urls:
                urls.append(url)
    return urls


def _extract_detail_image_urls(page_html: str) -> list[str]:
    soup = BeautifulSoup(page_html, "html.parser")
    # The detail page also embeds other properties. Their photos must never
    # become this apartment's gallery or evidence for duplicate suppression.
    for card in soup.select("article.property-card, .property-card-wrap"):
        card.decompose()
    page_html = str(soup)
    urls: list[str] = []
    for match in re.finditer(r'<img\b[^>]*>', page_html, re.I):
        tag = match.group(0)
        for attr in ("src", "data-src", "data-nimg"):
            attr_match = re.search(rf'{attr}=["\']([^"\']+)["\']', tag, re.I)
            if attr_match:
                url = _clean_image_url(html.unescape(attr_match.group(1)))
                if url and _is_listing_image_url(url) and url not in urls:
                    urls.append(url)
        srcset_match = re.search(r'(?:srcset|data-srcset)=["\']([^"\']+)["\']', tag, re.I)
        if srcset_match:
            for part in html.unescape(srcset_match.group(1)).split(","):
                url = _clean_image_url(part.strip().split(" ")[0])
                if url and _is_listing_image_url(url) and url not in urls:
                    urls.append(url)
    return urls


def _clean_image_url(value: str) -> str:
    url = html.unescape(value).strip()
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    if url.startswith("/"):
        url = urljoin(BASE_URL, url)
    return url


def _is_listing_image_url(value: str) -> bool:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    lowered = value.lower()
    return any(marker in lowered for marker in SOURCE_IMAGE_HOSTS)


def _schema_property_type(about: dict[str, Any]) -> str | None:
    for item in _json_list(about.get("additionalProperty")):
        if not isinstance(item, dict):
            continue
        if str(item.get("name") or "").lower() == "propertytype":
            return str(item.get("value") or "").strip() or None
    about_type = str(about.get("@type") or "").strip()
    return about_type if about_type else None


def _extract_floor_pair(value: object) -> tuple[int | None, int | None]:
    text = str(value or "")
    match = re.search(r"Floor\s+(-?\d+)\s*/\s*(\d+)", text, re.IGNORECASE)
    if match:
        return int(match.group(1)), int(match.group(2))
    floor = _extract_floor(text)
    return floor, None


def _merge_unique(values: list[str]) -> list[str]:
    merged: list[str] = []
    for value in values:
        cleaned = value.strip()
        if cleaned and cleaned not in merged:
            merged.append(cleaned)
    return merged


def _extract_original_source_from_text(value: str) -> str | None:
    match = re.search(r"\bsource=([A-Za-z0-9 _-]+)", value)
    return match.group(1).strip() if match else None


def _extract_original_listing_url(page_html: str, external_id: str) -> str | None:
    escaped_id = re.escape(external_id)
    patterns = [
        rf'href=["\']([^"\']*go\.realta\.co\.il/go/{escaped_id}[^"\']*)["\']',
        rf'href=["\']([^"\']*/go/{escaped_id}\?[^"\']*)["\']',
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, page_html, re.I):
            redirect_url = html.unescape(match.group(1))
            if redirect_url.startswith("/"):
                redirect_url = urljoin(BASE_URL, redirect_url)
            for candidate in parse_qs(urlparse(redirect_url).query).get("url", []):
                candidate = _clean_text(candidate)
                if _is_external_listing_url(candidate):
                    return candidate
    return None


def _is_external_listing_url(value: str) -> bool:
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return False
    host = parsed.netloc.lower()
    return host != "realta.co.il" and not host.endswith(".realta.co.il")


def _looks_like_enriched_listing(listing: Listing) -> bool:
    return bool(listing.price is not None or listing.rooms is not None or listing.photo_urls)


def _build_raw_text(title: str, summary_parts: list[str], original_source: str, features: list[str]) -> str:
    parts = [title, *summary_parts]
    if original_source:
        parts.append(f"source={original_source}")
    if features:
        parts.append("features=" + ", ".join(features))
    return "\n".join(parts)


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


def _normalize_feed_datetime(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def _normalize_iso_datetime(value: object) -> str | None:
    if not value:
        return None
    candidate = str(value).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")
