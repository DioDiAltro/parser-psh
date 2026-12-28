"""3-tier compatibility REPORT.md generator."""

from __future__ import annotations

from ppsh.db import Fidelity
from ppsh.emitters.antigravity import ConversionRecord, ConversionResult
from ppsh.ir import PluginIR
from ppsh.validator import ValidationCheck


def _format_record(rec: ConversionRecord) -> str:
    tgt = f" → `{rec.target}`" if rec.target else ""
    line = f"- **[{rec.category}]** `{rec.source}`{tgt} (`{rec.fidelity.value}`): {rec.reason}"
    if rec.impacted_nodes:
        impacted_str = ", ".join(f"`{n}`" for n in rec.impacted_nodes)
        line += f"\n  - *Impatto DAG:* {impacted_str}"
    return line


def render_report(
    ir: PluginIR,
    conversion: ConversionResult,
    checks: list[ValidationCheck] | None = None,
) -> str:
    """Render a transparent 3-tier REPORT.md (100% / ~50% / 0%)."""
    tier_100 = [r for r in conversion.records if r.fidelity in {Fidelity.EXACT, Fidelity.SHIM}]
    tier_50 = [r for r in conversion.records if r.fidelity in {Fidelity.PARTIAL, Fidelity.INFERRED}]
    tier_0 = [r for r in conversion.records if r.fidelity == Fidelity.MISSING]

    mode = "dry-run (offline)" if conversion.dry_run else "offline (--no-llm)"
    lines: list[str] = [
        f"# Compatibility Report — `{ir.manifest.name}` (`{ir.source_model}` → `{conversion.target_model}`)",
        "",
        f"- **Modalità:** `{mode}`",
        f"- **Plugin sorgente:** `{ir.manifest.name}` v{ir.manifest.version}",
        f"- **Grafo dipendenze (DAG):** {len(ir.graph.nodes)} nodi, {len(ir.graph.edges)} archi",
        "",
        "| Fascia | Conteggio | Significato |",
        "|---|---:|---|",
        f"| ✅ 100% | {len(tier_100)} | Convertito deterministicamente (`exact` / `shim`) |",
        f"| 🟡 ~50% | {len(tier_50)} | Adattato / da verificare (`partial` / `inferred`) |",
        f"| 🔴 0% | {len(tier_0)} | Mancante / gap strutturale (`missing`) |",
        "",
        "---",
        "",
        "## ✅ 100% — Convertito (deterministico)",
        "",
    ]
    if tier_100:
        lines.extend(_format_record(r) for r in tier_100)
    else:
        lines.append("_Nessun elemento in questa fascia._")

    lines.extend(["", "## 🟡 ~50% — Adattato / Da verificare", ""])
    if tier_50:
        lines.extend(_format_record(r) for r in tier_50)
    else:
        lines.append("_Nessun elemento in questa fascia._")

    lines.extend(["", "## 🔴 0% — Mancante / Azione richiesta", ""])
    if tier_0:
        lines.extend(_format_record(r) for r in tier_0)
    else:
        lines.append("_Nessun gap strutturale rilevato._")

    if conversion.needs_llm_tasks:
        lines.extend(["", "## Coda `needs_llm` (per `--llm` / `--emit-tasks` in v0.2)", ""])
        for task in conversion.needs_llm_tasks:
            lines.append(f"- `{task['type']}` su `{task['path']}`: {task['reason']}")

    if checks:
        lines.extend(["", "## Validazione & Smoke Test", ""])
        for chk in checks:
            icon = "✅" if chk.passed else "❌"
            lines.append(f"- {icon} **{chk.name}**: {chk.detail}")

    lines.append("")
    return "\n".join(lines)
