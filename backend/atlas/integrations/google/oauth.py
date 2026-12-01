"""OAuth for Google grants: installed-app flow with a loopback redirect and PKCE (RFC 8252, RFC 7636).

* **Read grant** (atlas-google): ``gmail.readonly`` + ``calendar.readonly``, nothing else (PLAN §2.10).
* **Send grant** (atlas-executor only, Phase 6 E4): ``gmail.send`` alone — never ``gmail.compose`` (that can also
  create mailbox drafts and collapses E3/E4).
* A grant that comes back with any other scope than the one asked for is revoked at once and refused.
* The Google Cloud project stays in **Testing**: Google expires the refresh token 7 days after consent [S28]. That
  is the point (a copied token dies within a week); ``expires_at`` is tracked so the panels can say *expiring*.
* The redirect goes to ``http://127.0.0.1:<random port>/`` on this machine only; ``state`` is checked and the code
  is bound to the PKCE verifier. Tokens and codes are never logged or printed.
* HTTPS only to the hosts in contracts/services.md §3 (``oauth2.googleapis.com``); redirects are refused. The
  consent page itself is opened in the user's browser.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import http.client
import http.server
import json
import re
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Final

AUTH_URL: Final = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL: Final = "https://oauth2.googleapis.com/token"  # noqa: S105 (a URL, not a secret)
REVOKE_URL: Final = "https://oauth2.googleapis.com/revoke"
SCOPES: Final = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
)
SEND_SCOPES: Final = ("https://www.googleapis.com/auth/gmail.send",)
_KNOWN_SCOPE_SETS: Final = frozenset({frozenset(SCOPES), frozenset(SEND_SCOPES)})
GRANT_TTL_MS: Final = 7 * 24 * 3600 * 1000  # Testing status (Google: refresh tokens expire after 7 days)
EXPIRING_MS: Final = 24 * 3600 * 1000  # events.v1 AuthStatus: "expiring" from 24 h before expiry
HTTP_TIMEOUT_S: Final = 20.0
MAX_RESPONSE: Final = 64 * 1024
TOKEN_HOSTS: Final = frozenset({"oauth2.googleapis.com"})
Json = dict[str, Any]


class OAuthError(Exception):
    """Messages name the step and Google's error code, never a token or code."""


class GrantExpired(OAuthError):
    """The refresh token was revoked or expired (``invalid_grant``): run ``authorize`` again."""


@dataclass(frozen=True)
class Client:
    client_id: str
    client_secret: str = field(repr=False)  # review S4: never in a repr, a log line or a traceback

    @classmethod
    def from_download(cls, doc: Any) -> Client:
        """The JSON Google Cloud lets you download for a **Desktop app** client."""
        inner = doc.get("installed") if isinstance(doc, dict) else None
        if not isinstance(inner, dict):
            raise OAuthError("not a Desktop-app client file (create the client with type 'Desktop app')")
        cid, secret = inner.get("client_id"), inner.get("client_secret")
        if not isinstance(cid, str) or not cid.endswith(".apps.googleusercontent.com") or len(cid) > 200:
            raise OAuthError("the client file has no usable client_id")
        if not isinstance(secret, str) or not 8 <= len(secret) <= 200:
            raise OAuthError("the client file has no usable client_secret")
        return cls(cid, secret)

    def to_json(self) -> Json:
        return {"client_id": self.client_id, "client_secret": self.client_secret}

    @classmethod
    def from_json(cls, d: Json) -> Client:
        return cls.from_download({"installed": d})


@dataclass(frozen=True)
class Grant:
    refresh_token: str = field(repr=False)
    consented_at: int = 0  # epoch ms
    account: str | None = None  # SHA-256 hex of the mailbox address (account pinning); None: not recorded yet
    scopes: tuple[str, ...] = SCOPES  # read by default (older Keychain items omit ``scopes``)

    @property
    def expires_at(self) -> int:
        return self.consented_at + GRANT_TTL_MS

    def to_json(self) -> Json:
        doc: Json = {
            "refresh_token": self.refresh_token,
            "consented_at": self.consented_at,
            "scopes": list(self.scopes),
        }
        if self.account is not None:
            doc["account_sha256"] = self.account
        return doc

    @classmethod
    def from_json(cls, d: Json) -> Grant:
        token, at, account = d.get("refresh_token"), d.get("consented_at"), d.get("account_sha256")
        if not isinstance(token, str) or not token or not isinstance(at, int) or isinstance(at, bool):
            raise OAuthError("the stored grant is unreadable; run authorize again")
        if account is not None and (not isinstance(account, str) or not _SHA256_HEX.fullmatch(account)):
            raise OAuthError("the stored grant is unreadable; run authorize again")
        raw_scopes = d.get("scopes", list(SCOPES))
        if not isinstance(raw_scopes, list) or not all(isinstance(s, str) for s in raw_scopes):
            raise OAuthError("the stored grant is unreadable; run authorize again")
        scopes = tuple(raw_scopes)
        if frozenset(scopes) not in _KNOWN_SCOPE_SETS:
            raise OAuthError("the stored grant's scopes are not a known ATLAS grant; run authorize again")
        return cls(token, at, account, scopes)


_SHA256_HEX: Final = re.compile(r"^[0-9a-f]{64}$")


def account_hash(address: str) -> str:
    """Account pinning (proposal 2026-11-30-google-reauth §4): the mailbox address is never kept, only this."""
    return hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()


def auth_status(grant: Grant | None, now_ms: int, *, revoked: bool = False) -> Json:
    """events.v1 ``AuthStatus``."""
    if grant is None:
        return {"status": "missing"}
    if revoked or now_ms >= grant.expires_at:
        return {"status": "expired", "expires_at": grant.expires_at}
    status = "expiring" if grant.expires_at - now_ms <= EXPIRING_MS else "ok"
    return {"status": status, "expires_at": grant.expires_at}


# --- HTTP ----------------------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _post(url: str, form: dict[str, str]) -> Json:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in TOKEN_HOSTS or parts.port is not None:
        raise OAuthError("refusing a URL outside the allowlist")
    body = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(  # noqa: S310 (scheme and host checked above)
        url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded", "User-Agent": "atlas-google"}
    )
    opener = urllib.request.build_opener(_NoRedirect)  # HTTPS_PROXY (atlas-egress on the Pi) is honoured
    try:
        with opener.open(request, timeout=HTTP_TIMEOUT_S) as resp:
            raw = resp.read(MAX_RESPONSE + 1)
    except urllib.error.HTTPError as exc:  # Google's error body names the reason (invalid_grant, ...)
        raw = exc.read(MAX_RESPONSE + 1)
        try:
            code = str(json.loads(raw).get("error", f"HTTP {exc.code}"))[:60]
        except ValueError:
            code = f"HTTP {exc.code}"
        if code == "invalid_grant":
            raise GrantExpired("Google refused the grant (invalid_grant): run authorize again") from None
        raise OAuthError(f"Google refused the request ({code})") from None
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise OAuthError(f"Google isn't reachable ({type(exc).__name__})") from None
    if len(raw) > MAX_RESPONSE:
        raise OAuthError("Google's answer is too large")
    try:
        doc = json.loads(raw) if raw else {}
    except ValueError:
        raise OAuthError("Google's answer isn't JSON") from None
    if not isinstance(doc, dict):
        raise OAuthError("Google's answer isn't a JSON object")
    return doc


def _check_scopes(granted: Any, expected: tuple[str, ...]) -> None:
    got = set(granted.split()) if isinstance(granted, str) else set()
    want = set(expected)
    if got != want:
        extra = sorted(got - want)
        missing = sorted(want - got)
        raise OAuthError(
            "the grant's scopes are wrong"
            + (f"; extra: {', '.join(s.rsplit('/', 1)[-1] for s in extra)}" if extra else "")
            + (f"; missing: {', '.join(s.rsplit('/', 1)[-1] for s in missing)}" if missing else "")
        )


def exchange(
    client: Client,
    code: str,
    verifier: str,
    redirect_uri: str,
    now_ms: int,
    *,
    scopes: tuple[str, ...] = SCOPES,
) -> Grant:
    if frozenset(scopes) not in _KNOWN_SCOPE_SETS:
        raise OAuthError("refusing to exchange for an unknown scope set")
    doc = _post(
        TOKEN_URL,
        {
            "grant_type": "authorization_code",
            "code": code,
            "code_verifier": verifier,
            "redirect_uri": redirect_uri,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        },
    )
    refresh_token = doc.get("refresh_token")
    try:
        _check_scopes(doc.get("scope"), scopes)
    except OAuthError as wrong:
        failed = False
        for token in (doc.get("access_token"), refresh_token):
            if isinstance(token, str):
                try:
                    revoke(token)  # a grant broader (or narrower) than asked for is never kept
                except OAuthError:
                    failed = True  # review S3: try the other one too, and say so
        if failed:
            raise OAuthError(f"{wrong}; revoking failed: remove ATLAS at myaccount.google.com/permissions") from None
        raise
    if not isinstance(refresh_token, str) or not refresh_token:
        raise OAuthError(
            "Google returned no refresh token (remove ATLAS at myaccount.google.com/permissions and retry)"
        )
    return Grant(refresh_token, now_ms, scopes=scopes)


def refresh(client: Client, grant: Grant, now_ms: int) -> tuple[str, int]:
    """(access token, its expiry in epoch ms). ``GrantExpired`` when the weekly re-consent is due."""
    doc = _post(
        TOKEN_URL,
        {
            "grant_type": "refresh_token",
            "refresh_token": grant.refresh_token,
            "client_id": client.client_id,
            "client_secret": client.client_secret,
        },
    )
    token, ttl = doc.get("access_token"), doc.get("expires_in")
    if not isinstance(token, str) or not token or not isinstance(ttl, int) or not 60 <= ttl <= 86400:
        raise OAuthError("Google's token answer is malformed")
    if "scope" in doc:
        try:
            _check_scopes(doc["scope"], grant.scopes)
        except OAuthError as exc:  # the grant changed under us: treat it as gone, never use it
            raise GrantExpired(f"{exc}: run authorize again") from None
    return token, now_ms + (ttl - 60) * 1000


def revoke(token: str) -> None:
    with contextlib.suppress(GrantExpired):  # already dead
        _post(REVOKE_URL, {"token": token})


# --- the browser step ---------------------------------------------------------------------------------------


def pkce() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def consent_url(
    client: Client,
    redirect_uri: str,
    state: str,
    challenge: str,
    *,
    scopes: tuple[str, ...] = SCOPES,
) -> str:
    if frozenset(scopes) not in _KNOWN_SCOPE_SETS:
        raise OAuthError("refusing to request an unknown scope set")
    return (
        AUTH_URL
        + "?"
        + urllib.parse.urlencode(
            {
                "client_id": client.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": " ".join(scopes),
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",  # always a refresh token, and the user sees the scopes every week
                "include_granted_scopes": "false",
            }
        )
    )


DONE_PAGE: Final = (
    b"<!doctype html><meta charset=utf-8><title>ATLAS</title>"
    b"<p style='font:16px system-ui;margin:3em'>ATLAS has the read-only grant. You can close this tab.</p>"
)
FAIL_PAGE: Final = (
    b"<!doctype html><meta charset=utf-8><title>ATLAS</title>"
    b"<p style='font:16px system-ui;margin:3em'>Authorization didn't complete. Go back to the terminal.</p>"
)


REAUTH_DONE_PAGE: Final = (
    b"<!doctype html><meta charset=utf-8><title>ATLAS</title>"
    b"<p style='font:16px system-ui;margin:3em'>Google is reconnected. You can close this tab and go back to ATLAS.</p>"
)
REAUTH_FAIL_PAGE: Final = (
    b"<!doctype html><meta charset=utf-8><title>ATLAS</title>"
    b"<p style='font:16px system-ui;margin:3em'>That didn't complete. Go back to ATLAS and start the reconnect again.</p>"
)


class LoopbackReceiver:
    """A one-shot HTTP listener on 127.0.0.1 for Google's redirect."""

    def __init__(self, state: str, *, done_page: bytes = DONE_PAGE, fail_page: bytes = FAIL_PAGE) -> None:
        self.state = state
        self.code: str | None = None
        self.error: str | None = None
        receiver = self

        class Handler(http.server.BaseHTTPRequestHandler):
            timeout = 10  # review S2: an idle connection can't hold the listener past the deadline

            def do_GET(self) -> None:
                parts = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(parts.query)
                if parts.path != "/" or "state" not in query:  # favicon, a scan: answered, ignored
                    self.send_error(404)
                    return
                got_state = query["state"][0]
                if not secrets.compare_digest(got_state.encode(), receiver.state.encode()):
                    receiver.error = "state mismatch (a stale or foreign redirect)"
                elif "error" in query:
                    receiver.error = f"Google says {(query['error'][0])[:40]}"
                elif query.get("code"):
                    receiver.code = query["code"][0]
                else:
                    receiver.error = "no code in the redirect"
                page = done_page if receiver.code else fail_page
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Referrer-Policy", "no-referrer")
                self.end_headers()
                self.wfile.write(page)

            def log_message(self, format: str, *args: Any) -> None:  # never log the query: it carries the code
                return

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.server.timeout = 1.0

    @property
    def redirect_uri(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/"

    def stop(self) -> None:
        """Ends ``wait`` within a second (the flow finished another way, was cancelled or replaced)."""
        if self.code is None and self.error is None:
            self.error = "stopped"

    def wait(self, timeout_s: float = 300.0) -> str:
        deadline = time.monotonic() + timeout_s
        try:
            while self.code is None and self.error is None and time.monotonic() < deadline:
                self.server.handle_request()
        finally:
            self.server.server_close()
        if self.code is None:
            raise OAuthError(self.error or "no answer from the browser within 5 minutes")
        return self.code
