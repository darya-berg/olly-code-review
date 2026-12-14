from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from olly.health import HealthReport


AUTO_RESTART_SERVICES = {
    "diracle-poller.service",
    "diracle-telegram-importer.service",
}
AUTO_RESTART_NO_BLOCK_SERVICES = {
    "olly-bot.service",
}
AUTO_ENABLE_TIMERS = {
    "diracle-health-check.timer",
    "diracle-realta.timer",
    "diracle-yad2-safe.timer",
    "diracle-facebook-marketplace-safe.timer",
    "diracle-delivery.timer",
}
SAFE_FAILED_RESET_UNITS = AUTO_RESTART_SERVICES | AUTO_ENABLE_TIMERS | {
    "diracle-facebook-marketplace-safe.service",
    "diracle-yad2-safe.service",
    "diracle-delivery.service",
    "diracle-health-check.service",
}
SYSTEMCTL_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class AutoHealAction:
    kind: str
    target: str
    reason: str


def plan_auto_heal(report: HealthReport, *, failed_units: set[str] | None = None) -> list[AutoHealAction]:
    failed_units = failed_units or set()
    actions: list[AutoHealAction] = []

    for failed_unit in sorted(failed_units & SAFE_FAILED_RESET_UNITS):
        actions.append(AutoHealAction("reset-failed", failed_unit, "unit is in systemd failed state"))

    for issue in report.issues:
        if issue.key.startswith("service:"):
            service_name = issue.key.removeprefix("service:")
            if service_name in AUTO_RESTART_SERVICES:
                actions.append(AutoHealAction("restart", service_name, issue.message))
            if service_name in AUTO_RESTART_NO_BLOCK_SERVICES:
                actions.append(AutoHealAction("restart-no-block", service_name, issue.message))
            continue

        if issue.key.startswith("timer:"):
            timer_name = issue.key.removeprefix("timer:")
            if timer_name in AUTO_ENABLE_TIMERS:
                actions.append(AutoHealAction("enable-now", timer_name, issue.message))
            continue

        if issue.key == "facebook:session-expired":
            actions.append(AutoHealAction("mark", "facebook-marketplace-session", issue.message))
            actions.append(
                AutoHealAction(
                    "reset-failed",
                    "diracle-facebook-marketplace-safe.service",
                    "session refresh is required; keep systemctl --failed readable",
                )
            )
            continue

        if issue.key == "facebook:zero":
            # Empty inventory is not a crashed process. Restarting can interrupt
            # a healthy long scan and hammer a page that is genuinely empty.
            # Keep the health issue visible; the normal timer will try again.
            continue

        if issue.key == "yad2:zero":
            actions.append(AutoHealAction("restart-no-block", "diracle-yad2-safe.service", issue.message))
            continue

        if issue.key == "yad2:failed-sources":
            # Partial Yad2 failures are usually upstream/API-specific and a
            # synchronous restart can leave auto-heal blocked behind a long
            # oneshot run. Keep the health alert, but do not churn the poller.
            continue

        if issue.key == "telegram:failed":
            actions.append(AutoHealAction("restart", "diracle-telegram-importer.service", issue.message))

    return _deduplicate_actions(actions)


def execute_auto_heal_actions(
    actions: list[AutoHealAction],
    *,
    state_dir: Path,
    dry_run: bool = False,
) -> list[str]:
    results: list[str] = []
    for action in actions:
        if dry_run:
            results.append(f"DRY-RUN {action.kind} {action.target}: {action.reason}")
            continue

        if action.kind == "mark":
            state_dir.mkdir(parents=True, exist_ok=True)
            marker_path = state_dir / "facebook_marketplace.needs_session_refresh.json"
            payload = {
                "status": "needs_session_refresh",
                "reason": action.reason,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            marker_path.write_text(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
            results.append(f"marked {marker_path}: {action.reason}")
            continue

        command = _command_for_action(action)
        if command is None:
            results.append(f"skipped unsupported action {action.kind} {action.target}")
            continue

        try:
            completed = subprocess.run(
                command,
                text=True,
                capture_output=True,
                check=False,
                timeout=SYSTEMCTL_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            results.append(f"failed timeout {' '.join(command)}")
            continue
        status = "ok" if completed.returncode == 0 else f"failed rc={completed.returncode}"
        detail = (completed.stderr or completed.stdout).strip()
        suffix = f": {detail[:300]}" if detail else ""
        results.append(f"{status} {' '.join(command)}{suffix}")
    return results


def clear_facebook_session_marker(*, state_dir: Path) -> None:
    marker_path = state_dir / "facebook_marketplace.needs_session_refresh.json"
    try:
        marker_path.unlink()
    except FileNotFoundError:
        pass


def _command_for_action(action: AutoHealAction) -> list[str] | None:
    if action.kind == "reset-failed":
        return ["systemctl", "reset-failed", action.target]
    if action.kind == "restart":
        return ["systemctl", "restart", action.target]
    if action.kind == "restart-no-block":
        return ["systemctl", "--no-block", "restart", action.target]
    if action.kind == "enable-now":
        return ["systemctl", "enable", "--now", action.target]
    return None


def _deduplicate_actions(actions: list[AutoHealAction]) -> list[AutoHealAction]:
    result: list[AutoHealAction] = []
    seen: set[tuple[str, str]] = set()
    for action in actions:
        key = (action.kind, action.target)
        if key in seen:
            continue
        seen.add(key)
        result.append(action)
    return result
