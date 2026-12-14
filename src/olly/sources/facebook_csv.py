from __future__ import annotations

import csv
import hashlib
import re
from pathlib import Path
from urllib.parse import urlparse

from olly.datetime_utils import normalize_source_datetime
from olly.models import Listing
from olly.parsing import extract_bedrooms, parse_query
from olly.sources.komo import FEATURE_PATTERNS
from olly.sources.telegram import _looks_like_broker


TEXT_FIELDS = ("text", "description", "post_text", "message", "body", "content", "summary")
URL_FIELDS = ("url", "post_url", "link", "permalink", "facebook_url")
TITLE_FIELDS = ("title", "headline", "first_line")
GROUP_FIELDS = ("group", "group_name", "source_group", "facebook_group")
GROUP_URL_FIELDS = ("group_url", "group_link")
PHOTO_FIELDS = ("photo_url", "image_url", "thumbnail", "picture", "photo")
PHOTO_LIST_FIELDS = ("photo_urls", "image_urls", "images")
ID_FIELDS = ("external_id", "id", "post_id", "facebook_id")
SOURCE_POSTED_FIELDS = ("source_posted_at", "posted_at", "post_date", "published_at", "timestamp", "created_at", "date")


class FacebookCsvSource:
    name = "Facebook CSV"

    def __init__(self, import_path: Path) -> None:
        self.import_path = import_path

    def fetch_listings(self) -> list[Listing]:
        paths = _resolve_csv_paths(self.import_path)
        listings: list[Listing] = []
        for path in paths:
            listings.extend(self._read_csv(path))
        return listings

    def _read_csv(self, path: Path) -> list[Listing]:
        with path.open("r", encoding="utf-8-sig", newline="") as csv_file:
            reader = csv.DictReader(csv_file)
            if not reader.fieldnames:
                return []

            listings: list[Listing] = []
            for index, row in enumerate(reader, start=1):
                listing = _row_to_listing(row, source_file=path, index=index)
                if listing:
                    listings.append(listing)
            return listings


def _resolve_csv_paths(import_path: Path) -> list[Path]:
    path = import_path.expanduser()
    if path.is_file():
        return [path]
    if not path.exists():
        return []
    return sorted(candidate for candidate in path.glob("*.csv") if candidate.is_file())


def _row_to_listing(row: dict[str, str], source_file: Path, index: int) -> Listing | None:
    normalized = {_normalize_field_name(key): _clean_value(value) for key, value in row.items() if key}

    text = _first_value(normalized, TEXT_FIELDS)
    title = _first_value(normalized, TITLE_FIELDS)
    url = _first_value(normalized, URL_FIELDS)
    group = _first_value(normalized, GROUP_FIELDS)
    group_url = _first_value(normalized, GROUP_URL_FIELDS)

    if not text:
        text = title
    if not text:
        return None

    url = url or group_url or f"facebook-csv://{source_file.name}#{index}"
    external_id = _first_value(normalized, ID_FIELDS) or _external_id(url=url, text=text)
    parsed = parse_query(text)
    photo_urls = _split_urls(_first_value(normalized, PHOTO_LIST_FIELDS))
    photo_url = _first_value(normalized, PHOTO_FIELDS)
    if photo_url and photo_url not in photo_urls:
        photo_urls.insert(0, photo_url)
    features = _extract_features(text)

    return Listing(
        source="Facebook",
        external_id=external_id,
        url=url,
        photo_url=photo_urls[0] if photo_urls else None,
        title=title or _build_title(group, text),
        location=parsed.city,
        city=parsed.city,
        district=parsed.district,
        neighborhood=parsed.neighborhood,
        location_city_id=parsed.location_city_id,
        location_district_id=parsed.location_district_id,
        location_neighborhood_id=parsed.location_neighborhood_id,
        price=parsed.max_price,
        rooms=parsed.rooms,
        bedrooms=extract_bedrooms(text),
        is_broker=_looks_like_broker(text),
        summary=text,
        raw_text=_build_raw_text(group=group, group_url=group_url, text=text),
        photo_count=len(photo_urls),
        photo_urls=photo_urls,
        entry_date=parsed.entry_date,
        source_posted_at=normalize_source_datetime(_first_value(normalized, SOURCE_POSTED_FIELDS)),
        features=features,
    )


def _normalize_field_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", value.strip().lower()).strip("_")


def _clean_value(value: str | None) -> str:
    if value is None:
        return ""
    text = value.replace("\r", "\n").strip()
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _first_value(row: dict[str, str], fields: tuple[str, ...]) -> str:
    for field in fields:
        value = row.get(field, "")
        if value:
            return value
    return ""


def _split_urls(value: str) -> list[str]:
    if not value:
        return []
    urls = [item.strip() for item in re.split(r"[,;\n|]+", value) if item.strip()]
    return _unique(urls)


def _unique(values: list[str]) -> list[str]:
    unique_values: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        unique_values.append(value)
        seen.add(value)
    return unique_values


def _external_id(url: str, text: str) -> str:
    parsed_url = urlparse(url)
    if parsed_url.scheme in ("http", "https") and parsed_url.netloc:
        return url
    digest = hashlib.sha1(f"{url}\n{text}".encode("utf-8")).hexdigest()[:16]
    return digest


def _build_title(group: str, text: str) -> str:
    first_line = text.splitlines()[0] if text.splitlines() else text
    title = first_line[:90].strip()
    if group and title:
        return f"{group}: {title}"
    return title or "Facebook listing"


def _build_raw_text(group: str, group_url: str, text: str) -> str:
    parts = []
    if group:
        parts.append(f"Group: {group}")
    if group_url:
        parts.append(f"Group URL: {group_url}")
    parts.append(text)
    return "\n".join(parts).strip()


def _extract_features(text: str) -> list[str]:
    found: list[str] = []
    for label, pattern in FEATURE_PATTERNS:
        if pattern.search(text) and label not in found:
            found.append(label)
    return found
