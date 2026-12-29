"""Deterministic emitter for Gemini CLI (GEMINI.md + gemini-extension.json + hooks/hooks.json)."""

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
_TIER_RE = re.compile(r"(?<!\w)(`?)(haiku|sonnet|opus|fable)\1(?!\w)")


def _rewrite_for_gemini(body: str, db: KnowledgeDB) -> str:
    out = body.replace("${CLAUDE_PLUGIN_ROOT}", "${extensionPath}").replace("$CLAUDE_PLUGIN_ROOT", "${extensionPath}")

    def _repl_tool(m: re.Match[str]) -> str:
        res = db.resolve("claude-code", "gemini-cli", EntryKind.TOOL, m.group(1))
        return f"`{res.target_command}`" if res.target_command else m.group(0)

    def _repl_tier(m: re.Match[str]) -> str:
        tick, tier = m.group(1), m.group(2)
        res = db.resolve("claude-code", "gemini-cli", EntryKind.MODEL_TIER, tier)
        return f"{tick}{res.target_command}{tick}" if res.target_command else m.group(0)

    out = _TOOL_BACKTICK_RE.sub(_repl_tool, out)
    out = _TIER_RE.sub(_repl_tier, out)
    return out


def emit_gemini_cli(
    ir: PluginIR,
    db: KnowledgeDB,
    output_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> ConversionResult:
    """Convert a PluginIR into a Gemini CLI extension package."""
    result = ConversionResult(
        source_model=ir.source_model,
        target_model="gemini-cli",
        output_dir=str(output_dir) if output_dir else None,
        dry_run=dry_run,
    )
    if not dry_run:
        if output_dir is None:
            raise ValueError("output_dir is required when dry_run=False")
        output_dir.mkdir(parents=True, exist_ok=True)

    source_root = Path(ir.source_root)

    # 1. gemini-extension.json
    ext_manifest = {
        "name": ir.manifest.name,
        "version": ir.manifest.version,
        "description": ir.manifest.description,
        "contextFileName": "GEMINI.md",
    }
    if not dry_run and output_dir is not None:
        (output_dir / "gemini-extension.json").write_text(
            json.dumps(ext_manifest, indent=2) + "\n", encoding="utf-8"
        )
    result.emitted_files.append("gemini-extension.json")
    result.records.append(
        ConversionRecord(
            category="manifest",
            source=".claude-plugin/plugin.json",
            target="gemini-extension.json",
            fidelity=Fidelity.EXACT,
            reason="Generated Gemini CLI extension manifest.",
        )
    )

    # 2. GEMINI.md
    gemini_lines = [
        f"# {ir.manifest.name}",
        "",
        ir.manifest.description or "Converted extension instructions for Gemini CLI.",
        "",
    ]
    for rule in ir.rules:
        gemini_lines.append(_rewrite_for_gemini(rule.content.strip(), db))
        gemini_lines.append("")
        result.records.append(
            ConversionRecord(
                category="rule",
                source=rule.path,
                target="GEMINI.md",
                fidelity=Fidelity.EXACT,
                reason="Merged rule into GEMINI.md.",
            )
        )
    if not dry_run and output_dir is not None:
        (output_dir / "GEMINI.md").write_text("\n".join(gemini_lines), encoding="utf-8")
    result.emitted_files.append("GEMINI.md")

    # 3. Skills -> skills/<name>/SKILL.md
    for skill in ir.skills:
        rewritten = _rewrite_for_gemini(skill.body, db)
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
                reason="Rewrote tools/tiers and extensionPath for Gemini CLI.",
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

    # 5. Hooks -> hooks/hooks.json (BeforeTool, AfterTool, SessionStart, SessionEnd)
    gem_hooks: dict[str, list[dict[str, Any]]] = {}
    for rule in ir.hooks:
        ev_res = db.resolve(ir.source_model, "gemini-cli", EntryKind.EVENT, rule.event)
        if ev_res.fidelity == Fidelity.MISSING or not ev_res.target_command:
            impacted = sorted(ir.graph.impacted_by(f"event:{rule.event}"))
            result.records.append(
                ConversionRecord(
                    category="hook",
                    source=f"hooks.json:{rule.event}",
                    target=None,
                    fidelity=Fidelity.MISSING,
                    reason=f"Gemini CLI has no equivalent for '{rule.event}'.",
                    needs_llm=True,
                    impacted_nodes=impacted,
                )
            )
            continue

        handlers_out: list[dict[str, Any]] = []
        for h in rule.handlers:
            cmd = h.script_path or f"{h.command} {' '.join(h.args)}".strip()
            handlers_out.append(
                {
                    "type": "command",
                    "command": f"node ${{extensionPath}}/{cmd}" if cmd.endswith(".js") else cmd,
                }
            )
        rule_obj: dict[str, Any] = {"hooks": handlers_out}
        if rule.matcher:
            parts = [p.strip() for p in rule.matcher.split("|") if p.strip()]
            mapped = []
            for p in parts:
                r = db.resolve("claude-code", "gemini-cli", EntryKind.TOOL, p)
                mapped.append(r.target_command or p)
            rule_obj["matcher"] = "|".join(dict.fromkeys(mapped))
        gem_hooks.setdefault(ev_res.target_command, []).append(rule_obj)
        result.records.append(
            ConversionRecord(
                category="hook",
                source=f"hooks.json:{rule.event}",
                target=f"hooks/hooks.json:{ev_res.target_command}",
                fidelity=Fidelity.SHIM,
                reason="Mapped hook event to Gemini CLI hooks.json.",
            )
        )

    if gem_hooks:
        if not dry_run and output_dir is not None:
            h_dest = output_dir / "hooks" / "hooks.json"
            h_dest.parent.mkdir(parents=True, exist_ok=True)
            h_dest.write_text(json.dumps({"hooks": gem_hooks}, indent=2) + "\n", encoding="utf-8")
        result.emitted_files.append("hooks/hooks.json")

    return result
