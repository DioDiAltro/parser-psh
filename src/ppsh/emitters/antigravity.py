"""Deterministic emitter for Antigravity target plugins."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from ppsh.db import EntryKind, Fidelity, KnowledgeDB
from ppsh.ir import PluginIR


class ConversionRecord(BaseModel):
    category: str  # "manifest" | "skill" | "agent" | "hook" | "script" | "field" | "rule" | "mcp"
    source: str
    target: str | None = None
    fidelity: Fidelity
    reason: str = ""
    needs_llm: bool = False
    impacted_nodes: list[str] = Field(default_factory=list)


class ConversionResult(BaseModel):
    source_model: str
    target_model: str = "antigravity"
    output_dir: str | None = None
    dry_run: bool = False
    records: list[ConversionRecord] = Field(default_factory=list)
    emitted_files: list[str] = Field(default_factory=list)
    needs_llm_tasks: list[dict[str, str]] = Field(default_factory=list)


_TOOL_BACKTICK_RE = re.compile(
    r"`(Read|Edit|MultiEdit|Write|Bash|PowerShell|Grep|Glob|Agent|Task|SendMessage|Skill|NotebookEdit)`"
)
_TIER_RE = re.compile(r"(?<!\w)(`?)(haiku|sonnet|opus|fable)\1(?!\w)")
_EFFORT_RE = re.compile(r"(?:\beffort\b|`(?:low|medium|high|max)`)", re.IGNORECASE)


def _shim_template_path() -> Path:
    return Path(__file__).resolve().parents[1] / "shims" / "templates" / "hook-bridge-node.js"


def _rewrite_skill_body(
    body: str,
    db: KnowledgeDB,
    *,
    plugin_name: str = "",
    agent_names: set[str] | None = None,
) -> tuple[str, list[str]]:
    notes: list[str] = []
    out = body.replace("${CLAUDE_PLUGIN_ROOT}", "${PLUGIN_ROOT}").replace("$CLAUDE_PLUGIN_ROOT", "$PLUGIN_ROOT")

    def _replace_tool(m: re.Match[str]) -> str:
        tool_name = m.group(1)
        res = db.resolve("claude-code", "antigravity", EntryKind.TOOL, tool_name)
        if res.target_command:
            return f"`{res.target_command}`"
        return m.group(0)

    out_new = _TOOL_BACKTICK_RE.sub(_replace_tool, out)
    if out_new != out:
        notes.append("Rewrote backticked tool names")
    out = out_new

    fable_fallback = False

    def _replace_tier(m: re.Match[str]) -> str:
        nonlocal fable_fallback
        tick, tier = m.group(1), m.group(2)
        res = db.resolve("claude-code", "antigravity", EntryKind.MODEL_TIER, tier)
        if res.target_command:
            return f"{tick}{res.target_command}{tick}"
        if tier == "fable":
            fable_fallback = True
            return f"{tick}pro{tick}"
        return m.group(0)

    out_tiers = _TIER_RE.sub(_replace_tier, out)
    if out_tiers != out:
        msg = "Rewrote model tiers (haiku/sonnet/opus -> flash_lite/flash/pro)"
        if fable_fallback:
            msg += "; 'fable' mapped to 'pro'"
        notes.append(msg)
    out = out_tiers

    if plugin_name and agent_names:
        escaped_plugin = re.escape(plugin_name)
        escaped_agents = "|".join(re.escape(a) for a in sorted(agent_names, key=len, reverse=True))
        agent_ref_re = re.compile(rf"\b{escaped_plugin}:({escaped_agents})\b")
        out_agents = agent_ref_re.sub(r"\1", out)
        if out_agents != out:
            notes.append(f"Stripped '{plugin_name}:' prefix from subagent references")
        out = out_agents

    if _EFFORT_RE.search(out):
        notes.append("Uses 'effort' (low/medium/high/max), which has no separate parameter in Antigravity invoke_subagent")

    if "cd " in out and "&&" in out:
        notes.append("Contains 'cd ... && ...' shell pattern; verify workspace Cwd rules")
    if "superpowers:" in out:
        notes.append("References optional superpowers:* skills")
    return out, notes


def _map_matcher(matcher: str | None, db: KnowledgeDB) -> str | None:
    if not matcher:
        return None
    parts = [p.strip() for p in matcher.split("|") if p.strip()]
    mapped: list[str] = []
    for p in parts:
        res = db.resolve("claude-code", "antigravity", EntryKind.TOOL, p)
        tgt = res.target_command or p
        if tgt not in mapped:
            mapped.append(tgt)
    return "|".join(mapped) if mapped else matcher


def emit_antigravity(
    ir: PluginIR,
    db: KnowledgeDB,
    output_dir: Path | None = None,
    *,
    dry_run: bool = False,
) -> ConversionResult:
    """Convert a PluginIR into an Antigravity plugin package (or dry-run plan)."""
    result = ConversionResult(
        source_model=ir.source_model,
        output_dir=str(output_dir) if output_dir else None,
        dry_run=dry_run,
    )

    if not dry_run:
        if output_dir is None:
            raise ValueError("output_dir is required when dry_run=False")
        output_dir.mkdir(parents=True, exist_ok=True)

    source_root = Path(ir.source_root)

    # 1. Manifest -> plugin.json at root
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
        (output_dir / "plugin.json").write_text(
            json.dumps(manifest_payload, indent=2) + "\n", encoding="utf-8"
        )
    result.emitted_files.append("plugin.json")
    result.records.append(
        ConversionRecord(
            category="manifest",
            source=".claude-plugin/plugin.json",
            target="plugin.json",
            fidelity=Fidelity.EXACT,
            reason="Moved manifest to plugin root.",
        )
    )

    # 2. Skills
    agent_names = {a.name for a in ir.agents}
    for skill in ir.skills:
        rewritten_body, body_notes = _rewrite_skill_body(
            skill.body, db, plugin_name=ir.manifest.name, agent_names=agent_names
        )
        fm = {"name": skill.name, "description": skill.description}
        fm_yaml = yaml.safe_dump(fm, sort_keys=False, allow_unicode=True).strip()
        skill_content = f"---\n{fm_yaml}\n---\n{rewritten_body.lstrip()}"

        rel_target = f"skills/{skill.name}/SKILL.md"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(skill_content, encoding="utf-8")
            for sup in skill.supporting_files:
                sup_src = source_root / sup
                sup_dest = output_dir / sup
                sup_dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(sup_src, sup_dest)

        result.emitted_files.append(rel_target)
        result.emitted_files.extend(skill.supporting_files)
        needs_llm = bool(body_notes or skill.uses_plugin_root or skill.referenced_agents)
        reason = "; ".join(body_notes) if body_notes else "Structure preserved; review prompt prose for target idioms."
        result.records.append(
            ConversionRecord(
                category="skill",
                source=skill.path,
                target=rel_target,
                fidelity=Fidelity.PARTIAL if needs_llm else Fidelity.EXACT,
                reason=reason,
                needs_llm=needs_llm,
            )
        )
        if needs_llm:
            result.needs_llm_tasks.append(
                {"type": "skill_prose", "path": rel_target, "reason": reason}
            )

    # 3. Agents
    for agent in ir.agents:
        mapped_tools: list[str] = []
        for t in agent.tools:
            res = db.resolve("claude-code", "antigravity", EntryKind.TOOL, t)
            tgt = res.target_command or t
            if tgt not in mapped_tools:
                mapped_tools.append(tgt)
            if t == "Bash" and "manage_task" not in mapped_tools:
                mapped_tools.append("manage_task")

        agent_fm: dict[str, Any] = {
            "name": agent.name,
            "description": agent.description,
            "subagent": True,
            "mainAgent": False,
            "tools": mapped_tools,
        }
        fm_yaml = yaml.safe_dump(agent_fm, sort_keys=False, allow_unicode=True).strip()
        rewritten_body, body_notes = _rewrite_skill_body(
            agent.body, db, plugin_name=ir.manifest.name, agent_names=agent_names
        )
        agent_content = f"---\n{fm_yaml}\n---\n{rewritten_body.lstrip()}"

        rel_target = f"agents/{agent.name}.md"
        if not dry_run and output_dir is not None:
            dest = output_dir / rel_target
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(agent_content, encoding="utf-8")
        result.emitted_files.append(rel_target)

        dropped = [k for k in ("model", "effort", "disallowedTools") if k in agent.frontmatter]
        reason_parts = [f"Mapped tools={mapped_tools}"]
        if dropped:
            reason_parts.append(f"Stripped unsupported frontmatter keys: {', '.join(dropped)}")
        if body_notes:
            reason_parts.extend(body_notes)

        result.records.append(
            ConversionRecord(
                category="agent",
                source=agent.path,
                target=rel_target,
                fidelity=Fidelity.PARTIAL,
                reason="; ".join(reason_parts),
                needs_llm=True,
            )
        )
        result.needs_llm_tasks.append(
            {"type": "agent_prose", "path": rel_target, "reason": "; ".join(reason_parts)}
        )

    # 4. Scripts (copy originals + inject Node hook bridge shim if JS hooks exist)
    has_node_hooks = any(
        h.script_path and h.script_path.endswith((".js", ".mjs", ".cjs"))
        for rule in ir.hooks
        for h in rule.handlers
    )
    for script in ir.scripts:
        if not dry_run and output_dir is not None:
            src_file = source_root / script.path
            dst_file = output_dir / script.path
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)
        if script.path not in result.emitted_files:
            result.emitted_files.append(script.path)

        # Check for broken fields inside script
        broken_fields: list[str] = []
        for field in script.reads_payload_fields:
            if field in {"agent_type", "agent_id", "agent_transcript_path", "transcript_path"}:
                broken_fields.append(field)

        if broken_fields:
            impacted = sorted(ir.graph.impacted_by(f"script:{script.path}"))
            result.records.append(
                ConversionRecord(
                    category="script",
                    source=script.path,
                    target=script.path,
                    fidelity=Fidelity.PARTIAL,
                    reason=f"Copied pure script, but reads Claude-only fields: {', '.join(broken_fields)}",
                    needs_llm=True,
                    impacted_nodes=impacted,
                )
            )
        else:
            result.records.append(
                ConversionRecord(
                    category="script",
                    source=script.path,
                    target=script.path,
                    fidelity=Fidelity.EXACT,
                    reason="Pure script copied without modification.",
                )
            )

    if has_node_hooks:
        shim_rel = "scripts/ppsh-hook-bridge.js"
        if not dry_run and output_dir is not None:
            shim_dest = output_dir / shim_rel
            shim_dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(_shim_template_path(), shim_dest)
        result.emitted_files.append(shim_rel)
        result.records.append(
            ConversionRecord(
                category="script",
                source="<generated>",
                target=shim_rel,
                fidelity=Fidelity.SHIM,
                reason="Injected Node.js camelCase<->snake_case hook bridge shim.",
            )
        )

    # 5. Hooks -> hooks.json at root
    agy_hooks: dict[str, dict[str, list[dict[str, Any]]]] = {}
    group_name = f"{ir.manifest.name}-hooks"
    event_buckets: dict[str, list[dict[str, Any]]] = {}

    for rule in ir.hooks:
        ev_res = db.resolve("claude-code", "antigravity", EntryKind.EVENT, rule.event, min_semantic_score=0.25)

        if rule.event == "SubagentStop":
            impacted = sorted(ir.graph.impacted_by("event:SubagentStop"))
            result.records.append(
                ConversionRecord(
                    category="hook",
                    source=f"hooks.json:{rule.event}",
                    target=None,
                    fidelity=Fidelity.MISSING,
                    reason="Antigravity has no SubagentStop event; skipped silent emission.",
                    needs_llm=True,
                    impacted_nodes=impacted,
                )
            )
            result.needs_llm_tasks.append(
                {
                    "type": "missing_event_workaround",
                    "path": f"hooks.json:{rule.event}",
                    "reason": "Design explicit verification checklist or Stop-level workaround.",
                }
            )
            continue

        target_event = ev_res.target_command or rule.event
        mapped_matcher = _map_matcher(rule.matcher, db)
        converted_handlers: list[dict[str, Any]] = []

        for h in rule.handlers:
            if h.script_path and h.script_path.endswith((".js", ".mjs", ".cjs")):
                cmd_str = f"node scripts/ppsh-hook-bridge.js {target_event} {h.script_path}"
            else:
                parts = [h.command.replace("${CLAUDE_PLUGIN_ROOT}", "."), *[a.replace("${CLAUDE_PLUGIN_ROOT}", ".") for a in h.args]]
                cmd_str = " ".join(p for p in parts if p)
            entry: dict[str, Any] = {"type": "command", "command": cmd_str}
            if h.timeout is not None:
                entry["timeout"] = h.timeout
            converted_handlers.append(entry)

        rule_obj: dict[str, Any] = {"hooks": converted_handlers}
        if mapped_matcher:
            rule_obj["matcher"] = mapped_matcher
        event_buckets.setdefault(target_event, []).append(rule_obj)

        fidelity = ev_res.fidelity if ev_res.fidelity != Fidelity.EXACT else Fidelity.SHIM
        reason = ev_res.reason
        if rule.event == "PostToolUse":
            fidelity = Fidelity.PARTIAL
            reason = "Antigravity PostToolUse does not support additionalContext; consider moving context-meter to PreInvocation."
            result.needs_llm_tasks.append(
                {
                    "type": "hook_event_adaptation",
                    "path": f"hooks.json:{rule.event}",
                    "reason": reason,
                }
            )

        result.records.append(
            ConversionRecord(
                category="hook",
                source=f"hooks.json:{rule.event}" + (f" ({rule.matcher})" if rule.matcher else ""),
                target=f"hooks.json:{target_event}" + (f" ({mapped_matcher})" if mapped_matcher else ""),
                fidelity=fidelity,
                reason=reason,
                needs_llm=(fidelity == Fidelity.PARTIAL),
            )
        )

    if event_buckets:
        agy_hooks[group_name] = event_buckets
        if not dry_run and output_dir is not None:
            (output_dir / "hooks.json").write_text(
                json.dumps(agy_hooks, indent=2) + "\n", encoding="utf-8"
            )
        result.emitted_files.append("hooks.json")

    # 6. Rules
    for rule in ir.rules:
        rewritten_rule, _ = _rewrite_skill_body(
            rule.content, db, plugin_name=ir.manifest.name, agent_names=agent_names
        )
        if not dry_run and output_dir is not None:
            r_dest = output_dir / rule.path
            r_dest.parent.mkdir(parents=True, exist_ok=True)
            r_dest.write_text(rewritten_rule, encoding="utf-8")
        result.emitted_files.append(rule.path)
        result.records.append(
            ConversionRecord(
                category="rule",
                source=rule.path,
                target=rule.path,
                fidelity=Fidelity.EXACT,
                reason="Copied rule file.",
            )
        )

    return result
