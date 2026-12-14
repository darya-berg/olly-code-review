from __future__ import annotations

"""Listing sources for Olly."""

from pathlib import Path

from olly.sources.ad import AdSource
from olly.sources.base import ListingSource
from olly.sources.facebook_csv import FacebookCsvSource
from olly.sources.forage_json import ForageJsonSource
from olly.sources.homeless import HomelessSource
from olly.sources.komo import KomoSource
from olly.sources.onmap import OnMapSource
from olly.sources.realta import RealtaSource
from olly.sources.telegram import TelegramSource
from olly.sources.yad2 import Yad2Source


def build_default_sources(
    komo_city_name: str,
    komo_city_names: list[str] | None = None,
    komo_enrich_details: bool = False,
    telegram_api_id: int | None = None,
    telegram_api_hash: str | None = None,
    telegram_session_name: str = "data/telegram/diracle_reader",
    telegram_channels: list[str] | None = None,
    telegram_message_limit: int = 50,
    telegram_channel_timeout_seconds: int = 45,
    telegram_download_media: bool = True,
    telegram_media_timeout_seconds: int = 8,
    telegram_max_photos_per_listing: int = 3,
    enable_telegram: bool = True,
    facebook_csv_import_path: Path | None = None,
    enable_yad2: bool = False,
    enable_facebook_marketplace: bool = False,
    facebook_marketplace_json_import_path: Path | None = None,
    facebook_marketplace_max_results: int = 20,
    yad2_city_names: list[str] | None = None,
    yad2_city_name: str = "Tel Aviv",
    yad2_area_name: str | None = None,
    yad2_max_results: int = 20,
    yad2_json_import_path: Path | None = None,
    yad2_provider: str = "direct",
    yad2_apify_token: str | None = None,
    yad2_apify_actor: str = "swerve/yad2-scraper",
    yad2_apify_category: str = "realestate-rent",
    yad2_apify_sort_by: str = "newest",
    yad2_daily_max_results: int = 1000,
    yad2_output_dir: Path | None = None,
    yad2_usage_dir: Path | None = None,
    yad2_provider_timeout_seconds: int = 300,
    yad2_playwright_wait_ms: int = 5000,
    yad2_playwright_scrolls: int = 2,
    yad2_playwright_detail_enrich_limit: int = 3,
    yad2_playwright_headless: bool = True,
    yad2_playwright_proxy_server: str | None = None,
    yad2_playwright_proxy_username: str | None = None,
    yad2_playwright_proxy_password: str | None = None,
    enable_homeless: bool = False,
    homeless_city_names: list[str] | None = None,
    homeless_city_name: str = "תל אביב יפו",
    homeless_max_results: int = 30,
    enable_onmap: bool = False,
    onmap_sitemap_url: str = "https://www.onmap.co.il/sitemap-rent-ru.xml",
    onmap_max_results: int = 50,
    onmap_scan_limit: int = 200,
    enable_ad: bool = False,
    ad_rent_url: str = "https://www.ad.co.il/nadlanrent",
    ad_max_results: int = 50,
    ad_max_pages: int = 2,
    enable_realta: bool = False,
    realta_city_slugs: list[str] | None = None,
    realta_max_results: int = 50,
    realta_use_api: bool = False,
) -> list[ListingSource]:
    sources: list[ListingSource] = [
        KomoSource(city_name, enrich_details=komo_enrich_details)
        for city_name in komo_city_names or [komo_city_name]
    ]

    if enable_telegram and telegram_api_id and telegram_api_hash and telegram_channels:
        sources.append(
            TelegramSource(
                api_id=telegram_api_id,
                api_hash=telegram_api_hash,
                session_name=str(Path(telegram_session_name)),
                channels=telegram_channels,
                message_limit=telegram_message_limit,
                channel_timeout_seconds=telegram_channel_timeout_seconds,
                download_media=telegram_download_media,
                media_timeout_seconds=telegram_media_timeout_seconds,
                max_photos_per_listing=telegram_max_photos_per_listing,
            )
        )

    if facebook_csv_import_path:
        sources.append(FacebookCsvSource(facebook_csv_import_path))

    if enable_facebook_marketplace and facebook_marketplace_json_import_path:
        sources.append(
            ForageJsonSource(
                facebook_marketplace_json_import_path,
                source_name="Facebook Marketplace",
                name="Facebook Marketplace",
                max_results=facebook_marketplace_max_results,
            )
        )

    if enable_yad2:
        for city_name in yad2_city_names or [yad2_city_name]:
            sources.append(
                Yad2Source(
                    city_name=city_name,
                    area_name=yad2_area_name,
                    max_results=yad2_max_results,
                    import_path=yad2_json_import_path,
                    provider=yad2_provider,
                    apify_token=yad2_apify_token,
                    apify_actor=yad2_apify_actor,
                    apify_category=yad2_apify_category,
                    apify_sort_by=yad2_apify_sort_by,
                    daily_max_results=yad2_daily_max_results,
                    output_dir=yad2_output_dir,
                    usage_dir=yad2_usage_dir,
                    timeout_seconds=yad2_provider_timeout_seconds,
                    playwright_wait_ms=yad2_playwright_wait_ms,
                    playwright_scrolls=yad2_playwright_scrolls,
                    playwright_detail_enrich_limit=yad2_playwright_detail_enrich_limit,
                    playwright_headless=yad2_playwright_headless,
                    playwright_proxy_server=yad2_playwright_proxy_server,
                    playwright_proxy_username=yad2_playwright_proxy_username,
                    playwright_proxy_password=yad2_playwright_proxy_password,
                )
            )

    if enable_homeless:
        for city_name in homeless_city_names or [homeless_city_name]:
            sources.append(
                HomelessSource(
                    city_name=city_name,
                    max_results=homeless_max_results,
                )
            )

    if enable_onmap:
        sources.append(
            OnMapSource(
                sitemap_url=onmap_sitemap_url,
                max_results=onmap_max_results,
                scan_limit=onmap_scan_limit,
            )
        )

    if enable_ad:
        sources.append(
            AdSource(
                rent_url=ad_rent_url,
                max_results=ad_max_results,
                max_pages=ad_max_pages,
            )
        )

    if enable_realta:
        sources.append(
            RealtaSource(
                city_slugs=realta_city_slugs,
                max_results=realta_max_results,
                use_api=realta_use_api,
            )
        )

    return sources
