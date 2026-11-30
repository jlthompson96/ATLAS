"""Readable page text for research citations; reject challenge / non-content HTML.

Fetched bytes are untrusted. The runner only stores text that passes these checks, so a Cloudflare
interstitial (or similar) never becomes a source or citation snippet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

from atlas.core.sanitize import sanitize

# Visible-text floor: below this, the page is noise even without explicit challenge markers.
_MIN_WORDS: Final = 12
_MIN_ALPHA_CHARS: Final = 40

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
        visible = sanitize(body, media_type="text/html").text.strip()
        # Never fall back to a raw HTML dump: that surfaces ``<!DOCTYPE…>`` as a "citation".
        if not visible:
            return None
        text = visible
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

    # Prefer a real title at the front when the body does not already lead with it.
    combined = f"{title}\n{text}" if title and not _title_already_leads(title, text) else text
    return PageText(title=title, text=combined)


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
