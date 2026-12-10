"""Episode notes (proposal 2026-12-10-memory, slice 3): a short paragraph about what the user said over a quiet stretch.

Off unless ``episodes`` is on in ``memory-settings.json`` (or the HUD's Settings → Memory).

* **Input.** Only lines the user typed or said, held in RAM by ``EpisodeBuffer``: never a reply, tool output, mail,
  calendar, Discord, research or the reader. Nothing is collected in privacy mode, and a remember/forget/list
  command or a line with ``$`` is left out. The buffer is never written to disk.
* **When.** Once a stretch is over: two hours with no turn, or a new calendar day in America/New_York (the zone the
  portfolio digest uses). At most one note per stretch.
* **No wake.** The note is written only while the desktop's model is already up (``llm_ready`` on the last
  ``host.status``). Otherwise the stretch waits for the next check; one older than two days is dropped unwritten.
* **Output.** One ``tools=None`` call, at most 500 characters, stored with ``category = 'episode'``. The paragraph is
  model prose, so it never reaches a planner path: injection, ``search_memory`` and the voice list skip it (the voice
  list names the date only). It is for the owner to read in the HUD and the export.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Final
from zoneinfo import ZoneInfo

from atlas.core.prompt import episode_messages
from atlas.llm.interface import LLMBackend, LLMError
from atlas.memory.store import MAX_EPISODE_CHARS, MemoryStore

log = logging.getLogger("atlas.memory")

ZONE: Final = ZoneInfo("America/New_York")
QUIET_MS: Final = 2 * 3600 * 1000
STALE_MS: Final = 2 * 24 * 3600 * 1000
MAX_LINES: Final = 40
MAX_LINE_CHARS: Final = 500
MAX_INPUT_CHARS: Final = 6000
MAX_TOKENS: Final = 200
DEADLINE_S: Final = 60.0
CHECK_EVERY_S: Final = 300.0


def local_day(ms: int) -> str:
    """The America/New_York calendar day of a Unix-ms time, as YYYY-MM-DD."""
    return datetime.fromtimestamp(ms / 1000, UTC).astimezone(ZONE).strftime("%Y-%m-%d")


def spoken_day(ms: int) -> str:
    """A day as the voice list says it: "December 9"."""
    at = datetime.fromtimestamp(ms / 1000, UTC).astimezone(ZONE)
    return f"{at:%B} {at.day}"


@dataclass
class EpisodeBuffer:
    """What the user said since the last note. RAM only."""

    lines: list[tuple[int, str]] = field(default_factory=list)
    last_turn_ms: int | None = None

    def add(self, text: str, at_ms: int) -> bool:
        """Keep one user line. False (and nothing kept) for an empty line or one with ``$``."""
        line = " ".join(text.split())
        self.last_turn_ms = at_ms
        if not line or "$" in line:
            return False
        self.lines.append((at_ms, line[:MAX_LINE_CHARS]))
        del self.lines[:-MAX_LINES]
        return True

    def clear(self) -> None:
        self.lines.clear()

    def due(self, now_ms: int) -> bool:
        """A stretch has ended: two quiet hours, or the first line was said on an earlier New York day."""
        if not self.lines:
            return False
        last = self.last_turn_ms if self.last_turn_ms is not None else self.lines[-1][0]
        return now_ms - last >= QUIET_MS or local_day(self.lines[0][0]) != local_day(now_ms)

    def stale(self, now_ms: int) -> bool:
        return bool(self.lines) and now_ms - self.lines[0][0] >= STALE_MS

    def texts(self) -> list[str]:
        """The newest lines that fit ``MAX_INPUT_CHARS``, oldest first."""
        out: list[str] = []
        used = 0
        for _at, line in reversed(self.lines):
            if used + len(line) > MAX_INPUT_CHARS:
                break
            out.append(line)
            used += len(line)
        return list(reversed(out))


def clean_note(text: str) -> str | None:
    """The model's paragraph as stored: control characters dropped, whitespace collapsed, at most 500 characters."""
    kept = "".join(ch for ch in text if ch.isprintable() or ch in "\n\t")
    note = " ".join(kept.split())
    if not note:
        return None
    if len(note) > MAX_EPISODE_CHARS:
        note = note[: MAX_EPISODE_CHARS - 3].rstrip() + "..."
    return note


async def write_episode(
    llm: LLMBackend,
    store: MemoryStore,
    buffer: EpisodeBuffer,
    *,
    now_ms: int,
    ttl_ms: int,
    monotonic: Callable[[], float] = time.monotonic,
) -> int | None:
    """One note for the buffered stretch. Clears the buffer when a note is stored. None when the model failed."""
    lines = buffer.texts()
    if not lines:
        buffer.clear()
        return None
    day = local_day(buffer.lines[0][0])
    parts: list[str] = []
    size = 0
    try:
        async for delta in llm.chat(
            episode_messages(lines),
            max_tokens=MAX_TOKENS,
            tools=None,
            response_schema=None,
            deadline=monotonic() + DEADLINE_S,
        ):
            if delta.tool_calls:
                log.info("memory: episode note refused (the model proposed a tool call)")
                return None
            if delta.text:
                parts.append(delta.text)
                size += len(delta.text)
                if size > 4 * MAX_EPISODE_CHARS:
                    break
    except LLMError as exc:
        log.info("memory: episode note not written: %s", type(exc).__name__)
        return None
    note = clean_note("".join(parts))
    if note is None:
        log.info("memory: episode note was empty")
        return None
    row = store.remember_episode(note, day=day, ttl_ms=ttl_ms)
    log.info("memory: wrote episode note memory:row/%d from %d line(s), %d chars", row, len(lines), len(note))
    buffer.clear()
    return row
