from __future__ import annotations

from datetime import datetime, timezone


SQLITE_DATETIME_FORMAT = "%Y-%m-%d %H:%M:%S"


def normalize_source_datetime(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _format_datetime(value)

    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "nil"}:
        return None

    parsed = _parse_datetime(text)
    if parsed is None:
        return text
    return _format_datetime(parsed)


def _parse_datetime(value: str) -> datetime | None:
    candidates = [
        value,
        value.replace("Z", "+00:00"),
        value.replace("T", " "),
    ]
    for candidate in candidates:
        try:
            return datetime.fromisoformat(candidate)
        except ValueError:
            continue
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _format_datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.strftime(SQLITE_DATETIME_FORMAT)
