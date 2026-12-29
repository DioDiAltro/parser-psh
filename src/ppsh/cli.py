"""CLI entry point for `ppsh`."""

from __future__ import annotations

from pathlib import Path

import typer

from ppsh import __version__
from ppsh.db import EntryKind, KnowledgeDB, normalize_model_name, promote_from_report, promote_mapping
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.emitters.claude_code import emit_claude_code
from ppsh.emitters.codex import emit_codex
from ppsh.emitters.cursor import emit_cursor
from ppsh.emitters.gemini_cli import emit_gemini_cli
from ppsh.llm import HttpLLMClient, LLMConfig, apply_llm_adaptations, build_task_queue, write_task_queue
from ppsh.parsers.antigravity import parse_antigravity_plugin
from ppsh.parsers.claude_code import parse_claude_plugin
from ppsh.report import render_report
from ppsh.sources import resolve_plugin_source
from ppsh.validator import validate_output

app = typer.Typer(
    name="ppsh",
    help="Parser PSH: convert Plugins, Skills & Hooks across AI coding agents.",
    no_args_is_help=True,
)
db_app = typer.Typer(help="Inspect and promote entries in the Knowledge DB.", no_args_is_help=True)
app.add_typer(db_app, name="db")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"ppsh {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(
        False,
        "--version",
        "-V",
        callback=_version_callback,
        is_eager=True,
        help="Show version and exit.",
    ),
) -> None:
    """Parser PSH CLI."""


def _parse_plugin(src: Path, source_model: str | None = None):
    if source_model:
        norm = normalize_model_name(source_model)
        if norm == "antigravity":
            return parse_antigravity_plugin(src)
        if norm == "claude-code":
            return parse_claude_plugin(src)
        raise typer.BadParameter(f"Unsupported source parser: {norm}")
    if (src / ".claude-plugin" / "plugin.json").is_file() or (src / "hooks" / "hooks.json").is_file():
        return parse_claude_plugin(src)
    if (src / "plugin.json").is_file() or (src / "hooks.json").is_file():
        return parse_antigravity_plugin(src)
    return parse_claude_plugin(src)


@app.command()
def inspect(
    src: str = typer.Argument(..., help="Local path or GitHub owner/repo slug."),
    as_json: bool = typer.Option(False, "--json", help="Emit full IR + DAG as JSON."),
    source_model: str | None = typer.Option(None, "--from", help="Override source harness."),
) -> None:
    """Inspect a plugin directory (or GitHub repo) and print its IR & DAG summary."""
    with resolve_plugin_source(src) as local_src:
        ir = _parse_plugin(local_src, source_model)
        if as_json:
            typer.echo(ir.model_dump_json(indent=2))
            return

        typer.echo(f"Plugin: {ir.manifest.name} v{ir.manifest.version} ({ir.source_model})")
        typer.echo(f"  Skills ({len(ir.skills)}): {', '.join(s.name for s in ir.skills) or '-'}")
        typer.echo(f"  Agents ({len(ir.agents)}): {', '.join(a.name for a in ir.agents) or '-'}")
        typer.echo(f"  Hooks ({len(ir.hooks)} rules): {', '.join(sorted({h.event for h in ir.hooks})) or '-'}")
        typer.echo(f"  Scripts ({len(ir.scripts)}): {', '.join(s.path for s in ir.scripts) or '-'}")
        typer.echo(f"  DAG: {len(ir.graph.nodes)} nodes, {len(ir.graph.edges)} edges")


_EMITTERS = {
    "antigravity": emit_antigravity,
    "claude-code": emit_claude_code,
    "cursor": emit_cursor,
    "codex": emit_codex,
    "gemini-cli": emit_gemini_cli,
}


@app.command()
def convert(
    src: str = typer.Argument(..., help="Local path or GitHub owner/repo slug."),
    source_model: str = typer.Option("claude", "--from", help="Source harness (claude, antigravity)."),
    target_model: str = typer.Option("antigravity", "--to", help="Target harness (antigravity, claude, cursor, codex, gemini-cli)."),
    output: Path | None = typer.Option(None, "-o", "--output", help="Output directory for converted plugin."),
    skill: list[str] = typer.Option([], "--skill", help="Extract only the specified skill(s) and their DAG closure."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Analyze and print REPORT.md without writing files."),
    use_llm: bool = typer.Option(False, "--llm/--no-llm", help="Enable optional LLM adaptation (BYOK / Ollama)."),
    fill_missing: bool = typer.Option(False, "--fill-missing", help="Generate [AI-DRAFT] workarounds for missing features (requires --llm)."),
    emit_tasks: bool = typer.Option(False, "--emit-tasks", help="Export compact JSON queue of ambiguous tasks for host agent."),
) -> None:
    """Convert a plugin from source harness to target harness."""
    src_norm = normalize_model_name(source_model)
    tgt_norm = normalize_model_name(target_model)

    if src_norm not in {"claude-code", "antigravity"} or tgt_norm not in _EMITTERS:
        typer.echo(
            f"Unsupported conversion pair: {src_norm} -> {tgt_norm} "
            f"(sources: claude-code, antigravity; targets: {', '.join(_EMITTERS)}).",
            err=True,
        )
        raise typer.Exit(code=2)

    with resolve_plugin_source(src) as local_src:
        ir = _parse_plugin(local_src, src_norm)
        if skill:
            ir = ir.slice_for_skills(skill)

        db = KnowledgeDB.default()

        if not dry_run and output is None:
            suffix = "agy" if tgt_norm == "antigravity" else tgt_norm
            output = Path(f"./{ir.manifest.name}-{suffix}")

        emitter = _EMITTERS[tgt_norm]
        conversion = emitter(ir, db, output, dry_run=dry_run)

        if emit_tasks:
            queue = build_task_queue(ir, conversion)
            if dry_run:
                typer.echo(queue.model_dump_json(indent=2))
                return
            assert output is not None
            tasks_path = write_task_queue(queue, output / "ppsh-tasks.json")
            typer.echo(f"Exported {len(queue.tasks)} tasks to {tasks_path}")

        if use_llm and not dry_run and output is not None:
            client = HttpLLMClient(LLMConfig.from_env())
            drafts = apply_llm_adaptations(ir, conversion, output, client, fill_missing=fill_missing)
            typer.echo(f"Applied {len(drafts)} [AI-DRAFT] LLM adaptations")

        checks = validate_output(output) if (not dry_run and output is not None and tgt_norm == "antigravity") else None
        report_md = render_report(ir, conversion, checks)

        if dry_run:
            typer.echo(report_md)
            return

        assert output is not None
        report_path = output / "REPORT.md"
        report_path.write_text(report_md, encoding="utf-8")
        typer.echo(f"Converted '{ir.manifest.name}' -> {output} ({len(conversion.emitted_files)} files)")
        typer.echo(f"Report written to {report_path}")


@db_app.command("list")
def db_list() -> None:
    """List models available in the Knowledge DB."""
    db = KnowledgeDB.default()
    for m in db.list_models():
        entries = db.entries_for_model(m)
        typer.echo(f"- {m}: {len(entries)} entries")


@db_app.command("promote")
def db_promote(
    report: Path | None = typer.Argument(None, help="Path to REPORT.md with inferred mappings."),
    source_model: str | None = typer.Option(None, "--from", help="Source model for manual promote."),
    target_model: str | None = typer.Option(None, "--to", help="Target model for manual promote."),
    kind: EntryKind | None = typer.Option(None, "--kind", help="Entry kind for manual promote."),
    source_cmd: str | None = typer.Option(None, "--source", help="Source command for manual promote."),
    target_cmd: str | None = typer.Option(None, "--target", help="Target command for manual promote."),
    db_dir: Path | None = typer.Option(None, "--db-dir", help="Override Knowledge DB models directory."),
) -> None:
    """Promote validated inferred mappings into deterministic canonical DB entries."""
    models_dir = db_dir or KnowledgeDB.default_models_dir()
    if source_model and target_model and kind and source_cmd and target_cmd:
        key = promote_mapping(models_dir, source_model, target_model, kind, source_cmd, target_cmd)
        typer.echo(f"Promoted {source_cmd} -> {target_cmd} ({key})")
        return

    if report is None:
        typer.echo("Provide a REPORT.md path or all manual flags (--from, --to, --kind, --source, --target).", err=True)
        raise typer.Exit(code=2)

    promoted = promote_from_report(report, models_dir)
    if not promoted:
        typer.echo("No inferred mappings found to promote.")
        return
    for item in promoted:
        typer.echo(f"Promoted: {item}")


def main() -> int:
    app()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
