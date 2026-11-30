"""In-memory research result store. ``result_ref`` on ``task.progress`` points here by id."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ResearchResult:
    result_id: str
    task_id: str
    question: str
    summary: str
    sources: tuple[dict[str, Any], ...]
    flags: tuple[str, ...]


class ResultStore:
    def __init__(self) -> None:
        self._items: dict[str, ResearchResult] = {}

    def put(self, result: ResearchResult) -> None:
        self._items[result.result_id] = result

    def get(self, result_id: str) -> ResearchResult | None:
        return self._items.get(result_id)

    def for_task(self, task_id: str) -> ResearchResult | None:
        for item in self._items.values():
            if item.task_id == task_id:
                return item
        return None
