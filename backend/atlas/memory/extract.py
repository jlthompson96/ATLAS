"""Learn a few durable facts from one user utterance. No model, no other source.

Each stored string is a span of that utterance. Tool results, mail, Discord, calendar, research,
and the quarantined reader never reach this function: the only input is the user's text. Learning
is off while ``enabled`` is false or ``privacy`` is true. A pinned row is not overwritten.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from atlas.memory.store import DEFAULT_TTL_MS, MemoryStore

_MAX_NEW_PER_DAY: Final = 10
_MAX_PER_UTTERANCE: Final = 3
_MAX_SPAN: Final = 200
_SKIP_CAPTURE: Final = frozenset(
    {"it", "that", "this", "them", "those", "him", "her", "something", "someone", "one", "them all"}
)
_RELATIONS: Final = (
    "sister",
    "brother",
    "wife",
    "husband",
    "partner",
    "son",
    "daughter",
    "mother",
    "father",
    "mum",
    "mom",
    "dad",
    "birthday",
    "address",
    "email",
    "phone",
    "job",
    "city",
    "town",
    "nickname",
    "doctor",
    "dentist",
)
_RELATION: Final = re.compile(
    r"\bmy (?P<rel>" + "|".join(_RELATIONS) + r") is\s+(?P<value>[^.,;!?]+)",
    re.IGNORECASE,
)
_PATTERNS: Final[tuple[tuple[re.Pattern[str], str | None], ...]] = (
    (re.compile(r"\bmy name is\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "name"),
    (re.compile(r"\bcall me\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "name"),
    (re.compile(r"\bi(?:'m| am) called\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "name"),
    (re.compile(r"\bi live in\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "live"),
    (re.compile(r"\bi prefer\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "prefer"),
    (re.compile(r"\bi don't like\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "dislike"),
    (re.compile(r"\bi do not like\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), "dislike"),
    (re.compile(r"\bi (?:like|love|hate|dislike)\s+(?P<value>[^.,;!?]+)", re.IGNORECASE), None),
)


@dataclass(frozen=True, slots=True)
class Extracted:
    """``text`` is a substring of the utterance. ``slot`` groups facts that should replace each other."""

    text: str
    slot: str | None


def _clean(value: str) -> str | None:
    fact = " ".join(value.split()).strip(" \"'")
    if not fact or len(fact) > _MAX_SPAN or fact.casefold() in _SKIP_CAPTURE:
        return None
    return fact


def extract_facts(utterance: str) -> tuple[Extracted, ...]:
    """Spans of ``utterance`` only. The returned text is always a substring of it."""
    if not utterance or "$" in utterance or len(utterance) > 2000:
        return ()
    found: list[Extracted] = []
    seen: set[str] = set()
    for pattern, slot in _PATTERNS:
        for match in pattern.finditer(utterance):
            value = _clean(match.group("value"))
            if value is None:
                continue
            text = match.group(0).strip()
            if text.casefold() not in utterance.casefold() or text.casefold() in seen:
                continue
            seen.add(text.casefold())
            found.append(Extracted(text, slot))
            if len(found) >= _MAX_PER_UTTERANCE:
                return tuple(found)
    for match in _RELATION.finditer(utterance):
        value = _clean(match.group("value"))
        if value is None:
            continue
        text = match.group(0).strip()
        if text.casefold() in seen:
            continue
        seen.add(text.casefold())
        found.append(Extracted(text, "rel:" + match.group("rel").casefold()))
        if len(found) >= _MAX_PER_UTTERANCE:
            break
    return tuple(found)


def _prefixes(slot: str) -> tuple[str, ...]:
    if slot == "name":
        return ("my name is ", "call me ", "i'm called ", "i am called ")
    if slot == "live":
        return ("i live in ",)
    if slot == "prefer":
        return ("i prefer ",)
    if slot == "dislike":
        return ("i don't like ", "i do not like ")
    if slot.startswith("rel:"):
        return (f"my {slot.removeprefix('rel:')} is ",)
    return ()


def slot_prefixes_for(text: str) -> tuple[str, ...] | None:
    """Prefixes of the one fact ``text`` is, when the whole string is that fact. Else None."""
    facts = extract_facts(text)
    if len(facts) != 1 or facts[0].slot is None:
        return None
    if " ".join(facts[0].text.casefold().split()) != " ".join(text.casefold().split()):
        return None
    return _prefixes(facts[0].slot)


def learn_from_utterance(
    store: MemoryStore,
    utterance: str,
    *,
    utterance_id: str,
    enabled: bool,
    privacy: bool,
    ttl_ms: int = DEFAULT_TTL_MS,
    mode: str = "save",
    pending_ttl_ms: int = DEFAULT_TTL_MS,
) -> int:
    """Store or queue new or updated facts. Returns how many rows or pending items were written.

    ``ttl_ms`` is the learned-row lifetime (``extracted_retention_days`` in ``memory-settings.json``).
    ``mode`` ``review`` queues a pending proposal instead of writing a memory row (the default path
    since proposal 2026-12-29-learning-review). ``save`` writes at once, as before."""
    if not enabled or privacy:
        return 0
    # A remember/forget/list command is stored by the grammar, not learned again from its tail.
    from atlas.memory.commands import match_memory

    if match_memory(utterance) is not None:
        return 0
    review = mode == "review"
    written = 0
    for fact in extract_facts(utterance):
        exact = store.find_trusted_exact(fact.text)
        if exact is not None:
            if not exact.pinned:
                if review:
                    if store.insert_pending(
                        kind="edit",
                        text=fact.text,
                        origin="extract",
                        ttl_ms=pending_ttl_ms,
                        target_id=exact.row_id,
                    ):
                        written += 1
                else:
                    store.update_trusted(
                        exact.row_id, fact.text, utterance_id=utterance_id, pinned=False, ttl_ms=ttl_ms
                    )
                    written += 1
            continue
        if fact.slot is not None:
            previous = store.find_trusted_prefix(_prefixes(fact.slot))
            if previous is not None:
                if not previous.pinned:
                    if review:
                        if store.insert_pending(
                            kind="edit",
                            text=fact.text,
                            origin="extract",
                            ttl_ms=pending_ttl_ms,
                            target_id=previous.row_id,
                        ):
                            written += 1
                    else:
                        store.update_trusted(
                            previous.row_id,
                            fact.text,
                            utterance_id=utterance_id,
                            pinned=False,
                            ttl_ms=ttl_ms,
                        )
                        written += 1
                continue
        if store.recent_unpinned_count() >= _MAX_NEW_PER_DAY:
            continue
        if review:
            if store.insert_pending(kind="add", text=fact.text, origin="extract", ttl_ms=pending_ttl_ms):
                written += 1
        else:
            store.remember_user_fact(fact.text, utterance_id=utterance_id, pinned=False, ttl_ms=ttl_ms)
            written += 1
    return written
