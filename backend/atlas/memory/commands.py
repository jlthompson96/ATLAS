"""Voice and text commands that read and write memory without calling the model.

The grammar is the whole utterance, after a polite lead-in is stripped, same idea as
``atlas.core.writing_route`` and ``atlas.core.fallback``. The stored text is a slice of what the
user said. Nothing here reads tool output, mail, Discord, calendar, or research.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from atlas.memory.episodes import spoken_day
from atlas.memory.extract import slot_prefixes_for
from atlas.memory.store import DEFAULT_TTL_MS, MemoryStore

Kind = Literal["remember", "forget", "list"]

_LEAD: Final = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:atlas\s+)?(?:(?:please|could you|can you|would you)\s+)*",
    re.IGNORECASE,
)
_REMEMBER: Final = re.compile(
    r"^(?:remember that|remember:|don't forget that|do not forget that)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_FORGET: Final = re.compile(
    r"^(?:forget that|forget what i said about|forget about)\s+(.+?)\s*$",
    re.IGNORECASE,
)
_LIST: Final = re.compile(
    r"^(?:what do you remember|what have you remembered|show what you remember)(?:\s+about\s+(.+))?\s*$",
    re.IGNORECASE,
)
_TRAIL: Final = re.compile(r"[\s.!?]+$")
_MAX_FACT: Final = 500
_MIN_FACT: Final = 2
_LIST_CHARS: Final = 600


@dataclass(frozen=True, slots=True)
class MemoryCommand:
    kind: Kind
    text: str  # the fact to store, or the forget/list topic (empty when listing everything)


def _body(text: str) -> str:
    return _LEAD.sub("", " ".join(text.split())).strip()


def match_memory(text: str) -> MemoryCommand | None:
    """A remember, forget, or list command in the user's own words, or None."""
    if not text or len(text) > 2000 or "$" in text:
        return None
    body = _body(text)
    if not body:
        return None
    remembered = _REMEMBER.match(body)
    if remembered is not None:
        fact = _TRAIL.sub("", remembered.group(1)).strip()
        if _MIN_FACT <= len(fact) <= _MAX_FACT:
            return MemoryCommand("remember", fact)
        return None
    forgotten = _FORGET.match(body)
    if forgotten is not None:
        topic = _TRAIL.sub("", forgotten.group(1)).strip()
        if len(topic) >= 3:
            return MemoryCommand("forget", topic)
        return None
    listed = _LIST.match(body)
    if listed is not None:
        topic = (listed.group(1) or "").strip()
        topic = _TRAIL.sub("", topic).strip()
        return MemoryCommand("list", topic)
    return None


def _sir(persona: str) -> str:
    return ", sir" if persona == "jarvis" else ""


def apply_memory_command(store: MemoryStore, text: str, *, persona: str, utterance_id: str) -> str | None:
    """Run a memory command. None when the utterance is not one, so the planner still sees it."""
    command = match_memory(text)
    if command is None:
        return None
    if command.kind == "remember":
        _remember(store, command.text, utterance_id=utterance_id)
        return f"I'll remember that{_sir(persona)}."
    if command.kind == "forget":
        removed = store.forget_containing(command.text)
        if removed <= 0:
            return f"I don't have anything about that{_sir(persona)}."
        if removed == 1:
            return f"Forgotten{_sir(persona)}."
        return f"Forgotten{_sir(persona)}. That was {removed} things."
    return _list(store, command.text, persona)


def _remember(store: MemoryStore, fact: str, *, utterance_id: str) -> None:
    existing = store.find_trusted_exact(fact)
    if existing is None:
        prefixes = slot_prefixes_for(fact)
        if prefixes is not None:
            existing = store.find_trusted_prefix(prefixes)
    if existing is not None:
        store.update_trusted(existing.row_id, fact, utterance_id=utterance_id, pinned=True, ttl_ms=None)
        return
    store.remember_user_fact(fact, utterance_id=utterance_id, pinned=True, ttl_ms=DEFAULT_TTL_MS)


def _notes(store: MemoryStore) -> str:
    """Episode notes by date only. The paragraph never goes into a reply, so it never rides into the next turn."""
    days: list[str] = []
    for at in store.episode_times():
        day = spoken_day(at)
        if day not in days:
            days.append(day)
    if not days:
        return ""
    shown = days[:3]
    named = shown[0] if len(shown) == 1 else ", ".join(shown[:-1]) + " and " + shown[-1]
    more = f", and {len(days) - 3} earlier" if len(days) > 3 else ""
    return f" I also have notes from {named}{more}. They're in Settings, under Memory."


def _list(store: MemoryStore, topic: str, persona: str) -> str:
    needle = " ".join(topic.casefold().split())
    rows = [ref.text for ref in store.trusted_refs() if not needle or needle in " ".join(ref.text.casefold().split())]
    notes = "" if needle else _notes(store)
    if not rows:
        if needle:
            return f"I don't remember anything about that{_sir(persona)}."
        if notes:
            return f"I don't remember any facts yet{_sir(persona)}.{notes}"
        return f"I don't remember anything yet{_sir(persona)}."
    shown: list[str] = []
    used = 0
    for text in rows:
        if shown and used + len(text) > _LIST_CHARS:
            break
        shown.append(text if len(text) <= _LIST_CHARS else text[:_LIST_CHARS].rstrip() + "...")
        used += len(shown[-1])
    more = len(rows) - len(shown)
    body = " ".join(shown)
    if notes and not more and body[-1:] not in (".", "!", "?"):
        body += "."  # the notes sentence follows
    extra = f" And {more} more." if more else ""
    if persona == "jarvis":
        return f"I remember this, sir. {body}{extra}{notes}"
    return f"I remember this. {body}{extra}{notes}"
