"""End-to-end tests for Claude Code -> Antigravity conversion and Node.js hook bridge."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ppsh.db import Fidelity, KnowledgeDB
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.parsers.claude_code import parse_claude_plugin
from ppsh.report import render_report
from ppsh.validator import validate_output

BELTLINE_DIR = Path("/home/antigravity/DioDiAltro/beltline")


def test_mini_plugin_conversion_and_bridge_smoke(tmp_path: Path) -> None:
    src = tmp_path / "mini-plugin"
    (src / ".claude-plugin").mkdir(parents=True)
    (src / "skills" / "hello").mkdir(parents=True)
    (src / "agents").mkdir(parents=True)
    (src / "hooks").mkdir(parents=True)
    (src / "scripts").mkdir(parents=True)

    (src / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "mini", "version": "0.1.0", "description": "Mini plugin"}),
        encoding="utf-8",
    )
    (src / "skills" / "hello" / "SKILL.md").write_text(
        "---\nname: hello\ndescription: Say hello\n---\nUse `Read` and `Bash` with `${CLAUDE_PLUGIN_ROOT}/scripts/guard.js`.\n",
        encoding="utf-8",
    )
    (src / "agents" / "helper.md").write_text(
        "---\nname: helper\ndescription: Helper\nmodel: haiku\neffort: low\ntools: Read, Bash\ndisallowedTools: Agent\n---\nHelp out.\n",
        encoding="utf-8",
    )
    (src / "scripts" / "guard.js").write_text(
        "const fs = require('fs');\n"
        "const inp = JSON.parse(fs.readFileSync(0, 'utf8'));\n"
        "if (inp.tool_input && inp.tool_input.command === 'rm -rf /') {\n"
        "  console.log(JSON.stringify({ hookSpecificOutput: { permissionDecision: 'deny', permissionDecisionReason: 'Dangerous!' } }));\n"
        "}\n",
        encoding="utf-8",
    )
    (src / "scripts" / "restore.js").write_text(
        "console.log(JSON.stringify({ hookSpecificOutput: { additionalContext: 'Restored context' } }));\n",
        encoding="utf-8",
    )
    (src / "hooks" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "Bash",
                            "hooks": [{"type": "command", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/guard.js"]}],
                        }
                    ],
                    "SessionStart": [
                        {
                            "hooks": [{"type": "command", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/restore.js"]}],
                        }
                    ],
                }
            }
        ),
        encoding="utf-8",
    )

    out = tmp_path / "mini-agy"
    ir = parse_claude_plugin(src)
    db = KnowledgeDB.default()
    conv = emit_antigravity(ir, db, out)
    checks = validate_output(out)
    report = render_report(ir, conv, checks)
    (out / "REPORT.md").write_text(report, encoding="utf-8")

    assert all(c.passed for c in checks)
    assert (out / "plugin.json").is_file()
    assert (out / "hooks.json").is_file()
    assert (out / "scripts" / "ppsh-hook-bridge.js").is_file()

    skill_text = (out / "skills" / "hello" / "SKILL.md").read_text(encoding="utf-8")
    assert "`view_file`" in skill_text
    assert "`run_command`" in skill_text
    assert "${PLUGIN_ROOT}" in skill_text

    agent_text = (out / "agents" / "helper.md").read_text(encoding="utf-8")
    assert "subagent: true" in agent_text
    assert "mainAgent: false" in agent_text
    assert "disallowedTools" not in agent_text

    node_bin = shutil.which("node")
    if node_bin:
        # Smoke test PreToolUse deny translation
        deny_proc = subprocess.run(
            [node_bin, str(out / "scripts" / "ppsh-hook-bridge.js"), "PreToolUse", "scripts/guard.js"],
            input=json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "rm -rf /"}}}),
            capture_output=True,
            text=True,
            check=True,
        )
        deny_out = json.loads(deny_proc.stdout.strip())
        assert deny_out == {"decision": "deny", "reason": "Dangerous!"}

        # Smoke test SessionStart injectSteps translation
        ctx_proc = subprocess.run(
            [node_bin, str(out / "scripts" / "ppsh-hook-bridge.js"), "SessionStart", "scripts/restore.js"],
            input=json.dumps({"cwd": str(out), "source": "startup"}),
            capture_output=True,
            text=True,
            check=True,
        )
        ctx_out = json.loads(ctx_proc.stdout.strip())
        assert ctx_out == {"injectSteps": [{"systemMessage": {"systemMessage": "Restored context"}}]}


@pytest.mark.skipif(not BELTLINE_DIR.is_dir(), reason="DioDiAltro/beltline not cloned locally")
def test_beltline_end_to_end(tmp_path: Path) -> None:
    ir = parse_claude_plugin(BELTLINE_DIR)
    assert ir.manifest.name == "beltline"
    assert len(ir.skills) == 9
    assert len(ir.agents) == 7
    assert any(h.event == "SubagentStop" for h in ir.hooks)

    out = tmp_path / "beltline-agy"
    db = KnowledgeDB.default()
    conv = emit_antigravity(ir, db, out)
    checks = validate_output(out)
    report = render_report(ir, conv, checks)
    (out / "REPORT.md").write_text(report, encoding="utf-8")

    assert all(c.passed for c in checks), f"Validation failed: {checks}"
    assert any(r.fidelity == Fidelity.MISSING and "SubagentStop" in r.source for r in conv.records)
    assert "✅ 100%" in report
    assert "🟡 ~50%" in report
    assert "🔴 0%" in report
    assert "SubagentStop" in report
    assert "effort" in report

    verify_md = (out / "skills" / "verify" / "SKILL.md").read_text(encoding="utf-8")
    assert "`inspector`" in verify_md
    assert "beltline:inspector" not in verify_md
    assert "`flash`" in verify_md

    recruit_md = (out / "skills" / "recruit" / "SKILL.md").read_text(encoding="utf-8")
    assert "`flash_lite`" in recruit_md
    assert "`pro`" in recruit_md
    assert "beltline:worker" not in recruit_md
