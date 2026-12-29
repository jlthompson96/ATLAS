"""Reusable skills the owner approves (proposal 2026-12-29-skills).

A skill is a named procedure: description, triggers, keywords, ordered steps that name planner
tools, and optional parameters. Drafts wait for HUD approval. ``active`` and ``stale`` skills
are matched. ``archived`` skills stay in the store, off matching and the FTS index.

The Pi path is ``<state-dir>/skills.sqlite3``. The Mac dev server and the CLI use ``:memory:``.
``delete`` scrubs the file the same way the memory store does (PT-12). ``atlas-hostd`` opens none.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

from atlas.memory.store import _TERM_RE, MAX_QUERY_TERMS

log = logging.getLogger("atlas.memory")

SKILLS_DB_NAME: Final = "skills.sqlite3"
MAX_SKILLS: Final = 50
MAX_LIST: Final = 80
MAX_DUPLICATES: Final = 20
MAX_NAME: Final = 40
MAX_DESCRIPTION: Final = 200
MAX_TRIGGER: Final = 80
MAX_TRIGGERS: Final = 8
MAX_KEYWORDS: Final = 12
MAX_STEPS: Final = 8
MAX_INSTRUCTION: Final = 160
MAX_PARAMETERS: Final = 6
MAX_PARAM_DESC: Final = 80
PROMPT_CAP: Final = 800

Status = Literal["draft", "active", "stale", "disabled", "archived"]
STATUSES: Final = frozenset({"draft", "active", "stale", "disabled", "archived"})
MATCHABLE: Final = frozenset({"active", "stale"})

#: Interactive planner tools a skill step may name. Same list as ``interactive_registry``.
SKILL_TOOLS: Final = frozenset(
    {
        "get_time",
        "get_portfolio",
        "read_index",
        "search_memory",
        "search_history",
        "ask_reader",
        "queue_research",
        "mcp_weather",
        "mcp_search",
        "get_withings",
        "get_oura",
        "get_hevy",
        "propose_action",
    }
)

_NAME_RE: Final = re.compile(r"^[a-z][a-z0-9-]{1,39}$")
_PARAM_RE: Final = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_QUERY_RE: Final = _TERM_RE

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS skills (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    triggers TEXT NOT NULL,
    keywords TEXT NOT NULL,
    steps TEXT NOT NULL,
    parameters TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'stale', 'disabled', 'archived')),
    usage_count INTEGER NOT NULL DEFAULT 0,
    last_used_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS skill_duplicates (
    id INTEGER PRIMARY KEY,
    left_id INTEGER NOT NULL,
    right_id INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    UNIQUE (left_id, right_id)
);
"""


def skills_path_for(memory_path: Path | str) -> str:
    """``:memory:`` stays in RAM. A memory file puts ``skills.sqlite3`` in the same directory."""
    if str(memory_path) == ":memory:":
        return ":memory:"
    return str(Path(memory_path).parent / SKILLS_DB_NAME)


def slug_name(raw: str) -> str | None:
    text = re.sub(r"[^a-z0-9]+", "-", raw.casefold()).strip("-")
    if not text or not text[0].isalpha():
        text = "skill-" + text if text else ""
    text = text[:MAX_NAME].strip("-")
    return text if _NAME_RE.fullmatch(text) else None


@dataclass(frozen=True, slots=True)
class SkillStep:
    tool: str
    instruction: str


@dataclass(frozen=True, slots=True)
class SkillParam:
    name: str
    description: str


@dataclass(frozen=True, slots=True)
class Skill:
    skill_id: int
    name: str
    description: str
    triggers: tuple[str, ...]
    keywords: tuple[str, ...]
    steps: tuple[SkillStep, ...]
    parameters: tuple[SkillParam, ...]
    status: Status
    usage_count: int
    last_used_at_ms: int | None
    created_at_ms: int
    updated_at_ms: int

    @property
    def resource_id(self) -> str:
        return f"skill:row/{self.skill_id}"


def skill_payload(skill: Skill) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": skill.resource_id,
        "name": skill.name,
        "description": skill.description,
        "triggers": list(skill.triggers),
        "keywords": list(skill.keywords),
        "steps": [{"tool": step.tool, "instruction": step.instruction} for step in skill.steps],
        "parameters": [{"name": p.name, "description": p.description} for p in skill.parameters],
        "status": skill.status,
        "usage_count": skill.usage_count,
        "created_at": skill.created_at_ms,
        "updated_at": skill.updated_at_ms,
    }
    if skill.last_used_at_ms is not None:
        payload["last_used_at"] = skill.last_used_at_ms
    return payload


def _clean_line(text: str, limit: int) -> str | None:
    line = " ".join(text.split())
    if not line or "$" in line or len(line) > limit:
        return None
    return line


def parse_steps(raw: object) -> tuple[SkillStep, ...] | None:
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_STEPS:
        return None
    steps: list[SkillStep] = []
    for item in raw:
        if not isinstance(item, dict):
            return None
        tool, instruction = item.get("tool"), item.get("instruction")
        if not isinstance(tool, str) or tool not in SKILL_TOOLS:
            return None
        if not isinstance(instruction, str):
            return None
        clean = _clean_line(instruction, MAX_INSTRUCTION)
        if clean is None:
            return None
        steps.append(SkillStep(tool, clean))
    return tuple(steps)


def parse_parameters(raw: object) -> tuple[SkillParam, ...] | None:
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > MAX_PARAMETERS:
        return None
    params: list[SkillParam] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        name, description = item.get("name"), item.get("description")
        if not isinstance(name, str) or not _PARAM_RE.fullmatch(name) or name in seen:
            return None
        if not isinstance(description, str):
            return None
        clean = _clean_line(description, MAX_PARAM_DESC)
        if clean is None:
            return None
        seen.add(name)
        params.append(SkillParam(name, clean))
    return tuple(params)


def parse_phrases(raw: object, *, limit: int, each: int, required: bool) -> tuple[str, ...] | None:
    if raw is None:
        return () if not required else None
    if not isinstance(raw, list) or len(raw) > limit or (required and not raw):
        return None
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            return None
        clean = _clean_line(item, each)
        if clean is None or len(clean) < 2:
            return None
        key = clean.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(clean)
    if required and not out:
        return None
    return tuple(out)


class SkillStore:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._file = str(path) != ":memory:"
        if self._file:
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL" if self._file else "PRAGMA journal_mode=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA secure_delete=ON")
        if self._file:
            Path(path).chmod(0o600)
        self._db.executescript(_SCHEMA)
        self._migrate_status_check()
        self.fts = self._has_fts5()
        self._fts_secure = False
        if self.fts:
            self._db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS skills_fts USING fts5("
                "name, description, triggers, keywords, content='skills', content_rowid='id')"
            )
            try:
                with self._db:
                    self._db.execute("INSERT INTO skills_fts (skills_fts, rank) VALUES ('secure-delete', 1)")
                self._fts_secure = True
            except sqlite3.OperationalError:
                self._fts_secure = False

    def _has_fts5(self) -> bool:
        try:
            self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._fts_probe USING fts5(x)")
            self._db.execute("DROP TABLE temp._fts_probe")
        except sqlite3.OperationalError:
            return False
        return True

    def close(self) -> None:
        self._db.close()

    def _migrate_status_check(self) -> None:
        old = self._db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'skills_old'").fetchone()
        row = self._db.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'skills'").fetchone()
        sql = "" if row is None or row[0] is None else str(row[0])
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS skill_duplicates ("
            "id INTEGER PRIMARY KEY, left_id INTEGER NOT NULL, right_id INTEGER NOT NULL, "
            "created_at INTEGER NOT NULL, UNIQUE (left_id, right_id))"
        )
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS skill_duplicates_dismissed ("
            "left_id INTEGER NOT NULL, right_id INTEGER NOT NULL, PRIMARY KEY (left_id, right_id))"
        )
        if old is not None:
            if row is None or "archived" not in sql:
                self._db.execute("DROP TABLE IF EXISTS skills")
                self._db.execute("ALTER TABLE skills_old RENAME TO skills")
                row = self._db.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'skills'"
                ).fetchone()
                sql = "" if row is None or row[0] is None else str(row[0])
            else:
                self._db.execute(
                    "INSERT OR IGNORE INTO skills (id, name, description, triggers, keywords, steps, parameters, status, "
                    "usage_count, last_used_at, created_at, updated_at) "
                    "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
                    "usage_count, last_used_at, created_at, updated_at FROM skills_old"
                )
                self._db.execute("DROP TABLE skills_old")
                return
        if "archived" in sql:
            return
        with self._db:
            self._db.execute("ALTER TABLE skills RENAME TO skills_old")
            self._db.execute(
                """
                CREATE TABLE skills (
                    id INTEGER PRIMARY KEY,
                    name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    triggers TEXT NOT NULL,
                    keywords TEXT NOT NULL,
                    steps TEXT NOT NULL,
                    parameters TEXT NOT NULL,
                    status TEXT NOT NULL CHECK (status IN ('draft', 'active', 'stale', 'disabled', 'archived')),
                    usage_count INTEGER NOT NULL DEFAULT 0,
                    last_used_at INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            self._db.execute(
                "INSERT INTO skills (id, name, description, triggers, keywords, steps, parameters, status, "
                "usage_count, last_used_at, created_at, updated_at) "
                "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
                "usage_count, last_used_at, created_at, updated_at FROM skills_old"
            )
            self._db.execute("DROP TABLE skills_old")

    def count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM skills WHERE status != 'archived'").fetchone()[0])

    def pending_count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM skills WHERE status = 'draft'").fetchone()[0])

    def insert_draft(
        self,
        *,
        name: str,
        description: str,
        triggers: Sequence[str],
        keywords: Sequence[str],
        steps: Sequence[SkillStep],
        parameters: Sequence[SkillParam] = (),
    ) -> Skill | None:
        if self.count() >= MAX_SKILLS:
            return None
        slug = slug_name(name)
        desc = _clean_line(description, MAX_DESCRIPTION)
        trig = parse_phrases(list(triggers), limit=MAX_TRIGGERS, each=MAX_TRIGGER, required=True)
        keys = parse_phrases(list(keywords), limit=MAX_KEYWORDS, each=32, required=False)
        parsed_steps = parse_steps([{"tool": s.tool, "instruction": s.instruction} for s in steps])
        parsed_params = parse_parameters([{"name": p.name, "description": p.description} for p in parameters])
        if (
            slug is None
            or desc is None
            or trig is None
            or keys is None
            or parsed_steps is None
            or parsed_params is None
        ):
            return None
        now = self._clock()
        unique = self._unique_name(slug)
        with self._db:
            cur = self._db.execute(
                "INSERT INTO skills (name, description, triggers, keywords, steps, parameters, status, "
                "usage_count, last_used_at, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, 'draft', 0, NULL, ?, ?)",
                (
                    unique,
                    desc,
                    json.dumps(list(trig)),
                    json.dumps(list(keys)),
                    json.dumps([{"tool": s.tool, "instruction": s.instruction} for s in parsed_steps]),
                    json.dumps([{"name": p.name, "description": p.description} for p in parsed_params]),
                    now,
                    now,
                ),
            )
            skill_id = cur.lastrowid
            assert skill_id is not None  # noqa: S101
            self._fts_insert(int(skill_id), unique, desc, trig, keys)
        return self.get(int(skill_id))

    def _unique_name(self, slug: str) -> str:
        name = slug
        n = 2
        while self._db.execute("SELECT 1 FROM skills WHERE name = ?", (name,)).fetchone() is not None:
            suffix = f"-{n}"
            name = (slug[: MAX_NAME - len(suffix)] + suffix).strip("-")
            n += 1
        return name

    def get(self, skill_id: int) -> Skill | None:
        row = self._db.execute(
            "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
            "usage_count, last_used_at, created_at, updated_at FROM skills WHERE id = ?",
            (skill_id,),
        ).fetchone()
        return None if row is None else self._skill(row)

    def list_skills(self) -> tuple[list[Skill], bool]:
        rows = self._db.execute(
            "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
            "usage_count, last_used_at, created_at, updated_at FROM skills "
            "ORDER BY CASE status WHEN 'draft' THEN 0 WHEN 'active' THEN 1 WHEN 'stale' THEN 2 "
            "WHEN 'disabled' THEN 3 ELSE 4 END, updated_at DESC, id DESC "
            "LIMIT ?",
            (MAX_LIST + 1,),
        ).fetchall()
        skills = [self._skill(row) for row in rows]
        return skills[:MAX_LIST], len(skills) > MAX_LIST

    def active(self) -> list[Skill]:
        return self.matchable()

    def matchable(self) -> list[Skill]:
        rows = self._db.execute(
            "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
            "usage_count, last_used_at, created_at, updated_at FROM skills "
            "WHERE status IN ('active', 'stale')"
        ).fetchall()
        return [self._skill(row) for row in rows]

    def curatable(self) -> list[Skill]:
        rows = self._db.execute(
            "SELECT id, name, description, triggers, keywords, steps, parameters, status, "
            "usage_count, last_used_at, created_at, updated_at FROM skills "
            "WHERE status IN ('active', 'stale')"
        ).fetchall()
        return [self._skill(row) for row in rows]

    def fts_rank(self, query: str) -> dict[int, int]:
        """Skill id -> rank position (0 best). Empty when FTS is unavailable or the query has no terms."""
        terms = _QUERY_RE.findall(query.casefold())[:MAX_QUERY_TERMS]
        if not terms or not self.fts:
            return {}
        match = " OR ".join('"' + term.replace('"', "") + '"' for term in terms)
        rows = self._db.execute(
            "SELECT rowid FROM skills_fts WHERE skills_fts MATCH ? ORDER BY rank",
            (match,),
        ).fetchall()
        return {int(row[0]): i for i, row in enumerate(rows)}

    def set_status(self, skill_id: int, status: Status) -> bool:
        if status not in STATUSES:
            return False
        now = self._clock()
        with self._db:
            cur = self._db.execute(
                "UPDATE skills SET status = ?, updated_at = ? WHERE id = ?",
                (status, now, skill_id),
            )
        return cur.rowcount == 1

    def edit(
        self,
        skill_id: int,
        fields: Mapping[str, Any],
    ) -> Skill | None:
        current = self.get(skill_id)
        if current is None:
            return None
        name = current.name
        if "name" in fields:
            slug = slug_name(str(fields["name"])) if isinstance(fields["name"], str) else None
            if slug is None:
                return None
            name = slug if slug == current.name else self._unique_name(slug)
        description = current.description
        if "description" in fields:
            if not isinstance(fields["description"], str):
                return None
            clean = _clean_line(fields["description"], MAX_DESCRIPTION)
            if clean is None:
                return None
            description = clean
        triggers = current.triggers
        if "triggers" in fields:
            parsed = parse_phrases(fields["triggers"], limit=MAX_TRIGGERS, each=MAX_TRIGGER, required=True)
            if parsed is None:
                return None
            triggers = parsed
        keywords = current.keywords
        if "keywords" in fields:
            parsed_k = parse_phrases(fields["keywords"], limit=MAX_KEYWORDS, each=32, required=False)
            if parsed_k is None:
                return None
            keywords = parsed_k
        steps = current.steps
        if "steps" in fields:
            parsed_s = parse_steps(fields["steps"])
            if parsed_s is None:
                return None
            steps = parsed_s
        parameters = current.parameters
        if "parameters" in fields:
            parsed_p = parse_parameters(fields["parameters"])
            if parsed_p is None:
                return None
            parameters = parsed_p
        now = self._clock()
        with self._db:
            self._fts_delete(current)
            self._db.execute(
                "UPDATE skills SET name = ?, description = ?, triggers = ?, keywords = ?, steps = ?, "
                "parameters = ?, updated_at = ? WHERE id = ?",
                (
                    name,
                    description,
                    json.dumps(list(triggers)),
                    json.dumps(list(keywords)),
                    json.dumps([{"tool": s.tool, "instruction": s.instruction} for s in steps]),
                    json.dumps([{"name": p.name, "description": p.description} for p in parameters]),
                    now,
                    skill_id,
                ),
            )
            if current.status != "archived":
                self._fts_insert(skill_id, name, description, triggers, keywords)
        return self.get(skill_id)

    def mark_stale(self, skill_id: int) -> bool:
        now = self._clock()
        with self._db:
            cur = self._db.execute(
                "UPDATE skills SET status = 'stale', updated_at = ? WHERE id = ? AND status = 'active'",
                (now, skill_id),
            )
        return cur.rowcount == 1

    def archive(self, skill_id: int) -> bool:
        skill = self.get(skill_id)
        if skill is None or skill.status not in MATCHABLE:
            return False
        now = self._clock()
        with self._db:
            self._fts_delete(skill)
            self._db.execute(
                "UPDATE skills SET status = 'archived', updated_at = ? WHERE id = ?",
                (now, skill_id),
            )
            self._db.execute("DELETE FROM skill_duplicates WHERE left_id = ? OR right_id = ?", (skill_id, skill_id))
        return True

    def restore(self, skill_id: int) -> bool:
        skill = self.get(skill_id)
        if skill is None or skill.status != "archived":
            return False
        now = self._clock()
        with self._db:
            self._db.execute(
                "UPDATE skills SET status = 'active', last_used_at = ?, updated_at = ? WHERE id = ?",
                (now, now, skill_id),
            )
            self._fts_insert(skill.skill_id, skill.name, skill.description, skill.triggers, skill.keywords)
        return True

    def replace_duplicates(self, pairs: Sequence[tuple[int, int]], *, now_ms: int) -> None:
        with self._db:
            self._db.execute("DELETE FROM skill_duplicates")
            stored = 0
            for left_id, right_id in pairs:
                if stored >= MAX_DUPLICATES:
                    break
                dismissed = self._db.execute(
                    "SELECT 1 FROM skill_duplicates_dismissed WHERE left_id = ? AND right_id = ?",
                    (left_id, right_id),
                ).fetchone()
                if dismissed is not None:
                    continue
                self._db.execute(
                    "INSERT OR IGNORE INTO skill_duplicates (left_id, right_id, created_at) VALUES (?, ?, ?)",
                    (left_id, right_id, now_ms),
                )
                stored += 1

    def list_duplicates(self) -> list[dict[str, object]]:
        rows = self._db.execute(
            "SELECT id, left_id, right_id, created_at FROM skill_duplicates ORDER BY id DESC LIMIT ?",
            (MAX_DUPLICATES,),
        ).fetchall()
        out: list[dict[str, object]] = []
        for dup_id, left_id, right_id, created in rows:
            left, right = self.get(int(left_id)), self.get(int(right_id))
            if left is None or right is None:
                continue
            if left.status not in MATCHABLE or right.status not in MATCHABLE:
                continue
            out.append(
                {
                    "id": f"skill:dup/{int(dup_id)}",
                    "left_id": left.resource_id,
                    "right_id": right.resource_id,
                    "left_name": left.name,
                    "right_name": right.name,
                    "created_at": int(created),
                }
            )
        return out

    def dismiss_duplicate(self, dup_id: int) -> bool:
        row = self._db.execute("SELECT left_id, right_id FROM skill_duplicates WHERE id = ?", (dup_id,)).fetchone()
        if row is None:
            return False
        with self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO skill_duplicates_dismissed (left_id, right_id) VALUES (?, ?)",
                (int(row[0]), int(row[1])),
            )
            self._db.execute("DELETE FROM skill_duplicates WHERE id = ?", (dup_id,))
        return True

    def mark_used(self, skill_id: int) -> None:
        now = self._clock()
        with self._db:
            self._db.execute(
                "UPDATE skills SET usage_count = usage_count + 1, last_used_at = ?, "
                "status = CASE WHEN status = 'stale' THEN 'active' ELSE status END "
                "WHERE id = ? AND status IN ('active', 'stale')",
                (now, skill_id),
            )

    def touch_idle(self, skill_id: int) -> None:
        """Restart the curator idle clock without counting a use."""
        now = self._clock()
        with self._db:
            self._db.execute(
                "UPDATE skills SET last_used_at = ?, updated_at = ? WHERE id = ?",
                (now, now, skill_id),
            )

    def delete(self, skill_id: int) -> bool:
        skill = self.get(skill_id)
        if skill is None:
            return False
        with self._db:
            if skill.status != "archived":
                self._fts_delete(skill)
            self._db.execute("DELETE FROM skills WHERE id = ?", (skill_id,))
            self._db.execute("DELETE FROM skill_duplicates WHERE left_id = ? OR right_id = ?", (skill_id, skill_id))
            self._db.execute(
                "DELETE FROM skill_duplicates_dismissed WHERE left_id = ? OR right_id = ?",
                (skill_id, skill_id),
            )
        self._scrub()
        return True

    def wipe(self) -> int:
        removed = self.count()
        with self._db:
            if self.fts:
                self._db.execute("INSERT INTO skills_fts (skills_fts) VALUES ('delete-all')")
            self._db.execute("DELETE FROM skills")
            self._db.execute("DELETE FROM skill_duplicates")
            self._db.execute("DELETE FROM skill_duplicates_dismissed")
        if self.fts:
            with self._db:
                self._db.execute("INSERT INTO skills_fts (skills_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed

    def _skill(self, row: tuple[object, ...]) -> Skill:
        (
            skill_id,
            name,
            description,
            triggers,
            keywords,
            steps,
            parameters,
            status,
            usage,
            last_used,
            created,
            updated,
        ) = row
        parsed_steps = parse_steps(json.loads(str(steps))) or ()
        parsed_params = parse_parameters(json.loads(str(parameters))) or ()
        status_s = str(status)
        if status_s not in STATUSES:
            status_s = "disabled"
        return Skill(
            int(str(skill_id)),
            str(name),
            str(description),
            tuple(json.loads(str(triggers))),
            tuple(json.loads(str(keywords))),
            parsed_steps,
            parsed_params,
            status_s,  # type: ignore[arg-type]
            int(str(usage)),
            None if last_used is None else int(str(last_used)),
            int(str(created)),
            int(str(updated)),
        )

    def _fts_insert(
        self, skill_id: int, name: str, description: str, triggers: Sequence[str], keywords: Sequence[str]
    ) -> None:
        if not self.fts:
            return
        self._db.execute(
            "INSERT INTO skills_fts (rowid, name, description, triggers, keywords) VALUES (?, ?, ?, ?, ?)",
            (skill_id, name, description, " ".join(triggers), " ".join(keywords)),
        )

    def _fts_delete(self, skill: Skill) -> None:
        if not self.fts:
            return
        self._db.execute(
            "INSERT INTO skills_fts (skills_fts, rowid, name, description, triggers, keywords) "
            "VALUES ('delete', ?, ?, ?, ?, ?)",
            (skill.skill_id, skill.name, skill.description, " ".join(skill.triggers), " ".join(skill.keywords)),
        )

    def _scrub(self) -> None:
        if self.fts and not self._fts_secure:
            with self._db:
                self._db.execute("INSERT INTO skills_fts (skills_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
