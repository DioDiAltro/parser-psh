"""Intermediate Representation (IR) models and lightweight in-memory DAG."""

from __future__ import annotations

from collections import deque
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class NodeKind(StrEnum):
    SKILL = "skill"
    AGENT = "agent"
    HOOK_EVENT = "hook_event"
    SCRIPT = "script"
    FILE = "file"
    FIELD = "field"
    RUNTIME_FEATURE = "runtime_feature"


class EdgeKind(StrEnum):
    INVOKES = "invokes"
    DELEGATES_TO = "delegates_to"
    TRIGGERS = "triggers"
    RUNS_SCRIPT = "runs_script"
    IMPORTS = "imports"
    READS_FIELD = "reads_field"
    PRODUCES = "produces"
    READS_FILE = "reads_file"
    DEPENDS_ON = "depends_on"


class DagNode(BaseModel):
    id: str
    kind: NodeKind
    label: str
    path: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class DagEdge(BaseModel):
    source: str
    target: str
    kind: EdgeKind
    metadata: dict[str, Any] = Field(default_factory=dict)


class DependencyGraph(BaseModel):
    """Lightweight in-memory directed graph for impact propagation and closure."""

    nodes: dict[str, DagNode] = Field(default_factory=dict)
    edges: list[DagEdge] = Field(default_factory=list)

    def add_node(
        self,
        node_id: str,
        kind: NodeKind,
        label: str,
        *,
        path: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> DagNode:
        if node_id not in self.nodes:
            self.nodes[node_id] = DagNode(
                id=node_id,
                kind=kind,
                label=label,
                path=path,
                metadata=metadata or {},
            )
        return self.nodes[node_id]

    def add_edge(
        self,
        source: str,
        target: str,
        kind: EdgeKind,
        *,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        edge = DagEdge(source=source, target=target, kind=kind, metadata=metadata or {})
        if edge not in self.edges:
            self.edges.append(edge)

    def outgoing(self, node_id: str) -> list[DagEdge]:
        return [e for e in self.edges if e.source == node_id]

    def incoming(self, node_id: str) -> list[DagEdge]:
        return [e for e in self.edges if e.target == node_id]

    def reachable_from(self, start_ids: list[str]) -> set[str]:
        """Forward BFS along outgoing edges (e.g., selective skill closure)."""
        visited: set[str] = set()
        queue: deque[str] = deque(start_ids)
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            for edge in self.outgoing(cur):
                if edge.target not in visited:
                    queue.append(edge.target)
        return visited

    def impacted_by(self, broken_node_id: str) -> set[str]:
        """Find all nodes impacted if `broken_node_id` is missing or broken.

        Walks both downstream dependents (incoming DEPENDS_ON/READS_FIELD/IMPORTS)
        and forward triggers/products so gap propagation surfaces the full chain.
        """
        visited: set[str] = set()
        queue: deque[str] = deque([broken_node_id])
        while queue:
            cur = queue.popleft()
            if cur in visited:
                continue
            visited.add(cur)
            # Anyone who depends on, imports, or reads `cur`
            for edge in self.incoming(cur):
                if edge.source not in visited:
                    queue.append(edge.source)
            # Anything triggered or produced by `cur`
            for edge in self.outgoing(cur):
                if edge.kind in {EdgeKind.TRIGGERS, EdgeKind.RUNS_SCRIPT, EdgeKind.PRODUCES}:
                    if edge.target not in visited:
                        queue.append(edge.target)
        visited.discard(broken_node_id)
        return visited


class PluginManifest(BaseModel):
    name: str
    display_name: str | None = None
    version: str = "0.0.0"
    description: str = ""
    author: dict[str, Any] | str | None = None
    repository: str | None = None
    license: str | None = None
    keywords: list[str] = Field(default_factory=list)
    extra: dict[str, Any] = Field(default_factory=dict)


class SkillIR(BaseModel):
    name: str
    description: str = ""
    path: str
    frontmatter: dict[str, Any] = Field(default_factory=dict)
    body: str = ""
    supporting_files: list[str] = Field(default_factory=list)
    referenced_tools: list[str] = Field(default_factory=list)
    referenced_agents: list[str] = Field(default_factory=list)
    referenced_scripts: list[str] = Field(default_factory=list)
    uses_plugin_root: bool = False


class AgentIR(BaseModel):
    name: str
    description: str = ""
    path: str
    model: str | None = None
    effort: str | None = None
    tools: list[str] = Field(default_factory=list)
    disallowed_tools: list[str] = Field(default_factory=list)
    frontmatter: dict[str, Any] = Field(default_factory=dict)
    body: str = ""
    referenced_skills: list[str] = Field(default_factory=list)
    referenced_scripts: list[str] = Field(default_factory=list)


class HookHandlerIR(BaseModel):
    type: str = "command"
    command: str
    args: list[str] = Field(default_factory=list)
    timeout: int | None = None
    script_path: str | None = None


class HookRuleIR(BaseModel):
    event: str
    matcher: str | None = None
    handlers: list[HookHandlerIR] = Field(default_factory=list)


class ScriptIR(BaseModel):
    path: str
    language: str = "unknown"  # "node" | "python" | "shell" | "unknown"
    imports: list[str] = Field(default_factory=list)
    reads_payload_fields: list[str] = Field(default_factory=list)
    data_files_read: list[str] = Field(default_factory=list)
    data_files_written: list[str] = Field(default_factory=list)
    uses_add_context: bool = False
    uses_deny: bool = False


class RuleIR(BaseModel):
    name: str
    path: str
    content: str = ""


class McpServerIR(BaseModel):
    name: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    url: str | None = None
    env: dict[str, str] = Field(default_factory=dict)


class PluginIR(BaseModel):
    source_model: str
    source_root: str
    manifest: PluginManifest
    skills: list[SkillIR] = Field(default_factory=list)
    agents: list[AgentIR] = Field(default_factory=list)
    hooks: list[HookRuleIR] = Field(default_factory=list)
    scripts: list[ScriptIR] = Field(default_factory=list)
    rules: list[RuleIR] = Field(default_factory=list)
    mcp_servers: list[McpServerIR] = Field(default_factory=list)
    graph: DependencyGraph = Field(default_factory=DependencyGraph)
