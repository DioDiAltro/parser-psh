"""Deterministic emitter for Cursor (.cursor/rules/*.mdc + .cursor/hooks.json)."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

from ppsh.db import EntryKind, Fidelity, KnowledgeDB
from ppsh.emitters.antigravity import ConversionRecord, ConversionResult
from ppsh.ir import PluginIR

_TOOL_BACKTICK_RE = re.compile(
    r"`(Read|Edit|MultiEdit|Write|Bash|PowerShell|Grep|Glob|Agent|Task|SendMessage|Skill|NotebookEdit)`"
)


def _rewrite_for_cursor(body: str, db: KnowledgeDB) -> str:
    out = body.replace("${CLAUDE_PLUGIN_ROOT}", ".").replace("$CLAUDE_PLUGIN_ROOT", ".")

    def _repl(m: re.Match[str]) -> str:
        res = db.resolve("claude-code", "cursor", EntryKind.TOOL, m.group(1))
        return f"`{res.target_command}`" if res.target_command else m.group(0)

    return _TOOL_BACKTICK_RE.sub(_repl, out)


def emit_cursor(
    ir: PluginIR,
    db: KnowledgeDB,
    output_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> ConversionResult:
    """Convert a PluginIR into a Cursor .cursor/ configuration."""
    result = ConversionResult(
        source_model=ir.source_model,
        target_model="cursor",
        output_dir=str(output_dir) if output_dir else None,
        dry_run=dry_run,
    )
    if not dry_run:
        if output_dir is None:
            raise ValueError("output_dir is required when dry_run=False")
        output_dir.mkdir(parents=True, exist_ok=True)

    source_root = Path(ir.source_root)

    # 1. Skills -> .cursor/rules/<skill>.mdc
    for skill in ir.skills:
        rewritten = _rewrite_for_cursor(skill.body, db)
        fm = {"description": skill.description, "alwaysApply": False}
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rel_target = f".cursor/rules/{skill.name}.mdc"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f"---\n{fm_yaml}\n---\n{rewritten.lstrip()}", encoding="utf-8")
        result.emitted_files.append(rel_target)
        result.records.append(
            ConversionRecord(
                category="skill",
                source=skill.path,
                target=rel_target,
                fidelity=Fidelity.PARTIAL,
                reason="Converted skill to Cursor .mdc rule (alwaysApply: false).",
                needs_llm=True,
            )
        )

    # 2. Rules -> .cursor/rules/<rule>.mdc
    for rule in ir.rules:
        rewritten = _rewrite_for_cursor(rule.content, db)
        fm = {"description": f"Rule: {rule.name}", "alwaysApply": True}
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rel_target = f".cursor/rules/{rule.name}.mdc"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f"---\n{fm_yaml}\n---\n{rewritten.lstrip()}", encoding="utf-8")
        result.emitted_files.append(rel_target)
        result.records.append(
            ConversionRecord(
                category="rule",
                source=rule.path,
                target=rel_target,
                fidelity=Fidelity.EXACT,
                reason="Converted rule to Cursor .mdc (alwaysApply: true).",
            )
        )

    # 3. Agents -> flagged as partial (.cursor/rules/ or subagent notes)
    for agent in ir.agents:
        result.records.append(
            ConversionRecord(
                category="agent",
                source=agent.path,
                target=None,
                fidelity=Fidelity.MISSING,
                reason="Cursor does not use Claude-style agents/*.md definitions directly.",
                needs_llm=True,
            )
        )

    # 4. Scripts
    for script in ir.scripts:
        if not dry_run and output_dir is not None:
            dst = output_dir / script.path
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_root / script.path, dst)
        result.emitted_files.append(script.path)
        result.records.append(
            ConversionRecord(
                category="script",
                source=script.path,
                target=script.path,
                fidelity=Fidelity.EXACT,
                reason="Copied script.",
            )
        )

    # 5. Hooks -> .cursor/hooks.json
    cursor_hooks: dict[str, list[dict[str, Any]]] = {}
    for rule in ir.hooks:
        ev_res = db.resolve(ir.source_model, "cursor", EntryKind.EVENT, rule.event)
        if ev_res.fidelity == Fidelity.MISSING or not ev_res.target_command:
            impacted = sorted(ir.graph.impacted_by(f"event:{rule.event}"))
            result.records.append(
                ConversionRecord(
                    category="hook",
                    source=f"hooks.json:{rule.event}",
                    target=None,
                    fidelity=Fidelity.MISSING,
                    reason=f"Cursor has no equivalent for '{rule.event}'.",
                    needs_llm=True,
                    impacted_nodes=impacted,
                )
            )
            continue

        for h in rule.handlers:
            cmd = h.script_path or f"{h.command} {' '.join(h.args)}".strip()
            cursor_hooks.setdefault(ev_res.target_command, []).append({"command": f"node {cmd}" if cmd.endswith(".js") else cmd})
        result.records.append(
            ConversionRecord(
                category="hook",
                source=f"hooks.json:{rule.event}",
                target=f".cursor/hooks.json:{ev_res.target_command}",
                fidelity=Fidelity.SHIM,
                reason="Mapped hook event to Cursor hooks.json.",
            )
        )

    if cursor_hooks:
        if not dry_run and output_dir is not None:
            h_dest = output_dir / ".cursor" / "hooks.json"
            h_dest.parent.mkdir(parents=True, exist_ok=True)
            h_dest.write_text(json.dumps({"version": 1, "hooks": cursor_hooks}, indent=2) + "\n", encoding="utf-8")
        result.emitted_files.append(".cursor/hooks.json")

    return result
