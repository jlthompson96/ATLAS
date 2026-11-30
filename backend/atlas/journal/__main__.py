"""Read the Mac interaction journal.

cd backend
.venv/bin/python -m atlas.journal show
.venv/bin/python -m atlas.journal show --last 20 --type transcript.final
.venv/bin/python -m atlas.journal path
.venv/bin/python -m atlas.journal purge
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from atlas.journal.store import JOURNALED, InteractionJournal

REPO_DEV = Path(__file__).resolve().parents[2] / ".atlas-dev" / "journal"


def _fmt_ts(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _one_line(entry_type: str, payload: dict) -> str:  # type: ignore[type-arg]
    if entry_type == "transcript.final":
        role = payload.get("role", "?")
        text = str(payload.get("text", "")).replace("\n", " / ")
        return f"{role}: {text[:200]}"
    if entry_type == "task.progress":
        return f"research {payload.get('status')} step={payload.get('step')} {payload.get('title', '')}"
    if entry_type == "action.pending":
        return f"pending {payload.get('kind')} {payload.get('summary', '')}"
    if entry_type == "action.resolved":
        return f"resolved {payload.get('outcome')} {payload.get('action_id', '')}"
    if entry_type == "alert":
        return f"alert {payload.get('code')} {payload.get('message', '')}"
    return json.dumps(payload, ensure_ascii=False)[:200]


def cmd_show(args: argparse.Namespace) -> int:
    journal = InteractionJournal(Path(args.dir))
    types = frozenset(args.type) if args.type else None
    rows = journal.recent(limit=args.last, types=types)
    if not rows:
        print("(journal empty)", file=sys.stderr)
        return 0
    for row in rows:
        print(f"{_fmt_ts(row.ts_ms)}  {row.type:18}  {_one_line(row.type, dict(row.payload))}")
    return 0


def cmd_path(args: argparse.Namespace) -> int:
    journal = InteractionJournal(Path(args.dir))
    print(journal.path)
    return 0


def cmd_purge(args: argparse.Namespace) -> int:
    journal = InteractionJournal(Path(args.dir), retention_days=args.days)
    removed = journal.purge_expired()
    print(f"removed {removed} expired line(s); keeping {journal.retention_days} day(s)")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="atlas.journal", description="Mac interaction journal")
    p.add_argument("--dir", default=str(REPO_DEV), help="journal directory (default: backend/.atlas-dev/journal)")
    sub = p.add_subparsers(dest="cmd", required=True)

    show = sub.add_parser("show", help="print recent entries")
    show.add_argument("--last", type=int, default=50)
    show.add_argument(
        "--type",
        action="append",
        choices=sorted(JOURNALED),
        help="filter by event type (repeatable)",
    )
    show.set_defaults(func=cmd_show)

    path = sub.add_parser("path", help="print the JSONL file path")
    path.set_defaults(func=cmd_path)

    purge = sub.add_parser("purge", help="drop entries older than retention")
    purge.add_argument("--days", type=int, default=7)
    purge.set_defaults(func=cmd_purge)

    args = p.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
