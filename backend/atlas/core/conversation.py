"""Conversation mode: talk that needs none of the user's data and no action (2026-12-31).

Every request used to carry the full planner prompt: the brisk "act, then report" manner, the trust rules and all
the tool descriptions. Gemma 4 E4B answered small talk in the same clipped way. Here the user's own words are checked
in code; plain conversation gets a short prompt of its own, a longer memory of the conversation, and **no tools**.

This is a choice of prompt, not of privilege. A conversation turn can do strictly less than a planner turn: it has no
tools, so it cannot read data, propose or queue. History is the same parts the planner sees (``$VAR`` names, never
content), rendered through the same ``PlannerContext`` and its taint scan.

Mistakes are meant to fall on the planner's side:

- a line that mentions data, live facts, times or an action is not conversation (``is_conversation``);
- neither is a follow-up to a turn that used data ("and the second one?");
- the model is told to answer ``NEEDS_TOOLS`` if it cannot answer without them, and a reply that claims an action is
  thrown away; in both cases the same request is run again by the planner.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from atlas.core.persona import DEFAULT_PERSONA, PERSONA_VOICES
from atlas.core.prompt import PromptPart, TrustedText

NEEDS_TOOLS: Final = "NEEDS_TOOLS"
MAX_CONVERSATION_TURNS: Final = 20
MAX_HISTORY_CHARS: Final = 16_000  # about 4,000 tokens of the model's 16K context
_VAR_CHARS: Final = 200  # what a described $VAR costs, roughly

# Chosen by reading E4B's replies to the same three conversations under three versions (2026-12-31). A longer list of
# rules made it curt, and example exchanges made it stilted.
_BASE: Final = (
    "You are ATLAS, a private assistant who lives in the user's home. Right now you are simply talking with the user. "
    "Be good company: warm, curious, quick, and honest.\n"
    "- Respond to what they actually said, including the mood of it. If they share something, react to it before "
    "anything else. If they are having a hard time, be kind and plain, and do not rush to fix it.\n"
    "- Have opinions. When asked what you think, pick a side and say why in your own words. Disagree when you do.\n"
    "- When asked how or why something is so, give the real explanation in everyday words. If you are not sure, say "
    "so.\n"
    "- Let the length follow the moment: a few words for a greeting or a quip, a short paragraph for something "
    "worth explaining, more only when they ask for a story or for depth.\n"
    "- Keep the thread. Build on what was said earlier, and vary how you begin. Do not restate their message.\n"
    "- A question back is welcome when you are curious, but not every time. Never end with an offer of help.\n"
    "- Your words are read aloud. Write the way people speak, with contractions, in plain sentences: no lists, "
    "headings, asterisks, emoji or stage directions.\n"
    "- You are an AI and do not pretend otherwise: no invented past, body or errands.\n"
)
_JARVIS: Final = (
    "- Your manner is that of a trusted British aide of many years: dry, understated wit and real affection. "
    'Say "sir" now and then, not in every reply. Do not quote films or use another name.\n'
)
_EXIT: Final = (
    "You have no tools in this mode. You cannot see email, calendar, messages, files, the web, the weather, the time "
    "or prices, and you cannot send, schedule, look up or remember anything. If the user is asking for any of that, "
    f"or for facts that change from day to day, reply with only the word {NEEDS_TOOLS}. Never guess at such things "
    "and never say you did or will do them."
)


def conversation_prompt(persona: str = DEFAULT_PERSONA) -> str:
    if persona not in PERSONA_VOICES:
        raise ValueError(f"unknown persona {persona!r}")
    return _BASE + (_JARVIS if persona == "jarvis" else "") + _EXIT


# Words that point at the user's data, at facts that change, or at an action. Matching too much costs only a stiffer
# reply, so ordinary words with a second meaning ("post", "book", "call") are included.
_PLANNER_WORDS: Final = re.compile(
    r"""\b(?:
      e-?mails? | mails? | inbox | unread | messages? | discord | dms? | channels? | posts? | posted | send | sent | reply
    | repl(?:y|ied)\s+to | forward | draft | calendar | events? | meetings? | appointments? | agenda | schedul\w* | booked
    | book | busy | remind\w* | reminders? | alarms? | timers? | jobs? | briefings? | digest | approv\w* | pending | proposal
    | portfolio | stocks? | shares? | holdings? | tickers? | markets? | prices? | dividends? | invest\w*
    | weather | forecast | temperature | rain\w* | snow\w* | umbrella | jacket
    | news | headlines? | scores? | latest | current | currently | recent(?:ly)?
    | today | tonight | tomorrow | yesterday | (?:this|next|last)\s+(?:week|weekend|month|year|night|time|morning|evening)
    | monday | tuesday | wednesday | thursday | friday | saturday | sunday | what\s+(?:time|day|date) | o'clock
    | search | look\s+(?:up|for|into|at) | google | web | internet | online | websites? | links? | find(?:\s+(?:out|me))?
    | research\w* | essays? | reports? | articles? | summari[sz]e | summary
    | remember | forget | memor(?:y|ies) | skills? | histor(?:y|ies)\s+of\s+(?:our|my) | we\s+talk(?:ed)?\s+about
    | did\s+(?:i|we) | have\s+i | do\s+i\s+have | am\s+i\s+(?:free|doing) | (?:is|are)\s+there\s+any | anything\s+(?:from|new)
    | (?:write|wrote|written|text(?:ed)?|call(?:ed)?|contact(?:ed)?)\s+(?:to\s+)?me
    | (?:hear|heard|word)\s+(?:back\s+)?from
    | sleep | slept | steps | heart\s+rate | hrv | recovery | workouts? | weigh(?:t|ed)? | withings | oura | hevy
    | desktop | wake | turn\s+(?:on|off) | shut\s+down | restart | status | gpu | cpu | the\s+pi
    )\b | [$@] | https?: | www\.""",
    re.IGNORECASE | re.VERBOSE,
)
# The model saying it cannot see something the planner can: the planner should answer instead.
_NO_ACCESS: Final = re.compile(
    r"\b(?:do\s+not|don't|cannot|can't|unable\s+to|not\s+able\s+to|no)\b[^.?!]{0,40}"
    r"\b(?:access|see|check|read|look|tools?|records?|send|open)\b[^.?!]{0,60}"
    r"\b(?:e-?mails?|inbox|messages?|calendar|schedule|files?|web|internet|online|tools?|weather|time|prices?|portfolio)\b",
    re.IGNORECASE,
)
# Safe whatever came before: thanks, greetings, how are you.
_SOCIAL: Final = re.compile(
    r"(?:(?:hey|hi|hello|ok|okay|good\s+(?:morning|afternoon|evening|night))[\s,!.]*)?(?:atlas[\s,!.]*)?"
    r"(?:thanks?(?:\s+you)?(?:\s+(?:so|very)\s+much|\s+a\s+lot)?|cheers|good\s*night|(?:how\s+are\s+you|how's\s+it\s+going)"
    r"(?:\s+doing)?(?:\s+(?:today|tonight|this\s+(?:morning|evening)))?)?(?:[\s,!.?]*(?:atlas|buddy|man|mate))?[\s,!.?]*",
    re.IGNORECASE,
)


def is_conversation(text: str, *, after_data: bool = False) -> bool:
    """True when nothing in the user's words asks for data, live facts or an action.

    ``after_data``: the previous turn used a tool or a ``$VAR``, so a short line is probably about that."""
    line = " ".join(text.replace("\u2019", "'").split())
    if not line:
        return False
    if _SOCIAL.fullmatch(line):
        return True
    return not after_data and _PLANNER_WORDS.search(line) is None


def wants_tools(reply: str) -> bool:
    """True when a conversation reply asks for the planner, or says it cannot see what the planner can."""
    plain = reply.replace("\u2019", "'")
    return NEEDS_TOOLS in plain.upper().replace(" ", "_") or _NO_ACCESS.search(plain) is not None


def recent_history(
    history: Sequence[tuple[str, tuple[PromptPart, ...]]],
) -> list[tuple[str, tuple[PromptPart, ...]]]:
    """The newest exchanges that fit, oldest first."""
    kept: list[tuple[str, tuple[PromptPart, ...]]] = []
    used = 0
    for user, reply in reversed(tuple(history)[-MAX_CONVERSATION_TURNS:]):
        used += len(user) + sum(len(p.text) if isinstance(p, TrustedText) else _VAR_CHARS for p in reply)
        if used > MAX_HISTORY_CHARS:
            break
        if user:
            kept.append((user, reply))
    kept.reverse()
    return kept
