"""Tests for KnowledgeDB loading and two-phase lookup."""

from ppsh.db import EntryKind, Fidelity, KnowledgeDB


def test_default_db_loads_both_models() -> None:
    db = KnowledgeDB.default()
    models = db.list_models()
    assert "claude-code" in models
    assert "antigravity" in models


def test_exact_canonical_tool_and_tier_mapping() -> None:
    db = KnowledgeDB.default()

    res_read = db.resolve("claude", "antigravity", EntryKind.TOOL, "Read")
    assert res_read.fidelity == Fidelity.EXACT
    assert res_read.target_command == "view_file"
    assert res_read.matched_via == "canonical"

    res_tier = db.resolve("claude-code", "agy", EntryKind.MODEL_TIER, "haiku")
    assert res_tier.fidelity == Fidelity.EXACT
    assert res_tier.target_command == "flash_lite"


def test_alias_resolution() -> None:
    db = KnowledgeDB.default()

    res_multiedit = db.resolve("claude", "antigravity", EntryKind.TOOL, "MultiEdit")
    assert res_multiedit.fidelity == Fidelity.EXACT
    assert res_multiedit.target_command == "replace_file_content"

    res_task = db.resolve("claude", "antigravity", EntryKind.TOOL, "Task")
    assert res_task.fidelity == Fidelity.EXACT
    assert res_task.target_command == "invoke_subagent"


def test_shim_and_partial_mappings() -> None:
    db = KnowledgeDB.default()

    res_pre = db.resolve("claude", "antigravity", EntryKind.EVENT, "PreToolUse")
    assert res_pre.fidelity == Fidelity.SHIM
    assert res_pre.target_command == "PreToolUse"

    res_cmd = db.resolve("claude", "antigravity", EntryKind.FIELD, "tool_input.command")
    assert res_cmd.fidelity == Fidelity.SHIM
    assert res_cmd.target_command == "toolCall.args.CommandLine"

    res_post = db.resolve("claude", "antigravity", EntryKind.EVENT, "PostToolUse")
    assert res_post.fidelity == Fidelity.PARTIAL
    assert res_post.target_command == "PostToolUse"


def test_semantic_fallback_for_subagent_stop() -> None:
    db = KnowledgeDB.default()

    res = db.resolve("claude", "antigravity", EntryKind.EVENT, "SubagentStop", min_semantic_score=0.25)
    assert res.fidelity == Fidelity.INFERRED
    assert res.matched_via == "description"
    assert res.target_command == "Stop"
    assert res.confidence >= 0.25


def test_missing_claude_specific_fields() -> None:
    db = KnowledgeDB.default()

    res_agent_type = db.resolve("claude", "antigravity", EntryKind.FIELD, "agent_type")
    assert res_agent_type.fidelity == Fidelity.MISSING
    assert res_agent_type.target_command is None

    res_transcript = db.resolve("claude", "antigravity", EntryKind.FIELD, "transcript_path")
    assert res_transcript.fidelity == Fidelity.MISSING
    assert res_transcript.target_command is None
