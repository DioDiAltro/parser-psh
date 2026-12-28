"""CLI entry point for `ppsh`."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from ppsh import __version__
from ppsh.db import KnowledgeDB, normalize_model_name
from ppsh.emitters.antigravity import emit_antigravity
from ppsh.parsers.claude_code import parse_claude_plugin
from ppsh.report import render_report
from ppsh.validator import validate_output

app = typer.Typer(
    name="ppsh",
    help="Parser PSH: convert Plugins, Skills & Hooks across AI coding agents.",
    no_args_is_help=True,
)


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


@app.command()
def inspect(
    src: Path = typer.Argument(..., help="Path to source plugin directory."),
    as_json: bool = typer.Option(False, "--json", help="Emit full IR + DAG as JSON."),
) -> None:
    """Inspect a plugin directory and print its IR & dependency graph summary."""
    ir = parse_claude_plugin(src)
    if as_json:
        typer.echo(ir.model_dump_json(indent=2))
        return

    typer.echo(f"Plugin: {ir.manifest.name} v{ir.manifest.version} ({ir.source_model})")
    typer.echo(f"  Skills ({len(ir.skills)}): {', '.join(s.name for s in ir.skills) or '-'}")
    typer.echo(f"  Agents ({len(ir.agents)}): {', '.join(a.name for a in ir.agents) or '-'}")
    typer.echo(f"  Hooks ({len(ir.hooks)} rules): {', '.join(sorted({h.event for h in ir.hooks})) or '-'}")
    typer.echo(f"  Scripts ({len(ir.scripts)}): {', '.join(s.path for s in ir.scripts) or '-'}")
    typer.echo(f"  DAG: {len(ir.graph.nodes)} nodes, {len(ir.graph.edges)} edges")


@app.command()
def convert(
    src: Path = typer.Argument(..., help="Path to source plugin directory."),
    source_model: str = typer.Option("claude", "--from", help="Source harness (e.g. claude)."),
    target_model: str = typer.Option("antigravity", "--to", help="Target harness (e.g. antigravity)."),
    output: Path | None = typer.Option(None, "-o", "--output", help="Output directory for converted plugin."),
    dry_run: bool = typer.Option(False, "--dry-run", help="Analyze and print REPORT.md without writing files."),
    no_llm: bool = typer.Option(True, "--no-llm/--llm", help="Offline deterministic mode (default in v0.1)."),
) -> None:
    """Convert a plugin from source harness to target harness."""
    src_norm = normalize_model_name(source_model)
    tgt_norm = normalize_model_name(target_model)

    if src_norm != "claude-code" or tgt_norm != "antigravity":
        typer.echo(
            f"Unsupported conversion pair in v0.1: {src_norm} -> {tgt_norm} "
            "(supported: claude-code -> antigravity).",
            err=True,
        )
        raise typer.Exit(code=2)

    if not no_llm:
        typer.echo("Note: --llm is planned for v0.2; running deterministic offline mode.", err=True)

    ir = parse_claude_plugin(src)
    db = KnowledgeDB.default()

    if not dry_run and output is None:
        output = Path(f"./{ir.manifest.name}-agy")

    conversion = emit_antigravity(ir, db, output, dry_run=dry_run)
    checks = validate_output(output) if (not dry_run and output is not None) else None
    report_md = render_report(ir, conversion, checks)

    if dry_run:
        typer.echo(report_md)
        return

    assert output is not None
    report_path = output / "REPORT.md"
    report_path.write_text(report_md, encoding="utf-8")
    typer.echo(f"Converted '{ir.manifest.name}' -> {output} ({len(conversion.emitted_files)} files)")
    typer.echo(f"Report written to {report_path}")


def main() -> int:
    app()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
