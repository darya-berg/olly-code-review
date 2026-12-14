from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup, Tag

from olly.location_normalization import normalize_location_text
from olly.models import Listing
from olly.safe_media import trusted_source_url
from olly.normalization import normalize_district
from olly.parsing import extract_bedrooms


BASE_URL = "https://www.komo.co.il"
KOMO_RENT_PATH = "/code/nadlan/apartments-for-rent.asp"
BROKER_TERMS = ("מתיווך", "broker", "agent", "agency", "realtor", "real estate")
DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/135.0 Safari/537.36"
    )
}
FEATURE_PATTERNS = [
    ("лифт", re.compile(r"(?:\bлифт\b|\belevator\b|\bמעלית\b)", re.IGNORECASE)),
    ("парковка", re.compile(r"(?:\bпарковк\w*\b|\bparking\b|\bחניה\b)", re.IGNORECASE)),
    ("кондиционер", re.compile(r"(?:\bкондиционер\w*\b|\bac\b|\bair conditioning\b|\bמיזוג\b)", re.IGNORECASE)),
    ("мамад", re.compile(r"(?:\bмамад\b|\bзащищ[её]нн(?:ая|ую|ой)\s+комнат\w*\b|\bбомбоубежищ\w*\b|\bубежищ\w*\b|\bmamad\b|\bsafe room\b|\bprotected room\b|\bbomb shelter\b|ממ[\"״׳']ד|(?<![\u0590-\u05FF])ממד(?![\u0590-\u05FF])|\bמרחב\s+מוגן\b)", re.IGNORECASE)),
    ("мамак", re.compile(r"(?:\bмамак\b|\bмамк\b|\bmamak\b|\bmamk\b|\bmmc\b|ממ[\"״׳']ק|(?<![\u0590-\u05FF])ממק(?![\u0590-\u05FF]))", re.IGNORECASE)),
    ("миклат", re.compile(r"(?:\bмиклат\b|\bmiklat\b|\bמקלט\b)", re.IGNORECASE)),
    ("махсан", re.compile(r"(?:\bмахсан\b|\bstorage\b|(?<![\u0590-\u05FF])ו?מחסן(?![\u0590-\u05FF]))", re.IGNORECASE)),
    ("балкон", re.compile(r"(?:\bбалкон\b|\bbalcony\b|\bמרפסת\b)", re.IGNORECASE)),
    ("с мебелью", re.compile(r"(?:\bмебел\w*\b|\bfurnished\b|\bמרוהט\w*\b)", re.IGNORECASE)),
    ("можно с животными", re.compile(r"(?:\bpet friendly\b|בעלי חיים|חיות מחמד|можно с (?:собакой|котом|кошкой)|с животн)", re.IGNORECASE)),
    (
        "без агента",
        re.compile(
            r"(?:без\s+(?:маклера|агента|посредник(?:а|ов))|от\s+(?:хозяина|собственника|владельца)|\bno\s+(?:broker|agent)\b|\bdirect\s+from\s+owner\b|\bprivate\s+owner\b|ללא\s+תיווך|לא\s+מתיווך|(?<![\w\u0590-\u05FF])פרטי(?![\w\u0590-\u05FF]))",
            re.IGNORECASE,
        ),
    ),
]


class KomoSource:
    name = "Komo"
    confirms_live_presence = True

    def __init__(self, city_name: str, *, enrich_details: bool = True, max_price: int | None = None, max_results: int | None = None) -> None:
        if max_price is not None and max_price <= 0:
            raise ValueError("max_price must be positive")
        self.city_name = city_name
        self.enrich_details = enrich_details
        self.max_price = max_price
        self.max_results = max_results
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)

    def fetch_listings(self) -> list[Listing]:
        params = {"cityName": self.city_name, "nehes": "1"}
        if self.max_price is not None:
            params.update({"toPrice": str(self.max_price), "priceOnly": "1"})
        response = self.session.get(
            urljoin(BASE_URL, KOMO_RENT_PATH),
            params=params,
            timeout=30,
        )
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")
        cards = soup.select(".View_Ad_Details")

        listings: list[Listing] = []
        for card in cards:
            listing = self._parse_card(card)
            if listing and (self.max_price is None or listing.price is not None and 500 <= listing.price <= self.max_price):
                listings.append(listing)
                if self.max_results is not None and len(listings) >= self.max_results:
                    break
        return listings

    def _parse_card(self, card: Tag) -> Listing | None:
        link_tag = card.select_one("a.tdKotarotInner") or card.select_one('a[href*="details/?modaaNum="]')
        if not link_tag or not link_tag.get("href"):
            return None

        card_id = card.get("id", "")
        external_id_match = re.search(r"(\d+)$", card_id) or re.search(r"modaaNum=(\d+)", link_tag["href"])
        if not external_id_match:
            return None
        external_id = external_id_match.group(1)

        title_tag = card.select_one("span.LinkModaaTitle") or link_tag
        price_tag = card.select_one("td.tdPrice") or card.select_one(".price")
        details_tag = card.select_one("td.tdMoreDetails") or card.select_one(".description")
        image_tag = card.select_one("td.tdGallery img") or card.select_one(".image__wrapper img") or card.select_one("img")

        title = self._clean_text(title_tag.get_text(" ", strip=True) if title_tag else "")
        raw_details = self._clean_text(details_tag.get_text(" ", strip=True) if details_tag else "")
        details = self._clean_details(raw_details)
        price = self._extract_price(price_tag.get_text(" ", strip=True) if price_tag else "")
        rooms = self._extract_rooms(raw_details)
        area_sqm = self._extract_area_sqm(raw_details)
        floor, total_floors = self._extract_floor_info(raw_details)
        location, city, district, street = self._split_location(title)
        url = urljoin(BASE_URL, link_tag["href"])
        photo_url = None
        if image_tag and image_tag.get("src") and not re.search(r"[?&]picNum=0(?:&|$)", str(image_tag["src"]), re.I):
            photo_url = _normalize_komo_photo_url(urljoin(BASE_URL, image_tag["src"]))
        is_broker = self._detect_broker(raw_details)
        detail_info = self._fetch_detail_info(url) if self.enrich_details else _empty_detail_info()
        detail_description = detail_info["description"]
        raw_detail_description = detail_info["raw_description"]
        bedrooms = extract_bedrooms(f"{raw_details}\n{raw_detail_description}")
        if bedrooms is not None and rooms is None:
            rooms = bedrooms + 1
        photo_urls = detail_info["photo_urls"]
        if photo_url:
            photo_urls = self._unique_urls([*photo_urls, photo_url])
        photo_url = photo_urls[0] if photo_urls else photo_url
        features = self._extract_features(f"{title}\n{raw_details}\n{raw_detail_description}")
        entry_date = self._extract_entry_date(raw_detail_description)
        source_posted_at = detail_info["source_posted_at"]
        normalized_location = normalize_location_text(
            f"{location or ''}\n{title}\n{raw_details}\n{raw_detail_description}",
            city_hint=city,
        )
        city = normalized_location.city or city
        district = normalized_location.district or district
        neighborhood = normalized_location.neighborhood

        return Listing(
            source="Komo",
            external_id=external_id,
            url=url,
            photo_url=photo_url,
            title=title or f"Komo listing {external_id}",
            location=location,
            city=city,
            district=district,
            neighborhood=neighborhood,
            location_city_id=normalized_location.city_id,
            location_district_id=normalized_location.district_id,
            location_neighborhood_id=normalized_location.neighborhood_id,
            price=price,
            rooms=rooms,
            bedrooms=bedrooms,
            is_broker=is_broker,
            summary=detail_description or details or "No summary parsed",
            raw_text=f"{title}\n{details}\n{raw_detail_description}".strip(),
            photo_count=len(photo_urls),
            photo_urls=photo_urls,
            street=street,
            area_sqm=area_sqm,
            floor=floor,
            total_floors=total_floors,
            entry_date=entry_date,
            source_posted_at=str(source_posted_at) if source_posted_at else None,
            features=features,
        )

    @staticmethod
    def _clean_text(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip()

    @classmethod
    def _clean_details(cls, value: str) -> str:
        text = cls._clean_text(value)
        text = text.replace("דירה ", "")
        text = re.sub(r"^\d+(?:[.,]\d+)?\s*חדרים?\s*", "", text).strip()
        text = text.replace("קומה:", "этаж ")
        text = text.replace("מתוך", "из")
        text = text.replace('מ"ר', "м²")
        text = text.replace("מתיווך", "через агента")
        return text

    @staticmethod
    def _extract_price(value: str) -> int | None:
        digits = re.sub(r"[^\d]", "", value)
        return int(digits) if digits else None

    @staticmethod
    def _extract_rooms(value: str) -> float | None:
        match = re.search(r"(\d+(?:[.,]\d+)?)\s*חדר", value)
        if not match:
            return None
        try:
            return float(match.group(1).replace(",", "."))
        except ValueError:
            return None

    @staticmethod
    def _detect_broker(value: str) -> bool:
        lowered = value.lower()
        return any(term in lowered for term in BROKER_TERMS)

    @staticmethod
    def _extract_area_sqm(value: str) -> float | None:
        match = re.search(r"\((\d+(?:[.,]\d+)?)\s*מ[\"״']?ר\)", value)
        if not match:
            return None
        try:
            return float(match.group(1).replace(",", "."))
        except ValueError:
            return None

    @staticmethod
    def _extract_floor_info(value: str) -> tuple[int | None, int | None]:
        match = re.search(r"קומה[:\s]+(\d+)\s+מתוך\s+(\d+)", value)
        if match:
            return int(match.group(1)), int(match.group(2))

        match = re.search(r"קומה[:\s]+(\d+)", value)
        if match:
            return int(match.group(1)), None

        return None, None

    @staticmethod
    def _extract_features(value: str) -> list[str]:
        found: list[str] = []
        for label, pattern in FEATURE_PATTERNS:
            if pattern.search(value) and label not in found:
                found.append(label)
        return found

    def _fetch_detail_info(self, url: str) -> dict[str, object]:
        if not trusted_source_url(url, "komo.co.il"):
            return _empty_detail_info()
        try:
            response = self.session.get(url, timeout=30, allow_redirects=False)
            response.raise_for_status()
        except requests.RequestException:
            return _empty_detail_info()

        soup = BeautifulSoup(response.text, "html.parser")
        photo_urls = self._extract_photo_urls(soup)
        source_posted_at = self._extract_source_posted_at(soup)
        detail_description = self._extract_detail_description(soup)
        if detail_description:
            cleaned = self._clean_detail_description(detail_description)
            display_description = cleaned
            if self._looks_truncated_detail(soup, cleaned):
                display_description = self._trim_incomplete_tail(cleaned)
            return {
                "description": display_description,
                "raw_description": cleaned,
                "photo_urls": photo_urls,
                "source_posted_at": source_posted_at,
            }

        meta_description = soup.find("meta", attrs={"name": "Description"})
        if meta_description and meta_description.get("content"):
            cleaned = self._clean_detail_description(meta_description["content"])
            return {
                "description": cleaned,
                "raw_description": cleaned,
                "photo_urls": photo_urls,
                "source_posted_at": source_posted_at,
            }

        og_description = soup.find("meta", attrs={"property": "og:description"})
        if og_description and og_description.get("content"):
            cleaned = self._clean_detail_description(og_description["content"])
            return {
                "description": cleaned,
                "raw_description": cleaned,
                "photo_urls": photo_urls,
                "source_posted_at": source_posted_at,
            }

        return {"description": "", "raw_description": "", "photo_urls": photo_urls, "source_posted_at": source_posted_at}

    @staticmethod
    def _extract_detail_description(soup: BeautifulSoup) -> str:
        description_tag = soup.select_one("#teurParent > #teurWrap") or soup.select_one("#teurWrap")
        if not description_tag:
            return ""
        return description_tag.get_text("\n", strip=True)

    def _extract_photo_urls(self, soup: BeautifulSoup) -> list[str]:
        urls: list[str] = []
        gallery_images = soup.select(".desktopPics img, .swiperMobile img")
        for image in gallery_images or soup.select("img"):
            src = image.get("src") or image.get("data-src") or image.get("data-lazy") or image.get("data-original")
            if not src:
                continue
            if "/api/modaot/tmunot/showPic/" not in src:
                continue
            if re.search(r"[?&]picNum=0(?:&|$)", src, re.I):
                continue
            urls.append(_normalize_komo_photo_url(urljoin(BASE_URL, src)))
        return self._unique_urls(urls)

    @staticmethod
    def _unique_urls(urls: list[str]) -> list[str]:
        unique: list[str] = []
        seen_keys: set[str] = set()
        for url in urls:
            key_match = re.search(r"picNum=(\d+)", url)
            key = key_match.group(1) if key_match else url
            if key not in seen_keys:
                unique.append(url)
                seen_keys.add(key)
        return unique

    @classmethod
    def _clean_detail_description(cls, value: str) -> str:
        text = value.replace("\r", "\n")
        lines = [cls._clean_text(line) for line in text.splitlines()]
        cleaned_lines = [line for line in lines if line]
        return "\n".join(cleaned_lines)

    @staticmethod
    def _looks_truncated_detail(soup: BeautifulSoup, description: str) -> bool:
        if not soup.select_one("#seeMore"):
            return False
        if len(description) < 350:
            return False
        return not bool(re.search(r"[.!?…]$", description.strip()))

    @staticmethod
    def _trim_incomplete_tail(description: str) -> str:
        lines = [line.strip() for line in description.splitlines() if line.strip()]
        if len(lines) >= 2 and not re.search(r"[.!?…]$", lines[-1]):
            return "\n".join(lines[:-1]).strip()

        sentence_endings = list(re.finditer(r"[.!?…](?:\s|$)", description))
        if sentence_endings:
            trimmed = description[: sentence_endings[-1].end()].strip()
            if len(trimmed) >= 80:
                return trimmed

        return description

    @staticmethod
    def _extract_entry_date(value: str) -> str | None:
        if not value:
            return None
        if "כניסה מיידית" in value:
            return "сразу"

        match = re.search(r"כניסה\s+([^|\n]+)", value)
        if match:
            entry = match.group(1).strip(" -|")
            if entry:
                return entry

        return None

    @classmethod
    def _extract_source_posted_at(cls, soup: BeautifulSoup, *, now: datetime | None = None) -> str | None:
        tag = soup.select_one(".m_updateDate")
        if not tag:
            return None
        return cls._parse_relative_update_time(tag.get_text(" ", strip=True), now=now)

    @staticmethod
    def _parse_relative_update_time(value: str, *, now: datetime | None = None) -> str | None:
        text = re.sub(r"\s+", " ", value).strip()
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)

        if re.search(r"(?:דקות|דקה)", text):
            amount_match = re.search(r"(\d+)", text)
            amount = int(amount_match.group(1)) if amount_match else 1
            updated_at = current - timedelta(minutes=amount)
        elif re.search(r"(?:שעות|שעה)", text):
            amount_match = re.search(r"(\d+)", text)
            amount = int(amount_match.group(1)) if amount_match else 1
            updated_at = current - timedelta(hours=amount)
        elif re.search(r"(?:ימים|יום)", text):
            amount_match = re.search(r"(\d+)", text)
            amount = int(amount_match.group(1)) if amount_match else 1
            updated_at = current - timedelta(days=amount)
        else:
            return None

        return updated_at.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _split_location(title: str) -> tuple[str | None, str | None, str | None, str | None]:
        if not title:
            return None, None, None, None

        parts = [part.strip() for part in title.split(",") if part.strip()]
        location = title

        city = None
        district = None
        street = None

        if parts and "תל אביב" in parts[0]:
            city = normalize_location_text("תל אביב").city
        elif parts:
            city = normalize_location_text(parts[0]).city or parts[0]

        if len(parts) >= 2:
            district = normalize_district(parts[1])

        if len(parts) >= 3:
            street = parts[2]

        return location, city, district, street


def _empty_detail_info() -> dict[str, object]:
    return {"description": "", "raw_description": "", "photo_urls": [], "source_posted_at": None}


def _normalize_komo_photo_url(url: str) -> str:
    parsed = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parsed.query, keep_blank_values=True) if key != "picSize"]
    query.append(("picSize", "b"))
    return urlunparse(parsed._replace(query=urlencode(query)))


def enrich_listing_photos_from_detail(listing, *, max_photos: int = 4, timeout_seconds: int = 15) -> None:
    if getattr(listing, "source", None) != "Komo" or not getattr(listing, "url", None):
        return

    existing_photo_urls = _normalized_listing_photo_urls(listing)
    if not existing_photo_urls:
        listing.photo_url = None
        listing.photo_urls = []
        listing.photo_count = 0
    if existing_photo_urls:
        listing.photo_url = existing_photo_urls[0]
        listing.photo_urls = existing_photo_urls
        listing.photo_count = max(getattr(listing, "photo_count", 0) or 0, len(existing_photo_urls))

    if not trusted_source_url(listing.url, "komo.co.il"):
        return
    source = KomoSource(city_name="", enrich_details=False)
    try:
        response = source.session.get(listing.url, timeout=timeout_seconds, allow_redirects=False)
        response.raise_for_status()
    except requests.RequestException:
        return

    soup = BeautifulSoup(response.text, "html.parser")
    detail_photo_urls = source._extract_photo_urls(soup)
    photo_urls = source._unique_urls([*detail_photo_urls, *existing_photo_urls])[:max_photos]
    if not photo_urls:
        return

    listing.photo_url = photo_urls[0]
    listing.photo_urls = photo_urls
    listing.photo_count = len(photo_urls)


def _normalized_listing_photo_urls(listing) -> list[str]:
    photo_urls = []
    for url in [getattr(listing, "photo_url", None), *getattr(listing, "photo_urls", [])]:
        if url and not re.search(r"[?&]picNum=0(?:&|$)", url, re.I):
            photo_urls.append(_normalize_komo_photo_url(url))
    return KomoSource._unique_urls(photo_urls)
