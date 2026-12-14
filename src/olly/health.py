from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from olly.config import env, env_bool, env_float, env_int
from olly.source_quality import build_source_quality_report


CommandRunner = Callable[[list[str]], subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class HealthIssue:
    severity: str
    key: str
    message: str


@dataclass(frozen=True)
class HealthReport:
    ok: bool
    issues: list[HealthIssue]
    summary: list[str]


def run_health_check(
    *,
    db_path: Path,
    now: datetime | None = None,
    runner: CommandRunner | None = None,
    service_names: list[str] | None = None,
    timer_names: list[str] | None = None,
    source_stale_hours: dict[str, int] | None = None,
) -> HealthReport:
    now = now or datetime.now(timezone.utc)
    runner = runner or _run_command
    service_names = service_names or _split_csv(
        env(
            "OLLY_HEALTH_REQUIRED_SERVICES",
            _default_required_services(),
        )
    )
    timer_names = timer_names or _split_csv(
        env(
            "OLLY_HEALTH_REQUIRED_TIMERS",
            "diracle-realta.timer,diracle-yad2-safe.timer,diracle-facebook-marketplace-safe.timer,diracle-delivery.timer",
        )
    )
    source_stale_hours = source_stale_hours or _source_stale_hours_from_env()

    issues: list[HealthIssue] = []
    summary: list[str] = []
    if env_bool("OLLY_DELIVERY_NO_SEND", default=False):
        summary.append("delivery: проверка подбора без отправок (--no-send)")

    for service_name in service_names:
        active = _systemctl_is_active(service_name, runner)
        summary.append(f"{service_name}: {active}")
        if active != "active":
            issues.append(
                HealthIssue("critical", f"service:{service_name}", f"{service_name} is {active}, expected active.")
            )

    for timer_name in timer_names:
        active = _systemctl_is_active(timer_name, runner)
        summary.append(f"{timer_name}: {active}")
        if active != "active":
            issues.append(HealthIssue("critical", f"timer:{timer_name}", f"{timer_name} is {active}, expected active."))

    if _telegram_health_enabled():
        issues.extend(_check_telegram_importer(runner))
    issues.extend(_check_failed_systemd_units(runner))
    issues.extend(_check_facebook_marketplace(runner))
    if not env_bool("OLLY_HEALTH_YAD2_USE_DB_CYCLES", default=False):
        issues.extend(_check_yad2(runner))
    issues.extend(_check_source_freshness(db_path, now, source_stale_hours))
    issues.extend(_check_delivery_attempts(db_path))
    issues.extend(_check_scheduled_backup(db_path, now))
    if env_bool("OLLY_HEALTH_SOURCE_QUALITY", default=False):
        issues.extend(_check_source_quality(db_path, now))

    return HealthReport(ok=not any(issue.severity == "critical" for issue in issues), issues=issues, summary=summary)


def format_health_report(report: HealthReport, *, now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    status = "все ок" if report.ok and not report.issues else "внимание" if report.ok else "критично"
    lines = [_health_report_title(report), f"Статус: {status}", f"Время: {now.isoformat(timespec='seconds')}"]
    if report.issues:
        lines.append("")
        lines.append("Что случилось:")
        for issue in report.issues:
            lines.append(f"- {_severity_ru(issue.severity)}: {_issue_message_ru(issue)}")
    else:
        lines.append("")
        lines.append("Проблем не найдено.")
    if report.summary:
        lines.append("")
        lines.append("Системные службы:")
        lines.extend(f"- {item}" for item in report.summary)
    return "\n".join(lines)


def _health_report_title(report: HealthReport) -> str:
    if not report.issues:
        return "✅ Olly Pulse: система работает нормально"

    keys = {issue.key for issue in report.issues}
    if "telegram:unauthorized" in keys:
        return "🚨 Olly Pulse: Telegram reader требует вход"
    if "facebook:session-expired" in keys:
        return "🚨 Olly Pulse: Facebook Marketplace требует вход"
    if "facebook:zero" in keys:
        return "🚨 Olly Pulse: Facebook Marketplace не собирает объявления"
    if any(issue.key.startswith("facebook-marketplace:") for issue in report.issues):
        return "⚠️ Olly Pulse: качество Facebook Marketplace просело"
    if "telegram:frozen" in keys:
        return "🚨 Olly Pulse: Telegram-источник заморожен"
    if "telegram:partial-frozen" in keys:
        return "⚠️ Olly Pulse: часть Telegram-каналов не читается"
    if "yad2:disabled" in keys:
        return "🚨 Olly Pulse: Yad2 выключен"
    if "yad2:zero" in keys or "yad2:failed-sources" in keys:
        return "🚨 Olly Pulse: проблема с Yad2"
    if any(issue.key.startswith("yad2:") for issue in report.issues):
        return "⚠️ Olly Pulse: качество Yad2 просело"
    if any(issue.key.startswith("coverage:") for issue in report.issues):
        return "⚠️ Olly Pulse: просело покрытие городов"
    if any(issue.key.startswith("service:") for issue in report.issues):
        return "🚨 Olly Pulse: сервис Olly упал"
    if any(issue.key.startswith("timer:") for issue in report.issues):
        return "🚨 Olly Pulse: расписание Olly сломалось"
    if any(issue.key.startswith("systemd-failed:") for issue in report.issues):
        return "⚠️ Olly Pulse: systemd unit в failed state"
    if any(issue.key.startswith("source:") for issue in report.issues):
        return "⚠️ Olly Pulse: источник давно молчит"
    return "⚠️ Olly Pulse: нужна проверка системы"


def _severity_ru(severity: str) -> str:
    if severity == "critical":
        return "критично"
    if severity == "warning":
        return "внимание"
    return severity


def _issue_message_ru(issue: HealthIssue) -> str:
    if issue.key == "delivery:uncertain":
        count = re.search(r"\d+", issue.message)
        label = count.group(0) if count else "несколько"
        return f"Есть отправки с неизвестным результатом ({label}). Нужна ручная проверка; автоматически они не повторяются."
    if issue.key.startswith("collector:"):
        source = issue.key.split(":")[1]
        if issue.key.endswith(":missing"):
            return f"{source}: ещё нет записи об успешном опросе источника."
        return f"{source}: давно не было успешного опроса. Нужно проверить сборщик и его журнал."
    key = issue.key
    if key.startswith("service:"):
        service_name = key.removeprefix("service:")
        return f"{service_name} не активен. Нужно проверить systemd и последние логи."
    if key.startswith("timer:"):
        timer_name = key.removeprefix("timer:")
        return f"{timer_name} не активен. Автоматический запуск по расписанию может не работать."
    if key.startswith("systemd-failed:"):
        unit_name = key.removeprefix("systemd-failed:")
        return f"{unit_name} находится в systemd failed state. Нужно проверить логи, устранить причину и выполнить systemctl reset-failed."
    if key == "telegram:failed":
        return "Telegram importer падает до завершения импорта."
    if key == "telegram:unauthorized":
        return "Серверная Telegram reader session разлогинена. Нужно заново авторизовать data/telegram/diracle_reader.session через scripts/telegram_login.py на сервере."
    if key == "telegram:no-runs":
        return "В логах нет свежего завершенного запуска Telegram importer."
    if key == "telegram:frozen":
        return "Telegram-аккаунт не может читать каналы: importer получил 0 объявлений и FrozenParticipantMissingError."
    if key == "telegram:partial-frozen":
        return _telegram_partial_message_ru(issue.message)
    if key == "facebook:session-expired":
        return "Серверная сессия Facebook Marketplace протухла или вышла из аккаунта. Нужно обновить storage_state.json на сервере."
    if key == "facebook:no-runs":
        return "В логах нет свежего результата Facebook Marketplace."
    if key == "facebook:zero":
        return issue.message.replace("Facebook Marketplace fetched 0 listings in", "Facebook Marketplace собрал 0 объявлений за").replace(
            "consecutive safe runs.", "безопасных запуска подряд."
        )
    if key.startswith("facebook-marketplace:"):
        return issue.message
    if key == "yad2:disabled":
        return "Yad2 safe poll запущен, но OLLY_ENABLE_YAD2=false."
    if key == "yad2:failed-sources":
        return issue.message.replace("Yad2 last run had", "В последнем запуске Yad2 было").replace("failed sources.", "источников с ошибкой.")
    if key == "yad2:no-runs":
        return "В логах нет свежего результата Yad2."
    if key == "yad2:zero":
        return issue.message.replace("Yad2 fetched 0 listings in", "Yad2 собрал 0 объявлений за").replace(
            "consecutive safe runs.", "безопасных запуска подряд."
        )
    if key == "yad2:low-yield":
        return issue.message.replace("Yad2 fetched", "Yad2 собрал").replace("listings; threshold is", "объявлений; порог")
    if key.startswith("yad2:") and key.endswith(":wrong-city-results"):
        return issue.message
    if key.startswith("yad2:") and key.endswith(":empty-results"):
        return issue.message
    if key.startswith("coverage:") and key.endswith(":low-fresh"):
        return issue.message
    if key.startswith("coverage:") and key.endswith(":low-sources"):
        return issue.message
    if key == "db:missing":
        return issue.message.replace("Database does not exist:", "База данных не найдена:")
    if key.startswith("source:") and key.endswith(":missing"):
        source_name = key.removeprefix("source:").removesuffix(":missing")
        return f"{source_name}: в базе нет объявлений от этого источника."
    if key.startswith("source:") and key.endswith(":bad-time"):
        source_name = key.removeprefix("source:").removesuffix(":bad-time")
        return f"{source_name}: не получается прочитать время последнего объявления."
    if key.startswith("source:") and key.endswith(":stale"):
        source_name = key.removeprefix("source:").removesuffix(":stale")
        age_match = re.search(r"silent for (\d+)h; threshold is (\d+)h", issue.message)
        if age_match:
            return f"{source_name}: нет свежих объявлений уже {age_match.group(1)}ч; порог {age_match.group(2)}ч."
        return f"{source_name}: давно нет свежих объявлений."
    return issue.message


def _telegram_partial_message_ru(message: str) -> str:
    match = re.search(r"partial: (\d+) channels failed; fetched (\d+)", message)
    if match:
        return f"Telegram importer работает частично: {match.group(1)} каналов не прочитались; собрано {match.group(2)} объявлений."
    return "Telegram importer работает частично: часть каналов не прочиталась."


def send_telegram_message(*, bot_token: str, chat_id: int, text: str, timeout_seconds: int = 15) -> None:
    customer_bot_token = env("OLLY_BOT_TOKEN")
    allow_customer_bot = env_bool("OLLY_HEALTH_ALLOW_CUSTOMER_BOT", default=False)
    if customer_bot_token and bot_token == customer_bot_token and not allow_customer_bot:
        raise RuntimeError("Internal Telegram send refused: customer OLLY_BOT_TOKEN cannot be used.")
    payload = urllib.parse.urlencode({"chat_id": str(chat_id), "text": text}).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
        body = response.read().decode("utf-8", errors="replace")
    if '"ok":true' not in body:
        raise RuntimeError(f"Telegram sendMessage failed: {body[:300]}")


def should_send_alert(
    *,
    report: HealthReport,
    state_path: Path,
    now: datetime | None = None,
    repeat_after_hours: int = 6,
) -> bool:
    if not report.issues:
        _write_alert_state(state_path, "", now or datetime.now(timezone.utc))
        return False

    now = now or datetime.now(timezone.utc)
    signature = _alert_signature(report)
    previous = _read_alert_state(state_path)
    if previous.get("signature") != signature:
        return True

    last_sent = _parse_datetime(previous.get("sent_at"))
    if last_sent is None or now - last_sent >= timedelta(hours=repeat_after_hours):
        return True
    return False


def record_alert_sent(*, report: HealthReport, state_path: Path, now: datetime | None = None) -> None:
    _write_alert_state(state_path, _alert_signature(report), now or datetime.now(timezone.utc))


def _check_telegram_importer(runner: CommandRunner) -> list[HealthIssue]:
    log = _journalctl("diracle-telegram-importer.service", runner, lines=120)
    if "Telegram reader session is not authorized" in log and "telegram_import channels=" not in log:
        return [
            HealthIssue(
                "critical",
                "telegram:unauthorized",
                "Telegram reader session is not authorized. Run scripts/telegram_login.py first.",
            )
        ]
    if "telegram_import failed" in log and "telegram_import channels=" not in log:
        return [HealthIssue("critical", "telegram:failed", "Telegram importer is failing before completing import cycles.")]

    runs = _parse_telegram_runs(log)
    if not runs:
        return [HealthIssue("warning", "telegram:no-runs", "No recent Telegram importer completion line found.")]

    last = runs[-1]
    issues: list[HealthIssue] = []
    if last["fetched"] == 0 and "FrozenParticipantMissingError" in str(last["errors"]):
        issues.append(
            HealthIssue(
                "critical",
                "telegram:frozen",
                "Telegram importer fetched 0 listings and reports FrozenParticipantMissingError.",
            )
        )
    elif last["failed_channels"] > 0:
        issues.append(
            HealthIssue(
                "warning",
                "telegram:partial-frozen",
                f"Telegram importer is partial: {last['failed_channels']} channels failed; fetched {last['fetched']}.",
            )
        )
    return issues


def _check_failed_systemd_units(runner: CommandRunner) -> list[HealthIssue]:
    result = runner(["systemctl", "--failed", "--plain", "--no-legend"])
    output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
    ignored = set(_split_csv(env("OLLY_HEALTH_IGNORE_FAILED_UNITS", "")))
    issues: list[HealthIssue] = []
    for line in output.splitlines():
        parts = line.split()
        if not parts:
            continue
        unit_name = parts[0]
        if unit_name in ignored or not unit_name.endswith((".service", ".timer")):
            continue
        severity = "critical" if _is_core_failed_unit(unit_name) else "warning"
        issues.append(HealthIssue(severity, f"systemd-failed:{unit_name}", f"{unit_name} is in systemd failed state."))
    return issues


def _is_core_failed_unit(unit_name: str) -> bool:
    core_units = {
        "olly-bot.service",
        "diracle-poller.service",
        "diracle-delivery.service",
        "diracle-yad2-safe.service",
        "diracle-realta.service",
        "diracle-facebook-marketplace-safe.service",
        "diracle-facebook-groups-safe.service",
    }
    if _telegram_health_enabled():
        core_units.add("diracle-telegram-importer.service")
    return unit_name in core_units


def _default_required_services() -> str:
    services = ["olly-bot.service", "diracle-poller.service"]
    if _telegram_health_enabled():
        services.append("diracle-telegram-importer.service")
    return ",".join(services)


def _telegram_health_enabled() -> bool:
    health_value = env("OLLY_HEALTH_CHECK_TELEGRAM")
    if health_value is not None:
        return health_value.strip().lower() not in {"0", "false", "no", "n", "off"}
    return env("OLLY_ENABLE_TELEGRAM", "true").strip().lower() not in {"0", "false", "no", "n", "off"}


def _check_facebook_marketplace(runner: CommandRunner) -> list[HealthIssue]:
    if not env_bool("OLLY_HEALTH_FACEBOOK_ENABLED", default=True):
        return []
    log = _journalctl("diracle-facebook-marketplace-safe.service", runner, lines=140)
    session_error_pos = log.rfind("Facebook Marketplace session is expired or logged out")
    fetched_pos = log.rfind("Fetched listings:")
    if session_error_pos != -1 and session_error_pos > fetched_pos:
        return [
            HealthIssue(
                "critical",
                "facebook:session-expired",
                "Facebook Marketplace server session is expired or logged out; refresh the server storage_state.json.",
            )
        ]
    fetched = _parse_int_metric(log, "Fetched listings")
    if not fetched:
        return [HealthIssue("warning", "facebook:no-runs", "No recent Facebook Marketplace fetched count found.")]
    threshold = _zero_run_threshold("OLLY_HEALTH_FACEBOOK_ZERO_RUNS", default=2)
    if _has_consecutive_zero_runs(fetched, threshold):
        return [
            HealthIssue(
                "critical",
                "facebook:zero",
                f"Facebook Marketplace fetched 0 listings in {threshold} consecutive safe runs.",
            )
        ]
    return []


def _check_yad2(runner: CommandRunner) -> list[HealthIssue]:
    log = _journalctl("diracle-yad2-safe.service", runner, lines=140)
    enabled_values = re.findall(r"Enabled through (?:OLLY|DIRACLE)_ENABLE_YAD2:\s*(True|False)", log)
    if enabled_values and enabled_values[-1] == "False":
        return [HealthIssue("critical", "yad2:disabled", "Yad2 safe poll is running with OLLY_ENABLE_YAD2=false.")]

    # Only a completed, same-day budget stop may suppress the zero-result alarm.
    # Never suppress a new run's errors or an old day's stalled collection.
    status_marker = log.rfind("Yad2 run status: ")
    if status_marker > log.rfind("Scan mode:") and status_marker >= 0:
        try:
            status = json.loads(log[status_marker:].splitlines()[0].split("Yad2 run status: ", 1)[1])
            if status.get("status") == "budget_exhausted" and status.get("date") == datetime.now(timezone.utc).date().isoformat():
                return []
        except (ValueError, TypeError):
            pass

    issues: list[HealthIssue] = []
    failed_sources = _parse_int_metric(log, "Failed sources")
    failed_source_threshold = _metric_threshold("OLLY_HEALTH_YAD2_FAILED_SOURCE_RUNS", default=2)
    if _has_consecutive_positive_runs(failed_sources, failed_source_threshold):
        issues.append(
            HealthIssue(
                "warning",
                "yad2:failed-sources",
                f"Yad2 had failed sources in {failed_source_threshold} consecutive safe runs.",
            )
        )

    fetched = _parse_int_metric(log, "Fetched listings")
    if not fetched:
        issues.append(HealthIssue("warning", "yad2:no-runs", "No recent Yad2 fetched count found."))
    else:
        threshold = _zero_run_threshold("OLLY_HEALTH_YAD2_ZERO_RUNS", default=2)
        if _has_consecutive_zero_runs(fetched, threshold):
            issues.append(
                HealthIssue(
                    "critical",
                    "yad2:zero",
                    f"Yad2 fetched 0 listings in {threshold} consecutive safe runs.",
                )
            )
        low_yield_threshold = env_int("OLLY_YAD2_LOW_YIELD_MIN_FETCHED", 0)
        if low_yield_threshold > 0 and fetched[-1] > 0 and fetched[-1] < low_yield_threshold:
            issues.append(
                HealthIssue(
                    "warning",
                    "yad2:low-yield",
                    f"Yad2 fetched {fetched[-1]} listings; threshold is {low_yield_threshold}.",
                )
            )
    return issues


def _check_source_quality(db_path: Path, now: datetime) -> list[HealthIssue]:
    yad2_output_dir = Path(env("OLLY_YAD2_OUTPUT_DIR", "data/yad2/imports"))
    marketplace_dir = Path(env("OLLY_FACEBOOK_MARKETPLACE_JSON_IMPORT_PATH", "data/facebook/marketplace"))
    report = build_source_quality_report(
        db_path,
        now=now,
        min_fresh_24h=env_int("OLLY_COVERAGE_MIN_FRESH_24H", 3),
        min_sources=env_int("OLLY_COVERAGE_MIN_SOURCES", 2),
        yad2_import_dir=yad2_output_dir,
        yad2_wrong_city_ratio=env_float("OLLY_YAD2_WRONG_CITY_WARN_RATIO", 0.25),
        facebook_marketplace_dir=marketplace_dir,
    )
    return [HealthIssue(issue.severity, issue.key, issue.message) for issue in report.issues]


def _check_source_freshness(db_path: Path, now: datetime, stale_hours: dict[str, int]) -> list[HealthIssue]:
    if not db_path.exists():
        return [HealthIssue("critical", "db:missing", f"Database does not exist: {db_path}")]

    rows: dict[str, str | None] = {}
    issues: list[HealthIssue] = []
    with sqlite3.connect(db_path) as conn:
        cursor = conn.execute("SELECT source, MAX(first_seen_at) FROM listings GROUP BY source")
        rows = {str(source): last_seen for source, last_seen in cursor.fetchall()}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            # A successful empty scan is different from a stopped collector.
            # Keep inventory freshness warnings separate from cycle liveness.
            for source, threshold_hours in stale_hours.items():
                budget_startup_grace = False
                if source.lower() == "yad2":
                    budget_stop = conn.execute("""SELECT max(created_at) FROM events
                        WHERE event_type='source_poll_budget_exhausted'
                        AND lower(json_extract(payload_json,'$.source'))='yad2'""").fetchone()[0]
                    parsed_stop = _parse_datetime(budget_stop) if budget_stop else None
                    if parsed_stop and parsed_stop.date() == now.date():
                        continue
                    # During recovery the first instrumented run can meet an
                    # already exhausted budget. Allow the normal overnight gap
                    # until a real success arrives; never grant indefinite grace.
                    budget_startup_grace = bool(parsed_stop and
                        timedelta(0) <= now-parsed_stop <= timedelta(hours=threshold_hours))
                last_cycle = conn.execute("""SELECT max(created_at) FROM events
                    WHERE event_type='source_poll_completed'
                    AND json_extract(payload_json,'$.source')=?""", (source,)).fetchone()[0]
                if last_cycle:
                    parsed_cycle = _parse_datetime(last_cycle)
                    cycle_hours = env_int(f"OLLY_HEALTH_{source.upper()}_CYCLE_STALE_HOURS", threshold_hours)
                    if parsed_cycle and now - parsed_cycle > timedelta(hours=cycle_hours):
                        issues.append(HealthIssue("critical", f"collector:{source}:stale",
                            f"{source}: no successful collection cycle for more than {cycle_hours}h."))
                elif env_bool("OLLY_HEALTH_REQUIRE_COLLECTION_CYCLES", default=False) and not budget_startup_grace:
                    issues.append(HealthIssue("critical", f"collector:{source}:missing",
                        f"{source}: no successful collection cycle recorded."))

    for source, threshold_hours in stale_hours.items():
        last_seen_raw = rows.get(source)
        if not last_seen_raw:
            issues.append(HealthIssue("warning", f"source:{source}:missing", f"{source} has no listings in the database."))
            continue
        last_seen = _parse_datetime(last_seen_raw)
        if last_seen is None:
            issues.append(
                HealthIssue("warning", f"source:{source}:bad-time", f"{source} latest listing time is unreadable: {last_seen_raw}")
            )
            continue
        age = now - last_seen
        if age > timedelta(hours=threshold_hours):
            issues.append(
                HealthIssue(
                    "warning",
                    f"source:{source}:stale",
                    f"{source} has been silent for {int(age.total_seconds() // 3600)}h; threshold is {threshold_hours}h.",
                )
            )
    return issues


def _source_stale_hours_from_env() -> dict[str, int]:
    value = env(
        "OLLY_HEALTH_SOURCE_STALE_HOURS",
        "Komo=12,Realta=48",
    )
    result: dict[str, int] = {}
    for item in _split_csv(value):
        if "=" not in item:
            continue
        source, hours = item.split("=", 1)
        result[source.strip()] = int(hours.strip())
    return result


def _systemctl_is_active(name: str, runner: CommandRunner) -> str:
    result = runner(["systemctl", "is-active", name])
    return (result.stdout or result.stderr or "unknown").strip() or "unknown"


def _journalctl(unit_name: str, runner: CommandRunner, *, lines: int) -> str:
    result = runner(["journalctl", "-u", unit_name, "-n", str(lines), "--no-pager"])
    return (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")


def _run_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, text=True, capture_output=True, check=False)
    except FileNotFoundError as exc:
        return subprocess.CompletedProcess(command, 127, stdout="", stderr=str(exc))


def _parse_int_metric(log: str, label: str) -> list[int]:
    pattern = re.compile(rf"{re.escape(label)}:\s*(\d+)")
    return [int(match.group(1)) for match in pattern.finditer(log)]


def _has_consecutive_zero_runs(values: list[int], threshold: int) -> bool:
    if threshold <= 0:
        return False
    return len(values) >= threshold and all(value == 0 for value in values[-threshold:])


def _has_consecutive_positive_runs(values: list[int], threshold: int) -> bool:
    if threshold <= 0:
        return False
    return len(values) >= threshold and all(value > 0 for value in values[-threshold:])


def _zero_run_threshold(env_name: str, *, default: int) -> int:
    return _metric_threshold(env_name, default=default)


def _metric_threshold(env_name: str, *, default: int) -> int:
    value = env(env_name)
    if not value:
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return max(parsed, 1)


def _parse_telegram_runs(log: str) -> list[dict[str, object]]:
    pattern = re.compile(
        r"telegram_import\s+channels=(?P<channels>\d+)\s+fetched=(?P<fetched>\d+)\s+"
        r"new=(?P<new>\d+)\s+updated=(?P<updated>\d+)\s+failed_channels=(?P<failed>\d+)\s+"
        r"errors=(?P<errors>\S+)"
    )
    runs: list[dict[str, object]] = []
    for match in pattern.finditer(log):
        runs.append(
            {
                "channels": int(match.group("channels")),
                "fetched": int(match.group("fetched")),
                "new": int(match.group("new")),
                "updated": int(match.group("updated")),
                "failed_channels": int(match.group("failed")),
                "errors": match.group("errors"),
            }
        )
    return runs


def _split_csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def _parse_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    normalized = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed = datetime.strptime(normalized, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _alert_signature(report: HealthReport) -> str:
    keys = sorted(f"{issue.severity}:{issue.key}" for issue in report.issues)
    return hashlib.sha256("\n".join(keys).encode("utf-8")).hexdigest()


def _read_alert_state(path: Path) -> dict[str, object]:
    try:
        with path.open("r", encoding="utf-8") as state_file:
            payload = json.load(state_file)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_alert_state(path: Path, signature: str, sent_at: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"signature": signature, "sent_at": sent_at.astimezone(timezone.utc).isoformat(timespec="seconds")}
    with path.open("w", encoding="utf-8") as state_file:
        json.dump(payload, state_file, ensure_ascii=False, sort_keys=True)
        state_file.write("\n")


def _check_delivery_attempts(db_path: Path) -> list[HealthIssue]:
    if not db_path.exists():
        return []
    with sqlite3.connect(f'file:{db_path}?mode=ro', uri=True) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='delivery_attempts'").fetchone():
            return []
        count = conn.execute("""SELECT count(*) FROM delivery_attempts
            WHERE state='uncertain' OR (state='sending' AND updated_at<datetime('now','-15 minutes'))""").fetchone()[0]
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name='notification_attempts'").fetchone():
            count += conn.execute("""SELECT count(*) FROM notification_attempts
                WHERE state='uncertain' OR (state='sending' AND updated_at<datetime('now','-15 minutes'))""").fetchone()[0]
    if count:
        return [HealthIssue('warning', 'delivery:uncertain',
                            f'{count} listing deliveries need review; automatic retries paused to avoid duplicates.')]
    return []


def _check_scheduled_backup(db_path: Path, now: datetime) -> list[HealthIssue]:
    folder = db_path.parent / 'backups'
    if not folder.exists():
        return []
    copies = list(folder.glob('diracle_*_scheduled.db'))
    if not copies:
        return [HealthIssue('warning', 'backup:missing', 'No verified scheduled database backup found.')]
    age_hours = (now.timestamp() - max(p.stat().st_mtime for p in copies)) / 3600
    if age_hours > 36:
        return [HealthIssue('critical', 'backup:stale', f'Latest scheduled backup is {age_hours:.0f} hours old.')]
    return []
