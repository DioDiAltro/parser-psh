"""Deterministic parser for Claude Code plugins."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from ppsh.ir import (
    AgentIR,
    DependencyGraph,
    EdgeKind,
    HookHandlerIR,
    HookRuleIR,
    McpServerIR,
    NodeKind,
    PluginIR,
    PluginManifest,
    RuleIR,
    ScriptIR,
    SkillIR,
)

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.DOTALL)
_TOOL_NAMES = (
    "Read",
    "Edit",
    "MultiEdit",
    "Write",
    "Bash",
    "PowerShell",
    "Grep",
    "Glob",
    "Agent",
    "Task",
    "SendMessage",
    "Skill",
    "NotebookEdit",
)
_PAYLOAD_FIELDS = (
    "agent_type",
    "agent_id",
    "agent_transcript_path",
    "transcript_path",
    "tool_input",
    "tool_name",
    "tool_response",
    "last_assistant_message",
    "stop_hook_active",
)


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    match = _FRONTMATTER_RE.match(text)
    if not match:
        return {}, text
    raw_yaml, body = match.group(1), match.group(2)
    try:
        data = yaml.safe_load(raw_yaml) or {}
    except yaml.YAMLError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return data, body


def _split_csv_or_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return []


def _extract_script_path(command: str, args: list[str]) -> str | None:
    tokens = [command, *args]
    for tok in tokens:
        cleaned = tok.replace("${CLAUDE_PLUGIN_ROOT}/", "").replace("$CLAUDE_PLUGIN_ROOT/", "")
        if any(cleaned.endswith(ext) for ext in (".js", ".mjs", ".cjs", ".py", ".sh")):
            return cleaned.lstrip("./")
    return None


def _detect_language(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".js", ".mjs", ".cjs"}:
        return "node"
    if suffix == ".py":
        return "python"
    if suffix in {".sh", ".bash"}:
        return "shell"
    return "unknown"


def _analyze_script(rel_path: str, path: Path) -> ScriptIR:
    lang = _detect_language(path)
    text = path.read_text(encoding="utf-8", errors="replace")

    imports: list[str] = []
    for m in re.finditer(r"""require\(\s*['"](\.[^'"]+)['"]\s*\)""", text):
        imp = m.group(1)
        if not imp.endswith(".js") and lang == "node":
            imp = f"{imp}.js"
        resolved = (Path(rel_path).parent / imp).as_posix()
        # Normalize '..' if any
        parts: list[str] = []
        for p in resolved.split("/"):
            if p == "..":
                if parts:
                    parts.pop()
            elif p and p != ".":
                parts.append(p)
        norm = "/".join(parts)
        if norm not in imports:
            imports.append(norm)

    reads_fields: list[str] = []
    for field in _PAYLOAD_FIELDS:
        if re.search(rf"\b{re.escape(field)}\b", text):
            reads_fields.append(field)

    data_read: list[str] = []
    data_written: list[str] = []
    for m in re.finditer(r"""['"]([a-zA-Z0-9_.-]+\.(?:jsonl|json|md))['"]""", text):
        fname = m.group(1)
        if fname in {"package.json", "hooks.json", "plugin.json"}:
            continue
        if re.search(rf"(?:writeFile|appendFile|createWriteStream)[^\n]*{re.escape(fname)}", text):
            if fname not in data_written:
                data_written.append(fname)
        else:
            if fname not in data_read:
                data_read.append(fname)

    return ScriptIR(
        path=rel_path,
        language=lang,
        imports=imports,
        reads_payload_fields=reads_fields,
        data_files_read=data_read,
        data_files_written=data_written,
        uses_add_context="addContext" in text or "additionalContext" in text,
        uses_deny="deny(" in text or "permissionDecision" in text,
    )


def parse_claude_plugin(source_root: Path) -> PluginIR:
    """Parse a Claude Code plugin directory into a PluginIR + DependencyGraph."""
    root = source_root.resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"Plugin directory not found: {root}")

    # 1. Manifest
    manifest_path = root / ".claude-plugin" / "plugin.json"
    if not manifest_path.is_file():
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

    # 2. Skills
    skills: list[SkillIR] = []
    skills_dir = root / "skills"
    if skills_dir.is_dir():
        for skill_md in sorted(skills_dir.glob("*/SKILL.md")):
            skill_folder = skill_md.parent
            raw_text = skill_md.read_text(encoding="utf-8")
            fm, body = parse_frontmatter(raw_text)
            name = str(fm.get("name") or skill_folder.name)
            desc = str(fm.get("description") or "")
            rel_path = skill_md.relative_to(root).as_posix()

            supporting = [
                p.relative_to(root).as_posix()
                for p in sorted(skill_folder.rglob("*"))
                if p.is_file() and p.name != "SKILL.md"
            ]
            ref_tools = [t for t in _TOOL_NAMES if re.search(rf"\b{re.escape(t)}\b", body)]
            ref_agents = sorted(
                {m.group(1) for m in re.finditer(rf"{re.escape(manifest.name)}:([a-z0-9-]+)", body)}
            )
            ref_scripts = sorted(
                {
                    m.group(1).lstrip("./")
                    for m in re.finditer(r"(?:\$\{?CLAUDE_PLUGIN_ROOT\}?/)?((?:scripts|skills)/[a-zA-Z0-9_./-]+\.(?:js|py|sh))", body)
                }
            )
            uses_root = "CLAUDE_PLUGIN_ROOT" in body

            skill_ir = SkillIR(
                name=name,
                description=desc,
                path=rel_path,
                frontmatter=fm,
                body=body,
                supporting_files=supporting,
                referenced_tools=ref_tools,
                referenced_agents=ref_agents,
                referenced_scripts=ref_scripts,
                uses_plugin_root=uses_root,
            )
            skills.append(skill_ir)
            graph.add_node(f"skill:{name}", NodeKind.SKILL, name, path=rel_path)

    # 3. Agents
    agents: list[AgentIR] = []
    agents_dir = root / "agents"
    if agents_dir.is_dir():
        for agent_md in sorted(agents_dir.glob("*.md")):
            raw_text = agent_md.read_text(encoding="utf-8")
            fm, body = parse_frontmatter(raw_text)
            name = str(fm.get("name") or agent_md.stem)
            rel_path = agent_md.relative_to(root).as_posix()
            ref_skills = sorted(
                {m.group(1) for m in re.finditer(rf"{re.escape(manifest.name)}:([a-z0-9-]+)", body)}
            )
            ref_scripts = sorted(
                {
                    m.group(1).lstrip("./")
                    for m in re.finditer(r"(?:\$\{?CLAUDE_PLUGIN_ROOT\}?/)?((?:scripts|skills)/[a-zA-Z0-9_./-]+\.(?:js|py|sh))", body)
                }
            )
            agent_ir = AgentIR(
                name=name,
                description=str(fm.get("description") or ""),
                path=rel_path,
                model=fm.get("model"),
                effort=fm.get("effort"),
                tools=_split_csv_or_list(fm.get("tools")),
                disallowed_tools=_split_csv_or_list(fm.get("disallowedTools")),
                frontmatter=fm,
                body=body,
                referenced_skills=ref_skills,
                referenced_scripts=ref_scripts,
            )
            agents.append(agent_ir)
            graph.add_node(f"agent:{name}", NodeKind.AGENT, name, path=rel_path)

    # 4. Hooks
    hooks: list[HookRuleIR] = []
    hooks_path = root / "hooks" / "hooks.json"
    if hooks_path.is_file():
        raw_hooks = json.loads(hooks_path.read_text(encoding="utf-8"))
        events_map = raw_hooks.get("hooks", raw_hooks)
        if isinstance(events_map, dict):
            for event_name, rules_list in events_map.items():
                if not isinstance(rules_list, list):
                    continue
                event_node = f"event:{event_name}"
                graph.add_node(event_node, NodeKind.HOOK_EVENT, event_name, path="hooks/hooks.json")
                for rule in rules_list:
                    matcher = rule.get("matcher")
                    handlers: list[HookHandlerIR] = []
                    for h in rule.get("hooks", []):
                        cmd = str(h.get("command", ""))
                        args = [str(a) for a in h.get("args", [])]
                        script_path = _extract_script_path(cmd, args)
                        handlers.append(
                            HookHandlerIR(
                                type=str(h.get("type", "command")),
                                command=cmd,
                                args=args,
                                timeout=h.get("timeout"),
                                script_path=script_path,
                            )
                        )
                        if script_path:
                            graph.add_node(
                                f"script:{script_path}",
                                NodeKind.SCRIPT,
                                script_path,
                                path=script_path,
                            )
                            graph.add_edge(event_node, f"script:{script_path}", EdgeKind.TRIGGERS)
                    hooks.append(HookRuleIR(event=event_name, matcher=matcher, handlers=handlers))

    # 5. Scripts (scripts/ + supporting scripts inside skills/)
    scripts: list[ScriptIR] = []
    script_candidates: list[Path] = []
    scripts_dir = root / "scripts"
    if scripts_dir.is_dir():
        script_candidates.extend(
            p for p in sorted(scripts_dir.rglob("*")) if p.is_file() and p.suffix in {".js", ".mjs", ".cjs", ".py", ".sh"}
        )
    for skill in skills:
        for sup in skill.supporting_files:
            sup_path = root / sup
            if sup_path.suffix in {".js", ".mjs", ".cjs", ".py", ".sh"}:
                script_candidates.append(sup_path)

    seen_script_paths: set[str] = set()
    for sp in script_candidates:
        rel_path = sp.relative_to(root).as_posix()
        if rel_path in seen_script_paths:
            continue
        seen_script_paths.add(rel_path)
        script_ir = _analyze_script(rel_path, sp)
        scripts.append(script_ir)
        s_node = f"script:{rel_path}"
        graph.add_node(s_node, NodeKind.SCRIPT, rel_path, path=rel_path)
        for imp in script_ir.imports:
            graph.add_node(f"script:{imp}", NodeKind.SCRIPT, imp, path=imp)
            graph.add_edge(s_node, f"script:{imp}", EdgeKind.IMPORTS)
        for field in script_ir.reads_payload_fields:
            f_node = f"field:{field}"
            graph.add_node(f_node, NodeKind.FIELD, field)
            graph.add_edge(s_node, f_node, EdgeKind.READS_FIELD)
        for fname in script_ir.data_files_written:
            fn_node = f"file:{fname}"
            graph.add_node(fn_node, NodeKind.FILE, fname)
            graph.add_edge(s_node, fn_node, EdgeKind.PRODUCES)
        for fname in script_ir.data_files_read:
            fn_node = f"file:{fname}"
            graph.add_node(fn_node, NodeKind.FILE, fname)
            graph.add_edge(s_node, fn_node, EdgeKind.READS_FILE)

    # Wire skill -> agent / script and agent -> skill / script edges
    agent_names = {a.name for a in agents}
    skill_names = {s.name for s in skills}
    for skill in skills:
        s_node = f"skill:{skill.name}"
        for ref in skill.referenced_agents:
            if ref in agent_names:
                graph.add_edge(s_node, f"agent:{ref}", EdgeKind.DELEGATES_TO)
            elif ref in skill_names and ref != skill.name:
                graph.add_edge(s_node, f"skill:{ref}", EdgeKind.INVOKES)
        for sc in skill.referenced_scripts:
            if f"script:{sc}" in graph.nodes:
                graph.add_edge(s_node, f"script:{sc}", EdgeKind.RUNS_SCRIPT)
    for agent in agents:
        a_node = f"agent:{agent.name}"
        for ref in agent.referenced_skills:
            if ref in skill_names:
                graph.add_edge(a_node, f"skill:{ref}", EdgeKind.INVOKES)
        for sc in agent.referenced_scripts:
            if f"script:{sc}" in graph.nodes:
                graph.add_edge(a_node, f"script:{sc}", EdgeKind.RUNS_SCRIPT)

    # 6. Optional rules/
    rules: list[RuleIR] = []
    rules_dir = root / "rules"
    if rules_dir.is_dir():
        for rule_md in sorted(rules_dir.glob("*.md")):
            rules.append(
                RuleIR(
                    name=rule_md.stem,
                    path=rule_md.relative_to(root).as_posix(),
                    content=rule_md.read_text(encoding="utf-8"),
                )
            )

    # 7. Optional .mcp.json
    mcp_servers: list[McpServerIR] = []
    mcp_path = root / ".mcp.json"
    if mcp_path.is_file():
        raw_mcp = json.loads(mcp_path.read_text(encoding="utf-8"))
        servers = raw_mcp.get("mcpServers", raw_mcp)
        if isinstance(servers, dict):
            for srv_name, cfg in servers.items():
                if isinstance(cfg, dict):
                    mcp_servers.append(
                        McpServerIR(
                            name=srv_name,
                            command=cfg.get("command"),
                            args=[str(a) for a in cfg.get("args", [])],
                            url=cfg.get("url"),
                            env={str(k): str(v) for k, v in cfg.get("env", {}).items()},
                        )
                    )

    return PluginIR(
        source_model="claude-code",
        source_root=str(root),
        manifest=manifest,
        skills=skills,
        agents=agents,
        hooks=hooks,
        scripts=scripts,
        rules=rules,
        mcp_servers=mcp_servers,
        graph=graph,
    )
