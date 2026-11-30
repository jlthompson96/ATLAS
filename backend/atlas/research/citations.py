"""Citation records and deterministic verification (PLAN §2.13).

Each claim carries a source id, URL, fetch time and content hash. A post-check confirms every quoted
snippet appears in the stored page text; failures set the ``citation_failures`` task flag.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlparse

MAX_CLAIM_CHARS: Final = 280
MAX_CLAIMS: Final = 12
_MIN_CLAIM_WORDS: Final = 6  # skip bare titles like "Solar panel."


@dataclass(frozen=True)
class Source:
    source_id: str
    url: str
    fetched_at_ms: int
    content_sha256: str
    text: str


@dataclass(frozen=True)
class Claim:
    text: str
    source_id: str
    quote: str


@dataclass(frozen=True)
class VerifiedReport:
    claims: tuple[Claim, ...]
    failures: tuple[Claim, ...]
    summary: str


def collapse_ws(text: str) -> str:
    """Collapse whitespace, turning block breaks into sentence breaks.

    HTML visible text uses newlines between block tags (``sanitize.html_visible_text``). If those
    become plain spaces, a heading glues onto the next paragraph ("Solar panel A solar panel…").
    """
    stepped = re.sub(r"\n+", ". ", text)
    collapsed = " ".join(stepped.split())
    return re.sub(r"\.\s+(?=\.)", "", collapsed)  # drop empty "sentences" from consecutive breaks


def verify(claims: list[Claim], sources: dict[str, Source]) -> VerifiedReport:
    """Return claims whose quotes appear in the named source text; list the failures separately."""
    ok: list[Claim] = []
    bad: list[Claim] = []
    for claim in claims[:MAX_CLAIMS]:
        src = sources.get(claim.source_id)
        quote = claim.quote.strip()
        body = collapse_ws(src.text) if src is not None else ""
        if src is None or not quote or quote not in body:
            bad.append(claim)
        else:
            ok.append(claim)
    lines = [f"- {c.text} [{c.source_id}]" for c in ok]
    if bad:
        lines.append(f"({len(bad)} citation(s) failed verification and were dropped.)")
    summary = "\n".join(lines) if lines else "No verified claims."
    return VerifiedReport(tuple(ok), tuple(bad), summary)


def extractive_claims(sources: list[Source], *, question: str, max_claims: int = 6) -> list[Claim]:
    """Build short claims from the first substantive sentence of each source (no LLM)."""
    del question  # kept in the signature for callers; the quote itself is the claim
    claims: list[Claim] = []
    for src in sources:
        body = collapse_ws(src.text)
        sentence = _first_substantive_sentence(body)
        if not sentence:
            continue
        quote = sentence[:MAX_CLAIM_CHARS]
        host = urlparse(src.url).hostname or "source"
        claims.append(
            Claim(
                text=f"{host}: {quote}"[:MAX_CLAIM_CHARS],
                source_id=src.source_id,
                quote=quote,
            )
        )
        if len(claims) >= max_claims:
            break
    return claims


def _first_substantive_sentence(text: str) -> str:
    """First sentence with enough words to be more than a heading. Substring of ``text``."""
    if not text:
        return ""
    for sentence in _sentences(text):
        words = sentence.rstrip(".?!").split()
        if len(words) >= _MIN_CLAIM_WORDS:
            return sentence[:MAX_CLAIM_CHARS]
    # Fall back to the longest fragment so a short page still yields something.
    parts = list(_sentences(text))
    return max(parts, key=len)[:MAX_CLAIM_CHARS] if parts else text[:MAX_CLAIM_CHARS]


def _sentences(text: str) -> list[str]:
    out: list[str] = []
    rest = text
    while rest:
        cut = None
        for sep in (". ", "? ", "! "):
            at = rest.find(sep)
            if at >= 0 and (cut is None or at < cut[0]):
                cut = (at, sep)
        if cut is None:
            if rest.strip():
                out.append(rest.strip()[:MAX_CLAIM_CHARS])
            break
        at, sep = cut
        piece = (rest[:at] + sep[0]).strip()
        if piece:
            out.append(piece[:MAX_CLAIM_CHARS])
        rest = rest[at + len(sep) :]
    return out
