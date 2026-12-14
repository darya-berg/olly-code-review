from __future__ import annotations

import asyncio
import math
import random
import re
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from inspect import isawaitable, iscoroutinefunction
from sqlite3 import Row
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, Forbidden

from olly.sources.yad2_apify import Yad2BudgetExhausted, Yad2CollectionBusy
from olly.config import env_int, env
from olly.db import Database
from olly.delivery import delivery_paused, send_once, send_notification_once
from olly.formatting import build_listing_keyboard, format_listing_caption, format_listing_message
from olly.location_normalization import is_location_match, object_location, row_location
from olly.matcher import (
    LOW_PRICE_NOTE,
    SECURITY_FEATURE_GROUPS,
    UNCONFIRMED_SHORT_TERM_DATES_REASON,
    match_listing_for_delivery,
    _listing_has_any_security_feature,
    _listing_room_candidates,
)
from olly.matcher import _looks_like_room_rental as _matcher_looks_like_room_rental
from olly.photos import _is_card_screenshot, build_listing_photo_payload
from olly.search_flow import (
    ANY_ROOMS_PREFERENCE,
    deserialize_float_list,
    deserialize_list,
    format_price_value,
    format_rooms,
    format_sqm,
)
from olly.sources.base import ListingSource
from olly.sources.komo import KomoSource, enrich_listing_photos_from_detail
from olly.subscriptions import utcnow, is_user_before_subscription_launch


DELIVERY_TIMEZONE = "Asia/Jerusalem"
DELIVERY_NIGHT_SLOT_HOUR = 22
ACTIVATION_FOLLOWUP_HOUR = 10
DAY_DELIVERY_CLOSING_STARTS = (
    "✨ Пока это все варианты.",
    "✨ Сейчас на этом все, посмотри, что-то подходит?",
    "✨ Это все подходящие варианты.",
    "✨ Как тебе варианты? Пока это всё.",
    "✨ На сейчас это вся подборка.",
    "✨ Пока больше подходящих вариантов не вижу.",
    "✨ Это всё, что подошло к твоему запросу сейчас.",
    "✨ На этом пока всё. Есть что-то интересное?",
    "✨ Собрал всё подходящее на сейчас.",
    "✨ Пока это все свежие варианты.",
)
DAY_DELIVERY_CLOSING_ENDINGS = (
    "Я продолжу искать и буду присылать новые варианты, как только они появятся.\n"
    "Можешь не проверять группы, сайты и каналы вручную: я сам буду следить за объявлениями и присылать сюда то, что подходит.",
    "Я продолжу следить за новыми объявлениями и пришлю подходящие варианты, как только они появятся.\n"
    "Можешь не проверять группы, сайты и каналы вручную: я всё возьму на себя.",
    "Дальше я сам буду следить за группами, сайтами и каналами.\n"
    "Как только появится новый подходящий вариант, сразу пришлю его сюда.",
    "Я продолжу искать дальше.\n"
    "Можешь не мониторить группы, сайты и каналы вручную: если появится что-то подходящее, я пришлю сюда.",
)
NIGHT_DELIVERY_CLOSING_TEXT = (
    "✨ На сегодня это последняя подборка.\n\n"
    "Я продолжу искать квартиры ночью, но не буду тебя беспокоить 🌙\n"
    "Завтра с 7:00 снова начну присылать новые подходящие варианты."
)
STALE_SEARCH_FOLLOWUP_SOURCE = "stale_search_no_new_matches_followup"
BOT_ACTIVITY_EVENT_TYPES = ("listing_sent", "bot_message_sent")
ACTIVATION_SEARCH_REMINDER_TEXT = (
    "✨ Квартира мечты ближе, чем кажется. Давай я помогу ее найти?\n\n"
    "Если все еще актуально, просто напиши, что ищешь."
)
ACTIVATION_SEARCH_FOLLOWUP_TEXT = (
    "✨ Доброе утро! Если поиск жилья всё ещё актуален, напиши мне, что ищешь.\n\n"
    "Можно совсем коротко: город, бюджет и сколько комнат. Я помогу быстро собрать варианты."
)
TRIAL_STARTED_TEXT = '✨ Сейчас пришлю первые варианты. 48 часов пользуйся  Olly без ограничений 🏡'

SUBSCRIPTION_PAYWALL_TEXT = (
    "✨ Бесплатные 2 дня закончились.\n\n"
    "Твой поиск сохранен, но новые квартиры сейчас на паузе. "
    "Чтобы я продолжила мониторить объявления и присылать подходящие варианты, продли доступ."
)
TRIAL_ENDING_TEXT = (
    "✨ Сегодня заканчивается бесплатный доступ.\n\n"
    "Поиск уже настроен, и я могу продолжать присылать новые подходящие квартиры. "
    "Чтобы мониторинг не остановился, нужно выбрать подходящий тариф."
)
TRIAL_EXPIRED_DAY1_TEXT = (
    "✨ Еще ищешь квартиру? Продолжим?\n\n"
    "Новые классные варианты появляются и быстро исчезают. "
    "Если поиск еще актуален, буду рада помочь ☺️"
)
SHOW_MORE_BATCH_SIZE = env_int("OLLY_SHOW_MORE_BATCH_SIZE", 10)
SHOW_MORE_TEXT = "✨ Хорошие новости! Я нашел еще варианты по твоему запросу. Показать?"
SHOW_MORE_BUTTON_TEXT = "Показать еще"
SHOW_MORE_FAILED_TEXT = "Не удалось отправить часть вариантов. Попробуй позже."
SHOW_MORE_LOADING_TEXT = "<i>Сейчас соберу все подходящие варианты, скоро вернусь...</i>"
ALL_OPTIONS_SENT_TEXT = (
    "✨ Это все подходящие варианты на данный момент.\n\n"
    "Можешь изменить запрос, если хочешь расширить поиск: например другой район, бюджет или тип жилья.\n\n"
    "Или ничего не делай — я продолжу искать 24/7 и пришлю новые варианты, как только они появятся."
)
SHOW_MORE_EMPTY_TEXT = (
    "✨ Я прислал все подходящие варианты на данный момент.\n\n"
    "Я продолжу искать и буду присылать новые варианты, как только они появятся."
)
COMPROMISE_PROMPT_TEXT = (
    "✨ Это пока все варианты по твоим параметрам.\n\n"
    "Но есть варианты, которые очень похожи на твой запрос: чуть дороже или дешевле, "
    "немного в другом районе или с другим компромиссом по параметрам. Показать?"
)
DATED_SUBLET_COMPROMISE_PROMPT_TEXT = (
    "Эх, я пока не умею искать саблеты строго по датам.\n\n"
    "Но могу показать саблеты, которые могут подойти по району и бюджету, "
    "просто без проверки дат.\n\n"
    "Делаем?"
)
COMPROMISE_WAIT_TEXT = (
    "✨ Ок, не буду присылать похожие варианты.\n\n"
    "Продолжу искать точные варианты и пришлю, когда появятся."
)
PAUSED_SHOW_MORE_TEXT = "✨ Этот поиск сейчас на паузе.\n\nНовые варианты по нему пока не присылаю."
STALE_SHOW_MORE_TEXT = "✨ Эта кнопка уже неактуальна.\n\nЯ продолжу искать новые варианты по твоему запросу."
DAILY_LIMIT_TEXT = "✨ На сегодня я уже прислал много вариантов.\n\nЯ продолжу искать и пришлю новые позже."
MAX_SHOW_MORE_DAILY = 150


async def poll_komo_once(
    db: Database,
    bot: Bot | None,
    city_name: str,
    max_notifications: int | None = None,
    city_names: list[str] | None = None,
    enrich_details: bool = False,
    source_timeout_seconds: float | None = None,
    max_listing_age_to_notify_days: int = 3,
) -> dict[str, int]:
    return await poll_sources_once(
        db=db,
        bot=bot,
        sources=[KomoSource(name, enrich_details=enrich_details) for name in city_names or [city_name]],
        max_notifications=max_notifications,
        source_timeout_seconds=source_timeout_seconds,
        max_listing_age_to_notify_days=max_listing_age_to_notify_days,
    )


async def poll_sources_once(
    db: Database,
    bot: Bot | None,
    sources: list[ListingSource],
    max_notifications: int | None = None,
    source_timeout_seconds: float | None = None,
    max_listing_age_to_notify_days: int = 3,
) -> dict[str, int]:
    stats = {
        "sources": len(sources),
        "fetched": 0,
        "new_listings": 0,
        "matched": 0,
        "sent": 0,
        "searches": 0,
        "failed_sources": 0,
        "budget_exhausted": 0,
    }

    searches = db.list_active_searches()
    stats["searches"] = len(searches)

    for source in sources:
        if stats["budget_exhausted"] and str(getattr(source, "name", "")).lower() == "yad2":
            continue
        started = time.monotonic()
        cycle_payload = {"source": str(getattr(source, "name", source.__class__.__name__)),
                         "location": getattr(source, "city_name", None)}
        if getattr(source, "max_price", None) is not None:
            cycle_payload["max_price"] = source.max_price
        try:
            remaining_notifications = _remaining_notifications(max_notifications, stats["sent"])
            source_poll = _poll_source_once(
                db=db,
                bot=bot,
                source=source,
                searches=searches,
                max_notifications=remaining_notifications,
                max_listing_age_to_notify_days=max_listing_age_to_notify_days,
            )
            if source_timeout_seconds is not None:
                source_stats = await asyncio.wait_for(source_poll, timeout=source_timeout_seconds)
            else:
                source_stats = await source_poll
        except Yad2CollectionBusy:
            stats["collection_busy"] = 1
            db.log_event("source_poll_deferred", payload=cycle_payload)
            continue
        except Yad2BudgetExhausted:
            stats["budget_exhausted"] = 1
            db.log_event("source_poll_budget_exhausted", payload=cycle_payload)
            print("Yad2 daily budget exhausted; remaining Yad2 locations deferred until tomorrow.", flush=True)
            continue
        except Exception as exc:
            db.log_event("source_poll_failed", payload=dict(cycle_payload,
                         error_type=type(exc).__name__, duration_ms=round((time.monotonic()-started)*1000)))
            print(f"Source failed: {_source_label(source)}: {exc}", flush=True)
            stats["failed_sources"] += 1
            continue

        db.log_event("source_poll_completed", payload=dict(cycle_payload,
                     duration_ms=round((time.monotonic()-started)*1000), **source_stats))
        stats["fetched"] += source_stats["fetched"]
        stats["new_listings"] += source_stats["new_listings"]
        stats["matched"] += source_stats["matched"]
        stats["sent"] += source_stats["sent"]

    return stats


def _source_label(source: ListingSource) -> str:
    name = getattr(source, "name", source.__class__.__name__)
    city_name = getattr(source, "city_name", None)
    if city_name:
        return f"{name} ({city_name})"
    return str(name)


async def notify_saved_source_listings(
    db: Database,
    bot: Bot | None,
    *,
    source_name: str,
    max_age_hours: int = 2,
    max_notifications: int | None = None,
    max_listing_age_to_notify_days: int = 3,
    closing_now: datetime | None = None,
) -> dict[str, int]:
    searches = db.list_active_searches()
    rows = db.list_recent_source_listings(source_name, max_age_hours)
    stats = {
        "listings": len(rows),
        "matched": 0,
        "sent": 0,
        "searches": len(searches),
        "duplicates_suppressed": 0,
        "access_skipped": 0,
        "subscription_nudges_sent": 0,
        "activation_nudges_sent": 0,
        "activation_followups_sent": 0,
    }
    delivered_users: dict[int, tuple[int, int]] = {}

    for row in rows:
        listing_id = int(row["id"])
        listing = db.row_to_listing(row)
        if _is_too_old_to_notify(listing, max_age_days=max_listing_age_to_notify_days):
            continue

        for search in searches:
            if not db.user_has_delivery_access(int(search["user_id"]), now=closing_now):
                stats["access_skipped"] += 1
                continue
            result = match_listing_for_delivery(search, listing)
            if not result.is_match:
                continue

            stats["matched"] += 1

            if (
                db.was_listing_sent(search["id"], listing_id)
                or db.was_listing_shown_to_user(search["user_id"], listing_id)
                or db.was_listing_rejected_by_user(search["user_id"], listing_id)
            ):
                continue
            if _was_equivalent_listing_shown_to_user(db, search["user_id"], listing_id, listing):
                db.mark_listing_shown_to_user(search["user_id"], listing_id)
                db.mark_listing_sent(search["id"], listing_id)
                db.log_event(
                    "listing_duplicate_suppressed",
                    user_id=search["user_id"],
                    chat_id=search["chat_id"],
                    search_id=search["id"],
                    listing_id=listing_id,
                    payload={
                        "source": listing.source,
                        "external_id": listing.external_id,
                        "url": listing.url,
                        "saved_source_notification": True,
                        "match_quality": result.quality,
                        "match_reasons": result.reasons,
                    },
                )
                stats["duplicates_suppressed"] += 1
                continue

            if bot:
                if max_notifications is not None and stats["sent"] >= max_notifications:
                    continue
                delivered, telegram_message_id = await _send_listing_once(db, bot, search["chat_id"], listing, listing_id, result, search=search)
                if not delivered:
                    continue
                db.mark_listing_shown_to_user(search["user_id"], listing_id)
                db.mark_listing_sent(search["id"], listing_id)
                db.log_event(
                    "listing_sent",
                    user_id=search["user_id"],
                    chat_id=search["chat_id"],
                    search_id=search["id"],
                    listing_id=listing_id,
                    telegram_message_id=telegram_message_id,
                    payload={
                        "source": listing.source,
                        "external_id": listing.external_id,
                        "url": listing.url,
                        "saved_source_notification": True,
                        "match_quality": result.quality,
                        "match_reasons": result.reasons,
                    },
                )
                stats["sent"] += 1
                delivered_users[int(search["user_id"])] = (int(search["chat_id"]), int(search["id"]))

    if bot:
        stats["subscription_nudges_sent"] = await _send_due_subscription_nudges(db, bot, now=closing_now)
        stats["activation_nudges_sent"] = await _send_due_activation_search_nudges(db, bot, now=closing_now)
        stats["activation_followups_sent"] = await _send_due_activation_search_followups(db, bot, now=closing_now)
        await _send_delivery_closing_messages(
            db,
            bot,
            delivered_users,
            source="saved_source_delivery_complete",
            now=closing_now,
        )
    return stats


async def notify_saved_listings(
    db: Database,
    bot: Bot | None,
    *,
    max_age_hours: int = 24,
    max_per_search: int = SHOW_MORE_BATCH_SIZE,
    max_per_user: int = 30,
    max_per_user_daily: int = 150,
    max_listing_age_to_notify_days: int = 3,
    closing_now: datetime | None = None,
    searches_created_since: str | None = None,
    listings_first_seen_since: str | None = None,
    stale_followup_after_hours: int | None = None,
    stale_followup_cooldown_hours: int = 24,
    stale_followup_user_quiet_hours: int = 2,
    stale_followup_now: datetime | None = None,
) -> dict[str, int]:
    searches = db.list_active_searches()
    rows = db.list_recent_delivery_listings(max_age_hours)
    if searches_created_since:
        searches = [s for s in searches if s["created_at"] >= searches_created_since]
    if listings_first_seen_since:
        rows = [r for r in rows if r["first_seen_at"] >= listings_first_seen_since]
    activation_started_since = searches_created_since or listings_first_seen_since
    stats = {
        "listings": len(rows),
        "matched": 0,
        "sent": 0,
        "searches": len(searches),
        "duplicates_suppressed": 0,
        "daily_cap_skipped": 0,
        "slot_cap_skipped": 0,
        "already_delivered_skipped": 0,
        "already_sent_skipped": 0,
        "already_shown_skipped": 0,
        "stale_followups_sent": 0,
        "access_skipped": 0,
        "subscription_nudges_sent": 0,
        "activation_nudges_sent": 0,
        "activation_followups_sent": 0,
        "telegram_blocked_skipped": 0,
        "incomplete_short_term_skipped": 0,
    }
    if not searches:
        if bot:
            stats["subscription_nudges_sent"] = await _send_due_subscription_nudges(
                db, bot, now=closing_now, searches_created_since=searches_created_since)
        if bot:
            stats["activation_nudges_sent"] = await _send_due_activation_search_nudges(db, bot, now=closing_now, started_since=activation_started_since)
            stats["activation_followups_sent"] = await _send_due_activation_search_followups(db, bot, now=closing_now, started_since=activation_started_since)
        return stats

    eligible_users = {int(search["user_id"]): db.user_has_delivery_access(int(search["user_id"]), now=closing_now)
                      for search in searches}
    candidates: list[tuple[int, bool, str, int, Row, Row, object]] = []
    for row in rows:
        listing_id = int(row["id"])
        listing = db.row_to_listing(row)
        if _is_too_old_to_notify(listing, max_age_days=max_listing_age_to_notify_days):
            continue

        for search in searches:
            if not eligible_users[int(search["user_id"])]:
                stats["access_skipped"] += 1
                continue
            result = match_listing_for_delivery(search, listing)
            if not result.is_match:
                continue
            stats["matched"] += 1
            if _is_unconfirmed_short_term_dates_result(result):
                stats["incomplete_short_term_skipped"] += 1
                continue
            candidates.append(
                (
                    result.sort_rank,
                    _listing_row_has_photo(row),
                    row["first_seen_at"],
                    listing_id,
                    row,
                    search,
                    result,
                )
            )

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)

    search_sent_counts: Counter[int] = Counter()
    user_sent_counts: Counter[int] = Counter()
    user_daily_counts: dict[int, int] = {}
    delivered_user_listings: set[tuple[int, int]] = set()
    delivered_listings_by_user: dict[int, list[object]] = defaultdict(list)
    delivered_searches: dict[int, tuple[int, int, str]] = {}
    blocked_user_ids: set[int] = set()
    daily_since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")

    sent_ids = {int(search["id"]): db.list_sent_listing_ids_for_search(int(search["id"])) for search in searches}
    shown_ids = {uid: db.list_shown_listing_ids_for_user(uid) for uid in eligible_users}
    rejected_ids = {uid: db.list_rejected_listing_ids_for_user(uid) for uid in eligible_users}
    equivalence_indexes = {}

    for _, _, _, listing_id, listing_row, search, result in candidates:
        search_id = int(search["id"])
        user_id = int(search["user_id"])
        if user_id in blocked_user_ids:
            stats["telegram_blocked_skipped"] += 1
            continue
        if (user_id, listing_id) in delivered_user_listings:
            continue

        listing = db.row_to_listing(listing_row)
        was_sent = listing_id in sent_ids[search_id]
        was_shown = listing_id in shown_ids[user_id]
        was_rejected = listing_id in rejected_ids[user_id]
        if was_sent or was_shown or was_rejected:
            stats["already_delivered_skipped"] += 1
            if was_sent:
                stats["already_sent_skipped"] += 1
            if was_shown:
                stats["already_shown_skipped"] += 1
            continue
        if search_sent_counts[search_id] >= min(max_per_search, SHOW_MORE_BATCH_SIZE) or user_sent_counts[user_id] >= max_per_user:
            stats["slot_cap_skipped"] += 1
            continue
        if user_id not in user_daily_counts:
            user_daily_counts[user_id] = db.count_sent_notifications_for_user_since(user_id, daily_since, scheduled=True)
        if user_daily_counts[user_id] >= max_per_user_daily:
            stats["daily_cap_skipped"] += 1
            continue

        if any(_listings_look_equivalent(listing, delivered_listing) for delivered_listing in delivered_listings_by_user[user_id]):
            db.mark_listing_shown_to_user(user_id, listing_id)
            db.mark_listing_sent(search_id, listing_id)
            db.log_event(
                "listing_duplicate_suppressed",
                user_id=user_id,
                chat_id=search["chat_id"],
                search_id=search_id,
                listing_id=listing_id,
                payload={
                    "source": listing.source,
                    "external_id": listing.external_id,
                    "url": listing.url,
                    "unified_delivery": True,
                    "within_batch": True,
                    "match_quality": result.quality,
                    "match_reasons": result.reasons,
                },
            )
            stats["duplicates_suppressed"] += 1
            continue
        if user_id not in equivalence_indexes:
            equivalence_indexes[user_id] = _build_listing_equivalence_index(
                [(int(row["id"]), db.row_to_listing(row)) for row in db.list_shown_listing_rows_for_user(user_id)]
            )
        if _listing_equivalent_to_any(listing_id, listing, equivalence_indexes[user_id]):
            db.mark_listing_shown_to_user(user_id, listing_id)
            db.mark_listing_sent(search_id, listing_id)
            db.log_event(
                "listing_duplicate_suppressed",
                user_id=user_id,
                chat_id=search["chat_id"],
                search_id=search_id,
                listing_id=listing_id,
                payload={
                    "source": listing.source,
                    "external_id": listing.external_id,
                    "url": listing.url,
                    "unified_delivery": True,
                    "match_quality": result.quality,
                    "match_reasons": result.reasons,
                },
            )
            stats["duplicates_suppressed"] += 1
            continue

        if not bot:
            continue

        try:
            delivered, telegram_message_id = await _send_listing_once(
                db, bot, search["chat_id"], listing, listing_id, result, search=search, scheduled=True,
            )
            if not delivered:
                if db.get_user_row(user_id)["telegram_blocked_at"]:
                    blocked_user_ids.add(user_id)
                    stats["telegram_blocked_skipped"] += 1
                continue
        except Forbidden as exc:
            db.set_telegram_blocked(user_id, True)
            deactivated = 0
            blocked_user_ids.add(user_id)
            db.log_event(
                "telegram_delivery_blocked",
                user_id=user_id,
                chat_id=search["chat_id"],
                search_id=search_id,
                listing_id=listing_id,
                payload={
                    "source": listing.source,
                    "external_id": listing.external_id,
                    "url": listing.url,
                    "unified_delivery": True,
                    "error": str(exc),
                    "deactivated_searches": deactivated,
                },
            )
            stats["telegram_blocked_skipped"] += 1
            continue
        db.mark_listing_shown_to_user(user_id, listing_id)
        db.mark_listing_sent(search_id, listing_id)
        db.log_event(
            "listing_sent",
            user_id=user_id,
            chat_id=search["chat_id"],
            search_id=search_id,
            listing_id=listing_id,
            telegram_message_id=telegram_message_id,
            payload={
                "source": listing.source,
                "external_id": listing.external_id,
                "url": listing.url,
                "unified_delivery": True,
                "match_quality": result.quality,
                "match_reasons": result.reasons,
            },
        )
        stats["sent"] += 1
        search_sent_counts[search_id] += 1
        user_sent_counts[user_id] += 1
        user_daily_counts[user_id] += 1
        delivered_user_listings.add((user_id, listing_id))
        delivered_listings_by_user[user_id].append(listing)
        delivered_searches[search_id] = (user_id, int(search["chat_id"]), "delivery")

    if bot:
        stats["subscription_nudges_sent"] = await _send_due_subscription_nudges(
            db, bot, now=closing_now, searches_created_since=searches_created_since)
        stats["activation_nudges_sent"] = await _send_due_activation_search_nudges(db, bot, now=closing_now, started_since=activation_started_since)
        stats["activation_followups_sent"] = await _send_due_activation_search_followups(db, bot, now=closing_now, started_since=activation_started_since)
        await _send_delivery_batch_followups(db, bot, delivered_searches, now=closing_now)
        if stale_followup_after_hours is not None and stale_followup_after_hours > 0:
            stats["stale_followups_sent"] = await _send_stale_search_followups(
                db,
                bot,
                searches,
                after_hours=stale_followup_after_hours,
                cooldown_hours=stale_followup_cooldown_hours,
                user_quiet_hours=stale_followup_user_quiet_hours,
                now=stale_followup_now,
            )
    return stats


def _is_unconfirmed_short_term_dates_result(result) -> bool:
    return result.quality == "compromise" and UNCONFIRMED_SHORT_TERM_DATES_REASON in result.reasons


async def send_more_listings(
    db: Database,
    bot: Bot,
    *,
    search_id: int,
    chat_id: int,
    user_id: int,
    source: str,
    batch_size: int = SHOW_MORE_BATCH_SIZE,
    max_per_user_daily: int = MAX_SHOW_MORE_DAILY,
) -> dict[str, int | str]:
    search = db.get_search_row(search_id)
    if source not in {"backfill", "delivery", "compromise"} or search is None or int(search["user_id"]) != int(user_id):
        message = await bot.send_message(chat_id=chat_id, text=STALE_SHOW_MORE_TEXT)
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": STALE_SHOW_MORE_TEXT, "source": "show_more_stale"},
        )
        return {"sent": 0, "remaining": 0, "status": "stale"}
    if not search["is_active"]:
        message = await bot.send_message(chat_id=chat_id, text=PAUSED_SHOW_MORE_TEXT, reply_markup=_build_paused_show_more_keyboard())
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": PAUSED_SHOW_MORE_TEXT, "source": "show_more_paused"},
        )
        return {"sent": 0, "remaining": 0, "status": "paused"}
    if not db.user_has_delivery_access(user_id):
        await _send_subscription_message(
            db,
            bot,
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            text=SUBSCRIPTION_PAYWALL_TEXT,
            event_type="show_more_subscription_paywall_sent",
        )
        return {"sent": 0, "remaining": 0, "status": "subscription_required"}

    daily_since = (datetime.now(timezone.utc) - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    daily_count = db.count_sent_notifications_for_user_since(user_id, daily_since, scheduled=False)
    if daily_count >= max_per_user_daily:
        message = await bot.send_message(chat_id=chat_id, text=DAILY_LIMIT_TEXT)
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": DAILY_LIMIT_TEXT, "source": "show_more_daily_limit"},
        )
        return {"sent": 0, "remaining": 0, "status": "daily_limit"}

    loading_message = await bot.send_message(chat_id=chat_id, text=SHOW_MORE_LOADING_TEXT, parse_mode="HTML")
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(loading_message, "message_id", None),
        payload={"text": SHOW_MORE_LOADING_TEXT, "source": "show_more_loading"},
    )

    allowed = max(min(batch_size, max_per_user_daily - daily_count), 0)
    candidates = _collect_more_candidates(db, search, source, limit=allowed + 1)
    batch = candidates[:allowed]
    if not batch:
        message = await bot.send_message(chat_id=chat_id, text=SHOW_MORE_EMPTY_TEXT)
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": SHOW_MORE_EMPTY_TEXT, "source": "show_more_empty"},
        )
        return {"sent": 0, "remaining": 0, "status": "empty"}

    sent = await _send_match_batch(
        db,
        bot,
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        matches=batch,
        source=source,
        show_more=True,
    )
    if sent == 0:
        await bot.send_message(chat_id=chat_id, text=SHOW_MORE_FAILED_TEXT)
        db.log_event("show_more_delivery_stalled", user_id=user_id, search_id=search_id,
                     payload={"source": source, "candidates": len(batch)})
        return {"sent": 0, "remaining": 0, "status": "delivery_failed"}
    remaining = len(_collect_more_candidates(db, search, source, limit=1))
    if remaining > 0 and daily_count + sent >= max_per_user_daily:
        message = await bot.send_message(chat_id=chat_id, text=DAILY_LIMIT_TEXT)
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": DAILY_LIMIT_TEXT, "source": "show_more_daily_limit"},
        )
    elif remaining > 0:
        await _send_show_more_prompt(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source=source, remaining=remaining)
    else:
        await _send_all_options_sent(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source=f"{source}_show_more_complete")
    return {"sent": sent, "remaining": remaining, "status": "sent"}


async def confirm_wait_for_exact_matches(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int,
) -> None:
    message = await bot.send_message(chat_id=chat_id, text=COMPROMISE_WAIT_TEXT)
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload={"text": COMPROMISE_WAIT_TEXT, "source": "compromise_wait"},
    )


def build_delivery_closing_text(now: datetime | None = None) -> str:
    local_now = _local_delivery_time(now)
    if local_now.hour == DELIVERY_NIGHT_SLOT_HOUR:
        return NIGHT_DELIVERY_CLOSING_TEXT
    return f"{random.choice(DAY_DELIVERY_CLOSING_STARTS)}\n\n{random.choice(DAY_DELIVERY_CLOSING_ENDINGS)}"


async def _send_delivery_batch_followups(
    db: Database,
    bot: Bot,
    delivered_searches: dict[int, tuple[int, int, str]],
    *,
    now: datetime | None = None,
) -> None:
    for search_id, (user_id, chat_id, source) in delivered_searches.items():
        search = db.get_search_row(search_id)
        if search is None:
            continue
        remaining = len(_collect_more_candidates(db, search, source, limit=1, existence_only=True))
        if remaining > 0:
            await _send_show_more_prompt(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source=source, remaining=remaining)
        else:
            await _send_all_options_sent(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source="delivery_slot_complete")


async def _send_all_options_sent(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int,
    source: str,
) -> None:
    message = await bot.send_message(chat_id=chat_id, text=ALL_OPTIONS_SENT_TEXT)
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload={"text": ALL_OPTIONS_SENT_TEXT, "source": source},
    )


async def _send_show_more_prompt(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int,
    source: str,
    remaining: int,
) -> None:
    message = await bot.send_message(
        chat_id=chat_id,
        text=SHOW_MORE_TEXT,
        reply_markup=_build_show_more_keyboard(source, search_id),
    )
    payload = {"text": SHOW_MORE_TEXT, "source": source, "remaining_estimate": remaining, "batch_size": SHOW_MORE_BATCH_SIZE}
    db.log_event(
        "show_more_prompt_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload=payload,
    )
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload=payload,
    )


async def _send_compromise_prompt(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int,
    remaining: int,
) -> None:
    search = db.get_search_row(search_id)
    text = _build_compromise_prompt_text(search)
    message = await bot.send_message(
        chat_id=chat_id,
        text=text,
        reply_markup=_build_compromise_keyboard(search_id, search),
    )
    payload = {"text": text, "source": "compromise", "remaining_estimate": remaining, "batch_size": SHOW_MORE_BATCH_SIZE}
    db.log_event(
        "compromise_prompt_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload=payload,
    )
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload=payload,
    )


def _build_show_more_keyboard(source: str, search_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(SHOW_MORE_BUTTON_TEXT, callback_data=f"show_more:{source}:{search_id}")]])


def _build_compromise_keyboard(search_id: int, search: Row | None = None) -> InlineKeyboardMarkup:
    if _should_use_dated_sublet_prompt(search):
        return InlineKeyboardMarkup(
            [
                [InlineKeyboardButton("Показать саблеты", callback_data=f"show_more:compromise:{search_id}")],
                [InlineKeyboardButton("Изменить запрос", callback_data="edit_search")],
            ]
        )
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🏠 Показать варианты", callback_data=f"show_more:compromise:{search_id}")],
            [InlineKeyboardButton("✨ Ждать точные", callback_data=f"compromise_wait:{search_id}")],
        ]
    )


def _build_compromise_prompt_text(search: Row | None) -> str:
    if _should_use_dated_sublet_prompt(search):
        return DATED_SUBLET_COMPROMISE_PROMPT_TEXT
    return COMPROMISE_PROMPT_TEXT


def _should_use_dated_sublet_prompt(search: Row | None) -> bool:
    if search is None:
        return False
    important_preferences = deserialize_list(search["important_preferences"] if "important_preferences" in search.keys() else None)
    lease_type = search["lease_type"] if "lease_type" in search.keys() else "long_term"
    raw_query = search["raw_query"] or ""
    return (lease_type == "short_term" or "саблет" in important_preferences or _looks_like_short_term_request(raw_query)) and _mentions_specific_dates(raw_query, search)


def _looks_like_short_term_request(raw_query: str) -> bool:
    return re.search(
        r"\bsublet\b|\bсаблет\w*\b|\bсабле\b|\bкраткосрок\w*\b|\bкраткосрочн\w*\b|\bпосуточн\w*\b|\bсуточн\w*\b|סא?בלט",
        raw_query,
        re.IGNORECASE,
    ) is not None


def _mentions_specific_dates(raw_query: str, search: Row) -> bool:
    if "entry_date" in search.keys() and search["entry_date"]:
        return True
    return (
        re.search(r"\b\d{1,2}\s*[-–—/]\s*\d{1,2}\s*(?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|сент|окт|ноя|дек)", raw_query, re.IGNORECASE)
        is not None
        or re.search(
            r"\b(?:с|от|from)\s+\d{1,2}\s*(?:янв|фев|мар|апр|ма[йя]|июн|июл|авг|сен|сент|окт|ноя|дек)",
            raw_query,
            re.IGNORECASE,
        )
        is not None
    )


def _build_paused_show_more_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("▶️ Возобновить", callback_data="resume_search")],
            [InlineKeyboardButton("🔎 Новый поиск", callback_data="new_search")],
        ]
    )


def _build_activation_search_reminder_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔎 Новый поиск", callback_data="new_search")]])


def build_stale_search_followup_text(search: Row) -> str:
    first_name = _clean_first_name(search["first_name"] if "first_name" in search.keys() else None)
    greeting = f"{first_name}, привет!" if first_name else "Привет!"
    summary = _format_interpreted_search(search) or "твой текущий поиск"
    return (
        f"{greeting} Я продолжаю искать новые варианты по твоему запросу 🔎\n\n"
        "Пока нет ничего подходящего под твои параметры:\n"
        f"{summary}.\n\n"
        "Я очень хочу тебе помочь ☺️\n\n"
        "👉 Можешь написать новый запрос, если хочешь расширить поиск: например другой район, бюджет или тип жилья.\n\n"
        "Или я продолжу искать по этим параметрам и пришлю, как только появится что-то новое 🏡"
    )


async def _send_stale_search_followups(
    db: Database,
    bot: Bot,
    searches: list[Row],
    *,
    after_hours: int,
    cooldown_hours: int,
    user_quiet_hours: int,
    now: datetime | None = None,
) -> int:
    now_utc = _utc_time(now)
    sent = 0
    handled_users: set[int] = set()

    for search in sorted(searches, key=lambda row: int(row["id"]), reverse=True):
        user_id = int(search["user_id"])
        if user_id in handled_users:
            continue
        if not _should_send_stale_search_followup(
            db,
            search,
            now_utc=now_utc,
            after_hours=after_hours,
            cooldown_hours=cooldown_hours,
            user_quiet_hours=user_quiet_hours,
        ):
            continue

        text = build_stale_search_followup_text(search)
        message = await _send_telegram_message(
            db=db,
            bot=bot,
            chat_id=int(search["chat_id"]),
            user_id=user_id,
            blocked_event_type="stale_search_followup_blocked",
            blocked_payload={"search_id": int(search["id"]), "source": STALE_SEARCH_FOLLOWUP_SOURCE, "text": text},
            text=text,
        )
        if message is None:
            handled_users.add(user_id)
            continue
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=search["chat_id"],
            search_id=search["id"],
            telegram_message_id=getattr(message, "message_id", None),
            payload={"source": STALE_SEARCH_FOLLOWUP_SOURCE, "text": text},
        )
        handled_users.add(user_id)
        sent += 1

    return sent


def _should_send_stale_search_followup(
    db: Database,
    search: Row,
    *,
    now_utc: datetime,
    after_hours: int,
    cooldown_hours: int,
    user_quiet_hours: int,
) -> bool:
    user_id = int(search["user_id"])
    last_bot_activity = _latest_datetime(
        _parse_db_datetime(db.latest_user_event_at(user_id, BOT_ACTIVITY_EVENT_TYPES)),
        _row_datetime(search, "created_at"),
    )
    if last_bot_activity is not None and now_utc - last_bot_activity < timedelta(hours=after_hours):
        return False

    last_user_message = _parse_db_datetime(db.latest_user_event_at(user_id, ("user_message_received",)))
    if last_user_message is not None and now_utc - last_user_message < timedelta(hours=user_quiet_hours):
        return False

    last_followup = _parse_db_datetime(
        db.latest_user_event_at(
            user_id,
            ("bot_message_sent",),
            payload_source=STALE_SEARCH_FOLLOWUP_SOURCE,
        )
    )
    if last_followup is not None and now_utc - last_followup < timedelta(hours=cooldown_hours):
        return False

    return True


def _clean_first_name(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _latest_datetime(*values: datetime | None) -> datetime | None:
    present = [value for value in values if value is not None]
    return max(present) if present else None


def _row_datetime(row: Row, key: str) -> datetime | None:
    if key not in row.keys():
        return None
    return _parse_db_datetime(row[key])


def _parse_db_datetime(value: object) -> datetime | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace(" ", "T"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _utc_time(value: datetime | None = None) -> datetime:
    current = value or datetime.now(timezone.utc)
    if current.tzinfo is None:
        return current.replace(tzinfo=timezone.utc)
    return current.astimezone(timezone.utc)


async def _send_delivery_closing_messages(
    db: Database,
    bot: Bot,
    delivered_users: dict[int, tuple[int, int]],
    *,
    source: str,
    now: datetime | None = None,
) -> None:
    if not delivered_users:
        return

    for user_id, (chat_id, search_id) in delivered_users.items():
        text = build_delivery_closing_text(now)
        message = await bot.send_message(chat_id=chat_id, text=text)
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": text, "source": source},
        )


def _local_delivery_time(now: datetime | None = None) -> datetime:
    local_tz = ZoneInfo(DELIVERY_TIMEZONE)
    value = now or datetime.now(local_tz)
    if value.tzinfo is None:
        return value.replace(tzinfo=local_tz)
    return value.astimezone(local_tz)


async def _poll_source_once(
    db: Database,
    bot: Bot | None,
    source: ListingSource,
    searches: list[Row],
    max_notifications: int | None = None,
    max_listing_age_to_notify_days: int = 3,
) -> dict[str, int]:
    fetch_listings = source.fetch_listings
    if iscoroutinefunction(fetch_listings):
        listings = await fetch_listings()
    else:
        listings_result = await asyncio.to_thread(fetch_listings)
        listings = await listings_result if isawaitable(listings_result) else listings_result

    sent_count = 0
    new_listing_count = 0
    matched_count = 0
    candidates: list[tuple[int, bool, str, int, object, Row, object]] = []

    observed_in_live_feed = getattr(source, "confirms_live_presence", False)
    for listing in listings:
        listing_id, is_new = db.save_listing(listing, observed_in_live_feed=observed_in_live_feed)
        if is_new:
            new_listing_count += 1

        if not is_new or not searches:
            continue

        if _is_too_old_to_notify(listing, max_age_days=max_listing_age_to_notify_days):
            continue

        for search in searches:
            result = match_listing_for_delivery(search, listing)
            if not result.is_match:
                continue

            matched_count += 1

            candidates.append(
                (
                    result.sort_rank,
                    bool(getattr(listing, "photo_url", None) or getattr(listing, "photo_urls", [])),
                    getattr(listing, "source_posted_at", None) or "",
                    listing_id,
                    listing,
                    search,
                    result,
                )
            )

    candidates.sort(key=lambda item: (item[0], item[1], item[2], item[3]), reverse=True)

    for _, _, _, listing_id, listing, search, result in candidates:
        if (
            db.was_listing_sent(search["id"], listing_id)
            or db.was_listing_shown_to_user(search["user_id"], listing_id)
            or db.was_listing_rejected_by_user(search["user_id"], listing_id)
        ):
            continue
        if _was_equivalent_listing_shown_to_user(db, search["user_id"], listing_id, listing):
            db.mark_listing_shown_to_user(search["user_id"], listing_id)
            db.mark_listing_sent(search["id"], listing_id)
            db.log_event(
                "listing_duplicate_suppressed",
                user_id=search["user_id"],
                chat_id=search["chat_id"],
                search_id=search["id"],
                listing_id=listing_id,
                payload={
                    "source": listing.source,
                    "external_id": listing.external_id,
                    "url": listing.url,
                    "match_quality": result.quality,
                    "match_reasons": result.reasons,
                },
            )
            continue

        if bot:
            if max_notifications is not None and sent_count >= max_notifications:
                continue
            delivered, telegram_message_id = await _send_listing_once(db, bot, search["chat_id"], listing, listing_id, result, search=search)
            if not delivered:
                continue
            db.mark_listing_shown_to_user(search["user_id"], listing_id)
            db.mark_listing_sent(search["id"], listing_id)
            db.log_event(
                "listing_sent",
                user_id=search["user_id"],
                chat_id=search["chat_id"],
                search_id=search["id"],
                listing_id=listing_id,
                telegram_message_id=telegram_message_id,
                payload={
                    "source": listing.source,
                    "external_id": listing.external_id,
                    "url": listing.url,
                    "match_quality": result.quality,
                    "match_reasons": result.reasons,
                },
            )
            sent_count += 1

    return {
        "fetched": len(listings),
        "new_listings": new_listing_count,
        "matched": matched_count,
        "sent": sent_count,
        "searches": len(searches),
    }


def _was_equivalent_listing_shown_to_user(db: Database, user_id: int, listing_id: int, listing) -> bool:
    shown_listings = [(int(row["id"]), db.row_to_listing(row)) for row in db.list_shown_listing_rows_for_user(user_id)]
    return _listing_equivalent_to_any(listing_id, listing, _build_listing_equivalence_index(shown_listings))


def _build_listing_equivalence_index(listings: list[tuple[int, object]]) -> dict[str, object]:
    url_keys: set[str] = set()
    photo_keys: set[str] = set()
    buckets: dict[tuple[str, int], list[tuple[int, object]]] = {}
    for listing_id, listing in listings:
        url = getattr(listing, "url", None)
        if url:
            url_keys.add(_normalize_url(url))
        for photo_url in _listing_photo_keys(listing):
            photo_keys.add(photo_url)
        city_key = _listing_city_key(listing)
        rooms_key = _listing_rooms_key(listing)
        if city_key and rooms_key is not None:
            buckets.setdefault((city_key, rooms_key), []).append((listing_id, listing))
    return {"urls": url_keys, "photos": photo_keys, "buckets": buckets}


def _listing_equivalent_to_any(listing_id: int, listing, index: dict[str, object]) -> bool:
    url = getattr(listing, "url", None)
    if url and _normalize_url(url) in index["urls"]:
        return True
    photo_keys = _listing_photo_keys(listing)
    if photo_keys and photo_keys.intersection(index["photos"]):
        return True

    city_key = _listing_city_key(listing)
    rooms_key = _listing_rooms_key(listing)
    if not city_key or rooms_key is None:
        return False

    buckets = index["buckets"]
    candidates = []
    for nearby_rooms_key in (rooms_key - 1, rooms_key, rooms_key + 1):
        candidates.extend(buckets.get((city_key, nearby_rooms_key), []))
    for shown_listing_id, shown_listing in candidates:
        if shown_listing_id == listing_id:
            continue
        if _listings_look_equivalent(listing, shown_listing):
            return True
    return False


def _listing_city_key(listing) -> str:
    return _norm_text(getattr(listing, "location_city_id", None) or getattr(listing, "city", None))


def _listing_rooms_key(listing) -> int | None:
    rooms = getattr(listing, "rooms", None)
    if rooms is None:
        return None
    return int(round(float(rooms) * 4))


def _listing_photo_keys(listing) -> set[str]:
    # Historical galleries from these sites included recommended properties.
    # Only the main schema/feed/card photo is safe duplicate evidence. Keep
    # galleries intact for display; never index their unverified extra photos.
    if str(getattr(listing, "source", "")).casefold() in {"komo", "realta"}:
        photo = getattr(listing, "photo_url", None)
        return {_normalize_url(photo)} if photo else set()
    photo_keys = {_normalize_url(value) for value in getattr(listing, "photo_urls", []) if value}
    photo_url = getattr(listing, "photo_url", None)
    if photo_url:
        photo_keys.add(_normalize_url(photo_url))
    return photo_keys


def _listings_look_equivalent(left, right) -> bool:
    if left.url and right.url and _normalize_url(left.url) == _normalize_url(right.url):
        return True
    if _shared_photo(left, right):
        return True
    if not _same_city(left, right):
        return False
    if not _same_rooms(left, right):
        return False
    if not _similar_price(left, right):
        return False
    if not _compatible_area(left, right):
        return False
    if not _compatible_floor(left, right):
        return False

    left_street = _norm_text(getattr(left, "street", None))
    right_street = _norm_text(getattr(right, "street", None))
    if left_street and right_street:
        return left_street == right_street

    left_neighborhood = _norm_text(getattr(left, "location_neighborhood_id", None) or getattr(left, "neighborhood", None))
    right_neighborhood = _norm_text(getattr(right, "location_neighborhood_id", None) or getattr(right, "neighborhood", None))
    if left_neighborhood and right_neighborhood:
        return left_neighborhood == right_neighborhood and _has_area_or_floor(left, right)

    left_district = _norm_text(getattr(left, "location_district_id", None) or getattr(left, "district", None))
    right_district = _norm_text(getattr(right, "location_district_id", None) or getattr(right, "district", None))
    if left_district and right_district:
        return left_district == right_district and _has_area_or_floor(left, right)

    return _both_room_only_without_precise_location(left, right)


def _both_room_only_without_precise_location(left, right) -> bool:
    if not (_matcher_looks_like_room_rental(left) and _matcher_looks_like_room_rental(right)):
        return False
    if _has_area_or_floor(left, right):
        return False
    return _same_source_family(left, right)


def _same_source_family(left, right) -> bool:
    left_source = _norm_text(getattr(left, "source", None))
    right_source = _norm_text(getattr(right, "source", None))
    if not left_source or not right_source:
        return False
    return left_source == right_source or {left_source, right_source} <= {"facebook", "facebook marketplace"}


@lru_cache(maxsize=8192)
def _normalize_url(value: str) -> str:
    parts = urlsplit(value)
    if parts.query and _query_is_identity(parts.query):
        query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), query, ""))
    return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))


def _query_is_identity(query: str) -> bool:
    keys = {key.casefold() for key, _ in parse_qsl(query, keep_blank_values=True)}
    return bool(keys.intersection({"id", "listingid", "listing_id", "modaanum", "picnum", "imageid", "photoid"}))


def _shared_photo(left, right) -> bool:
    left_photos = _listing_photo_keys(left)
    right_photos = _listing_photo_keys(right)
    return bool(left_photos and right_photos and left_photos.intersection(right_photos))


def _same_city(left, right) -> bool:
    left_city = _norm_text(getattr(left, "location_city_id", None) or getattr(left, "city", None))
    right_city = _norm_text(getattr(right, "location_city_id", None) or getattr(right, "city", None))
    return bool(left_city and right_city and left_city == right_city)


def _same_rooms(left, right) -> bool:
    left_rooms = getattr(left, "rooms", None)
    right_rooms = getattr(right, "rooms", None)
    if left_rooms is None or right_rooms is None:
        return False
    return abs(float(left_rooms) - float(right_rooms)) <= 0.25


def _similar_price(left, right) -> bool:
    left_price = getattr(left, "price", None)
    right_price = getattr(right, "price", None)
    if left_price is None or right_price is None:
        return False
    tolerance = max(300, int(min(left_price, right_price) * 0.05))
    return abs(int(left_price) - int(right_price)) <= tolerance


def _compatible_area(left, right) -> bool:
    left_area = getattr(left, "area_sqm", None)
    right_area = getattr(right, "area_sqm", None)
    if left_area is None or right_area is None:
        return True
    tolerance = max(5.0, min(float(left_area), float(right_area)) * 0.08)
    return abs(float(left_area) - float(right_area)) <= tolerance


def _compatible_floor(left, right) -> bool:
    left_floor = getattr(left, "floor", None)
    right_floor = getattr(right, "floor", None)
    if left_floor is None or right_floor is None:
        return True
    return abs(int(left_floor) - int(right_floor)) <= 1


def _has_area_or_floor(left, right) -> bool:
    return (
        getattr(left, "area_sqm", None) is not None and getattr(right, "area_sqm", None) is not None
    ) or (
        getattr(left, "floor", None) is not None and getattr(right, "floor", None) is not None
    )


def _norm_text(value: object) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value).casefold()).strip()


def _remaining_notifications(max_notifications: int | None, sent_count: int) -> int | None:
    if max_notifications is None:
        return None
    return max(max_notifications - sent_count, 0)


def _is_too_old_to_notify(listing, *, max_age_days: int | None) -> bool:
    if max_age_days is None or max_age_days <= 0:
        return False
    source_posted_at = getattr(listing, "source_posted_at", None)
    if not source_posted_at:
        return False
    posted_at = _parse_datetime(source_posted_at)
    if posted_at is None:
        return False
    return posted_at < datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=max_age_days)


def _parse_datetime(value: str) -> datetime | None:
    for candidate in (value, value.replace("T", " ").replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return None


BACKFILL_INTRO_DELAY_SECONDS = env_int("OLLY_BACKFILL_INTRO_DELAY_SECONDS", 5)
BACKFILL_BETWEEN_LISTINGS_DELAY_SECONDS = env_int("OLLY_BACKFILL_BETWEEN_LISTINGS_DELAY_SECONDS", 5)
BACKFILL_MAX_LISTINGS = env_int("OLLY_BACKFILL_MAX_LISTINGS", 20)
BACKFILL_BATCH_SIZE = env_int("OLLY_BACKFILL_BATCH_SIZE", 10)
BACKFILL_BETWEEN_BATCHES_DELAY_SECONDS = env_int("OLLY_BACKFILL_BETWEEN_BATCHES_DELAY_SECONDS", 30 * 60)
BACKFILL_SCAN_LIMIT = env_int("OLLY_BACKFILL_SCAN_LIMIT", 3000)
BACKFILL_MIN_FRESH_MATCHES = 5
BACKFILL_FRESH_DAYS = 7
BACKFILL_COMPLETE_TEXT = ALL_OPTIONS_SENT_TEXT
BACKFILL_CHECKING_TEXT = "<i>Пошел искать, скоро вернусь...</i>"
BACKFILL_INTRO_TEXT = (
    "✨ Уже нашёл несколько вариантов по твоему запросу. Сейчас пришлю.\n\n"
    "Сначала покажу самые точные совпадения."
)
BACKFILL_NO_EXCELLENT_TEXT = (
    "✨ Точных вариантов прямо сейчас не нашёл.\n\n"
    "Я не буду присылать первые варианты шире запроса, чтобы не шуметь. "
    "Продолжу следить за новыми объявлениями и пришлю, как только появится точное совпадение."
)


def _is_search_active(db: Database, search_id: int) -> bool:
    search = db.get_search_row(search_id)
    return bool(search and search["is_active"] and db.user_has_delivery_access(int(search["user_id"])))


def _subscription_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("1 неделя", callback_data="subscribe_plan:week")],
            [InlineKeyboardButton("2 недели", callback_data="subscribe_plan:two_weeks")],
            [InlineKeyboardButton("1 месяц", callback_data="subscribe_plan:month")],
        ]
    )


async def _send_subscription_message(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int | None,
    text: str,
    event_type: str,
    durable: bool = False,
    notification_key: str | None = None,
    notice_payload: dict | None = None,
    reply_markup=None,
    contact_guard: str | None = None,
    contact_now=None,
) -> bool:
    keyboard = reply_markup or _subscription_keyboard()
    if durable:
        from olly.renewal import reserve_contact, finish_contact
        stamp = contact_now or utcnow()
        if contact_guard and not reserve_contact(db, user_id=user_id, key=contact_guard, now=stamp):
            return False
        try:
            message = await send_notification_once(
                db, user_id=user_id, notification_key=notification_key or event_type,
                send=lambda: bot.send_message(chat_id=chat_id, text=text, reply_markup=keyboard))
        finally:
            if contact_guard:
                finish_contact(db, user_id=user_id, key=contact_guard,
                               notice_key=notification_key or event_type, now=stamp)
    else:
        message = await _send_telegram_message(
            db=db,
            bot=bot,
            chat_id=chat_id,
            user_id=user_id,
            blocked_event_type=f"{event_type}_blocked",
            blocked_payload={"search_id": search_id, "text": text},
            text=text,
            reply_markup=keyboard,
        )
    if message is None:
        if contact_guard and db.get_user_row(user_id)["telegram_blocked_at"]:
            db.log_event(f"{event_type}_blocked", user_id=user_id, search_id=search_id,
                         payload={"notification_key": notification_key, "error_type": "Forbidden",
                                  "error": "bot was blocked or the account is unavailable"})
        return False
    db.log_event(
        event_type,
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload={"text": text, **(notice_payload or {})},
    )
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload={"text": text, "source": event_type, **(notice_payload or {})},
    )
    return True


async def _maybe_send_trial_intro_before_listing(db, bot, *, user_id, chat_id, search_id) -> bool:
    """A durable preface, independent from the trial clock (which starts after delivery)."""
    user = db.get_user_row(user_id)
    if is_user_before_subscription_launch(user) or db.get_user_access(user_id) is not None:
        return True
    key = "trial_intro_before_first_listing"
    message = await send_notification_once(
        db, user_id=user_id, notification_key=key,
        send=lambda: bot.send_message(chat_id=chat_id, text=TRIAL_STARTED_TEXT),
    )
    if message is not None:
        db.log_event("trial_intro_sent", user_id=user_id, chat_id=chat_id, search_id=search_id,
                     telegram_message_id=getattr(message, "message_id", None),
                     payload={"text": TRIAL_STARTED_TEXT})
        db.log_event("bot_message_sent", user_id=user_id, chat_id=chat_id, search_id=search_id,
                     telegram_message_id=getattr(message, "message_id", None),
                     payload={"text": TRIAL_STARTED_TEXT, "source": "trial_intro"})
        return True
    # Another worker may be sending the preface. Never race ahead of it, or retry an uncertain send.
    with db._connect() as conn:
        previous = conn.execute(
            "SELECT state FROM notification_attempts WHERE user_id=? AND notification_key=?",
            (user_id, key),
        ).fetchone()
    return bool(previous and previous["state"] == "sent")


async def _maybe_start_trial_after_listing_sent(db: Database, bot: Bot, *, user_id: int, chat_id: int, search_id: int) -> None:
    access = db.maybe_start_trial_after_listing_sent(user_id, now=utcnow())
    if access is None:
        return
    db.log_event(
        "trial_started", user_id=user_id, chat_id=chat_id, search_id=search_id,
        payload={"trial_started_at": access["trial_started_at"], "trial_ends_at": access["trial_ends_at"]},
    )


def _renewal_still_eligible(db, row, now, expected_search=None):
    from olly.subscriptions import parse_db_datetime, format_db_datetime
    uid = int(row['user_id'])
    user = db.get_user_row(uid); search = db.get_search_row(int(row['search_id']))
    if not user or not user['notifications_enabled'] or user['telegram_blocked_at'] or not search or not search['is_active']:
        return False
    if expected_search is not None and any(search[k] != expected_search[k] for k in (
            'raw_query', 'city_options', 'important_preferences', 'max_price', 'rooms_options',
            'rooms', 'district', 'neighborhood', 'rooms_min', 'rooms_max')):
        return False
    access = db.get_user_access(uid)
    if access is None:
        return False
    ends = [parse_db_datetime(access[k]) for k in ['trial_ends_at', 'paid_until'] if access[k]]
    end = max((value for value in ends if value is not None), default=None)
    return (end is not None and format_db_datetime(end) == row['cycle_end']
            and db.user_has_delivery_access(uid, now=now) == (row['nudge_type'] == 'trial_ending'))


async def _send_due_subscription_nudges(db: Database, bot: Bot, *, now: datetime | None = None, searches_created_since: str | None = None) -> int:
    from olly.renewal import RENEWAL_MATCHES_TEXT, new_candidate_ids
    current = now or utcnow()
    sent = 0
    text_by_type = {
        "trial_ending": (TRIAL_ENDING_TEXT, "trial_ending_reminder_sent"),
        "trial_expired": (SUBSCRIPTION_PAYWALL_TEXT, "trial_expired_paywall_sent"),
        "paid_expired": (SUBSCRIPTION_PAYWALL_TEXT.replace("Бесплатные 2 дня закончились.", "Срок доступа закончился."), "paid_expired_paywall_sent"),
    }
    for row in db.list_subscription_nudges_due(now=current, searches_created_since=searches_created_since):
        uid = int(row['user_id']); sid = int(row['search_id'])
        if not _renewal_still_eligible(db, row, current):
            continue
        search = db.get_search_row(sid)
        payload = {'cycle_end': row['cycle_end']}
        key = row['notification_key']; keyboard = None
        if row['nudge_type'] == 'renewal_check':
            matches = _collect_backfill_matches(db, search, 7, include_previously_shown=False,
                                               older_live_only=True, quality_filter='excellent')
            ids = new_candidate_ids(matches, row)
            if ids and row['announced_listing_ids']:
                announced_rows = []
                known = row['announced_listing_ids']
                with db._connect() as conn:
                    for offset in range(0, len(known), 500):
                        batch = known[offset:offset+500]
                        announced_rows.extend(conn.execute(
                            'SELECT * FROM listings WHERE id IN (' + ','.join('?' for _ in batch) + ')', batch).fetchall())
                announced = [(int(r['id']), db.row_to_listing(r)) for r in announced_rows]
                index = _build_listing_equivalence_index(announced)
                ids = [lid for lid, record, _ in matches if lid in ids and not
                       _listing_equivalent_to_any(lid, db.row_to_listing(record), index)]
            if ids:
                from olly.bot import build_subscribe_keyboard
                keyboard = build_subscribe_keyboard()
                text, event_type = RENEWAL_MATCHES_TEXT, 'new_matches_renewal_notice_sent'
                payload.update(listing_ids=[lid for lid, _, _ in matches], new_listing_ids=ids,
                               promo_number=row['promo_count']+1)
            elif row['promo_count'] == 0 and not row['fallback_sent']:
                text, event_type = TRIAL_EXPIRED_DAY1_TEXT, 'trial_expired_day1_sent'
                key = f"subscription:{row['cycle_key']}:followup"
            else:
                continue
        else:
            text, event_type = text_by_type[row['nudge_type']]
        if not _renewal_still_eligible(db, row, current, expected_search=search):
            continue
        if await _send_subscription_message(
            db, bot, user_id=uid, chat_id=int(row['chat_id']), search_id=sid,
            text=text, event_type=event_type, durable=True, notification_key=key,
            notice_payload=payload, reply_markup=keyboard,
            contact_guard=f"subscription:{row['cycle_key']}:guard", contact_now=current,
        ):
            sent += 1
    return sent


def _activation_still_eligible(db, row):
    uid = int(row['user_id'])
    user = db.get_user_row(uid)
    if not user or not user['notifications_enabled'] or user['telegram_blocked_at'] or user['chat_id'] != row['chat_id']:
        return False
    with db._connect() as conn:
        latest = conn.execute("SELECT MAX(created_at) FROM events WHERE user_id=? AND event_type='start_command_received'", (uid,)).fetchone()[0]
        if latest != row['started_at']:
            return False
        if any(conn.execute('SELECT 1 FROM ' + table + ' WHERE ' + field + '=? LIMIT 1', (uid,)).fetchone()
               for table, field in [('searches','user_id'),('pending_searches','user_id'),('user_access','user_id')]):
            return False
        return conn.execute("SELECT 1 FROM events WHERE user_id=? AND event_type='support_message_received' AND created_at>=? LIMIT 1",
                            (uid,row['started_at'])).fetchone() is None


async def _send_due_activation_search_nudges(db: Database, bot: Bot, *, now: datetime | None = None, started_since: str | None = None) -> int:
    sent = 0
    started_since = started_since or env('OLLY_DELIVERY_SEARCHES_CREATED_SINCE')
    for row in db.list_activation_search_nudges_due(now=now or utcnow(), started_since=started_since):
        if not _activation_still_eligible(db, row):
            continue
        message = await _send_telegram_message(
            db=db,
            bot=bot,
            chat_id=int(row["chat_id"]),
            user_id=int(row["user_id"]),
            blocked_event_type="activation_search_reminder_blocked",
            notification_key=f"activation_search_reminder:{row['started_at']}",
            blocked_payload={"started_at": row["started_at"]},
            text=ACTIVATION_SEARCH_REMINDER_TEXT,
            reply_markup=_build_activation_search_reminder_keyboard(),
        )
        if message is None:
            continue
        db.log_event(
            "activation_search_reminder_sent",
            user_id=int(row["user_id"]),
            chat_id=int(row["chat_id"]),
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": ACTIVATION_SEARCH_REMINDER_TEXT, "started_at": row["started_at"]},
        )
        db.log_event(
            "bot_message_sent",
            user_id=int(row["user_id"]),
            chat_id=int(row["chat_id"]),
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": ACTIVATION_SEARCH_REMINDER_TEXT, "source": "activation_search_reminder"},
        )
        sent += 1
    return sent


async def _send_telegram_message(
    *,
    db: Database,
    bot: Bot,
    chat_id: int,
    user_id: int | None = None,
    blocked_event_type: str | None = None,
    blocked_payload: dict | None = None,
    notification_key: str | None = None,
    **kwargs,
):
    if notification_key is not None and user_id is not None:
        return await send_notification_once(db, user_id=user_id, notification_key=notification_key,
                                            send=lambda: bot.send_message(chat_id=chat_id, **kwargs))
    if delivery_paused(db):
        return None
    try:
        return await bot.send_message(chat_id=chat_id, **kwargs)
    except Forbidden as exc:
        if not blocked_event_type:
            raise
        if user_id is not None:
            db.set_telegram_blocked(user_id, True)
        payload = dict(blocked_payload or {})
        payload["error"] = str(exc)
        db.log_event(blocked_event_type, user_id=user_id, chat_id=chat_id, payload=payload)
        return None


async def _send_telegram_photo_or_message(
    *,
    bot: Bot,
    chat_id: int,
    photo,
    message_text: str,
    reply_markup,
    **photo_kwargs,
):
    try:
        return await bot.send_photo(chat_id=chat_id, photo=photo, reply_markup=reply_markup,
                                    read_timeout=30, write_timeout=30, connect_timeout=10, pool_timeout=10,
                                    **photo_kwargs)
    except BadRequest as exc:
        if not any(reason in str(exc).lower() for reason in (
            "wrong type of the web page content", "failed to get http url content",
            "wrong file identifier/http url specified", "photo_invalid_dimensions",
        )):
            raise
        return await bot.send_message(
            chat_id=chat_id,
            text=message_text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
            read_timeout=30, write_timeout=30, connect_timeout=10, pool_timeout=10,
        )


async def _send_due_activation_search_followups(db: Database, bot: Bot, *, now: datetime | None = None, started_since: str | None = None) -> int:
    current = now or utcnow()
    if not _is_activation_followup_window(current):
        return 0

    sent = 0
    started_since = started_since or env('OLLY_DELIVERY_SEARCHES_CREATED_SINCE')
    for row in db.list_activation_search_followups_due(now=current, started_since=started_since):
        if not _activation_still_eligible(db, row):
            continue
        message = await _send_telegram_message(
            db=db,
            bot=bot,
            chat_id=int(row["chat_id"]),
            user_id=int(row["user_id"]),
            blocked_event_type="activation_search_followup_blocked",
            notification_key=f"activation_search_followup:{row['started_at']}",
            blocked_payload={"started_at": row["started_at"], "first_nudge_at": row["first_nudge_at"]},
            text=ACTIVATION_SEARCH_FOLLOWUP_TEXT,
            reply_markup=_build_activation_search_reminder_keyboard(),
        )
        if message is None:
            continue
        db.log_event(
            "activation_search_followup_sent",
            user_id=int(row["user_id"]),
            chat_id=int(row["chat_id"]),
            telegram_message_id=getattr(message, "message_id", None),
            payload={
                "text": ACTIVATION_SEARCH_FOLLOWUP_TEXT,
                "started_at": row["started_at"],
                "first_nudge_at": row["first_nudge_at"],
            },
        )
        db.log_event(
            "bot_message_sent",
            user_id=int(row["user_id"]),
            chat_id=int(row["chat_id"]),
            telegram_message_id=getattr(message, "message_id", None),
            payload={"text": ACTIVATION_SEARCH_FOLLOWUP_TEXT, "source": "activation_search_followup"},
        )
        sent += 1
    return sent


def _is_activation_followup_window(now: datetime) -> bool:
    current = now
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    local = current.astimezone(ZoneInfo(DELIVERY_TIMEZONE))
    return local.hour == ACTIVATION_FOLLOWUP_HOUR


async def run_initial_backfill(
    db: Database,
    bot: Bot,
    search_id: int,
    chat_id: int,
    *,
    intro_delay_seconds: float = BACKFILL_INTRO_DELAY_SECONDS,
    between_listings_delay_seconds: float = BACKFILL_BETWEEN_LISTINGS_DELAY_SECONDS,
    max_listings: int = BACKFILL_MAX_LISTINGS,
    batch_size: int = BACKFILL_BATCH_SIZE,
    between_batches_delay_seconds: float = BACKFILL_BETWEEN_BATCHES_DELAY_SECONDS,
    include_previously_shown: bool = True,
    closing_now: datetime | None = None,
) -> int:
    search = db.get_search_row(search_id)
    if search is None:
        return 0
    if not search["is_active"]:
        return 0
    if not search["backfill_needed"]:
        return 0

    user_id = search["user_id"]
    if not _is_search_active(db, search_id):
        return 0
    db.log_event(
        "backfill_started",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload={"include_previously_shown": include_previously_shown, "max_listings": max_listings},
    )
    checking_message = await bot.send_message(chat_id=chat_id, text=BACKFILL_CHECKING_TEXT, parse_mode="HTML")
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(checking_message, "message_id", None),
        payload={"text": BACKFILL_CHECKING_TEXT, "source": "backfill_checking"},
    )
    chosen_matches: list[tuple[int, Row, object]] = []
    collection_attempts: list[dict[str, int | bool]] = []

    for chosen_days in (1, 3, BACKFILL_FRESH_DAYS):
        chosen_matches = _collect_backfill_matches(
            db, search, max_age_days=chosen_days, include_previously_shown=include_previously_shown,
        )
        collection_attempts.append({"days": chosen_days, "candidates": len(chosen_matches)})
        if sum(_is_auto_backfill_quality(match[2].quality) for match in chosen_matches) >= BACKFILL_MIN_FRESH_MATCHES:
            break
    else:
        chosen_matches = _collect_backfill_matches(
            db, search, max_age_days=BACKFILL_FRESH_DAYS,
            include_previously_shown=include_previously_shown, older_live_only=True,
        )
        collection_attempts.append({"days": BACKFILL_FRESH_DAYS, "older_live_only": True, "candidates": len(chosen_matches)})

    db.log_event(
        "candidates_collected",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload={
            "chosen_days": chosen_days,
            "candidates": len(chosen_matches),
            "attempts": collection_attempts,
            "include_previously_shown": include_previously_shown,
        },
    )

    auto_matches = [match for match in chosen_matches if _is_auto_backfill_quality(match[2].quality)]
    if chosen_matches and not auto_matches:
        if not _is_search_active(db, search_id):
            _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=len(chosen_matches), status="inactive_before_no_auto_reply")
            return 0
        await _send_compromise_prompt(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, remaining=len(chosen_matches))
        db.mark_search_backfill_completed(search_id)
        _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=len(chosen_matches), status="compromise_prompted")
        return 0
    chosen_matches = auto_matches

    if not chosen_matches:
        if not _is_search_active(db, search_id):
            _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=0, status="inactive_before_empty_reply")
            return 0
        empty_text = _build_empty_backfill_text(search, db)
        empty_message = await bot.send_message(
            chat_id=chat_id,
            text=empty_text,
        )
        db.log_event(
            "bot_message_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(empty_message, "message_id", None),
            payload={"text": empty_text},
        )
        db.mark_search_backfill_completed(search_id)
        _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=0, status="empty")
        return 0

    intro = BACKFILL_INTRO_TEXT

    if not _is_search_active(db, search_id):
        _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=len(chosen_matches), status="inactive_before_intro")
        return 0
    intro_message = await bot.send_message(chat_id=chat_id, text=intro)
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(intro_message, "message_id", None),
        payload={"text": intro},
    )
    if intro_delay_seconds > 0:
        await asyncio.sleep(intro_delay_seconds)
    if not _is_search_active(db, search_id):
        _log_backfill_done(db, user_id, chat_id, search_id, sent=0, candidates=len(chosen_matches), status="inactive_after_intro")
        return 0

    sent = 0
    auto_batch_size = min(batch_size if batch_size > 0 else SHOW_MORE_BATCH_SIZE, max_listings)
    matches_to_send = chosen_matches[:auto_batch_size]
    for listing_id, listing_row, result in matches_to_send:
        if not _is_search_active(db, search_id):
            _log_backfill_done(db, user_id, chat_id, search_id, sent=sent, candidates=len(chosen_matches), status="inactive_before_listing")
            return sent
        if sent > 0:
            if between_listings_delay_seconds > 0:
                await asyncio.sleep(between_listings_delay_seconds)
            if not _is_search_active(db, search_id):
                _log_backfill_done(db, user_id, chat_id, search_id, sent=sent, candidates=len(chosen_matches), status="inactive_during_delay")
                return sent

        listing = db.row_to_listing(listing_row)
        delivered, telegram_message_id = await _send_listing_once(db, bot, chat_id, listing, listing_id, result, search=search)
        if not delivered:
            continue
        if sent == 0:
            db.log_event(
                "first_listing_sent",
                user_id=user_id,
                chat_id=chat_id,
                search_id=search_id,
                listing_id=listing_id,
                telegram_message_id=telegram_message_id,
                payload={"match_quality": result.quality, "match_reasons": result.reasons},
            )
        db.mark_listing_shown_to_user(user_id, listing_id)
        db.mark_listing_sent(search_id, listing_id)
        db.log_event(
            "listing_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            listing_id=listing_id,
            telegram_message_id=telegram_message_id,
            payload={
                "source": listing.source,
                "external_id": listing.external_id,
                "url": listing.url,
                "backfill": True,
                "match_quality": result.quality,
                "match_reasons": result.reasons,
            },
        )
        sent += 1

    if not _is_search_active(db, search_id):
        _log_backfill_done(db, user_id, chat_id, search_id, sent=sent, candidates=len(chosen_matches), status="inactive_before_complete")
        return sent
    remaining = max(len(chosen_matches) - sent, 0)
    if remaining > 0:
        await _send_show_more_prompt(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source="backfill", remaining=remaining)
        status = "show_more_prompted"
    else:
        compromise_matches = _collect_more_candidates(db, search, "compromise")
        if compromise_matches:
            await _send_compromise_prompt(
                db,
                bot,
                user_id=user_id,
                chat_id=chat_id,
                search_id=search_id,
                remaining=len(compromise_matches),
            )
            status = "compromise_prompted_after_excellent"
        else:
            await _send_all_options_sent(db, bot, user_id=user_id, chat_id=chat_id, search_id=search_id, source="backfill_complete")
            status = "completed"
    db.mark_search_backfill_completed(search_id)
    _log_backfill_done(db, user_id, chat_id, search_id, sent=sent, candidates=len(chosen_matches), status=status)
    return sent


def _log_backfill_done(
    db: Database,
    user_id: int,
    chat_id: int,
    search_id: int,
    *,
    sent: int,
    candidates: int,
    status: str,
) -> None:
    db.log_event(
        "backfill_done",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload={"sent": sent, "candidates": candidates, "status": status},
    )


def _build_empty_backfill_text(search: Row, db: Database | None = None) -> str:
    relax_example = "убери обязательный балкон" if search["balcony"] else "убери часть пожеланий"
    interpreted = _format_interpreted_search(search)
    interpreted_text = f"Я искал так: {interpreted}.\n\n" if interpreted else ""
    near_miss_text = _build_near_miss_text(db, search) if db is not None else ""
    has_previous_broader_options = _has_previous_broader_backfill_options(search, db)
    opening_text = (
        "✨ Точных новых вариантов сейчас не нашёл.\n\n"
        "Раньше я уже показывал варианты шире запроса: с отличиями по комнатам, бюджету или условиям.\n\n"
        if has_previous_broader_options
        else "✨ Пока не нашёл подходящих вариантов среди свежих объявлений и тех, что недавно были в выдаче площадок.\n\n"
    )
    narrow_text = (
        "По точным параметрам объявления появляются редко, поэтому я могу показывать хорошие варианты чуть шире запроса и отмечать отличия.\n\n"
        if has_previous_broader_options
        else "Сейчас в моей базе нет подходящих вариантов. Продолжу проверять новые объявления по твоим условиям.\n\n"
    )
    return (
        f"{opening_text}"
        f"{interpreted_text}"
        f"{near_miss_text}"
        f"{narrow_text}"
        "Если я неправильно понял город, бюджет, комнаты или метраж, просто перепиши это одним сообщением.\n\n"
        "Можно немного расширить поиск, и я попробую снова.\n\n"
        "Чтобы изменить поиск, просто напиши в чат:\n\n"
        "“увеличь бюджет до 9000”\n"
        "“добавь соседние районы”\n"
        f"“{relax_example}”"
    )


def _has_previous_broader_backfill_options(search: Row, db: Database | None) -> bool:
    if db is None:
        return False
    search_id = int(search["id"])
    for payload in db.list_recent_listing_sent_payloads_for_search(search_id):
        match_quality = payload.get("match_quality")
        match_reasons = payload.get("match_reasons") or []
        if match_quality in {"good", "compromise"} or any(reason != LOW_PRICE_NOTE for reason in match_reasons):
            return True
    return False


def _build_near_miss_text(db: Database, search: Row) -> str:
    same_location_price_rooms_missing_security = []
    same_location_price_wrong_rooms = []
    same_location_rooms = []
    same_location_exact_short_term = []

    for row in db.list_recent_listings(7, limit=BACKFILL_SCAN_LIMIT):
        listing = db.row_to_listing(row)
        if not _same_search_location(search, listing):
            continue
        if search["no_broker"] and listing.is_broker:
            continue
        price_ok = _price_matches(search, listing)
        rooms_ok = _rooms_match(search, listing)
        missing_security = _missing_security_preferences(search, listing)
        if price_ok and rooms_ok and missing_security:
            same_location_price_rooms_missing_security.append((listing, missing_security))
        if price_ok and not rooms_ok:
            same_location_price_wrong_rooms.append(listing)
        if rooms_ok:
            same_location_rooms.append(listing)
        if price_ok and rooms_ok and _looks_like_short_term_text(listing):
            same_location_exact_short_term.append(listing)

    hints: list[str] = []
    if same_location_price_rooms_missing_security:
        missing_values = sorted(
            {
                preference
                for _, missing in same_location_price_rooms_missing_security
                for preference in missing
            }
        )
        if missing_values:
            hints.append(
                "С нужными комнатами и бюджетом есть варианты, но без "
                + ", ".join(_format_missing_preference(value) for value in missing_values)
                + "."
            )

    if same_location_price_wrong_rooms:
        room_values = sorted({float(item.rooms) for item in same_location_price_wrong_rooms if item.rooms is not None})
        if room_values:
            hints.append(
                f"В этом районе и бюджете есть варианты, но по другим комнатам: {', '.join(format_rooms(value) for value in room_values[:4])}."
            )

    over_budget = [item.price for item in same_location_rooms if item.price is not None and search["max_price"] is not None and item.price > search["max_price"]]
    if over_budget:
        hints.append(f"С нужным числом комнат в этом районе ближайшие варианты начинаются от {format_price_value(min(over_budget))}.")

    if same_location_exact_short_term:
        hints.append("Есть похожие варианты, но они выглядят как саблет/краткосрок, поэтому я их не считаю обычной долгосрочной арендой.")

    if not hints:
        return ""
    return "Что я нашёл рядом:\n" + "\n".join(f"• {hint}" for hint in hints[:3]) + "\n\n"


def _same_search_location(search: Row, listing) -> bool:
    search_location = row_location(search)
    listing_location = object_location(listing)
    search_city_options = deserialize_list(search["city_options"] if "city_options" in search.keys() else None)
    if (
        (search_location.neighborhood_id and listing_location.neighborhood_id)
        or (search_location.district_id and listing_location.district_id)
        or (
            search_location.city_id
            and listing_location.city_id
            and not search_location.district_id
            and not search_location.neighborhood_id
            and not search_city_options
        )
    ):
        return is_location_match(search_location, listing_location)

    if search_city_options and listing.city not in search_city_options:
        return False
    if search["city"] and not search_city_options and listing.city != search["city"]:
        return False

    search_neighborhood_options = deserialize_list(search["neighborhood_options"] if "neighborhood_options" in search.keys() else None)
    if search_neighborhood_options:
        return listing.neighborhood in search_neighborhood_options or listing.district in search_neighborhood_options
    search_neighborhood = search["neighborhood"] if "neighborhood" in search.keys() else None
    if search_neighborhood:
        return listing.neighborhood == search_neighborhood or listing.district == search_neighborhood

    search_district_options = deserialize_list(search["district_options"] if "district_options" in search.keys() else None)
    if search_district_options:
        return listing.district in search_district_options or listing.neighborhood in search_district_options
    if search["district"]:
        return listing.district == search["district"] or listing.neighborhood == search["district"]
    return True


def _price_matches(search: Row, listing) -> bool:
    min_price = search["min_price"] if "min_price" in search.keys() else None
    max_price = search["max_price"]
    if min_price is None and max_price is None:
        return True
    if listing.price is None:
        return False
    if min_price is not None and listing.price < min_price:
        return False
    return max_price is None or listing.price <= max_price


def _rooms_match(search: Row, listing) -> bool:
    listing_room_candidates = _listing_room_candidates(listing)
    if not listing_room_candidates:
        return False
    rooms = search["rooms"]
    rooms_min = search["rooms_min"] if "rooms_min" in search.keys() else None
    rooms_max = search["rooms_max"] if "rooms_max" in search.keys() else None
    rooms_options = deserialize_float_list(search["rooms_options"] if "rooms_options" in search.keys() else None)
    if rooms_options:
        return any(math.isclose(candidate, option, rel_tol=0.0, abs_tol=0.01) for candidate in listing_room_candidates for option in rooms_options)
    if rooms_min is not None or rooms_max is not None:
        return any(
            (rooms_min is None or candidate >= float(rooms_min))
            and (rooms_max is None or candidate <= float(rooms_max))
            for candidate in listing_room_candidates
        )
    if rooms is not None:
        return any(math.isclose(candidate, float(rooms), rel_tol=0.0, abs_tol=0.01) for candidate in listing_room_candidates)
    return True


def _missing_security_preferences(search: Row, listing) -> list[str]:
    important_preferences = [
        preference
        for preference in deserialize_list(search["important_preferences"] if "important_preferences" in search.keys() else None)
        if preference != ANY_ROOMS_PREFERENCE
    ]
    return [
        preference
        for preference, feature_group in SECURITY_FEATURE_GROUPS.items()
        if preference in important_preferences and not _listing_has_any_security_feature(listing, feature_group)
    ]


def _format_missing_preference(value: str) -> str:
    forms = {
        "мамад": "мамада",
        "мамак": "мамака",
        "миклат": "миклата",
    }
    return forms.get(value, value)


def _looks_like_short_term_text(listing) -> bool:
    text = f"{listing.title}\n{listing.summary}\n{listing.raw_text}"
    return re.search(r"\bsublet\b|\bсаблет\b|\bкраткоср|посут|сутки|недел", text, re.IGNORECASE) is not None


def _format_interpreted_search(search: Row) -> str:
    parts: list[str] = []
    city_options = deserialize_list(search["city_options"] if "city_options" in search.keys() else None)
    city = " или ".join(city_options) if city_options else search["city"]
    if city:
        parts.append(city)
    location_detail = _format_search_location_detail(search)
    if location_detail:
        parts.append(location_detail)
    min_price = search["min_price"] if "min_price" in search.keys() else None
    if min_price is not None and search["max_price"] is not None:
        parts.append(f"от {format_price_value(min_price)} до {format_price_value(search['max_price'])}")
    elif min_price is not None:
        parts.append(f"от {format_price_value(min_price)}")
    elif search["max_price"] is not None:
        parts.append(f"до {format_price_value(search['max_price'])}")
    rooms = _format_search_rooms(search)
    if rooms:
        parts.append(rooms)
    area_min_sqm = search["area_min_sqm"] if "area_min_sqm" in search.keys() else None
    if area_min_sqm is not None:
        parts.append(f"от {format_sqm(area_min_sqm)}")
    important_preferences = [
        preference
        for preference in deserialize_list(search["important_preferences"] if "important_preferences" in search.keys() else None)
        if preference != ANY_ROOMS_PREFERENCE
    ]
    nice_to_have_preferences = deserialize_list(search["nice_to_have_preferences"] if "nice_to_have_preferences" in search.keys() else None)
    extras = important_preferences + [f"желательно {item}" for item in nice_to_have_preferences]
    free_text_preferences = search["free_text_preferences"] if "free_text_preferences" in search.keys() else None
    if free_text_preferences:
        extras.append(free_text_preferences)
    if extras:
        parts.append(", ".join(extras))
    return ", ".join(parts)


def _format_search_location_detail(search: Row) -> str | None:
    neighborhood_options = deserialize_list(search["neighborhood_options"] if "neighborhood_options" in search.keys() else None)
    if neighborhood_options:
        return "район " + " или ".join(neighborhood_options)
    neighborhood = search["neighborhood"] if "neighborhood" in search.keys() else None
    if neighborhood:
        return f"район {neighborhood}"
    district_options = deserialize_list(search["district_options"] if "district_options" in search.keys() else None)
    if district_options:
        return "район " + " или ".join(district_options)
    district = search["district"] if "district" in search.keys() else None
    if district:
        return f"район {district}"
    return None


def _format_search_rooms(search: Row) -> str | None:
    rooms_options = deserialize_float_list(search["rooms_options"] if "rooms_options" in search.keys() else None)
    rooms_min = search["rooms_min"] if "rooms_min" in search.keys() else None
    rooms_max = search["rooms_max"] if "rooms_max" in search.keys() else None
    rooms = search["rooms"] if "rooms" in search.keys() else None
    if rooms_options:
        return ", ".join(format_rooms(value) for value in rooms_options) + " комнаты"
    if rooms_min is not None and rooms_max is not None:
        return f"{format_rooms(rooms_min)}-{format_rooms(rooms_max)} комнаты"
    if rooms_min is not None:
        return f"от {format_rooms(rooms_min)} комнат"
    if rooms_max is not None:
        return f"до {format_rooms(rooms_max)} комнат"
    if rooms is not None:
        return f"{format_rooms(rooms)} комнаты"
    return None


def _collect_backfill_matches(
    db: Database,
    search: Row,
    max_age_days: int,
    *,
    include_previously_shown: bool = True,
    limit: int | None = None,
    quality_filter: str | None = None,
    existence_only: bool = False,
    older_live_only: bool = False,
) -> list[tuple[int, Row, object]]:
    matches: list[tuple[int, Row, object]] = []
    user_id = int(search["user_id"])
    search_id = int(search["id"])
    rejected_listing_ids = db.list_rejected_listing_ids_for_user(user_id)
    rejected_listing_ids |= db.list_unavailable_delivery_ids_for_user(user_id)
    sent_listing_ids = db.list_sent_listing_ids_for_search(search_id) if not include_previously_shown else set()
    shown_listing_ids = db.list_shown_listing_ids_for_user(user_id) if not include_previously_shown else set()
    shown_listings = (
        [(int(row["id"]), db.row_to_listing(row)) for row in db.list_shown_listing_rows_for_user(user_id)]
        if not include_previously_shown
        else []
    )
    equivalence_index = _build_listing_equivalence_index(shown_listings) if shown_listings else None
    for listing_row in db.list_recent_listings(
        max_age_days, limit=BACKFILL_SCAN_LIMIT, search=search, older_live_only=older_live_only,
    ):
        listing_id = int(listing_row["id"])
        if listing_id in rejected_listing_ids:
            continue
        if listing_id in sent_listing_ids:
            continue
        if listing_id in shown_listing_ids:
            continue

        listing = db.row_to_listing(listing_row)
        if equivalence_index is not None and _listing_equivalent_to_any(listing_id, listing, equivalence_index):
            continue
        result = match_listing_for_delivery(search, listing)
        if not result.is_match:
            continue
        if quality_filter == "excellent" and result.quality != "excellent":
            continue
        if quality_filter == "auto" and not _is_auto_backfill_quality(result.quality):
            continue
        if quality_filter == "compromise" and result.quality != "compromise":
            continue

        matches.append((listing_id, listing_row, result))
        if existence_only:
            return _rank_unique_matches(db, matches, limit=limit)

    matches.sort(
        key=lambda item: (
            not older_live_only or not item[1]["older_backfill_listing"],
            item[2].sort_rank,
            _listing_row_has_photo(item[1]),
            item[1]["first_seen_at"],
            item[0],
        ),
        reverse=True,
    )
    return _rank_unique_matches(db, matches, limit=limit)


def _rank_unique_matches(db: Database, matches, *, limit=None):
    chosen = []
    chosen_listings = []
    for match in matches:
        listing = db.row_to_listing(match[1])
        if any(_listings_look_equivalent(listing, previous) for previous in chosen_listings):
            continue
        chosen.append(match)
        chosen_listings.append(listing)
        if limit is not None and len(chosen) >= limit:
            break
    return chosen


def _collect_more_candidates(db: Database, search: Row, source: str, *, limit: int | None = None, existence_only: bool = False) -> list[tuple[int, Row, object]]:
    if source in {"backfill", "compromise"}:
        return _collect_backfill_matches(
            db, search, BACKFILL_FRESH_DAYS, include_previously_shown=False, limit=limit,
            quality_filter="auto" if source == "backfill" else "compromise",
            existence_only=existence_only, older_live_only=True,
        )
    return _collect_delivery_matches_for_search(db, search, limit=limit, existence_only=existence_only)


def _is_auto_backfill_quality(quality: str) -> bool:
    return quality in {"excellent", "good"}


def _collect_delivery_matches_for_search(
    db: Database,
    search: Row,
    max_age_hours: int = 24,
    *,
    limit: int | None = None,
    existence_only: bool = False,
) -> list[tuple[int, Row, object]]:
    matches: list[tuple[int, Row, object]] = []
    user_id = int(search["user_id"])
    search_id = int(search["id"])
    rejected_listing_ids = db.list_rejected_listing_ids_for_user(user_id)
    rejected_listing_ids |= db.list_unavailable_delivery_ids_for_user(user_id)
    sent_listing_ids = db.list_sent_listing_ids_for_search(search_id)
    shown_listing_ids = db.list_shown_listing_ids_for_user(user_id)
    shown_listings = [(int(row["id"]), db.row_to_listing(row)) for row in db.list_shown_listing_rows_for_user(user_id)]
    equivalence_index = _build_listing_equivalence_index(shown_listings)
    for listing_row in db.list_recent_delivery_listings(max_age_hours):
        listing_id = int(listing_row["id"])
        if listing_id in sent_listing_ids or listing_id in shown_listing_ids or listing_id in rejected_listing_ids:
            continue
        listing = db.row_to_listing(listing_row)
        if _listing_equivalent_to_any(listing_id, listing, equivalence_index):
            continue
        result = match_listing_for_delivery(search, listing)
        if not result.is_match:
            continue
        matches.append((listing_id, listing_row, result))
        if existence_only:
            return _rank_unique_matches(db, matches, limit=limit)

    matches.sort(
        key=lambda item: (
            item[2].sort_rank,
            _listing_row_has_photo(item[1]),
            item[1]["first_seen_at"],
            item[0],
        ),
        reverse=True,
    )
    return _rank_unique_matches(db, matches, limit=limit)


async def _send_match_batch(
    db: Database,
    bot: Bot,
    *,
    user_id: int,
    chat_id: int,
    search_id: int,
    matches: list[tuple[int, Row, object]],
    source: str,
    show_more: bool = False,
) -> int:
    sent = 0
    search = db.get_search_row(search_id)
    for batch_index, (listing_id, listing_row, result) in enumerate(matches, start=1):
        listing = db.row_to_listing(listing_row)
        delivered, telegram_message_id = await _send_listing_once(db, bot, chat_id, listing, listing_id, result, search=search)
        if not delivered:
            continue
        db.mark_listing_shown_to_user(user_id, listing_id)
        db.mark_listing_sent(search_id, listing_id)
        db.log_event(
            "listing_sent",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            listing_id=listing_id,
            telegram_message_id=telegram_message_id,
            payload={
                "source": listing.source,
                "external_id": listing.external_id,
                "url": listing.url,
                "show_more": show_more,
                "show_more_source": source,
                "batch_index": batch_index,
                "match_quality": result.quality,
                "match_reasons": result.reasons,
            },
        )
        sent += 1
    return sent


def _listing_row_has_photo(listing_row: Row) -> bool:
    photo_url = listing_row["photo_url"] if "photo_url" in listing_row.keys() else None
    if photo_url and not _is_card_screenshot(photo_url):
        return True
    photo_urls = deserialize_list(listing_row["photo_urls"] if "photo_urls" in listing_row.keys() else None)
    return any(url and not _is_card_screenshot(url) for url in photo_urls)


async def _send_listing(bot: Bot, chat_id: int, listing, listing_id: int, match_result=None, *, search=None) -> int | None:
    if getattr(listing, "source", None) == "Komo" and len(getattr(listing, "photo_urls", []) or []) < 2:
        await asyncio.to_thread(enrich_listing_photos_from_detail, listing)
    photo_payload = await asyncio.to_thread(build_listing_photo_payload, listing)
    match_title = getattr(match_result, "title", None)
    match_reasons = getattr(match_result, "reasons", None)
    if photo_payload:
        message = await _send_telegram_photo_or_message(
            bot=bot,
            chat_id=chat_id,
            photo=photo_payload,
            caption=format_listing_caption(listing, match_title, match_reasons, search=search),
            message_text=format_listing_message(listing, match_title, match_reasons, search=search),
            reply_markup=build_listing_keyboard(listing, listing_id),
        )
        return getattr(message, "message_id", None)

    message = await bot.send_message(
        chat_id=chat_id,
        text=format_listing_message(listing, match_title, match_reasons, search=search),
        reply_markup=build_listing_keyboard(listing, listing_id),
        disable_web_page_preview=True,
        read_timeout=30, write_timeout=30, connect_timeout=10, pool_timeout=10,
    )
    return getattr(message, "message_id", None)


async def _send_listing_once(db, bot, chat_id, listing, listing_id, match_result=None, *, search, scheduled=False):
    user_id = int(search["user_id"])
    user = db.get_user_row(user_id)
    current_search = db.get_search_row(int(search["id"]))
    if not user or user["telegram_blocked_at"] or not user["notifications_enabled"] or not current_search or not current_search["is_active"]:
        return False, None
    # A user can refine their search while a background batch is still running.
    # Leave the old batch unsent; the next pass will rank against current filters.
    tracked_fields = (
        "raw_query", "important_preferences", "city", "city_options", "district", "neighborhood",
        "min_price", "max_price", "rooms", "rooms_min", "rooms_max", "rooms_options",
    )
    if any(current_search[key] != search[key] for key in tracked_fields):
        db.log_event("listing_delivery_stale_search_skipped", user_id=user_id,
                     search_id=int(search["id"]), listing_id=listing_id)
        return False, None
    # Do not announce a first batch for a card already delivered or quarantined.
    with db._connect() as conn:
        attempt = conn.execute(
            "SELECT state, retry_at FROM delivery_attempts WHERE user_id=? AND listing_id=?",
            (user_id, listing_id),
        ).fetchone()
    if attempt and attempt["state"] not in {"pending", "retryable"}:
        return False, None
    if not await _maybe_send_trial_intro_before_listing(
        db, bot, user_id=user_id, chat_id=chat_id, search_id=int(search["id"]),
    ):
        return False, None
    # The user may pause or refine the search while the preface is in flight.
    current_search = db.get_search_row(int(search["id"]))
    user = db.get_user_row(user_id)
    if (not current_search or not current_search["is_active"] or not user
            or user["telegram_blocked_at"] or not user["notifications_enabled"]
            or any(current_search[key] != search[key] for key in tracked_fields)):
        return False, None
    delivered, telegram_message_id = await send_once(
        db, user_id=user_id, search_id=int(search["id"]), listing_id=listing_id,
        send=lambda: _send_listing(bot, chat_id, listing, listing_id, match_result, search=search),
        scheduled=scheduled,
    )
    if delivered:
        await _maybe_start_trial_after_listing_sent(
            db, bot, user_id=user_id, chat_id=chat_id, search_id=int(search["id"]),
        )
    return delivered, telegram_message_id
