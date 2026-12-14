from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from olly.config import BASE_DIR


DEFAULT_OUTPUT_DIR = BASE_DIR / "data" / "yad2" / "imports"
DEFAULT_USAGE_DIR = BASE_DIR / "data" / "yad2" / "runtime"
BLOCK_PATTERNS = (
    "shieldsquare captcha",
    "validate.perfdrive.com",
    "captcha",
    "access denied",
    "403 forbidden",
)
SUPPORTED_AD_TYPES = {"private", "commercial"}


class Yad2PlaywrightProvider:
    def __init__(
        self,
        location: str = "Tel Aviv",
        max_results: int = 20,
        daily_max_results: int = 1000,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        usage_dir: Path = DEFAULT_USAGE_DIR,
        timeout_seconds: int = 300,
        start_urls: list[str] | None = None,
        headless: bool = True,
        wait_ms: int = 5000,
        scrolls: int = 2,
        detail_enrich_limit: int = 3,
        proxy_server: str | None = None,
        proxy_username: str | None = None,
        proxy_password: str | None = None,
    ) -> None:
        self.location = location
        self.max_results = max_results
        self.daily_max_results = daily_max_results
        self.output_dir = output_dir
        self.usage_dir = usage_dir
        self.timeout_seconds = timeout_seconds
        self.start_urls = start_urls or []
        self.headless = headless
        self.wait_ms = wait_ms
        self.scrolls = scrolls
        self.detail_enrich_limit = detail_enrich_limit
        self.proxy_server = proxy_server
        self.proxy_username = proxy_username
        self.proxy_password = proxy_password

    def collect(self) -> tuple[Path, int, int]:
        remaining = max(self.daily_max_results - self._usage_today(), 0)
        if remaining <= 0:
            raise RuntimeError(
                f"Yad2 Playwright daily result cap reached: {self._usage_today()}/{self.daily_max_results}."
            )

        requested_results = min(max(self.max_results, 1), remaining)
        raw_items = self._collect_items(requested_results)
        output_path = self._write_items(raw_items)
        self._record_usage(len(raw_items))
        return output_path, len(raw_items), self._usage_today()

    def _collect_items(self, max_results: int) -> list[dict[str, Any]]:
        if not self.start_urls:
            raise RuntimeError(
                f"Yad2 Playwright provider does not have a start URL for {self.location}. "
                "Add the city to YAD2_START_URLS_BY_CITY before using OLLY_YAD2_PROVIDER=playwright."
            )

        items: list[dict[str, Any]] = []
        for url in self.start_urls:
            items.extend(
                _extract_items_from_search_page(
                    url=url,
                    location=self.location,
                    max_results=max_results - len(items),
                    headless=self.headless,
                    wait_ms=self.wait_ms,
                    timeout_ms=self.timeout_seconds * 1000,
                    scrolls=self.scrolls,
                    detail_enrich_limit=self.detail_enrich_limit,
                    proxy_server=self.proxy_server,
                    proxy_username=self.proxy_username,
                    proxy_password=self.proxy_password,
                )
            )
            if len(items) >= max_results:
                break
        return items[:max_results]

    def _write_items(self, items: list[dict[str, Any]]) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_location = _safe_filename(self.location)
        output_path = self.output_dir / f"{timestamp}_yad2_{safe_location}_playwright.json"
        with output_path.open("w", encoding="utf-8") as json_file:
            json.dump({"listings": items}, json_file, ensure_ascii=False, indent=2)
            json_file.write("\n")
        return output_path

    def _usage_today(self) -> int:
        path = self._usage_path()
        if not path.exists():
            return 0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 0
        return int(payload.get("results", 0) or 0)

    def _record_usage(self, result_count: int) -> None:
        self.usage_dir.mkdir(parents=True, exist_ok=True)
        payload = {"date": date.today().isoformat(), "results": self._usage_today() + result_count}
        self._usage_path().write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    def _usage_path(self) -> Path:
        return self.usage_dir / f"playwright_usage_{date.today().isoformat()}.json"


def _extract_items_from_search_page(
    *,
    url: str,
    location: str,
    max_results: int,
    headless: bool,
    wait_ms: int,
    timeout_ms: int,
    scrolls: int,
    detail_enrich_limit: int = 0,
    proxy_server: str | None = None,
    proxy_username: str | None = None,
    proxy_password: str | None = None,
) -> list[dict[str, Any]]:
    if max_results <= 0:
        return []

    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "OLLY_YAD2_PROVIDER=playwright requires the optional Playwright runtime. "
            "Install it in the runtime environment before enabling this provider."
        ) from exc

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=headless,
            proxy=_playwright_proxy_config(
                server=proxy_server,
                username=proxy_username,
                password=proxy_password,
            ),
        )
        page = browser.new_page(
            viewport={"width": 1365, "height": 900},
            locale="he-IL",
            user_agent=(
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
            for _ in range(scrolls):
                page.mouse.wheel(0, 900)
                page.wait_for_timeout(1000)
            html = page.content()
            next_data = _extract_next_data(html)
            if not next_data and _looks_blocked(html):
                raise RuntimeError(f"Yad2 Playwright page for {location} appears blocked or captcha-protected.")
            if not next_data:
                raise RuntimeError(f"Yad2 Playwright page for {location} did not include __NEXT_DATA__.")

            items = _extract_yad2_items(next_data)[:max_results]
            _enrich_items_from_detail_pages(
                page=page,
                items=items,
                limit=detail_enrich_limit,
                wait_ms=wait_ms,
                timeout_ms=timeout_ms,
            )
        finally:
            browser.close()
    return items


def _extract_next_data(html: str) -> str:
    match = re.search(r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', html, re.S)
    return match.group(1) if match else ""


def _looks_blocked(html: str) -> bool:
    lowered = html.lower()
    return any(pattern in lowered for pattern in BLOCK_PATTERNS)


def _playwright_proxy_config(
    *,
    server: str | None,
    username: str | None,
    password: str | None,
) -> dict[str, str] | None:
    if not server:
        return None
    config = {"server": server}
    if username:
        config["username"] = username
    if password:
        config["password"] = password
    return config


def _extract_yad2_items(next_data_json: str) -> list[dict[str, Any]]:
    try:
        payload = json.loads(next_data_json)
    except json.JSONDecodeError:
        return []

    items: list[dict[str, Any]] = []
    seen: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, list):
            for item in value:
                if isinstance(item, dict) and _looks_like_search_listing(item):
                    normalized = _normalize_search_listing(item)
                    token = str(normalized.get("listingId") or normalized.get("id") or "")
                    if token and token in seen:
                        continue
                    if token:
                        seen.add(token)
                    items.append(normalized)
                walk(item)
            return
        if isinstance(value, dict):
            for child in value.values():
                walk(child)

    walk(payload)
    return items


def _enrich_items_from_detail_pages(
    *,
    page: Any,
    items: list[dict[str, Any]],
    limit: int,
    wait_ms: int,
    timeout_ms: int,
) -> None:
    for item in items[: max(limit, 0)]:
        url = str(item.get("url") or "")
        if not url:
            continue
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            page.wait_for_timeout(wait_ms)
            detail_next_data = _extract_next_data(page.content())
        except Exception as exc:  # noqa: BLE001 - detail enrichment should not fail the search page.
            item["detailError"] = f"{type(exc).__name__}: {exc}"
            continue

        detail_item = _extract_yad2_detail_item(detail_next_data, token=str(item.get("listingId") or ""))
        if detail_item:
            _merge_detail_fields(item, _normalize_search_listing(detail_item))
            item["detailEnriched"] = True


def _extract_yad2_detail_item(next_data_json: str, *, token: str = "") -> dict[str, Any] | None:
    if not next_data_json:
        return None
    try:
        payload = json.loads(next_data_json)
    except json.JSONDecodeError:
        return None

    matches: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            if _looks_like_search_listing(value) and (not token or str(value.get("token") or "") == token):
                matches.append(value)
                return
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(payload)
    return matches[0] if matches else None


def _merge_detail_fields(base: dict[str, Any], detail: dict[str, Any]) -> None:
    for key, value in detail.items():
        if _has_value(value) or not _has_value(base.get(key)):
            base[key] = value


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if value == "":
        return False
    if isinstance(value, list) and not value:
        return False
    return True


def _looks_like_search_listing(item: dict[str, Any]) -> bool:
    return (
        item.get("categoryId") == 2
        and item.get("adType") in SUPPORTED_AD_TYPES
        and isinstance(item.get("address"), dict)
        and isinstance(item.get("additionalDetails"), dict)
        and bool(item.get("token") or item.get("listingId"))
    )


def _normalize_search_listing(item: dict[str, Any]) -> dict[str, Any]:
    address = item.get("address") if isinstance(item.get("address"), dict) else {}
    details = item.get("additionalDetails") if isinstance(item.get("additionalDetails"), dict) else {}
    metadata = item.get("metaData") if isinstance(item.get("metaData"), dict) else {}
    customer = item.get("customer") if isinstance(item.get("customer"), dict) else {}
    house = address.get("house") if isinstance(address.get("house"), dict) else {}
    in_property = item.get("inProperty") if isinstance(item.get("inProperty"), dict) else {}
    images = metadata.get("images") if isinstance(metadata.get("images"), list) else []
    token = str(item.get("token") or item.get("listingId") or "")
    city = _text(address.get("city"))
    neighborhood = _text(address.get("neighborhood"))
    street = _text(address.get("street"))
    property_type = _text(details.get("property"))
    rooms = details.get("roomsCount")
    area_sqm = details.get("squareMeter") or metadata.get("squareMeterBuild")
    price = item.get("price") or details.get("minPrice")
    detail_description = metadata.get("description")
    feature_text = _build_feature_text(in_property=in_property, item=item)
    text_parts = [
        detail_description,
        item.get("furnitureInfo"),
        feature_text,
    ]
    extra_text = "\n".join(str(part) for part in text_parts if part)

    return {
        "listingId": token,
        "id": token,
        "url": f"https://www.yad2.co.il/item/{token}" if token else "",
        "city": city,
        "cityHebrew": city,
        "neighbourhood": neighborhood,
        "streetName": street,
        "listingDescription": _build_listing_description(
            property_type=property_type,
            street=street,
            neighborhood=neighborhood,
            city=city,
            rooms=rooms,
            area_sqm=area_sqm,
            floor=house.get("floor"),
            price=price,
            extra_text=extra_text,
        ),
        "price": price,
        "rooms": rooms,
        "areaSqm": area_sqm,
        "floor": house.get("floor"),
        "totalFloors": details.get("buildingTopFloor"),
        "entranceDate": details.get("entranceDate"),
        "updatedAt": _nested_value(item, "dates", "updatedAt"),
        "createdAt": _nested_value(item, "dates", "createdAt"),
        "furnitureInfo": item.get("furnitureInfo"),
        "propertyCondition": _text(details.get("propertyCondition")),
        "featuresText": feature_text,
        "hasAgent": item.get("adType") == "commercial" or bool(customer),
        "coverImage": metadata.get("coverImage") or (images[0] if images else None),
        "images": images,
        "adType": item.get("adType"),
        "scrapedAt": datetime.now(timezone.utc).isoformat(),
    }


def _build_listing_description(
    *,
    property_type: str | None,
    street: str | None,
    neighborhood: str | None,
    city: str | None,
    rooms: Any,
    area_sqm: Any,
    floor: Any,
    price: Any,
    extra_text: str | None = None,
) -> str:
    parts = [
        property_type,
        extra_text,
        street,
        neighborhood,
        city,
        f"{rooms} rooms" if rooms is not None else None,
        f"{area_sqm} sqm" if area_sqm is not None else None,
        f"floor {floor}" if floor is not None else None,
        f"₪{price}" if price is not None else None,
    ]
    return "\n".join(str(part) for part in parts if part)


def _build_feature_text(*, in_property: dict[str, Any], item: dict[str, Any]) -> str:
    labels = {
        "includeAirconditioner": "מיזוג",
        "includeBoiler": "דוד שמש",
        "includeBars": "סורגים",
        "includeFurniture": "מרוהטת",
        "includeSecurityRoom": "ממ\"ד",
        "includeBuildingShelter": "מקלט בבניין",
        "isHandicapped": "גישה לנכים",
        "isImmediateEntrance": "כניסה מיידית",
        "isPetsAllowed": "חיות מחמד",
        "isRenovated": "משופצת",
        "includeElevator": "מעלית",
        "includeParking": "חניה",
        "includeBalcony": "מרפסת",
        "isLongTermContract": "לטווח ארוך",
    }
    values = []
    for key, label in labels.items():
        source = item if key == "isLongTermContract" else in_property
        if source.get(key) is True:
            values.append(label)
    return "\n".join(values)


def _nested_value(item: dict[str, Any], *keys: str) -> Any:
    value: Any = item
    for key in keys:
        if not isinstance(value, dict):
            return None
        value = value.get(key)
    return value


def _text(value: Any) -> str | None:
    if isinstance(value, dict):
        text = value.get("text") or value.get("title")
        return str(text) if text is not None else None
    if value is None:
        return None
    return str(value)


def _safe_filename(value: str) -> str:
    safe = "".join(character if character.isalnum() else "_" for character in value.lower()).strip("_")
    return safe[:80] or "location"
