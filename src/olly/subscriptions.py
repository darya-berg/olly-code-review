from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlite3 import Row

from olly.config import env


TRIAL_DAYS = 2
DEFAULT_SUBSCRIPTION_LAUNCH_AT = "2026-05-27 00:00:00"
SUBSCRIPTION_LAUNCH_AT = env("OLLY_SUBSCRIPTION_LAUNCH_AT", DEFAULT_SUBSCRIPTION_LAUNCH_AT) or DEFAULT_SUBSCRIPTION_LAUNCH_AT
PLAN_DURATIONS_DAYS = {
    "week": 7,
    "two_weeks": 14,
    "month": 30,
}


@dataclass(frozen=True)
class InvoicePayload:
    user_id: int
    plan_id: str
    price: int


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def format_db_datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime("%Y-%m-%d %H:%M:%S")


def parse_db_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    for candidate in (value, value.replace("T", " ").replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    return None


def parse_invoice_payload(payload: str) -> InvoicePayload | None:
    parts = payload.split(":")
    if len(parts) != 4 or parts[0] != "olly_subscribe":
        return None
    try:
        user_id = int(parts[1])
        price = int(parts[3])
    except ValueError:
        return None
    plan_id = parts[2]
    if plan_id not in PLAN_DURATIONS_DAYS:
        return None
    return InvoicePayload(user_id=user_id, plan_id=plan_id, price=price)


def is_user_before_subscription_launch(user_row: Row | None, *, launch_at: str = SUBSCRIPTION_LAUNCH_AT) -> bool:
    if user_row is None:
        return False
    created_at = parse_db_datetime(str(user_row["created_at"]))
    launch_datetime = parse_db_datetime(launch_at)
    return bool(created_at and launch_datetime and created_at < launch_datetime)


def access_is_active(access_row: Row | None, *, now: datetime | None = None) -> bool:
    if access_row is None:
        return False
    current = now or utcnow()
    paid_until = parse_db_datetime(access_row["paid_until"])
    trial_ends_at = parse_db_datetime(access_row["trial_ends_at"])
    return bool((paid_until and paid_until > current) or (trial_ends_at and trial_ends_at > current))


def paid_extension_base(access_row: Row | None, *, now: datetime | None = None) -> datetime:
    current = now or utcnow()
    candidates = [current]
    if access_row is not None:
        for field_name in ("paid_until", "trial_ends_at"):
            value = parse_db_datetime(access_row[field_name])
            if value and value > current:
                candidates.append(value)
    return max(candidates)


def trial_end_for(started_at: datetime) -> datetime:
    return started_at + timedelta(days=TRIAL_DAYS)
