from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from olly.datetime_utils import normalize_source_datetime
from olly.location_normalization import NormalizedLocation, normalize_location_text
from olly.models import Listing
from olly.parsing import extract_bedrooms, parse_query
from olly.sources.komo import FEATURE_PATTERNS
from olly.sources.telegram import _looks_like_broker

RENTAL_SIGNAL_PATTERN = re.compile(
    r"\b(?:for\s+rent|rent|rental|sublet|lease|сда[её]тся|сдается|сдам|аренд[ауы]|саблет|שכירות)\b|(?:להשכרה|השכרה|להשכיר|משכירים|שכר\s*דירה)",
    re.IGNORECASE,
)
SALE_SIGNAL_PATTERN = re.compile(
    r"\b(?:for\s+sale|sale|sell|selling|продаж[ауы]|прода[её]тся|продается|продам|купить)\b|(?:למכירה|מכירה|למכור|נמכר)",
    re.IGNORECASE,
)
HOUSING_SIGNAL_PATTERN = re.compile(
    r"\b(?:apartment|apt|flat|studio|room|rooms|bedroom|sublet|rent|rental|lease|квартир[ауы]|комнат[ауы]|студи[яию]|аренд[ауы]|саблет|жиль[её])\b"
    r"|(?:דירה|דירות|חדר|חדרים|סטודיו|להשכרה|השכרה|שכירות|סאבלט)",
    re.IGNORECASE,
)
EMPLOYMENT_SIGNAL_PATTERN = re.compile(
    r"\b(?:job|jobs|hiring|vacancy|position|full[-\s]?time|part[-\s]?time|work\s+week|salary|warehouse|logistics)\b"
    r"|(?:требуется|ваканси[яи]|должност[ьи]|зарплат[аы]|смен[аы]|ставк[аи]|складск|логистик|пятидневн|опыт\s+.*обязател|оплата\s+\d+[^\n]{0,20}(?:час|₪))"
    r"|(?:דרוש(?:ה|ים|ות)?|משרה|שכר|משמרות|לוגיסטיקה)",
    re.IGNORECASE,
)
MAX_RENTAL_PRICE = 100_000
FACEBOOK_MARKETPLACE_SOURCE_NAME = "Facebook Marketplace"
LISTING_PRICE_PATTERN = re.compile(
    r"(?:₪|nis|ils)\s*(\d{1,3}(?:[,\.\s]\d{3})+|\d{4,6})"
    r"|(\d{1,3}(?:[,\.\s]\d{3})+|\d{4,6})\s*(?:₪|nis|ils|שח|ש\"ח)",
    re.IGNORECASE,
)


class ForageJsonSource:
    name = "Forage JSON"

    def __init__(
        self,
        import_path: Path,
        *,
        source_name: str = "Facebook",
        name: str | None = None,
        max_results: int | None = None,
    ) -> None:
        self.import_path = import_path
        self.source_name = source_name
        self.name = name or self.name
        self.max_results = max_results

    def fetch_listings(self) -> list[Listing]:
        listings: list[Listing] = []
        for path in _resolve_json_paths(self.import_path):
            listings.extend(_read_forage_json(path, source_name=self.source_name))
            if self.max_results is not None and len(listings) >= self.max_results:
                return listings[: self.max_results]
        return listings[: self.max_results] if self.max_results is not None else listings


def _resolve_json_paths(import_path: Path) -> list[Path]:
    path = import_path.expanduser()
    if path.is_file():
        return [path]
    if not path.exists():
        return []
    return sorted(candidate for candidate in path.glob("*.json") if candidate.is_file())


def _read_forage_json(path: Path, *, source_name: str = "Facebook") -> list[Listing]:
    with path.open("r", encoding="utf-8") as json_file:
        payload = json.load(json_file)

    group = payload.get("group") or {}
    posts = payload.get("posts") or []
    if not isinstance(posts, list):
        return []

    listings: list[Listing] = []
    for post in posts:
        if not isinstance(post, dict):
            continue
        listing = _post_to_listing(post, group, source_name=source_name)
        if listing:
            listings.append(listing)
    return listings


def _post_to_listing(
    post: dict[str, object],
    group: dict[str, object],
    *,
    source_name: str = "Facebook",
) -> Listing | None:
    text = _post_text(post)
    if not text:
        return None

    parsed = parse_query(text)
    attributes = post.get("extracted_attributes") if isinstance(post.get("extracted_attributes"), dict) else {}
    price = _attribute_int(attributes, "price") or parsed.max_price or _extract_listing_price(text)
    if _post_rejection_reason(text, price=price):
        return None

    group_name = str(group.get("name") or "").strip()
    group_url = str(group.get("url") or "").strip()
    post_id = str(post.get("id") or "").strip()
    url = _first_post_url(post) or _post_url(group_url=group_url, post_id=post_id)
    external_id = post_id or _fallback_external_id(group_url=group_url, text=text)
    photo_urls = _extract_photo_urls(post)
    location = _listing_location_from_text(text, fallback_city=parsed.city) if source_name == FACEBOOK_MARKETPLACE_SOURCE_NAME else None
    bedrooms = _attribute_float(attributes, "bedrooms") or extract_bedrooms(text)
    rooms = _attribute_float(attributes, "rooms") or ((bedrooms + 1) if bedrooms is not None else parsed.rooms)
    area_sqm = _attribute_float(attributes, "area_sqm") or _extract_marketplace_area_sqm(text)
    entry_date = _attribute_str(attributes, "entry_date") or parsed.entry_date
    summary = _build_marketplace_summary(text, price, location) if source_name == FACEBOOK_MARKETPLACE_SOURCE_NAME else text

    return Listing(
        source=source_name,
        external_id=external_id,
        url=url,
        photo_url=photo_urls[0] if photo_urls else None,
        title=_build_title(group_name, text),
        location=(location.raw_text if location else parsed.city),
        city=(location.city if location and location.city else parsed.city),
        district=(location.district if location else parsed.district),
        neighborhood=(location.neighborhood if location else parsed.neighborhood),
        location_city_id=(location.city_id if location and location.city_id else parsed.location_city_id),
        location_district_id=(location.district_id if location else parsed.location_district_id),
        location_neighborhood_id=(
            location.neighborhood_id if location else parsed.location_neighborhood_id
        ),
        price=price,
        rooms=rooms,
        bedrooms=bedrooms,
        is_broker=_looks_like_broker(text),
        summary=summary,
        raw_text=_build_raw_text(group_name=group_name, group_url=group_url, post=post, text=text),
        photo_count=len(photo_urls),
        photo_urls=photo_urls,
        area_sqm=area_sqm,
        entry_date=entry_date,
        source_posted_at=normalize_source_datetime(post.get("timestamp")),
        features=_extract_features(text),
    )


def _looks_like_sale(text: str, price: int | None = None) -> bool:
    return _sale_rejection_reason(text, price=price) is not None


def _post_rejection_reason(text: str, price: int | None = None) -> str | None:
    return _sale_rejection_reason(text, price=price) or _employment_rejection_reason(text)


def _sale_rejection_reason(text: str, price: int | None = None) -> str | None:
    has_rental_signal = bool(RENTAL_SIGNAL_PATTERN.search(text))
    has_sale_signal = bool(SALE_SIGNAL_PATTERN.search(text))
    if has_sale_signal and not has_rental_signal:
        return "sale_signal"

    if price is not None and price > MAX_RENTAL_PRICE and not has_rental_signal:
        return "high_price_without_rental_signal"
    return None


def _employment_rejection_reason(text: str) -> str | None:
    if EMPLOYMENT_SIGNAL_PATTERN.search(text) and not HOUSING_SIGNAL_PATTERN.search(text):
        return "employment_without_housing_signal"
    return None


def explain_post_rejection(post: dict[str, object]) -> str | None:
    text = _post_text(post)
    if not text:
        return "empty_content"
    parsed = parse_query(text)
    return _post_rejection_reason(text, price=parsed.max_price)


def marketplace_quality_for_post(post: dict[str, object]) -> dict[str, object]:
    text = _post_text(post)
    parsed = parse_query(text)
    location = _listing_location_from_text(text, fallback_city=parsed.city)
    return {
        "rejection_reason": explain_post_rejection(post),
        "price": parsed.max_price,
        "rooms": parsed.rooms,
        "city": location.city if location else parsed.city,
        "city_id": location.city_id if location else parsed.location_city_id,
        "district": location.district if location else parsed.district,
        "district_id": location.district_id if location else parsed.location_district_id,
        "location_raw": location.raw_text if location else None,
    }


def _listing_location_from_text(text: str, *, fallback_city: str | None = None) -> NormalizedLocation | None:
    location_line = _marketplace_location_line(text)
    if location_line:
        normalized = normalize_location_text(_clean_marketplace_location_line(location_line))
        if normalized.city_id or normalized.city:
            return normalized
    normalized_fallback = normalize_location_text(fallback_city)
    if normalized_fallback.city_id or normalized_fallback.city:
        return normalized_fallback
    return None


def _marketplace_location_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if len(lines) < 2:
        return ""
    for line in reversed(lines):
        if _is_price_line(line):
            continue
        if _looks_like_marketplace_location(line):
            return line
    return lines[-1]


def _clean_marketplace_location_line(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", value).strip()
    cleaned = re.sub(r",\s*(?:TA|M|JM|HA|D|Z|S|C)\s*$", "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = cleaned.replace("תל אביב - יפו", "תל אביב")
    return cleaned


def _looks_like_marketplace_location(value: str) -> bool:
    if "," in value:
        return True
    normalized = normalize_location_text(_clean_marketplace_location_line(value))
    return bool(normalized.city_id or normalized.city)


def _is_price_line(value: str) -> bool:
    return bool(re.search(r"(?:₪|nis|ils)\s*[0-9]|[0-9][0-9,.\s]*\s*(?:₪|nis|ils)", value, re.IGNORECASE))


def _extract_listing_price(text: str) -> int | None:
    for match in LISTING_PRICE_PATTERN.finditer(text):
        raw_value = next((group for group in match.groups() if group), "")
        digits = re.sub(r"\D", "", raw_value)
        if not digits:
            continue
        price = int(digits)
        if 500 <= price:
            return price
    return None


def _build_marketplace_summary(text: str, price: int | None, location: NormalizedLocation | None) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    title = _marketplace_title_line(lines)
    parts: list[str] = []
    if _has_rental_signal(text):
        parts.append("Сдается")
    else:
        parts.append("Объявление об аренде")
    if title:
        parts.append(_translate_marketplace_title(title))
    if location and (location.city or location.district or location.neighborhood):
        location_parts = [part for part in (location.city, location.district, location.neighborhood) if part]
        parts.append(f"Локация: {', '.join(location_parts)}")
    if price is not None:
        parts.append(f"Цена: {price:,} ₪".replace(",", " "))
    return ". ".join(part.strip(". ") for part in parts if part).strip() + "."


def _marketplace_title_line(lines: list[str]) -> str:
    for line in lines:
        if _is_price_line(line):
            continue
        if _looks_like_marketplace_location(line):
            continue
        return line
    return ""


def _has_rental_signal(text: str) -> bool:
    return bool(RENTAL_SIGNAL_PATTERN.search(text))


def _translate_marketplace_title(value: str) -> str:
    text = value
    replacements = [
        ("להשכרה", "в аренду"),
        ("השכרה", "аренда"),
        ("משכירים את האולפן המהמם שלנו", "сдаем нашу прекрасную студию"),
        ("יחידת דיור", "жилая единица"),
        ("חדרי שינה", "спальни"),
        ("חדרי אמבטיה", "ванные"),
        ("דירה", "квартира"),
        ("Apartment/condo", "квартира"),
        ("Apartment", "квартира"),
        ("Condo", "квартира"),
        ("Beds", "спальни"),
        ("Bed", "спальня"),
        ("Baths", "ванные"),
        ("Bath", "ванная"),
        ("בית פרטי", "частный дом"),
        ("קוטג", "коттедж"),
        ("פנטהאוז", "пентхаус"),
        ("סטודיו", "студия"),
        ("חדרים", "комнат"),
        ("חדר", "комната"),
        ("מתיווך", "через агента"),
        ("ללא תיווך", "без агента"),
        ("משופצת", "после ремонта"),
        ("מרוהטת", "с мебелью"),
        ("מרפסת", "балкон"),
        ("מהממת", "красивая"),
    ]
    for source, target in replacements:
        text = text.replace(source, target)
    text = re.sub(r"\s+", " ", text).strip(" -|")
    text = text.replace("1 ванные", "1 ванная")
    return text or value


def _clean_text(value: str) -> str:
    text = value.replace("\r", "\n").strip()
    lines = [line.strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _post_text(post: dict[str, object]) -> str:
    parts: list[str] = []
    for field in ("detail_text_clean", "description", "detail_description", "content", "card_text"):
        value = _clean_text(str(post.get(field) or ""))
        if value and value not in parts:
            parts.append(value)
    return "\n".join(part for part in parts if part)


def _attribute_float(attributes: object, key: str) -> float | None:
    if not isinstance(attributes, dict):
        return None
    value = attributes.get(key)
    try:
        return float(str(value).replace(",", ".")) if value is not None and str(value).strip() else None
    except ValueError:
        return None


def _attribute_int(attributes: object, key: str) -> int | None:
    number = _attribute_float(attributes, key)
    return int(number) if number is not None else None


def _attribute_str(attributes: object, key: str) -> str | None:
    if not isinstance(attributes, dict):
        return None
    value = str(attributes.get(key) or "").strip()
    return value or None


def _extract_photo_urls(post: dict[str, object]) -> list[str]:
    urls: list[str] = []
    for field in ("photo_url", "image_url", "thumbnail", "picture", "photo"):
        _append_photo_url(urls, post.get(field))
    for field in ("photo_urls", "image_urls", "images", "photos", "pictures", "media", "attachments"):
        _append_photo_url(urls, post.get(field))
    return urls


def _first_post_url(post: dict[str, object]) -> str:
    for field in ("url", "post_url", "permalink", "link"):
        value = str(post.get(field) or "").strip()
        if value.startswith(("http://", "https://")):
            return value
    return ""


def _append_photo_url(urls: list[str], value: Any) -> None:
    if value is None:
        return
    if isinstance(value, str):
        for item in value.replace("\n", ",").replace("|", ",").replace(";", ",").split(","):
            url = item.strip()
            if _is_supported_photo_url(url) and url not in urls:
                urls.append(url)
        return
    if isinstance(value, dict):
        for key in ("url", "src", "source", "href", "image_url", "photo_url", "thumbnail"):
            _append_photo_url(urls, value.get(key))
        for key in ("image", "photo", "picture", "media", "attachments"):
            _append_photo_url(urls, value.get(key))
        return
    if isinstance(value, list):
        for item in value:
            _append_photo_url(urls, item)


def _is_supported_photo_url(value: str) -> bool:
    if not value:
        return False
    parsed = urlparse(value)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return True
    return Path(value).expanduser().suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}


def _post_url(group_url: str, post_id: str) -> str:
    if group_url and post_id:
        return f"{group_url.rstrip('/')}/posts/{post_id}"
    if group_url:
        return group_url
    if post_id:
        return f"https://www.facebook.com/groups/posts/{post_id}"
    return "https://www.facebook.com/groups"


def _fallback_external_id(group_url: str, text: str) -> str:
    digest = hashlib.sha1(f"{group_url}\n{text}".encode("utf-8")).hexdigest()[:16]
    return digest


def _build_title(group_name: str, text: str) -> str:
    first_line = text.splitlines()[0] if text.splitlines() else text
    title = first_line[:90].strip()
    if group_name and title:
        return f"{group_name}: {title}"
    return title or "Facebook listing"


def _build_raw_text(group_name: str, group_url: str, post: dict[str, object], text: str) -> str:
    parts = []
    if group_name:
        parts.append(f"Group: {group_name}")
    if group_url:
        parts.append(f"Group URL: {group_url}")
    timestamp = str(post.get("timestamp") or "").strip()
    if timestamp:
        parts.append(f"Post timestamp: {timestamp}")
    parts.append(text)
    return "\n".join(parts).strip()


def _extract_features(text: str) -> list[str]:
    found: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(text) and label not in found:
            found.append(label)
    return found


def _extract_marketplace_area_sqm(text: str) -> float | None:
    patterns = [
        r"\b(\d+(?:[.,]\d+)?)\s*(?:square\s+meters|sqm|sq\.?\s*m|m2|м2|м²|кв\.?\s*м|метр(?:ов|а)?)\b",
        r"\b(?:square\s+meters|sqm|sq\.?\s*m|m2|м2|м²|кв\.?\s*м)\s*(\d+(?:[.,]\d+)?)\b",
        r"(\d+(?:[.,]\d+)?)\s*מ[\"״]?ר\b",
    ]
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        value = float(match.group(1).replace(",", "."))
        if 5 <= value <= 1000:
            return value
    return None
