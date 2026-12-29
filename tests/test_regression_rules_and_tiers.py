"""Regression tests for rules/ emission and standalone (unbackticked) model tiers."""

from __future__ import annotations

import json
from pathlib import Path

from ppsh.db import KnowledgeDB
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.parsers.claude_code import parse_claude_plugin


def test_rules_emitted_and_standalone_tiers_rewritten(tmp_path: Path) -> None:
    src = tmp_path / "audit-mini"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / "skills" / "deep-review").mkdir(parents=True)
    (src / "agents").mkdir(parents=True)
    (src / "rules").mkdir(parents=True)

    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "audit-mini", "version": "0.1.0"}), encoding="utf-8"
    )
    (src / "rules" / "audit-style.md").write_text(
        "# Audit Style\nUse `${CLAUDE_PLUGIN_ROOT}/scripts/scan.js`.\n", encoding="utf-8"
    )
    (src / "agents" / "scout.md").write_text(
        "---\nname: scout\ndescription: Scout\ntools: Read\n---\nScout.\n", encoding="utf-8"
    )
    (src / "skills" / "deep-review" / "SKILL.md").write_text(
        "---\nname: deep-review\ndescription: Review\n---\n"
        "1. Read `${CLAUDE_PLUGIN_ROOT}/rules/audit-style.md`.\n"
        "2. Call `Agent` with `audit-mini:scout` (haiku, effort low) or (sonnet, effort medium).\n",
        encoding="utf-8",
    )

    out = tmp_path / "audit-mini-agy"
    ir = parse_claude_plugin(src)
    conv = emit_antigravity(ir, KnowledgeDB.default(), out)

    rule_out = out / "rules" / "audit-style.md"
    assert rule_out.is_file()
    assert "${PLUGIN_ROOT}/scripts/scan.js" in rule_out.read_text(encoding="utf-8")
    assert "rules/audit-style.md" in conv.emitted_files

    skill_out = (out / "skills" / "deep-review" / "SKILL.md").read_text(encoding="utf-8")
    assert "(flash_lite, effort low)" in skill_out
    assert "(flash, effort medium)" in skill_out
    assert "`scout`" in skill_out
    assert "audit-mini:scout" not in skill_out
