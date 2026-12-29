"""Server-side privacy-mode redaction (PLAN.md §4.6, events.v1 ``PrivacyMode``).

Privacy mode is per device. While it is on, the server sends redacted shapes for personal and
secret data and withholds transcript text, so the data never reaches that device at all. The
HUD's blur/fade is a second layer, not the protection.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

Json = dict[str, Any]

#: User-visible refusals. The code stays PRIVACY_MODE or STEP_UP_REQUIRED; the sentence is the voice.
#: ShortText is 200 characters (events.v1). These state the limit; they do not offer a way around it.
LEAVE_PRIVACY_PIN: Final = "Enter your PIN to leave privacy mode, sir."
PRIVACY_IMPORT: Final = "Privacy mode is on, sir. I can't import until you leave it."
PRIVACY_ALERTS: Final = "Privacy mode is on, sir. I won't change alerts until you leave it."
PRIVACY_REFRESH: Final = "Privacy mode is on, sir. I won't refresh prices until you leave it."
PRIVACY_PAIRING: Final = "Privacy mode is on, sir. I won't show a pairing code until you leave it."
PRIVACY_DEVICES: Final = "Privacy mode is on, sir. I won't list devices until you leave it."
PRIVACY_TRAIL: Final = "Privacy mode is on, sir. I won't show the research trail until you leave it."
PRIVACY_EXPORT: Final = "Privacy mode is on, sir. I won't export memories until you leave it."
PRIVACY_MEMORY: Final = "Privacy mode is on, sir. I won't show or change memories until you leave it."
PRIVACY_HISTORY: Final = "Privacy mode is on, sir. I won't show conversation history until you leave it."
PRIVACY_SKILLS: Final = "Privacy mode is on, sir. I won't show skills until you leave it."
PRIVACY_REVIEW: Final = "Privacy mode is on, sir. I won't show pending memories until you leave it."
PRIVACY_JOBS: Final = "Privacy mode is on, sir. I won't show jobs until you leave it."
PRIVACY_TIMELINE: Final = "Privacy mode is on, sir. The timeline keeps times and hides the text."

#: Server frame types withheld entirely while privacy mode is on.
WITHHELD_TYPES = frozenset(
    {
        "transcript.partial", "transcript.final", "assistant.delta", "tts.audio", "portfolio.preview",
        "pairing.code", "pairing.redeemed", "devices.listed",  # events.v1 1.10.0: devices from the HUD
        "task.trail",  # events.v1 1.12.0: the research trail
        "memory.exported",  # events.v1 1.14.0: the memory export
        "memory.listed",  # events.v1 1.15.0: the Memory tab
        "history.found",  # events.v1 1.18.0: conversation history
        "skill.listed",  # events.v1 1.19.0: the Skills tab
        "memory.review.listed",  # events.v1 1.20.0: pending memory proposals
        "job.listed",  # events.v1 1.21.0: the Jobs tab
        "job.notice",  # events.v1 1.21.0: job results
    }
)  # fmt: skip


#: Portfolio fields a kiosk never receives.
#: What a kiosk may see of an unlocked portfolio: an allowlist (review S1 of the holdings/history review), so a field
#: added to PortfolioData later stays off the wall display until someone decides otherwise. ``KIOSK_HIDDEN`` names the
#: rest; tests/test_portfolio_alert_rules.py fails when a schema property is in neither.
KIOSK_SHOWN = frozenset(
    {
        "locked", "currency", "total_value", "day_change", "day_change_pct", "as_of", "top_movers",
        "total_gain", "total_gain_pct", "nav_as_of", "alerts",
    }
)  # fmt: skip
KIOSK_HIDDEN = frozenset({"holdings", "history", "alert_rules"})


def for_role(update: Mapping[str, Any], role: str) -> Mapping[str, Any]:
    """A panel as a device of ``role`` may see it outside privacy mode. The kiosk (a wall display) never gets the
    portfolio's holdings list, value history or alert rules, only the totals, top movers and today's alerts
    (events.v1 1.5.0 to 1.7.0, owner's decisions)."""
    data = update.get("data", {})
    if role == "kiosk" and update.get("panel_id") == "portfolio" and any(k not in KIOSK_SHOWN for k in data):
        return {**update, "data": {k: v for k, v in data.items() if k in KIOSK_SHOWN}}
    return update


def redact_panel(update: Mapping[str, Any], now_ms: int) -> Json:
    """Return the privacy-mode version of a ``panel.update`` payload."""
    panel_id, data = update["panel_id"], update["data"]
    if panel_id in ("weather", "egress_audit", "markets"):
        return dict(update)  # visible in privacy mode
    redacted: Json
    if panel_id == "digest":
        redacted = {}
    elif panel_id in ("email", "discord"):
        redacted = {"unread": data["unread"]}
    elif panel_id == "calendar":
        upcoming = [e["start"] for e in data["events"] if e["start"] >= now_ms]
        redacted = {"next_event_start": min(upcoming) if upcoming else None}
    elif panel_id == "portfolio":
        redacted = {"locked": True} if data["locked"] else {"locked": False, "day_change_pct": data["day_change_pct"]}
    else:
        raise ValueError(f"no redaction rule for panel {panel_id!r}")
    return {**update, "redacted": True, "data": redacted}


def redact_action(action: Mapping[str, Any]) -> Json:
    """Pending actions: count only."""
    return {"action_id": action["action_id"], "expires_at": action["expires_at"], "redacted": True}


def redact_task(task: Mapping[str, Any]) -> Json:
    """Research tasks: titles hidden."""
    out = {k: v for k, v in task.items() if k != "title"}
    out["redacted"] = True
    return out


def filter_outgoing(type_: str, payload: Mapping[str, Any], privacy_on: bool, now_ms: int) -> Json | None:
    """Apply privacy mode to one outgoing frame. ``None`` means do not send it."""
    if not privacy_on:
        return dict(payload)
    if type_ in WITHHELD_TYPES:
        return None
    if type_ == "panel.update":
        return redact_panel(payload, now_ms)
    if type_ == "action.pending":
        return redact_action(payload)
    if type_ == "task.progress":
        return redact_task(payload)
    return dict(payload)
