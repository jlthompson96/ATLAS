"""One-line human summaries of journal entries (CLI and HUD Activity tab)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, Final

_OUTCOME_LABEL: Final = {
    "approved": "Approved",
    "denied": "Denied",
    "executed": "Executed",
    "failed": "Failed",
    "expired": "Expired",
    "withdrawn": "Withdrawn",
}


def summarize_entry(entry_type: str, payload: Mapping[str, Any]) -> str:
    if entry_type == "transcript.final":
        role = payload.get("role", "?")
        text = str(payload.get("text", "")).replace("\n", " / ")
        return f"{role}: {text[:200]}"
    if entry_type == "task.progress":
        title = payload.get("title") or ""
        return f"research {payload.get('status')} step={payload.get('step')} {title}".rstrip()
    if entry_type == "action.pending":
        kind = payload.get("kind") or "action"
        summary = str(payload.get("summary") or "").strip()
        return f"Awaiting approval ({kind}): {summary}".rstrip() if summary else f"Awaiting approval ({kind})"
    if entry_type == "action.resolved":
        outcome = str(payload.get("outcome") or "?")
        label = _OUTCOME_LABEL.get(outcome, outcome.capitalize() or "Resolved")
        kind = payload.get("kind")
        summary = str(payload.get("summary") or "").strip()
        parts = [label]
        if isinstance(kind, str) and kind:
            parts.append(f"({kind})")
        if summary:
            parts.append(summary[:120])
        elif payload.get("action_id"):
            parts.append(str(payload["action_id"]))
        if outcome == "failed" and payload.get("code"):
            parts.append(f"[{payload['code']}]")
        return " ".join(parts)
    if entry_type == "alert":
        return f"alert {payload.get('code')} {payload.get('message', '')}".rstrip()
    if entry_type == "privacy.mode":
        return f"privacy {'on' if payload.get('on') else 'off'}"
    if entry_type == "health.reauth.state":
        vendor = payload.get("vendor")
        state = payload.get("state")
        return f"Health reauth ({vendor}): {state}"
    if entry_type == "google.reauth.state":
        return f"google reauth {payload.get('state', '?')}"
    return json.dumps(dict(payload), ensure_ascii=False)[:200]
