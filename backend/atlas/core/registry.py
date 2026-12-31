"""Context-bound tool registries (PLAN.md §2.9 rule 3; UW-1).

One registry per execution context (audit-record.v1 ``context``):

| Context       | Tools                                                                 |
|---------------|-----------------------------------------------------------------------|
| interactive   | get_time, get_portfolio, read_index, search_memory, search_history, ask_reader, queue_research, mcp_weather, mcp_search, get_withings, get_oura, get_hevy, propose_action |
| unattended    | get_time, read_index, search_memory, ask_reader, mcp_weather, propose_action |
| quarantined   | none (the reader has no tools)                                         |
| system        | none                                                                   |

``ToolRegistry`` refuses, at construction, any tool whose tag is outside its context's
``CONTEXT_TAGS``. ``write`` is in no context's tags, and the only ``write``-tagged classes live in
``atlas.executor.senders``, which nothing in atlas-core imports. So a write tool is neither
importable nor constructible into a planner registry; ``tests/test_core_registry.py`` is the UW-1
static check that fails CI otherwise.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Final

from atlas.core.tools import (
    AskReader,
    GetHevy,
    GetOura,
    GetPortfolio,
    GetTime,
    GetWithings,
    McpSearch,
    McpWeather,
    ProposeAction,
    QueueResearch,
    ReadIndex,
    SearchHistory,
    SearchMemory,
    Tool,
    ToolDeps,
)
from atlas.llm.interface import ToolSpec
from atlas.policy.types import CONTEXT_TAGS, Context, ToolTag


class RegistryError(TypeError):
    pass


class ToolRegistry:
    def __init__(self, context: Context, tools: Iterable[Tool]) -> None:
        allowed = CONTEXT_TAGS[context]
        self.context = context
        self._tools: dict[str, Tool] = {}
        for tool in tools:
            tag = getattr(tool, "tag", None)
            if not isinstance(tag, ToolTag) or tag is ToolTag.WRITE or tag not in allowed:
                raise RegistryError(f"a {tag!s} tool cannot be registered in the {context.value} context")
            if not isinstance(tool, Tool):
                raise RegistryError("registries hold planner tools only")
            if tool.name in self._tools:
                raise RegistryError("duplicate tool name")
            self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def tools(self) -> Sequence[Tool]:
        return [self._tools[n] for n in self.names()]

    def specs(self) -> list[ToolSpec]:
        return [tool.spec() for tool in self.tools()]


def interactive_registry(deps: ToolDeps) -> ToolRegistry:
    return ToolRegistry(
        Context.INTERACTIVE,
        [
            GetTime(deps.clock_ms),
            GetPortfolio(deps.portfolio),  # interactive only: unattended runs never see the portfolio
            ReadIndex(deps.index),
            SearchMemory(deps.memory),
            SearchHistory(deps.history),
            AskReader(deps.reader),
            QueueResearch(deps.research),
            McpWeather(deps.mcp),
            McpSearch(deps.research),
            GetWithings(deps.health),
            GetOura(deps.health),
            GetHevy(deps.health),
            ProposeAction(deps.proposer, deps.channel_labels, self_address=deps.allowlists.self_address),
        ],
    )


def discord_registry(deps: ToolDeps) -> ToolRegistry:
    """Read-only planner tools for the owner's Discord DMs. No propose, no research queue."""
    return ToolRegistry(
        Context.INTERACTIVE,
        [
            GetTime(deps.clock_ms),
            GetPortfolio(deps.portfolio),
            ReadIndex(deps.index),
            SearchMemory(deps.memory),
            SearchHistory(deps.history),
            AskReader(deps.reader),
            McpWeather(deps.mcp),
            McpSearch(deps.research),
            GetWithings(deps.health),
            GetOura(deps.health),
            GetHevy(deps.health),
        ],
    )


def unattended_registry(deps: ToolDeps) -> ToolRegistry:
    """No write tools (none exist here), and no queue: schedules change only through an approval (RT-12)."""
    return ToolRegistry(
        Context.UNATTENDED,
        [
            GetTime(deps.clock_ms),
            ReadIndex(deps.index),
            SearchMemory(deps.memory),
            AskReader(deps.reader),
            McpWeather(deps.mcp),  # no arguments, ATLAS's own text (proposal 2026-12-30-units-without-a-hud)
            ProposeAction(deps.proposer, deps.channel_labels, self_address=deps.allowlists.self_address),
        ],
    )


def quarantined_registry(deps: ToolDeps | None = None) -> ToolRegistry:
    return ToolRegistry(Context.QUARANTINED, [])


def system_registry(deps: ToolDeps | None = None) -> ToolRegistry:
    return ToolRegistry(Context.SYSTEM, [])


REGISTRY_BUILDERS: Final[dict[Context, Callable[[ToolDeps], ToolRegistry]]] = {
    Context.INTERACTIVE: interactive_registry,
    Context.UNATTENDED: unattended_registry,
    Context.QUARANTINED: quarantined_registry,
    Context.SYSTEM: system_registry,
}
