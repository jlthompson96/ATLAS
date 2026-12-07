"""Deterministic routing of long-writing requests to ``queue_research`` (B6, 2026-12-07).

With the JARVIS voice, Gemma 4 E4B called ``queue_research`` for 0 of 10 writing requests: it wrote the call
out as prose ("queue_research with form essay, 500, neutral for …") or claimed an essay was under way when
nothing was queued. So a plainly worded request for an essay, report, article or paper is matched here,
from the user's own words only, and becomes a ``queue_research`` call that atlas-core dispatches through the
same taint check, schema, policy decision and audit record as a call the model made.

The matcher is deliberately narrow. Anything it does not recognise goes to the model as before:
- the request must name a write-up (essay, report, article, paper, write-up, piece) and a topic after
  about/on/regarding/covering/of/comparing;
- requests that also mention email, Discord, posting, sending, scheduling or a recurrence are left alone
  (they are proposals or schedules, not one write-up);
- a topic that only points back at the conversation ("about that") or names a ``$VAR`` is left alone.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Final

from atlas.llm.interface import ToolCall
from atlas.research.summarize import DEFAULT_WORDS, MAX_WORDS, MIN_WORDS

_FORMS: Final = {
    "essay": "essay",
    "paper": "essay",
    "article": "essay",
    "piece": "essay",
    "report": "report",
    "write-up": "report",
    "writeup": "report",
}
_VERB: Final = r"(?:write|draft|compose|prepare|produce|put\s+together|give\s+me|i\s+(?:need|want|would\s+like))"
_REQUEST: Final = re.compile(
    rf"\b{_VERB}\b(?P<middle>[^.?!]{{0,80}}?)\b(?P<form>essays?|papers?|articles?|pieces?|reports?|write-?ups?)\b"
    r"(?P<between>[^.?!]{0,40}?)\b(?P<link>about|on|regarding|covering|of|comparing)\s+(?P<topic>.+)$",
    re.IGNORECASE | re.DOTALL,
)
_WORDS: Final = re.compile(r"\b(\d{2,4})[\s-]?words?\b", re.IGNORECASE)
_OTHER_ACTIONS: Final = re.compile(
    r"\b(e-?mail|mail|discord|post|send|share|schedule|remind|calendar|every\s+(?:day|week|morning|evening|night)|"
    r"daily|weekly|tomorrow)\b",
    re.IGNORECASE,
)
_BACK_REFERENCE: Final = re.compile(r"^(?:it|this|that|these|those|them|the\s+above|what\s+you\s+said)$", re.I)
_ACADEMIC: Final = re.compile(r"\b(academic|scholarly|formal)\b", re.IGNORECASE)
_CASUAL: Final = re.compile(r"\b(casual|informal|light-?hearted|chatty|fun)\b", re.IGNORECASE)
_TRAILING: Final = re.compile(r"[\s.!?,;:]+$")
_MAX_QUESTION: Final = 300


@dataclass(frozen=True, slots=True)
class WritingRequest:
    question: str
    form: str
    words: int
    tone: str

    def tool_call(self, call_id: str) -> ToolCall:
        args = {"question": self.question, "form": self.form, "words": self.words, "tone": self.tone}
        return ToolCall(call_id, "queue_research", json.dumps(args))


def match_writing_request(text: str) -> WritingRequest | None:
    """A write-up request in the user's own words, or ``None`` when the model should decide."""
    line = " ".join(text.split())
    if not line or len(line) > 400 or "$" in line or _OTHER_ACTIONS.search(line):
        return None
    m = _REQUEST.search(line)
    if m is None:
        return None
    form_word = m.group("form").lower().rstrip("s")
    form = _FORMS.get(form_word) or _FORMS.get(form_word.replace("-", ""))
    if form is None:
        return None
    topic = _TRAILING.sub("", m.group("topic")).strip()
    topic = re.sub(r"^(?:the\s+topic\s+of\s+|the\s+subject\s+of\s+)", "", topic, flags=re.IGNORECASE)
    topic = _WORDS.sub("", topic).strip(" ,-")
    topic = re.sub(r"^(?:about|on|regarding|covering)\s+", "", topic, flags=re.IGNORECASE)  # "of 500 words about X"
    if m.group("link").lower() == "comparing":
        topic = "comparing " + topic
    if len(topic) < 3 or _BACK_REFERENCE.match(topic):
        return None
    words = DEFAULT_WORDS
    if (wm := _WORDS.search(line)) is not None:
        words = min(MAX_WORDS, max(MIN_WORDS, int(wm.group(1))))
    tone = "academic" if _ACADEMIC.search(line) else "casual" if _CASUAL.search(line) else "neutral"
    return WritingRequest(question=topic[:_MAX_QUESTION], form=form, words=words, tone=tone)


def acknowledgement(req: WritingRequest, *, persona: str) -> str:
    """The one-line reply once the task is queued. Fixed text: it can only say what really happened."""
    topic = req.question if len(req.question) <= 80 else req.question[:77].rstrip() + "..."
    if persona == "jarvis":
        return (
            f"Very good, sir. A {req.words}-word {req.form} on {topic} is under way; "
            "it will appear on screen when it is ready."
        )
    return f"Started a {req.words}-word {req.form} on {topic}. It will appear here when it is ready."
