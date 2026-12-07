"""Audit records written by atlas-core and atlas-executor (audit-record.v1, PLAN.md §2.12).

``AuditSink`` is the structural type of ``atlas.audit.client.AuditClient.append``; production passes
the real client, tests pass ``RecordingAuditSink``, which runs the same submission and record
validators atlas-audit runs, so a malformed record fails a unit test instead of being refused on the Pi.

Records carry resource IDs, sizes and hashes, never content (D7). Free text a tool was given is
recorded as ``{"sha256": ..., "bytes": ...}``; ``$VAR`` names, enums, numbers and booleans as is.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Protocol

from atlas.audit.client import AppendReply, AuditError
from atlas.audit.record import ZERO_HASH, is_durable, record_hash, validate_record, validate_submission
from atlas.audit.segments import iter_lines, parse_record_line
from atlas.audit.status import DAY_MS, AuditStatus, ChainState, ProxyState, Tally, tally_one
from atlas.core.taint import VAR_NAME_RE
from atlas.policy.types import Context

Json = dict[str, Any]
TOOL_NAME_MAX: Final = 64


class AuditSink(Protocol):
    async def append(self, record: dict[str, Any]) -> AppendReply: ...


def text_digest(text: str) -> Json:
    raw = text.encode("utf-8", "surrogatepass")
    return {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}


def redact_args(args: Mapping[str, Any]) -> Json:
    """``args_redacted``: free text hashed, ``$VAR`` names and scalars kept, depth bounded."""

    def walk(value: Any, depth: int) -> Any:
        if depth > 4:
            return "[TRUNCATED]"
        if isinstance(value, str):
            return value if VAR_NAME_RE.fullmatch(value) else text_digest(value)
        if isinstance(value, bool) or value is None or (isinstance(value, int) and abs(value) < 2**53):
            return value
        if isinstance(value, list):
            return [walk(v, depth + 1) for v in value[:20]]
        if isinstance(value, dict):
            return {str(k)[:64]: walk(v, depth + 1) for k, v in list(value.items())[:32]}
        return "[UNSUPPORTED]"

    return {str(k)[:64]: walk(v, 1) for k, v in list(args.items())[:32]}


def safe_tool_name(name: str) -> str:
    """The audit ``tool`` pattern; a model-invented name that doesn't fit is recorded as ``invalid_tool``."""
    if len(name) <= TOOL_NAME_MAX and re.fullmatch(r"[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)*", name):
        return name
    return "invalid_tool"


@dataclass(frozen=True, slots=True)
class DataRef:
    resource_id: str
    bytes: int
    sha256: str
    tainted: bool

    def to_json(self) -> Json:
        return {"resource_id": self.resource_id, "bytes": self.bytes, "sha256": self.sha256, "tainted": self.tainted}


def tool_call_record(
    *,
    context: Context,
    correlation_id: str,
    tool: str,
    args: Mapping[str, Any],
    status: str,
    code: str | None = None,
    data_accessed: Sequence[DataRef] = (),
) -> Json:
    result: Json = {"status": status}
    if code is not None:
        result["code"] = code
    return {
        "kind": "tool_call",
        "context": context.value,
        "correlation_id": correlation_id,
        "tool": safe_tool_name(tool),
        "args_redacted": redact_args(args),
        "data_accessed": [d.to_json() for d in data_accessed[:256]],
        "result": result,
    }


def action_record(
    kind: str,
    *,
    context: Context,
    action_id: str,
    action_kind: str,
    payload_sha256: str,
    tool: str | None = None,
    correlation_id: str | None = None,
    device_id: str | None = None,
    **action_fields: Any,
) -> Json:
    """``action_proposed``, ``approval``, ``write_ahead`` or ``write_result``."""
    action: Json = {"action_id": action_id, "action_kind": action_kind, "payload_sha256": payload_sha256}
    action.update({k: v for k, v in action_fields.items() if k != "result" and v is not None})
    record: Json = {"kind": kind, "context": context.value, "action": action}
    if tool is not None:
        record["tool"] = tool
    if correlation_id is not None:
        record["correlation_id"] = correlation_id
    if device_id is not None:
        record["device_id"] = device_id
    if "result" in action_fields:
        record["result"] = action_fields["result"]
    return record


class RecordingAuditSink:
    """An in-memory audit service for tests and the CLI. Validates exactly as atlas-audit does."""

    def __init__(
        self,
        actor: str,
        *,
        fail_with: str | None = None,
        durable: bool | None = None,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self.actor = actor
        self._clock = clock_ms or (lambda: 1)
        self.records: list[Json] = []
        self.fail_with = fail_with  # simulate an unavailable audit service
        self.force_durable = durable  # simulate a reply that lies about durability
        self._prev = ZERO_HASH
        self._seq = 0

    async def append(self, record: dict[str, Any]) -> AppendReply:
        if self.fail_with is not None:
            raise AuditError(self.fail_with)
        errors = validate_submission(record, self.actor)
        full = {
            **record,
            "v": 1,
            "actor": self.actor,
            "seq": self._seq + 1,
            "ts": self._clock(),
            "prev_hash": self._prev,
        }
        full["hash"] = record_hash(full)
        errors += validate_record(full)
        if errors:
            raise AssertionError(f"invalid audit record: {errors}")
        self._seq += 1
        self._prev = full["hash"]
        self.records.append(full)
        durable = is_durable(full["kind"], full) if self.force_durable is None else self.force_durable
        return AppendReply(seq=self._seq, hash=full["hash"], durable=durable)

    def of_kind(self, kind: str) -> list[Json]:
        return [r for r in self.records if r["kind"] == kind]


class JsonlAuditSink(RecordingAuditSink):
    """The dev Mac's audit: the same validation and hash chain, each record fsynced to a JSONL file.

    Before a real send (``--google-send``, ``--discord-post``) the executor needs a durable ``write_ahead``
    (PLAN §2.12); an in-memory list lost on restart is not one (review N2). A record that can't be written
    is refused with ``AUDIT_UNAVAILABLE``, so nothing is sent without it. Each start writes a new file and a
    new chain; the Pi's atlas-audit keeps one signed chain.
    """

    def __init__(self, actor: str, directory: Path, *, clock_ms: Callable[[], int]) -> None:
        super().__init__(actor, clock_ms=clock_ms)
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        self.path = directory / f"{actor}-{clock_ms()}.jsonl"

    async def append(self, record: dict[str, Any]) -> AppendReply:
        seq, prev = self._seq, self._prev
        reply = await super().append(record)
        line = (json.dumps(self.records[-1], sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, line)
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError as exc:
            self.records.pop()
            self._seq, self._prev = seq, prev  # the chain head stays at the last record on disk
            raise AuditError("AUDIT_UNAVAILABLE") from exc
        return reply


_JSONL_NAME: Final = re.compile(r"(atlas-[a-z]+)-[0-9]+\.jsonl")


def check_jsonl_chain(path: Path, actor: str, since_ms: int) -> tuple[ChainState, Tally]:
    """Re-check one ``JsonlAuditSink`` file from disk, and count its records from ``since_ms`` on.

    "broken" for anything the sink would not have written: a record that doesn't parse strictly or fails
    audit-record.v1, a hash that doesn't match, a ``prev_hash`` or ``seq`` out of order, or another actor.
    An unterminated last line is a write in progress (or torn) and is ignored, as on the Pi. "unverified" when
    the file can't be read. There is no signed checkpoint on the Mac, so a chain rewritten as a whole, or cut
    short, still checks out (the Pi's checkpoints and an off-box head catch those; docs/runbooks/audit.md).
    """
    prev, seq, total = ZERO_HASH, 0, Tally()
    try:
        for line in iter_lines(path):
            if not line.endswith(b"\n"):
                break
            record = parse_record_line(line[:-1])
            seq += 1
            if (
                record.get("actor") != actor
                or record.get("seq") != seq
                or record.get("prev_hash") != prev
                or record.get("hash") != record_hash(record)
                or validate_record(record)
            ):
                return "broken", total
            prev = record["hash"]
            total += tally_one(record, since_ms)
    except ValueError:  # unparseable, or a line longer than any record
        return "broken", total
    except OSError:
        return "unverified", total
    return "ok", total


def jsonl_status(directory: Path, now_ms: int, *, proxy: ProxyState = "down") -> AuditStatus:
    """The Egress / audit panel's status from every ``JsonlAuditSink`` file in ``directory``, all re-read.

    Every file is checked on every call, not only the last day's, so an edit to an old file still shows as broken.
    A file whose name is not ``<actor>-<ms>.jsonl``, a symlink or anything not a regular file is broken: the sink
    writes none of those. Dotfiles are skipped. Without the directory (nothing written yet) the answer is ``ok`` with no records.
    ``proxy`` is "down" by default: the Mac has no egress proxy, and nothing confines this process's traffic.
    """
    since = now_ms - DAY_MS
    chain: ChainState = "ok"
    total = Tally()
    try:
        entries = sorted(directory.iterdir()) if directory.exists() else []
    except OSError:
        return AuditStatus("unverified", proxy, total)
    for path in entries:
        if path.name.startswith("."):
            continue  # Finder's .DS_Store; the sink never writes a dotfile, and none is part of a chain
        match = _JSONL_NAME.fullmatch(path.name)
        if match is None or path.is_symlink() or not path.is_file():
            state: ChainState = "broken"
        else:
            state, counted = check_jsonl_chain(path, match.group(1), since)
            total += counted
        if state == "broken" or (state == "unverified" and chain == "ok"):
            chain = state
    return AuditStatus(chain, proxy, total, last_verified_at=None if chain == "unverified" else now_ms)
