"""Tests for v0.3: multi-harness DB, selective skill extraction, and bidirectional conversion."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ppsh.db import EntryKind, Fidelity, KnowledgeDB
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.emitters.claude_code import emit_claude_code
from ppsh.parsers.antigravity import parse_antigravity_plugin
from ppsh.parsers.claude_code import parse_claude_plugin

BELTLINE_DIR = Path("/home/antigravity/DioDiAltro/beltline")


def test_multi_harness_db_mappings() -> None:
    db = KnowledgeDB.default()
    models = db.list_models()
    assert {"antigravity", "claude-code", "codex", "cursor", "gemini-cli"}.issubset(set(models))

    res_codex = db.resolve("claude", "codex", EntryKind.TOOL, "Edit")
    assert res_codex.fidelity == Fidelity.EXACT
    assert res_codex.target_command == "apply_patch"

    res_cursor = db.resolve("claude", "cursor", EntryKind.TOOL, "Bash")
    assert res_cursor.fidelity == Fidelity.EXACT
    assert res_cursor.target_command == "run_terminal_cmd"

    res_gemini = db.resolve("claude", "gemini", EntryKind.EVENT, "PreToolUse")
    assert res_gemini.fidelity == Fidelity.SHIM
    assert res_gemini.target_command == "BeforeTool"

    res_tier = db.resolve("claude", "codex", EntryKind.MODEL_TIER, "opus")
    assert res_tier.fidelity == Fidelity.EXACT
    assert res_tier.target_command == "o3"


@pytest.mark.skipif(not BELTLINE_DIR.is_dir(), reason="DioDiAltro/beltline not cloned locally")
def test_selective_skill_extraction_on_beltline(tmp_path: Path) -> None:
    ir = parse_claude_plugin(BELTLINE_DIR)
    sliced = ir.slice_for_skills(["verify"])

    assert [s.name for s in sliced.skills] == ["verify"]
    agent_names = {a.name for a in sliced.agents}
    assert {"inspector", "scout", "reviewer"}.issubset(agent_names)
    assert "worker" not in agent_names
    script_paths = {s.path for s in sliced.scripts}
    assert "scripts/bite.js" in script_paths
    assert "scripts/worktree.js" not in script_paths

    out = tmp_path / "verify-only"
    conv = emit_antigravity(sliced, KnowledgeDB.default(), out)
    assert (out / "skills" / "verify" / "SKILL.md").is_file()
    assert not (out / "skills" / "capo").exists()
    assert not (out / "scripts" / "worktree.js").exists()
    assert "scripts/bite.js" in conv.emitted_files


def test_bidirectional_roundtrip_claude_agy_claude(tmp_path: Path) -> None:
    src = tmp_path / "src-claude"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / "skills" / "demo").mkdir(parents=True)
    (src / "agents").mkdir(parents=True)
    (src / "hooks").mkdir(parents=True)
    (src / "scripts").mkdir(parents=True)

    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "demo", "version": "1.0.0"}), encoding="utf-8"
    )
    (src / "skills" / "demo" / "SKILL.md").write_text(
        "---\nname: demo\ndescription: Demo skill\n---\nUse `Read` and `Bash`.\n", encoding="utf-8"
    )
    (src / "agents" / "runner.md").write_text(
        "---\nname: runner\ndescription: Runner\ntools: Read, Bash\n---\nRun.\n", encoding="utf-8"
    )
    (src / "scripts" / "check.js").write_text("console.log('ok');\n", encoding="utf-8")
    (src / "hooks" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/check.js"]}]}
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    db = KnowledgeDB.default()
    agy_dir = tmp_path / "mid-agy"
    emit_antigravity(parse_claude_plugin(src), db, agy_dir)

    agy_ir = parse_antigravity_plugin(agy_dir)
    assert agy_ir.source_model == "antigravity"
    assert len(agy_ir.skills) == 1
    assert len(agy_ir.agents) == 1

    back_dir = tmp_path / "back-claude"
    emit_claude_code(agy_ir, db, back_dir)

    assert (back_dir / ".claude-plugin" / "plugin.json").is_file()
    assert (back_dir / "hooks" / "hooks.json").is_file()
    skill_back = (back_dir / "skills" / "demo" / "SKILL.md").read_text(encoding="utf-8")
    assert "`Read`" in skill_back
    assert "`run_command`" not in skill_back
    agent_back = (back_dir / "agents" / "runner.md").read_text(encoding="utf-8")
    assert "subagent:" not in agent_back
    assert "Read" in agent_back
