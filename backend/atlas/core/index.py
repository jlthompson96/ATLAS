"""The item index behind ``read_index``: untrusted items, exposed to the planner as metadata only.

Integration services (Phase 4: atlas-google, atlas-discord) deliver ``UntrustedContent`` items here.
``read_index`` shows the planner, per item: an opaque ``$EMAIL_n``/``$DISCORD_n``/``$EVENT_n``
reference, the source kind and resource ID, received time, size and unread flag (all produced by
ATLAS code), and the sender and subject as tainted ``$VAR`` references.

One exception, from trusted configuration: if an **email**'s sender address exactly matches a contact the
user configured, the planner sees that contact's name (a choice from the user's own list). It still means
"claims to be from", since the From header is attacker-controlled. Never for other kinds: a Discord display
name is free text anyone sets (Discord review S3).

Capacity: ``MAX_ITEMS`` in all, and ``KIND_CAPS`` per kind, so one chatty source (an allowlisted Discord
channel) evicts only its own older items and can't push mail out of the index (Discord review S4).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Final

from atlas.core.taint import SourceKind, UntrustedContent
from atlas.policy.payloads import mailbox_address, normalize_address


class ItemIndex:
    MAX_ITEMS: Final = 2000
    KIND_CAPS: Final[Mapping[SourceKind, int]] = {SourceKind.DISCORD: 500}

    def __init__(self, contacts: Mapping[str, str] | None = None) -> None:
        self._contacts = {normalize_address(a): name for a, name in (contacts or {}).items()}
        self._items: dict[str, UntrustedContent] = {}

    def add(self, item: UntrustedContent) -> None:
        if not isinstance(item, UntrustedContent):
            raise TypeError("the index holds UntrustedContent items")
        if item.source.resource_id not in self._items:
            cap = self.KIND_CAPS.get(item.source.kind)
            same = [i for i in self._items.values() if i.source.kind is item.source.kind] if cap else []
            if cap is not None and len(same) >= cap:
                self._evict_oldest(same)
            elif len(self._items) >= self.MAX_ITEMS:
                self._evict_oldest(list(self._items.values()))
        self._items[item.source.resource_id] = item

    def _evict_oldest(self, items: list[UntrustedContent]) -> None:
        oldest = min(items, key=lambda i: i.source.observed_at_ms)
        del self._items[oldest.source.resource_id]

    def list(self, source: SourceKind | None, *, limit: int, unread_only: bool) -> list[UntrustedContent]:
        items = [
            i
            for i in self._items.values()
            if (source is None or i.source.kind is source) and (i.unread or not unread_only)
        ]
        items.sort(key=lambda i: (i.source.observed_at_ms, i.source.resource_id), reverse=True)
        return items[:limit]

    def get(self, resource_id: str) -> UntrustedContent | None:
        return self._items.get(resource_id)

    def remove(self, resource_id: str) -> None:
        self._items.pop(resource_id, None)

    def resource_ids(self) -> frozenset[str]:
        return frozenset(self._items)

    def contact_name(self, item: UntrustedContent) -> str | None:
        """The configured contact name if an email's claimed sender address matches one exactly (email only)."""
        if item.source.kind is not SourceKind.EMAIL or item.sender is None or not self._contacts:
            return None
        address = mailbox_address(item.sender._reveal())
        if address is None:
            return None
        return self._contacts.get(normalize_address(address))
