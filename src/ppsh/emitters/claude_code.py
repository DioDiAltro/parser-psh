"""Deterministic emitter for Claude Code target plugins (bidirectional support)."""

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

_AGY_TOOL_BACKTICK_RE = re.compile(
    r"`(view_file|read_file|replace_file_content|edit_file|write_to_file|write_file|run_command|grep_search|find_by_name|invoke_subagent|send_message|lookup_skill)`"
)


def _rewrite_for_claude(body: str, db: KnowledgeDB) -> str:
    out = body.replace("${PLUGIN_ROOT}", "${CLAUDE_PLUGIN_ROOT}").replace("$PLUGIN_ROOT", "$CLAUDE_PLUGIN_ROOT")

    def _repl(m: re.Match[str]) -> str:
        res = db.resolve("antigravity", "claude-code", EntryKind.TOOL, m.group(1))
        return f"`{res.target_command}`" if res.target_command else m.group(0)

    return _AGY_TOOL_BACKTICK_RE.sub(_repl, out)


def emit_claude_code(
    ir: PluginIR,
    db: KnowledgeDB,
    output_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> ConversionResult:
    """Convert a PluginIR into a Claude Code plugin package."""
    result = ConversionResult(
        source_model=ir.source_model,
        target_model="claude-code",
        output_dir=str(output_dir) if output_dir else None,
        dry_run=dry_run,
    )
    if not dry_run:
        if output_dir is None:
            raise ValueError("output_dir is required when dry_run=False")
        output_dir.mkdir(parents=True, exist_ok=True)

    source_root = Path(ir.source_root)

    # 1. Manifest -> .claude-plugin/plugin.json
    manifest_payload: dict[str, Any] = {
        "name": ir.manifest.name,
        "version": ir.manifest.version,
        "description": ir.manifest.description,
    }
    if ir.manifest.display_name:
        manifest_payload["displayName"] = ir.manifest.display_name
    if ir.manifest.author:
        manifest_payload["author"] = ir.manifest.author
    if ir.manifest.repository:
        manifest_payload["repository"] = ir.manifest.repository
    if ir.manifest.license:
        manifest_payload["license"] = ir.manifest.license
    if ir.manifest.keywords:
        manifest_payload["keywords"] = ir.manifest.keywords
    manifest_payload.update(ir.manifest.extra)

    if not dry_run and output_dir is not None:
        m_dest = output_dir / ".claude-plugin" / "plugin.json"
        m_dest.parent.mkdir(parents=True, exist_ok=True)
        m_dest.write_text(json.dumps(manifest_payload, indent=2) + "\n", encoding="utf-8")
    result.emitted_files.append(".claude-plugin/plugin.json")
    result.records.append(
        ConversionRecord(
            category="manifest",
            source="plugin.json",
            target=".claude-plugin/plugin.json",
            fidelity=Fidelity.EXACT,
            reason="Placed manifest in .claude-plugin/plugin.json.",
        )
    )

    # 2. Skills
    for skill in ir.skills:
        rewritten = _rewrite_for_claude(skill.body, db)
        fm = {"name": skill.name, "description": skill.description}
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rel_target = f"skills/{skill.name}/SKILL.md"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f"---\n{fm_yaml}\n---\n{rewritten.lstrip()}", encoding="utf-8")
            for sup in skill.supporting_files:
                sup_dest = output_dir / sup
                sup_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_root / sup, sup_dest)
        result.emitted_files.append(rel_target)
        result.emitted_files.extend(skill.supporting_files)
        result.records.append(
            ConversionRecord(
                category="skill",
                source=skill.path,
                target=rel_target,
                fidelity=Fidelity.PARTIAL,
                reason="Rewrote tool names and PLUGIN_ROOT for Claude Code.",
                needs_llm=True,
            )
        )

    # 3. Agents
    for agent in ir.agents:
        mapped_tools: list[str] = []
        for t in agent.tools:
            if t == "manage_task":
                continue
            res = db.resolve("antigravity", "claude-code", EntryKind.TOOL, t)
            tgt = res.target_command or t
            if tgt not in mapped_tools:
                mapped_tools.append(tgt)
        fm = {
            "name": agent.name,
            "description": agent.description,
            "tools": ", ".join(mapped_tools),
        }
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rewritten = _rewrite_for_claude(agent.body, db)
        rel_target = f"agents/{agent.name}.md"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(f"---\n{fm_yaml}\n---\n{rewritten.lstrip()}", encoding="utf-8")
        result.emitted_files.append(rel_target)
        result.records.append(
            ConversionRecord(
                category="agent",
                source=agent.path,
                target=rel_target,
                fidelity=Fidelity.PARTIAL,
                reason=f"Mapped tools={mapped_tools}; stripped subagent/mainAgent flags.",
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

    # 5. Hooks -> hooks/hooks.json
    claude_hooks: dict[str, list[dict[str, Any]]] = {}
    for rule in ir.hooks:
        if rule.event in {"PreInvocation", "PostInvocation"}:
            result.records.append(
                ConversionRecord(
                    category="hook",
                    source=f"hooks.json:{rule.event}",
                    target=None,
                    fidelity=Fidelity.MISSING,
                    reason=f"Claude Code has no {rule.event} event.",
                    needs_llm=True,
                )
            )
            continue

        mapped_matcher = None
        if rule.matcher:
            parts = [p.strip() for p in rule.matcher.split("|") if p.strip()]
            mapped_parts = []
            for p in parts:
                res = db.resolve("antigravity", "claude-code", EntryKind.TOOL, p)
                mapped_parts.append(res.target_command or p)
            mapped_matcher = "|".join(dict.fromkeys(mapped_parts))

        handlers_out: list[dict[str, Any]] = []
        for h in rule.handlers:
            if h.script_path:
                handlers_out.append(
                    {
                        "type": "command",
                        "command": "node",
                        "args": [f"${{CLAUDE_PLUGIN_ROOT}}/{h.script_path}"],
                        **({"timeout": h.timeout} if h.timeout is not None else {}),
                    }
                )
            else:
                handlers_out.append(
                    {
                        "type": h.type,
                        "command": h.command,
                        **({"args": h.args} if h.args else {}),
                        **({"timeout": h.timeout} if h.timeout is not None else {}),
                    }
                )
        rule_obj: dict[str, Any] = {"hooks": handlers_out}
        if mapped_matcher:
            rule_obj["matcher"] = mapped_matcher
        claude_hooks.setdefault(rule.event, []).append(rule_obj)
        result.records.append(
            ConversionRecord(
                category="hook",
                source=f"hooks.json:{rule.event}",
                target=f"hooks/hooks.json:{rule.event}",
                fidelity=Fidelity.SHIM,
                reason="Converted to Claude Code hooks/hooks.json format.",
            )
        )

    if claude_hooks:
        if not dry_run and output_dir is not None:
            h_dest = output_dir / "hooks" / "hooks.json"
            h_dest.parent.mkdir(parents=True, exist_ok=True)
            h_dest.write_text(json.dumps({"hooks": claude_hooks}, indent=2) + "\n", encoding="utf-8")
        result.emitted_files.append("hooks/hooks.json")

    return result
