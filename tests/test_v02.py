"""Tests for v0.2 features: --emit-tasks, --llm / --fill-missing [AI-DRAFT], and db promote."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from ppsh.db import EntryKind, Fidelity, KnowledgeDB, promote_from_report, promote_mapping
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.llm import apply_llm_adaptations, build_task_queue, write_task_queue
from ppsh.parsers.claude_code import parse_claude_plugin


class _FakeLLMClient:
    def complete(self, system_prompt: str, user_prompt: str) -> str:
        if "Missing feature" in user_prompt:
            return "# Workaround for SubagentStop\n\nVerify subagent outputs explicitly in the orchestrator skill."
        return "---\nname: hello\ndescription: Say hello\n---\nAdapted body for Antigravity.\n"


def _make_mini_plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "skills" / "hello").mkdir(parents=True)
    (root / "hooks").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "mini", "version": "0.1.0"}), encoding="utf-8"
    )
    (root / "skills" / "hello" / "SKILL.md").write_text(
        "---\nname: hello\ndescription: Say hello\n---\nRun `Bash` via `${CLAUDE_PLUGIN_ROOT}/scripts/x.js`.\n",
        encoding="utf-8",
    )
    (root / "hooks" / "hooks.json").write_text(
        json.dumps({"hooks": {"SubagentStop": [{"hooks": [{"type": "command", "command": "node", "args": ["scripts/done.js"]}]}]}}),
        encoding="utf-8",
    )
    return root


def test_emit_tasks_and_llm_ai_draft(tmp_path: Path) -> None:
    src = _make_mini_plugin(tmp_path / "src")
    out = tmp_path / "out"

    ir = parse_claude_plugin(src)
    db = KnowledgeDB.default()
    conv = emit_antigravity(ir, db, out)

    queue = build_task_queue(ir, conv)
    tasks_file = write_task_queue(queue, out / "ppsh-tasks.json")
    assert tasks_file.is_file()
    loaded_q = json.loads(tasks_file.read_text(encoding="utf-8"))
    assert loaded_q["plugin"] == "mini"
    assert len(loaded_q["tasks"]) >= 2

    drafts = apply_llm_adaptations(ir, conv, out, _FakeLLMClient(), fill_missing=True)
    assert any("[AI-DRAFT]" in d.reason for d in drafts)
    skill_text = (out / "skills" / "hello" / "SKILL.md").read_text(encoding="utf-8")
    assert "[AI-DRAFT]" in skill_text
    workaround_file = out / "workarounds" / "hooks.json-SubagentStop.md"
    assert workaround_file.is_file()
    assert "[AI-DRAFT]" in workaround_file.read_text(encoding="utf-8")


def test_db_promote_from_report_and_direct(tmp_path: Path) -> None:
    db_copy = tmp_path / "models"
    shutil.copytree(KnowledgeDB.default_models_dir(), db_copy)

    # Direct promotion of a new/inferred mapping
    key = promote_mapping(db_copy, "claude-code", "antigravity", EntryKind.TOOL, "CustomTool", "custom_tool")
    assert key == "promoted.tool.customtool"

    reloaded = KnowledgeDB.load_dir(db_copy)
    res = reloaded.resolve("claude", "antigravity", EntryKind.TOOL, "CustomTool")
    assert res.fidelity == Fidelity.EXACT
    assert res.target_command == "custom_tool"

    # Promotion parsed from REPORT.md
    report = tmp_path / "REPORT.md"
    report.write_text(
        "# Compatibility Report — `demo` (`claude-code` → `antigravity`)\n\n"
        "- **[event]** `SubagentStop` → `Stop` (`inferred`): Semantic fallback\n",
        encoding="utf-8",
    )
    promoted = promote_from_report(report, db_copy)
    assert len(promoted) == 1

    reloaded2 = KnowledgeDB.load_dir(db_copy)
    res2 = reloaded2.resolve("claude", "antigravity", EntryKind.EVENT, "SubagentStop")
    assert res2.matched_via == "canonical"
    assert res2.target_command == "Stop"
