"""A HUD pin: the next turn is about one mail or calendar item.

The HUD (or atlas-ui, for a spoken turn) appends ``[[atlas-pin:<resource id>]]`` to the user's
text. The resource id is ATLAS metadata, never a subject or a body. This module strips the suffix
so the transcript and the planner see only the user's words; the orchestrator then binds the index
item as a ``$VAR``.
"""

from __future__ import annotations

import re
from typing import Final

PIN_RESOURCE_RE: Final = re.compile(r"^(?:gmail:msg/[0-9a-f]{6,32}|gcal:event/h[0-9a-f]{40})$")
_SUFFIX_RE: Final = re.compile(
    r"(?:\n)?\[\[atlas-pin:((?:gmail:msg/[0-9a-f]{6,32})|(?:gcal:event/h[0-9a-f]{40}))\]\]\Z"
)

PIN_NOTE: Final = (
    "The user pinned this item for the current question. Words like this, that, and it refer to it. "
    "Call ask_reader with that reference to learn about it. You never see the body."
)


def valid_pin(resource_id: object) -> str | None:
    """The resource id if it is a mail or calendar pin, else None."""
    if isinstance(resource_id, str) and PIN_RESOURCE_RE.fullmatch(resource_id):
        return resource_id
    return None


def split_pin(text: str) -> tuple[str, str | None]:
    """Return ``(user text, pin resource id or None)``. The suffix is never shown."""
    match = _SUFFIX_RE.search(text)
    if match is None:
        return text, None
    body = text[: match.start()].rstrip()
    return body, match.group(1)


def pin_for_turn(text: str, req_pin: object, *, privacy: bool) -> tuple[str, str | None]:
    """Strip a pin suffix. Privacy mode drops the pin the same way ``/api/pin`` refuses it."""
    body, pin = split_pin(text)
    if privacy:
        return body, None
    return body, valid_pin(req_pin) or pin


def attach_pin(text: str, resource_id: str, *, max_len: int = 2000) -> str:
    """Append a pin suffix if it fits. Otherwise return ``text`` unchanged."""
    pin = valid_pin(resource_id)
    if pin is None:
        return text
    suffix = f"\n[[atlas-pin:{pin}]]"
    if len(text) + len(suffix) > max_len:
        return text
    return text + suffix
