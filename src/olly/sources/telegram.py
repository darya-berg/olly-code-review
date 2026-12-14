from __future__ import annotations

import asyncio
import re
from collections import Counter
from pathlib import Path
from typing import Iterable

from olly.location_normalization import aliases_for_legacy_city, normalize_location_text
from olly.datetime_utils import normalize_source_datetime
from olly.models import Listing
from olly.normalization import fuzzy_normalize_city_in_text, normalize_district
from olly.parsing import extract_bedrooms, parse_query
from olly.sources.komo import FEATURE_PATTERNS


RENTAL_SIGNAL_PATTERNS = [
    re.compile(r"\b(?:сда[её]тся|сдается|аренда|сдам|пересда[её]тся|саблет|sublet|rent)\b", re.IGNORECASE),
    re.compile(r"(?:להשכרה|שכירות)", re.IGNORECASE),
]
SEEKING_PATTERNS = [
    re.compile(r"\b(?:ищу|ищем|сниму|снимем|looking for|searching for)\b", re.IGNORECASE),
    re.compile(r"\b(?:семья|пара|человек)\b.{0,80}\bищ(?:ет|ем|у)\b", re.IGNORECASE),
]
NOISE_PATTERNS = [
    re.compile(r"#daily\b", re.IGNORECASE),
    re.compile(r"\bежедневн(?:ый|ого)\s+отчет\b", re.IGNORECASE),
    re.compile(r"\bполезная\s+информация\b", re.IGNORECASE),
    re.compile(r"\bрекомендаци[ия]\b", re.IGNORECASE),
    re.compile(r"\bобработано\s+групп\b", re.IGNORECASE),
    re.compile(r"\bнайдено\s+(?:квартир|саблетов):\s*0\b", re.IGNORECASE),
    re.compile(r"\b(?:обмен|криптовалют|переводы|курс)\b", re.IGNORECASE),
]
UNAVAILABLE_PATTERNS = [
    re.compile(r"(?:^|[\s#.])сдан[аоы]?(?:\b|[.!])", re.IGNORECASE),
    re.compile(r"\bуже\s+сдан[аоы]?\b", re.IGNORECASE),
]
SHORT_TERM_PRICE_PATTERNS = [
    re.compile(r"(?:за|в)\s+(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
    re.compile(r"\b(?:посуточн|суточн)", re.IGNORECASE),
    re.compile(r"(?:per|a)\s+(?:night|day)", re.IGNORECASE),
    re.compile(r"(?:₪|nis|шек).{0,32}(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
    re.compile(r"(?:ночь|сутки|сут\.?|день).{0,32}(?:₪|nis|шек)", re.IGNORECASE),
    re.compile(r"(?:₪|nis|шек)\s*/\s*(?:ночь|сутки|сут\.?|день)", re.IGNORECASE),
]
ROOM_RENTAL_PATTERNS = [
    re.compile(r"\bсдаются\s+комнаты\b", re.IGNORECASE),
    re.compile(r"\bсаблет\s+комнат[ыау]?\b", re.IGNORECASE),
    re.compile(r"\bкомнат[аы]\s+в\s+коммунальн", re.IGNORECASE),
    re.compile(r"\bотдельные\s+закрывающиеся\s+комнаты\b", re.IGNORECASE),
]
PRICE_SIGNAL_PATTERN = re.compile(r"(?:₪|nis|шек|shekel|цена|аренда|שכירות)", re.IGNORECASE)
ROOM_SIGNAL_PATTERN = re.compile(r"\d+(?:[.,]\d+)?\s*(?:комн|комнат|rooms?|חדר)", re.IGNORECASE)
ROOM_PATTERNS = [
    re.compile(r"(?:rooms?|חדרים?)[:\s-]+(\d+(?:[.,]\d+)?)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*(?:комн|комнат|room|rooms|חדר)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*[- ]?\s*к(?:\b|$)", re.IGNORECASE),
]
PRICE_LINE_PATTERNS = [
    re.compile(r"(?:price|rent|שכירות|цена|аренда)[:\s-]*(?:₪|nis|шек)?\s*(\d[\d\s,.]{2,})", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|тысяч[аи]?)\s*(?:₪|nis|шек)?", re.IGNORECASE),
    re.compile(r"(?:цена|аренда|rent|שכירות|💰|💳)[:\s-]*(\d[\d\s,.]{2,})\s*(?:₪|nis|шек)?", re.IGNORECASE),
    re.compile(r"(\d[\d\s,.]{2,})\s*₪", re.IGNORECASE),
    re.compile(r"(\d[\d\s,.]{2,})\s*(?:шек(?:елей)?|nis|shekels?)\b", re.IGNORECASE),
]
PRICE_EXCLUDED_LINE_PATTERN = re.compile(
    r"(?:арнона|ваад|ועד|ארנונה|депозит|залог|\bтел\.?\b|телефон|phone|whatsapp|wa\.me|\+972|📞|📱|#)",
    re.IGNORECASE,
)
AREA_PATTERNS = [
    re.compile(r"(?:flat size|size|area)[:\s~]*(\d+(?:[.,]\d+)?)\s*(?:m²|m2|кв\.?\s*м|sqm)", re.IGNORECASE),
    re.compile(r"(?:площадь|общая площадь)[:\s~]*(\d+(?:[.,]\d+)?)\s*(?:м²|м2|кв\.?\s*м|sqm)", re.IGNORECASE),
    re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:м²|м2|кв\.?\s*м|sqm)", re.IGNORECASE),
]
FLOOR_PATTERNS = [
    re.compile(r"(?:floor|קומה)[:\s]+(-?\d+)\s*/\s*(\d+)", re.IGNORECASE),
    re.compile(r"(?:этаж|קומה)[:\s]+(\d+)\s*(?:из|מתוך)\s*(\d+)", re.IGNORECASE),
    re.compile(r"(\d+)\s*этаж\s*(?:из\s*(\d+))?", re.IGNORECASE),
    re.compile(r"(?:этаж|קומה)[:\s]+(\d+)", re.IGNORECASE),
]
ENTRY_PATTERNS = [
    re.compile(r"(?:въезд|заезд|заселение|доступна|כניסה)\s*[:：-]\s*([^\n]+)", re.IGNORECASE),
    re.compile(r"(?:с|from)\s+\d{1,2}[./-]\d{1,2}(?:[./-]\d{2,4})?", re.IGNORECASE),
    re.compile(r"(?:немедленно|сразу|готова к заезду|מיידית|מוכנה לכניסה)", re.IGNORECASE),
]
STREET_PATTERNS = [
    re.compile(r"(?:улица|ул\.?|רח׳|רחוב)\s+([^\n,|]+)", re.IGNORECASE),
    re.compile(r"📍\s*([A-Za-zА-Яа-яЁё\u0590-\u05FF][^\n,|]{2,50})"),
]


class TelegramSource:
    name = "Telegram"

    def __init__(
        self,
        api_id: int,
        api_hash: str,
        session_name: str,
        channels: list[str],
        message_limit: int = 50,
        media_dir: str | Path = "data/telegram/media",
        download_media: bool = True,
        channel_timeout_seconds: int = 45,
        media_timeout_seconds: int = 8,
        max_photos_per_listing: int = 3,
    ) -> None:
        self.api_id = api_id
        self.api_hash = api_hash
        self.session_name = session_name
        self.channels = [_normalize_channel(channel) for channel in channels]
        self.message_limit = message_limit
        self.media_dir = Path(media_dir).expanduser()
        self.download_media = download_media
        self.channel_timeout_seconds = channel_timeout_seconds
        self.media_timeout_seconds = media_timeout_seconds
        self.max_photos_per_listing = max_photos_per_listing
        self.last_channel_errors: Counter[str] = Counter()

        session_parent = Path(session_name).expanduser().parent
        if str(session_parent) not in ("", "."):
            session_parent.mkdir(parents=True, exist_ok=True)
        if self.download_media:
            self.media_dir.mkdir(parents=True, exist_ok=True)

    async def fetch_listings(self) -> list[Listing]:
        from telethon import TelegramClient

        listings: list[Listing] = []
        self.last_channel_errors = Counter()
        client = TelegramClient(self.session_name, self.api_id, self.api_hash)
        await client.connect()
        try:
            if not await client.is_user_authorized():
                raise RuntimeError("Telegram reader session is not authorized. Run scripts/telegram_login.py first.")

            for channel in self.channels:
                try:
                    channel_listings = await asyncio.wait_for(
                        self._fetch_channel_listings(client, channel),
                        timeout=self.channel_timeout_seconds,
                    )
                except (asyncio.TimeoutError, OSError, ConnectionError) as exc:
                    self.last_channel_errors[_telegram_error_name(exc)] += 1
                    continue
                except Exception as exc:
                    self.last_channel_errors[_telegram_error_name(exc)] += 1
                    continue
                listings.extend(channel_listings)
        finally:
            await client.disconnect()

        return listings

    def summarize_last_channel_errors(self) -> str:
        if not self.last_channel_errors:
            return "-"
        return ",".join(f"{key}:{value}" for key, value in self.last_channel_errors.most_common(8))

    async def _fetch_channel_listings(self, client: object, channel: str) -> list[Listing]:
        listings: list[Listing] = []
        async for message in client.iter_messages(channel, limit=self.message_limit):
            listing = await self._message_to_listing(client, channel, message)
            if listing:
                listings.append(listing)
        return listings

    async def _message_to_listing(self, client: object, channel: str, message: object) -> Listing | None:
        text = _clean_text(getattr(message, "message", "") or getattr(message, "text", "") or "")
        if not _looks_like_listing_text(text):
            return None

        message_id = getattr(message, "id", None)
        if message_id is None:
            return None

        parsed = parse_query(text)
        title = _build_title(channel, text)
        url = f"https://t.me/{channel}/{message_id}"
        features = _extract_features(text)
        normalized_location = normalize_location_text(text)
        city = normalized_location.city or _infer_city_from_text(text) or parsed.city or _infer_city_from_channel(channel)
        district = _clean_district_for_city(parsed.district or _infer_district_from_text(text), city)
        normalized_location = normalize_location_text(text, city_hint=city)
        city = normalized_location.city or city
        district = normalized_location.district or district
        neighborhood = normalized_location.neighborhood or parsed.neighborhood
        street = _extract_street(text)
        floor, total_floors = _extract_floor_info(text)
        entry_date = _extract_entry_date(text) or _clean_entry_date(parsed.entry_date)
        source_posted_at = normalize_source_datetime(getattr(message, "date", None))
        photo_urls = await self._download_message_photos(client, channel, message, message_id) if self.download_media else []
        photo_url = photo_urls[0] if photo_urls else None

        bedrooms = extract_bedrooms(text)
        rooms = _extract_rooms(text)
        if bedrooms is not None and (rooms is None or abs(float(rooms) - bedrooms) <= 0.01):
            rooms = bedrooms + 1

        return Listing(
            source="Telegram",
            external_id=f"{channel}:{message_id}",
            url=url,
            photo_url=photo_url,
            title=title,
            location=_format_location(city, district, street),
            city=city,
            district=district,
            neighborhood=neighborhood,
            location_city_id=normalized_location.city_id or parsed.location_city_id,
            location_district_id=normalized_location.district_id or parsed.location_district_id,
            location_neighborhood_id=normalized_location.neighborhood_id or parsed.location_neighborhood_id,
            price=_extract_price(text),
            rooms=rooms or parsed.rooms,
            bedrooms=bedrooms,
            is_broker=parsed.no_broker is False and _looks_like_broker(text),
            summary=text,
            raw_text=text,
            photo_count=len(photo_urls),
            photo_urls=photo_urls,
            street=street,
            area_sqm=_extract_area_sqm(text),
            floor=floor,
            total_floors=total_floors,
            entry_date=entry_date,
            source_posted_at=source_posted_at,
            features=features,
        )

    async def _download_message_photos(
        self,
        client: object,
        channel: str,
        message: object,
        message_id: int,
    ) -> list[str]:
        media_messages = await self._collect_media_messages(client, channel, message, message_id)
        if not media_messages:
            return []

        channel_dir = self.media_dir / _safe_media_dir_name(channel)
        channel_dir.mkdir(parents=True, exist_ok=True)
        photo_urls: list[str] = []
        for media_message in media_messages[: self.max_photos_per_listing]:
            media_message_id = getattr(media_message, "id", message_id)
            target = channel_dir / str(media_message_id)
            try:
                downloaded = await asyncio.wait_for(
                    client.download_media(media_message, file=str(target)),
                    timeout=self.media_timeout_seconds,
                )
            except (asyncio.TimeoutError, OSError, ConnectionError):
                continue
            except Exception:
                continue
            if downloaded:
                photo_urls.append(str(Path(downloaded).resolve()))
        return photo_urls

    async def _collect_media_messages(
        self,
        client: object,
        channel: str,
        message: object,
        message_id: int,
    ) -> list[object]:
        grouped_id = getattr(message, "grouped_id", None)
        if not grouped_id:
            return [message] if getattr(message, "photo", None) else []

        ids = list(range(max(1, message_id - 10), message_id + 11))
        try:
            nearby_messages = await client.get_messages(channel, ids=ids)
        except Exception:
            return [message] if getattr(message, "photo", None) else []

        media_messages = [
            nearby_message
            for nearby_message in nearby_messages
            if nearby_message
            and getattr(nearby_message, "grouped_id", None) == grouped_id
            and getattr(nearby_message, "photo", None)
        ]
        return sorted(media_messages, key=lambda nearby_message: getattr(nearby_message, "id", 0))


def _normalize_channel(channel: str) -> str:
    value = channel.strip()
    value = re.sub(r"^https?://t\.me/", "", value)
    value = value.strip("/")
    return value.lstrip("@")


def _telegram_error_name(exc: Exception) -> str:
    return type(exc).__name__


def _safe_media_dir_name(channel: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", channel).strip("._") or "channel"


def _clean_text(value: str) -> str:
    text = value.replace("\r", "\n")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _build_title(channel: str, text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    first_line = lines[0] if lines else text
    for line in lines:
        lowered = line.lower()
        if lowered.startswith(("опубликуйте", "здравствуйте", "добрый день", "доброе утро")):
            continue
        if any(pattern.search(line) for pattern in RENTAL_SIGNAL_PATTERNS) or ROOM_SIGNAL_PATTERN.search(line):
            first_line = line
            break
    title = first_line[:90].strip()
    return title or f"Telegram listing from {channel}"


def _infer_city_from_channel(channel: str) -> str | None:
    lowered = channel.lower()
    if "haifa" in lowered:
        return _normalize_city_display("haifa")
    if "telaviv" in lowered or "tlv" in lowered:
        return _normalize_city_display("tel aviv")
    if "batyam" in lowered:
        return _normalize_city_display("bat yam")
    if "krayot" in lowered:
        return _normalize_city_display("krayot")
    return None


def _infer_city_from_text(text: str) -> str | None:
    lowered = text.lower()
    priority_aliases = (
        ("криат моцкин", "кириат моцкин", "кирьят моцкин", "kiryat motzkin"),
        ("криат бялик", "кириат бялик", "кирьят бялик", "kiryat bialik"),
        ("криат хаим", "кириат хаим", "кирьят хаим", "kiryat haim", "kiryat hayim"),
        ("криат ата", "кириат ата", "кирьят ата", "kiryat ata"),
        ("криат ям", "кириат ям", "кирьят ям", "кирьят-ям", "кирьят-яме", "kiryat yam"),
        ("крийот", "крайот", "krayot"),
        ("рамат ган", "ramat gan"),
        ("бат ям", "бат-ям", "bat yam"),
        ("петах тиква", "петах-тиква", "петах тикве", "петах-тикве", "petah tikva"),
        ("ришон ле цион", "ришон-ле-цион", "rishon lezion", "rishon le zion"),
        ("нетания", "нетании", "нетанию", "netanya"),
        ("иерусалим", "иерусалиме", "jerusalem"),
        ("герцлия", "герцлии", "herzliya"),
        ("нагария", "нагарии", "nahariya", "naharia"),
        ("реховот", "реховоте", "rehovot"),
        ("холон", "холоне", "holon"),
        ("ашдод", "ашдоде", "ashdod"),
        ("акко", "akko", "acco", "acre"),
        ("хайфа", "хайфе", "хайфу", "хацфа", "хацфе", "haifa"),
        ("тель авив", "тель-авив", "tel aviv"),
    )
    for aliases in priority_aliases:
        for alias in aliases:
            city = _normalize_city_display(alias)
            if city and alias in lowered:
                return city
    for alias in (
        "פתח תקווה",
        "ראשון לציון",
        "קרית מוצקין",
        "קריית מוצקין",
        "קרית ביאליק",
        "קריית ביאליק",
        "קרית חיים",
        "קריית חיים",
        "קרית אתא",
        "קריית אתא",
        "קרית ים",
        "קריית ים",
        "רמת גן",
        "בת ים",
        "נתניה",
        "ירושלים",
        "חיפה",
        "תל אביב",
        "הרצליה",
        "חולון",
        "אשדוד",
        "רחובות",
        "נהריה",
        "עכו",
        "קריות",
    ):
        city = _normalize_city_display(alias)
        if city and alias in text:
            return city
    for alias in sorted(aliases_for_legacy_city(), key=len, reverse=True):
        if len(alias) < 3 or alias in {"та", "rg", "рг"}:
            continue
        city = _normalize_city_display(alias)
        if city and alias in lowered:
            return city
    return fuzzy_normalize_city_in_text(lowered)


def _normalize_city_display(value: str) -> str | None:
    return normalize_location_text(value).city


def _infer_district_from_text(text: str) -> str | None:
    lowered = text.lower()
    for alias in ("яд элияху", "керем", "керем а-тейманим", "адар", "hadar"):
        if alias in lowered:
            if alias == "яд элияху":
                return normalize_district("яд элиягу") or "Яд-Элиягу"
            if alias in ("адар", "hadar"):
                return "Адар"
            return "Керем а-Тейманим"
    return None


def _clean_district_for_city(district: str | None, city: str | None) -> str | None:
    if city != "Тель-Авив" and district == "Яффо":
        return None
    return district


def _looks_like_broker(text: str) -> bool:
    lowered = text.lower()
    broker_terms = (
        "маклер",
        "риэлтор",
        "риелтор",
        "агент",
        "агентство",
        "broker",
        "agent",
        "agency",
        "realtor",
        "תיווך",
        "מתיווך",
        "סוכנות",
    )
    no_broker_terms = (
        "без маклера",
        "без брокера",
        "без риэлтора",
        "без риелтора",
        "без агента",
        "без посредника",
        "без посредников",
        "от хозяина",
        "от собственника",
        "от владельца",
        "no broker",
        "no agent",
        "direct from owner",
        "private owner",
        "ללא תיווך",
        "לא מתיווך",
    )
    if any(term in lowered for term in no_broker_terms) or re.search(r"(?<![\w\u0590-\u05FF])פרטי(?![\w\u0590-\u05FF])", lowered):
        return False
    return any(term in lowered for term in broker_terms)


def _extract_features(text: str) -> list[str]:
    found: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(text) and label not in found:
            found.append(label)
    return found


def _looks_like_listing_text(text: str) -> bool:
    if not text:
        return False
    lowered = text.lower()
    if any(pattern.search(lowered) for pattern in NOISE_PATTERNS):
        return False
    if any(pattern.search(lowered) for pattern in SEEKING_PATTERNS):
        return False
    if _looks_unavailable(text):
        return False
    if _looks_like_room_rental(text):
        return False

    has_price = _extract_price(text) is not None or bool(PRICE_SIGNAL_PATTERN.search(text) and re.search(r"\d[\d\s,.]{2,}", text))
    has_rooms = bool(ROOM_SIGNAL_PATTERN.search(text))
    has_rental_signal = any(pattern.search(text) for pattern in RENTAL_SIGNAL_PATTERNS)
    has_city = _infer_city_from_text(text) is not None
    return has_price and (has_rooms or has_rental_signal or has_city)


def _looks_like_daily_short_term(text: str) -> bool:
    return any(pattern.search(text) for pattern in SHORT_TERM_PRICE_PATTERNS)


def _looks_unavailable(text: str) -> bool:
    return any(pattern.search(text) for pattern in UNAVAILABLE_PATTERNS)


def _looks_like_room_rental(text: str) -> bool:
    return any(pattern.search(text) for pattern in ROOM_RENTAL_PATTERNS)


def _extract_price(text: str) -> int | None:
    values: list[int] = []
    for line in text.splitlines():
        if PRICE_EXCLUDED_LINE_PATTERN.search(line) and not re.search(r"(?:цена|аренда|rent|שכירות)", line, re.IGNORECASE):
            continue
        for pattern in PRICE_LINE_PATTERNS:
            match = pattern.search(line)
            if not match:
                continue
            value = _parse_price_match(match)
            if value and 1500 <= value <= 30000:
                values.append(value)
                break
        if values and re.search(r"(?:цена|аренда|rent|שכירות|💰|💳)", line, re.IGNORECASE):
            return values[0]
    return values[0] if values else None


def _extract_rooms(text: str) -> float | None:
    for line in text.splitlines():
        for pattern in ROOM_PATTERNS:
            match = pattern.search(line)
            if match:
                return _parse_float(match.group(1))
    return None


def _extract_area_sqm(text: str) -> float | None:
    for pattern in AREA_PATTERNS:
        match = pattern.search(text)
        if match:
            return _parse_float(match.group(1))
    return None


def _extract_floor_info(text: str) -> tuple[int | None, int | None]:
    for pattern in FLOOR_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        floor = _parse_int(match.group(1))
        total = _parse_int(match.group(2)) if len(match.groups()) >= 2 and match.group(2) else None
        return floor, total
    return None, None


def _extract_entry_date(text: str) -> str | None:
    for pattern in ENTRY_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        if match.groups():
            return match.group(1).strip(" .;,-")
        return match.group(0).strip(" .;,-")
    return None


def _clean_entry_date(value: str | None) -> str | None:
    if not value:
        return None
    if re.search(r"(?:₪|שכירות|цена|аренда)", value, re.IGNORECASE):
        return None
    return value


def _extract_street(text: str) -> str | None:
    for pattern in STREET_PATTERNS:
        match = pattern.search(text)
        if not match:
            continue
        value = match.group(1).strip(" .;,-")
        if len(value) >= 3 and not _infer_city_from_text(value):
            return value
    return None


def _format_location(*parts: str | None) -> str | None:
    values = [part for part in parts if part]
    return ", ".join(values) if values else None


def _parse_int(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"-?\d+", value)
    return int(match.group(0)) if match else None


def _parse_price_match(match: re.Match[str]) -> int | None:
    raw_value = match.group(1)
    if re.search(r"(?:тыс\.?|тысяч[аи]?)", match.group(0), re.IGNORECASE):
        value = _parse_float(raw_value)
        return int(value * 1000) if value is not None else None
    value = _parse_float(raw_value)
    return int(value) if value is not None else None


def _parse_float(value: str | None) -> float | None:
    if not value:
        return None
    cleaned = re.sub(r"[^\d,.-]", "", value)
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        if re.fullmatch(r"-?\d{1,3}(?:,\d{3})+", cleaned):
            cleaned = cleaned.replace(",", "")
        else:
            cleaned = cleaned.replace(",", ".")
    if " " in cleaned and re.fullmatch(r"-?\d{1,3}(?:\s\d{3})+", cleaned):
        cleaned = cleaned.replace(" ", "")
    try:
        return float(cleaned)
    except ValueError:
        return None


def summarize_listings(listings: Iterable[Listing]) -> str:
    lines: list[str] = []
    for index, listing in enumerate(listings, start=1):
        parts = [
            f"{index}. {listing.title}",
            f"   url={listing.url}",
            f"   city={listing.city or '-'} district={listing.district or '-'} street={listing.street or '-'}",
            f"   price={listing.price or '-'} rooms={listing.rooms or '-'} area={listing.area_sqm or '-'} floor={listing.floor or '-'}",
            f"   broker={listing.is_broker} entry={listing.entry_date or '-'} features={', '.join(listing.features) or '-'}",
        ]
        lines.extend(parts)
    return "\n".join(lines)
