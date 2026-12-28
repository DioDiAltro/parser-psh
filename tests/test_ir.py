"""Tests for IR models and DependencyGraph DAG operations."""

from ppsh.ir import (
    DependencyGraph,
    EdgeKind,
    NodeKind,
    PluginIR,
    PluginManifest,
)


def test_dag_impact_propagation_and_selective_closure() -> None:
    g = DependencyGraph()
    g.add_node("event:SubagentStop", NodeKind.HOOK_EVENT, "SubagentStop")
    g.add_node("script:cost-meter", NodeKind.SCRIPT, "scripts/cost-meter.js", path="scripts/cost-meter.js")
    g.add_node("file:costs.jsonl", NodeKind.FILE, "costs.jsonl")
    g.add_node("script:costs", NodeKind.SCRIPT, "scripts/costs.js", path="scripts/costs.js")
    g.add_node("skill:lessons", NodeKind.SKILL, "lessons", path="skills/lessons/SKILL.md")

    g.add_node("skill:verify", NodeKind.SKILL, "verify", path="skills/verify/SKILL.md")
    g.add_node("agent:inspector", NodeKind.AGENT, "inspector", path="agents/inspector.md")
    g.add_node("script:bite", NodeKind.SCRIPT, "scripts/bite.js", path="scripts/bite.js")
    g.add_node("script:worktree", NodeKind.SCRIPT, "scripts/worktree.js", path="scripts/worktree.js")

    g.add_edge("event:SubagentStop", "script:cost-meter", EdgeKind.TRIGGERS)
    g.add_edge("script:cost-meter", "file:costs.jsonl", EdgeKind.PRODUCES)
    g.add_edge("script:costs", "file:costs.jsonl", EdgeKind.READS_FILE)
    g.add_edge("skill:lessons", "script:costs", EdgeKind.RUNS_SCRIPT)

    g.add_edge("skill:verify", "agent:inspector", EdgeKind.DELEGATES_TO)
    g.add_edge("skill:verify", "script:bite", EdgeKind.RUNS_SCRIPT)

    # Impact propagation from missing SubagentStop
    impacted = g.impacted_by("event:SubagentStop")
    assert impacted == {
        "script:cost-meter",
        "file:costs.jsonl",
        "script:costs",
        "skill:lessons",
    }

    # Selective closure for verify excludes unrelated worktree script
    closure = g.reachable_from(["skill:verify"])
    assert closure == {"skill:verify", "agent:inspector", "script:bite"}
    assert "script:worktree" not in closure


def test_plugin_ir_construction() -> None:
    ir = PluginIR(
        source_model="claude-code",
        source_root="/tmp/beltline",
        manifest=PluginManifest(name="beltline", version="0.3.1"),
    )
    assert ir.manifest.name == "beltline"
    assert ir.skills == []
    assert ir.graph.nodes == {}
