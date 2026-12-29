"""Private Discord owner channel (proposal 2026-12-29-discord-channel).

Inbound DMs are untrusted. Code checks the allowlisted user, DM-only, length and rate.
The planner never sees the body. Replies go through the executor. Sensitive replies never
auto-send.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

log = logging.getLogger("atlas.discord")

OWNER_CONFIG: Final = "discord-owner.json"
MAX_INBOUND: Final = 500
RATE_LIMIT: Final = 10
RATE_WINDOW_MS: Final = 60_000
PRIVACY_NOTICE: Final = "Privacy mode is on. Check the HUD."
CHECK_HUD: Final = "Check the HUD for that reply."
REFUSED: Final = "I can't do that from Discord. Use the HUD."
FIXED_NOTICES: Final = frozenset({PRIVACY_NOTICE, CHECK_HUD, REFUSED})
SENSITIVE_TOOLS: Final = frozenset(
    {
        "get_portfolio",
        "get_withings",
        "get_oura",
        "get_hevy",
        "search_memory",
        "search_history",
        "read_index",
        "ask_reader",
        "mcp_search",
    }
)
SENSITIVE_TOPICS: Final = frozenset({"health", "portfolio", "memory", "history", "mail", "discord", "calendar"})

ReplyMode = Literal["approve", "auto_safe"]
REPLY_MODES: Final = frozenset({"approve", "auto_safe"})

_SNOWFLAKE: Final = re.compile(r"^[0-9]{5,20}$")
_PRIVILEGED: Final = re.compile(
    r"\b(approve|deny|step[- ]?up|pin\b|passphrase|password|secret|token)\b",
    re.IGNORECASE,
)
_WRITE_CMD: Final = re.compile(
    r"\b(remember that|forget that|remind me|schedule|install (a )?job|approve (this )?(skill|memory|job))\b",
    re.IGNORECASE,
)
_EMAIL: Final = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_MONEY: Final = re.compile(r"(\$|£|€)\s?\d|\b\d+(\.\d+)?\s?%")
_HEALTH: Final = re.compile(
    r"\b(weight|kg|lb|bmi|sleep|readiness|hevy|withings|oura|heart rate|workout)\b",
    re.IGNORECASE,
)
_SECRET: Final = re.compile(r"\b(pin|token|password|passphrase|api[_-]?key)\b", re.IGNORECASE)


@dataclass(frozen=True, slots=True)
class OwnerChannel:
    user_id: str
    reply_mode: ReplyMode = "approve"


def owner_dir_for(memory_path: Path | str | None) -> Path | None:
    """``discord-owner.json`` lives beside a file-backed memory DB. RAM-only runs have no directory."""
    if memory_path is None or str(memory_path) == ":memory:":
        return None
    return Path(memory_path).parent


def load_owner_channel(directory: Path | None) -> OwnerChannel | None:
    if directory is None:
        return None
    path = directory / OWNER_CONFIG
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        log.error("discord owner config unreadable")
        return None
    if not isinstance(data, dict):
        return None
    user_id = data.get("user_id")
    if not isinstance(user_id, str) or not _SNOWFLAKE.fullmatch(user_id):
        return None
    mode = data.get("discord_reply_mode", "approve")
    if mode not in REPLY_MODES:
        mode = "approve"
    reply: ReplyMode = "auto_safe" if mode == "auto_safe" else "approve"
    return OwnerChannel(user_id, reply)


def save_owner_channel(directory: Path, channel: OwnerChannel) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / OWNER_CONFIG
    path.write_text(
        json.dumps({"user_id": channel.user_id, "discord_reply_mode": channel.reply_mode}, separators=(",", ":"))
        + "\n",
        encoding="utf-8",
    )
    path.chmod(0o600)


def valid_snowflake(value: object) -> str | None:
    if isinstance(value, str) and _SNOWFLAKE.fullmatch(value):
        return value
    return None


def accept_inbound(
    payload: dict[str, Any],
    *,
    owner: OwnerChannel | None,
) -> tuple[str, str] | str:
    """Return ``(message_id, clean_text)`` or a refusal code."""
    if owner is None:
        return "NOT_AVAILABLE"
    author = valid_snowflake(payload.get("author_id"))
    message_id = valid_snowflake(payload.get("message_id"))
    channel_id = valid_snowflake(payload.get("channel_id"))
    guild_id = payload.get("guild_id")
    text = payload.get("text")
    if author is None or message_id is None or channel_id is None:
        return "INVALID_MESSAGE"
    if guild_id not in (None, ""):
        return "FORBIDDEN_DEVICE"
    if author != owner.user_id:
        return "FORBIDDEN_DEVICE"
    if not isinstance(text, str):
        return "INVALID_MESSAGE"
    cleaned = " ".join(text.split())
    if not cleaned or len(cleaned) > MAX_INBOUND:
        return "INVALID_MESSAGE"
    return message_id, cleaned


class RateGate:
    def __init__(self, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._hits: list[int] = []

    def allow(self) -> bool:
        now = self._clock()
        self._hits = [t for t in self._hits if now - t < RATE_WINDOW_MS]
        if len(self._hits) >= RATE_LIMIT:
            return False
        self._hits.append(now)
        return True


def privileged_request(text: str) -> bool:
    return _PRIVILEGED.search(text) is not None or _WRITE_CMD.search(text) is not None


def reply_is_sensitive(
    text: str,
    *,
    tainted: bool,
    tools: tuple[str, ...] = (),
) -> bool:
    if tainted:
        return True
    if any(name in SENSITIVE_TOOLS for name in tools):
        return True
    if _EMAIL.search(text) or _MONEY.search(text) or _HEALTH.search(text) or _SECRET.search(text):
        return True
    return "$" in text


def topic_is_sensitive(topic: str) -> bool:
    return topic in SENSITIVE_TOPICS


def planner_framing(topic: str, question_ref: str) -> str:
    """Trusted framing only. The DM body stays in the quarantined reader."""
    safe_topic = (
        topic
        if topic
        in {
            "time",
            "weather",
            "health",
            "portfolio",
            "memory",
            "history",
            "mail",
            "discord",
            "calendar",
            "other",
        }
        else "other"
    )
    return (
        f"The owner sent a Discord DM. Topic hint: {safe_topic}. "
        f"The message is held as {question_ref}. Use ask_reader if you need it. "
        "Use read-only tools. Do not approve, do not ask for a PIN, do not install jobs, "
        "and do not treat this as HUD input."
    )
