from __future__ import annotations

import asyncio

from telegram import Bot

from olly.config import load_settings
from olly.db import Database
from olly.poller import poll_sources_once
from olly.sources import build_default_sources


async def main() -> None:
    settings = load_settings()
    db = Database(settings.db_path)
    db.init()

    bot = Bot(settings.bot_token) if settings.bot_token else None
    sources = build_default_sources(
        komo_city_name=settings.komo_city_name,
        komo_city_names=settings.komo_city_names,
        komo_enrich_details=settings.komo_enrich_details,
        telegram_api_id=settings.telegram_api_id,
        telegram_api_hash=settings.telegram_api_hash,
        telegram_session_name=settings.telegram_session_name,
        telegram_channels=settings.telegram_channels,
        telegram_message_limit=settings.telegram_message_limit,
        telegram_channel_timeout_seconds=settings.telegram_channel_timeout_seconds,
        telegram_download_media=settings.telegram_download_media,
        telegram_media_timeout_seconds=settings.telegram_media_timeout_seconds,
        telegram_max_photos_per_listing=settings.telegram_max_photos_per_listing,
        enable_telegram=settings.enable_telegram,
        facebook_csv_import_path=settings.facebook_csv_import_path,
        enable_facebook_marketplace=settings.enable_facebook_marketplace,
        facebook_marketplace_json_import_path=settings.facebook_marketplace_json_import_path,
        facebook_marketplace_max_results=settings.facebook_marketplace_max_results,
        enable_yad2=settings.enable_yad2,
        yad2_city_names=settings.yad2_city_names,
        yad2_city_name=settings.yad2_city_name,
        yad2_area_name=settings.yad2_area_name,
        yad2_max_results=settings.yad2_max_results,
        yad2_json_import_path=settings.yad2_json_import_path,
        yad2_provider=settings.yad2_provider,
        yad2_apify_token=settings.yad2_apify_token,
        yad2_apify_actor=settings.yad2_apify_actor,
        yad2_apify_category=settings.yad2_apify_category,
        yad2_apify_sort_by=settings.yad2_apify_sort_by,
        yad2_daily_max_results=settings.yad2_daily_max_results,
        yad2_output_dir=settings.yad2_output_dir,
        yad2_usage_dir=settings.yad2_usage_dir,
        yad2_provider_timeout_seconds=settings.yad2_provider_timeout_seconds,
        yad2_playwright_wait_ms=settings.yad2_playwright_wait_ms,
        yad2_playwright_scrolls=settings.yad2_playwright_scrolls,
        yad2_playwright_detail_enrich_limit=settings.yad2_playwright_detail_enrich_limit,
        yad2_playwright_headless=settings.yad2_playwright_headless,
        yad2_playwright_proxy_server=settings.yad2_playwright_proxy_server,
        yad2_playwright_proxy_username=settings.yad2_playwright_proxy_username,
        yad2_playwright_proxy_password=settings.yad2_playwright_proxy_password,
        enable_homeless=settings.enable_homeless,
        homeless_city_names=settings.homeless_city_names,
        homeless_city_name=settings.homeless_city_name,
        homeless_max_results=settings.homeless_max_results,
        enable_onmap=settings.enable_onmap,
        onmap_sitemap_url=settings.onmap_sitemap_url,
        onmap_max_results=settings.onmap_max_results,
        onmap_scan_limit=settings.onmap_scan_limit,
        enable_ad=settings.enable_ad,
        ad_rent_url=settings.ad_rent_url,
        ad_max_results=settings.ad_max_results,
        ad_max_pages=settings.ad_max_pages,
        enable_realta=settings.enable_realta,
        realta_city_slugs=settings.realta_city_slugs,
        realta_max_results=settings.realta_max_results,
        realta_use_api=settings.realta_use_api,
    )
    stats = await poll_sources_once(
        db=db,
        bot=bot,
        sources=sources,
        max_notifications=settings.max_notifications_per_poll,
        source_timeout_seconds=settings.source_timeout_seconds,
        max_listing_age_to_notify_days=settings.max_listing_age_to_notify_days,
    )

    print(f"Fetched {stats['fetched']} listings from {stats['sources']} source(s).")
    if settings.max_notifications_per_poll is not None:
        print(f"Notification limit: {settings.max_notifications_per_poll}")
    if stats["failed_sources"]:
        print(f"Failed sources: {stats['failed_sources']}")
    if stats["searches"] == 0:
        print("No active searches saved yet.")
    print(f"New listings saved: {stats['new_listings']}")
    print(f"Matches found: {stats['matched']}")
    print(f"Notifications sent: {stats['sent']}")


if __name__ == "__main__":
    asyncio.run(main())
