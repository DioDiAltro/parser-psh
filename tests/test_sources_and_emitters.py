"""Tests for GitHub source resolution and cursor/codex/gemini-cli emitters."""

from __future__ import annotations

import json
from pathlib import Path

from ppsh.db import Fidelity, KnowledgeDB
from ppsh.emitters.codex import emit_codex
from ppsh.emitters.cursor import emit_cursor
from ppsh.emitters.gemini_cli import emit_gemini_cli
from ppsh.parsers.claude_code import parse_claude_plugin
from ppsh.sources import parse_github_slug, resolve_plugin_source


def _make_sample_plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / "skills" / "scan").mkdir(parents=True)
    (root / "agents").mkdir(parents=True)
    (root / "rules").mkdir(parents=True)
    (root / "hooks").mkdir(parents=True)
    (root / "scripts").mkdir(parents=True)

    (root / ".claude-plugin" / "plugin.json").write_text(
        json.dumps({"name": "sample", "version": "0.1.0", "description": "Sample plugin"}),
        encoding="utf-8",
    )
    (root / "rules" / "style.md").write_text("# Style\nAlways check errors.\n", encoding="utf-8")
    (root / "agents" / "scout.md").write_text(
        "---\nname: scout\ndescription: Read-only scout\ntools: Read\n---\nMap code.\n",
        encoding="utf-8",
    )
    (root / "skills" / "scan" / "SKILL.md").write_text(
        "---\nname: scan\ndescription: Scan repo\n---\nRun `Bash` and `Read` with haiku.\n",
        encoding="utf-8",
    )
    (root / "scripts" / "guard.js").write_text("console.log('ok');\n", encoding="utf-8")
    (root / "hooks" / "hooks.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {"matcher": "Bash", "hooks": [{"type": "command", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/guard.js"]}]}
                    ],
                    "SessionStart": [
                        {"hooks": [{"type": "command", "command": "node", "args": ["${CLAUDE_PLUGIN_ROOT}/scripts/guard.js"]}]}
                    ],
                }
            }
        ),
        encoding="utf-8",
    )
    return root


def test_parse_github_slug_and_local_resolve(tmp_path: Path) -> None:
    assert parse_github_slug("DioDiAltro/beltline") == "DioDiAltro/beltline"
    assert parse_github_slug("https://github.com/DioDiAltro/beltline.git") == "DioDiAltro/beltline"
    assert parse_github_slug("/nonexistent/abs/path") is None

    with resolve_plugin_source(str(tmp_path)) as resolved:
        assert resolved == tmp_path.resolve()


def test_cursor_codex_and_gemini_emitters(tmp_path: Path) -> None:
    src = _make_sample_plugin(tmp_path / "src")
    ir = parse_claude_plugin(src)
    db = KnowledgeDB.default()

    # Cursor
    cur_out = tmp_path / "out-cursor"
    cur_res = emit_cursor(ir, db, cur_out)
    assert (cur_out / ".cursor" / "rules" / "scan.mdc").is_file()
    assert (cur_out / ".cursor" / "rules" / "style.mdc").is_file()
    assert (cur_out / ".cursor" / "hooks.json").is_file()
    assert "`run_terminal_cmd`" in (cur_out / ".cursor" / "rules" / "scan.mdc").read_text(encoding="utf-8")
    assert any(r.fidelity == Fidelity.MISSING and "SessionStart" in r.source for r in cur_res.records)

    # Codex
    cdx_out = tmp_path / "out-codex"
    cdx_res = emit_codex(ir, db, cdx_out)
    assert (cdx_out / "AGENTS.md").is_file()
    skill_cdx = (cdx_out / ".agents" / "skills" / "scan" / "SKILL.md").read_text(encoding="utf-8")
    assert "`shell`" in skill_cdx
    assert "o4-mini" in skill_cdx
    assert any(r.fidelity == Fidelity.MISSING and r.category == "hook" for r in cdx_res.records)

    # Gemini CLI
    gem_out = tmp_path / "out-gemini"
    emit_gemini_cli(ir, db, gem_out)
    assert (gem_out / "gemini-extension.json").is_file()
    assert (gem_out / "GEMINI.md").is_file()
    assert (gem_out / "hooks" / "hooks.json").is_file()
    skill_gem = (gem_out / "skills" / "scan" / "SKILL.md").read_text(encoding="utf-8")
    assert "`run_shell_command`" in skill_gem
    assert "gemini-2.5-flash-lite" in skill_gem
    hooks_gem = json.loads((gem_out / "hooks" / "hooks.json").read_text(encoding="utf-8"))
    assert "BeforeTool" in hooks_gem["hooks"]
    assert "SessionStart" in hooks_gem["hooks"]
