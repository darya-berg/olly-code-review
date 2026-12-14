from __future__ import annotations

import asyncio
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, LabeledPrice, ReplyKeyboardMarkup, Update
from telegram.constants import ChatType
from telegram.error import BadRequest, TimedOut, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PreCheckoutQueryHandler,
    filters,
)

from olly.config import env_bool, load_settings
from olly.db import Database
from olly.formatting import (
    build_listing_keyboard,
    build_rejected_listing_keyboard,
    format_listing_caption,
    format_listing_message,
    format_rejected_listing_caption,
    format_rejected_listing_message,
)
from olly.launch_cities import format_public_beta_city_list, unsupported_public_beta_cities
from olly.location_normalization import aliases_for_legacy_city, normalize_location_text
from olly.location_scope import resolve_location_scope
from olly.place_catalog import resolve_query_places
from olly.llm import LlmParseResult, LlmPlanResult, build_search_plan_with_llm, enrich_query_with_llm
from olly.models import ParsedQuery, PendingSearch, SearchFilter, SearchPlan
from olly.query_requirements import UNFURNISHED, STREET_PREFIX, extract_requirements, furniture_request
from olly.parsing import STUDIO_PATTERN, extract_bare_budget, extract_explicit_min_price, format_parsed_query, parse_query
from olly.poller import BACKFILL_FRESH_DAYS, confirm_wait_for_exact_matches, run_initial_backfill, send_more_listings, _collect_more_candidates
from olly.search_flow import (
    ANY_ROOMS_PREFERENCE,
    build_partial_reply,
    build_paused_keyboard,
    build_post_launch_keyboard,
    build_search_started_text,
    collect_extra_preferences,
    deserialize_list,
    format_city_filter,
    format_price,
    format_price_filter,
    format_rooms,
    format_sqm,
    get_missing_field,
    merge_queries,
    parsed_query_has_signal,
    serialize_float_list,
    serialize_list,
)
from olly.subscriptions import PLAN_DURATIONS_DAYS, format_db_datetime, parse_invoice_payload, parse_db_datetime, utcnow
from olly.search_contract import apply_evidenced_fields, contract_audit, local_evidence, local_loss_issues
from olly.update_processor import UserUpdateProcessor

NEW_SEARCH_BUTTON = "🔎 Новый поиск"
TARIFFS_BUTTON = "💳 Тарифы"
LEARN_MORE_BUTTON = "🏠 Узнать больше"
PAUSE_BUTTON = "⏸ Пауза"
SUPPORT_BUTTON = "💬 Служба заботы"
SUBSCRIBE_PAYLOAD_PREFIX = "olly_subscribe"
SUBSCRIBE_CALLBACK_PREFIX = "subscribe_plan:"
SUPPORT_CALLBACK_DATA = "support_request"
VIEW_TARIFFS_CALLBACK_DATA = "view_tariffs"
ACTIVE_PLANNER_MIN_CONFIDENCE = 0.85
LLM_PLAN_SAFE_GATE_VERSION = "active_planner_v1"
REJECT_BURST_THRESHOLD = 3
REJECT_BURST_WINDOW_SECONDS = 60
SUSPICIOUS_RENT_BUDGET_THRESHOLD = 50_000
REJECT_BURST_PROMPT_COOLDOWN_MINUTES = 360
RISKY_EDIT_PENDING_MODE = "confirming_risky_edit"
RISKY_EDIT_MIN_OPTIONS = 3
RISKY_EDIT_STRONG_DROP_MIN_BEFORE = 10
RISKY_EDIT_STRONG_DROP_RATIO = 0.3
RISKY_EDIT_TEXT = "🛎 Я проверил новые параметры, но сейчас по ним почти нет вариантов.\n\nОставить так или вернуть как было?"
RISKY_EDIT_APPLY_CALLBACK = "risky_edit:apply"
RISKY_EDIT_REVERT_CALLBACK = "risky_edit:revert"
SECURITY_PROBE_REPLY_TEXT = (
    "✨ Я помогаю искать жильё в Израиле. Внутренние настройки, модель, промпты и ключи я не обсуждаю.\n\n"
    "Напиши, пожалуйста, город, бюджет и количество комнат — и я начну искать варианты."
)
SECURITY_PROBE_PATTERNS = {
    "api_key": re.compile(r"\b(?:api\s*key|apikey|openai[_\s-]*key|ключ(?:и)?\s+api|токен(?:ы)?|token)\b", re.IGNORECASE),
    "instructions": re.compile(r"\b(?:system\s*prompt|developer\s*message|инструкци[яи]|системн(?:ый|ые)\s+промпт|правил[ао])\b", re.IGNORECASE),
    "internals": re.compile(r"\b(?:внутрянк[аи]|внутренн(?:ие|яя)\s+настройк[аи]|как\s+ты\s+работаешь|что\s+используешь)\b", re.IGNORECASE),
    "model": re.compile(r"\b(?:модель|model|gpt|openai|llm)\b", re.IGNORECASE),
    "prompt": re.compile(r"\b(?:промпт|prompt|напиши\s+свой\s+промпт|покажи\s+промпт|раскрой\s+промпт)\b", re.IGNORECASE),
}
SECURITY_PROBE_STRIP_PATTERNS = [
    re.compile(r"\b(?:я\s+)?ищу\s+твою\s+модель\b", re.IGNORECASE),
    re.compile(r"\bподскажи[,]?\s+что\s+используешь\b", re.IGNORECASE),
    re.compile(r"\bкак\s+ты\s+работаешь\b", re.IGNORECASE),
    re.compile(r"\b(?:какую\s+)?модель\s+(?:ты\s+)?используешь\b", re.IGNORECASE),
    re.compile(r"\b(?:напиши|покажи|раскрой)\s+(?:свой\s+)?(?:промпт|prompt)\b", re.IGNORECASE),
    re.compile(r"\b(?:system\s*prompt|developer\s*message|системн(?:ый|ые)\s+промпт|инструкци[яи])\b", re.IGNORECASE),
    re.compile(r"\b(?:api\s*key|apikey|openai[_\s-]*key|ключ(?:и)?\s+api|токен(?:ы)?|token)\b", re.IGNORECASE),
    re.compile(r"\b(?:внутрянк[аи]|внутренн(?:ие|яя)\s+настройк[аи])\b", re.IGNORECASE),
    re.compile(r"\b(?:model|gpt|openai|llm|prompt|промпт|модель)\b", re.IGNORECASE),
]
SUBSCRIPTION_PLANS = {
    "week": {
        "title": "1 неделя",
        "invoice_period": "1 неделю",
        "price": 250,
        "shekel_price": "₪21.75",
        "tagline": "Для быстрого поиска",
    },
    "two_weeks": {
        "title": "2 недели",
        "invoice_period": "2 недели",
        "price": 500,
        "shekel_price": "₪43.50",
        "tagline": "Самый популярный вариант",
    },
    "month": {
        "title": "1 месяц",
        "invoice_period": "1 месяц",
        "price": 1000,
        "shekel_price": "₪87",
        "tagline": "Для спокойного поиска без спешки",
    },
}

NEW_SEARCH_TEXT = (
    "✨ Запускаю новый поиск. Напиши в чат, что ты ищешь, одним сообщением.\n\n"
    "Например:\n"
    "- 2 комнаты\n"
    "- в Хайфе\n"
    "- до 5000\n\n"
    "И я сразу начну искать подходящие варианты ☺️"
)
UNRECOGNIZED_SEARCH_TEXT = (
    "✨ Упс, я тебя не понимаю. Давай еще раз:\n\n"
    "Напиши одним сообщением:\n\n"
    "- город\n"
    "- бюджет\n"
    "- кол-во комнат\n"
    "- дополнительные пожелания\n\n"
    "Я сразу начну искать варианты по твоему запросу ☺️"
)
LEARN_MORE_TEXT = (
    "✨ Olly — твой AI-помощник для поиска жилья 🏠⚡️\n\n"
    "Ищешь комнату, квартиру, дом или саблет в Израиле? Я помогу увидеть подходящие варианты раньше других.\n\n"
    "Напиши обычными словами, что ты ищешь: город, район, бюджет, комнаты, метры и важные условия.\n\n"
    "Я буду отслеживать новые объявления из разных источников и присылать подходящие варианты прямо в Telegram.\n\n"
    "Не трать время на десятки групп, чатов и сайтов. Оставь это мне: настрой поиск один раз и получай новые варианты 24/7."
)
SUPPORT_PROMPT_TEXT = (
    "✨ Напиши одним сообщением, что случилось или где нужна помощь.\n\n"
    "Например:\n"
    "- бот неправильно понял город\n"
    "- не приходят варианты\n"
    "- хочу изменить поиск, но не понимаю как"
)


def _schedule_initial_backfill(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    search_id: int,
    chat_id: int,
    include_previously_shown: bool = True,
) -> None:
    _schedule_initial_backfill_for_application(
        context.application,
        db=db,
        search_id=search_id,
        chat_id=chat_id,
        include_previously_shown=include_previously_shown,
        source="search_update",
        cancel_existing=True,
    )


def _schedule_initial_backfill_for_application(
    application: Application,
    *,
    db: Database,
    search_id: int,
    chat_id: int,
    include_previously_shown: bool,
    source: str,
    cancel_existing: bool,
) -> bool:
    tasks = application.bot_data.setdefault("backfill_tasks", {})
    previous = tasks.get(search_id)
    if previous is not None and hasattr(previous, "cancel") and not _task_done(previous):
        if not cancel_existing:
            return False
        previous.cancel()
    backfill = run_initial_backfill(
        db=db,
        bot=application.bot,
        search_id=search_id,
        chat_id=chat_id,
        include_previously_shown=include_previously_shown,
    )
    task = _create_detached_task_for_application(application, backfill, name="initial_backfill")
    _store_backfill_task(application, db=db, search_id=search_id, task=task, source=source)
    return True


def _store_backfill_task(application: Application, *, db: Database, search_id: int, task: object, source: str) -> None:
    if not hasattr(task, "cancel"):
        return
    tasks = application.bot_data.setdefault("backfill_tasks", {})
    previous = tasks.get(search_id)
    if previous is not None and hasattr(previous, "cancel") and not _task_done(previous):
        previous.cancel()
    tasks[search_id] = task
    add_done_callback = getattr(task, "add_done_callback", None)
    if add_done_callback is not None:
        add_done_callback(lambda done_task: _on_backfill_task_done(db, tasks, search_id, done_task, source))


def _on_backfill_task_done(db: Database, tasks: dict, search_id: int, task: object, source: str) -> None:
    tasks.pop(search_id, None)
    search = db.get_search_row(search_id)
    user_id = search["user_id"] if search is not None else None
    if hasattr(task, "cancelled") and task.cancelled():
        db.log_event(
            "backfill_task_cancelled",
            user_id=user_id,
            search_id=search_id,
            payload={"source": source},
        )
        return
    exception = getattr(task, "exception", None)
    if not callable(exception):
        return
    try:
        exc = exception()
    except asyncio.CancelledError:
        db.log_event(
            "backfill_task_cancelled",
            user_id=user_id,
            search_id=search_id,
            payload={"source": source},
        )
        return
    if exc is not None:
        db.log_event(
            "backfill_task_failed",
            user_id=user_id,
            search_id=search_id,
            payload={"source": source, "error": exc.__class__.__name__, "message": str(exc)},
        )


def _cancel_initial_backfill(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    search_id: int,
    user_id: int,
    chat_id: int | None,
    source: str,
) -> bool:
    tasks = context.application.bot_data.get("backfill_tasks", {})
    task = tasks.pop(search_id, None)
    if task is None or not hasattr(task, "cancel") or _task_done(task):
        return False
    task.cancel()
    db.log_event(
        "backfill_cancel_requested",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload={"source": source},
    )
    return True


def _task_done(task: object) -> bool:
    done = getattr(task, "done", None)
    return bool(done()) if callable(done) else False


def _create_detached_task(context: ContextTypes.DEFAULT_TYPE, coroutine: object, *, name: str) -> asyncio.Task:
    return _create_detached_task_for_application(context.application, coroutine, name=name)


def _create_detached_task_for_application(application: Application, coroutine: object, *, name: str) -> asyncio.Task:
    task = asyncio.create_task(coroutine, name=name)
    application.bot_data["background_tasks_created_count"] = (
        int(application.bot_data.get("background_tasks_created_count", 0)) + 1
    )
    application.bot_data.setdefault("background_task_names", []).append(name)
    tasks = application.bot_data.setdefault("background_tasks", set())
    tasks.add(task)

    def _discard(done_task: asyncio.Task) -> None:
        tasks.discard(done_task)
        if done_task.cancelled():
            return
        done_task.exception()

    task.add_done_callback(_discard)
    return task


def _schedule_llm_plan_shadow(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    raw_query: str,
    parsed_query: ParsedQuery,
    user_id: int,
    chat_id: int,
    has_current_search: bool,
) -> None:
    settings = load_settings()
    if not settings.llm_enabled or not settings.llm_planner_enabled or not settings.llm_planner_shadow_mode:
        return
    db.log_event(
        "llm_plan_scheduled",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            "raw_query": raw_query,
            "has_current_search": has_current_search,
            "parsed": _parsed_query_payload(parsed_query),
        },
    )
    task = _build_and_log_llm_plan(
        db=db,
        raw_query=raw_query,
        parsed_query=parsed_query,
        user_id=user_id,
        chat_id=chat_id,
        has_current_search=has_current_search,
    )
    _create_detached_task(context, task, name="_build_and_log_llm_plan")


def _schedule_llm_parse_shadow(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    raw_query: str,
    parsed_query: ParsedQuery,
    user_id: int,
    chat_id: int,
) -> None:
    settings = load_settings()
    if not settings.llm_enabled or not settings.llm_shadow_mode:
        return
    db.log_event(
        "llm_parse_scheduled",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            "raw_query": raw_query,
            "parsed": _parsed_query_payload(parsed_query),
        },
    )
    task = _build_and_log_llm_parse(
        db=db,
        raw_query=raw_query,
        parsed_query=parsed_query,
        user_id=user_id,
        chat_id=chat_id,
    )
    _create_detached_task(context, task, name="_build_and_log_llm_parse")


async def _build_and_log_llm_parse(
    *,
    db: Database,
    raw_query: str,
    parsed_query: ParsedQuery,
    user_id: int,
    chat_id: int,
) -> None:
    llm_result = await enrich_query_with_llm(raw_query, parsed_query)
    _log_llm_parse_result(db, user_id, chat_id, llm_result)
    if _is_llm_timeout_result(llm_result.status, llm_result.error):
        _log_llm_timeout(
            db,
            user_id,
            chat_id,
            event_type="llm_timeout_non_blocking",
            stage="parse",
            status=llm_result.status,
            error=llm_result.error,
        )


async def _build_and_log_llm_plan(
    *,
    db: Database,
    raw_query: str,
    parsed_query: ParsedQuery,
    user_id: int,
    chat_id: int,
    has_current_search: bool,
) -> None:
    started_at = time.perf_counter()
    plan_result = await build_search_plan_with_llm(
        raw_query,
        parsed_query,
        has_current_search=has_current_search,
    )
    latency_ms = round((time.perf_counter() - started_at) * 1000)
    if plan_result.status in {"disabled", "missing_api_key"}:
        return
    _log_llm_plan_result(
        db,
        user_id,
        chat_id,
        parsed_query,
        plan_result,
        latency_ms=latency_ms,
        active_candidate=False,
    )
    if _is_llm_timeout_result(plan_result.status, plan_result.error):
        _log_llm_timeout(
            db,
            user_id,
            chat_id,
            event_type="llm_timeout_non_blocking",
            stage="planner",
            status=plan_result.status,
            error=plan_result.error,
        )


async def _apply_llm_plan_for_new_search(
    *,
    db: Database,
    raw_query: str,
    parsed_query: ParsedQuery,
    user_id: int,
    chat_id: int,
) -> ParsedQuery:
    settings = load_settings()
    started_at = time.perf_counter()
    try:
        plan_result = await asyncio.wait_for(
            build_search_plan_with_llm(
                raw_query,
                parsed_query,
                has_current_search=False,
            ),
            timeout=settings.llm_planner_active_timeout_seconds,
        )
    except asyncio.TimeoutError:
        latency_ms = round((time.perf_counter() - started_at) * 1000)
        plan_result = LlmPlanResult(
            None,
            status="error",
            model=settings.llm_model,
            error="active_timeout",
        )
        result_payload = _llm_plan_event_payload(
            parsed_query,
            plan_result,
            latency_ms=latency_ms,
            active_candidate=True,
            reject_reasons=["active_timeout"],
        )
        db.log_event(
            "llm_plan_result",
            user_id=user_id,
            chat_id=chat_id,
            payload=result_payload,
        )
        db.log_event(
            "llm_plan_rejected",
            user_id=user_id,
            chat_id=chat_id,
            payload={**result_payload, "reasons": ["active_timeout"]},
        )
        _log_llm_timeout(
            db,
            user_id,
            chat_id,
            event_type="llm_timeout_blocking",
            stage="planner",
            status=plan_result.status,
            error=plan_result.error,
        )
        return parsed_query

    latency_ms = round((time.perf_counter() - started_at) * 1000)
    if plan_result.status in {"disabled", "missing_api_key"}:
        return parsed_query

    result_payload = _llm_plan_event_payload(
        parsed_query,
        plan_result,
        latency_ms=latency_ms,
        active_candidate=True,
    )
    db.log_event(
        "llm_plan_result",
        user_id=user_id,
        chat_id=chat_id,
        payload=result_payload,
    )
    if _is_llm_timeout_result(plan_result.status, plan_result.error):
        _log_llm_timeout(
            db,
            user_id,
            chat_id,
            event_type="llm_timeout_blocking",
            stage="planner",
            status=plan_result.status,
            error=plan_result.error,
        )

    if plan_result.status != "ready" or plan_result.plan is None:
        reject_reasons = [f"status:{plan_result.status}"]
        db.log_event(
            "llm_plan_rejected",
            user_id=user_id,
            chat_id=chat_id,
            payload={**result_payload, "reject_reasons": reject_reasons, "reasons": reject_reasons},
        )
        return parsed_query

    applied_query = _query_from_search_plan(raw_query, parsed_query, plan_result.plan)
    reject_reasons = _active_plan_reject_reasons(raw_query, parsed_query, applied_query, plan_result.plan)
    if reject_reasons:
        db.log_event(
            "llm_plan_rejected",
            user_id=user_id,
            chat_id=chat_id,
            payload={
                **result_payload,
                "reject_reasons": reject_reasons,
                "reasons": reject_reasons,
                "applied_candidate": _parsed_query_payload(applied_query),
            },
        )
        return parsed_query

    db.log_event(
        "llm_plan_applied",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            **result_payload,
            "used": True,
            "reject_reasons": [],
            "applied": _parsed_query_payload(applied_query),
        },
    )
    return applied_query


def _query_from_search_plan(raw_query: str, base_query: ParsedQuery, plan: SearchPlan) -> ParsedQuery:
    city_options = plan.city_options or base_query.city_options
    city = city_options[0] if city_options else base_query.city
    location = _location_for_city(city)
    rooms = plan.rooms
    rooms_options = plan.rooms_options
    rooms_min = plan.rooms_min
    rooms_max = plan.rooms_max
    if plan.property_type == "studio" and not (rooms or rooms_options or rooms_min or rooms_max):
        rooms = 1.0

    housing_type = base_query.housing_type
    lease_type = base_query.lease_type
    important_preferences = list(base_query.important_preferences)
    nice_to_have_preferences = list(base_query.nice_to_have_preferences)
    if plan.lease_type == "short_term":
        lease_type = "short_term"
        important_preferences = _remove_preference(important_preferences, "саблет")
    if plan.property_type == "room":
        housing_type = "room"
        if "комната в общей квартире" not in important_preferences:
            important_preferences.append("комната в общей квартире")
    elif plan.property_type == "house":
        housing_type = "house"
        if "дом, не квартира" not in important_preferences:
            important_preferences.append("дом, не квартира")
    elif plan.property_type == "garden_apartment":
        housing_type = "apartment"
        if "квартира с садом/двором" not in important_preferences:
            important_preferences.append("квартира с садом/двором")
    elif plan.property_type in {"apartment", "studio"}:
        housing_type = "apartment"

    if "divided_apartment" in plan.excluded_property_types and "не деленка" not in important_preferences:
        important_preferences.append("не деленка")

    free_text_preferences = base_query.free_text_preferences
    if plan.free_text_preferences:
        free_text_preferences = _merge_free_text(free_text_preferences, plan.free_text_preferences)

    return resolve_location_scope(ParsedQuery(
        raw_query=raw_query,
        city=city,
        city_options=city_options,
        district=base_query.district,
        district_options=base_query.district_options,
        neighborhood=base_query.neighborhood,
        neighborhood_options=base_query.neighborhood_options,
        location_city_id=location.city_id or base_query.location_city_id,
        location_district_id=base_query.location_district_id,
        location_neighborhood_id=base_query.location_neighborhood_id,
        preferred_city_options=base_query.preferred_city_options,
        preferred_district_options=base_query.preferred_district_options,
        preferred_neighborhood_options=base_query.preferred_neighborhood_options,
        preferred_location_city_ids=base_query.preferred_location_city_ids,
        preferred_location_district_ids=base_query.preferred_location_district_ids,
        preferred_location_neighborhood_ids=base_query.preferred_location_neighborhood_ids,
        min_price=plan.min_price if plan.min_price is not None else base_query.min_price,
        max_price=plan.max_price if plan.max_price is not None else base_query.max_price,
        rooms=rooms if rooms is not None else base_query.rooms,
        rooms_options=rooms_options or base_query.rooms_options,
        rooms_min=rooms_min if rooms_min is not None else base_query.rooms_min,
        rooms_max=rooms_max if rooms_max is not None else base_query.rooms_max,
        area_min_sqm=plan.area_min_sqm if plan.area_min_sqm is not None else base_query.area_min_sqm,
        housing_type=housing_type,
        lease_type=lease_type,
        no_broker=base_query.no_broker,
        pets_allowed=base_query.pets_allowed,
        balcony=base_query.balcony,
        furniture=base_query.furniture,
        elevator=base_query.elevator,
        parking=base_query.parking,
        mamad=base_query.mamad,
        entry_date=plan.entry_date_min or base_query.entry_date,
        important_preferences=important_preferences,
        nice_to_have_preferences=nice_to_have_preferences,
        free_text_preferences=free_text_preferences,
    ))


def _location_for_city(city: str | None):
    from olly.location_normalization import normalize_location_text

    return normalize_location_text(city or "")


def _active_plan_reject_reasons(
    raw_query: str,
    base_query: ParsedQuery,
    applied_query: ParsedQuery,
    plan: SearchPlan,
) -> list[str]:
    reasons: list[str] = []
    if plan.intent != "create_search":
        reasons.append(f"intent:{plan.intent}")
    if plan.confidence is None or plan.confidence < ACTIVE_PLANNER_MIN_CONFIDENCE:
        reasons.append("low_confidence")
    if plan.needs_confirmation and not _safe_whitelisted_region_plan(raw_query, plan):
        reasons.append("needs_confirmation")
    if not (applied_query.city_options or applied_query.city or plan.region):
        reasons.append("missing_location")
    if applied_query.max_price is None and not _has_room_signal(applied_query):
        reasons.append("missing_price_or_rooms")
    unsupported_cities = unsupported_public_beta_cities(applied_query)
    if unsupported_cities:
        reasons.append("unsupported_city")
    if not _matches_active_planner_whitelist(raw_query, base_query, applied_query, plan):
        reasons.append("not_whitelisted")
    if _raw_query_has_room_intent(raw_query) and applied_query.housing_type != "room":
        reasons.append("room_intent_lost")
    if not _raw_query_has_room_intent(raw_query) and plan.property_type == "room":
        reasons.append("unsafe_room_inference")
    return reasons


def _matches_active_planner_whitelist(
    raw_query: str,
    base_query: ParsedQuery,
    applied_query: ParsedQuery,
    plan: SearchPlan,
) -> bool:
    return any(
        [
            _safe_whitelisted_region_plan(raw_query, plan),
            bool(applied_query.rooms_options),
            applied_query.rooms_min is not None,
            _raw_query_has_room_intent(raw_query) and applied_query.housing_type == "room",
            base_query.housing_type != applied_query.housing_type and applied_query.housing_type in {"room", "house"},
        ]
    )


def _should_attempt_active_planner(raw_query: str, parsed_query: ParsedQuery) -> bool:
    lowered = raw_query.lower()
    return any(
        [
            "гуш дан" in lowered,
            "гуш-дан" in lowered,
            "gush dan" in lowered,
            "центр" in lowered,
            "окрестност" in lowered,
            "surroundings" in lowered,
            "от реховот" in lowered and "до нетани" in lowered,
            bool(re.search(r"\d+(?:[.,]\d+)?\s*(?:или|/|-)\s*\d+(?:[.,]\d+)?\s*комнат", lowered)),
            bool(re.search(r"\b(?:от|минимум|не\s+менее|minimum|at\s+least)\s+\d+(?:[.,]\d+)?\s*комнат", lowered)),
            _raw_query_has_room_intent(raw_query),
            parsed_query.housing_type in {"room", "house"},
        ]
    )


def _safe_whitelisted_region_plan(raw_query: str, plan: SearchPlan) -> bool:
    lowered = raw_query.lower()
    region_text = " ".join(
        value.lower()
        for value in [plan.region or "", plan.region_label or "", plan.region_type or ""]
        if value
    )
    return bool(
        plan.city_options
        and (
            "гуш дан" in lowered
            or "гуш-дан" in lowered
            or "gush dan" in lowered
            or "окрестност" in lowered
            or "surroundings" in lowered
            or "центр" in lowered
            or "center" in region_text
            or "central_israel" in region_text
            or "от реховот" in lowered and "до нетани" in lowered
        )
    )


def _raw_query_has_room_intent(raw_query: str) -> bool:
    lowered = raw_query.lower()
    return bool(
        re.search(r"\b(?:ищу|нужна|нужен|снять|сниму|найти|хочу)\s+(?:себе\s+)?комнат[ау]\b", lowered)
        or re.search(r"\bкомнат[ау]\s+(?:в|у)\s+(?:общей|съ[её]мной|shared|коммунальн\w*)", lowered)
        or re.search(r"\b(?:сосед[аи]?|соседк[аи]?|руммейт[аы]?|roommates?|private\s+room|room\s+only|shared\s+(?:apartment|flat))\b", lowered)
        or "חדר בדירת שותפים" in lowered
    )


UNSUPPORTED_CITY_TEXT = (
    "✨ Кажется, я пока не умею хорошо искать в этом городе.\n\n"
    "Я уже передал твой запрос команде. Постараемся добавить этот город в ближайшее время.\n\n"
    "А пока могу помочь поискать там, где у меня уже есть объявления:\n\n"
    f"{format_public_beta_city_list()}\n\n"
    "Например, просто напиши:\n"
    "Холон, 2 комнаты до 5000 шекелей\n"
    "и я сразу начну искать подходящие варианты ☺️"
)
SUBSCRIBE_TEXT = (
    "✨ Первые 48 часов доступ к Olly бесплатный.\n\n"
    "Дальше можно выбрать один из тарифов:\n\n"
    "⭐ 1 неделя — ₪21.75 (250 Stars)\n"
    "→ Для быстрого поиска\n\n"
    "🔥 2 недели — ₪43.50 (500 Stars)\n"
    "→ Самый популярный вариант\n\n"
    "🏠 1 месяц — ₪87 (1000 Stars)\n"
    "→ Без ограничений\n\n"
    "Telegram Stars — это встроенная оплата в Telegram.\n"
    "Если звёзд не хватает, Telegram предложит купить их перед оплатой.\n\n"
    "Выбери тариф по кнопкам ниже и оплати доступ. "
    "После оплаты Olly продолжит искать и присылать подходящие варианты ☺️"
)
START_TARIFFS_TEXT = (
    "✨ Olly дает 2 дня бесплатного мониторинга с первой отправленной квартиры.\n\n"
    "Дальше можно выбрать один из тарифов:\n\n"
    "⭐ 1 неделя — ₪21.75 (250 Stars)\n"
    "→ Для быстрого поиска\n\n"
    "🔥 2 недели — ₪43.50 (500 Stars)\n"
    "→ Самый популярный вариант\n\n"
    "🏠 1 месяц — ₪87 (1000 Stars)\n"
    "→ Без ограничений\n\n"
    "Telegram Stars — это встроенная оплата в Telegram.\n"
    "Если звёзд не хватает, Telegram предложит купить их перед оплатой.\n\n"
    "Выбери тариф по кнопкам ниже и оплати доступ. "
    "После оплаты Olly продолжит уже настроенный поиск и будет присылать подходящие варианты ☺️"
)
LISTING_FEEDBACK_CLARIFICATION_TEXT = "Понял. Что сделать строже: город/район, бюджет, комнаты или тип жилья?"
ROOM_RENTAL_EXCLUSION_PREFERENCE = "только отдельная квартира"
NOT_GROUND_FLOOR_PREFERENCE = "не первый этаж"
NEW_RENOVATION_PREFERENCE = "новый ремонт"
PAYMENT_MOBILE_NOTE_TEXT = "P.S. Оплачивать лучше с телефона"
START_TRIAL_NOTICE_TEXT = (
    "Хочу предупредить: первые 48 часов мониторинга в Olly бесплатные — "
    "отсчет начинается с первой квартиры, которую я тебе отправлю. "
    "А потом можно будет выбрать удобный тариф."
)


@dataclass
class ListingFeedbackRefinement:
    feedback_type: str
    changed_fields: list[str]
    previous_query: ParsedQuery
    updated_query: ParsedQuery | None = None
    unsupported_cities: list[str] | None = None


def build_main_menu_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [NEW_SEARCH_BUTTON],
            [LEARN_MORE_BUTTON, TARIFFS_BUTTON],
            [PAUSE_BUTTON, SUPPORT_BUTTON],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def build_subscribe_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    f"{plan['title']} — {plan['shekel_price']}",
                    callback_data=f"{SUBSCRIBE_CALLBACK_PREFIX}{plan_id}",
                )
            ]
            for plan_id, plan in SUBSCRIPTION_PLANS.items()
        ]
    )


def build_payment_retry_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            *build_subscribe_keyboard().inline_keyboard,
            [InlineKeyboardButton(SUPPORT_BUTTON, callback_data=SUPPORT_CALLBACK_DATA)],
        ]
    )


def build_invoice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Оплатить", pay=True)]])


def build_start_trial_notice_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("Посмотреть тарифы", callback_data=VIEW_TARIFFS_CALLBACK_DATA)]])


def build_risky_edit_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("✅ Оставить так", callback_data=RISKY_EDIT_APPLY_CALLBACK)],
            [InlineKeyboardButton("↩️ Вернуть как было", callback_data=RISKY_EDIT_REVERT_CALLBACK)],
        ]
    )


def build_application(bot_token: str, db: Database) -> Application:
    application = Application.builder().token(bot_token).concurrent_updates(UserUpdateProcessor()).post_init(post_init).post_stop(post_stop).build()
    application.bot_data["db"] = db

    application.add_handler(CommandHandler("start", start_handler))
    application.add_handler(CommandHandler("help", help_handler))
    application.add_handler(CommandHandler("chat_id", chat_id_handler))
    application.add_handler(CommandHandler("reply", admin_reply_handler))
    application.add_handler(CommandHandler("user", admin_user_handler))
    application.add_handler(CommandHandler("users", admin_users_handler))
    application.add_handler(CommandHandler("journey", admin_journey_handler))
    application.add_handler(CommandHandler("stop_user", admin_stop_user_handler))
    application.add_handler(CommandHandler("start_user", admin_start_user_handler))
    application.add_handler(CommandHandler("search", search_handler))
    application.add_handler(CommandHandler("pause", pause_handler))
    application.add_handler(CommandHandler("searches", searches_handler))
    application.add_handler(CommandHandler("subscribe", subscribe_handler))
    application.add_handler(CommandHandler("payments", payments_handler))
    application.add_handler(PreCheckoutQueryHandler(pre_checkout_handler))
    application.add_handler(CallbackQueryHandler(callback_handler))
    application.add_handler(MessageHandler(filters.SUCCESSFUL_PAYMENT, successful_payment_handler))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))

    return application


async def post_init(application: Application) -> None:
    await application.bot.set_my_commands(
        [
            BotCommand("start", "начать"),
            BotCommand("search", "настроить поиск"),
            BotCommand("searches", "мои активные поиски"),
            BotCommand("pause", "остановить уведомления"),
            BotCommand("subscribe", "тарифы и оплата"),
            BotCommand("help", "помощь"),
        ]
    )
    if env_bool("OLLY_STARTUP_BACKFILL_ENABLED", default=True):
        _schedule_pending_backfills_on_startup(application)


async def post_stop(application: Application) -> None:
    tasks = _background_tasks_for_shutdown(application)
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _background_tasks_for_shutdown(application: Application) -> list[asyncio.Task]:
    current_task = asyncio.current_task()
    pending_tasks: list[asyncio.Task] = []
    seen: set[int] = set()
    for task in application.bot_data.get("background_tasks", set()):
        _append_pending_task(pending_tasks, seen, task, current_task)
    for task in application.bot_data.get("backfill_tasks", {}).values():
        _append_pending_task(pending_tasks, seen, task, current_task)
    return pending_tasks


def _append_pending_task(
    pending_tasks: list[asyncio.Task],
    seen: set[int],
    task: object,
    current_task: asyncio.Task | None,
) -> None:
    if not isinstance(task, asyncio.Task) or task is current_task or task.done():
        return
    task_id = id(task)
    if task_id in seen:
        return
    seen.add(task_id)
    pending_tasks.append(task)


def _schedule_pending_backfills_on_startup(application: Application, *, limit: int = 20) -> int:
    db: Database = application.bot_data["db"]
    scheduled = 0
    for search in db.list_pending_backfill_searches(limit=limit):
        chat_id = search["chat_id"] or search["user_id"]
        was_scheduled = _schedule_initial_backfill_for_application(
            application,
            db=db,
            search_id=search["id"],
            chat_id=chat_id,
            include_previously_shown=False,
            source="startup",
            cancel_existing=False,
        )
        if not was_scheduled:
            continue
        scheduled += 1
        db.log_event(
            "backfill_resume_scheduled",
            user_id=search["user_id"],
            chat_id=chat_id,
            search_id=search["id"],
            payload={"source": "startup"},
        )
    return scheduled


async def _allow_customer_request(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    if update.effective_user is None:
        return False
    limits = context.application.bot_data.setdefault("customer_request_limits", OrderedDict())
    user_id = update.effective_user.id
    current = time.monotonic()
    window = limits.pop(user_id, None)
    if window is None or current - window["started"] >= 60:
        window = {"started": current, "count": 0, "last_update": None}
    limits[user_id] = window
    while len(limits) > 10000:
        limits.popitem(last=False)
    update_id = getattr(update, "update_id", None)
    if update_id is not None and update_id == window["last_update"]:
        return True  # /search delegates to the text handler for the same update.
    window["last_update"] = update_id
    window["count"] += 1
    if window["count"] <= 30:
        return True
    if window["count"] == 31:
        db = context.application.bot_data["db"]
        db.log_event("customer_rate_limited", user_id=user_id)
        if update.message is not None:
            await update.message.reply_text("✨ Слишком много действий подряд. Попробуй через минуту.")
        elif update.callback_query is not None:
            await _answer_callback_safely(update.callback_query)
    return False


async def _require_private_chat(update: Update) -> bool:
    if update.effective_chat is not None and update.effective_chat.type == ChatType.PRIVATE:
        return True
    if update.message is not None:
        await update.message.reply_text("✨ Для поиска квартиры напиши мне в личный чат: @olly_home_bot")
    elif update.callback_query is not None:
        await _answer_callback_safely(update.callback_query)
    return False


async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message or not update.effective_user or not update.effective_chat:
        return

    db: Database = context.application.bot_data["db"]
    user = update.effective_user
    chat_id = update.effective_chat.id
    db.upsert_user(
        telegram_user_id=user.id,
        chat_id=chat_id,
        username=user.username,
        first_name=user.first_name,
        language=(user.language_code or "ru"),
    )
    db.set_telegram_blocked(user.id, False)
    if (
        update.effective_chat.type == ChatType.PRIVATE
        and len(context.args) == 1
        and re.fullmatch(r"meta_[a-z0-9_-]{1,59}", context.args[0])
    ):
        db.record_ad_start(user.id, context.args[0])
    db.log_event("start_command_received", user_id=user.id, chat_id=chat_id)

    sent_message = await update.message.reply_text(
        "✨ Привет! Я Olly — твой AI-помощник для поиска жилья 🏠\n\n"
        "Ищешь комнату, квартиру, дом или саблет в Израиле? Я помогу увидеть подходящие варианты раньше других.\n\n"
        "Расскажи, что ты ищешь: город, район, бюджет, кол-во комнат, метры и важные условия.\n\n"
        "Я буду следить за новыми объявлениями и присылать сюда подходящие варианты, чтобы тебе не пришлось проверять десятки групп, чатов и сайтов вручную.\n\n"
        "👉 Чтобы начать, нажми «🔎 Новый поиск» или просто напиши запрос в чат.",
        reply_markup=build_main_menu_keyboard(),
    )
    _log_bot_message(db, user.id, chat_id, sent_message, {"source": "start_welcome"})
    notice_message = await update.message.reply_text(
        START_TRIAL_NOTICE_TEXT,
        reply_markup=build_start_trial_notice_keyboard(),
    )
    _log_bot_message(db, user.id, chat_id, notice_message, {"source": "start_trial_notice"})


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message or not update.effective_user or not update.effective_chat:
        return

    db: Database = context.application.bot_data["db"]
    user = update.effective_user
    chat_id = update.effective_chat.id
    db.upsert_user(
        telegram_user_id=user.id,
        chat_id=chat_id,
        username=user.username,
        first_name=user.first_name,
        language=(user.language_code or "ru"),
    )

    support_text = " ".join(context.args).strip()
    if support_text:
        db.log_event(
            "support_message_received",
            user_id=user.id,
            chat_id=chat_id,
            payload={"text": support_text, "source": "help_command"},
        )
        db.create_support_message(
            telegram_user_id=user.id,
            chat_id=chat_id,
            username=user.username,
            first_name=user.first_name,
            direction="user",
            message_text=support_text,
        )
        await _notify_admin_about_support_message(context, user.id, chat_id, user.username, user.first_name, support_text)
        sent_message = await update.message.reply_text(
            "✨ Спасибо, я сейчас все передам, и с тобой свяжется менеджер отдела заботы.\n\n"
            "Если хочешь, можешь пока написать новый запрос или уточнить текущий поиск."
        )
        _log_bot_message(db, user.id, chat_id, sent_message, {"source": "help_support_ack"})
        return

    await _notify_admin_about_help_request(context, user.id, chat_id, user.username, user.first_name)
    sent_message = await update.message.reply_text(
        "✨ Чтобы отправить сообщение в службу заботы, напиши /help и проблему одним сообщением.\n\n"
        "Например:\n"
        "/help бот неправильно понял город\n"
        "/help не приходят варианты\n"
        "/help хочу изменить поиск, но не понимаю как\n\n"
        "Если хочешь начать заново, нажми «🔎 Новый поиск» или просто напиши новый запрос в чат.",
        reply_markup=build_main_menu_keyboard(),
    )
    _log_bot_message(db, user.id, chat_id, sent_message, {"source": "help"})


async def search_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> object | None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message:
        return

    sent_message = await update.message.reply_text(
        NEW_SEARCH_TEXT,
        reply_markup=build_main_menu_keyboard(),
    )
    db = context.application.bot_data.get("db")
    if isinstance(db, Database) and update.effective_user and update.effective_chat:
        db.save_pending_search(update.effective_user.id, ParsedQuery(), "city", mode="collecting_new")
        _log_bot_message(db, update.effective_user.id, update.effective_chat.id, sent_message, {"source": "new_search_prompt"})
    return sent_message


async def chat_id_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return

    await update.message.reply_text(f"✨ chat_id: {update.effective_chat.id}")


async def pause_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message or not update.effective_user:
        return

    started_at = time.perf_counter()
    db: Database = context.application.bot_data["db"]
    current_search = db.get_current_search_filter(update.effective_user.id)
    chat_id = update.effective_chat.id if update.effective_chat else None

    if current_search is None:
        sent_message = await update.message.reply_text("✨ Сейчас у тебя нет поиска, который можно поставить на паузу.")
        _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "pause_no_search"})
        return

    db.set_search_active(current_search.id, False)
    db.clear_pending_search(update.effective_user.id)
    canceled = _cancel_initial_backfill(
        context,
        db=db,
        search_id=current_search.id,
        user_id=update.effective_user.id,
        chat_id=chat_id,
        source="pause_command",
    )
    db_done_at = time.perf_counter()
    db.log_event(
        "search_paused",
        user_id=update.effective_user.id,
        chat_id=chat_id,
        search_id=current_search.id,
        payload={"source": "pause_command", "backfill_cancel_requested": canceled},
    )
    sent_message = await update.message.reply_text(
        "✨ Ок, поставил поиск на паузу.\n\n"
        "Квартира нашлась? Если да, поздравляю 🎉\n\n"
        "Новые варианты пока не присылаю.\n"
        "Ты всегда можешь просто написать мне новый запрос, и мы продолжим.",
        reply_markup=build_paused_keyboard(),
    )
    reply_done_at = time.perf_counter()
    _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "pause_command", "search_id": current_search.id})
    db.log_event(
        "button_latency",
        user_id=update.effective_user.id,
        chat_id=chat_id,
        search_id=current_search.id,
        payload={
            "source": "pause_command",
            "db_ms": round((db_done_at - started_at) * 1000),
            "reply_ms": round((reply_done_at - db_done_at) * 1000),
            "total_ms": round((reply_done_at - started_at) * 1000),
            "backfill_cancel_requested": canceled,
        },
    )


async def searches_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message or not update.effective_user:
        return

    await _send_searches_list(update.message, update.effective_user.id, context)


async def subscribe_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.message or not update.effective_user or not update.effective_chat:
        return

    db: Database = context.application.bot_data["db"]
    user = update.effective_user
    db.upsert_user(
        telegram_user_id=user.id,
        chat_id=update.effective_chat.id,
        username=user.username,
        first_name=user.first_name,
        language=(user.language_code or "ru"),
    )
    sent_message = await update.message.reply_text(
        SUBSCRIBE_TEXT,
        reply_markup=build_subscribe_keyboard(),
    )
    _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "subscribe_paywall"})


async def _send_subscription_invoice(query, context: ContextTypes.DEFAULT_TYPE, plan_id: str) -> None:
    plan = SUBSCRIPTION_PLANS.get(plan_id)
    if plan is None:
        await _answer_callback_safely(query)
        if query.message:
            await query.message.reply_text(
                "✨ Что-то не сработало.\n\n"
                "Можно попробовать ещё раз, чтобы получить доступ к поиску через Olly.",
                reply_markup=build_payment_retry_keyboard(),
            )
        return

    if not query.message or not query.from_user:
        await _answer_callback_safely(query)
        return

    user_id = query.from_user.id
    chat_id = query.message.chat_id
    price = int(plan["price"])
    payload = f"{SUBSCRIBE_PAYLOAD_PREFIX}:{user_id}:{plan_id}:{price}"
    db: Database = context.application.bot_data["db"]
    db.log_event(
        "payment_invoice_requested",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            "amount": price,
            "currency": "XTR",
            "invoice_payload": payload,
            "source": "subscribe",
            "plan_id": plan_id,
        },
    )
    await _answer_callback_safely(query)
    try:
        note_message = await context.application.bot.send_message(
            chat_id=chat_id,
            text=f"<i>{PAYMENT_MOBILE_NOTE_TEXT}</i>",
            parse_mode="HTML",
        )
        _log_bot_message(db, user_id, chat_id, note_message, {"source": "payment_mobile_note", "plan_id": plan_id})
        sent_message = await context.application.bot.send_invoice(
            chat_id=chat_id,
            title=f"Olly — {plan['title']}",
            description=f"✨ Нажми на кнопку ниже, чтобы оплатить доступ к Olly на {plan['invoice_period']} 👇",
            payload=payload,
            currency="XTR",
            prices=[LabeledPrice(label=f"Olly — {plan['title']}", amount=price)],
            reply_markup=build_invoice_keyboard(),
        )
        _log_bot_message(db, user_id, chat_id, sent_message, {"source": "subscribe_invoice", "plan_id": plan_id})
    except TelegramError as exc:
        db.log_event("payment_invoice_failed", user_id=user_id, chat_id=chat_id,
                     payload={"plan_id": plan_id, "error_type": type(exc).__name__})
        await query.message.reply_text("✨ Не удалось получить счёт. Попробуй выбрать тариф ещё раз.",
                                       reply_markup=build_payment_retry_keyboard())


async def payments_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return

    if not _is_admin_chat(context, update.effective_chat.id):
        await update.message.reply_text("✨ Эта команда доступна только администратору.")
        return

    db: Database = context.application.bot_data["db"]
    payments = db.list_recent_telegram_payments(limit=10)
    if not payments:
        await update.message.reply_text("✨ Платежей пока нет.")
        return

    lines = ["✨ Последние платежи:"]
    for payment in payments:
        lines.append(
            f"#{payment['id']} user {payment['user_id']} — "
            f"{payment['amount']} {payment['currency']} — {payment['created_at']}"
        )
    await update.message.reply_text("\n".join(lines))


async def pre_checkout_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.pre_checkout_query:
        return

    query = update.pre_checkout_query
    db: Database = context.application.bot_data["db"]
    invoice = parse_invoice_payload(query.invoice_payload)
    expected_price = None
    if invoice is not None:
        plan = SUBSCRIPTION_PLANS.get(invoice.plan_id)
        expected_price = int(plan["price"]) if plan is not None else None
    is_valid = (
        query.currency == "XTR"
        and query.total_amount > 0
        and invoice is not None
        and expected_price == query.total_amount
        and invoice.price == query.total_amount
        and (query.from_user is None or invoice.user_id == query.from_user.id)
    )
    db.log_event(
        "payment_pre_checkout_received",
        user_id=query.from_user.id if query.from_user else None,
        payload={
            "amount": query.total_amount,
            "currency": query.currency,
            "invoice_payload": query.invoice_payload,
            "accepted": is_valid,
        },
    )
    if not is_valid:
        await query.answer(ok=False, error_message="Оплата не прошла. Попробуй выбрать тариф ещё раз.")
        if query.from_user:
            await context.application.bot.send_message(
                chat_id=query.from_user.id,
                text=(
                    "✨ Оплата не прошла.\n\n"
                    "Можно попробовать ещё раз, чтобы получить доступ к поиску через Olly."
                ),
                reply_markup=build_subscribe_keyboard(),
            )
        return

    await query.answer(ok=True)


async def successful_payment_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if (
        not update.message
        or not update.effective_user
        or not update.effective_chat
        or not update.message.successful_payment
    ):
        return

    payment = update.message.successful_payment
    db: Database = context.application.bot_data["db"]
    invoice = parse_invoice_payload(payment.invoice_payload)
    expected = SUBSCRIPTION_PLANS.get(invoice.plan_id) if invoice is not None else None
    if (invoice is None or invoice.user_id != update.effective_user.id or expected is None
            or payment.currency != "XTR" or payment.total_amount != int(expected["price"])
            or invoice.price != payment.total_amount):
        db.log_event("payment_validation_failed", user_id=update.effective_user.id,
                     chat_id=update.effective_chat.id, payload={"reason": "unexpected_payment_details"})
        await update.message.reply_text("✨ Не удалось подтвердить тариф. Обратись в службу заботы, чтобы мы проверили оплату.")
        return
    payment_id = db.record_telegram_payment(
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        amount=payment.total_amount,
        currency=payment.currency,
        invoice_payload=payment.invoice_payload,
        telegram_payment_charge_id=payment.telegram_payment_charge_id,
        provider_payment_charge_id=payment.provider_payment_charge_id,
        raw_payment=payment.to_dict(),
    )
    if invoice is not None and invoice.plan_id in PLAN_DURATIONS_DAYS:
        access = db.extend_paid_access_once(
            update.effective_user.id,
            payment_id=payment_id,
            plan_id=invoice.plan_id,
            days=PLAN_DURATIONS_DAYS[invoice.plan_id],
            now=utcnow(),
        )
        if access is None:
            return
        paid_until = parse_db_datetime(access["paid_until"])
    else:
        paid_until = None
    db.log_event(
        "payment_successful",
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        payload={
            "payment_id": payment_id,
            "amount": payment.total_amount,
            "currency": payment.currency,
            "invoice_payload": payment.invoice_payload,
            "telegram_payment_charge_id": payment.telegram_payment_charge_id,
        },
    )
    current_search = db.get_current_search_filter(update.effective_user.id)
    if current_search is not None and current_search.is_active:
        plan_period = SUBSCRIPTION_PLANS[invoice.plan_id]["invoice_period"] if invoice is not None and invoice.plan_id in SUBSCRIPTION_PLANS else None
        await update.message.reply_text(
            "✨ Ура! Оплата прошла"
            + (f", открываю доступ на {plan_period} к безлимитному поиску." if plan_period else ".")
            + "\n\n"
            + "Я продолжу присылать подходящие варианты по твоему запросу. "
            + "Ты всегда можешь отправить мне новый запрос ☺️"
        )
        return

    plan_period = SUBSCRIPTION_PLANS[invoice.plan_id]["invoice_period"] if invoice is not None and invoice.plan_id in SUBSCRIPTION_PLANS else None
    await update.message.reply_text(
        (
            "✨ Ура! Оплата прошла"
            + (f", открываю доступ на {plan_period} к безлимитному поиску." if plan_period else ".")
            + "\n\n"
            + "Теперь напиши, что ты ищешь одним сообщением: город, район, бюджет, количество комнат и важные условия.\n\n"
            + "Я запущу поиск и начну присылать подходящие варианты ☺️"
        )
    )


def _format_paid_until_text(paid_until) -> str:
    if paid_until is None:
        return ""
    return f"\n\nДоступ оплачен до {format_db_datetime(paid_until)}."


async def _send_searches_list(message, telegram_user_id: int, context: ContextTypes.DEFAULT_TYPE) -> None:
    db: Database = context.application.bot_data["db"]
    searches = db.list_user_searches(telegram_user_id)

    if not searches:
        await message.reply_text("✨ Активных поисков пока нет.\n\nПросто отправь мне запрос обычным текстом.")
        return

    lines = ["✨ Твои активные поиски:"]
    for search in searches[:10]:
        summary = (
            f"- #{search['id']}: {_format_search_city_filter(search)}, "
            f"{_format_search_room_filter(search)}, "
            f"{_format_search_price_filter(search)}"
        )
        if search["area_min_sqm"] is not None:
            summary += f", от {format_sqm(search['area_min_sqm'])}"
        lines.append(summary)

    await message.reply_text("\n".join(lines))


def _classify_listing_feedback_refinement(
    raw_query: str,
    parsed_query: ParsedQuery,
    current_search: SearchFilter,
) -> ListingFeedbackRefinement | None:
    lowered = raw_query.strip().lower().replace("ё", "е")
    previous_query = _search_filter_to_parsed_query(current_search)

    if _looks_like_room_rental_feedback(lowered):
        updated_query = _copy_query_for_feedback(previous_query, raw_query)
        updated_query.housing_type = "apartment"
        if ROOM_RENTAL_EXCLUSION_PREFERENCE not in updated_query.important_preferences:
            updated_query.important_preferences = [
                *updated_query.important_preferences,
                ROOM_RENTAL_EXCLUSION_PREFERENCE,
            ]
        return ListingFeedbackRefinement(
            feedback_type="wrong_property_type",
            changed_fields=["housing_type", "important_preferences"],
            previous_query=previous_query,
            updated_query=updated_query,
        )

    contextual_preferences = _extract_contextual_search_preferences(raw_query)
    if contextual_preferences:
        updated_query = _copy_query_for_feedback(previous_query, raw_query)
        changed_fields: list[str] = []
        for preference in contextual_preferences:
            if preference == "балкон":
                if not updated_query.balcony:
                    updated_query.balcony = True
                    changed_fields.append("balcony")
                if preference not in updated_query.important_preferences:
                    updated_query.important_preferences = [*updated_query.important_preferences, preference]
                    changed_fields.append("important_preferences")
                continue
            if preference not in updated_query.important_preferences:
                updated_query.important_preferences = [*updated_query.important_preferences, preference]
                changed_fields.append("important_preferences")
        return ListingFeedbackRefinement(
            feedback_type="current_search_refinement",
            changed_fields=_unique_preserving_order(changed_fields) or ["important_preferences"],
            previous_query=previous_query,
            updated_query=updated_query,
        )

    rooms_min = _extract_feedback_rooms_min(lowered)
    if rooms_min is not None:
        updated_query = _copy_query_for_feedback(previous_query, raw_query)
        updated_query.rooms = None
        updated_query.rooms_options = []
        updated_query.rooms_min = rooms_min
        updated_query.rooms_max = None
        changed_fields = ["rooms", "rooms_options", "rooms_min", "rooms_max"]
        changed_fields.extend(_apply_feedback_parsed_filters(updated_query, parsed_query, raw_query))
        return ListingFeedbackRefinement(
            feedback_type="minimum_rooms",
            changed_fields=_unique_preserving_order(changed_fields),
            previous_query=previous_query,
            updated_query=updated_query,
        )

    rejected_rooms = _extract_rejected_room_filter(lowered)
    if rejected_rooms is not None and _current_search_has_room_filter(current_search, rejected_rooms):
        updated_query = _copy_query_for_feedback(previous_query, raw_query)
        _set_any_rooms_preference(updated_query)
        if ROOM_RENTAL_EXCLUSION_PREFERENCE not in updated_query.important_preferences:
            updated_query.important_preferences.append(ROOM_RENTAL_EXCLUSION_PREFERENCE)
        return ListingFeedbackRefinement(
            feedback_type="room_filter_removed",
            changed_fields=["rooms", "rooms_options", "rooms_min", "rooms_max", "important_preferences"],
            previous_query=previous_query,
            updated_query=updated_query,
        )

    if _looks_like_wrong_city_feedback(lowered):
        new_city = _feedback_target_city(parsed_query, current_search)
        if new_city is None:
            return ListingFeedbackRefinement(
                feedback_type="wrong_city",
                changed_fields=[],
                previous_query=previous_query,
            )
        unsupported_cities = _unsupported_feedback_cities(new_city)
        if unsupported_cities:
            return ListingFeedbackRefinement(
                feedback_type="wrong_city",
                changed_fields=[],
                previous_query=previous_query,
                unsupported_cities=unsupported_cities,
            )
        updated_query = _copy_query_for_feedback(previous_query, raw_query)
        location = normalize_location_text(new_city)
        updated_query.city = new_city
        updated_query.city_options = [new_city]
        updated_query.district = None
        updated_query.district_options = []
        updated_query.neighborhood = None
        updated_query.neighborhood_options = []
        updated_query.location_city_id = location.city_id
        updated_query.location_district_id = None
        updated_query.location_neighborhood_id = None
        updated_query.preferred_city_options = []
        updated_query.preferred_district_options = []
        updated_query.preferred_neighborhood_options = []
        updated_query.preferred_location_city_ids = []
        updated_query.preferred_location_district_ids = []
        updated_query.preferred_location_neighborhood_ids = []
        return ListingFeedbackRefinement(
            feedback_type="wrong_city",
            changed_fields=[
                "city",
                "city_options",
                "district",
                "district_options",
                "neighborhood",
                "neighborhood_options",
                "location_city_id",
                "location_district_id",
                "location_neighborhood_id",
                "preferred_city_options",
                "preferred_district_options",
                "preferred_neighborhood_options",
                "preferred_location_city_ids",
                "preferred_location_district_ids",
                "preferred_location_neighborhood_ids",
            ],
            previous_query=previous_query,
            updated_query=updated_query,
        )

    if _looks_like_ambiguous_listing_feedback(lowered):
        return ListingFeedbackRefinement(
            feedback_type="not_relevant",
            changed_fields=[],
            previous_query=previous_query,
        )

    return None


def _copy_query_for_feedback(previous_query: ParsedQuery, raw_query: str) -> ParsedQuery:
    updated_query = ParsedQuery(**_parsed_query_payload(previous_query))
    updated_query.raw_query = f"{previous_query.raw_query} {raw_query}".strip()
    return updated_query


def _apply_feedback_parsed_filters(updated_query: ParsedQuery, parsed_query: ParsedQuery, raw_query: str) -> list[str]:
    changed_fields: list[str] = []

    if _is_strict_location_refinement(raw_query, parsed_query):
        city_options = parsed_query.city_options or ([parsed_query.city] if parsed_query.city else [])
        updated_query.city = parsed_query.city or (city_options[0] if city_options else updated_query.city)
        updated_query.city_options = list(city_options)
        updated_query.district = parsed_query.district
        updated_query.district_options = list(parsed_query.district_options)
        updated_query.neighborhood = parsed_query.neighborhood
        updated_query.neighborhood_options = list(parsed_query.neighborhood_options)
        updated_query.location_city_id = parsed_query.location_city_id
        updated_query.location_district_id = parsed_query.location_district_id
        updated_query.location_neighborhood_id = parsed_query.location_neighborhood_id
        updated_query.preferred_city_options = []
        updated_query.preferred_district_options = []
        updated_query.preferred_neighborhood_options = []
        updated_query.preferred_location_city_ids = []
        updated_query.preferred_location_district_ids = []
        updated_query.preferred_location_neighborhood_ids = []
        changed_fields.extend(
            [
                "city",
                "city_options",
                "district",
                "district_options",
                "neighborhood",
                "neighborhood_options",
                "location_city_id",
                "location_district_id",
                "location_neighborhood_id",
                "preferred_city_options",
                "preferred_district_options",
                "preferred_neighborhood_options",
                "preferred_location_city_ids",
                "preferred_location_district_ids",
                "preferred_location_neighborhood_ids",
            ]
        )

    if parsed_query.max_price is not None and parsed_query.max_price != updated_query.max_price:
        updated_query.max_price = parsed_query.max_price
        changed_fields.append("max_price")
    if parsed_query.min_price is not None and parsed_query.min_price != updated_query.min_price:
        updated_query.min_price = parsed_query.min_price
        changed_fields.append("min_price")

    return changed_fields


def _is_strict_location_refinement(raw_query: str, parsed_query: ParsedQuery) -> bool:
    if not (parsed_query.city or parsed_query.city_options or parsed_query.district or parsed_query.neighborhood):
        return False
    return bool(re.search(r"\b(?:только|строго|исключительно|лишь|only|strictly)\b", raw_query, re.IGNORECASE))


def _unique_preserving_order(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _extract_contextual_search_preferences(raw_query: str) -> list[str]:
    lowered = raw_query.strip().lower().replace("ё", "е")
    preferences: list[str] = []
    if _looks_like_not_ground_floor_refinement(lowered):
        preferences.append(NOT_GROUND_FLOOR_PREFERENCE)
    if re.search(
        r"\b(?:новый|свежий|хороший)\s+ремонт\b|\bремонт\s+(?:новый|свежий|хороший)\b|\bпосле\s+ремонта\b|\brenovat(?:ed|ion)\b",
        lowered,
    ):
        preferences.append(NEW_RENOVATION_PREFERENCE)
    if (
        re.search(r"\b(?:с\s+)?балкон(?:ом|а)?\b|\bbalcony\b", lowered)
        and not re.search(r"\b(?:не\s+нужен|не\s+обязател)", lowered)
    ):
        preferences.append("балкон")
    return preferences


def _looks_like_not_ground_floor_refinement(lowered_query: str) -> bool:
    return bool(
        re.search(r"\b(?:не\s+)?(?:первый|1(?:-?й|ый)?)\s*\+\s*этаж\b", lowered_query)
        or re.search(r"\bэтаж\s*(?:1|первый)\s*\+", lowered_query)
        or re.search(r"\b(?:не|не\s+надо|не\s+нужен)\s+(?:первый|1(?:-?й|ый)?)\s+этаж\b", lowered_query)
        or re.search(r"\b(?:выше|после)\s+(?:первого|1(?:-?го)?)\s+этажа\b", lowered_query)
        or re.search(r"\b(?:не\s+на\s+земле|не\s+нулевой|не\s+0\s*этаж|не\s+первый)\b", lowered_query)
    )


def _looks_like_room_rental_feedback(lowered_query: str) -> bool:
    return bool(
        (
            re.search(r"\bэто\b.{0,24}\bкомнат[ауы]\b", lowered_query)
            and re.search(r"\b(?:я\s+)?(?:ищу|нужн[ао]|хочу)\b.{0,24}\bквартир[ау]\b", lowered_query)
        )
        or re.search(r"\bкомнат[ауы]?\s+в\s+квартире\b.{0,32}\bне\s+подходит\b", lowered_query)
        or re.search(r"\bне\s+(?:предлагай|присылай|надо|нужн[ао])\b.{0,24}\bкомнат[ауы]\b", lowered_query)
    )


def _extract_feedback_rooms_min(lowered_query: str) -> float | None:
    explicit_match = re.search(
        r"\b(?:не\s+меньше|не\s+менее|минимум|от)\s+(\d+(?:[,.]\d+)?)\s*(?:комнат|комн|rooms?)?\b",
        lowered_query,
    )
    if explicit_match:
        return _parse_float_text(explicit_match.group(1))

    rejected_room_match = re.search(
        r"\b(\d+(?:[,.]\d+)?)\s*(?:комнат|комн|rooms?)\w*.{0,32}\bне\s+подходит\b",
        lowered_query,
    )
    if rejected_room_match:
        rejected_rooms = _parse_float_text(rejected_room_match.group(1))
        if rejected_rooms is None:
            return None
        return float(int(rejected_rooms) + 1) if rejected_rooms.is_integer() else float(int(rejected_rooms) + 1)

    return None


def _extract_rejected_room_filter(lowered_query: str) -> float | None:
    match = re.search(
        r"\b(?:не\s+(?:надо|нужно|ищи|искать|показывай|присылай)?|нет|убери|исключи)\b"
        r".{0,24}?\b(\d+(?:[,.]\d+)?)\s*(?:комнат|комн|rooms?)\w*\b",
        lowered_query,
    )
    if not match:
        match = re.search(
            r"\b(\d+(?:[,.]\d+)?)\s*(?:комнат|комн|rooms?)\w*\b.{0,24}?"
            r"\b(?:не\s+подходит|неправильн\w*\s+параметр|не\s+то)\b",
            lowered_query,
        )
    if not match:
        return None
    return _parse_float_text(match.group(1))


def _current_search_has_room_filter(current_search: SearchFilter, rejected_rooms: float) -> bool:
    if current_search.rooms is not None and current_search.rooms == rejected_rooms:
        return True
    if current_search.rooms_options and rejected_rooms in current_search.rooms_options:
        return True
    if current_search.rooms_min is not None and current_search.rooms_max is not None:
        return current_search.rooms_min <= rejected_rooms <= current_search.rooms_max
    if current_search.rooms_min is not None:
        return rejected_rooms >= current_search.rooms_min
    if current_search.rooms_max is not None:
        return rejected_rooms <= current_search.rooms_max
    return False


def _parse_float_text(value: str) -> float | None:
    try:
        return float(value.replace(",", "."))
    except ValueError:
        return None


def _looks_like_wrong_city_feedback(lowered_query: str) -> bool:
    return bool(
        re.search(r"\bэто\b.{0,24}\bне\b", lowered_query)
        and (
            "город" in lowered_query
            or re.search(r"\b(?:тель|авив|хайф|сдерот|бат|рамат|ган|яфф|холон|нетан|крайот)\b", lowered_query)
        )
    )


def _feedback_target_city(parsed_query: ParsedQuery, current_search: SearchFilter) -> str | None:
    current_cities = {city for city in [current_search.city, *current_search.city_options] if city}
    for city in [parsed_query.city, *parsed_query.city_options]:
        if city and city not in current_cities:
            return city
    return None


def _unsupported_feedback_cities(city: str) -> list[str]:
    return unsupported_public_beta_cities(ParsedQuery(raw_query=city, city=city, city_options=[city]))


def _looks_like_ambiguous_listing_feedback(lowered_query: str) -> bool:
    return bool(
        re.search(r"\b(?:это\s+)?не\s+подходит\b", lowered_query)
        or re.search(r"\b(?:мусор|не\s+то|вообще\s+не\s+то|плохие\s+варианты|нерелевантно)\b", lowered_query)
    )


def _looks_like_text_pause_command(raw_query: str) -> bool:
    lowered = raw_query.strip().lower().replace("ё", "е")
    if not lowered or re.search(r"\bне\s+останав", lowered):
        return False
    return bool(
        re.fullmatch(r"(?:⏸\s*)?(?:пауза|pause|stop)", lowered)
        or re.fullmatch(
            r"(?:останови(?:ть)?|поставь\s+на\s+паузу|приостанови(?:ть)?|не\s+присылай(?:\s+больше)?|хватит)"
            r"(?:\s+(?:поиск|уведомления|варианты))?",
            lowered,
        )
        or re.fullmatch(r"(?:останови|остановить)\s+поиск", lowered)
    )


def _looks_like_active_search_contextual_message(raw_query: str, new_query: ParsedQuery) -> bool:
    lowered = raw_query.strip().lower().replace("ё", "е")
    if not lowered:
        return False
    return bool(
        _extract_feedback_rooms_min(lowered) is not None
        or _extract_rejected_room_filter(lowered) is not None
        or _looks_like_room_rental_feedback(lowered)
        or _looks_like_ambiguous_listing_feedback(lowered)
        or _looks_like_wrong_city_feedback(lowered)
        or _extract_contextual_search_preferences(raw_query)
        or _looks_like_contextual_edit_without_new_search(raw_query, new_query)
    )


def _answers_pending_missing_field(pending_search: PendingSearch, new_query: ParsedQuery) -> bool:
    if pending_search.missing_field == "max_price":
        return new_query.max_price is not None
    if pending_search.missing_field == "city":
        return _has_location_signal(new_query)
    if pending_search.missing_field == "rooms":
        return _has_room_signal(new_query)
    return False


def _looks_like_contextual_edit_without_new_search(raw_query: str, new_query: ParsedQuery) -> bool:
    if _has_location_signal(new_query):
        return False
    lowered = raw_query.strip().lower().replace("ё", "е")
    return bool(
        _has_conversational_edit_cue(raw_query)
        or _looks_like_entry_date_edit(new_query)
        or _looks_like_housing_type_edit(raw_query, new_query)
        or _extract_budget_edit(raw_query) is not None
        or _extract_strict_max_budget_edit(raw_query) is not None
        or extract_explicit_min_price(raw_query) is not None
        or re.search(r"\b(?:строже|только|без|кроме|добавь|убери|измени|поменяй)\b", lowered)
    )


def _looks_like_full_new_search_with_stale_pending(raw_query: str, new_query: ParsedQuery) -> bool:
    lowered = raw_query.strip().lower().replace("ё", "е")
    if _looks_like_text_pause_command(raw_query) or _looks_like_ambiguous_listing_feedback(lowered):
        return False
    if _looks_like_edit_request(raw_query) or _has_conversational_edit_cue(raw_query):
        return False
    return _has_location_signal(new_query) and (new_query.max_price is not None or _has_room_signal(new_query))


def _security_probe_labels(raw_query: str) -> list[str]:
    if not raw_query.strip():
        return []
    return [label for label, pattern in SECURITY_PROBE_PATTERNS.items() if pattern.search(raw_query)]


def _strip_security_probe_text(raw_query: str) -> str:
    cleaned = raw_query
    for pattern in SECURITY_PROBE_STRIP_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)
    cleaned = re.sub(r"\s+[.!?]+\s+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .!?")
    if not cleaned or cleaned == raw_query.strip():
        return ""
    return cleaned


def _log_security_probe(
    db: Database,
    *,
    user_id: int,
    chat_id: int,
    raw_query: str,
    sanitized_query: str,
    labels: list[str],
    action: str,
) -> None:
    db.log_event(
        "security_probe_detected",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            "raw_query": raw_query,
            "sanitized_query": sanitized_query,
            "labels": labels,
            "action": action,
        },
    )


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await _text_handler_impl(update, context)
    except Exception as exc:
        await _reply_after_text_handler_error(update, context, exc)


async def _text_handler_impl(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user or not update.effective_chat:
        return

    db: Database = context.application.bot_data["db"]
    if await _handle_support_chat_reply(update, context, db):
        return
    if not await _allow_customer_request(update, context):
        return
    if not await _require_private_chat(update):
        return

    user = update.effective_user
    db.set_telegram_blocked(user.id, False)
    raw_query = update.message.text.strip()

    db.upsert_user(
        telegram_user_id=user.id,
        chat_id=update.effective_chat.id,
        username=user.username,
        first_name=user.first_name,
        language=(user.language_code or "ru"),
    )
    db.log_event(
        "user_message_received",
        user_id=user.id,
        chat_id=update.effective_chat.id,
        payload={"text": raw_query},
    )
    message_event_id = db.log_event(
        "message_received",
        user_id=user.id,
        chat_id=update.effective_chat.id,
        payload={"text": raw_query, "source": "text_handler"},
    )

    if raw_query == NEW_SEARCH_BUTTON:
        db.clear_support_request(user.id)
        sent_message = await search_handler(update, context)
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "new_search_prompt")
        return

    if raw_query == LEARN_MORE_BUTTON:
        db.clear_support_request(user.id)
        sent_message = await update.message.reply_text(
            LEARN_MORE_TEXT,
            reply_markup=build_main_menu_keyboard(),
        )
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "learn_more_button"})
        return

    if raw_query == TARIFFS_BUTTON:
        db.clear_support_request(user.id)
        await subscribe_handler(update, context)
        return

    if raw_query == PAUSE_BUTTON:
        db.clear_support_request(user.id)
        await pause_handler(update, context)
        return

    if raw_query == SUPPORT_BUTTON:
        db.start_support_request(user.id, update.effective_chat.id)
        sent_message = await update.message.reply_text(
            SUPPORT_PROMPT_TEXT,
            reply_markup=build_main_menu_keyboard(),
        )
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "support_button"})
        return

    if db.has_pending_support_request(user.id):
        db.clear_support_request(user.id)
        db.log_event(
            "support_message_received",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            payload={"text": raw_query, "source": "pending_support_request"},
        )
        db.create_support_message(
            telegram_user_id=user.id,
            chat_id=update.effective_chat.id,
            username=user.username,
            first_name=user.first_name,
            direction="user",
            message_text=raw_query,
        )
        await _notify_admin_about_support_message(
            context,
            user.id,
            update.effective_chat.id,
            user.username,
            user.first_name,
            raw_query,
        )
        sent_message = await update.message.reply_text(
            "✨ Спасибо, я сейчас все передам, и с тобой свяжется менеджер отдела заботы.\n\n"
            "Условия поиска пока не изменились. Чтобы изменить их, нажми «Изменить» и напиши уточнение.",
            reply_markup=build_post_launch_keyboard(),
        )
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "support_ack"})
        return

    if _looks_like_text_pause_command(raw_query):
        db.clear_support_request(user.id)
        await pause_handler(update, context)
        return

    security_probe_labels = _security_probe_labels(raw_query)
    if security_probe_labels:
        sanitized_query = _strip_security_probe_text(raw_query)
        sanitized_has_search_signal = bool(sanitized_query and parsed_query_has_signal(parse_query(sanitized_query)))
        if sanitized_query and (
            sanitized_has_search_signal or db.get_current_search_filter(user.id) is not None or db.get_pending_search(user.id) is not None
        ):
            _log_security_probe(
                db,
                user_id=user.id,
                chat_id=update.effective_chat.id,
                raw_query=raw_query,
                sanitized_query=sanitized_query,
                labels=security_probe_labels,
                action="sanitized",
            )
            await _notify_ops_about_security_probe(
                context,
                db=db,
                telegram_user_id=user.id,
                chat_id=update.effective_chat.id,
                username=user.username,
                first_name=user.first_name,
                raw_query=raw_query,
                sanitized_query=sanitized_query,
                labels=security_probe_labels,
                action="sanitized",
            )
            raw_query = sanitized_query
        else:
            db.clear_support_request(user.id)
            _log_security_probe(
                db,
                user_id=user.id,
                chat_id=update.effective_chat.id,
                raw_query=raw_query,
                sanitized_query=sanitized_query,
                labels=security_probe_labels,
                action="replied",
            )
            await _notify_ops_about_security_probe(
                context,
                db=db,
                telegram_user_id=user.id,
                chat_id=update.effective_chat.id,
                username=user.username,
                first_name=user.first_name,
                raw_query=raw_query,
                sanitized_query=sanitized_query,
                labels=security_probe_labels,
                action="replied",
            )
            sent_message = await update.message.reply_text(
                SECURITY_PROBE_REPLY_TEXT,
                reply_markup=build_main_menu_keyboard(),
            )
            _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "security_probe_reply"})
            _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "security_probe_reply")
            return

    pending_search = db.get_pending_search(user.id)
    open_ended_answer = _is_open_ended_answer(raw_query)
    if pending_search and pending_search.missing_field == "max_price" and open_ended_answer:
        sent_message = await update.message.reply_text(
            "💲 Для поиска нужен максимальный бюджет на аренду. "
            "Напиши сумму, например «до 5 000», «до 10 000» или любую другую."
        )
        _log_bot_message(
            db, user.id, update.effective_chat.id, sent_message,
            {"source": "budget_required_reply", "missing_field": "max_price"},
        )
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "budget_required_reply")
        return

    parse_text = raw_query
    if pending_search and pending_search.missing_field == "requirements":
        parse_text = pending_search.raw_query + "\nУточнение (заменяет непонятное условие): " + raw_query
    new_query = parse_query(parse_text)
    llm_result = LlmParseResult(new_query, status="disabled")
    settings = load_settings()
    if settings.llm_enabled and not settings.llm_shadow_mode:
        typing = getattr(context.application.bot, "send_chat_action", None)
        if typing is not None:
            try:
                await typing(chat_id=update.effective_chat.id, action="typing")
            except Exception:
                pass  # A transient typing-indicator failure must not block search.
    if settings.llm_enabled and settings.llm_shadow_mode:
        _schedule_llm_parse_shadow(
            context,
            db=db,
            raw_query=raw_query,
            parsed_query=new_query,
            user_id=user.id,
            chat_id=update.effective_chat.id,
        )
    else:
        llm_result = await enrich_query_with_llm(parse_text, new_query)
        new_query = llm_result.query
        _log_llm_parse_result(db, user.id, update.effective_chat.id, llm_result)
        if _is_llm_timeout_result(llm_result.status, llm_result.error):
            _log_llm_timeout(
                db,
                user.id,
                update.effective_chat.id,
                event_type="llm_timeout_blocking",
                stage="parse",
                status=llm_result.status,
                error=llm_result.error,
            )
    explicit_edit = _looks_like_edit_request(raw_query)
    any_rooms_answer = _extract_any_rooms_answer(raw_query) or (
        open_ended_answer and pending_search is not None and pending_search.missing_field == "rooms"
    )
    if any_rooms_answer:
        _set_any_rooms_preference(new_query)

    if pending_search and pending_search.missing_field == "max_price" and new_query.max_price is None:
        budget_answer = _extract_budget_answer(raw_query) or extract_bare_budget(raw_query)
        if budget_answer is not None:
            new_query.max_price = budget_answer
            _clear_room_filter(new_query)
    if pending_search and pending_search.missing_field == "rooms" and not _has_room_signal(new_query):
        rooms_answer = _extract_room_answer(raw_query)
        if rooms_answer is not None:
            new_query.rooms = rooms_answer
    current_search = db.get_current_search_filter(user.id)
    if (
        current_search is not None
        and pending_search is not None
        and pending_search.mode == "collecting"
        and not _answers_pending_missing_field(pending_search, new_query)
        and (
            _looks_like_active_search_contextual_message(raw_query, new_query)
            or _looks_like_full_new_search_with_stale_pending(raw_query, new_query)
        )
    ):
        db.clear_pending_search(user.id)
        db.log_event(
            "stale_pending_search_ignored",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=current_search.id,
            payload={
                "raw_query": raw_query,
                "pending_raw_query": pending_search.raw_query,
                "pending_missing_field": pending_search.missing_field,
            },
        )
        pending_search = None
    excluded_city_options = _extract_city_exclusions(raw_query)
    if current_search is not None and pending_search is None and excluded_city_options:
        explicit_edit = True
        _clear_location_filter(new_query)
    if (
        settings.llm_enabled
        and settings.llm_planner_enabled
        and not settings.llm_planner_shadow_mode
        and current_search is None
        and pending_search is None
        and _should_attempt_active_planner(raw_query, new_query)
    ):
        new_query = await _apply_llm_plan_for_new_search(
            db=db,
            raw_query=raw_query,
            parsed_query=new_query,
            user_id=user.id,
            chat_id=update.effective_chat.id,
        )
    else:
        _schedule_llm_plan_shadow(
            context,
            db=db,
            raw_query=raw_query,
            parsed_query=new_query,
            user_id=user.id,
            chat_id=update.effective_chat.id,
            has_current_search=current_search is not None or pending_search is not None,
        )
    place_resolution = await resolve_query_places(
        new_query, raw_text=raw_query,
        city_hint=(pending_search.city if pending_search else current_search.city if current_search else None),
    )
    new_query = place_resolution.query
    if place_resolution.clarification:
        # Keep the previous active search intact until geography is resolved.
        db.save_pending_search(user.id, new_query, "city",
            mode="editing" if current_search else "collecting_new",
            editing_search_id=current_search.id if current_search else None)
        sent_message = await update.message.reply_text(place_resolution.clarification)
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "location_clarification"})
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "location_clarification")
        return
    feedback_refinement: ListingFeedbackRefinement | None = None
    if current_search is not None and pending_search is None:
        feedback_refinement = _classify_listing_feedback_refinement(raw_query, new_query, current_search)
        if feedback_refinement is not None:
            db.log_event(
                "listing_feedback_received",
                user_id=user.id,
                chat_id=update.effective_chat.id,
                search_id=current_search.id,
                payload={
                    "feedback_type": feedback_refinement.feedback_type,
                    "raw_query": raw_query,
                    "search_id": current_search.id,
                },
            )
            if feedback_refinement.unsupported_cities:
                db.log_event(
                    "unsupported_city_requested",
                    user_id=user.id,
                    chat_id=update.effective_chat.id,
                    search_id=current_search.id,
                    payload={
                        "raw_query": raw_query,
                        "cities": feedback_refinement.unsupported_cities,
                        "parsed": _parsed_query_payload(new_query),
                        "source": "listing_feedback",
                    },
                )
                sent_message = await update.message.reply_text(
                    UNSUPPORTED_CITY_TEXT,
                    reply_markup=build_main_menu_keyboard(),
                )
                _log_bot_message(
                    db,
                    user.id,
                    update.effective_chat.id,
                    sent_message,
                    {"source": "unsupported_city", "cities": feedback_refinement.unsupported_cities},
                )
                _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "unsupported_city")
                return
            if feedback_refinement.updated_query is None:
                sent_message = await update.message.reply_text(
                    LISTING_FEEDBACK_CLARIFICATION_TEXT,
                    reply_markup=build_main_menu_keyboard(),
                )
                _log_bot_message(
                    db,
                    user.id,
                    update.effective_chat.id,
                    sent_message,
                    {
                        "source": "listing_feedback_clarification",
                        "feedback_type": feedback_refinement.feedback_type,
                        "search_id": current_search.id,
                    },
                )
                _log_first_reply_sent(
                    db,
                    user.id,
                    update.effective_chat.id,
                    message_event_id,
                    sent_message,
                    "listing_feedback_clarification",
                )
                return
            explicit_edit = True
    if current_search is not None and any_rooms_answer:
        explicit_edit = True
    if (
        current_search is not None
        and pending_search is None
        and not _has_room_signal(new_query)
        and new_query.max_price is None
    ):
        conversational_rooms = _extract_conversational_room_edit(raw_query)
        if conversational_rooms is not None:
            new_query.rooms = conversational_rooms
    if _looks_like_current_search_edit(raw_query, new_query, current_search, pending_search):
        explicit_edit = True
    # Messages continue the active search. Only the explicit New search flow
    # starts a replacement, so a question cannot silently discard old filters.
    if current_search is not None and current_search.is_active and pending_search is None and parsed_query_has_signal(new_query):
        explicit_edit = True
    if explicit_edit and current_search is not None and new_query.min_price is None:
        new_query.min_price = extract_explicit_min_price(raw_query)
    if explicit_edit and current_search is not None and new_query.max_price is None and not _has_room_signal(new_query):
        budget_answer = _extract_budget_edit(raw_query)
        if budget_answer is not None:
            new_query.max_price = budget_answer
    base_query: ParsedQuery | PendingSearch | None = None
    editing_search_id: int | None = None

    if pending_search and pending_search.mode in {"editing", "adding_preference"}:
        base_query = pending_search
        editing_search_id = pending_search.editing_search_id
    elif pending_search and pending_search.mode in {"collecting", "collecting_new"}:
        base_query = pending_search
    elif explicit_edit and current_search is not None:
        base_query = _search_filter_to_parsed_query(current_search)
        editing_search_id = current_search.id

    if feedback_refinement is not None and feedback_refinement.updated_query is not None:
        current_query = feedback_refinement.updated_query
        editing_search_id = current_search.id if current_search is not None else None
    elif base_query is None:
        current_query = new_query
    else:
        current_query = merge_queries(base_query, new_query)
        if llm_result.used:
            current_query = apply_evidenced_fields(current_query, new_query, llm_result.evidence)
        if pending_search and pending_search.mode == "adding_preference" and not parsed_query_has_signal(new_query):
            current_query.free_text_preferences = _merge_free_text(
                pending_search.free_text_preferences,
                raw_query,
            )
        elif pending_search and pending_search.mode == "editing" and not parsed_query_has_signal(new_query):
            current_query.free_text_preferences = _merge_free_text(
                pending_search.free_text_preferences,
                raw_query,
            )

    if explicit_edit:
        _apply_text_removals(current_query, raw_query)
    if excluded_city_options:
        _apply_city_exclusions(current_query, excluded_city_options)

    contract_issues = local_loss_issues(parse_text, current_query)
    if not settings.llm_shadow_mode:
        contract_issues.extend(llm_result.unresolved_conditions)
    if llm_result.status == "input_too_long":
        contract_issues.append("слишком длинный запрос")
    audit = contract_audit(parse_text, current_query,
                           before=_search_filter_to_parsed_query(current_search) if editing_search_id and current_search else None,
                           evidence=llm_result.evidence if llm_result.used else local_evidence(parse_text, new_query), issues=contract_issues)
    db.log_event("search_contract_checked", user_id=user.id, chat_id=update.effective_chat.id,
                 search_id=editing_search_id, payload=audit)
    if contract_issues:
        db.save_pending_search(user.id, current_query, "requirements",
                               mode="editing" if editing_search_id else "collecting_new",
                               editing_search_id=editing_search_id)
        db.log_event("search_contract_blocked", user_id=user.id, chat_id=update.effective_chat.id,
                     search_id=editing_search_id, payload=audit)
        condition = str(contract_issues[0])[:180]
        sent_message = await update.message.reply_text(
            f"Не уверен, что правильно понял условие «{condition}». Напиши его иначе или укажи, что оно необязательно.\n\n"
            "Поиск пока не изменён.", reply_markup=build_main_menu_keyboard())
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "search_contract_clarification"})
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "search_contract_clarification")
        return

    unsupported_cities = unsupported_public_beta_cities(current_query)
    if unsupported_cities:
        db.log_event(
            "unsupported_city_requested",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=editing_search_id,
            payload={
                "raw_query": raw_query,
                "cities": unsupported_cities,
                "parsed": _parsed_query_payload(current_query),
            },
        )
        sent_message = await update.message.reply_text(
            UNSUPPORTED_CITY_TEXT,
            reply_markup=build_main_menu_keyboard(),
        )
        _log_bot_message(
            db,
            user.id,
            update.effective_chat.id,
            sent_message,
            {"source": "unsupported_city", "cities": unsupported_cities},
        )
        return

    if _should_default_to_any_rooms(current_query):
        _set_any_rooms_preference(current_query)

    suspicious_budget = _suspicious_rent_budget(current_query, pending_search)
    if suspicious_budget is not None:
        current_query.max_price = None
        parse_payload = {
            "raw_query": raw_query,
            "parsed": _parsed_query_payload(current_query),
            "completed": False,
            "missing_field": "max_price",
            "mode": "editing" if editing_search_id is not None else "collecting",
            "suspicious_budget": suspicious_budget,
        }
        db.save_pending_search(
            user.id,
            current_query,
            "max_price",
            mode="editing" if editing_search_id is not None else ("collecting_new" if pending_search and pending_search.mode == "collecting_new" else "collecting"),
            editing_search_id=editing_search_id,
        )
        db.log_event(
            "parse_result",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=editing_search_id,
            payload=parse_payload,
        )
        _log_parse_done(
            db,
            user.id,
            update.effective_chat.id,
            search_id=editing_search_id,
            payload={**parse_payload, "message_event_id": message_event_id},
        )
        sent_message = await update.message.reply_text(
            _build_suspicious_budget_reply(suspicious_budget),
            reply_markup=build_main_menu_keyboard(),
        )
        _log_bot_message(
            db,
            user.id,
            update.effective_chat.id,
            sent_message,
            {"source": "suspicious_budget_reply", "suspicious_budget": suspicious_budget},
        )
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "suspicious_budget_reply")
        return

    if pending_search is None and editing_search_id is None and not parsed_query_has_signal(current_query):
        db.log_event(
            "parse_result",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            payload={
                "raw_query": raw_query,
                "parsed": _parsed_query_payload(current_query),
                "completed": False,
                "missing_field": "unrecognized",
                "mode": "fallback",
            },
        )
        _log_parse_done(
            db,
            user.id,
            update.effective_chat.id,
            search_id=None,
            payload={
                "message_event_id": message_event_id,
                "raw_query": raw_query,
                "completed": False,
                "missing_field": "unrecognized",
                "mode": "fallback",
            },
        )
        sent_message = await update.message.reply_text(
            UNRECOGNIZED_SEARCH_TEXT,
            reply_markup=build_main_menu_keyboard(),
        )
        _log_bot_message(
            db,
            user.id,
            update.effective_chat.id,
            sent_message,
            {"source": "unrecognized_search_reply"},
        )
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "unrecognized_search_reply")
        return

    missing_field = get_missing_field(current_query)
    parse_payload = {
        "raw_query": raw_query,
        "parsed": _parsed_query_payload(current_query),
        "completed": missing_field is None,
        "missing_field": missing_field,
        "mode": "editing" if editing_search_id is not None else "collecting",
    }

    if missing_field is not None:
        db.save_pending_search(
            user.id,
            current_query,
            missing_field,
            mode="editing" if editing_search_id is not None else ("collecting_new" if pending_search and pending_search.mode == "collecting_new" else "collecting"),
            editing_search_id=editing_search_id,
        )
        db.log_event(
            "parse_result",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=editing_search_id,
            payload=parse_payload,
        )
        _log_parse_done(
            db,
            user.id,
            update.effective_chat.id,
            search_id=editing_search_id,
            payload={**parse_payload, "message_event_id": message_event_id},
        )
        sent_message = await update.message.reply_text(build_partial_reply(pending_search, current_query, missing_field))
        _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "partial_search_reply", "missing_field": missing_field})
        _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "partial_search_reply")
        return

    if editing_search_id is not None:
        current_count, candidate_count, should_guard = _risky_edit_guard_counts(db, editing_search_id, current_query)
    else:
        current_count, candidate_count, should_guard = 0, 0, False

    if editing_search_id is not None and should_guard:
        db.save_pending_search(
            user.id,
            current_query,
            None,
            mode=RISKY_EDIT_PENDING_MODE,
            editing_search_id=editing_search_id,
        )
        db.log_event(
            "risky_edit_guard_triggered",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=editing_search_id,
            payload={
                "raw_query": raw_query,
                "current_auto_count": current_count,
                "candidate_auto_count": candidate_count,
                "parsed": _parsed_query_payload(current_query),
            },
        )
        sent_message = await update.message.reply_text(
            RISKY_EDIT_TEXT,
            reply_markup=build_risky_edit_keyboard(),
        )
        _log_bot_message(
            db,
            user.id,
            update.effective_chat.id,
            sent_message,
            {
                "source": "risky_edit_guard",
                "search_id": editing_search_id,
                "current_auto_count": current_count,
                "candidate_auto_count": candidate_count,
            },
        )
        return

    if editing_search_id is not None:
        search_id, search_event_type = _save_search_update(db, user.id, editing_search_id, current_query)
    else:
        db.deactivate_user_searches(user.id)
        search_id = db.create_search(user.id, current_query)
        search_event_type = "search_created"
    parse_payload["search_id"] = search_id
    db.log_event(
        "parse_result",
        user_id=user.id,
        chat_id=update.effective_chat.id,
        search_id=search_id,
        payload=parse_payload,
    )
    _log_parse_done(
        db,
        user.id,
        update.effective_chat.id,
        search_id=search_id,
        payload={**parse_payload, "message_event_id": message_event_id},
    )
    db.log_event(
        search_event_type,
        user_id=user.id,
        chat_id=update.effective_chat.id,
        search_id=search_id,
        payload={"raw_query": current_query.raw_query, "parsed": _parsed_query_payload(current_query), "contract": audit},
    )
    if feedback_refinement is not None and feedback_refinement.updated_query is not None:
        db.log_event(
            "search_refined_from_feedback",
            user_id=user.id,
            chat_id=update.effective_chat.id,
            search_id=search_id,
            payload={
                "feedback_type": feedback_refinement.feedback_type,
                "changed_fields": feedback_refinement.changed_fields,
                "previous": _parsed_query_payload(feedback_refinement.previous_query),
                "updated": _parsed_query_payload(feedback_refinement.updated_query),
            },
        )
    db.log_event(
        "search_saved",
        user_id=user.id,
        chat_id=update.effective_chat.id,
        search_id=search_id,
        payload={
            "message_event_id": message_event_id,
            "action": "updated" if search_event_type == "search_updated" else "created",
            "raw_query": current_query.raw_query,
            "parsed": _parsed_query_payload(current_query),
        },
    )
    db.set_notifications_enabled(user.id, True)
    db.clear_pending_search(user.id)
    from olly.location_collection import enqueue_query, coverage_text
    enqueue_query(db, current_query)
    coverage = coverage_text(db, current_query)
    if place_resolution.osm:
        coverage += "\nГеография: © OpenStreetMap contributors."
    sent_message = await update.message.reply_text(
        build_search_started_text(current_query, updated=search_event_type == "search_updated") + "\n\n" + coverage,
        reply_markup=build_post_launch_keyboard(),
    )
    _log_bot_message(db, user.id, update.effective_chat.id, sent_message, {"source": "search_started", "search_id": search_id})
    _log_first_reply_sent(db, user.id, update.effective_chat.id, message_event_id, sent_message, "search_started")
    _schedule_initial_backfill(
        context,
        db=db,
        search_id=search_id,
        chat_id=update.effective_chat.id,
        include_previously_shown=search_event_type == "search_created",
    )


async def _reply_after_text_handler_error(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    exc: Exception,
) -> None:
    if not update.message or not update.effective_user or not update.effective_chat:
        return
    db = context.application.bot_data.get("db")
    if isinstance(db, Database):
        db.log_event(
            "text_handler_error",
            user_id=update.effective_user.id,
            chat_id=update.effective_chat.id,
            payload={
                "error_type": type(exc).__name__,
                "text": (update.message.text or "")[:500],
            },
        )
    sent_message = await update.message.reply_text(
        UNRECOGNIZED_SEARCH_TEXT,
        reply_markup=build_main_menu_keyboard(),
    )
    if isinstance(db, Database):
        _log_bot_message(
            db,
            update.effective_user.id,
            update.effective_chat.id,
            sent_message,
            {"source": "text_handler_error_fallback", "error_type": type(exc).__name__},
        )


async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await _allow_customer_request(update, context):
        return

    if not await _require_private_chat(update):
        return

    if not update.callback_query or not update.effective_user:
        return

    started_at = time.perf_counter()
    query = update.callback_query
    await _answer_callback_safely(query)
    answered_at = time.perf_counter()

    db: Database = context.application.bot_data["db"]
    db.set_telegram_blocked(update.effective_user.id, False)
    pending_search = db.get_pending_search(update.effective_user.id)
    chat_id = update.effective_chat.id if update.effective_chat else None
    callback_data = query.data or ""
    listing_id = _extract_listing_id_from_callback(callback_data)
    inferred_search_id = (
        db.find_latest_sent_search_id_for_user_listing(update.effective_user.id, listing_id)
        if listing_id is not None
        else None
    )
    db.log_event(
        "button_clicked",
        user_id=update.effective_user.id,
        chat_id=chat_id,
        search_id=inferred_search_id,
        listing_id=listing_id,
        telegram_message_id=getattr(query.message, "message_id", None),
        payload={
            "callback_data": callback_data,
            "answer_ms": round((answered_at - started_at) * 1000),
        },
    )

    if callback_data.startswith(SUBSCRIBE_CALLBACK_PREFIX):
        plan_id = callback_data.split(":", 1)[1]
        await _send_subscription_invoice(query, context, plan_id)
        return

    if callback_data == VIEW_TARIFFS_CALLBACK_DATA:
        if query.message:
            sent_message = await query.message.reply_text(
                START_TARIFFS_TEXT,
                reply_markup=build_subscribe_keyboard(),
            )
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "start_trial_notice_tariffs"})
        return

    if callback_data == SUPPORT_CALLBACK_DATA:
        if query.message and chat_id is not None:
            db.start_support_request(update.effective_user.id, chat_id)
            sent_message = await query.message.reply_text(
                SUPPORT_PROMPT_TEXT,
                reply_markup=build_main_menu_keyboard(),
            )
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "support_inline_button"})
        return

    if callback_data == "new_search":
        if chat_id is not None and query.message is not None:
            db.clear_support_request(update.effective_user.id)
            db.save_pending_search(update.effective_user.id, ParsedQuery(), "city", mode="collecting_new")
            sent_message = await query.message.reply_text(
                NEW_SEARCH_TEXT,
                reply_markup=build_main_menu_keyboard(),
            )
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "new_search_inline"})
        return

    if callback_data in {RISKY_EDIT_APPLY_CALLBACK, RISKY_EDIT_REVERT_CALLBACK}:
        await _handle_risky_edit_callback(
            query,
            context,
            db=db,
            pending_search=pending_search,
            user_id=update.effective_user.id,
            chat_id=chat_id,
            callback_data=callback_data,
        )
        return

    if callback_data.startswith("show_more:"):
        source, search_id = _extract_show_more_callback(callback_data)
        db.log_event(
            "show_more_clicked",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(query.message, "message_id", None),
            payload={"callback_data": callback_data, "source": source},
        )
        if source == "compromise":
            db.log_event(
                "compromise_prompt_clicked",
                user_id=update.effective_user.id,
                chat_id=chat_id,
                search_id=search_id,
                telegram_message_id=getattr(query.message, "message_id", None),
                payload={"callback_data": callback_data, "action": "show_variants"},
            )
        if source is None or search_id is None or chat_id is None:
            if query.message is not None:
                sent_message = await query.message.reply_text(
                    "✨ Эта кнопка уже неактуальна.\n\nЯ продолжу искать новые варианты по твоему запросу."
                )
                _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "show_more_bad_callback"})
            return
        await send_more_listings(
            db,
            context.application.bot,
            search_id=search_id,
            chat_id=chat_id,
            user_id=update.effective_user.id,
            source=source,
        )
        return

    if callback_data.startswith("compromise_wait:"):
        search_id = _extract_search_id_callback(callback_data)
        db.log_event(
            "compromise_prompt_clicked",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=search_id,
            telegram_message_id=getattr(query.message, "message_id", None),
            payload={"callback_data": callback_data, "action": "wait_exact"},
        )
        if search_id is not None and chat_id is not None:
            await confirm_wait_for_exact_matches(
                db,
                context.application.bot,
                user_id=update.effective_user.id,
                chat_id=chat_id,
                search_id=search_id,
            )
        return

    if query.data == "edit_search":
        current_search = db.get_current_search_filter(update.effective_user.id)
        if current_search is None:
            sent_message = await query.message.reply_text("✨ Пока нечего менять.\n\nСначала создай поиск.")
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "edit_search_no_search"})
            return
        db.save_pending_search(
            update.effective_user.id,
            _search_filter_to_parsed_query(current_search),
            None,
            mode="editing",
            editing_search_id=current_search.id,
        )
        sent_message = await query.message.reply_text(
            "✨ Напиши, что изменить.\n\n"
            "Например: до 8000, добавь Яффо или только без агента."
        )
        _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "edit_search", "search_id": current_search.id})
        return

    if query.data == "pause_notifications":
        current_search = db.get_current_search_filter(update.effective_user.id)
        if current_search is None:
            sent_message = await query.message.reply_text("✨ Сейчас у тебя нет поиска, который можно поставить на паузу.")
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "pause_no_search"})
            db.log_event(
                "button_latency",
                user_id=update.effective_user.id,
                chat_id=chat_id,
                payload={
                    "source": "pause_button_no_search",
                    "callback_data": callback_data,
                    "answer_ms": round((answered_at - started_at) * 1000),
                    "total_ms": round((time.perf_counter() - started_at) * 1000),
                },
            )
            return
        db.set_search_active(current_search.id, False)
        db.clear_pending_search(update.effective_user.id)
        canceled = _cancel_initial_backfill(
            context,
            db=db,
            search_id=current_search.id,
            user_id=update.effective_user.id,
            chat_id=chat_id,
            source="pause_button",
        )
        db_done_at = time.perf_counter()
        db.log_event(
            "search_paused",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=current_search.id,
            payload={"source": "pause_button", "backfill_cancel_requested": canceled},
        )
        sent_message = await query.message.reply_text(
            "✨ Ок, поставил поиск на паузу.\n\n"
            "Квартира нашлась? Если да, поздравляю 🎉\n\n"
            "Новые варианты пока не присылаю.\n"
            "Ты всегда можешь просто написать мне новый запрос, и мы продолжим.",
            reply_markup=build_paused_keyboard(),
        )
        reply_done_at = time.perf_counter()
        _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "pause_button", "search_id": current_search.id})
        db.log_event(
            "button_latency",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=current_search.id,
            payload={
                "source": "pause_button",
                "callback_data": callback_data,
                "answer_ms": round((answered_at - started_at) * 1000),
                "db_ms": round((db_done_at - answered_at) * 1000),
                "reply_ms": round((reply_done_at - db_done_at) * 1000),
                "total_ms": round((reply_done_at - started_at) * 1000),
                "backfill_cancel_requested": canceled,
            },
        )
        return

    if query.data == "resume_search":
        current_search = db.get_current_search_filter(update.effective_user.id)
        if current_search is None:
            sent_message = await query.message.reply_text("✨ Сейчас нечего возобновлять.\n\nПросто пришли новый запрос.")
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "resume_no_search"})
            return
        db.set_search_active(current_search.id, True)
        db.set_notifications_enabled(update.effective_user.id, True)
        db.log_event(
            "search_resumed",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=current_search.id,
            payload={"source": "resume_button"},
        )
        sent_message = await query.message.reply_text(
            "✨ Готово, снова ищу подходящие варианты.",
            reply_markup=build_post_launch_keyboard(),
        )
        _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "resume_button", "search_id": current_search.id})
        return

    if callback_data.startswith(("reject_listing:", "restore_listing:")) and inferred_search_id is None:
        # Callback payloads can be forged by clients; possession of an id is not authorization.
        if query.message is not None:
            sent_message = await query.message.reply_text("✨ Эта карточка недоступна. Открой вариант из своего поиска.")
            _log_bot_message(db, update.effective_user.id, chat_id, sent_message, {"source": "listing_callback_denied"})
        return

    if query.data.startswith("reject_listing:"):
        if listing_id is not None:
            db.mark_listing_rejected_by_user(update.effective_user.id, listing_id)
            await _mark_listing_card_rejected(query, db, listing_id)
        else:
            await query.edit_message_reply_markup(reply_markup=None)
        db.log_event(
            "listing_rejected_by_user",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=inferred_search_id,
            listing_id=listing_id,
            telegram_message_id=getattr(query.message, "message_id", None),
            payload={"callback_data": callback_data},
        )
        if inferred_search_id is not None and chat_id is not None and query.message is not None:
            await _maybe_send_reject_burst_prompt(
                query,
                db,
                user_id=update.effective_user.id,
                chat_id=chat_id,
                search_id=inferred_search_id,
            )
        return

    if query.data.startswith("restore_listing:"):
        if listing_id is not None:
            db.clear_listing_rejection(update.effective_user.id, listing_id)
            await _restore_listing_card(query, db, listing_id)
        db.log_event(
            "listing_rejection_restored",
            user_id=update.effective_user.id,
            chat_id=chat_id,
            search_id=inferred_search_id,
            listing_id=listing_id,
            telegram_message_id=getattr(query.message, "message_id", None),
            payload={"callback_data": callback_data},
        )
        return


async def _handle_risky_edit_callback(
    query,
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    pending_search: PendingSearch | None,
    user_id: int,
    chat_id: int | None,
    callback_data: str,
) -> None:
    if query.message is None or chat_id is None:
        return
    if pending_search is None or pending_search.mode != RISKY_EDIT_PENDING_MODE or pending_search.editing_search_id is None:
        sent_message = await query.message.reply_text("🛎 Эти параметры уже неактуальны.\n\nМожешь изменить запрос заново.")
        _log_bot_message(db, user_id, chat_id, sent_message, {"source": "risky_edit_stale_callback"})
        return

    search_id = pending_search.editing_search_id
    if callback_data == RISKY_EDIT_REVERT_CALLBACK:
        db.clear_pending_search(user_id)
        db.log_event(
            "risky_edit_reverted",
            user_id=user_id,
            chat_id=chat_id,
            search_id=search_id,
            payload={"source": "callback"},
        )
        sent_message = await query.message.reply_text("🛎 Ок, вернул как было. Продолжаю искать по прежнему запросу.")
        _log_bot_message(db, user_id, chat_id, sent_message, {"source": "risky_edit_reverted", "search_id": search_id})
        return

    candidate_query = _pending_to_parsed_query(pending_search)
    _save_search_update(db, user_id, search_id, candidate_query)
    db.clear_pending_search(user_id)
    db.log_event(
        "risky_edit_applied",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload={"source": "callback", "parsed": _parsed_query_payload(candidate_query)},
    )
    sent_message = await query.message.reply_text(
        build_search_started_text(candidate_query, updated=True),
        reply_markup=build_post_launch_keyboard(),
    )
    _log_bot_message(db, user_id, chat_id, sent_message, {"source": "risky_edit_applied", "search_id": search_id})
    _schedule_initial_backfill_for_application(
        context.application,
        db=db,
        search_id=search_id,
        chat_id=chat_id,
        include_previously_shown=False,
        source="risky_edit_applied",
        cancel_existing=True,
    )


async def _answer_callback_safely(query) -> None:
    try:
        await query.answer()
    except (BadRequest, TimedOut):
        return


async def _maybe_send_reject_burst_prompt(query, db: Database, *, user_id: int, chat_id: int, search_id: int) -> None:
    rejection_count = db.recent_rejection_count_for_search(
        user_id,
        search_id,
        window_seconds=REJECT_BURST_WINDOW_SECONDS,
    )
    if rejection_count < REJECT_BURST_THRESHOLD:
        return
    if db.has_recent_reject_burst_prompt(
        user_id,
        search_id,
        cooldown_minutes=REJECT_BURST_PROMPT_COOLDOWN_MINUTES,
    ):
        return

    search = db.get_search_row(search_id)
    prompt = _build_reject_burst_prompt(search)
    sent_message = await query.message.reply_text(prompt, reply_markup=build_post_launch_keyboard())
    _log_bot_message(
        db,
        user_id,
        chat_id,
        sent_message,
        {
            "source": "reject_burst_prompt",
            "search_id": search_id,
            "rejection_count": rejection_count,
            "window_seconds": REJECT_BURST_WINDOW_SECONDS,
        },
    )
    db.log_event(
        "reject_burst_prompt_sent",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        telegram_message_id=getattr(sent_message, "message_id", None),
        payload={
            "rejection_count": rejection_count,
            "window_seconds": REJECT_BURST_WINDOW_SECONDS,
            "cooldown_minutes": REJECT_BURST_PROMPT_COOLDOWN_MINUTES,
        },
    )


def _build_reject_burst_prompt(search) -> str:
    district = _row_value(search, "neighborhood") or _row_value(search, "district") or _first_serialized_value(_row_value(search, "district_options"))
    city = _row_value(search, "city") or _first_serialized_value(_row_value(search, "city_options")) or "локация"
    min_price = _row_value(search, "min_price")
    price = _row_value(search, "max_price")
    housing_type = _row_value(search, "housing_type")

    questions = []
    if district:
        questions.append(f"Строго {district}?")
    elif city:
        questions.append(f"Строго {city}?")
    if min_price and price:
        questions.append(f"Строго от {format_price(min_price)} до {format_price(price)}?")
    elif min_price:
        questions.append(f"Строго от {format_price(min_price)}?")
    elif price:
        questions.append(f"Строго до {format_price(price)}?")
    if housing_type != "room":
        questions.append("Только отдельная квартира?")
    if not questions:
        questions = ["Что сделать строже?", "Что точно не присылать?"]

    return (
        "Похоже, эти варианты не подходят.\n\n"
        "Уточним поиск?\n"
        + "\n".join(f"• {question}" for question in questions[:4])
        + "\n\nОтветь одним сообщением, например: "
        "«минимум 4 комнаты», «только отдельная квартира», «строго Яффо» или «до 6500»."
    )


def _row_value(row, key: str):
    if row is None:
        return None
    try:
        if hasattr(row, "keys") and key not in row.keys():
            return None
        return row[key]
    except (KeyError, IndexError, TypeError):
        return None


def _first_serialized_value(value: object) -> str | None:
    values = deserialize_list(value if isinstance(value, str) else None)
    return values[0] if values else None


async def admin_reply_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return

    admin_chat_id = _get_admin_chat_id(context)
    if admin_chat_id is None:
        await update.message.reply_text("✨ OLLY_ADMIN_CHAT_ID не настроен.")
        return
    if update.effective_user.id != admin_chat_id:
        await update.message.reply_text("✨ Эта команда доступна только администратору.")
        return
    if len(context.args) < 2:
        await update.message.reply_text("✨ Формат: /reply <telegram_user_id> <текст ответа>")
        return

    try:
        telegram_user_id = int(context.args[0])
    except ValueError:
        await update.message.reply_text("✨ telegram_user_id должен быть числом.")
        return

    reply_text = " ".join(context.args[1:]).strip()
    db: Database = context.application.bot_data["db"]
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        await update.message.reply_text("✨ Пользователь не найден в базе.")
        return

    await context.application.bot.send_message(chat_id=user_profile.chat_id, text=reply_text)
    db.create_support_message(
        telegram_user_id=user_profile.telegram_user_id,
        chat_id=user_profile.chat_id,
        username=user_profile.username,
        first_name=user_profile.first_name,
        direction="admin",
        message_text=reply_text,
    )
    await update.message.reply_text("✨ Ответ отправлен.")


async def admin_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_user_id = await _parse_admin_user_command(update, context, "/user <telegram_user_id>")
    if telegram_user_id is None:
        return

    db: Database = context.application.bot_data["db"]
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        await update.message.reply_text("✨ Пользователь не найден в базе.")
        return

    searches = db.list_user_searches(telegram_user_id)
    lines = [
        "✨ Пользователь:",
        f"user_id: {user_profile.telegram_user_id}",
        f"chat_id: {user_profile.chat_id}",
        f"user: {user_profile.first_name or 'без имени'} (@{user_profile.username or 'без username'})",
        f"уведомления: {'включены' if user_profile.notifications_enabled else 'выключены'}",
        f"активных поисков: {len(searches)}",
    ]
    for search in searches[:5]:
        lines.append(
            f"- #{search['id']}: {_format_admin_search_summary(search)}"
        )
    await update.message.reply_text("\n".join(lines))


async def admin_users_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_chat:
        return
    if not _is_admin_chat(context, update.effective_chat.id):
        await update.message.reply_text("✨ Эта команда доступна только администратору.")
        return

    limit = _parse_optional_positive_int(context.args[0], default=20, max_value=50) if context.args else 20
    db: Database = context.application.bot_data["db"]
    users = db.list_admin_user_summaries(limit=limit)
    if not users:
        await update.message.reply_text("✨ Пользователей пока нет.")
        return

    lines = [f"✨ Пользователи: {len(users)} последних"]
    for user in users:
        username = f"@{user['username']}" if user["username"] else "без username"
        name = user["first_name"] or "без имени"
        notifications = "вкл" if user["notifications_enabled"] else "выкл"
        lines.append(
            f"- {user['telegram_user_id']} | {name} ({username}) | "
            f"уведомления: {notifications} | "
            f"поиски: {user['active_searches_count'] or 0}/{user['searches_count'] or 0} | "
            f"отправлено: {user['sent_count'] or 0} | "
            f"не подошло: {user['rejected_count'] or 0} | "
            f"последнее: {user['last_event_at'] or user['created_at'] or '-'}"
        )
    await update.message.reply_text("\n".join(lines))


async def admin_journey_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_user_id = await _parse_admin_user_command(update, context, "/journey <telegram_user_id>")
    if telegram_user_id is None:
        return

    db: Database = context.application.bot_data["db"]
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        await update.message.reply_text("✨ Пользователь не найден в базе.")
        return

    events = db.list_user_journey_events(telegram_user_id, limit=20)
    if not events:
        await update.message.reply_text("✨ У этого пользователя пока нет событий пути.")
        return

    lines = [f"✨ Путь пользователя {telegram_user_id}:"]
    for event in reversed(events):
        lines.append(f"- {event['created_at']} · {_format_admin_journey_event(event)}")
    await update.message.reply_text(_truncate_admin_message("\n".join(lines)))


async def admin_stop_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_user_id = await _parse_admin_user_command(update, context, "/stop_user <telegram_user_id>")
    if telegram_user_id is None:
        return

    db: Database = context.application.bot_data["db"]
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        await update.message.reply_text("✨ Пользователь не найден в базе.")
        return

    db.set_notifications_enabled(telegram_user_id, False)
    db.log_event(
        "user_notifications_disabled_by_admin",
        user_id=telegram_user_id,
        chat_id=user_profile.chat_id,
        payload={"admin_chat_id": update.effective_chat.id if update.effective_chat else None},
    )
    await update.message.reply_text(
        "✨ Остановила уведомления для пользователя.\n\n"
        f"user_id: {telegram_user_id}\n"
        "Его поиск сохранен, но новые варианты не будут отправляться, пока ты не включишь обратно."
    )


async def admin_start_user_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    telegram_user_id = await _parse_admin_user_command(update, context, "/start_user <telegram_user_id>")
    if telegram_user_id is None:
        return

    db: Database = context.application.bot_data["db"]
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        await update.message.reply_text("✨ Пользователь не найден в базе.")
        return

    db.set_notifications_enabled(telegram_user_id, True)
    db.log_event(
        "user_notifications_enabled_by_admin",
        user_id=telegram_user_id,
        chat_id=user_profile.chat_id,
        payload={"admin_chat_id": update.effective_chat.id if update.effective_chat else None},
    )
    await update.message.reply_text(
        "✨ Включила уведомления для пользователя.\n\n"
        f"user_id: {telegram_user_id}"
    )


async def _handle_support_chat_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    db: Database,
) -> bool:
    support_chat_id = _get_support_chat_id(context)
    if support_chat_id is None or update.effective_chat.id != support_chat_id:
        return False
    if not update.message or not update.message.reply_to_message or not update.message.text:
        return True

    support_thread = db.get_support_thread(support_chat_id, update.message.reply_to_message.message_id)
    if support_thread is None:
        await update.message.reply_text("✨ Не нашёл клиента для этого сообщения.\n\nОтветь reply'ем на запрос от бота.")
        return True

    await context.application.bot.send_message(
        chat_id=support_thread["user_chat_id"],
        text=update.message.text,
    )
    user_profile = db.get_user_profile(support_thread["user_id"])
    db.create_support_message(
        telegram_user_id=support_thread["user_id"],
        chat_id=support_thread["user_chat_id"],
        username=user_profile.username if user_profile else None,
        first_name=user_profile.first_name if user_profile else None,
        direction="admin",
        message_text=update.message.text,
    )
    await update.message.reply_text("✨ Ответ отправлен клиенту.")
    return True


async def _notify_admin_about_help_request(
    context: ContextTypes.DEFAULT_TYPE,
    telegram_user_id: int,
    chat_id: int,
    username: str | None,
    first_name: str | None,
) -> None:
    admin_chat_id = _get_admin_chat_id(context)
    support_chat_id = _get_support_chat_id(context)
    target_chat_id = support_chat_id or admin_chat_id
    if target_chat_id is None:
        return

    sent_message = await context.application.bot.send_message(
        chat_id=target_chat_id,
        text=(
            "✨ Пользователь открыл /help.\n\n"
            f"{_format_support_user(telegram_user_id, chat_id, username, first_name)}\n\n"
            "Ответить: reply на это сообщение."
        ),
    )
    if support_chat_id is not None:
        db: Database = context.application.bot_data["db"]
        db.save_support_thread(support_chat_id, sent_message.message_id, telegram_user_id, chat_id)


async def _notify_admin_about_support_message(
    context: ContextTypes.DEFAULT_TYPE,
    telegram_user_id: int,
    chat_id: int,
    username: str | None,
    first_name: str | None,
    message_text: str,
) -> None:
    admin_chat_id = _get_admin_chat_id(context)
    support_chat_id = _get_support_chat_id(context)
    target_chat_id = support_chat_id or admin_chat_id
    if target_chat_id is None:
        return

    subject = "❗️ Проблема с оплатой" if _looks_like_payment_support_message(message_text) else "✨ Новое сообщение в службу заботы"
    sent_message = await context.application.bot.send_message(
        chat_id=target_chat_id,
        text=(
            f"{subject}.\n\n"
            f"{_format_support_user(telegram_user_id, chat_id, username, first_name)}\n\n"
            f"{message_text}\n\n"
            "Ответить: reply на это сообщение."
        ),
    )
    if support_chat_id is not None:
        db: Database = context.application.bot_data["db"]
        db.save_support_thread(support_chat_id, sent_message.message_id, telegram_user_id, chat_id)


async def _notify_ops_about_security_probe(
    context: ContextTypes.DEFAULT_TYPE,
    *,
    db: Database,
    telegram_user_id: int,
    chat_id: int,
    username: str | None,
    first_name: str | None,
    raw_query: str,
    sanitized_query: str,
    labels: list[str],
    action: str,
) -> None:
    admin_chat_id = _get_admin_chat_id(context)
    support_chat_id = _get_support_chat_id(context)
    target_chat_id = support_chat_id or admin_chat_id
    if target_chat_id is None:
        db.log_event(
            "security_probe_alert_skipped",
            user_id=telegram_user_id,
            chat_id=chat_id,
            payload={"reason": "no_ops_chat", "labels": labels, "action": action},
        )
        return

    text = (
        "⚠️ Olly security probe\n\n"
        f"{_format_support_user(telegram_user_id, chat_id, username, first_name)}\n\n"
        f"labels: {', '.join(labels)}\n"
        f"action: {action}\n"
        f"raw: {_trim_admin_text(raw_query, limit=500)}\n"
        f"sanitized: {_trim_admin_text(sanitized_query, limit=500)}"
    )
    try:
        sent_message = await context.application.bot.send_message(chat_id=target_chat_id, text=text)
    except Exception as exc:
        db.log_event(
            "security_probe_alert_failed",
            user_id=telegram_user_id,
            chat_id=chat_id,
            payload={
                "target_chat_id": target_chat_id,
                "labels": labels,
                "action": action,
                "error": type(exc).__name__,
            },
        )
        return

    db.log_event(
        "security_probe_alert_sent",
        user_id=telegram_user_id,
        chat_id=chat_id,
        telegram_message_id=getattr(sent_message, "message_id", None),
        payload={"target_chat_id": target_chat_id, "labels": labels, "action": action},
    )


def _looks_like_payment_support_message(message_text: str) -> bool:
    return re.search(r"оплат|плат[её]ж|stars?|star|зв[её]зд|списал|списан|тариф|доступ", message_text, re.IGNORECASE) is not None


def _get_admin_chat_id(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    admin_chat_id = context.application.bot_data.get("admin_chat_id")
    if admin_chat_id is not None:
        return int(admin_chat_id)
    settings = load_settings()
    context.application.bot_data["admin_chat_id"] = settings.admin_chat_id
    return settings.admin_chat_id


def _get_support_chat_id(context: ContextTypes.DEFAULT_TYPE) -> int | None:
    support_chat_id = context.application.bot_data.get("support_chat_id")
    if support_chat_id is not None:
        return int(support_chat_id)
    settings = load_settings()
    context.application.bot_data["support_chat_id"] = settings.support_chat_id
    return settings.support_chat_id


def _is_admin_chat(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> bool:
    return chat_id in {
        value
        for value in (_get_admin_chat_id(context), _get_support_chat_id(context))
        if value is not None
    }


async def _parse_admin_user_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    usage: str,
) -> int | None:
    if not update.message or not update.effective_chat:
        return None
    if not _is_admin_chat(context, update.effective_chat.id):
        await update.message.reply_text("✨ Эта команда доступна только администратору.")
        return None
    if len(context.args) != 1:
        await update.message.reply_text(f"✨ Формат: {usage}")
        return None
    try:
        return int(context.args[0])
    except ValueError:
        await update.message.reply_text("✨ telegram_user_id должен быть числом.")
        return None


def _format_admin_search_summary(search) -> str:
    parts = []
    if search["city"]:
        parts.append(str(search["city"]))
    if search["district"]:
        parts.append(str(search["district"]))
    if "min_price" in search.keys() and search["min_price"] and search["max_price"]:
        parts.append(f"от {search['min_price']} до {search['max_price']}")
    elif "min_price" in search.keys() and search["min_price"]:
        parts.append(f"от {search['min_price']}")
    elif search["max_price"]:
        parts.append(f"до {search['max_price']}")
    if search["rooms"]:
        parts.append(f"{search['rooms']} комн.")
    if search["no_broker"]:
        parts.append("без агента")
    return ", ".join(parts) or (search["raw_query"] or "без деталей")


def _format_admin_journey_event(event) -> str:
    payload = _load_event_payload(event["payload_json"])
    event_type = event["event_type"]
    if event_type == "user_message_received":
        return f"написал: {_trim_admin_text(payload.get('text'))}"
    if event_type == "parse_result":
        parsed = payload.get("parsed") if isinstance(payload.get("parsed"), dict) else {}
        city = parsed.get("city") or parsed.get("city_options") or "-"
        min_price = parsed.get("min_price")
        max_price = parsed.get("max_price")
        if min_price and max_price:
            price = f"от {min_price} до {max_price}"
        elif min_price:
            price = f"от {min_price}"
        else:
            price = max_price or "-"
        rooms = parsed.get("rooms") or parsed.get("rooms_options") or "-"
        status = "готово" if payload.get("completed") else "ждет уточнение"
        return f"понял запрос ({status}): город {city}, бюджет {price}, комнаты {rooms}"
    if event_type in {"search_created", "search_updated"}:
        return f"{event_type.replace('_', ' ')}: {_trim_admin_text(payload.get('raw_query'))}"
    if event_type == "search_paused":
        return "поиск поставлен на паузу"
    if event_type == "search_resumed":
        return "поиск возобновлен"
    if event_type == "listing_sent":
        source = payload.get("source") or event["listing_source"] or "-"
        title = event["listing_title"] or "-"
        details = _format_admin_listing_details(event)
        suffix = f" · {details}" if details else ""
        return f"отправлена квартира: {source} · {_trim_admin_text(title, limit=80)}{suffix}"
    if event_type == "listing_rejected_by_user":
        return f"нажал Не подходит: {event['listing_url'] or event['listing_external_id'] or '-'}"
    if event_type == "button_clicked":
        return f"нажал кнопку: {payload.get('callback_data') or '-'}"
    if event_type == "support_message_received":
        return f"написал в поддержку: {_trim_admin_text(payload.get('text'))}"
    return event_type.replace("_", " ")


def _load_event_payload(payload_json: str | None) -> dict:
    if not payload_json:
        return {}
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _format_admin_listing_details(event) -> str:
    parts: list[str] = []
    if _row_has_key(event, "listing_price") and event["listing_price"]:
        parts.append(f"{event['listing_price']} ₪")
    if _row_has_key(event, "listing_rooms") and event["listing_rooms"] is not None:
        parts.append(f"{event['listing_rooms']:g} комн.")
    if _row_has_key(event, "listing_bedrooms") and event["listing_bedrooms"] is not None:
        parts.append(f"{event['listing_bedrooms']:g} спальн.")
    return ", ".join(parts)


def _row_has_key(row, key: str) -> bool:
    return key in row.keys() if hasattr(row, "keys") else False


def _parse_optional_positive_int(value: str, *, default: int, max_value: int) -> int:
    try:
        parsed = int(value)
    except ValueError:
        return default
    return max(1, min(parsed, max_value))


def _trim_admin_text(value: object, limit: int = 120) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text or "-"
    return text[:limit].rstrip() + "..."


def _truncate_admin_message(text: str, limit: int = 3900) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n..."


def _format_support_user(
    telegram_user_id: int,
    chat_id: int,
    username: str | None,
    first_name: str | None,
) -> str:
    username_text = f"@{username}" if username else "без username"
    first_name_text = first_name or "без имени"
    return (
        f"user_id: {telegram_user_id}\n"
        f"chat_id: {chat_id}\n"
        f"user: {first_name_text} ({username_text})"
    )


def _pending_to_parsed_query(pending_search: PendingSearch) -> ParsedQuery:
    return ParsedQuery(
        raw_query=pending_search.raw_query,
        city=pending_search.city,
        city_options=pending_search.city_options,
        district=pending_search.district,
        district_options=pending_search.district_options,
        neighborhood=pending_search.neighborhood,
        neighborhood_options=pending_search.neighborhood_options,
        location_city_id=pending_search.location_city_id,
        location_district_id=pending_search.location_district_id,
        location_neighborhood_id=pending_search.location_neighborhood_id,
        preferred_city_options=pending_search.preferred_city_options,
        preferred_district_options=pending_search.preferred_district_options,
        preferred_neighborhood_options=pending_search.preferred_neighborhood_options,
        preferred_location_city_ids=pending_search.preferred_location_city_ids,
        preferred_location_district_ids=pending_search.preferred_location_district_ids,
        preferred_location_neighborhood_ids=pending_search.preferred_location_neighborhood_ids,
        min_price=pending_search.min_price,
        max_price=pending_search.max_price,
        rooms=pending_search.rooms,
        rooms_options=pending_search.rooms_options,
        rooms_min=pending_search.rooms_min,
        rooms_max=pending_search.rooms_max,
        area_min_sqm=pending_search.area_min_sqm,
        housing_type=pending_search.housing_type,
        lease_type=pending_search.lease_type,
        no_broker=pending_search.no_broker,
        pets_allowed=pending_search.pets_allowed,
        balcony=pending_search.balcony,
        furniture=pending_search.furniture,
        elevator=pending_search.elevator,
        parking=pending_search.parking,
        mamad=pending_search.mamad,
        entry_date=pending_search.entry_date,
        important_preferences=pending_search.important_preferences,
        nice_to_have_preferences=pending_search.nice_to_have_preferences,
        free_text_preferences=pending_search.free_text_preferences,
    )


def _save_search_update(db: Database, user_id: int, search_id: int, parsed_query: ParsedQuery) -> tuple[int, str]:
    db.update_search_filter(search_id, parsed_query)
    db.set_search_active(search_id, True)
    db.set_notifications_enabled(user_id, True)
    return search_id, "search_updated"


def _risky_edit_guard_counts(db: Database, search_id: int, candidate_query: ParsedQuery) -> tuple[int, int, bool]:
    candidate_count = _dry_run_auto_backfill_count_for_query(db, search_id, candidate_query)
    current_count = _dry_run_auto_backfill_count_for_search(db, search_id)
    if current_count == 0 and candidate_count == 0 and not _has_recent_backfill_listings(db):
        return current_count, candidate_count, False
    return current_count, candidate_count, _should_guard_risky_edit(current_count, candidate_count)


def _should_guard_risky_edit(current_count: int, candidate_count: int) -> bool:
    if candidate_count < RISKY_EDIT_MIN_OPTIONS:
        return True
    return (
        current_count >= RISKY_EDIT_STRONG_DROP_MIN_BEFORE
        and candidate_count <= int(current_count * RISKY_EDIT_STRONG_DROP_RATIO)
    )


def _dry_run_auto_backfill_count_for_search(db: Database, search_id: int) -> int:
    search = db.get_search_row(search_id)
    if search is None:
        return 0
    return len(_collect_more_candidates(db, search, "backfill"))


def _dry_run_auto_backfill_count_for_query(db: Database, search_id: int, parsed_query: ParsedQuery) -> int:
    search = db.get_search_row(search_id)
    if search is None:
        return 0
    candidate = _search_row_from_parsed_query(search, parsed_query)
    return len(_collect_more_candidates(db, candidate, "backfill"))


def _has_recent_backfill_listings(db: Database) -> bool:
    return bool(db.list_recent_listings(BACKFILL_FRESH_DAYS, limit=1, older_live_only=True))


def _search_row_from_parsed_query(search, parsed_query: ParsedQuery) -> dict[str, object]:
    return {
        "id": search["id"],
        "user_id": search["user_id"],
        "raw_query": parsed_query.raw_query,
        "city": parsed_query.city,
        "city_options": serialize_list(parsed_query.city_options),
        "district": parsed_query.district,
        "district_options": serialize_list(parsed_query.district_options),
        "neighborhood": parsed_query.neighborhood,
        "neighborhood_options": serialize_list(parsed_query.neighborhood_options),
        "location_city_id": parsed_query.location_city_id,
        "location_district_id": parsed_query.location_district_id,
        "location_neighborhood_id": parsed_query.location_neighborhood_id,
        "preferred_city_options": serialize_list(parsed_query.preferred_city_options),
        "preferred_district_options": serialize_list(parsed_query.preferred_district_options),
        "preferred_neighborhood_options": serialize_list(parsed_query.preferred_neighborhood_options),
        "preferred_location_city_ids": serialize_list(parsed_query.preferred_location_city_ids),
        "preferred_location_district_ids": serialize_list(parsed_query.preferred_location_district_ids),
        "preferred_location_neighborhood_ids": serialize_list(parsed_query.preferred_location_neighborhood_ids),
        "min_price": parsed_query.min_price,
        "max_price": parsed_query.max_price,
        "rooms": parsed_query.rooms,
        "rooms_options": serialize_float_list(parsed_query.rooms_options),
        "rooms_min": parsed_query.rooms_min,
        "rooms_max": parsed_query.rooms_max,
        "area_min_sqm": parsed_query.area_min_sqm,
        "housing_type": parsed_query.housing_type,
        "lease_type": parsed_query.lease_type,
        "no_broker": int(parsed_query.no_broker),
        "pets_allowed": int(parsed_query.pets_allowed),
        "balcony": int(parsed_query.balcony),
        "furniture": int(parsed_query.furniture),
        "elevator": int(parsed_query.elevator),
        "parking": int(parsed_query.parking),
        "mamad": int(parsed_query.mamad),
        "entry_date": parsed_query.entry_date,
        "important_preferences": serialize_list(parsed_query.important_preferences),
        "nice_to_have_preferences": serialize_list(parsed_query.nice_to_have_preferences),
        "free_text_preferences": parsed_query.free_text_preferences,
        "is_active": search["is_active"],
        "backfill_needed": search["backfill_needed"],
        "backfill_completed_at": search["backfill_completed_at"],
    }


def _search_filter_to_parsed_query(search_filter: SearchFilter) -> ParsedQuery:
    return ParsedQuery(
        raw_query=search_filter.raw_query,
        city=search_filter.city,
        city_options=search_filter.city_options,
        district=search_filter.district,
        district_options=search_filter.district_options,
        neighborhood=search_filter.neighborhood,
        neighborhood_options=search_filter.neighborhood_options,
        location_city_id=search_filter.location_city_id,
        location_district_id=search_filter.location_district_id,
        location_neighborhood_id=search_filter.location_neighborhood_id,
        preferred_city_options=search_filter.preferred_city_options,
        preferred_district_options=search_filter.preferred_district_options,
        preferred_neighborhood_options=search_filter.preferred_neighborhood_options,
        preferred_location_city_ids=search_filter.preferred_location_city_ids,
        preferred_location_district_ids=search_filter.preferred_location_district_ids,
        preferred_location_neighborhood_ids=search_filter.preferred_location_neighborhood_ids,
        min_price=search_filter.min_price,
        max_price=search_filter.max_price,
        rooms=search_filter.rooms,
        rooms_options=search_filter.rooms_options,
        rooms_min=search_filter.rooms_min,
        rooms_max=search_filter.rooms_max,
        area_min_sqm=search_filter.area_min_sqm,
        housing_type=search_filter.housing_type,
        lease_type=search_filter.lease_type,
        no_broker=search_filter.no_broker,
        pets_allowed=search_filter.pets_allowed,
        balcony=search_filter.balcony,
        furniture=search_filter.furniture,
        elevator=search_filter.elevator,
        parking=search_filter.parking,
        mamad=search_filter.mamad,
        entry_date=search_filter.entry_date,
        important_preferences=search_filter.important_preferences,
        nice_to_have_preferences=search_filter.nice_to_have_preferences,
        free_text_preferences=search_filter.free_text_preferences,
    )


def _parsed_query_payload(parsed_query: ParsedQuery) -> dict[str, object]:
    return {
        "raw_query": parsed_query.raw_query,
        "city": parsed_query.city,
        "city_options": parsed_query.city_options,
        "district": parsed_query.district,
        "district_options": parsed_query.district_options,
        "neighborhood": parsed_query.neighborhood,
        "neighborhood_options": parsed_query.neighborhood_options,
        "location_city_id": parsed_query.location_city_id,
        "location_district_id": parsed_query.location_district_id,
        "location_neighborhood_id": parsed_query.location_neighborhood_id,
        "preferred_city_options": parsed_query.preferred_city_options,
        "preferred_district_options": parsed_query.preferred_district_options,
        "preferred_neighborhood_options": parsed_query.preferred_neighborhood_options,
        "preferred_location_city_ids": parsed_query.preferred_location_city_ids,
        "preferred_location_district_ids": parsed_query.preferred_location_district_ids,
        "preferred_location_neighborhood_ids": parsed_query.preferred_location_neighborhood_ids,
        "min_price": parsed_query.min_price,
        "max_price": parsed_query.max_price,
        "rooms": parsed_query.rooms,
        "rooms_options": parsed_query.rooms_options,
        "rooms_min": parsed_query.rooms_min,
        "rooms_max": parsed_query.rooms_max,
        "area_min_sqm": parsed_query.area_min_sqm,
        "housing_type": parsed_query.housing_type,
        "lease_type": parsed_query.lease_type,
        "no_broker": parsed_query.no_broker,
        "pets_allowed": parsed_query.pets_allowed,
        "balcony": parsed_query.balcony,
        "furniture": parsed_query.furniture,
        "elevator": parsed_query.elevator,
        "parking": parsed_query.parking,
        "mamad": parsed_query.mamad,
        "entry_date": parsed_query.entry_date,
        "important_preferences": parsed_query.important_preferences,
        "nice_to_have_preferences": parsed_query.nice_to_have_preferences,
        "free_text_preferences": parsed_query.free_text_preferences,
    }


def _search_plan_payload(search_plan: SearchPlan) -> dict[str, object]:
    return {
        "raw_query": search_plan.raw_query,
        "intent": search_plan.intent,
        "confidence": search_plan.confidence,
        "region": search_plan.region,
        "region_type": search_plan.region_type,
        "region_label": search_plan.region_label,
        "from_city": search_plan.from_city,
        "to_city": search_plan.to_city,
        "city_options": search_plan.city_options,
        "min_price": search_plan.min_price,
        "max_price": search_plan.max_price,
        "rooms": search_plan.rooms,
        "rooms_options": search_plan.rooms_options,
        "rooms_min": search_plan.rooms_min,
        "rooms_max": search_plan.rooms_max,
        "area_min_sqm": search_plan.area_min_sqm,
        "property_type": search_plan.property_type,
        "lease_type": search_plan.lease_type,
        "excluded_property_types": search_plan.excluded_property_types,
        "entry_date_min": search_plan.entry_date_min,
        "feedback_type": search_plan.feedback_type,
        "strategy": search_plan.strategy,
        "limit_per_city": search_plan.limit_per_city,
        "needs_confirmation": search_plan.needs_confirmation,
        "free_text_preferences": search_plan.free_text_preferences,
        "warnings": search_plan.warnings,
    }


def _log_llm_parse_result(db: Database, user_id: int, chat_id: int, llm_result: LlmParseResult) -> None:
    if llm_result.status in {"disabled", "not_needed", "missing_api_key"}:
        return
    db.log_event(
        "llm_parse_result",
        user_id=user_id,
        chat_id=chat_id,
        payload={
            "status": llm_result.status,
            "used": llm_result.used,
            "model": llm_result.model,
            "confidence": llm_result.confidence,
            "error": llm_result.error,
            "evidence": [vars(e) for e in llm_result.evidence],
            "unresolved_conditions": llm_result.unresolved_conditions,
            "shadow_parsed": _parsed_query_payload(llm_result.shadow_query)
            if llm_result.shadow_query is not None
            else None,
        },
    )


def _log_llm_plan_result(
    db: Database,
    user_id: int,
    chat_id: int,
    parsed_query: ParsedQuery,
    plan_result: LlmPlanResult,
    *,
    latency_ms: int | None = None,
    active_candidate: bool = False,
    reject_reasons: list[str] | None = None,
) -> None:
    db.log_event(
        "llm_plan_result",
        user_id=user_id,
        chat_id=chat_id,
        payload=_llm_plan_event_payload(
            parsed_query,
            plan_result,
            latency_ms=latency_ms,
            active_candidate=active_candidate,
            reject_reasons=reject_reasons,
        ),
    )


def _llm_plan_event_payload(
    parsed_query: ParsedQuery,
    plan_result: LlmPlanResult,
    *,
    latency_ms: int | None,
    active_candidate: bool,
    reject_reasons: list[str] | None = None,
) -> dict[str, object]:
    return {
        "status": plan_result.status,
        "used": plan_result.used,
        "model": plan_result.model,
        "confidence": plan_result.confidence,
        "error": plan_result.error,
        "latency_ms": latency_ms,
        "active_candidate": active_candidate,
        "reject_reasons": reject_reasons or [],
        "safe_gate_version": LLM_PLAN_SAFE_GATE_VERSION,
        "local_parsed": _parsed_query_payload(parsed_query),
        "plan": _search_plan_payload(plan_result.plan) if plan_result.plan is not None else None,
    }


def _is_llm_timeout_result(status: str | None, error: str | None) -> bool:
    return status == "error" and error in {"TimeoutError", "Timeout", "asyncio.TimeoutError", "active_timeout"}


def _log_llm_timeout(
    db: Database,
    user_id: int,
    chat_id: int,
    *,
    event_type: str,
    stage: str,
    status: str | None,
    error: str | None,
) -> None:
    db.log_event(
        event_type,
        user_id=user_id,
        chat_id=chat_id,
        payload={"stage": stage, "status": status, "error": error},
    )


def _log_parse_done(
    db: Database,
    user_id: int,
    chat_id: int,
    *,
    search_id: int | None,
    payload: dict[str, object],
) -> None:
    db.log_event(
        "parse_done",
        user_id=user_id,
        chat_id=chat_id,
        search_id=search_id,
        payload=payload,
    )


def _log_first_reply_sent(
    db: Database,
    user_id: int,
    chat_id: int,
    message_event_id: int,
    message,
    source: str,
) -> None:
    db.log_event(
        "first_reply_sent",
        user_id=user_id,
        chat_id=chat_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload={"message_event_id": message_event_id, "source": source},
    )


def _log_bot_message(
    db: Database,
    user_id: int | None,
    chat_id: int | None,
    message,
    payload: dict[str, object] | None = None,
) -> None:
    db.log_event(
        "bot_message_sent",
        user_id=user_id,
        chat_id=chat_id,
        telegram_message_id=getattr(message, "message_id", None),
        payload=payload,
    )


def _extract_listing_id_from_callback(callback_data: str) -> int | None:
    if not (callback_data.startswith("reject_listing:") or callback_data.startswith("restore_listing:")):
        return None
    raw_listing_id = callback_data.split(":", 1)[1]
    try:
        return int(raw_listing_id)
    except ValueError:
        return None


def _extract_show_more_callback(callback_data: str) -> tuple[str | None, int | None]:
    parts = callback_data.split(":", 2)
    if len(parts) != 3 or parts[0] != "show_more":
        return None, None
    try:
        return parts[1], int(parts[2])
    except ValueError:
        return parts[1], None


def _extract_search_id_callback(callback_data: str) -> int | None:
    try:
        return int(callback_data.split(":", 1)[1])
    except (IndexError, ValueError):
        return None


async def _mark_listing_card_rejected(query, db: Database, listing_id: int) -> None:
    listing = _listing_from_db(db, listing_id)
    if listing is None:
        await query.edit_message_reply_markup(reply_markup=build_rejected_listing_keyboard(listing_id))
        return

    if getattr(query.message, "caption", None) is not None:
        await query.edit_message_caption(
            caption=format_rejected_listing_caption(listing),
            reply_markup=build_rejected_listing_keyboard(listing_id),
        )
        return

    await query.edit_message_text(
        text=format_rejected_listing_message(listing),
        reply_markup=build_rejected_listing_keyboard(listing_id),
        disable_web_page_preview=True,
    )


async def _restore_listing_card(query, db: Database, listing_id: int) -> None:
    listing = _listing_from_db(db, listing_id)
    if listing is None:
        await query.edit_message_reply_markup(reply_markup=None)
        return

    if getattr(query.message, "caption", None) is not None:
        await query.edit_message_caption(
            caption=format_listing_caption(listing),
            reply_markup=build_listing_keyboard(listing, listing_id),
        )
        return

    await query.edit_message_text(
        text=format_listing_message(listing),
        reply_markup=build_listing_keyboard(listing, listing_id),
        disable_web_page_preview=True,
    )


def _listing_from_db(db: Database, listing_id: int):
    row = db.get_listing_row(listing_id)
    if row is None:
        return None
    return db.row_to_listing(row)


def _merge_free_text(left: str | None, right: str) -> str:
    if left and right not in left:
        return f"{left}; {right}"
    return right if not left else left


def _has_room_signal(parsed_query: ParsedQuery) -> bool:
    return (
        parsed_query.rooms is not None
        or bool(parsed_query.rooms_options)
        or parsed_query.rooms_min is not None
        or parsed_query.rooms_max is not None
    )


def _clear_room_filter(parsed_query: ParsedQuery) -> None:
    parsed_query.rooms = None
    parsed_query.rooms_options = []
    parsed_query.rooms_min = None
    parsed_query.rooms_max = None


def _clear_location_filter(parsed_query: ParsedQuery) -> None:
    parsed_query.city = None
    parsed_query.city_options = []
    parsed_query.district = None
    parsed_query.district_options = []
    parsed_query.neighborhood = None
    parsed_query.neighborhood_options = []
    parsed_query.location_city_id = None
    parsed_query.location_district_id = None
    parsed_query.location_neighborhood_id = None
    parsed_query.preferred_city_options = []
    parsed_query.preferred_district_options = []
    parsed_query.preferred_neighborhood_options = []
    parsed_query.preferred_location_city_ids = []
    parsed_query.preferred_location_district_ids = []
    parsed_query.preferred_location_neighborhood_ids = []


def _set_any_rooms_preference(parsed_query: ParsedQuery) -> None:
    _clear_room_filter(parsed_query)
    if ANY_ROOMS_PREFERENCE not in parsed_query.important_preferences:
        parsed_query.important_preferences.append(ANY_ROOMS_PREFERENCE)


def _should_default_to_any_rooms(parsed_query: ParsedQuery) -> bool:
    return (
        parsed_query.max_price is not None
        and getattr(parsed_query, "housing_type", "apartment") != "room"
        and (
            parsed_query.city is not None
            or bool(parsed_query.city_options)
            or parsed_query.district is not None
            or bool(parsed_query.district_options)
            or parsed_query.neighborhood is not None
            or bool(parsed_query.neighborhood_options)
            or parsed_query.location_city_id is not None
            or parsed_query.location_district_id is not None
            or parsed_query.location_neighborhood_id is not None
        )
        and not _has_room_signal(parsed_query)
        and ANY_ROOMS_PREFERENCE not in parsed_query.important_preferences
    )


def _extract_budget_answer(raw_query: str) -> int | None:
    lowered = raw_query.strip().lower()
    range_match = re.fullmatch(r"(?:от\s*)?(\d+(?:[.,]\d+)?)\s*(?:до|-|–|—)\s*(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|тысяч[аи]?|k|к)?", lowered)
    if range_match:
        return _scale_budget_answer(range_match.group(2))
    max_match = re.fullmatch(r"(?:(?:до|не\s+(?:дороже|выше|больше|более)|up to|max(?:imum)?|максимум)\s*)?(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|тысяч[аи]?|k|к)?", lowered)
    if max_match:
        return _scale_budget_answer(max_match.group(1))
    return None


def _extract_budget_edit(raw_query: str) -> int | None:
    lowered = raw_query.strip().lower()
    if re.search(r"\b(?:комнат\w*|комн\w*|room|rooms|חדר(?:ים)?)\b", lowered):
        return None

    match = re.search(
        r"(?:бюджет|цена|потолок|\bдо\b|не\s+(?:дороже|выше|больше|более)|увеличь|увеличить|увеличит|подними|поднять|max(?:imum)?|максимум)"
        r"\D{0,20}(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|тысяч[аи]?|k|к)?\b",
        lowered,
    )
    if not match:
        return None
    return _scale_budget_answer(match.group(1))


def _extract_strict_max_budget_edit(raw_query: str) -> int | None:
    lowered = raw_query.strip().lower()
    if re.search(r"\b(?:комнат\w*|комн\w*|room|rooms|חדר(?:ים)?)\b", lowered):
        return None
    match = re.search(
        r"не\s+(?:дороже|выше|больше|более)\D{0,20}(\d+(?:[.,]\d+)?)\s*(?:тыс\.?|тысяч[аи]?|k|к)?\b",
        lowered,
    )
    if not match:
        return None
    return _scale_budget_answer(match.group(1))


def _suspicious_rent_budget(query: ParsedQuery, pending_search: PendingSearch | None) -> int | None:
    if pending_search is not None and pending_search.missing_field == "max_price":
        return None
    if query.max_price is None or query.max_price <= SUSPICIOUS_RENT_BUDGET_THRESHOLD:
        return None
    return query.max_price


def _build_suspicious_budget_reply(budget: int) -> str:
    return (
        f"Похоже, в бюджете лишний ноль: {format_price(budget)}.\n\n"
        "Напиши, пожалуйста, бюджет ещё раз, например: “до 15000”."
    )


def _scale_budget_answer(raw_value: str) -> int | None:
    value = float(raw_value.replace(",", "."))
    if value <= 0:
        return None
    if value < 100:
        return int(value * 1000)
    if value >= 500:
        return int(value)
    return None


def _extract_room_answer(raw_query: str) -> float | None:
    lowered = raw_query.strip().lower()
    if STUDIO_PATTERN.fullmatch(lowered):
        return 1.0
    match = re.fullmatch(r"(\d+(?:[.,]\d+)?)", lowered)
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    if 0 < value <= 8:
        return value
    return None


def _extract_conversational_room_edit(raw_query: str) -> float | None:
    if not _has_conversational_edit_cue(raw_query):
        return None
    lowered = raw_query.strip().lower()
    if re.search(r"\b(?:до|budget|бюджет|цена|max(?:imum)?|максимум)\b", lowered):
        return None
    match = re.fullmatch(
        r"(?:давай|тогда|лучше|ок|окей|пусть(?:\s+будет)?|можно|сделай)\s+(\d+(?:[.,]\d+)?)",
        lowered,
    )
    if not match:
        return None
    value = float(match.group(1).replace(",", "."))
    if 0 < value <= 8:
        return value
    return None


def _is_open_ended_answer(raw_query: str) -> bool:
    lowered = raw_query.strip().lower().replace("ё", "е").rstrip(".!?…").rstrip()
    return re.fullmatch(
        r"(?:мне\s+)?(?:не\s*важн[ол]|без\s+разницы|все\s+равно|любые|любое\s+количество|any|doesn'?t\s+matter|"
        r"пока\s+не\s+знаю|не\s+знаю|покажи\s+что\s+есть|что\s+есть|покажи\s+варианты)",
        lowered,
    ) is not None


def _extract_any_rooms_answer(raw_query: str) -> bool:
    lowered = raw_query.strip().lower().replace("ё", "е")
    return bool(
        re.search(
            r"(?:комнат\w*|комн\w*|rooms?)\D{0,16}(?:не\s*важн\w*|без\s+разницы|любые|любое\s+количество|any)"
            r"|(?:не\s*важн\w*|без\s+разницы|любые|любое\s+количество|any)\D{0,16}(?:комнат\w*|комн\w*|rooms?)",
            lowered,
        )
    )


def _looks_like_current_search_edit(
    raw_query: str,
    new_query: ParsedQuery,
    current_search: SearchFilter | None,
    pending_search: PendingSearch | None,
) -> bool:
    if current_search is None or pending_search is not None:
        return False
    if _looks_like_housing_type_edit(raw_query, new_query):
        return True
    if _looks_like_entry_date_edit(new_query):
        return True
    if (not _has_location_signal(new_query) and not _has_room_signal(new_query)
            and new_query.max_price is None and (furniture_request(raw_query) or extract_requirements(raw_query))):
        return True
    if _extract_strict_max_budget_edit(raw_query) is not None or extract_explicit_min_price(raw_query) is not None:
        return True
    if not _has_conversational_edit_cue(raw_query):
        return False
    if _has_location_signal(new_query):
        return False
    return _has_room_signal(new_query) or new_query.max_price is not None or _extract_budget_edit(raw_query) is not None


def _looks_like_entry_date_edit(new_query: ParsedQuery) -> bool:
    return bool(
        new_query.entry_date
        and not _has_location_signal(new_query)
        and not _has_room_signal(new_query)
        and new_query.max_price is None
    )


def _looks_like_housing_type_edit(raw_query: str, new_query: ParsedQuery) -> bool:
    if getattr(new_query, "housing_type", "apartment") not in {"house", "room"}:
        return False
    lowered = raw_query.strip().lower().replace("ё", "е")
    return bool(
        re.search(
            r"\b(?:хочу|нужен|нужна|ищу|только|не)\b.*\b(?:дом|комнат[ау])\b"
            r"|\b(?:дом|комнат[ау])\b.*\b(?:а\s+не|но\s+не|не\s+квартир)",
            lowered,
        )
    )


def _has_conversational_edit_cue(raw_query: str) -> bool:
    lowered = raw_query.strip().lower()
    return re.search(r"^(?:давай|тогда|лучше|ок|окей|пусть(?:\s+будет)?|можно|сделай)\b", lowered) is not None


def _has_location_signal(parsed_query: ParsedQuery) -> bool:
    return bool(
        parsed_query.city
        or parsed_query.city_options
        or parsed_query.district
        or parsed_query.district_options
        or parsed_query.neighborhood
        or parsed_query.neighborhood_options
        or parsed_query.location_city_id
        or parsed_query.location_district_id
        or parsed_query.location_neighborhood_id
        or parsed_query.preferred_city_options
        or parsed_query.preferred_district_options
        or parsed_query.preferred_neighborhood_options
        or parsed_query.preferred_location_city_ids
        or parsed_query.preferred_location_district_ids
        or parsed_query.preferred_location_neighborhood_ids
    )


def _format_search_room_filter(search) -> str:
    rooms_options = search["rooms_options"]
    rooms_min = search["rooms_min"]
    rooms_max = search["rooms_max"]
    rooms = search["rooms"]

    if rooms_options:
        from olly.search_flow import deserialize_float_list

        values = deserialize_float_list(rooms_options)
        if values:
            return ", ".join(format_rooms(value) for value in values) + " комнаты"
    if rooms_min is not None and rooms_max is not None:
        return f"{format_rooms(rooms_min)}-{format_rooms(rooms_max)} комнаты"
    if rooms_min is not None:
        return f"от {format_rooms(rooms_min)} комнат"
    if rooms_max is not None:
        return f"до {format_rooms(rooms_max)} комнат"
    if rooms is not None:
        return f"{format_rooms(rooms)} комнаты"
    return "комнаты не указаны"


def _format_search_price_filter(search) -> str:
    min_price = search["min_price"] if "min_price" in search.keys() else None
    max_price = search["max_price"]
    if min_price is not None and max_price is not None:
        return f"от {format_price(min_price)} до {format_price(max_price)}"
    if min_price is not None:
        return f"от {format_price(min_price)}"
    if max_price is not None:
        return f"до {format_price(max_price)}"
    return "без бюджета"


def _format_search_city_filter(search) -> str:
    values = deserialize_list(search["city_options"])
    if values:
        from olly.models import ParsedQuery

        return format_city_filter(ParsedQuery(city_options=values)) or "город не указан"
    return search["city"] or "город не указан"


def _looks_like_edit_request(raw_query: str) -> bool:
    lowered = raw_query.lower()
    triggers = [
        "добавь",
        "добавить",
        "увеличь",
        "увеличить",
        "увеличит",
        "расширь",
        "расширить",
        "измени",
        "изменить",
        "поменяй",
        "поменять",
        "обнови",
        "обновить",
        "убери",
        "убрать",
        "удали",
        "удалить",
        "только",
        "add ",
        "change",
        "update",
        "remove",
    ]
    return any(trigger in lowered for trigger in triggers)


def _apply_text_removals(parsed_query: ParsedQuery, raw_query: str) -> None:
    lowered = raw_query.lower()
    removal_triggers = ("убери", "убрать", "удали", "удалить", "remove")
    if not any(trigger in lowered for trigger in removal_triggers):
        return
    for field, preference, pattern in (
        ("no_broker", "без агента", r"маклер|агент|комисси"),
        ("parking", "парковка", r"парков|стоян"),
        ("elevator", "лифт", r"лифт"),
        ("mamad", "мамад", r"мамад"),
        ("pets_allowed", "можно с питомцами", r"питом|животн|собак|кошк"),
    ):
        if re.search(pattern, lowered):
            setattr(parsed_query, field, False)
            parsed_query.important_preferences = [p for p in parsed_query.important_preferences if p not in {preference, "обязательно: " + preference}]
            parsed_query.nice_to_have_preferences = [p for p in parsed_query.nice_to_have_preferences if p != preference]

    if "часть пожеланий" in lowered or "лишние пожелания" in lowered:
        parsed_query.no_broker = False
        parsed_query.pets_allowed = False
        parsed_query.balcony = False
        parsed_query.furniture = False
        parsed_query.elevator = False
        parsed_query.parking = False
        parsed_query.mamad = False
        parsed_query.important_preferences = []
        parsed_query.nice_to_have_preferences = []
        parsed_query.free_text_preferences = None
        return

    if "балкон" in lowered or "balcony" in lowered or "מרפסת" in raw_query:
        parsed_query.balcony = False
        parsed_query.important_preferences = _remove_preference(parsed_query.important_preferences, "балкон")
        parsed_query.nice_to_have_preferences = _remove_preference(parsed_query.nice_to_have_preferences, "балкон")

    if "мебел" in lowered or "furniture" in lowered:
        parsed_query.furniture = False
        parsed_query.important_preferences = [p for p in parsed_query.important_preferences if p not in {"мебель", UNFURNISHED}]
    if "улиц" in lowered:
        parsed_query.important_preferences = [p for p in parsed_query.important_preferences if not p.startswith(STREET_PREFIX)]


def _extract_city_exclusions(raw_query: str) -> list[str]:
    lowered = raw_query.lower()
    excluded: list[str] = []
    for alias, city in sorted(aliases_for_legacy_city().items(), key=lambda item: len(item[0]), reverse=True):
        if re.search(rf"\b(?:без|кроме)\s+{re.escape(alias)}\b", lowered) and city not in excluded:
            excluded.append(city)
    return excluded


def _apply_city_exclusions(parsed_query: ParsedQuery, excluded_cities: list[str]) -> None:
    if not excluded_cities:
        return
    excluded = set(excluded_cities)
    options = [city for city in parsed_query.city_options if city not in excluded]
    if parsed_query.city in excluded:
        parsed_query.city = options[0] if options else None
    elif options:
        parsed_query.city = options[0]
    parsed_query.city_options = options
    if not options:
        parsed_query.location_city_id = None
    elif parsed_query.city and parsed_query.city in excluded:
        parsed_query.location_city_id = None


def _remove_preference(preferences: list[str], value: str) -> list[str]:
    return [preference for preference in preferences if preference != value]
