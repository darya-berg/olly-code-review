from __future__ import annotations

import calendar
import json
import os
import sqlite3
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from olly.config import Settings, env


DEFAULT_TIMEZONE = "Asia/Jerusalem"
DEFAULT_CONFIG_PATH = Path("config/costs.json")
DEFAULT_EXAMPLE_CONFIG_PATH = Path("config/costs.example.json")
DEFAULT_APIFY_YAD2_USD_PER_1000_RESULTS = 4.0
CONFIDENCE_LABELS = {
    "actual": "факт",
    "estimated": "оценка",
    "manual": "вручную",
    "missing": "не подключено",
    "error": "ошибка",
}


@dataclass(frozen=True)
class CostEntry:
    name: str
    category: str
    amount_usd: float
    source: str
    detail: str = ""
    confidence: str = "estimated"
    daily_budget_usd: float | None = None
    error: str | None = None


@dataclass(frozen=True)
class CostReport:
    report_date: date
    timezone: str
    entries: list[CostEntry]
    alerts: list[str]
    daily_budget_usd: float | None
    monthly_budget_usd: float | None

    @property
    def total_usd(self) -> float:
        return sum(entry.amount_usd for entry in self.entries)

    @property
    def monthly_run_rate_usd(self) -> float:
        _, days_in_month = calendar.monthrange(self.report_date.year, self.report_date.month)
        return self.total_usd * days_in_month


def build_cost_report(
    *,
    settings: Settings,
    config_path: Path | None = None,
    report_date: date | None = None,
    now: datetime | None = None,
) -> CostReport:
    config = load_cost_config(config_path)
    timezone_name = str(config.get("timezone") or env("OLLY_COST_REPORT_TIMEZONE") or DEFAULT_TIMEZONE)
    timezone = ZoneInfo(timezone_name)
    now = now or datetime.now(timezone)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone)
    report_date = report_date or (now.astimezone(timezone).date() - timedelta(days=1))

    entries: list[CostEntry] = []
    entries.extend(_fixed_monthly_entries(config, report_date))
    entries.extend(_fixed_annual_entries(config))
    entries.extend(_manual_daily_entries(config, report_date))
    entries.extend(_variable_entries(config, settings, report_date, timezone))

    daily_budget = _optional_float(config.get("daily_budget_usd"))
    monthly_budget = _optional_float(config.get("monthly_budget_usd"))
    alerts = _build_alerts(entries, daily_budget, monthly_budget, report_date)

    return CostReport(
        report_date=report_date,
        timezone=timezone_name,
        entries=entries,
        alerts=alerts,
        daily_budget_usd=daily_budget,
        monthly_budget_usd=monthly_budget,
    )


def load_cost_config(config_path: Path | None = None) -> dict[str, Any]:
    path = config_path or _path_from_env()
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    if path == DEFAULT_CONFIG_PATH and DEFAULT_EXAMPLE_CONFIG_PATH.exists():
        return json.loads(DEFAULT_EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
    return {
        "timezone": DEFAULT_TIMEZONE,
        "daily_budget_usd": 2.0,
        "monthly_budget_usd": 60.0,
        "fixed_monthly": [],
        "fixed_annual": [],
        "manual_daily": [],
        "variable": [
            {
                "name": "Yad2 Apify",
                "category": "listing-provider",
                "type": "apify_yad2_usage",
                "usd_per_1000_results": DEFAULT_APIFY_YAD2_USD_PER_1000_RESULTS,
                "daily_budget_usd": 1.0,
            }
        ],
    }


def cost_report_chat_id(config: dict[str, Any] | None = None) -> int | None:
    config = config or load_cost_config()
    env_name = str(config.get("telegram_chat_id_env") or "OLLY_COST_REPORT_CHAT_ID")
    value = env(env_name) or env("OLLY_COST_REPORT_CHAT_ID")
    if not value:
        configured = config.get("telegram_chat_id")
        value = str(configured) if configured not in (None, "") else ""
    return int(value) if value else None


def validate_cost_report_destination(*, chat_id: int, config: dict[str, Any]) -> None:
    allowed_chat_ids = [int(value) for value in config.get("allowed_telegram_chat_ids", [])]
    if allowed_chat_ids and chat_id not in allowed_chat_ids:
        raise RuntimeError(
            "Cost report destination is not in allowed_telegram_chat_ids. "
            "Refusing to send an internal report."
        )
    if chat_id > 0:
        raise RuntimeError("Cost reports must not be sent to private/user chats.")
    if not allowed_chat_ids:
        raise RuntimeError(
            "Cost reports require allowed_telegram_chat_ids in config/costs.json before sending."
        )


def format_cost_report(report: CostReport) -> str:
    status = _report_status(report)
    lines = []
    if report.alerts:
        lines.append(f"⚠️ {report.alerts[0]}")
        if len(report.alerts) > 1:
            lines.extend(f"⚠️ {alert}" for alert in report.alerts[1:])
        lines.append("")

    heading_prefix = "Расходы за" if report.alerts else "🌟 Расходы за"
    lines.extend([
        f"{heading_prefix} {_format_ru_date(report.report_date)}",
        "",
        f"Итого: ${report.total_usd:.2f}",
        f"Прогноз за месяц: ${report.monthly_run_rate_usd:.2f}",
        f"Статус: {status}",
    ])
    if report.daily_budget_usd is not None:
        lines.append(f"Бюджет дня: ${report.daily_budget_usd:.2f}")
    if report.monthly_budget_usd is not None:
        lines.append(f"Бюджет месяца: ${report.monthly_budget_usd:.2f}")

    if report.entries:
        lines.append("")
        lines.append("Расходы:")
        for entry in sorted(report.entries, key=lambda item: (-item.amount_usd, item.name.lower())):
            detail = f" — {entry.detail}" if entry.detail else ""
            confidence = CONFIDENCE_LABELS.get(entry.confidence, entry.confidence)
            marker = " (ошибка)" if entry.error else ""
            lines.append(f"- {entry.name}: ${entry.amount_usd:.2f}{detail} [{confidence}]{marker}")

    if report.alerts:
        lines.append("")
        lines.append("Сигналы:")
        lines.extend(f"- {alert}" for alert in report.alerts)
    else:
        lines.append("")
        lines.append("Сигналы: аномалий нет")

    return "\n".join(lines)


def _path_from_env() -> Path:
    value = env("OLLY_COST_CONFIG", str(DEFAULT_CONFIG_PATH))
    return Path(value)


def _fixed_monthly_entries(config: dict[str, Any], report_date: date) -> list[CostEntry]:
    _, days_in_month = calendar.monthrange(report_date.year, report_date.month)
    entries: list[CostEntry] = []
    for item in config.get("fixed_monthly", []):
        amount = _optional_float(item.get("monthly_amount_usd")) or 0.0
        if amount <= 0:
            continue
        entries.append(
            CostEntry(
                name=str(item.get("name") or "Fixed monthly"),
                category=str(item.get("category") or "fixed"),
                amount_usd=amount / days_in_month,
                source="fixed_monthly",
                detail=f"${amount:.2f} в месяц",
                confidence=str(item.get("confidence") or "estimated"),
                daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
            )
        )
    return entries


def _fixed_annual_entries(config: dict[str, Any]) -> list[CostEntry]:
    entries: list[CostEntry] = []
    for item in config.get("fixed_annual", []):
        amount = _optional_float(item.get("annual_amount_usd")) or 0.0
        if amount <= 0:
            continue
        entries.append(
            CostEntry(
                name=str(item.get("name") or "Fixed annual"),
                category=str(item.get("category") or "fixed"),
                amount_usd=amount / 365,
                source="fixed_annual",
                detail=f"${amount:.2f} в год",
                confidence=str(item.get("confidence") or "estimated"),
                daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
            )
        )
    return entries


def _manual_daily_entries(config: dict[str, Any], report_date: date) -> list[CostEntry]:
    entries: list[CostEntry] = []
    for item in config.get("manual_daily", []):
        start_date = _parse_date(item.get("start_date"))
        end_date = _parse_date(item.get("end_date"))
        if start_date and report_date < start_date:
            continue
        if end_date and report_date > end_date:
            continue
        amount = _optional_float(item.get("daily_amount_usd")) or 0.0
        if amount <= 0:
            continue
        entries.append(
            CostEntry(
                name=str(item.get("name") or "Manual daily"),
                category=str(item.get("category") or "manual"),
                amount_usd=amount,
                source="manual_daily",
                detail=str(item.get("detail") or ""),
                confidence=str(item.get("confidence") or "manual"),
                daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
            )
        )
    return entries


def _variable_entries(
    config: dict[str, Any],
    settings: Settings,
    report_date: date,
    timezone: ZoneInfo,
) -> list[CostEntry]:
    entries: list[CostEntry] = []
    for item in config.get("variable", []):
        if item.get("enabled") is False:
            continue
        entry_type = str(item.get("type") or "").strip().lower()
        if entry_type == "apify_yad2_usage":
            entries.append(_apify_yad2_entry(item, settings, report_date))
        elif entry_type == "openai_costs":
            entries.append(_openai_cost_entry(item, settings, report_date, timezone))
        elif entry_type == "manual_usage":
            entries.append(_manual_usage_entry(item))
    return entries


def _apify_yad2_entry(item: dict[str, Any], settings: Settings, report_date: date) -> CostEntry:
    usage_dir = Path(item.get("usage_dir") or settings.yad2_usage_dir)
    usage_path = usage_dir / f"apify_usage_{report_date.isoformat()}.json"
    result_count = 0
    error = None
    if usage_path.exists():
        try:
            payload = json.loads(usage_path.read_text(encoding="utf-8"))
            result_count = int(payload.get("results", 0) or 0)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            error = f"could not read {usage_path}: {exc}"
    rate = _optional_float(item.get("usd_per_1000_results")) or DEFAULT_APIFY_YAD2_USD_PER_1000_RESULTS
    return CostEntry(
        name=str(item.get("name") or "Yad2 Apify"),
        category=str(item.get("category") or "listing-provider"),
        amount_usd=(result_count / 1000) * rate,
        source="apify_yad2_usage",
        detail=f"{result_count} объявлений по ${rate:.2f}/1k",
        confidence="actual" if usage_path.exists() and error is None else "estimated",
        daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
        error=error,
    )


def _openai_cost_entry(item: dict[str, Any], settings: Settings, report_date: date, timezone: ZoneInfo) -> CostEntry:
    token_env = str(item.get("api_key_env") or "OPENAI_ADMIN_KEY")
    token = os.getenv(token_env) or os.getenv("OPENAI_API_KEY")
    name = str(item.get("name") or "AI API (OpenAI)")
    if not token:
        missing_entry = CostEntry(
            name=name,
            category=str(item.get("category") or "ai"),
            amount_usd=0.0,
            source="openai_costs",
            detail=f"для факта нужен {token_env}",
            confidence="missing",
            daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
        )
        return _openai_event_estimate_entry(item, settings, report_date, timezone, fallback_error=missing_entry.detail) or missing_entry

    start = datetime.combine(report_date, time.min, tzinfo=timezone)
    end = start + timedelta(days=1)
    params = urllib.parse.urlencode(
        {
            "start_time": str(int(start.timestamp())),
            "end_time": str(int(end.timestamp())),
            "bucket_width": "1d",
        }
    )
    request = urllib.request.Request(
        f"https://api.openai.com/v1/organization/costs?{params}",
        headers={"Authorization": f"Bearer {token}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # pragma: no cover - network failures vary by runtime.
        fallback = _openai_event_estimate_entry(item, settings, report_date, timezone, fallback_error=str(exc))
        if fallback is not None:
            return fallback
        return CostEntry(
            name=name,
            category=str(item.get("category") or "ai"),
            amount_usd=0.0,
            source="openai_costs",
            detail="OpenAI costs API не ответил",
            confidence="error",
            daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
            error=str(exc),
        )

    amount = _sum_openai_cost_payload(payload)
    return CostEntry(
        name=name,
        category=str(item.get("category") or "ai"),
        amount_usd=amount,
        source="openai_costs",
        detail="organization costs API",
        confidence="actual",
        daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
    )


def _openai_event_estimate_entry(
    item: dict[str, Any],
    settings: Settings,
    report_date: date,
    timezone: ZoneInfo,
    *,
    fallback_error: str,
) -> CostEntry | None:
    if item.get("fallback_to_llm_events") is False:
        return None

    estimated_usd_per_request = _optional_float(item.get("estimated_usd_per_request"))
    if estimated_usd_per_request is None:
        estimated_usd_per_request = 0.001

    try:
        request_count = _count_llm_parse_events(settings.db_path, report_date, timezone)
    except Exception as exc:
        return CostEntry(
            name=str(item.get("name") or "AI API (OpenAI)"),
            category=str(item.get("category") or "ai"),
            amount_usd=0.0,
            source="openai_costs",
            detail="OpenAI costs API не ответил; локальная оценка недоступна",
            confidence="error",
            daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
            error=f"{fallback_error}; local estimate failed: {exc}",
        )

    return CostEntry(
        name=str(item.get("name") or "AI API (OpenAI)"),
        category=str(item.get("category") or "ai"),
        amount_usd=request_count * estimated_usd_per_request,
        source="openai_costs",
        detail=f"{request_count} AI API calls по ~${estimated_usd_per_request:.4f}; факт недоступен: {fallback_error}",
        confidence="estimated",
        daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
    )


def _count_llm_parse_events(db_path: Path, report_date: date, timezone: ZoneInfo) -> int:
    start = datetime.combine(report_date, time.min, tzinfo=timezone)
    end = start + timedelta(days=1)
    start_utc = start.astimezone(ZoneInfo("UTC")).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    end_utc = end.astimezone(ZoneInfo("UTC")).replace(tzinfo=None).isoformat(sep=" ", timespec="seconds")
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute(
            """
            SELECT COUNT(*)
            FROM events
            WHERE event_type = 'llm_parse_result'
              AND created_at >= ?
              AND created_at < ?
            """,
            (start_utc, end_utc),
        )
        return int(cursor.fetchone()[0] or 0)


def _manual_usage_entry(item: dict[str, Any]) -> CostEntry:
    amount = _optional_float(item.get("daily_amount_usd")) or 0.0
    units = _optional_float(item.get("units"))
    rate = _optional_float(item.get("usd_per_unit"))
    if units is not None and rate is not None:
        amount = units * rate
    return CostEntry(
        name=str(item.get("name") or "Manual usage"),
        category=str(item.get("category") or "usage"),
        amount_usd=amount,
        source="manual_usage",
        detail=str(item.get("detail") or ""),
        confidence=str(item.get("confidence") or "manual"),
        daily_budget_usd=_optional_float(item.get("daily_budget_usd")),
    )


def _sum_openai_cost_payload(payload: dict[str, Any]) -> float:
    total = 0.0
    for bucket in payload.get("data", []):
        for result in bucket.get("results", []):
            amount = result.get("amount") or {}
            if str(amount.get("currency", "usd")).lower() != "usd":
                continue
            total += float(amount.get("value") or 0)
    return total


def _build_alerts(
    entries: list[CostEntry],
    daily_budget: float | None,
    monthly_budget: float | None,
    report_date: date,
) -> list[str]:
    alerts: list[str] = []
    total = sum(entry.amount_usd for entry in entries)
    if daily_budget is not None and total > daily_budget:
        alerts.append(f"Дневные расходы ${total:.2f} выше бюджета ${daily_budget:.2f}.")

    _, days_in_month = calendar.monthrange(report_date.year, report_date.month)
    monthly_run_rate = total * days_in_month
    if monthly_budget is not None and monthly_run_rate > monthly_budget:
        alerts.append(f"Прогноз месяца ${monthly_run_rate:.2f} выше бюджета ${monthly_budget:.2f}.")

    for entry in entries:
        if entry.daily_budget_usd is not None and entry.amount_usd > entry.daily_budget_usd:
            alerts.append(f"{entry.name}: ${entry.amount_usd:.2f} выше дневного лимита ${entry.daily_budget_usd:.2f}.")
        if entry.error:
            alerts.append(f"{entry.name}: {entry.error}")
    return alerts


def _optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


def _parse_date(value: Any) -> date | None:
    if not value:
        return None
    return date.fromisoformat(str(value))


def _report_status(report: CostReport) -> str:
    if any(entry.error for entry in report.entries) or report.alerts:
        return "внимание"
    return "в норме"


def _format_ru_date(value: date) -> str:
    month_names = {
        1: "января",
        2: "февраля",
        3: "марта",
        4: "апреля",
        5: "мая",
        6: "июня",
        7: "июля",
        8: "августа",
        9: "сентября",
        10: "октября",
        11: "ноября",
        12: "декабря",
    }
    return f"{value.day} {month_names[value.month]}"
