"""Readable page text for research citations; reject challenge / non-content HTML.

Fetched bytes are untrusted. The runner only stores text that passes these checks, so a Cloudflare
interstitial (or similar) never becomes a source or citation snippet.

When the optional ``research`` extra is installed, HTML is extracted with **trafilatura**
(main content only: nav/footer/chrome dropped). Without it, or if trafilatura finds nothing,
we fall back to ``atlas.core.sanitize`` visible text. Plain text never goes through trafilatura.

This module is the one caller of ``sanitize`` outside the quarantined reader (ADR 0001, research
exception). Citation checks need the verbatim visible text; the reader returns a paraphrase and
must not hand that text out as a plain ``str``. The stored text stays in the research result and
the tainted transcript. It is not planner input: do not wrap it in ``TrustedText``.
"""

from __future__ import annotations

import html
import logging
import re
from dataclasses import dataclass
from typing import Final

from atlas.core.sanitize import sanitize

log = logging.getLogger("atlas.research.page_text")

# Visible-text floor: below this, the page is noise even without explicit challenge markers.
_MIN_WORDS: Final = 12
_MIN_ALPHA_CHARS: Final = 40
# Cap stored body so one page cannot dominate the journal / evidence pack.
_MAX_TEXT_CHARS: Final = 12_000

_TITLE_RE: Final = re.compile(r"<title\b[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_TAG_RE: Final = re.compile(r"<[^>]+>")
_WS_RE: Final = re.compile(r"\s+")

# Interstitial / bot-wall markers in title, visible text, or raw HTML (case-insensitive).
_CHALLENGE_MARKERS: Final = (
    "just a moment",
    "attention required",
    "enable javascript and cookies",
    "checking your browser before accessing",
    "needs to review the security of your connection",
    "cf-browser-verification",
    "cf-challenge",
    "challenge-platform",
    "/cdn-cgi/challenge",
    "__cf_chl",
    "cf-chl-",
    "_cf_chl_opt",
    "challenge-error-text",
    "please verify you are a human",
    "verify you are human",
    "ddos protection by",
    "why have i been blocked",
    "performing security verification",
    "security check to access",
    "are you a robot",
    "captcha-delivery",
    "px-captcha",
)


@dataclass(frozen=True, slots=True)
class PageText:
    """Title (may be empty) and visible body text safe to store for citations."""

    title: str
    text: str


def extract_research_text(body: bytes, *, status: int = 200) -> PageText | None:
    """Return title + readable text, or ``None`` if the response is non-content / a challenge page."""
    if not (200 <= status < 300):
        return None
    if not body or not body.strip():
        return None

    raw = body.decode("utf-8", "replace")
    title = _html_title(raw)
    htmlish = _looks_like_html(raw)

    if htmlish:
        text = _html_body_text(raw, body)
        # Never fall back to a raw HTML dump: that surfaces ``<!DOCTYPE…>`` as a "citation".
        if not text:
            return None
    else:
        text = sanitize(body, media_type="text/plain").text.strip()
        if not text:
            return None

    if _is_challenge(title=title, text=text, raw=raw):
        return None
    if not _has_signal(text):
        return None
    if _looks_like_markup_dump(text):
        return None

    # Keep title separate: prepending it used to become the "first sentence" claim (SEO title only).
    title = html.unescape(title).strip()[:200]
    text = html.unescape(text)[:_MAX_TEXT_CHARS].strip()
    if title and _title_already_leads(title, text):
        # Drop a duplicated leading heading so claims start on real prose.
        text = text[len(title) :].lstrip(" .-:\n\t")
    if not _has_signal(text):
        return None
    return PageText(title=title, text=text)


def _html_body_text(raw: str, body: bytes) -> str:
    """Main-content text from HTML: trafilatura when available, else sanitize visible text."""
    visible = sanitize(body, media_type="text/html").text.strip()
    extracted = _trafilatura_text(raw)
    if extracted:
        # trafilatura doesn't apply sanitize's hidden-text rules (display:none, font-size:0, white on white):
        # keep only its lines that a reader of the page can see (review N5).
        seen = " ".join(visible.split())
        kept = [line for line in extracted.splitlines() if line.strip() and " ".join(line.split()) in seen]
        if kept:
            return "\n".join(kept)
    return visible


def _trafilatura_text(raw: str) -> str:
    """Extract main article text only. Never fetches; returns '' if unavailable or empty."""
    try:
        import trafilatura
    except ImportError:
        return ""
    try:
        # favor_precision drops chrome; include_links=False keeps citation text clean.
        out = trafilatura.extract(
            raw,
            include_comments=False,
            include_tables=True,
            include_links=False,
            include_images=False,
            favor_precision=True,
            output_format="txt",
        )
    except Exception as exc:
        # Untrusted HTML + optional library: never let extract kill a research task.
        log.warning("trafilatura extract failed: %s", type(exc).__name__)
        return ""
    if not isinstance(out, str):
        return ""
    # One line per paragraph, so the visible-text filter in _html_body_text can drop just the hidden ones.
    return "\n".join(_WS_RE.sub(" ", line).strip() for line in out.splitlines() if line.strip())


def _html_title(raw: str) -> str:
    m = _TITLE_RE.search(raw[:8192])
    if m is None:
        return ""
    inner = _TAG_RE.sub(" ", m.group(1))
    return _WS_RE.sub(" ", inner).strip()[:200]


def _looks_like_html(raw: str) -> bool:
    head = raw.lstrip()[:512].lower()
    return (
        head.startswith("<!doctype")
        or head.startswith("<html")
        or head.startswith("<?xml")
        or "<html" in head
        or "<head" in head
        or "<body" in head
    )


def _is_challenge(*, title: str, text: str, raw: str) -> bool:
    blob = f"{title}\n{text}\n{raw[:12_000]}".lower()
    if any(marker in blob for marker in _CHALLENGE_MARKERS):
        return True
    # Cloudflare (and peers) often pair challenge HTML with robots noindex,nofollow.
    return bool(
        "noindex" in blob
        and "nofollow" in blob
        and ("cloudflare" in blob or "cf-ray" in blob or "cdn-cgi" in blob or not _has_signal(text))
    )


def _has_signal(text: str) -> bool:
    words = [w for w in re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]*", text) if len(w) > 1]
    alpha = sum(1 for ch in text if ch.isalpha())
    return len(words) >= _MIN_WORDS and alpha >= _MIN_ALPHA_CHARS


def _looks_like_markup_dump(text: str) -> bool:
    head = text.lstrip()[:120].lower()
    return (
        head.startswith("<!doctype")
        or head.startswith("<html")
        or head.startswith("<head")
        or "content-type: text/html" in head
    )


def _title_already_leads(title: str, text: str) -> bool:
    t = _WS_RE.sub(" ", title).strip().lower()
    lead = _WS_RE.sub(" ", text[: len(title) + 40]).strip().lower()
    return bool(t) and lead.startswith(t)
