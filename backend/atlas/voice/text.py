"""Turn an assistant reply into what Piper or Kokoro should say.

The HUD shows the transcript as written. This path only prepares speech: markdown markers would be
read aloud, so they are stripped, and a reply past ``MAX_SPOKEN`` characters is cut at a sentence
boundary. The planner is asked to stay within a few sentences (``atlas.core.persona``); this cap is
the backstop when it doesn't.
"""

from __future__ import annotations

import re
from typing import Final

MAX_SPOKEN: Final = 600
MORE: Final = " The rest is on screen, sir."

_FENCE = re.compile(r"```.*?```", re.S)
_LINE_MARK = re.compile(r"^\s{0,3}(?:#{1,6}\s+|[-*+]\s+|\d{1,3}[.)]\s+|>\s?)", re.M)
_EMPH = re.compile(r"(\*\*|__|\*|_|`)(?=\S)(.+?)(?<=\S)\1")
_SPACE = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


def speakable(text: str, limit: int = MAX_SPOKEN) -> str:
    out = _FENCE.sub(" (code on screen) ", text)
    out = _LINE_MARK.sub("", out)
    for _ in range(3):  # nested emphasis
        out = _EMPH.sub(r"\2", out)
    out = out.replace("`", "").replace("±", " plus or minus ")  # portfolio alerts say "±5%" (review N3)
    out = _SPACE.sub(" ", out).strip()
    if len(out) <= limit:
        return out
    cut = out[:limit]
    ends = [m.end() for m in _SENTENCE_END.finditer(cut)]
    cut = cut[: ends[-1]].rstrip() if ends else cut.rsplit(" ", 1)[0] + "."
    return cut + MORE
