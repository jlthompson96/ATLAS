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
MAX_PASSAGE_CHARS: Final = 900  # verified quote window for the LLM evidence pack
MAX_CLAIMS: Final = 12
_MIN_CLAIM_WORDS: Final = 6  # skip bare titles like "Solar panel."
_STOP: Final = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "about",
        "from",
        "what",
        "when",
        "where",
        "why",
        "how",
        "who",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "it",
        "its",
        "this",
        "that",
        "these",
        "those",
        "as",
        "by",
        "at",
        "into",
        "over",
        "research",
        "summarize",
        "history",
    }
)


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
    """Build claims from question-relevant sentences in each source (no LLM)."""
    q_words = _question_words(question)
    claims: list[Claim] = []
    for src in sources:
        body = collapse_ws(src.text)
        passage = _best_passage(body, q_words)
        if not passage:
            continue
        quote = passage[:MAX_PASSAGE_CHARS]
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


def _question_words(question: str) -> frozenset[str]:
    words = re.findall(r"[a-z0-9][a-z0-9'-]*", question.lower())
    return frozenset(w for w in words if w not in _STOP and len(w) > 2)


def _best_passage(text: str, q_words: frozenset[str]) -> str:
    """Pick a multi-sentence window scored by overlap with the question; skip SEO title lines."""
    if not text:
        return ""
    sentences = [s for s in _sentences(text) if not _looks_like_seo_title(s)]
    if not sentences:
        sentences = list(_sentences(text))
    substantive = [s for s in sentences if len(s.rstrip(".?!").split()) >= _MIN_CLAIM_WORDS]
    if not substantive:
        return max(sentences, key=len)[:MAX_PASSAGE_CHARS] if sentences else text[:MAX_PASSAGE_CHARS]

    scored: list[tuple[int, int, str]] = []
    for i, sentence in enumerate(substantive):
        scored.append((_overlap(sentence, q_words), -i, sentence))
    scored.sort(reverse=True)
    # Anchor on the best sentence, then take neighbours in document order for context.
    best = scored[0][2]
    try:
        anchor = substantive.index(best)
    except ValueError:
        return best[:MAX_PASSAGE_CHARS]
    start = max(0, anchor - 1)
    end = min(len(substantive), anchor + 3)
    passage = " ".join(substantive[start:end]).strip()
    return passage[:MAX_PASSAGE_CHARS]


def _overlap(sentence: str, q_words: frozenset[str]) -> int:
    if not q_words:
        return 0
    words = set(re.findall(r"[a-z0-9][a-z0-9'-]*", sentence.lower()))
    return len(words & q_words)


def _looks_like_seo_title(sentence: str) -> bool:
    """Pipe titles and short all-caps heads are not usable quotes."""
    s = sentence.strip()
    if "|" in s and len(s.split()) <= 14:
        return True
    letters = [c for c in s if c.isalpha()]
    return bool(letters and sum(1 for c in letters if c.isupper()) / len(letters) > 0.7 and len(s.split()) <= 10)


def _first_substantive_sentence(text: str) -> str:
    """First sentence with enough words to be more than a heading. Substring of ``text``."""
    if not text:
        return ""
    for sentence in _sentences(text):
        if _looks_like_seo_title(sentence):
            continue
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


# --- the model's summary: are its [src-N] markers real, and is every statement linked? -----------------------

_CITE: Final = re.compile(r"\[(src-\d{1,4})\]")
_SENTENCE_END: Final = re.compile(r"(?<=[.!?])\s+")
MIN_STATEMENT_CHARS: Final = 25  # shorter fragments ("In short.") are not claims
LINKED_TARGET: Final = 0.95  # PLAN §8 / Phase 5: ≥ 95% of claims linked to stored text


@dataclass(frozen=True)
class SummaryCitations:
    text: str  # unknown markers replaced by [unverified]
    statements: int
    linked: int
    unknown_ids: tuple[str, ...]

    @property
    def linked_share(self) -> float:
        return 1.0 if self.statements == 0 else self.linked / self.statements

    @property
    def ok(self) -> bool:
        return not self.unknown_ids and self.linked_share >= LINKED_TARGET


def check_summary_citations(text: str, evidence_ids: set[str]) -> SummaryCitations:
    """Check the model's narrative against the evidence pack it was given.

    A ``[src-N]`` that names no source in the pack is replaced by ``[unverified]``. A statement counts as
    linked when it, or a later sentence of the same paragraph, carries a known marker (the usual
    "A. B. [src-1]" style). The verified quotes in the pack are stored page text, so a linked statement is
    tied to stored text; an unlinked one is the model's own.
    """
    unknown: list[str] = []

    def mark(m: re.Match[str]) -> str:
        if m.group(1) in evidence_ids:
            return m.group(0)
        unknown.append(m.group(1))
        return "[unverified]"

    checked = _CITE.sub(mark, text)
    statements = linked = 0
    for paragraph in re.split(r"\n\s*\n|\n(?=[-*] )", checked):
        sentences = [x.strip() for x in _SENTENCE_END.split(paragraph.strip()) if x.strip()]
        covered = False
        for sentence in reversed(sentences):
            if any(m.group(1) in evidence_ids for m in _CITE.finditer(sentence)):
                covered = True
            if len(_CITE.sub("", sentence).strip()) < MIN_STATEMENT_CHARS:
                continue
            statements += 1
            linked += covered
    return SummaryCitations(checked, statements, linked, tuple(dict.fromkeys(unknown)))
