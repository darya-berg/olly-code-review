from __future__ import annotations

import html
import re
from urllib.parse import quote, urljoin

import requests
from bs4 import BeautifulSoup, Tag

from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.parsing import extract_bedrooms
from olly.sources.komo import DEFAULT_HEADERS, FEATURE_PATTERNS


BASE_URL = "https://www.homeless.co.il"
RENT_SEARCH_PATH = "/rent/Search/"


class HomelessSource:
    name = "Homeless"

    def __init__(
        self,
        city_name: str | None = None,
        max_results: int = 30,
    ) -> None:
        self.city_name = city_name
        self.max_results = max_results
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_listings(self) -> list[Listing]:
        response = self.session.get(self._search_url(), timeout=30)
        if response.status_code == 403 and "Just a moment" in response.text:
            raise RuntimeError(
                "Homeless returned a Cloudflare challenge. Validate this source with a visible browser "
                "or use an approved provider/session before enabling scheduled polling."
            )
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        listings: list[Listing] = []
        seen_ids: set[str] = set()
        for card in _candidate_cards(soup):
            listing = self._parse_card(card)
            if not listing or listing.external_id in seen_ids:
                continue
            seen_ids.add(listing.external_id)
            listings.append(listing)
            if len(listings) >= self.max_results:
                break
        return listings

    def _search_url(self) -> str:
        if not self.city_name:
            return urljoin(BASE_URL, RENT_SEARCH_PATH)
        encoded_city = quote(self.city_name)
        return urljoin(BASE_URL, f"/rent/searchfor%3D.%24%24city%3D{encoded_city}")

    def _parse_card(self, card: Tag) -> Listing | None:
        link_tag = _listing_link(card)
        if not link_tag:
            return None

        href = str(link_tag.get("href") or "")
        url = urljoin(BASE_URL, html.unescape(href))
        external_id = _extract_external_id(url)
        if not external_id:
            return None

        text = _clean_text(card.get_text(" ", strip=True))
        if not text:
            return None

        image_url = _extract_image_url(card)
        title = _extract_title(text, external_id)
        price = _extract_price(text)
        bedrooms = extract_bedrooms(text)
        rooms = _extract_rooms(text) or ((bedrooms + 1) if bedrooms is not None else None)
        area_sqm = _extract_area_sqm(text)
        floor = _extract_floor(text)
        property_type = _extract_property_type(text)
        location, city, district = _extract_location(text, self.city_name)
        features = _extract_features(text)
        is_broker = _detect_broker(text)
        normalized_location = normalize_location_text(
            "\n".join(value for value in [location, title, text] if value),
            city_hint=city or self.city_name,
        )

        summary_parts = [
            part
            for part in [
                f"Тип: {property_type}" if property_type else None,
                f"{_format_float(area_sqm)} м²" if area_sqm is not None else None,
                f"Этаж {floor}" if floor is not None else None,
                "через агента" if is_broker else None,
            ]
            if part
        ]

        return Listing(
            source="Homeless",
            external_id=external_id,
            url=url,
            photo_url=image_url,
            title=title,
            location=location,
            city=normalized_location.city or city,
            district=normalized_location.district or district,
            neighborhood=normalized_location.neighborhood,
            location_city_id=normalized_location.city_id,
            location_district_id=normalized_location.district_id,
            location_neighborhood_id=normalized_location.neighborhood_id,
            price=price,
            rooms=rooms,
            bedrooms=bedrooms,
            is_broker=is_broker,
            summary=" · ".join(summary_parts) or text,
            raw_text=text,
            photo_count=1 if image_url else 0,
            photo_urls=[image_url] if image_url else [],
            area_sqm=area_sqm,
            floor=floor,
            features=features,
        )


def _candidate_cards(soup: BeautifulSoup) -> list[Tag]:
    cards: list[Tag] = []
    seen: set[int] = set()
    for link in soup.find_all("a", href=True):
        if not _looks_like_listing_href(str(link.get("href") or "")):
            continue
        card = _nearest_listing_container(link)
        marker = id(card)
        if marker in seen:
            continue
        cards.append(card)
        seen.add(marker)
    return cards


def _nearest_listing_container(link: Tag) -> Tag:
    current: Tag = link
    for parent in link.parents:
        if not isinstance(parent, Tag) or parent.name in {"html", "body"}:
            break
        text = _clean_text(parent.get_text(" ", strip=True))
        if "₪" in text and (_extract_rooms(text) is not None or _extract_area_sqm(text) is not None):
            current = parent
            if parent.name in {"article", "li", "tr"}:
                return parent
    return current


def _listing_link(card: Tag) -> Tag | None:
    for link in card.find_all("a", href=True):
        if _looks_like_listing_href(str(link.get("href") or "")):
            return link
    if card.name == "a" and _looks_like_listing_href(str(card.get("href") or "")):
        return card
    return None


def _looks_like_listing_href(value: str) -> bool:
    lowered = value.lower()
    return "/rent/viewad" in lowered or "viewad" in lowered and "/rent/" in lowered


def _extract_external_id(value: str) -> str | None:
    for pattern in (r"viewad[,/](\d+)", r"[?&](?:id|adid)=(\d+)", r"/(\d+)\.aspx"):
        match = re.search(pattern, value, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _extract_image_url(card: Tag) -> str | None:
    for image in card.find_all("img"):
        src = image.get("src") or image.get("data-src") or image.get("data-original") or image.get("data-lazy")
        if src:
            return urljoin(BASE_URL, str(src))
    return None


def _extract_title(text: str, external_id: str) -> str:
    cleaned = re.sub(r"^(?:מקודמת|מקודם)\s+", "", text).strip()
    match = re.search(r"([\d,.\s]+)\s*₪(?:\s*/\s*לחודש)?\s+(.+?)(?:\s+\d+(?:[.,]\d+)?\s*(?:חדרים|חד')|\s+•|$)", cleaned)
    if match:
        return _clean_text(match.group(2))
    return cleaned[:120] or f"Homeless listing {external_id}"


def _extract_price(value: str) -> int | None:
    match = re.search(r"([\d,.\s]+)\s*₪", value)
    if not match:
        return None
    digits = re.sub(r"[^\d]", "", match.group(1))
    return int(digits) if digits else None


def _extract_rooms(value: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:חדרים|חד')", value)
    if not match:
        return None
    return _optional_float(match.group(1))


def _extract_area_sqm(value: str) -> float | None:
    match = re.search(r"(\d+(?:[.,]\d+)?)\s*מ[\"״']?ר", value)
    if not match:
        return None
    return _optional_float(match.group(1))


def _extract_floor(value: str) -> int | None:
    match = re.search(r"קומה\s+(-?\d+)", value)
    return int(match.group(1)) if match else None


def _extract_property_type(value: str) -> str | None:
    property_types = [
        "דירת גן",
        "דירת גג",
        "דירת סטודיו",
        "יחידת דיור",
        "בית פרטי",
        "פנטהאוז",
        "דירה",
    ]
    for property_type in property_types:
        if property_type in value:
            return property_type
    return None


def _extract_location(value: str, city_hint: str | None) -> tuple[str | None, str | None, str | None]:
    patterns = [
        r"להשכרה\s+ב([^•]+)",
        r"(?:דירה|דירת גן|דירת גג|דירת סטודיו|יחידת דיור|בית פרטי|פנטהאוז)\s+([^•]+?)\s+\d+(?:[.,]\d+)?\s*(?:חדרים|חד')",
    ]
    for pattern in patterns:
        match = re.search(pattern, value)
        if not match:
            continue
        location = _clean_text(match.group(1).strip(" ,"))
        if not location:
            continue
        neighborhood_match = re.search(r"•\s*([^•]+?)\s+\d+(?:[.,]\d+)?\s*(?:חדרים|חד')", value)
        if neighborhood_match:
            neighborhood = _clean_text(neighborhood_match.group(1))
            if neighborhood and neighborhood not in location:
                location = f"{location}, {neighborhood}"
        city, district = _split_location(location, city_hint)
        return location, city, district
    return city_hint, city_hint, None


def _split_location(location: str, city_hint: str | None) -> tuple[str | None, str | None]:
    parts = [part.strip() for part in location.split(",") if part.strip()]
    if not parts:
        return city_hint, None
    if len(parts) == 1:
        normalized = normalize_location_text(parts[0], city_hint=city_hint)
        return normalized.city or parts[0], normalized.district
    normalized = normalize_location_text(location, city_hint=parts[-1] or city_hint)
    return normalized.city or parts[-1], normalized.district or parts[0]


def _extract_features(value: str) -> list[str]:
    features: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(value) and label not in features:
            features.append(label)
    return features


def _detect_broker(value: str) -> bool:
    if re.search(r"(?:ללא\s+תיווך|לא\s+מתיווך|בלי\s+תיווך)", value):
        return False
    return bool(re.search(r"(?:מתיווך|תיווך|סוכנות|broker|agent)", value, re.IGNORECASE))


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
