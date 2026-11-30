"""Append-only interaction journal for the Mac (conversation, research, approvals).

This is separate from ``atlas-audit`` (IDs and hashes only). The journal keeps text you already
saw in the HUD so you can re-read it later. Default path: ``.atlas-dev/journal/`` (gitignored).
"""

from atlas.journal.store import JOURNALED, InteractionJournal

__all__ = ["JOURNALED", "InteractionJournal"]
