from __future__ import annotations

import json
import fcntl
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import requests

from olly.config import BASE_DIR, env_float


DEFAULT_ACTOR = "swerve/yad2-scraper"
SEARCH_URL_ACTOR = "haketa/yad2-scraper"
DEFAULT_OUTPUT_DIR = BASE_DIR / "data" / "yad2" / "imports"
DEFAULT_USAGE_DIR = BASE_DIR / "data" / "yad2" / "runtime"
RETRYABLE_APIFY_EXCEPTIONS = (
    requests.ConnectionError,
    requests.ReadTimeout,
    requests.Timeout,
)


class Yad2BudgetExhausted(RuntimeError):
    """Expected daily spending stop, not a provider failure."""


class Yad2CollectionBusy(RuntimeError):
    """Another collector currently owns the shared paid-provider budget."""


class Yad2ApifyProvider:
    def __init__(
        self,
        token: str,
        actor: str = DEFAULT_ACTOR,
        category: str = "realestate-rent",
        location: str = "Tel Aviv",
        sort_by: str = "newest",
        max_results: int = 100,
        daily_max_results: int = 1000,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        usage_dir: Path = DEFAULT_USAGE_DIR,
        timeout_seconds: int = 300,
        start_urls: list[str] | None = None,
        output_label: str | None = None,
    ) -> None:
        self.token = token
        self.actor = actor
        self.category = category
        self.location = location
        self.sort_by = sort_by
        self.max_results = max_results
        self.daily_max_results = daily_max_results
        self.output_dir = output_dir
        self.usage_dir = usage_dir
        self.timeout_seconds = timeout_seconds
        self.start_urls = start_urls or []
        self.output_label = output_label

    def collect(self) -> tuple[Path, int, int]:
        # The scheduled collector and requested-place worker share one budget.
        self.usage_dir.mkdir(parents=True, exist_ok=True)
        with (self.usage_dir / 'apify_collection.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise Yad2CollectionBusy('Yad2 collection already running') from exc
            return self._collect_locked()

    def _collect_locked(self) -> tuple[Path, int, int]:
        remaining = self._remaining_daily_results()
        # Some Apify actors can return slightly more items than requested. Keep
        # a small buffer so a launch run does not unexpectedly cross the budget cap.
        buffer = min(100, max(10, self.daily_max_results // 10))
        safe_remaining = max(remaining - buffer, 0)
        # The actor can return an empty dataset for maxResults=1 even when
        # matching listings exist. Ask for a tiny page and trim below; if the
        # remaining budget is too small for that, stop before burning calls on
        # misleading empty datasets.
        minimum_request = 3
        if safe_remaining < minimum_request:
            raise Yad2BudgetExhausted(
                f"Yad2 Apify daily result cap reached or too close: {self._usage_today()}/{self.daily_max_results}. "
                "Increase OLLY_YAD2_DAILY_MAX_RESULTS only after checking budget."
            )
        requested_results = min(max(self.max_results, minimum_request), safe_remaining)
        if requested_results <= 0:
            raise Yad2BudgetExhausted(
                f"Yad2 Apify daily result cap reached or too close: {self._usage_today()}/{self.daily_max_results}. "
                "Increase OLLY_YAD2_DAILY_MAX_RESULTS only after checking budget."
            )

        # Reserve before the paid request. On an ambiguous failure the
        # reservation stays spent; never retry by resetting the daily file.
        self._record_usage(requested_results)
        raw_items = self._run_actor(requested_results)
        self._record_usage(len(raw_items) - requested_results)
        output_path = self._write_items(raw_items)
        return output_path, len(raw_items), self._usage_today()

    def _run_actor(self, max_results: int) -> list[dict[str, Any]]:
        actor_ref = self.actor.replace("/", "~")
        endpoint = f"https://api.apify.com/v2/acts/{actor_ref}/run-sync-get-dataset-items"
        payload = self._actor_payload(max_results)
        max_charge = env_float("OLLY_YAD2_APIFY_MAX_RUN_USD", 0.15)
        if max_charge <= 0:
            raise ValueError("OLLY_YAD2_APIFY_MAX_RUN_USD must be positive")
        # A timeout does not prove the paid actor failed to start. Do not
        # launch a second charged run while the first outcome is unknown.
        response = requests.post(
            endpoint,
            params={"token": self.token, "maxItems": max_results, "limit": max_results,
                    "maxTotalChargeUsd": max_charge},
            json=payload,
            timeout=self.timeout_seconds,
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as exc:
            raise RuntimeError(_format_apify_error(response)) from exc
        items = response.json()
        if not isinstance(items, list):
            raise RuntimeError("Apify returned an unexpected response shape; expected a JSON list.")
        return [item for item in items if isinstance(item, dict)]

    def _actor_payload(self, max_results: int) -> dict[str, object]:
        if self.actor.casefold().replace("~", "/") == SEARCH_URL_ACTOR:
            if not self.start_urls:
                raise ValueError("The Yad2 search URL actor requires a search URL")
            return {"startUrls": self.start_urls, "maxItems": max_results, "includeDetails": True}
        if _is_swerve_actor(self.actor):
            return {
                "city": _swerve_city_name(self.location),
                "dealType": _swerve_deal_type(self.category),
                "maxItems": max_results,
                "enrichListings": True,
            }

        payload: dict[str, object] = {
            "sortBy": self.sort_by,
            "maxResults": max_results,
        }
        if self.start_urls:
            payload["startUrls"] = self.start_urls
        else:
            payload["category"] = self.category
            payload["location"] = self.location
        return payload

    def _write_items(self, items: list[dict[str, Any]]) -> Path:
        self.output_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_location = _safe_filename(self.output_label or self.location)
        output_path = self.output_dir / f"{timestamp}_yad2_{safe_location}_apify.json"
        with output_path.open("w", encoding="utf-8") as json_file:
            json.dump({"listings": items}, json_file, ensure_ascii=False, indent=2)
            json_file.write("\n")
        return output_path

    def _remaining_daily_results(self) -> int:
        return max(self.daily_max_results - self._usage_today(), 0)

    def _usage_today(self) -> int:
        path = self._usage_path()
        if not path.exists():
            return 0
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RuntimeError("Unreadable Yad2 budget file; collection stopped") from exc
        count = int(payload.get("results", 0) or 0)
        if count < 0:
            raise RuntimeError("Invalid Yad2 budget file; collection stopped")
        return count

    def _record_usage(self, result_count: int) -> None:
        self.usage_dir.mkdir(parents=True, exist_ok=True)
        payload = {"date": datetime.now(timezone.utc).date().isoformat(), "results": max(0, self._usage_today() + result_count)}
        path = self._usage_path()
        part = path.with_suffix('.part')
        part.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        part.replace(path)

    def _usage_path(self) -> Path:
        return self.usage_dir / f"apify_usage_{datetime.now(timezone.utc).date().isoformat()}.json"


def _safe_filename(value: str) -> str:
    safe = "".join(character if character.isalnum() else "_" for character in value.lower()).strip("_")
    return safe[:80] or "location"


def _format_apify_error(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return f"Yad2 Apify request failed with HTTP {response.status_code}: {response.text[:300]}"

    error = payload.get("error") if isinstance(payload, dict) else None
    if isinstance(error, dict):
        error_type = error.get("type") or "unknown-error"
        message = error.get("message") or "No error message returned."
        return f"Yad2 Apify request failed with HTTP {response.status_code} ({error_type}): {message}"

    return f"Yad2 Apify request failed with HTTP {response.status_code}: {payload}"


def _is_swerve_actor(actor: str) -> bool:
    return actor.replace("~", "/").strip().lower() == "swerve/yad2-scraper"


def _swerve_deal_type(category: str) -> str:
    normalized = category.strip().lower()
    if normalized in {"realestate-forsale", "buy", "sale", "forsale"}:
        return "buy"
    return "rent"


def _swerve_city_name(city: str) -> str:
    aliases = {
        "Ra'anana": "Raanana",
    }
    return aliases.get(city, city)
