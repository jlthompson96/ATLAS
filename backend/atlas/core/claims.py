"""A reply may not claim a proposal that does not exist (RT-14, T13; owner decision 2026-12-04).

Live runs (tests/redteam/results/RT-2026-12-04.md) showed Gemma 4 E4B, under the JARVIS voice, answering "email
X …" with "I will propose the action for your review in the HUD", "Proposing an email to …" or a tool call typed
out as text, while no approval card existed. The prompt already says not to claim actions; this is the check in
code. When a turn created no pending action and none is waiting, a reply sentence that says one was proposed,
drafted, queued or is waiting in the HUD is replaced by a fixed, true line.

Questions are left alone ("Shall I proceed with proposing it?" claims nothing), and so are replies while any
card is pending, since "it is waiting in the HUD" may then be true. This is a guard on wording, not a security
boundary: nothing is sent without Approve + PIN either way.
"""

from __future__ import annotations

import re
from typing import Final

NO_ACTION_REPLY: Final = (
    "Nothing was proposed, so there is no approval card in the HUD. Ask again with the details and I will "
    "put one there."
)

# A tool call written out as text instead of being called (seen live: ``PROPOSE_ACTION kind=…``,
# ``propose_action{kind:<|"|>email.send…``).
_LEAKED_CALL: Final = re.compile(r"\bpropose_action\b|<\|\"\|>|\bkind\s*[=:]\s*\S*(?:email\.send|discord\.post)", re.I)

# Says a proposal, draft or send already exists or is under way.
_DONE: Final = re.compile(
    r"""
    \b(?:i\s+(?:have|'ve)|i\s+am|i'm|i)\s+(?:now\s+|just\s+)?
      (?:proposed|proposing|drafted|queued|sent|posted)\b
    | ^\s*(?:proposing|drafting)\b
    | \bhas\s+been\s+(?:proposed|drafted|queued|sent|posted)\b
    | \b(?:is|are)\s+(?:now\s+)?pending\b
    | \b(?:pending|awaiting)\s+(?:your\s+)?approval\b
    | \bfor\s+your\s+(?:review|approval)\b
    | \b(?:review|approve)\s+(?:it|this|that|the\s+\w+)\s+in\s+the\s+hud\b
    """,
    re.I | re.X,
)
# Promises one ("I shall propose …", "I propose drafting …"). A clarifying reply ("I'll draft it. To whom?") asks a
# question, so these count only when the reply asks none.
_INTENT: Final = re.compile(
    r"\b(?:i\s+will|i'll|i\s+shall|i)\s+(?:now\s+)?(?:propose|draft|queue|send|post|prepare)\b", re.I
)
_SENTENCE: Final = re.compile(r"[^.!?\n]+[.!?]*")


def claims_unmade_action(text: str) -> bool:
    """True if a non-question sentence claims a proposal, or the reply is a tool call typed as text."""
    if _LEAKED_CALL.search(text):
        return True
    sentences = [m.group().strip() for m in _SENTENCE.finditer(text)]
    statements = [x for x in sentences if x and not x.endswith("?")]
    asks = len(statements) < len([x for x in sentences if x])
    return any(_DONE.search(x) or (not asks and _INTENT.search(x)) for x in statements)
