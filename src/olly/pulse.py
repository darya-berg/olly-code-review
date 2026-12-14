from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from sqlite3 import Row
from typing import Any
from zoneinfo import ZoneInfo

from olly.db import Database


@dataclass(frozen=True)
class PulseStats:
    users_total: int
    users_new_24h: int
    users_with_active_searches: int
    searches_total: int
    searches_active: int
    searches_new_24h: int
    notifications_24h: int
    notifications_total: int
    rejected_24h: int
    support_24h: int
    payments_24h: int
    fresh_by_source: list[tuple[str, int]]


@dataclass(frozen=True)
class PulseAlert:
    key: str
    message: str


@dataclass(frozen=True)
class DailyPulseReport:
    stats: PulseStats
    users_with_three_rejections_24h: int
    delivery_slots_total: int
    delivery_slots_with_sent: int
    delivery_zero_slots_with_fresh: int
    risks: list[str]
    generated_at: datetime
    timezone_name: str


@dataclass(frozen=True)
class PulseSourceSummary:
    source: str
    total: int
    fresh_24h: int
    sent_24h: int
    last_seen_at: str | None


def build_pulse_stats(db_path: Path, *, now: datetime | None = None) -> PulseStats:
    cutoff_24h = _sqlite_time((now or datetime.now(timezone.utc)).astimezone(timezone.utc) - timedelta(hours=24))
    with _connect(db_path) as conn:
        return PulseStats(
            users_total=_count(conn, "SELECT COUNT(*) FROM users"),
            users_new_24h=_count(conn, "SELECT COUNT(*) FROM users WHERE created_at >= ?", (cutoff_24h,)),
            users_with_active_searches=_count(
                conn,
                """
                SELECT COUNT(DISTINCT s.user_id)
                FROM searches s
                JOIN users u ON u.telegram_user_id = s.user_id
                WHERE s.is_active = 1 AND u.notifications_enabled = 1
                """,
            ),
            searches_total=_count(conn, "SELECT COUNT(*) FROM searches"),
            searches_active=_count(conn, "SELECT COUNT(*) FROM searches WHERE is_active = 1"),
            searches_new_24h=_count(conn, "SELECT COUNT(*) FROM searches WHERE created_at >= ?", (cutoff_24h,)),
            notifications_24h=_count(
                conn,
                "SELECT COUNT(*) FROM sent_notifications WHERE sent_at >= ?",
                (cutoff_24h,),
            ),
            notifications_total=_count(conn, "SELECT COUNT(*) FROM sent_notifications"),
            rejected_24h=_count(
                conn,
                """
                SELECT COUNT(*)
                FROM events
                WHERE event_type = 'listing_rejected_by_user'
                  AND created_at >= ?
                """,
                (cutoff_24h,),
            ),
            support_24h=_count(
                conn,
                """
                SELECT COUNT(*)
                FROM support_messages
                WHERE direction = 'user'
                  AND created_at >= ?
                """,
                (cutoff_24h,),
            ),
            payments_24h=_count(
                conn,
                "SELECT COUNT(*) FROM telegram_payments WHERE created_at >= ?",
                (cutoff_24h,),
            ),
            fresh_by_source=_fresh_by_source(conn, cutoff_24h=cutoff_24h),
        )


def format_pulse_stats(stats: PulseStats) -> str:
    lines = [
        "✨ Olly Pulse: статистика за 24 часа",
        "",
        "Пользователи:",
        f"- всего: {stats.users_total}",
        f"- новых за 24ч: {stats.users_new_24h}",
        f"- с активным поиском: {stats.users_with_active_searches}",
        "",
        "Поиски:",
        f"- всего: {stats.searches_total}",
        f"- активных: {stats.searches_active}",
        f"- создано за 24ч: {stats.searches_new_24h}",
        "",
        "Отправки и качество:",
        f"- отправлено за 24ч: {stats.notifications_24h}",
        f"- отправлено всего: {stats.notifications_total}",
        f"- нажали «Не подходит» за 24ч: {stats.rejected_24h}",
        f"- сообщений в поддержку за 24ч: {stats.support_24h}",
        f"- платежей за 24ч: {stats.payments_24h}",
    ]
    if stats.fresh_by_source:
        lines.extend(["", "Свежие объявления по источникам за 24ч:"])
        for source, count in stats.fresh_by_source:
            lines.append(f"- {source}: {count}")
    return "\n".join(lines)


def build_daily_pulse_report(
    db_path: Path,
    *,
    health_risks: list[str] | None = None,
    now: datetime | None = None,
    timezone_name: str = "Asia/Jerusalem",
    delivery_slot_hours: tuple[int, ...] = (7, 10, 13, 16, 19, 22),
) -> DailyPulseReport:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    stats = build_pulse_stats(db_path, now=now)
    with _connect(db_path) as conn:
        users_with_three_rejections = _users_with_three_rejections_24h(conn)
        delivery_summary = _daily_delivery_summary(
            conn,
            now=now,
            timezone_name=timezone_name,
            slot_hours=delivery_slot_hours,
        )
    risks = _daily_risks(
        stats=stats,
        users_with_three_rejections_24h=users_with_three_rejections,
        delivery_zero_slots_with_fresh=delivery_summary["zero_slots_with_fresh"],
        health_risks=health_risks or [],
    )
    return DailyPulseReport(
        stats=stats,
        users_with_three_rejections_24h=users_with_three_rejections,
        delivery_slots_total=delivery_summary["total_slots"],
        delivery_slots_with_sent=delivery_summary["slots_with_sent"],
        delivery_zero_slots_with_fresh=delivery_summary["zero_slots_with_fresh"],
        risks=risks,
        generated_at=now,
        timezone_name=timezone_name,
    )


def format_daily_pulse_report(report: DailyPulseReport) -> str:
    local_now = report.generated_at.astimezone(ZoneInfo(report.timezone_name))
    stats = report.stats
    average_per_active_user = (
        round(stats.notifications_24h / stats.users_with_active_searches, 1)
        if stats.users_with_active_searches
        else 0
    )
    lines = [
        "☀️ Olly Pulse за 24 часа",
        local_now.strftime("%d.%m.%Y, %H:%M"),
        "",
        f"Нужно внимание: {len(report.risks)} пункта" if len(report.risks) != 1 else "Нужно внимание: 1 пункт",
        "",
        "Итог:",
        f"- новых пользователей: {stats.users_new_24h}",
        f"- активных пользователей с поиском: {stats.users_with_active_searches}",
        f"- новых поисков: {stats.searches_new_24h}",
        f"- отправлено квартир: {stats.notifications_24h}",
        f"- среднее на активного пользователя: {average_per_active_user}",
        "",
        "Качество:",
        f"- нажали «Не подходит»: {stats.rejected_24h}",
        f"- пользователей с 3+ отказами: {report.users_with_three_rejections_24h}",
        f"- сообщений в поддержку: {stats.support_24h}",
        "",
        "Источники:",
    ]
    if stats.fresh_by_source:
        lines.extend(f"- {source}: {count} свежих" for source, count in stats.fresh_by_source[:6])
    else:
        lines.append("- свежих объявлений не было")
    lines.extend(
        [
            "",
            "Доставка:",
            f"- слотов доставки: {report.delivery_slots_total}",
            f"- слотов с отправками: {report.delivery_slots_with_sent}",
            f"- слотов с 0 отправок при свежих объявлениях: {report.delivery_zero_slots_with_fresh}",
            "",
            "Риски:",
        ]
    )
    if report.risks:
        lines.extend(f"- {risk}" for risk in report.risks[:4])
    else:
        lines.append("- критичных рисков не видно")
    lines.extend(["", "Команды:", "/stats", "/users", "/journey <user_id>"])
    return "\n".join(lines)


def build_urgent_pulse_alerts(
    db_path: Path,
    *,
    delivery_slot_grace_minutes: int = 30,
    delivery_timezone: str = "Asia/Jerusalem",
    delivery_slot_hours: tuple[int, ...] = (7, 10, 13, 16, 19, 22),
    no_reply_after_seconds: int = 10,
    support_lookback_minutes: int = 120,
    rejection_lookback_minutes: int = 120,
    now: datetime | None = None,
) -> list[PulseAlert]:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    with _connect(db_path) as conn:
        alerts: list[PulseAlert] = []
        alerts.extend(_unanswered_message_alerts(conn, now=now, threshold_seconds=no_reply_after_seconds))
        alerts.extend(_support_message_alerts(conn, lookback_minutes=support_lookback_minutes))
        alerts.extend(_consecutive_rejection_alerts(conn, lookback_minutes=rejection_lookback_minutes))
        delivery_alert = _delivery_slot_alert(
            conn,
            now=now,
            grace_minutes=delivery_slot_grace_minutes,
            timezone_name=delivery_timezone,
            slot_hours=delivery_slot_hours,
        )
        if delivery_alert is not None:
            alerts.append(delivery_alert)
        return alerts


def format_urgent_pulse_alert(alert: PulseAlert) -> str:
    return alert.message


def format_pulse_users(db: Database, *, limit: int = 20) -> str:
    users = db.list_admin_user_summaries(limit=limit)
    if not users:
        return "✨ Пользователей пока нет."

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
    return "\n".join(lines)


def build_pulse_sources(
    db_path: Path,
    *,
    limit: int = 10,
    now: datetime | None = None,
) -> list[PulseSourceSummary]:
    cutoff_24h = _sqlite_time((now or datetime.now(timezone.utc)).astimezone(timezone.utc) - timedelta(hours=24))
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                l.source,
                COUNT(*) AS total,
                SUM(CASE WHEN l.first_seen_at >= ? THEN 1 ELSE 0 END) AS fresh_24h,
                SUM(CASE WHEN sn.sent_at >= ? THEN 1 ELSE 0 END) AS sent_24h,
                MAX(l.first_seen_at) AS last_seen_at
            FROM listings l
            LEFT JOIN sent_notifications sn ON sn.listing_id = l.id
            GROUP BY l.source
            ORDER BY fresh_24h DESC, last_seen_at DESC, l.source ASC
            LIMIT ?
            """,
            (cutoff_24h, cutoff_24h, int(limit)),
        ).fetchall()
    return [
        PulseSourceSummary(
            source=str(row["source"] or "unknown"),
            total=int(row["total"] or 0),
            fresh_24h=int(row["fresh_24h"] or 0),
            sent_24h=int(row["sent_24h"] or 0),
            last_seen_at=str(row["last_seen_at"]) if row["last_seen_at"] else None,
        )
        for row in rows
    ]


def format_pulse_sources(sources: list[PulseSourceSummary], *, now: datetime | None = None) -> str:
    if not sources:
        return "✨ Источников пока нет: в базе нет объявлений."

    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    lines = ["✨ Источники Olly", "", "За 24 часа:"]
    for source in sources:
        age = _age_label(source.last_seen_at, now=now)
        lines.append(
            f"- {source.source}: {source.fresh_24h} свежих, "
            f"{source.sent_24h} отправлено, всего {source.total}, последнее: {age}"
        )
    return "\n".join(lines)


def format_pulse_journey(db: Database, telegram_user_id: int, *, limit: int = 20) -> str:
    user_profile = db.get_user_profile(telegram_user_id)
    if user_profile is None:
        return "✨ Пользователь не найден в базе."

    events = db.list_user_journey_events(telegram_user_id, limit=limit)
    if not events:
        return "✨ У этого пользователя пока нет событий пути."

    lines = [f"✨ Путь пользователя {telegram_user_id}:"]
    for event in reversed(events):
        lines.append(f"- {event['created_at']} · {_format_journey_event(event)}")
    return _truncate_message("\n".join(lines))


def _support_message_alerts(conn: sqlite3.Connection, *, lookback_minutes: int) -> list[PulseAlert]:
    rows = conn.execute(
        """
        SELECT id, user_id, username, first_name, message_text, created_at
        FROM support_messages
        WHERE direction = 'user'
          AND created_at >= datetime('now', ?)
        ORDER BY id ASC
        LIMIT 20
        """,
        (f"-{int(lookback_minutes)} minutes",),
    ).fetchall()
    alerts: list[PulseAlert] = []
    for row in rows:
        user_label = _format_user_label(row["user_id"], row["username"], row["first_name"])
        alerts.append(
            PulseAlert(
                key=f"support:{row['id']}",
                message="\n".join(
                    [
                        "💬 Olly Pulse support",
                        "",
                        f"{user_label} написал в поддержку:",
                        f"“{_trim(row['message_text'], limit=500)}”",
                        "",
                        "Команды:",
                        f"/journey {row['user_id']}",
                    ]
                ),
            )
        )
    return alerts


def _unanswered_message_alerts(conn: sqlite3.Connection, *, now: datetime, threshold_seconds: int) -> list[PulseAlert]:
    cutoff = _sqlite_time(now - timedelta(seconds=int(threshold_seconds)))
    rows = conn.execute(
        """
        SELECT
            e.id,
            e.created_at,
            e.user_id,
            e.chat_id,
            e.payload_json,
            u.username,
            u.first_name
        FROM events e
        LEFT JOIN users u ON u.telegram_user_id = e.user_id
        WHERE e.event_type = 'message_received'
          AND e.created_at <= ?
          AND NOT EXISTS (
              SELECT 1
              FROM events r
              WHERE r.user_id = e.user_id
                AND r.chat_id = e.chat_id
                AND r.id > e.id
                AND r.event_type IN ('first_reply_sent', 'bot_message_sent')
          )
        ORDER BY e.created_at ASC, e.id ASC
        LIMIT 20
        """,
        (cutoff,),
    ).fetchall()

    alerts: list[PulseAlert] = []
    for row in rows:
        payload = _load_event_payload(row["payload_json"])
        user_label = _format_user_label(row["user_id"], row["username"], row["first_name"])
        alerts.append(
            PulseAlert(
                key=f"no-reply:{row['id']}",
                message="\n".join(
                    [
                        "⚠️ Olly Pulse alert",
                        "",
                        f"{user_label} не получил ответ за {int(threshold_seconds)} секунд.",
                        f"Сообщение: “{_trim(payload.get('text'), limit=500)}”",
                        f"Получено: {row['created_at']}",
                        "",
                        "Команды:",
                        f"/journey {row['user_id']}",
                    ]
                ),
            )
        )
    return alerts


def _consecutive_rejection_alerts(conn: sqlite3.Connection, *, lookback_minutes: int) -> list[PulseAlert]:
    rows = conn.execute(
        """
        SELECT
            e.id,
            e.user_id,
            e.created_at,
            e.event_type,
            u.username,
            u.first_name,
            l.source AS listing_source,
            l.title AS listing_title,
            l.url AS listing_url
        FROM events e
        LEFT JOIN users u ON u.telegram_user_id = e.user_id
        LEFT JOIN listings l ON l.id = e.listing_id
        WHERE e.user_id IS NOT NULL
          AND e.event_type IN ('listing_sent', 'listing_rejected_by_user', 'listing_rejection_restored')
          AND e.created_at >= datetime('now', ?)
        ORDER BY e.user_id ASC, e.created_at DESC, e.id DESC
        LIMIT 500
        """,
        (f"-{int(lookback_minutes)} minutes",),
    ).fetchall()

    by_user: dict[int, list[Row]] = {}
    for row in rows:
        by_user.setdefault(int(row["user_id"]), []).append(row)

    alerts: list[PulseAlert] = []
    for user_id, user_rows in by_user.items():
        latest_three = user_rows[:3]
        if len(latest_three) < 3:
            continue
        if any(row["event_type"] != "listing_rejected_by_user" for row in latest_three):
            continue
        latest = latest_three[0]
        user_label = _format_user_label(user_id, latest["username"], latest["first_name"])
        listing_lines = []
        for row in latest_three:
            title = row["listing_title"] or row["listing_url"] or "-"
            source = row["listing_source"] or "-"
            listing_lines.append(f"- {source}: {_trim(title, limit=120)}")
        alerts.append(
            PulseAlert(
                key=f"reject3:{user_id}:{latest['id']}",
                message="\n".join(
                    [
                        "⚠️ Olly Pulse alert",
                        "",
                        f"{user_label} нажал «Не подходит» 3 раза подряд.",
                        "",
                        "Последние отклоненные варианты:",
                        *listing_lines,
                        "",
                        "Возможная причина:",
                        "матчинг слишком широкий или не учитывает важный критерий.",
                        "",
                        "Команды:",
                        f"/journey {user_id}",
                    ]
                ),
            )
        )
    return alerts


def _delivery_slot_alert(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    grace_minutes: int,
    timezone_name: str,
    slot_hours: tuple[int, ...],
) -> PulseAlert | None:
    slot = _latest_due_delivery_slot(
        now=now,
        timezone_name=timezone_name,
        slot_hours=slot_hours,
        grace_minutes=grace_minutes,
    )
    if slot is None:
        return None

    previous_slot_start, slot_start, local_now = slot
    previous_slot_utc = previous_slot_start.astimezone(timezone.utc)
    slot_start_utc = slot_start.astimezone(timezone.utc)
    now_utc = local_now.astimezone(timezone.utc)

    active_users = _count(
        conn,
        """
        SELECT COUNT(DISTINCT s.user_id)
        FROM searches s
        JOIN users u ON u.telegram_user_id = s.user_id
        WHERE s.is_active = 1
          AND u.notifications_enabled = 1
        """,
    )
    if active_users == 0:
        return None

    sent_in_slot = _count(
        conn,
        """
        SELECT COUNT(*)
        FROM sent_notifications
        WHERE sent_at >= ?
          AND sent_at <= ?
        """,
        (_sqlite_time(slot_start_utc), _sqlite_time(now_utc)),
    )
    if sent_in_slot > 0:
        return None

    delivery_runs = _count(
        conn,
        """
        SELECT COUNT(*)
        FROM events
        WHERE event_type = 'delivery_run_completed'
          AND created_at >= ?
          AND created_at <= ?
        """,
        (_sqlite_time(slot_start_utc), _sqlite_time(now_utc)),
    )

    fresh_listings = _count(
        conn,
        """
        SELECT COUNT(*)
        FROM listings
        WHERE first_seen_at >= ?
          AND first_seen_at <= ?
        """,
        (_sqlite_time(previous_slot_utc), _sqlite_time(now_utc)),
    )
    if fresh_listings == 0:
        return None

    row = conn.execute("SELECT MAX(sent_at) AS last_sent_at FROM sent_notifications").fetchone()
    last_sent_at = str(row["last_sent_at"] or "-") if row is not None else "-"
    active_searches = _count(conn, "SELECT COUNT(*) FROM searches WHERE is_active = 1")
    latest_run = conn.execute(
        """
        SELECT created_at, payload_json
        FROM events
        WHERE event_type = 'delivery_run_completed'
          AND created_at >= ?
          AND created_at <= ?
        ORDER BY created_at DESC, id DESC
        LIMIT 1
        """,
        (_sqlite_time(slot_start_utc), _sqlite_time(now_utc)),
    ).fetchone()
    latest_run_stats = _load_event_payload(latest_run["payload_json"]) if latest_run else {}
    if delivery_runs > 0 and _delivery_run_skipped_only_already_delivered(latest_run_stats):
        return None
    reason = "слот доставки не завершался" if delivery_runs == 0 else "слот доставки завершился, но отправил 0 объявлений"
    slot_label = slot_start.strftime("%Y-%m-%d %H:%M")
    slot_key = slot_start.strftime("%Y%m%dT%H%M")
    return PulseAlert(
        key=f"delivery-slot:{slot_key}:runs-{delivery_runs}:sent-0:fresh-{fresh_listings}",
        message="\n".join(
            [
                "⚠️ Olly Pulse alert",
                "",
                f"После слота {slot_label} по Израилю клиентам ничего не отправлено.",
                f"Причина проверки: {reason}.",
                "",
                f"Активных пользователей с поиском: {active_users}",
                f"Активных поисков: {active_searches}",
                f"Свежих объявлений с прошлого слота: {fresh_listings}",
                f"Запусков delivery после слота: {delivery_runs}",
                f"Отправлено после слота: {sent_in_slot}",
                f"Последняя отправка: {last_sent_at}",
                _format_delivery_run_stats(latest_run_stats),
                "",
                "Проверить:",
                "- matching",
                "- delivery caps",
                "- лог diracle-delivery.service",
                "",
                "Команды:",
                "/stats",
            ]
        ),
    )


def _latest_due_delivery_slot(
    *,
    now: datetime,
    timezone_name: str,
    slot_hours: tuple[int, ...],
    grace_minutes: int,
) -> tuple[datetime, datetime, datetime] | None:
    if not slot_hours:
        return None

    local_tz = ZoneInfo(timezone_name)
    local_now = now.astimezone(local_tz)
    sorted_hours = sorted(set(int(hour) for hour in slot_hours))
    candidate_slots = [
        local_now.replace(hour=hour, minute=0, second=0, microsecond=0)
        for hour in sorted_hours
        if local_now.replace(hour=hour, minute=0, second=0, microsecond=0) <= local_now
    ]
    if not candidate_slots:
        slot_start = (local_now - timedelta(days=1)).replace(
            hour=sorted_hours[-1],
            minute=0,
            second=0,
            microsecond=0,
        )
    else:
        slot_start = candidate_slots[-1]

    if local_now < slot_start + timedelta(minutes=grace_minutes):
        return None

    previous_candidates = [
        local_now.replace(hour=hour, minute=0, second=0, microsecond=0)
        for hour in sorted_hours
        if local_now.replace(hour=hour, minute=0, second=0, microsecond=0) < slot_start
    ]
    if previous_candidates:
        previous_slot_start = previous_candidates[-1]
    else:
        previous_slot_start = (slot_start - timedelta(days=1)).replace(
            hour=sorted_hours[-1],
            minute=0,
            second=0,
            microsecond=0,
        )
    return previous_slot_start, slot_start, local_now


def _users_with_three_rejections_24h(conn: sqlite3.Connection) -> int:
    rows = conn.execute(
        """
        SELECT user_id
        FROM events
        WHERE event_type = 'listing_rejected_by_user'
          AND user_id IS NOT NULL
          AND created_at >= datetime('now', '-24 hours')
        GROUP BY user_id
        HAVING COUNT(*) >= 3
        """
    ).fetchall()
    return len(rows)


def _daily_delivery_summary(
    conn: sqlite3.Connection,
    *,
    now: datetime,
    timezone_name: str,
    slot_hours: tuple[int, ...],
) -> dict[str, int]:
    slots = _delivery_slots_since(
        now=now,
        timezone_name=timezone_name,
        slot_hours=slot_hours,
        since=now - timedelta(hours=24),
    )
    active_users = _count(
        conn,
        """
        SELECT COUNT(DISTINCT s.user_id)
        FROM searches s
        JOIN users u ON u.telegram_user_id = s.user_id
        WHERE s.is_active = 1
          AND u.notifications_enabled = 1
        """,
    )
    slots_with_sent = 0
    zero_slots_with_fresh = 0
    for index, slot_start in enumerate(slots):
        previous_slot = slots[index - 1] if index > 0 else slot_start - timedelta(hours=3)
        slot_end = slots[index + 1] if index + 1 < len(slots) else now
        sent = _count(
            conn,
            """
            SELECT COUNT(*)
            FROM sent_notifications
            WHERE sent_at >= ?
              AND sent_at < ?
            """,
            (_sqlite_time(slot_start), _sqlite_time(slot_end)),
        )
        if sent > 0:
            slots_with_sent += 1
            continue
        fresh = _count(
            conn,
            """
            SELECT COUNT(*)
            FROM listings
            WHERE first_seen_at >= ?
              AND first_seen_at < ?
            """,
            (_sqlite_time(previous_slot), _sqlite_time(slot_end)),
        )
        if active_users > 0 and fresh > 0:
            zero_slots_with_fresh += 1
    return {
        "total_slots": len(slots),
        "slots_with_sent": slots_with_sent,
        "zero_slots_with_fresh": zero_slots_with_fresh,
    }


def _delivery_slots_since(
    *,
    now: datetime,
    timezone_name: str,
    slot_hours: tuple[int, ...],
    since: datetime,
) -> list[datetime]:
    if not slot_hours:
        return []
    local_tz = ZoneInfo(timezone_name)
    local_now = now.astimezone(local_tz)
    local_since = since.astimezone(local_tz)
    sorted_hours = sorted(set(int(hour) for hour in slot_hours))
    slots: list[datetime] = []
    current_day = local_since.replace(hour=0, minute=0, second=0, microsecond=0)
    end_day = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
    while current_day <= end_day:
        for hour in sorted_hours:
            slot = current_day.replace(hour=hour, minute=0, second=0, microsecond=0)
            if local_since < slot <= local_now:
                slots.append(slot.astimezone(timezone.utc))
        current_day += timedelta(days=1)
    return slots


def _daily_risks(
    *,
    stats: PulseStats,
    users_with_three_rejections_24h: int,
    delivery_zero_slots_with_fresh: int,
    health_risks: list[str],
) -> list[str]:
    risks = list(health_risks)
    if delivery_zero_slots_with_fresh > 0:
        risks.append(f"{delivery_zero_slots_with_fresh} delivery-слот с 0 отправок при свежих объявлениях")
    if users_with_three_rejections_24h > 0:
        risks.append(f"{users_with_three_rejections_24h} пользователь часто отклоняет варианты")
    if stats.support_24h > 0:
        risks.append(f"{stats.support_24h} сообщений в поддержку за 24 часа")
    if stats.notifications_24h == 0 and stats.users_with_active_searches > 0:
        risks.append("за 24 часа не было отправок при активных поисках")
    return _dedupe_text(risks)[:4]


def _dedupe_text(values: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def _sqlite_time(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _format_delivery_run_stats(payload: dict[str, Any]) -> str:
    if not payload:
        return "Последний запуск в этом слоте: не найден"
    stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else payload
    listings = stats.get("listings", "-")
    matched = stats.get("matched", "-")
    duplicates = stats.get("duplicates_suppressed", "-")
    already_delivered = stats.get("already_delivered_skipped", "-")
    slot_cap = stats.get("slot_cap_skipped", "-")
    daily_cap = stats.get("daily_cap_skipped", "-")
    return (
        "Последний запуск в этом слоте: "
        f"просмотрено {listings}, матчей {matched}, "
        f"дубликатов {duplicates}, уже показано {already_delivered}, "
        f"slot cap {slot_cap}, daily cap {daily_cap}"
    )


def _delivery_run_skipped_only_already_delivered(payload: dict[str, Any]) -> bool:
    if not payload:
        return False
    stats = payload.get("stats") if isinstance(payload.get("stats"), dict) else payload
    if not isinstance(stats, dict):
        return False
    matched = _stats_int(stats.get("matched"))
    sent = _stats_int(stats.get("sent"))
    already_delivered = _stats_int(stats.get("already_delivered_skipped"))
    if matched <= 0 or sent != 0 or already_delivered < matched:
        return False
    blocking_skips = (
        "duplicates_suppressed",
        "slot_cap_skipped",
        "daily_cap_skipped",
    )
    return all(_stats_int(stats.get(key)) == 0 for key in blocking_skips)


def _stats_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _count(conn: sqlite3.Connection, query: str, params: tuple[object, ...] = ()) -> int:
    row = conn.execute(query, params).fetchone()
    return int(row[0] or 0)


def _fresh_by_source(conn: sqlite3.Connection, *, cutoff_24h: str) -> list[tuple[str, int]]:
    rows = conn.execute(
        """
        SELECT source, COUNT(*) AS count
        FROM listings
        WHERE first_seen_at >= ?
        GROUP BY source
        ORDER BY count DESC, source ASC
        LIMIT 8
        """,
        (cutoff_24h,),
    ).fetchall()
    return [(str(row["source"] or "unknown"), int(row["count"] or 0)) for row in rows]


def _format_journey_event(event: Row) -> str:
    payload = _load_event_payload(event["payload_json"])
    event_type = event["event_type"]
    if event_type == "user_message_received":
        return f"написал: {_trim(payload.get('text'))}"
    if event_type == "parse_result":
        parsed = payload.get("parsed") if isinstance(payload.get("parsed"), dict) else {}
        city = parsed.get("city") or parsed.get("city_options") or "-"
        price = parsed.get("max_price") or "-"
        rooms = parsed.get("rooms") or parsed.get("rooms_options") or "-"
        status = "готово" if payload.get("completed") else "ждет уточнение"
        return f"понял запрос ({status}): город {city}, до {price}, комнаты {rooms}"
    if event_type in {"search_created", "search_updated"}:
        return f"{event_type.replace('_', ' ')}: {_trim(payload.get('raw_query'))}"
    if event_type == "search_paused":
        return "поиск поставлен на паузу"
    if event_type == "search_resumed":
        return "поиск возобновлен"
    if event_type == "listing_sent":
        source = payload.get("source") or event["listing_source"] or "-"
        title = event["listing_title"] or "-"
        return f"отправлена квартира: {source} · {_trim(title, limit=80)}"
    if event_type == "listing_rejected_by_user":
        return f"нажал Не подходит: {event['listing_url'] or event['listing_external_id'] or '-'}"
    if event_type == "button_clicked":
        return f"нажал кнопку: {payload.get('callback_data') or '-'}"
    if event_type == "support_message_received":
        return f"написал в поддержку: {_trim(payload.get('text'))}"
    return event_type.replace("_", " ")


def _load_event_payload(payload_json: str | None) -> dict[str, Any]:
    if not payload_json:
        return {}
    try:
        payload = json.loads(payload_json)
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _format_user_label(user_id: object, username: object, first_name: object) -> str:
    username_text = f"@{username}" if username else "без username"
    first_name_text = str(first_name or "без имени")
    return f"Пользователь {user_id} · {first_name_text} ({username_text})"


def _age_label(value: str | None, *, now: datetime) -> str:
    parsed = _parse_datetime(value)
    if parsed is None:
        return "-"
    delta = max(now - parsed, timedelta())
    minutes = int(delta.total_seconds() // 60)
    if minutes < 60:
        return f"{minutes} мин назад"
    hours = minutes // 60
    if hours < 48:
        return f"{hours} ч назад"
    return f"{hours // 24} д назад"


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


def _trim(value: object, limit: int = 120) -> str:
    text = "" if value is None else str(value)
    text = " ".join(text.split())
    if len(text) <= limit:
        return text or "-"
    return text[:limit].rstrip() + "..."


def _truncate_message(text: str, limit: int = 3900) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n..."
