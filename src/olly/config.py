from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = BASE_DIR / "data" / "olly.db"
ENV_PREFIX = "OLLY_"
LEGACY_ENV_PREFIX = "DIRACLE_"


@dataclass
class Settings:
    bot_token: str | None
    admin_chat_id: int | None
    support_chat_id: int | None
    db_path: Path
    komo_city_names: list[str]
    komo_city_name: str
    komo_city_slug: str
    komo_enrich_details: bool
    poll_interval_seconds: int
    source_timeout_seconds: int
    max_notifications_per_poll: int | None
    max_listing_age_to_notify_days: int
    enable_telegram: bool
    telegram_api_id: int | None
    telegram_api_hash: str | None
    telegram_secret_provider: str
    telegram_keychain_service: str
    telegram_session_name: str
    telegram_channels: list[str]
    telegram_message_limit: int
    telegram_channel_timeout_seconds: int
    telegram_download_media: bool
    telegram_media_timeout_seconds: int
    telegram_max_photos_per_listing: int
    facebook_csv_import_path: Path | None
    facebook_group_urls: list[str]
    enable_facebook_marketplace: bool
    facebook_marketplace_urls: list[str]
    facebook_marketplace_json_import_path: Path | None
    facebook_marketplace_max_results: int
    enable_yad2: bool
    yad2_city_names: list[str]
    yad2_city_name: str
    yad2_area_name: str | None
    yad2_max_results: int
    yad2_json_import_path: Path | None
    yad2_provider: str
    yad2_apify_token: str | None
    yad2_apify_actor: str
    yad2_apify_category: str
    yad2_apify_sort_by: str
    yad2_daily_max_results: int
    yad2_output_dir: Path
    yad2_usage_dir: Path
    yad2_provider_timeout_seconds: int
    yad2_playwright_wait_ms: int
    yad2_playwright_scrolls: int
    yad2_playwright_detail_enrich_limit: int
    yad2_playwright_headless: bool
    yad2_playwright_proxy_server: str | None
    yad2_playwright_proxy_username: str | None
    yad2_playwright_proxy_password: str | None
    enable_homeless: bool
    homeless_city_names: list[str]
    homeless_city_name: str
    homeless_max_results: int
    enable_onmap: bool
    onmap_sitemap_url: str
    onmap_max_results: int
    onmap_scan_limit: int
    enable_ad: bool
    ad_rent_url: str
    ad_max_results: int
    ad_max_pages: int
    enable_realta: bool
    realta_city_slugs: list[str]
    realta_max_results: int
    realta_use_api: bool
    llm_enabled: bool
    llm_shadow_mode: bool
    llm_model: str
    llm_timeout_seconds: int
    llm_max_input_chars: int
    llm_parse_min_confidence: float
    llm_planner_enabled: bool
    llm_planner_shadow_mode: bool
    llm_planner_active_timeout_seconds: float
    llm_plan_min_confidence: float


def load_settings() -> Settings:
    load_dotenv()

    db_path = Path(_env("OLLY_DB_PATH", str(DEFAULT_DB_PATH)))
    if not db_path.is_absolute():
        db_path = BASE_DIR / db_path

    facebook_csv_import_path = _optional_path(_env("OLLY_FACEBOOK_CSV_IMPORT_PATH"))
    facebook_marketplace_json_import_path = _optional_path(
        _env("OLLY_FACEBOOK_MARKETPLACE_JSON_IMPORT_PATH")
    )
    yad2_json_import_path = _optional_path(_env("OLLY_YAD2_JSON_IMPORT_PATH"))
    yad2_output_dir = _path(_env("OLLY_YAD2_OUTPUT_DIR", "data/yad2/imports"))
    yad2_usage_dir = _path(_env("OLLY_YAD2_USAGE_DIR", "data/yad2/runtime"))

    telegram_secret_provider = _env("OLLY_TELEGRAM_SECRET_PROVIDER", "env").strip().lower()
    telegram_keychain_service = _env("OLLY_TELEGRAM_KEYCHAIN_SERVICE", "tg-mcp-diracle-reader")
    telegram_api_id = _optional_int(_env("OLLY_TELEGRAM_API_ID"))
    telegram_api_hash = _env("OLLY_TELEGRAM_API_HASH") or None
    if telegram_secret_provider == "keychain":
        telegram_api_id = telegram_api_id or _optional_int(
            _read_keychain_secret(telegram_keychain_service, "TG_API_ID")
        )
        telegram_api_hash = telegram_api_hash or _read_keychain_secret(telegram_keychain_service, "TG_API_HASH")

    return Settings(
        bot_token=_env("OLLY_BOT_TOKEN") or None,
        admin_chat_id=_optional_int(_env("OLLY_ADMIN_CHAT_ID")),
        support_chat_id=_optional_int(_env("OLLY_SUPPORT_CHAT_ID")),
        db_path=db_path,
        komo_city_names=_split_csv(_env("OLLY_KOMO_CITY_NAMES", "")),
        komo_city_name=_env("OLLY_KOMO_CITY_NAME", "תל אביב יפו"),
        komo_city_slug=_env("OLLY_KOMO_CITY_SLUG", "tel-aviv-yafo"),
        komo_enrich_details=_optional_bool(_env("OLLY_KOMO_ENRICH_DETAILS"), default=False),
        poll_interval_seconds=int(_env("OLLY_POLL_INTERVAL_SECONDS", "600")),
        source_timeout_seconds=int(_env("OLLY_SOURCE_TIMEOUT_SECONDS", "300")),
        max_notifications_per_poll=_optional_int(_env("OLLY_MAX_NOTIFICATIONS_PER_POLL")),
        max_listing_age_to_notify_days=int(_env("OLLY_MAX_LISTING_AGE_TO_NOTIFY_DAYS", "3")),
        enable_telegram=_optional_bool(_env("OLLY_ENABLE_TELEGRAM"), default=True),
        telegram_api_id=telegram_api_id,
        telegram_api_hash=telegram_api_hash,
        telegram_secret_provider=telegram_secret_provider,
        telegram_keychain_service=telegram_keychain_service,
        telegram_session_name=_env("OLLY_TELEGRAM_SESSION_NAME", "data/telegram/diracle_reader"),
        telegram_channels=_split_csv(_env("OLLY_TELEGRAM_CHANNELS", "")),
        telegram_message_limit=int(_env("OLLY_TELEGRAM_MESSAGE_LIMIT", "100")),
        telegram_channel_timeout_seconds=int(_env("OLLY_TELEGRAM_CHANNEL_TIMEOUT_SECONDS", "45")),
        telegram_download_media=_optional_bool(_env("OLLY_TELEGRAM_DOWNLOAD_MEDIA"), default=True),
        telegram_media_timeout_seconds=int(_env("OLLY_TELEGRAM_MEDIA_TIMEOUT_SECONDS", "8")),
        telegram_max_photos_per_listing=int(_env("OLLY_TELEGRAM_MAX_PHOTOS_PER_LISTING", "3")),
        facebook_csv_import_path=facebook_csv_import_path,
        facebook_group_urls=_facebook_group_urls(),
        enable_facebook_marketplace=_optional_bool(
            _env("OLLY_ENABLE_FACEBOOK_MARKETPLACE"),
            default=False,
        ),
        facebook_marketplace_urls=_split_csv(_env("OLLY_FACEBOOK_MARKETPLACE_URLS", "")),
        facebook_marketplace_json_import_path=facebook_marketplace_json_import_path,
        facebook_marketplace_max_results=int(_env("OLLY_FACEBOOK_MARKETPLACE_MAX_RESULTS", "20")),
        enable_yad2=_optional_bool(_env("OLLY_ENABLE_YAD2"), default=False),
        yad2_city_names=_split_csv(_env("OLLY_YAD2_CITY_NAMES", "")),
        yad2_city_name=_env("OLLY_YAD2_CITY_NAME", "Tel Aviv"),
        yad2_area_name=_env("OLLY_YAD2_AREA_NAME") or None,
        yad2_max_results=int(_env("OLLY_YAD2_MAX_RESULTS", "20")),
        yad2_json_import_path=yad2_json_import_path,
        yad2_provider=_env("OLLY_YAD2_PROVIDER", "direct").strip().lower(),
        yad2_apify_token=_env("OLLY_APIFY_TOKEN") or os.getenv("APIFY_TOKEN") or None,
        yad2_apify_actor=_env("OLLY_YAD2_APIFY_ACTOR", "swerve/yad2-scraper"),
        yad2_apify_category=_env("OLLY_YAD2_APIFY_CATEGORY", "realestate-rent"),
        yad2_apify_sort_by=_env("OLLY_YAD2_APIFY_SORT_BY", "newest"),
        yad2_daily_max_results=int(_env("OLLY_YAD2_SAFE_DAILY_MAX_RESULTS") or _env("OLLY_YAD2_DAILY_MAX_RESULTS", "120")),
        yad2_output_dir=yad2_output_dir,
        yad2_usage_dir=yad2_usage_dir,
        yad2_provider_timeout_seconds=int(_env("OLLY_YAD2_PROVIDER_TIMEOUT_SECONDS", "300")),
        yad2_playwright_wait_ms=int(_env("OLLY_YAD2_PLAYWRIGHT_WAIT_MS", "5000")),
        yad2_playwright_scrolls=int(_env("OLLY_YAD2_PLAYWRIGHT_SCROLLS", "2")),
        yad2_playwright_detail_enrich_limit=int(_env("OLLY_YAD2_PLAYWRIGHT_DETAIL_ENRICH_LIMIT", "3")),
        yad2_playwright_headless=_optional_bool(_env("OLLY_YAD2_PLAYWRIGHT_HEADLESS"), default=True),
        yad2_playwright_proxy_server=_env("OLLY_YAD2_PLAYWRIGHT_PROXY_SERVER") or None,
        yad2_playwright_proxy_username=_env("OLLY_YAD2_PLAYWRIGHT_PROXY_USERNAME") or None,
        yad2_playwright_proxy_password=_env("OLLY_YAD2_PLAYWRIGHT_PROXY_PASSWORD") or None,
        enable_homeless=_optional_bool(_env("OLLY_ENABLE_HOMELESS"), default=False),
        homeless_city_names=_split_csv(_env("OLLY_HOMELESS_CITY_NAMES", "")),
        homeless_city_name=_env("OLLY_HOMELESS_CITY_NAME", "תל אביב יפו"),
        homeless_max_results=int(_env("OLLY_HOMELESS_MAX_RESULTS", "30")),
        enable_onmap=_optional_bool(_env("OLLY_ENABLE_ONMAP"), default=False),
        onmap_sitemap_url=_env("OLLY_ONMAP_SITEMAP_URL", "https://www.onmap.co.il/sitemap-rent-ru.xml"),
        onmap_max_results=int(_env("OLLY_ONMAP_MAX_RESULTS", "50")),
        onmap_scan_limit=int(_env("OLLY_ONMAP_SCAN_LIMIT", "200")),
        enable_ad=_optional_bool(_env("OLLY_ENABLE_AD"), default=False),
        ad_rent_url=_env("OLLY_AD_RENT_URL", "https://www.ad.co.il/nadlanrent"),
        ad_max_results=int(_env("OLLY_AD_MAX_RESULTS", "50")),
        ad_max_pages=int(_env("OLLY_AD_MAX_PAGES", "2")),
        enable_realta=_optional_bool(_env("OLLY_ENABLE_REALTA"), default=False),
        realta_city_slugs=_split_csv(_env("OLLY_REALTA_CITY_SLUGS", "")),
        realta_max_results=int(_env("OLLY_REALTA_MAX_RESULTS", "50")),
        realta_use_api=_optional_bool(_env("OLLY_REALTA_USE_API"), default=False),
        llm_enabled=_optional_bool(_env("OLLY_LLM_ENABLED"), default=False),
        llm_shadow_mode=_optional_bool(_env("OLLY_LLM_SHADOW_MODE"), default=True),
        llm_model=_env("OLLY_OPENAI_MODEL", "gpt-5.4-mini"),
        llm_timeout_seconds=int(_env("OLLY_LLM_TIMEOUT_SECONDS", "8")),
        llm_max_input_chars=int(_env("OLLY_LLM_MAX_INPUT_CHARS", "1200")),
        llm_parse_min_confidence=float(_env("OLLY_LLM_PARSE_MIN_CONFIDENCE", "0.65")),
        llm_planner_enabled=_optional_bool(_env("OLLY_LLM_PLANNER_ENABLED"), default=False),
        llm_planner_shadow_mode=_optional_bool(_env("OLLY_LLM_PLANNER_SHADOW_MODE"), default=True),
        llm_planner_active_timeout_seconds=float(_env("OLLY_LLM_PLANNER_ACTIVE_TIMEOUT_SECONDS", "2")),
        llm_plan_min_confidence=float(_env("OLLY_LLM_PLAN_MIN_CONFIDENCE", "0.85")),
    )


def env(name: str, default: str | None = None) -> str | None:
    """Read Olly env vars while keeping legacy DIRACLE_* names as fallback."""
    if name.startswith(ENV_PREFIX):
        legacy_name = f"{LEGACY_ENV_PREFIX}{name.removeprefix(ENV_PREFIX)}"
        return os.getenv(name) or os.getenv(legacy_name, default)
    if name.startswith(LEGACY_ENV_PREFIX):
        new_name = f"{ENV_PREFIX}{name.removeprefix(LEGACY_ENV_PREFIX)}"
        return os.getenv(new_name) or os.getenv(name, default)
    return os.getenv(name, default)


_env = env


def env_int(name: str, default: int) -> int:
    value = env(name)
    return int(value) if value else default


def env_float(name: str, default: float) -> float:
    value = env(name)
    return float(value) if value else default


def env_optional_int(name: str) -> int | None:
    return _optional_int(env(name))


def env_bool(name: str, *, default: bool) -> bool:
    return _optional_bool(env(name), default=default)


def _optional_int(value: str | None) -> int | None:
    if not value:
        return None
    return int(value)


def _optional_bool(value: str | None, *, default: bool) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "y", "on"}


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _facebook_group_urls() -> list[str]:
    urls = _split_csv(_env("OLLY_FACEBOOK_GROUP_URLS", ""))
    urls.extend(_read_line_list(_path(_env("OLLY_FACEBOOK_GROUP_URLS_FILE", "data/facebook/group_urls.txt"))))
    return _dedupe(urls)


def _read_line_list(path: Path) -> list[str]:
    if not path.exists():
        return []
    items: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        value = line.split("#", 1)[0].strip()
        if value:
            items.append(value)
    return items


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    deduped: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        deduped.append(value)
    return deduped


def _optional_path(value: str | None) -> Path | None:
    if not value:
        return None
    return _path(value)


def _path(value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = BASE_DIR / path
    return path


def _read_keychain_secret(service: str, account: str) -> str | None:
    try:
        result = subprocess.run(
            ["security", "find-generic-password", "-a", account, "-s", service, "-w"],
            check=False,
            capture_output=True,
            text=True,
        )
    except FileNotFoundError:
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None
