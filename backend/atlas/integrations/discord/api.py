"""Discord REST API v10, with bot tokens from the Keychain.

* Read path (atlas-discord): HTTPS GET only. The **reader** bot must not have Send Messages.
* Write path (poster / pending notifier): HTTPS POST ``channels/{id}/messages`` with the **poster** bot token
  only (contracts/services.md: separate apps). Content is capped; redirects refused.
* Everything that comes back on read is **untrusted**. IDs are Discord snowflakes (digits only).
* Nothing is logged except counts, sizes and HTTP statuses — never tokens or message bodies.
"""

from __future__ import annotations

import contextlib
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Final

API: Final = "https://discord.com/api/v10"
API_HOSTS: Final = frozenset({"discord.com"})
HTTP_TIMEOUT_S: Final = 20.0
MAX_RESPONSE: Final = 2 * 1024 * 1024
MAX_BODY: Final = 64 * 1024  # what reaches the reader, per message
MAX_TEXT: Final = 500  # events.v1 UntrustedText
MAX_POST_CONTENT: Final = 2000  # Discord's limit, the same as policy.payloads.MAX_DISCORD_CONTENT
MESSAGES_MAX: Final = 50
#: Message types with text worth reading: DEFAULT and REPLY (what people write), CHAT_INPUT_COMMAND and
#: CONTEXT_MENU_COMMAND (another bot's answer to a slash or right-click command). Everything else is a Discord
#: system notice (member joined, pin, boost, thread created, ...) with no text of its own, so it is dropped.
#: A missing type counts as DEFAULT.
USER_MESSAGE_TYPES: Final = frozenset({0, 19, 20, 23})
MAX_EMBEDS: Final = 10  # Discord's own limits per message
MAX_EMBED_FIELDS: Final = 25
SNOWFLAKE: Final = re.compile(r"^[0-9]{5,20}$")  # Discord snowflakes; tests may use short fake IDs
Json = dict[str, Any]


class ApiError(Exception):
    """Messages carry the call and the HTTP status, never content or the token."""


class AccessExpired(ApiError):
    """401: the bot token was reset or is wrong; run setup again."""


class Forbidden(ApiError):
    """403: the bot lacks permission for this channel (e.g. Send Messages denied)."""


@dataclass(frozen=True)
class Channel:
    id: str
    label: str  # "#name" or a configured label; untrusted if from Discord


@dataclass(frozen=True)
class ChannelMessage:
    id: str
    channel_id: str
    author: str  # display name or username; untrusted
    content: str  # untrusted
    at: int  # epoch ms from Discord's ISO timestamp


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _open(opener: urllib.request.OpenerDirector, request: urllib.request.Request) -> bytes:
    with opener.open(request, timeout=HTTP_TIMEOUT_S) as resp:
        return bytes(resp.read(MAX_RESPONSE + 1))


def _request(url: str, token: str, *, data: bytes | None = None) -> Json | list[Any]:
    """One GET or POST. Blocking: call it in a thread. ``data`` set ⇒ POST JSON body."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in API_HOSTS or parts.port is not None:
        raise ApiError("refusing a URL outside the allowlist")
    headers = {
        "Authorization": f"Bot {token}",
        "Accept": "application/json",
        "User-Agent": "DiscordBot (https://example.com, 1.0)",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(  # noqa: S310 (scheme and host checked above)
        url, data=data, headers=headers, method="POST" if data is not None else "GET"
    )
    opener = urllib.request.build_opener(_NoRedirect)  # HTTPS_PROXY (atlas-egress on the Pi) is honoured
    try:
        raw = _open(opener, request)
    except urllib.error.HTTPError as exc:
        code = exc.code
        retry_after = exc.headers.get("Retry-After") if exc.headers else None
        exc.close()
        if code == 429:
            # DR-N7: honour Retry-After once.
            delay = 1.0
            if isinstance(retry_after, str):
                with contextlib.suppress(ValueError):
                    delay = min(max(float(retry_after), 0.1), 30.0)
            time.sleep(delay)
            try:
                raw = _open(opener, request)
            except urllib.error.HTTPError as retry_exc:
                retry_exc.close()
                raise ApiError(f"{parts.path.rsplit('/', 1)[-1] or 'call'}: HTTP {retry_exc.code}") from None
            except (OSError, ValueError, http.client.HTTPException) as retry_exc:
                raise ApiError(f"Discord isn't reachable ({type(retry_exc).__name__})") from None
        elif code == 401:
            raise AccessExpired("bot token rejected") from None
        elif code == 403:
            raise Forbidden(f"{parts.path.rsplit('/', 1)[-1] or 'call'}: HTTP 403") from None
        else:
            raise ApiError(f"{parts.path.rsplit('/', 1)[-1] or 'call'}: HTTP {code}") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise ApiError(f"Discord isn't reachable ({type(exc).__name__})") from None
    if len(raw) > MAX_RESPONSE:
        raise ApiError("answer too large")
    if not raw:
        return {}
    try:
        doc = json.loads(raw)
    except ValueError:
        raise ApiError("answer isn't JSON") from None
    if not isinstance(doc, (dict, list)):
        raise ApiError("answer isn't a JSON object or array")
    return doc


def get_json(url: str, token: str) -> Json | list[Any]:
    """One GET. Blocking: call it in a thread."""
    return _request(url, token)


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    return value[:limit] if isinstance(value, str) else ""


def fit(text: str, max_bytes: int) -> str:
    """At most ``max_bytes`` of UTF-8, cut on a character boundary; lone surrogates replaced."""
    return text.encode("utf-8", errors="replace")[:max_bytes].decode("utf-8", errors="ignore")


def _ms(iso: Any) -> int | None:
    if not isinstance(iso, str) or not iso:
        return None
    try:
        # Discord: "2024-01-15T12:00:00.000000+00:00" or "...Z"
        from datetime import datetime

        moment = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    ms = int(moment.timestamp() * 1000)
    return ms if 0 <= ms < 10**14 else None


def embed_text(embeds: Any) -> str:
    """The readable text of a message's embeds (the cards webhooks and bots post, often with no message text):
    author name, title, description, fields, footer. Untrusted, exactly like the message text. Links, images and
    colours are left out. Each piece is cut to Discord's own limit; the caller bounds the total."""
    if not isinstance(embeds, list):
        return ""
    cards: list[str] = []
    for embed in embeds[:MAX_EMBEDS]:
        if not isinstance(embed, dict):
            continue
        author, footer, fields = embed.get("author"), embed.get("footer"), embed.get("fields")
        lines = [
            _text(author.get("name"), 256) if isinstance(author, dict) else "",
            _text(embed.get("title"), 256),
            _text(embed.get("description"), 4096),
        ]
        for field in fields[:MAX_EMBED_FIELDS] if isinstance(fields, list) else []:
            if isinstance(field, dict):
                name, value = _text(field.get("name"), 256), _text(field.get("value"), 1024)
                lines.append(f"{name}: {value}" if name and value else name or value)
        lines.append(_text(footer.get("text"), 2048) if isinstance(footer, dict) else "")
        card = "\n".join(line for line in lines if line)
        if card:
            cards.append(card)
    return "\n\n".join(cards)


def list_dm_channels(token: str) -> list[str]:
    """``GET /users/@me/channels``: DM channel ids only. Reader bot."""
    doc = get_json(f"{API}/users/@me/channels", token)
    if not isinstance(doc, list):
        raise ApiError("dm channels aren't a list")
    out: list[str] = []
    for raw in doc:
        if (
            isinstance(raw, dict)
            and raw.get("type") == 1
            and isinstance(raw.get("id"), str)
            and SNOWFLAKE.fullmatch(raw["id"])
        ):
            out.append(raw["id"])
    return out[:20]


def verify_token(token: str) -> str:
    """``GET /users/@me``; returns the application/bot username (for status only, never logged as content)."""
    doc = get_json(f"{API}/users/@me", token)
    if not isinstance(doc, dict):
        raise ApiError("whoami isn't an object")
    name = doc.get("username")
    if not isinstance(name, str) or not name:
        raise ApiError("whoami has no username")
    return name[:40]


def create_message(token: str, channel_id: str, content: str) -> str:
    """``POST /channels/{id}/messages``. Returns the new message id. Poster bot only."""
    if not SNOWFLAKE.fullmatch(channel_id):
        raise ApiError("bad channel id")
    # Sent exactly as given: an approved post must be the text the owner approved (its hash), never a cut or
    # trimmed copy, so too long is refused, not shortened (review N1).
    text = content
    if not text.strip():
        raise ApiError("empty message")
    if len(text) > MAX_POST_CONTENT:
        raise ApiError("message too long")
    # No mentions ever resolve: approved text or a notice must not ping @everyone, @here, roles or users.
    body = json.dumps({"content": text, "allowed_mentions": {"parse": []}}, separators=(",", ":")).encode("utf-8")
    doc = _request(f"{API}/channels/{channel_id}/messages", token, data=body)
    if not isinstance(doc, dict):
        raise ApiError("create message isn't an object")
    mid = doc.get("id")
    if not isinstance(mid, str) or not SNOWFLAKE.fullmatch(mid):
        raise ApiError("create message: no id")
    return mid


def open_dm(token: str, user_id: str) -> str:
    """``POST /users/@me/channels`` for one owner DM. Returns the DM channel id. Poster bot only."""
    if not SNOWFLAKE.fullmatch(user_id):
        raise ApiError("bad user id")
    body = json.dumps({"recipient_id": user_id}, separators=(",", ":")).encode("utf-8")
    doc = _request(f"{API}/users/@me/channels", token, data=body)
    if not isinstance(doc, dict):
        raise ApiError("open dm isn't an object")
    cid = doc.get("id")
    if not isinstance(cid, str) or not SNOWFLAKE.fullmatch(cid):
        raise ApiError("open dm: no id")
    return cid


def dm_messages(
    token: str, channel_id: str, *, limit: int = MESSAGES_MAX
) -> list[tuple[ChannelMessage, str, str | None]]:
    """Recent DM messages: ``(message, author_id, guild_id)``. Guild id is set only if Discord sent one."""
    if not SNOWFLAKE.fullmatch(channel_id):
        raise ApiError("bad channel id")
    n = max(1, min(limit, MESSAGES_MAX))
    query = urllib.parse.urlencode({"limit": n})
    doc = get_json(f"{API}/channels/{channel_id}/messages?{query}", token)
    if not isinstance(doc, list):
        raise ApiError("messages aren't a list")
    out: list[tuple[ChannelMessage, str, str | None]] = []
    for raw in doc:
        if not isinstance(raw, dict):
            continue
        mid, author = raw.get("id"), raw.get("author")
        if not isinstance(mid, str) or not SNOWFLAKE.fullmatch(mid):
            continue
        author_id = ""
        if isinstance(author, dict) and isinstance(author.get("id"), str):
            author_id = author["id"]
        at = _ms(raw.get("timestamp"))
        if at is None or not SNOWFLAKE.fullmatch(author_id):
            continue
        guild = raw.get("guild_id")
        guild_id = guild if isinstance(guild, str) else None
        text = fit(_text(raw.get("content"), MAX_BODY), MAX_BODY)
        out.append((ChannelMessage(mid, channel_id, "", text, at), author_id, guild_id))
    return out[:MESSAGES_MAX]


def channel_messages(token: str, channel_id: str, *, limit: int = MESSAGES_MAX) -> list[ChannelMessage]:
    """Recent messages in one allowlisted channel. Newest first (Discord's order)."""
    if not SNOWFLAKE.fullmatch(channel_id):
        raise ApiError("bad channel id")
    n = max(1, min(limit, MESSAGES_MAX))
    query = urllib.parse.urlencode({"limit": n})
    doc = get_json(f"{API}/channels/{channel_id}/messages?{query}", token)
    if not isinstance(doc, list):
        raise ApiError("messages aren't a list")
    out: list[ChannelMessage] = []
    for raw in doc:
        if not isinstance(raw, dict):
            continue
        kind = raw.get("type", 0)
        if isinstance(kind, bool) or kind not in USER_MESSAGE_TYPES:
            continue
        mid, author = raw.get("id"), raw.get("author")
        if not isinstance(mid, str) or not SNOWFLAKE.fullmatch(mid):
            continue
        at = _ms(raw.get("timestamp"))
        if at is None:
            continue
        display = ""
        if isinstance(author, dict):
            display = _text(author.get("global_name")) or _text(author.get("username"))
            display = fit(display, MAX_TEXT)  # lone surrogates replaced, so hashing it can't raise (review N1)
        text, cards = _text(raw.get("content"), MAX_BODY), embed_text(raw.get("embeds"))
        content = fit("\n\n".join(part for part in (text, cards) if part), MAX_BODY)
        out.append(ChannelMessage(mid, channel_id, display or "(unknown)", content, at))
    return out[:MESSAGES_MAX]
