"""Deterministic emitter for OpenAI Codex CLI (AGENTS.md + .agents/skills/)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import yaml

from ppsh.db import EntryKind, Fidelity, KnowledgeDB
from ppsh.emitters.antigravity import ConversionRecord, ConversionResult
from ppsh.ir import PluginIR

_TOOL_BACKTICK_RE = re.compile(
    r"`(Read|Edit|MultiEdit|Write|Bash|PowerShell|Grep|Glob|Agent|Task|SendMessage|Skill|NotebookEdit)`"
)
_TIER_RE = re.compile(r"(?<!\w)(`?)(haiku|sonnet|opus|fable)\1(?!\w)")


def _rewrite_for_codex(body: str, db: KnowledgeDB) -> str:
    out = body.replace("${CLAUDE_PLUGIN_ROOT}", ".").replace("$CLAUDE_PLUGIN_ROOT", ".")

    def _repl_tool(m: re.Match[str]) -> str:
        res = db.resolve("claude-code", "codex", EntryKind.TOOL, m.group(1))
        return f"`{res.target_command}`" if res.target_command else m.group(0)

    def _repl_tier(m: re.Match[str]) -> str:
        tick, tier = m.group(1), m.group(2)
        res = db.resolve("claude-code", "codex", EntryKind.MODEL_TIER, tier)
        return f"{tick}{res.target_command}{tick}" if res.target_command else m.group(0)

    out = _TOOL_BACKTICK_RE.sub(_repl_tool, out)
    out = _TIER_RE.sub(_repl_tier, out)
    return out


def emit_codex(
    ir: PluginIR,
    db: KnowledgeDB,
    output_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> ConversionResult:
    """Convert a PluginIR into an OpenAI Codex CLI package."""
    result = ConversionResult(
        source_model=ir.source_model,
        target_model="codex",
        output_dir=str(output_dir) if output_dir else None,
        dry_run=dry_run,
    )
    if not dry_run:
        if output_dir is None:
            raise ValueError("output_dir is required when dry_run=False")
        output_dir.mkdir(parents=True, exist_ok=True)

    source_root = Path(ir.source_root)

    # 1. AGENTS.md aggregating overview + rules + subagent notes
    agents_md_lines = [
        f"# {ir.manifest.name}",
        "",
        ir.manifest.description or "Converted plugin instructions for Codex CLI.",
        "",
    ]
    if ir.rules:
        agents_md_lines.extend(["## Rules", ""])
        for rule in ir.rules:
            agents_md_lines.append(_rewrite_for_codex(rule.content.strip(), db))
            agents_md_lines.append("")
            result.records.append(
                ConversionRecord(
                    category="rule",
                    source=rule.path,
                    target="AGENTS.md",
                    fidelity=Fidelity.EXACT,
                    reason="Merged rule into AGENTS.md.",
                )
            )
    if ir.agents:
        agents_md_lines.extend(["## Subagents", ""])
        for agent in ir.agents:
            agents_md_lines.append(f"- **{agent.name}**: {agent.description}")
            result.records.append(
                ConversionRecord(
                    category="agent",
                    source=agent.path,
                    target="AGENTS.md",
                    fidelity=Fidelity.PARTIAL,
                    reason="Summarized subagent role in AGENTS.md (use spawn_agent).",
                    needs_llm=True,
                )
            )
        agents_md_lines.append("")

    if not dry_run and output_dir is not None:
        (output_dir / "AGENTS.md").write_text("\n".join(agents_md_lines), encoding="utf-8")
    result.emitted_files.append("AGENTS.md")

    # 2. Skills -> .agents/skills/<name>/SKILL.md
    for skill in ir.skills:
        rewritten = _rewrite_for_codex(skill.body, db)
        fm = {"name": skill.name, "description": skill.description}
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        rel_target = f".agents/skills/{skill.name}/SKILL.md"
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
                reason="Rewrote tools/tiers for Codex (.agents/skills/).",
                needs_llm=True,
            )
        )

    # 3. Scripts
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

    # 4. Hooks -> Codex CLI has no Claude-style runtime hook events
    for rule in ir.hooks:
        impacted = sorted(ir.graph.impacted_by(f"event:{rule.event}"))
        result.records.append(
            ConversionRecord(
                category="hook",
                source=f"hooks.json:{rule.event}",
                target=None,
                fidelity=Fidelity.MISSING,
                reason="Codex CLI does not support Claude-style runtime hook events.",
                needs_llm=True,
                impacted_nodes=impacted,
            )
        )

    return result
