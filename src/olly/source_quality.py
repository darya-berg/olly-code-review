from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from olly.location_normalization import normalize_location_text
from olly.normalization import normalize_city
from olly.sources.forage_json import marketplace_quality_for_post


DEFAULT_LAUNCH_CITIES = [
    "Тель-Авив",
    "Хайфа",
    "Бат-Ям",
    "Рамат-Ган",
    "Гиватаим",
    "Герцлия",
    "Холон",
    "Петах-Тиква",
    "Нетания",
    "Иерусалим",
    "Ришон-ле-Цион",
    "Реховот",
    "Ашдод",
    "Ашкелон",
    "Беэр-Шева",
    "Кфар-Саба",
    "Раанана",
    "Хадера",
    "Нагария",
    "Эйлат",
    "Тверия",
    "Кирьят-Ям",
    "Кирьят-Моцкин",
    "Кирьят-Бялик",
    "Кирьят-Ата",
]
SOURCE_ORDER = ["Realta", "Facebook Marketplace", "Facebook", "yad2", "Komo", "Telegram"]
YAD2_IMPORT_CITY_BY_SLUG = {
    "tel_aviv": "Тель-Авив",
    "haifa": "Хайфа",
    "bat_yam": "Бат-Ям",
    "ramat_gan": "Рамат-Ган",
    "givatayim": "Гиватаим",
    "herzliya": "Герцлия",
    "holon": "Холон",
    "petah_tikva": "Петах-Тиква",
    "netanya": "Нетания",
    "jerusalem": "Иерусалим",
    "rishon_lezion": "Ришон-ле-Цион",
    "rehovot": "Реховот",
    "ashdod": "Ашдод",
    "ashkelon": "Ашкелон",
    "beer_sheva": "Беэр-Шева",
    "kfar_saba": "Кфар-Саба",
    "ra_anana": "Раанана",
    "hadera": "Хадера",
    "nahariya": "Нагария",
    "eilat": "Эйлат",
    "tiberias": "Тверия",
    "kiryat_yam": "Кирьят-Ям",
    "kiryat_motzkin": "Кирьят-Моцкин",
    "kiryat_bialik": "Кирьят-Бялик",
    "kiryat_ata": "Кирьят-Ата",
}


@dataclass(frozen=True)
class SourceRank:
    source: str
    total: int
    fresh_24h: int
    fresh_7d: int
    cities_24h: int
    cities_total: int
    last_seen_at: str | None


@dataclass(frozen=True)
class CitySourceCoverage:
    city: str
    total: int
    fresh_24h: int
    sources_total: int
    source_fresh_24h: dict[str, int]


@dataclass(frozen=True)
class SourceQualityIssue:
    key: str
    severity: str
    message: str
    recommendation: str


@dataclass(frozen=True)
class SourceQualityReport:
    generated_at: datetime
    source_ranking: list[SourceRank]
    city_coverage: list[CitySourceCoverage]
    issues: list[SourceQualityIssue]


def build_source_quality_report(
    db_path: Path,
    *,
    now: datetime | None = None,
    launch_cities: list[str] | None = None,
    min_fresh_24h: int = 3,
    min_sources: int = 2,
    yad2_import_dir: Path | None = None,
    yad2_wrong_city_ratio: float = 0.25,
    facebook_marketplace_dir: Path | None = None,
    marketplace_min_importable_ratio: float = 0.25,
) -> SourceQualityReport:
    now = now or datetime.now(timezone.utc)
    launch_cities = [_normalize_city_arg(city) for city in (launch_cities or DEFAULT_LAUNCH_CITIES)]
    rows = _load_listing_rows(db_path)
    source_ranking = _source_ranking(rows, now=now)
    city_coverage = _city_coverage(rows, launch_cities=launch_cities, now=now)
    issues = _coverage_issues(city_coverage, min_fresh_24h=min_fresh_24h, min_sources=min_sources)
    if yad2_import_dir is not None:
        issues.extend(_yad2_import_quality_issues(yad2_import_dir, wrong_city_ratio=yad2_wrong_city_ratio))
    if facebook_marketplace_dir is not None:
        issues.extend(
            _facebook_marketplace_quality_issues(
                facebook_marketplace_dir,
                now=now,
                min_importable_ratio=marketplace_min_importable_ratio,
            )
        )
    return SourceQualityReport(
        generated_at=now,
        source_ranking=source_ranking,
        city_coverage=city_coverage,
        issues=issues,
    )


def format_source_quality_report(report: SourceQualityReport, *, summary: bool = False) -> str:
    title = "Olly Source Quality: короткий итог" if summary else "Olly Source Quality"
    lines = [title, f"Время: {report.generated_at.isoformat(timespec='seconds')}", ""]

    if report.issues:
        lines.append("Что чинить:")
        for issue in report.issues[:8 if summary else 20]:
            lines.append(f"- {issue.message} Рекомендация: {issue.recommendation}")
    else:
        lines.append("Критичных просадок покрытия не найдено.")

    lines.append("")
    lines.append("Источники за 24ч / 7д:")
    for rank in report.source_ranking[:6]:
        lines.append(
            f"- {rank.source}: {rank.fresh_24h} / {rank.fresh_7d}, "
            f"города 24ч: {rank.cities_24h}, последнее: {rank.last_seen_at or '-'}"
        )

    if not summary:
        lines.append("")
        lines.append("Города с самым слабым fresh 24ч:")
        weak = sorted(report.city_coverage, key=lambda item: (item.fresh_24h, item.total, item.city))[:10]
        for item in weak:
            source_bits = _top_source_bits(item.source_fresh_24h)
            lines.append(f"- {item.city}: fresh={item.fresh_24h}, sources={item.sources_total}, {source_bits}")

    return "\n".join(lines)


def source_quality_report_to_dict(report: SourceQualityReport) -> dict[str, object]:
    return {
        "generated_at": report.generated_at.isoformat(timespec="seconds"),
        "source_ranking": [rank.__dict__ for rank in report.source_ranking],
        "city_coverage": [coverage.__dict__ for coverage in report.city_coverage],
        "issues": [issue.__dict__ for issue in report.issues],
    }


def _load_listing_rows(db_path: Path) -> list[sqlite3.Row]:
    if not db_path.exists():
        return []
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(listings)").fetchall()}
        if not columns:
            return []
        city_expr = "city" if "city" in columns else "NULL AS city"
        source_posted_expr = "source_posted_at" if "source_posted_at" in columns else "NULL AS source_posted_at"
        first_seen_expr = "first_seen_at" if "first_seen_at" in columns else "CURRENT_TIMESTAMP AS first_seen_at"
        return conn.execute(
            f"""
            SELECT source, {city_expr}, {source_posted_expr}, {first_seen_expr}
            FROM listings
            ORDER BY id DESC
            """
            if "id" in columns
            else f"""
            SELECT source, {city_expr}, {source_posted_expr}, {first_seen_expr}
            FROM listings
            """
        ).fetchall()


def _source_ranking(rows: list[sqlite3.Row], *, now: datetime) -> list[SourceRank]:
    fresh_24h = now - timedelta(hours=24)
    fresh_7d = now - timedelta(days=7)
    grouped: dict[str, list[sqlite3.Row]] = defaultdict(list)
    for row in rows:
        grouped[str(row["source"] or "unknown")].append(row)

    ranks: list[SourceRank] = []
    for source, source_rows in grouped.items():
        fresh_24h_rows = [row for row in source_rows if _is_fresh(_fresh_value(row), fresh_since=fresh_24h)]
        fresh_7d_rows = [row for row in source_rows if _is_fresh(_fresh_value(row), fresh_since=fresh_7d)]
        ranks.append(
            SourceRank(
                source=source,
                total=len(source_rows),
                fresh_24h=len(fresh_24h_rows),
                fresh_7d=len(fresh_7d_rows),
                cities_24h=len(_cities(fresh_24h_rows)),
                cities_total=len(_cities(source_rows)),
                last_seen_at=max((str(row["first_seen_at"] or "") for row in source_rows), default="") or None,
            )
        )
    return sorted(ranks, key=lambda item: (-item.fresh_24h, -item.fresh_7d, _source_sort_key(item.source)))


def _city_coverage(rows: list[sqlite3.Row], *, launch_cities: list[str], now: datetime) -> list[CitySourceCoverage]:
    fresh_24h = now - timedelta(hours=24)
    counts: dict[str, dict[str, dict[str, int]]] = defaultdict(lambda: defaultdict(lambda: {"total": 0, "fresh": 0}))
    for row in rows:
        city = normalize_city(str(row["city"] or "")) or str(row["city"] or "").strip() or "unknown"
        source = str(row["source"] or "unknown")
        counts[city][source]["total"] += 1
        if _is_fresh(_fresh_value(row), fresh_since=fresh_24h):
            counts[city][source]["fresh"] += 1

    result: list[CitySourceCoverage] = []
    for city in launch_cities:
        source_counts = counts.get(city, {})
        result.append(
            CitySourceCoverage(
                city=city,
                total=sum(value["total"] for value in source_counts.values()),
                fresh_24h=sum(value["fresh"] for value in source_counts.values()),
                sources_total=sum(1 for value in source_counts.values() if value["total"] > 0),
                source_fresh_24h={source: value["fresh"] for source, value in sorted(source_counts.items()) if value["fresh"] > 0},
            )
        )
    return result


def _coverage_issues(
    coverage: list[CitySourceCoverage],
    *,
    min_fresh_24h: int,
    min_sources: int,
) -> list[SourceQualityIssue]:
    issues: list[SourceQualityIssue] = []
    for city in coverage:
        if city.fresh_24h < min_fresh_24h:
            issues.append(
                SourceQualityIssue(
                    key=f"coverage:{city.city}:low-fresh",
                    severity="warning",
                    message=f"{city.city}: мало свежих квартир за 24ч ({city.fresh_24h} < {min_fresh_24h}).",
                    recommendation="Проверить source breakdown и усилить город лучшим доступным источником.",
                )
            )
        if city.sources_total < min_sources:
            issues.append(
                SourceQualityIssue(
                    key=f"coverage:{city.city}:low-sources",
                    severity="warning",
                    message=f"{city.city}: мало источников с инвентарем ({city.sources_total} < {min_sources}).",
                    recommendation="Добавить или восстановить второй независимый источник для города.",
                )
            )
    return issues


def _yad2_import_quality_issues(import_dir: Path, *, wrong_city_ratio: float) -> list[SourceQualityIssue]:
    files = sorted(
        [
            *import_dir.glob("*_yad2_*_apify.json"),
            *import_dir.glob("*_yad2_*_playwright.json"),
        ],
        key=lambda path: (path.stat().st_mtime, path.name),
        reverse=True,
    )
    files_by_city: dict[str, list[Path]] = defaultdict(list)
    for path in files:
        requested_city = _requested_city_from_yad2_path(path)
        if not requested_city:
            continue
        files_by_city[requested_city].append(path)

    issues: list[SourceQualityIssue] = []
    for city, city_files in sorted(files_by_city.items()):
        recent_files = city_files[:3]
        if not recent_files:
            continue
        latest_items = _read_yad2_items(recent_files[0])
        if not latest_items:
            empty_count = sum(1 for path in recent_files if not _read_yad2_items(path))
            if empty_count >= 2 and empty_count == len(recent_files):
                issues.append(
                    SourceQualityIssue(
                        key=f"yad2:{city}:empty-results",
                        severity="warning",
                        message=f"Yad2: {city} возвращает пустые файлы ({empty_count} последних файлов).",
                        recommendation="Проверить city code/startUrl; до фикса закрывать город Realta/Facebook/Komo.",
                    )
                )
            continue

        requested_id = normalize_location_text(city).city_id
        wrong = 0
        for item in latest_items:
            raw_city = str(item.get("city") or item.get("cityHebrew") or item.get("city_name") or "")
            actual_id = normalize_location_text(raw_city).city_id
            if requested_id and actual_id and actual_id != requested_id:
                wrong += 1
        if wrong == 0:
            continue
        if wrong / max(len(latest_items), 1) >= wrong_city_ratio:
            issues.append(
                SourceQualityIssue(
                    key=f"yad2:{city}:wrong-city-results",
                    severity="warning",
                    message=f"Yad2: {city} возвращает объявления не из этого города (последний файл).",
                    recommendation="Проверить точный Yad2 actor/city/startUrl или временно полагаться на другие источники.",
                )
            )
    return issues


def _facebook_marketplace_quality_issues(
    import_dir: Path,
    *,
    now: datetime,
    min_importable_ratio: float,
) -> list[SourceQualityIssue]:
    files = sorted(import_dir.glob("*.json"), key=lambda path: path.stat().st_mtime, reverse=True)[:12]
    if not files:
        return [
            SourceQualityIssue(
                key="facebook-marketplace:no-files",
                severity="warning",
                message="Facebook Marketplace: нет JSON-файлов последнего сбора.",
                recommendation="Проверить safe collector, storage_state и путь OLLY_FACEBOOK_MARKETPLACE_JSON_IMPORT_PATH.",
            )
        ]

    issues: list[SourceQualityIssue] = []
    newest_age = now - datetime.fromtimestamp(files[0].stat().st_mtime, tz=timezone.utc)
    if newest_age > timedelta(hours=24):
        issues.append(
            SourceQualityIssue(
                key="facebook-marketplace:stale-files",
                severity="warning",
                message=f"Facebook Marketplace: последний JSON старше 24ч ({_format_age(newest_age)}).",
                recommendation="Проверить diracle-facebook-marketplace-safe.timer/service и login-сессию.",
            )
        )

    total_cards = 0
    importable = 0
    missing_city = 0
    missing_price = 0
    rejection_counts: Counter[str] = Counter()
    for path in files:
        for post in _read_marketplace_posts(path):
            total_cards += 1
            quality = marketplace_quality_for_post(post)
            reason = str(quality["rejection_reason"] or "")
            if reason:
                rejection_counts[reason] += 1
            else:
                importable += 1
            if not quality["city_id"]:
                missing_city += 1
            if quality["price"] is None:
                missing_price += 1

    if total_cards == 0:
        issues.append(
            SourceQualityIssue(
                key="facebook-marketplace:empty-files",
                severity="warning",
                message="Facebook Marketplace: последние JSON-файлы не содержат карточек.",
                recommendation="Проверить collector selectors/session; временно закрывать города Realta/Facebook groups/Komo.",
            )
        )
        return issues

    importable_ratio = importable / total_cards
    if total_cards >= 10 and importable_ratio < min_importable_ratio:
        top_rejections = ", ".join(f"{name}={count}" for name, count in rejection_counts.most_common(3)) or "-"
        issues.append(
            SourceQualityIssue(
                key="facebook-marketplace:low-importable-ratio",
                severity="warning",
                message=(
                    "Facebook Marketplace: мало импортируемых арендных карточек "
                    f"({importable}/{total_cards}, rejects: {top_rejections})."
                ),
                recommendation="Проверить Marketplace фильтры, категорию propertyrentals и качество detail extraction.",
            )
        )

    missing_city_ratio = missing_city / total_cards
    if total_cards >= 10 and missing_city_ratio >= 0.5:
        issues.append(
            SourceQualityIssue(
                key="facebook-marketplace:missing-city",
                severity="warning",
                message=f"Facebook Marketplace: у многих карточек не нормализуется город ({missing_city}/{total_cards}).",
                recommendation="Проверить location parsing и Marketplace city slugs; без города матчер хуже закрывает поиски.",
            )
        )

    missing_price_ratio = missing_price / total_cards
    if total_cards >= 10 and missing_price_ratio >= 0.5:
        issues.append(
            SourceQualityIssue(
                key="facebook-marketplace:missing-price",
                severity="warning",
                message=f"Facebook Marketplace: у многих карточек нет цены ({missing_price}/{total_cards}).",
                recommendation="Проверить detail extraction; без цены объявления часто бесполезны для delivery.",
            )
        )

    return issues


def _read_marketplace_posts(path: Path) -> list[dict[str, object]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    posts = payload.get("posts") if isinstance(payload, dict) else None
    return [post for post in posts if isinstance(post, dict)] if isinstance(posts, list) else []


def _read_yad2_items(path: Path) -> list[dict[str, Any]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    items = payload.get("listings") if isinstance(payload, dict) else payload
    if not isinstance(items, list):
        return []
    return [item for item in items if isinstance(item, dict)]


def _requested_city_from_yad2_path(path: Path) -> str | None:
    match = re.search(r"_yad2_(.+?)_(?:apify|playwright)\.json$", path.name)
    if not match:
        return None
    return YAD2_IMPORT_CITY_BY_SLUG.get(match.group(1))


def _fresh_value(row: sqlite3.Row) -> object:
    source_posted_at = _clean_optional_text(row["source_posted_at"])
    return source_posted_at or row["first_seen_at"]


def _is_fresh(value: object, *, fresh_since: datetime) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "nil"}:
        return False
    for candidate in (text, text.replace("Z", "+00:00")):
        try:
            parsed = datetime.fromisoformat(candidate)
        except ValueError:
            continue
        if parsed.tzinfo is not None:
            parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed >= fresh_since.replace(tzinfo=None)
    return False


def _clean_optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or text.lower() in {"none", "null", "nil"}:
        return None
    return text


def _normalize_city_arg(value: str) -> str:
    stripped = value.strip()
    return normalize_city(stripped) or stripped


def _cities(rows: list[sqlite3.Row]) -> set[str]:
    return {normalize_city(str(row["city"] or "")) or str(row["city"] or "").strip() for row in rows if str(row["city"] or "").strip()}


def _source_sort_key(source: str) -> int:
    try:
        return SOURCE_ORDER.index(source)
    except ValueError:
        return len(SOURCE_ORDER)


def _top_source_bits(source_fresh: dict[str, int]) -> str:
    if not source_fresh:
        return "fresh sources: -"
    ordered = sorted(source_fresh.items(), key=lambda item: (-item[1], _source_sort_key(item[0]), item[0]))
    return "fresh sources: " + ", ".join(f"{source}={count}" for source, count in ordered[:4])


def _format_age(value: timedelta) -> str:
    hours = int(value.total_seconds() // 3600)
    if hours < 48:
        return f"{hours}ч"
    return f"{hours // 24}д"
