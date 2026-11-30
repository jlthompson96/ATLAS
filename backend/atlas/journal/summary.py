"""One-line human summaries of journal entries (CLI and HUD Activity tab)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any


def summarize_entry(entry_type: str, payload: Mapping[str, Any]) -> str:
    if entry_type == "transcript.final":
        role = payload.get("role", "?")
        text = str(payload.get("text", "")).replace("\n", " / ")
        return f"{role}: {text[:200]}"
    if entry_type == "task.progress":
        title = payload.get("title") or ""
        return f"research {payload.get('status')} step={payload.get('step')} {title}".rstrip()
    if entry_type == "action.pending":
        return f"pending {payload.get('kind')} {payload.get('summary', '')}".rstrip()
    if entry_type == "action.resolved":
        return f"resolved {payload.get('outcome')} {payload.get('action_id', '')}".rstrip()
    if entry_type == "alert":
        return f"alert {payload.get('code')} {payload.get('message', '')}".rstrip()
    if entry_type == "privacy.mode":
        return f"privacy {'on' if payload.get('on') else 'off'}"
    if entry_type == "google.reauth.state":
        return f"google reauth {payload.get('state', '?')}"
    return json.dumps(dict(payload), ensure_ascii=False)[:200]
