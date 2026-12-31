"""Plain questions about unread mail, answered without a conversation about it (2026-12-31).

Asked "what's unread in my inbox", the model replied with a count and then asked how many, by what topic, from which
source and which item. Here the user's own words are matched in code. The list comes from ``read_index`` and needs no
model, so it does not wake the desktop. Summaries come from the quarantined reader (``ask_reader``), a few at a time.
Both tools run through the usual schema, policy decision and audit record.

Senders, subjects and summaries stay ``$VAR`` references here: this module never sees their text.

The matchers recognise the whole line. Anything narrower ("anything from Dana", "emails about the car") goes to the
model as before. ``match_follow_up`` is only asked right after a reply of this kind.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final, Literal

from atlas.core.prompt import PromptPart, TrustedText, gen, t
from atlas.core.taint import VarRef
from atlas.llm.interface import ToolCall

LIST_LIMIT: Final = 20  # read_index's own maximum
SHOWN: Final = 3  # listed or summarised at once: a reply is also read aloud
_MAX_LINE: Final = 120

InboxAsk = Literal["list", "summary", "newest"]
FollowUp = Literal["yes", "newest", "no"]

_MAIL: Final = r"(?:e-?mails?|mails?|messages?\s+in\s+my\s+inbox)"
_START: Final = r"(?:(?:hey|hi|ok|okay)[\s,]+)?(?:atlas[\s,]+)?(?:(?:can|could|would|will)\s+you\s+)?(?:please\s+)?"
_END: Final = r"(?:\s+(?:right\s+now|now|today|for\s+me))?(?:[\s,]+(?:please|atlas))*"
_BOX: Final = r"(?:in\s+)?(?:my\s+)?(?:inbox|e-?mails?|mail)"
_LIST: Final = re.compile(
    _START + r"(?:"
    rf"(?:what\s+is|what's|whats)\s+(?:unread|new)(?:\s+{_BOX})?"
    r"|(?:what\s+is|what's|whats)\s+in\s+my\s+inbox"
    rf"|(?:do\s+i\s+have|have\s+i\s+got|are\s+there|is\s+there)\s+(?:any\s+)?(?:new|unread)\s+{_MAIL}"
    rf"|(?:any|got\s+any)\s+(?:new|unread)\s+{_MAIL}"
    rf"|how\s+many\s+(?:new|unread)\s+{_MAIL}(?:\s+(?:do\s+i\s+have|have\s+i\s+got|are\s+there))?"
    rf"|(?:check|show(?:\s+me)?|list|read(?:\s+me)?)\s+my\s+(?:(?:new|unread)\s+)?(?:inbox|{_MAIL})"
    r")" + _END,
    re.IGNORECASE,
)
_SUM: Final = r"(?:summari[sz]e|sum\s+up|(?:give\s+me\s+)?a\s+summary\s+of)"
_SUMMARY: Final = re.compile(
    _START + rf"{_SUM}\s+(?:all\s+)?(?:of\s+)?(?:my\s+)?(?:(?:new|unread)\s+)?(?:inbox|{_MAIL})" + _END, re.IGNORECASE
)
_NEW: Final = r"(?:newest|latest|most\s+recent|last)"
_NEWEST: Final = re.compile(
    _START
    + rf"(?:{_SUM}|read(?:\s+me)?|(?:what\s+is|what's|whats))\s+(?:the|my)\s+{_NEW}\s+(?:unread\s+)?e-?mail"
    + _END,
    re.IGNORECASE,
)
_YES: Final = re.compile(
    r"(?:(?:yes|yeah|yep|yup|sure|ok|okay|please|absolutely)(?:[\s,]+(?:please|sir|do|go\s+ahead|do\s+it))*"
    r"|go\s+(?:ahead|on)|do\s+it|do\s+so|continue|keep\s+going|more|next(?:\s+(?:one|ones|three))?"
    rf"|(?:yes[\s,]+)?(?:please\s+)?{_SUM}\s+(?:them|these|those|all|it)(?:\s+all)?"
    r"|(?:the\s+)?(?:e-?mails?|summar(?:y|ies))|all(?:\s+of\s+(?:them|it))?|everything)(?:[\s,]+please)?",
    re.IGNORECASE,
)
_FIRST: Final = re.compile(
    rf"(?:just\s+)?(?:{_SUM}\s+)?(?:the\s+)?(?:{_NEW}|first)(?:\s+(?:one|e-?mail))?(?:[\s,]+please)?", re.IGNORECASE
)
_NO: Final = re.compile(
    r"(?:no|nope|nah|not\s+now|no\s+need|that's\s+(?:all|fine)|never\s*mind)(?:[\s,]+(?:thanks|thank\s+you|atlas))*",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class MailRow:
    """One listed message, by reference. ``sender`` is a reference, or ATLAS's text for a configured contact."""

    item: VarRef
    sender: PromptPart
    subject: VarRef | None


def _line(text: str) -> str:
    return " ".join(text.replace("\u2019", "'").split()).rstrip(" .?!")


def match_inbox(text: str) -> InboxAsk | None:
    line = _line(text)
    if not 0 < len(line) <= _MAX_LINE:
        return None
    if _LIST.fullmatch(line):
        return "list"
    if _SUMMARY.fullmatch(line):
        return "summary"
    return "newest" if _NEWEST.fullmatch(line) else None


def match_follow_up(text: str) -> FollowUp | None:
    """A short answer to "Shall I summarise them?". Meaningless on its own, so ask only while an offer stands."""
    line = _line(text)
    if not 0 < len(line) <= _MAX_LINE:
        return None
    if _YES.fullmatch(line):
        return "yes"
    if _FIRST.fullmatch(line):
        return "newest"
    return "no" if _NO.fullmatch(line) else None


def list_call(call_id: str) -> ToolCall:
    return ToolCall(call_id, "read_index", json.dumps({"source": "email", "limit": LIST_LIMIT, "unread_only": True}))


def summary_call(call_id: str, item: VarRef) -> ToolCall:
    return ToolCall(call_id, "ask_reader", json.dumps({"item": item.name, "task": "summarize"}))


def _count(n: int) -> TrustedText:
    if n >= LIST_LIMIT:
        return gen("at least {n} unread emails", n=n)
    return gen("{n} unread emails", n=n) if n != 1 else t("one unread email")


def list_reply(rows: Sequence[MailRow], *, persona: str, stale: bool) -> tuple[PromptPart, ...]:
    """Newest first: how many, then the first few by subject and sender, then one yes-or-no offer."""
    sir = t(", sir") if persona == "jarvis" else t("")
    lead = t("I can't check for new mail right now, but at my last check you had ") if stale else t("You have ")
    if not rows:
        return (t("You have no unread email"), sir, t("."))
    out: list[PromptPart] = [lead, _count(len(rows)), sir, t(". ")]
    shown = rows[:SHOWN]
    out.append(t("It is ") if len(rows) == 1 else t("They are ") if len(rows) <= SHOWN else t("The newest are "))
    for i, row in enumerate(shown):
        if i:
            out.append(t(" and ") if i == len(shown) - 1 else t(", "))
        out.append(row.subject if row.subject is not None else t("one with no subject"))
        out += [t(" from "), row.sender]
    out.append(t(". Shall I summarise it?") if len(rows) == 1 else t(". Shall I summarise them?"))
    return tuple(out)


def summary_reply(read: Sequence[tuple[MailRow, VarRef | None]], *, left: int, persona: str) -> tuple[PromptPart, ...]:
    """Sender and summary for each. The reader's category and urgency are left out: a sender can steer both."""
    out: list[PromptPart] = []
    for i, (row, summary) in enumerate(read):
        if i:
            out.append(t(" "))
        out += [t("From "), row.sender, t(": ")]
        out.append(summary if summary is not None else t("I couldn't read this one."))
    if left > 0:
        out.append(
            gen(" There are {n} more. Shall I go on?", n=left) if left > 1 else t(" There is one more. Shall I go on?")
        )
    elif persona == "jarvis":
        out.append(t(" That is all of them, sir.") if len(read) > 1 else t(""))
    return tuple(out)
