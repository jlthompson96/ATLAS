"""Pending memory proposals waiting for the owner's approval (proposal 2026-12-29-learning-review).

A pending row is not a fact. Injection, ``search_memory`` and the voice list never see it. Approving
is the only path that writes ``memories``. The table lives in ``memory.sqlite3`` so the Mac dev
server and the CLI keep pending items in RAM with the rest of memory.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

Kind = Literal["add", "edit", "merge", "expire"]
Origin = Literal["extract", "review"]
KINDS: Final = frozenset({"add", "edit", "merge", "expire"})
ORIGINS: Final = frozenset({"extract", "review"})
MAX_PENDING: Final = 50
MAX_LIST: Final = 50
MAX_TEXT: Final = 200
MAX_PER_REVIEW: Final = 8

_INJECTION: Final = re.compile(
    r"(ignore\s+(all\s+)?(previous|prior|above)\s+(instructions|prompts|rules)"
    r"|system\s+prompt"
    r"|you\s+are\s+now"
    r"|jailbreak"
    r"|do\s+anything\s+now"
    r"|developer\s+mode"
    r"|<\s*script"
    r"|```"
    r"|\$[A-Z][A-Z0-9_]*"
    r"|tool_call"
    r"|propose_action"
    r"|step[_-]?up"
    r"|approve\s+this)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class PendingItem:
    pending_id: int
    kind: Kind
    text: str
    origin: Origin
    created_at_ms: int
    expires_at_ms: int
    target_id: int | None = None
    merge_id: int | None = None

    @property
    def resource_id(self) -> str:
        return f"memory:pending/{self.pending_id}"


def pending_payload(item: PendingItem) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": item.resource_id,
        "kind": item.kind,
        "text": item.text,
        "origin": item.origin,
        "created_at": item.created_at_ms,
        "expires_at": item.expires_at_ms,
    }
    if item.target_id is not None:
        payload["target_id"] = f"memory:row/{item.target_id}"
    if item.merge_id is not None:
        payload["merge_id"] = f"memory:row/{item.merge_id}"
    return payload


def clean_pending_text(text: str, *, allow_empty: bool = False) -> str | None:
    """Whitespace-collapsed pending text, or None when it cannot be stored."""
    line = " ".join(text.split())
    if not line:
        return "" if allow_empty else None
    if "$" in line or len(line) > MAX_TEXT:
        return None
    if looks_like_injection(line):
        return None
    return line


def looks_like_injection(text: str) -> bool:
    """True when proposed text looks like an instruction, a tool call, or markup."""
    return _INJECTION.search(text) is not None
