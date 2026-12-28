---
name: ppsh
description: Use when converting AI coding agent plugins, skills, hooks, or subagents across harnesses (e.g., Claude Code to Antigravity) using `ppsh` without a separate API key.
---

# Parser PSH (`ppsh`) — Host-Agent Conversion Workflow

Use this workflow to convert a plugin deterministically first and resolve only the ambiguous fragments (`ppsh-tasks.json`) directly in your current agent session.

## 1. Run deterministic conversion + emit task queue

```bash
ppsh convert <source-plugin-dir> --from claude --to antigravity --emit-tasks -o <output-dir>
```

This produces:
- Native target files (`plugin.json`, `skills/`, `agents/`, `hooks.json`, `scripts/ppsh-hook-bridge.js`)
- `<output-dir>/REPORT.md` (3-tier compatibility report: `✅ 100%`, `🟡 ~50%`, `🔴 0%`)
- `<output-dir>/ppsh-tasks.json` (compact queue of only the fragments needing semantic adaptation)

## 2. Resolve `ppsh-tasks.json`

Read `<output-dir>/ppsh-tasks.json` and `<output-dir>/REPORT.md`. For each pending task:
- **`skill_prose` / `agent_prose`**: open `<output-dir>/<path>`, preserve its YAML frontmatter, and rewrite any remaining source-specific idioms (such as `cd <dir> && ...` or `superpowers:*` references) for the target harness. Mark any drafted changes clearly with `<!-- [AI-DRAFT] -->`.
- **`missing_event_workaround`**: do **not** invent non-existent runtime events. Write an explicit workaround checklist (e.g., inside `workarounds/` or the orchestrating skill) explaining what changed.
- **`hook_event_adaptation`**: review the target hook schema note (e.g., moving `PostToolUse` context injection to `PreInvocation`).

## 3. Validate and promote

Run validation checks on the emitted package and, once the user approves any `inferred` mappings in `REPORT.md`, promote them to the deterministic Knowledge DB:

```bash
ppsh db promote <output-dir>/REPORT.md
```
