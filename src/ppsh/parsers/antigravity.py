"""Deterministic parser for Antigravity plugins."""

from __future__ import annotations

import json
import re
from pathlib import Path

from ppsh.ir import (
    AgentIR,
    DependencyGraph,
    EdgeKind,
    HookHandlerIR,
    HookRuleIR,
    NodeKind,
    PluginIR,
    PluginManifest,
    ScriptIR,
    SkillIR,
)
from ppsh.parsers.claude_code import parse_frontmatter

_AGY_TOOLS = (
    "view_file",
    "read_file",
    "replace_file_content",
    "edit_file",
    "write_to_file",
    "write_file",
    "run_command",
    "manage_task",
    "grep_search",
    "find_by_name",
    "invoke_subagent",
    "send_message",
    "lookup_skill",
)


def parse_antigravity_plugin(source_root: Path) -> PluginIR:
    """Parse an Antigravity plugin directory into a PluginIR + DependencyGraph."""
    root = source_root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Plugin directory not found: {root}")

    manifest_path = root / "plugin.json"
    if manifest_path.is_file():
        raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        known_keys = {"name", "displayName", "version", "description", "author", "repository", "license", "keywords"}
        extra = {k: v for k, v in raw_manifest.items() if k not in known_keys}
        manifest = PluginManifest(
            name=raw_manifest.get("name", root.name),
            display_name=raw_manifest.get("displayName"),
            version=raw_manifest.get("version", "0.0.0"),
            description=raw_manifest.get("description", ""),
            author=raw_manifest.get("author"),
            repository=raw_manifest.get("repository"),
            license=raw_manifest.get("license"),
            keywords=raw_manifest.get("keywords", []),
            extra=extra,
        )
    else:
        manifest = PluginManifest(name=root.name)

    graph = DependencyGraph()

    skills: list[SkillIR] = []
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            fm, body = parse_frontmatter(skill_md.read_text(encoding="utf-8"))
            name = str(fm.get("name") or skill_md.parent.name)
            rel_path = skill_md.relative_to(root).as_posix()
            supporting = [
                p.relative_to(root).as_posix()
                for p in sorted(skill_md.parent.rglob("*"))
                if p.is_file() and p.name != "SKILL.md"
            ]
            ref_tools = [t for t in _AGY_TOOLS if re.search(rf"\b{re.escape(t)}\b", body)]
            skills.append(
                SkillIR(
                    name=name,
                    description=str(fm.get("description") or ""),
                    path=rel_path,
                    frontmatter=fm,
                    body=body,
                    supporting_files=supporting,
                    referenced_tools=ref_tools,
                    uses_plugin_root="PLUGIN_ROOT" in body,
                )
            )
            graph.add_node(f"skill:{name}", NodeKind.SKILL, name, path=rel_path)

    agents: list[AgentIR] = []
    agents_dir = root / "agents"
    if agents_dir.is_dir():
        for agent_md in sorted(agents_dir.glob("*.md")):
            fm, body = parse_frontmatter(agent_md.read_text(encoding="utf-8"))
            name = str(fm.get("name") or agent_md.stem)
            rel_path = agent_md.relative_to(root).as_posix()
            raw_tools = fm.get("tools") or []
            tools = [str(t).strip() for t in raw_tools] if isinstance(raw_tools, list) else []
            agents.append(
                AgentIR(
                    name=name,
                    description=str(fm.get("description") or ""),
                    path=rel_path,
                    tools=tools,
                    frontmatter=fm,
                    body=body,
                )
            )
            graph.add_node(f"agent:{name}", NodeKind.AGENT, name, path=rel_path)

    hooks: list[HookRuleIR] = []
    hooks_path = root / "hooks.json"
    if hooks_path.is_file():
        raw_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
        if isinstance(raw_hooks, dict):
            for _group_name, events_map in raw_hooks.items():
                if not isinstance(events_map, dict):
                    continue
                for event_name, rules_list in events_map.items():
                    if not isinstance(rules_list, list):
                        continue
                    ev_node = f"event:{event_name}"
                    graph.add_node(ev_node, NodeKind.HOOK_EVENT, event_name, path="hooks.json")
                    for rule in rules_list:
                        handlers: list[HookHandlerIR] = []
                        for h in rule.get("hooks", []):
                            cmd_str = str(h.get("command", ""))
                            parts = cmd_str.split()
                            script_path = next((p for p in parts if p.endswith(".js") and "ppsh-hook-bridge" not in p), None)
                            handlers.append(
                                HookHandlerIR(
                                    type=str(h.get("type", "command")),
                                    command=parts[0] if parts else cmd_str,
                                    args=parts[1:] if len(parts) > 1 else [],
                                    timeout=h.get("timeout"),
                                    script_path=script_path,
                                )
                            )
                            if script_path:
                                graph.add_node(f"script:{script_path}", NodeKind.SCRIPT, script_path, path=script_path)
                                graph.add_edge(ev_node, f"script:{script_path}", EdgeKind.TRIGGERS)
                        hooks.append(
                            HookRuleIR(event=event_name, matcher=rule.get("matcher"), handlers=handlers)
                        )

    scripts: list[ScriptIR] = []
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        for sp in sorted(scripts_dir.rglob("*")):
            if sp.is_file() and sp.suffix in {".js", ".mjs", ".cjs", ".py", ".sh"}:
                rel_path = sp.relative_to(root).as_posix()
                if sp.name == "ppsh-hook-bridge.js":
                    continue
                scripts.append(ScriptIR(path=rel_path, language="node" if sp.suffix == ".js" else "unknown"))
                graph.add_node(f"script:{rel_path}", NodeKind.SCRIPT, rel_path, path=rel_path)

    return PluginIR(
        source_model="antigravity",
        source_root=str(root),
        manifest=manifest,
        skills=skills,
        agents=agents,
        hooks=hooks,
        scripts=scripts,
        graph=graph,
    )
