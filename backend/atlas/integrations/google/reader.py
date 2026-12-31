"""atlas-google's loop: mail every 2 minutes, calendar every 5, into the Email and Calendar panels and the core index.

* Read-only. Bodies, subjects and events live in memory only (here and in atlas-core's index), never on disk (§2.7).
* Panels: events.v1 ``EmailData`` / ``CalendarData`` (``secret``; atlas-ui redacts per device). Items: what
  ``atlas.core.control.check_item`` accepts, delivered only when new or changed.
* The grant is re-read from the store at every mail check, so running ``authorize`` again (the weekly re-consent)
  is picked up within 2 minutes, without a restart.
* Nothing a sender controls can stop the loop (google-read review B1): every poll catches everything, an item the
  core refuses is skipped (and logged by class), and an item counts as delivered only once the core took it.
* Weekly re-authorization (§2.10): ``GOOGLE_REAUTH_DUE`` is raised once when the grant enters its last 24 h and
  once when it has expired (per grant); a reconnect from the HUD (``atlas.integrations.google.reauth``) calls
  ``granted``, which republishes both panels at once.
* Logs carry counts, sizes and error classes only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import hashlib
import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.integrations.google import api, oauth
from atlas.integrations.google.api import fit
from atlas.integrations.google.keychain import CLIENT_ITEM, GRANT_ITEM, SecretStore, StoreError
from atlas.service_runtime import log_crash

log = logging.getLogger("atlas.google")
Json = dict[str, Any]
PublishPanel = Callable[[Json], Awaitable[None]]
PublishItems = Callable[[list[Json]], Awaitable[None]]
PublishAlert = Callable[[Json], Awaitable[None]]
Pending = tuple[str, str, Json]  # (key, fingerprint, item)

MAIL_EVERY_S: Final = 120.0
CALENDAR_EVERY_S: Final = 300.0
PANEL_MAIL: Final = 25  # events.v1 EmailData.items maxItems
PANEL_EVENTS: Final = 20  # events.v1 CalendarData.events maxItems
# Every call opens its own connection, and atlas-egress allows a caller 30 at once, then 2 a second (egress/proxy.py
# ``Limits``). A first sync needs over 100, so it is paced below that; a refused call would discard the whole sync.
CALL_BURST: Final = 20
CALLS_PER_S: Final = 1.5
BATCH: Final = 60  # core.sock items.publish
MAX_ITEM_BODY: Final = 64 * 1024  # atlas.core.control.check_item
_PLAIN: Final = re.compile(r"^[A-Za-z0-9_-]{1,60}$")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def panel_event_id(eid: str) -> str:
    return "e-" + (eid if _PLAIN.fullmatch(eid) else hashlib.sha256(eid.encode()).hexdigest()[:40])


def _local(ms: int, all_day: bool) -> str:
    moment = dt.datetime.fromtimestamp(ms / 1000).astimezone()
    return moment.strftime("%a %Y-%m-%d") if all_day else moment.strftime("%a %Y-%m-%d %H:%M %Z")


class GoogleReader:
    def __init__(
        self,
        store: SecretStore,
        publish_panel: PublishPanel,
        publish_items: PublishItems,
        *,
        clock: Callable[[], int] = _now_ms,
        publish_alert: PublishAlert | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._store = store
        self._mail_lock = asyncio.Lock()
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_free = float("-inf")  # when the pace, with no burst left, allows the next call
        self._publish_panel = publish_panel
        self._publish_items = publish_items
        self._publish_alert = publish_alert
        self._alerted: set[tuple[int, str]] = set()  # (consented_at, status) already announced
        self._clock = clock
        self._client: oauth.Client | None = None
        self._grant: oauth.Grant | None = None
        self._revoked = False
        self._access: tuple[str, int] | None = None
        self._meta: dict[str, api.Mail] = {}
        self._delivered: dict[str, str] = {}  # item key -> fingerprint of what the index has
        self._mail_panel: Json | None = None
        self._cal_panel: Json | None = None
        self._failed_since: dict[str, int] = {}

    # --- the grant -------------------------------------------------------------------------------------------

    def _load(self) -> None:
        """(Re)read the client and grant: at start, and after a failure (a new ``authorize`` is picked up)."""
        try:
            client, grant = self._store.get(CLIENT_ITEM), self._store.get(GRANT_ITEM)
            self._client = oauth.Client.from_json(client) if client else None
            new = oauth.Grant.from_json(grant) if grant else None
        except (StoreError, oauth.OAuthError) as exc:
            log.warning("google: credentials unreadable: %s", type(exc).__name__)
            self._client, new = None, None
        if new != self._grant:
            self._revoked, self._access = False, None
        self._grant = new

    def auth(self) -> Json:
        return oauth.auth_status(self._grant if self._client else None, self._clock(), revoked=self._revoked)

    async def granted(self, grant: oauth.Grant) -> None:
        """A reconnect stored a new grant: use it now and republish both panels (not at the next check)."""
        self._load()
        await self.poll_mail()
        await self.poll_calendar()

    async def reauth_alert(self) -> None:
        """``GOOGLE_REAUTH_DUE`` once per grant when it enters its last 24 h, and once when it has expired."""
        if self._publish_alert is None or self._grant is None or self._client is None:
            return
        status = self.auth()["status"]
        key = (self._grant.consented_at, status)
        if status not in ("expiring", "expired") or key in self._alerted:
            return
        self._alerted.add(key)
        message = (
            "Google sign-in ends within 24 h: Reconnect in the Email panel."
            if status == "expiring"
            else "Google sign-in has ended: Reconnect in the Email panel."
        )
        alert = {
            "alert_id": f"google-reauth-{self._grant.consented_at}-{status}",
            "level": "warn",
            "code": "GOOGLE_REAUTH_DUE",
            "message": message,
        }
        try:
            await self._publish_alert(alert)
        except Exception as exc:
            self._alerted.discard(key)  # try again at the next check
            log.error("google: reconnect alert not published: %s", type(exc).__name__)

    async def _token(self) -> str | None:
        if self._client is None or self._grant is None or self._revoked:
            self._load()
        if self._client is None or self._grant is None or self._revoked:
            return None
        now = self._clock()
        if self._access is None or now >= self._access[1]:
            try:
                self._access = await asyncio.to_thread(oauth.refresh, self._client, self._grant, now)
            except oauth.GrantExpired:
                log.warning("google: the read grant expired or was revoked; run authorize")
                self._revoked, self._access = True, None
                return None
        return self._access[0]

    async def _pace(self) -> None:
        """Wait for this call's turn. The turn is taken before waiting, so polls that overlap share one pace."""
        now = self._monotonic()
        gap = 1.0 / CALLS_PER_S
        turn = max(self._next_free, now - (CALL_BURST - 1) * gap)
        self._next_free = turn + gap
        if turn > now:
            await self._sleep(turn - now)

    async def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        """One API call with the access token; one refresh and retry on 401."""
        for attempt in (0, 1):
            token = await self._token()
            if token is None:
                raise oauth.GrantExpired("no usable grant")
            await self._pace()
            try:
                return await asyncio.to_thread(fn, token, *args)
            except api.AccessExpired:
                self._access = None
                if attempt:
                    raise
        raise api.ApiError("unreachable")

    # --- mail ------------------------------------------------------------------------------------------------

    async def poll_mail(self) -> None:
        """One check at a time: a reconnect during a long first sync waits, then finds little left to fetch."""
        async with self._mail_lock:
            await self._poll_mail()

    async def _poll_mail(self) -> None:
        now = self._clock()
        self._load()  # a fresh `authorize` applies at the next check
        try:
            ids = await self._call(api.mail_ids)
            unread_ids = set(await self._call(api.mail_ids, api.UNREAD_QUERY))  # read state, without re-fetching
            unread = await self._call(api.unread_count)
            fresh = [m for m in ids if m not in self._meta]
            for mid in fresh:
                self._meta[mid] = await self._call(api.mail_meta, mid)
            for mid in list(self._meta):
                if mid not in ids:
                    del self._meta[mid]
                    self._delivered.pop("m:" + mid, None)
                elif self._meta[mid].unread != (mid in unread_ids):
                    self._meta[mid] = dataclasses.replace(self._meta[mid], unread=mid in unread_ids)
            items: list[Pending] = []
            for mid in ids:
                meta = self._meta[mid]
                key = "m:" + mid
                fingerprint = f"{meta.unread}"
                if self._delivered.get(key) == fingerprint:
                    continue
                body = await self._call(api.mail_body, mid)
                item = {
                    "kind": "email",
                    "id": mid,
                    "observed_at": meta.received_at,
                    "unread": meta.unread,
                    "sender": meta.sender or None,
                    "subject": meta.subject or None,
                    "media_type": body.media_type,
                    "body": fit(body.data.decode("utf-8", errors="replace"), MAX_ITEM_BODY),
                }
                items.append((key, fingerprint, item))
            await self._deliver(items)
            self._failed_since.pop("mail", None)
            self._mail_panel = self._email_data(unread, ids)
            log.info("google: mail %d listed, %d new, %d to the index", len(ids), len(fresh), len(items))
            await self._publish("email", self._mail_panel, now)
        except oauth.GrantExpired:
            await self._publish("email", self._mail_panel or {"unread": 0, "items": []}, now)
        except (api.ApiError, oauth.OAuthError) as exc:  # their messages carry no content
            self._failed_since.setdefault("mail", now)
            log.warning("google: mail poll failed: %s", str(exc)[:120])
            await self._publish("email", self._mail_panel or {"unread": 0, "items": []}, now)
        except Exception as exc:  # anything else (a hostile message): the class only, the loop goes on
            self._failed_since.setdefault("mail", now)
            log.error("google: mail poll failed: %s", type(exc).__name__)
            await self._publish("email", self._mail_panel or {"unread": 0, "items": []}, now)

    def _email_data(self, unread: int, ids: list[str]) -> Json:
        rows = sorted((self._meta[m] for m in ids), key=lambda m: -m.received_at)[:PANEL_MAIL]
        items = []
        for m in rows:
            name, domain = api.sender_parts(m.sender)
            items.append(
                {
                    "id": "m-" + m.id,
                    "from_display": name or "(unknown sender)",
                    "from_domain": domain,
                    "subject": m.subject or "(no subject)",
                    "received_at": m.received_at,
                    "unread": m.unread,
                }
            )
        return {"unread": unread, "items": items}

    # --- calendar ------------------------------------------------------------------------------------------

    async def poll_calendar(self) -> None:
        now = self._clock()
        try:
            found: list[api.Event] = await self._call(api.events, now)
            items: list[Pending] = []
            keys = set()
            for e in found:
                key = "e:" + e.id
                keys.add(key)
                when = f"{_local(e.start, e.all_day)} to {_local(e.end, e.all_day)}"
                text = fit(f"{e.title}\n{when}\n{e.location}\n\n{e.description}", MAX_ITEM_BODY)
                fingerprint = hashlib.sha256(text.encode()).hexdigest()
                if self._delivered.get(key) == fingerprint:
                    continue
                item = {
                    "kind": "calendar",
                    "id": e.id,
                    "observed_at": e.start,
                    "unread": False,
                    "sender": None,
                    "subject": e.title,
                    "media_type": "text/plain",
                    "body": text,
                }
                items.append((key, fingerprint, item))
            for key in [k for k in self._delivered if k.startswith("e:") and k not in keys]:
                del self._delivered[key]
            await self._deliver(items)
            self._failed_since.pop("calendar", None)
            upcoming = [e for e in found if e.end > now][:PANEL_EVENTS]
            self._cal_panel = {
                "events": [
                    {"id": panel_event_id(e.id), "title": e.title, "start": e.start, "end": e.end, "all_day": e.all_day}
                    | ({"location": e.location} if e.location else {})
                    for e in upcoming
                ]
            }
            log.info("google: calendar %d events, %d to the index", len(found), len(items))
            await self._publish("calendar", self._cal_panel, now)
        except oauth.GrantExpired:
            await self._publish("calendar", self._cal_panel or {"events": []}, now)
        except (api.ApiError, oauth.OAuthError) as exc:
            self._failed_since.setdefault("calendar", now)
            log.warning("google: calendar poll failed: %s", str(exc)[:120])
            await self._publish("calendar", self._cal_panel or {"events": []}, now)
        except Exception as exc:  # anything else (a hostile invite): the class only, the loop goes on
            self._failed_since.setdefault("calendar", now)
            log.error("google: calendar poll failed: %s", type(exc).__name__)
            await self._publish("calendar", self._cal_panel or {"events": []}, now)

    # --- publishing ----------------------------------------------------------------------------------------

    async def _deliver(self, items: list[Pending]) -> None:
        """Batches; a refused batch is retried one item at a time, so one bad item costs only itself. An item is
        recorded as delivered only when the core took it (else it is tried again next time)."""
        for i in range(0, len(items), BATCH):
            batch = items[i : i + BATCH]
            try:
                await self._publish_items([it for _, _, it in batch])
                done = batch
            except Exception:
                done = []
                for one in batch:
                    try:
                        await self._publish_items([one[2]])
                        done.append(one)
                    except Exception as exc:
                        log.warning("google: an item was refused: %s", type(exc).__name__)
            for key, fingerprint, _ in done:
                self._delivered[key] = fingerprint

    async def _publish(self, panel_id: str, data: Json, now: int) -> None:
        payload: Json = {
            "panel_id": panel_id,
            "sensitivity": "secret",
            "redacted": False,
            "updated_at": now,
            "data": {**data, "auth": self.auth()},
        }
        since = self._failed_since.get("mail" if panel_id == "email" else "calendar")
        if since is not None:
            payload["stale_since"] = since
        try:
            await self._publish_panel(payload)
        except Exception as exc:  # a refused frame must not stop the loop; no content in the log
            log.error("google: %s panel not published: %s", panel_id, type(exc).__name__)

    async def run(self) -> None:
        next_cal = 0.0
        while True:
            # The calendar first: it is one call, and the first mail sync takes about a minute at its pace.
            for poll, due in ((self.poll_calendar, time.monotonic() >= next_cal), (self.poll_mail, True)):
                if not due:
                    continue
                try:
                    await poll()
                except Exception as exc:  # belt and braces: the loop never ends on its own
                    log.error("google: poll failed: %s", type(exc).__name__)
            try:
                await self.reauth_alert()
            except Exception as exc:
                log_crash(log, "google: reauth alert", exc)
            if time.monotonic() >= next_cal:
                next_cal = time.monotonic() + CALENDAR_EVERY_S
            await asyncio.sleep(MAIL_EVERY_S)
