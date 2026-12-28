# Parser PSH (`parser-psh`)

> **Parser for Plugins, Skills & Hooks** — CLI: `ppsh`

Convertitore/transpiler ibrido (deterministico + LLM opzionale, ispirato a [Graphify](https://github.com/safishamsi/graphify)) per leggere configurazioni di un coding agent (**Plugin, Skill, Hook, Subagent, Rules e MCP**) e adattarle a un altro harness, generando:

- un pacchetto nativo pronto all'uso (senza modificare i sorgenti originali);
- un `REPORT.md` trasparente a 3 fasce (**100% / ~50% / 0%-mancante**);
- un database dichiarativo estensibile (`model`, `kind`, `command`, `description`, `canonical`, `contract`).

## Stato del progetto

In fase di bootstrap (`v0.1` pianificata: conversione offline end-to-end **Claude Code → Antigravity** con [`DioDiAltro/beltline`](https://github.com/DioDiAltro/beltline) come prima fixture reale).

Tutti i dettagli architetturali, lo schema del DB, il report di compatibilità e la roadmap sono in [DESIGN.md](DESIGN.md).

## Requisiti previsti

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
