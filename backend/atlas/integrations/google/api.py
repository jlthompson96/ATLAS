"""Gmail API v1 and Calendar API v3, with the access token from ``oauth.refresh``.

* Read path (atlas-google): HTTPS GET only. Send path (atlas-executor / ``gmail.send`` grant): one POST
  ``users/me/messages/send``. Hosts are the allowlist in contracts/services.md §3; redirects refused; answers
  bounded.
* Everything that comes back on read is **untrusted** (senders, subjects, bodies, event titles and descriptions):
  it is bounded and handed on as data, never interpreted. IDs are checked against the shape Google documents, so a
  provider ID can't carry text into a resource ID (atlas.core.taint, review F4).
* Nothing is logged except counts, sizes and HTTP statuses — never recipients, subjects or bodies.
"""

from __future__ import annotations

import base64
import datetime as dt
import http.client
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import getaddresses
from typing import Any, Final
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

GMAIL: Final = "https://gmail.googleapis.com/gmail/v1/users/me"
CALENDAR: Final = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
API_HOSTS: Final = frozenset({"gmail.googleapis.com", "www.googleapis.com"})
HTTP_TIMEOUT_S: Final = 20.0
MAX_RESPONSE: Final = 4 * 1024 * 1024  # a format=full message with inline parts
MAX_BODY: Final = 64 * 1024  # what reaches the reader, per message
MAX_TEXT: Final = 500  # events.v1 UntrustedText
MAIL_QUERY: Final = "in:inbox newer_than:7d"
UNREAD_QUERY: Final = "in:inbox is:unread newer_than:7d"
MAIL_MAX: Final = 50
EVENTS_MAX: Final = 50
CALENDAR_DAYS: Final = 7
GMAIL_ID: Final = re.compile(r"^[0-9a-f]{6,32}$")
EVENT_ID: Final = re.compile(r"^[A-Za-z0-9_@.-]{1,1024}$")
Json = dict[str, Any]


class ApiError(Exception):
    """Messages carry the call and the HTTP status, never content."""


class AccessExpired(ApiError):
    """401: the access token lapsed; refresh and retry once."""


@dataclass(frozen=True)
class Mail:
    id: str
    sender: str  # the raw From header (untrusted)
    subject: str  # untrusted
    received_at: int  # Gmail's internalDate, epoch ms
    unread: bool


@dataclass(frozen=True)
class Body:
    data: bytes
    media_type: str  # text/plain or text/html


@dataclass(frozen=True)
class Event:
    id: str
    title: str  # untrusted
    start: int
    end: int
    all_day: bool
    location: str  # untrusted
    description: str  # untrusted


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _request_json(url: str, token: str, *, data: bytes | None = None) -> Json:
    """One GET or POST. Blocking: call it in a thread. ``data`` set ⇒ POST with a JSON body."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in API_HOSTS or parts.port is not None:
        raise ApiError("refusing a URL outside the allowlist")
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "atlas-google",
    }
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = urllib.request.Request(  # noqa: S310 (scheme and host checked above)
        url, data=data, headers=headers, method="POST" if data is not None else "GET"
    )
    opener = urllib.request.build_opener(_NoRedirect)  # HTTPS_PROXY (atlas-egress on the Pi) is honoured
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_S) as resp:
            raw = resp.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            raise AccessExpired("access token expired") from None
        raise ApiError(f"{parts.path.rsplit('/', 1)[-1] or 'call'}: HTTP {exc.code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ApiError(f"Google isn't reachable ({type(exc).__name__})") from None
    if len(raw) > MAX_RESPONSE:
        raise ApiError("answer too large")
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        raise ApiError("answer isn't JSON") from None
    if not isinstance(doc, dict):
        raise ApiError("answer isn't a JSON object")
    return doc


def get_json(url: str, token: str) -> Json:
    """One GET. Blocking: call it in a thread."""
    return _request_json(url, token)


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    return value[:limit] if isinstance(value, str) else ""


def fit(text: str, max_bytes: int) -> str:
    """At most ``max_bytes`` of UTF-8, cut on a character boundary; lone surrogates replaced (review B1)."""
    return text.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


# --- Gmail ---------------------------------------------------------------------------------------------------


def mailbox_address(token: str) -> str:
    """``GET users/me/profile``: the account's address, for account pinning only (hashed at once, never kept or
    logged). Allowed by ``gmail.readonly`` and by ``gmail.send``."""
    doc = get_json(f"{GMAIL}/profile", token)
    address = doc.get("emailAddress")
    if not isinstance(address, str) or "@" not in address or not 3 <= len(address) <= 320:
        raise ApiError("profile has no address")
    return address


def rfc822_for_send(payload: dict[str, Any]) -> bytes:
    """Build a text/plain message from an approved ``email.send`` payload. No secrets; callers must already have
    validated the payload."""
    msg = EmailMessage()
    msg["To"] = ", ".join(str(a) for a in payload["to"])
    cc = payload.get("cc") or []
    if cc:
        msg["Cc"] = ", ".join(str(a) for a in cc)
    msg["Subject"] = str(payload.get("subject") or "")
    if "in_reply_to" in payload:
        # Resource id, not a Message-ID header — recorded for humans; Gmail threading needs the real Message-ID.
        msg["X-Atlas-In-Reply-To"] = str(payload["in_reply_to"])
    msg.set_content(str(payload["body"]))
    return msg.as_bytes()


def send_message(token: str, payload: dict[str, Any]) -> str:
    """``POST users/me/messages/send``. Returns the new Gmail message id. Needs the ``gmail.send`` grant."""
    raw = base64.urlsafe_b64encode(rfc822_for_send(payload)).decode("ascii").rstrip("=")
    body = json.dumps({"raw": raw}, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_RESPONSE:
        raise ApiError("send: payload too large")
    doc = _request_json(f"{GMAIL}/messages/send", token, data=body)
    mid = doc.get("id")
    if not isinstance(mid, str) or not GMAIL_ID.fullmatch(mid):
        raise ApiError("send: no message id")
    return mid


def unread_count(token: str) -> int:
    doc = get_json(f"{GMAIL}/labels/INBOX", token)
    n = doc.get("messagesUnread")
    return n if isinstance(n, int) and not isinstance(n, bool) and n >= 0 else 0


def mail_ids(token: str, q: str = MAIL_QUERY) -> list[str]:
    query = urllib.parse.urlencode({"q": q, "maxResults": MAIL_MAX})
    doc = get_json(f"{GMAIL}/messages?{query}", token)
    out = []
    for m in doc.get("messages") or []:
        mid = m.get("id") if isinstance(m, dict) else None
        if isinstance(mid, str) and GMAIL_ID.fullmatch(mid):
            out.append(mid)
    return out[:MAIL_MAX]


def mail_meta(token: str, mid: str) -> Mail:
    if not GMAIL_ID.fullmatch(mid):
        raise ApiError("bad message id")
    query = "format=metadata&metadataHeaders=From&metadataHeaders=Subject"
    doc = get_json(f"{GMAIL}/messages/{mid}?{query}", token)
    headers = {
        str(h.get("name", "")).lower(): h.get("value")
        for h in (doc.get("payload") or {}).get("headers") or []
        if isinstance(h, dict)
    }
    try:
        received = int(doc.get("internalDate", 0))
    except (TypeError, ValueError):
        received = 0
    labels = doc.get("labelIds")
    labels = labels if isinstance(labels, list) else []
    return Mail(mid, _text(headers.get("from")), _text(headers.get("subject")), max(received, 0), "UNREAD" in labels)


def mail_body(token: str, mid: str) -> Body:
    """The message text for the reader: text/plain if there is one, else text/html; at most ``MAX_BODY`` bytes."""
    if not GMAIL_ID.fullmatch(mid):
        raise ApiError("bad message id")
    doc = get_json(f"{GMAIL}/messages/{mid}?format=full", token)
    found: dict[str, bytes] = {}
    stack = [doc.get("payload") or {}]
    seen = 0
    while stack and seen < 200:  # bounded walk of the MIME tree
        part = stack.pop()
        seen += 1
        if not isinstance(part, dict):
            continue
        mime = str(part.get("mimeType", "")).lower()
        data = (part.get("body") or {}).get("data")
        if mime in ("text/plain", "text/html") and mime not in found and isinstance(data, str):
            try:
                raw = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))
            except ValueError:
                continue
            charset = "utf-8"
            for h in part.get("headers") or []:
                if isinstance(h, dict) and str(h.get("name", "")).lower() == "content-type":
                    m = re.search(r"charset=\"?([A-Za-z0-9_.:-]{1,40})", str(h.get("value", "")))
                    charset = m.group(1) if m else charset
            try:
                text = raw.decode(charset, errors="replace")
            except (LookupError, UnicodeError):  # unknown or hostile charsets (review B1): plain UTF-8 instead
                text = raw.decode("utf-8", errors="replace")
            found[mime] = fit(text, MAX_BODY).encode("utf-8")
        stack.extend(p for p in reversed(part.get("parts") or []) if isinstance(p, dict))
    for mime in ("text/plain", "text/html"):
        if mime in found:
            return Body(found[mime], mime)
    return Body(b"", "text/plain")


def sender_parts(header: str) -> tuple[str, str]:
    """(display name or address, domain) from a raw From header, for the panel. Untrusted either way."""
    pairs = getaddresses([header])
    name, address = pairs[0] if pairs else ("", "")
    domain = address.rsplit("@", 1)[-1].lower() if "@" in address else ""
    if not re.fullmatch(r"[a-z0-9.-]{1,253}", domain):
        domain = ""
    return _text(name.strip() or address or header), domain


# --- Calendar ------------------------------------------------------------------------------------------------


def _when(value: Any, zone: dt.tzinfo) -> tuple[int, bool] | None:
    if not isinstance(value, dict):
        return None
    if isinstance(value.get("dateTime"), str):
        try:
            moment = dt.datetime.fromisoformat(value["dateTime"])
        except ValueError:
            return None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=zone)
        return int(moment.timestamp() * 1000), False
    if isinstance(value.get("date"), str):
        try:
            day = dt.date.fromisoformat(value["date"])
        except ValueError:
            return None
        return int(dt.datetime.combine(day, dt.time(), zone).timestamp() * 1000), True
    return None


def events(token: str, now_ms: int) -> list[Event]:
    start = dt.datetime.fromtimestamp(now_ms / 1000, dt.UTC) - dt.timedelta(hours=12)
    end = start + dt.timedelta(days=CALENDAR_DAYS, hours=12)
    query = urllib.parse.urlencode(
        {
            "timeMin": start.isoformat().replace("+00:00", "Z"),
            "timeMax": end.isoformat().replace("+00:00", "Z"),
            "singleEvents": "true",
            "orderBy": "startTime",
            "maxResults": EVENTS_MAX,
        }
    )
    doc = get_json(f"{CALENDAR}?{query}", token)
    try:
        zone: dt.tzinfo = ZoneInfo(str(doc.get("timeZone") or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        zone = dt.UTC
    out = []
    for e in doc.get("items") or []:
        if not isinstance(e, dict) or e.get("status") == "cancelled":
            continue
        eid, s, f = e.get("id"), _when(e.get("start"), zone), _when(e.get("end"), zone)
        if not isinstance(eid, str) or not EVENT_ID.fullmatch(eid) or s is None or f is None:
            continue
        if not 0 <= s[0] < 10**14 or not 0 <= f[0] < 10**14:  # an invite "from 1960" (review B1)
            continue
        out.append(
            Event(eid, _text(e.get("summary")) or "(no title)", s[0], max(f[0], s[0]), s[1], _text(e.get("location")),
                  _text(e.get("description"), MAX_BODY))
        )  # fmt: skip
    return out[:EVENTS_MAX]
