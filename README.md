# Parser PSH (`parser-psh`)

> **Parser for Plugins, Skills & Hooks** — CLI: `ppsh`

Convertitore/transpiler ibrido (deterministico + LLM opzionale, ispirato a [Graphify](https://github.com/safishamsi/graphify)) per leggere configurazioni di un coding agent (**Plugin, Skill, Hook, Subagent, Rules e MCP**) e adattarle a un altro harness, generando:

- un pacchetto nativo pronto all'uso (senza modificare i sorgenti originali);
- un `REPORT.md` trasparente a 3 fasce (**✅ 100% / 🟡 ~50% / 🔴 0%-mancante**) con propagazione d'impatto dal DAG delle dipendenze;
- un database dichiarativo estensibile per modello (`db/models/*.yaml`) con lookup a due fasi (`canonical` + fallback semantico su `description`) e promozione locale (`ppsh db promote`).

Tutti i dettagli architetturali sono in [DESIGN.md](DESIGN.md).

---

## Requisiti e installazione

- Python 3.11+
- [`uv`](https://docs.astral.sh/uv/)
- Node.js (opzionale, per `node --check` e smoke test sugli shim JS)

```bash
# Installazione locale per sviluppo
uv sync

# Oppure installazione globale della CLI `ppsh`
uv tool install .
```

---

## Comandi principali

```bash
# 1. Ispezione di un plugin locale o direttamente da GitHub (auto-rileva Claude Code o Antigravity)
ppsh inspect ./mio-plugin
ppsh inspect DioDiAltro/beltline

# 2. Dry-run offline: genera solo REPORT.md su stdout senza scrivere file
ppsh convert ./mio-plugin --from claude --to antigravity --dry-run

# 3. Conversione offline deterministica (target: antigravity, claude, cursor, codex, gemini-cli)
ppsh convert DioDiAltro/beltline --from claude --to antigravity -o ./beltline-agy
ppsh convert DioDiAltro/beltline --from claude --to cursor -o ./beltline-cursor
ppsh convert DioDiAltro/beltline --from claude --to codex -o ./beltline-codex
ppsh convert DioDiAltro/beltline --from claude --to gemini-cli -o ./beltline-gemini

# 4. Estrazione selettiva di una singola skill tramite closure sul DAG
ppsh convert ./mio-plugin --from claude --to antigravity --skill verify -o ./verify-only

# 5. Modalità agent ospite (senza API key): esporta la coda compatta ppsh-tasks.json
ppsh convert ./mio-plugin --from claude --to antigravity --emit-tasks -o ./mio-plugin-agy

# 6. Modalità LLM (BYOK / Ollama) con generazione workaround [AI-DRAFT]
ppsh convert ./mio-plugin --from claude --to antigravity --llm --fill-missing -o ./mio-plugin-agy

# 7. Conversione bidirezionale (Antigravity -> Claude Code)
ppsh convert ./mio-plugin-agy --from antigravity --to claude -o ./mio-plugin-claude

# 8. Knowledge DB: lista modelli e promozione di mappature validate da REPORT.md
ppsh db list
ppsh db promote ./mio-plugin-agy/REPORT.md
```

---

## Stato implementazione

- **`v0.1` (Offline `claude-code → antigravity`):** parser deterministico, IR Pydantic + DAG in memoria, Knowledge DB (`claude-code.yaml`, `antigravity.yaml`), shim Node.js (`scripts/ppsh-hook-bridge.js`), validazione + smoke test e `REPORT.md` a 3 fasce.
- **`v0.2` (Ibrido):** `--emit-tasks` (`ppsh-tasks.json`), `--llm` / `--fill-missing` (BYOK / Ollama) con marker `[AI-DRAFT]`, `ppsh db promote` / `ppsh db list` e [skill/SKILL.md](skill/SKILL.md).
- **`v0.3+` (Multi-harness, `owner/repo` & bidirezionale):** Knowledge DB ed emitter dedicati per `antigravity`, `claude-code`, `cursor`, `codex` e `gemini-cli`; supporto diretto `owner/repo` da GitHub; estrazione selettiva `--skill` via closure DAG; conversione bidirezionale `antigravity → claude-code`; CI GitHub Actions.
- Validato end-to-end su [`DioDiAltro/beltline`](https://github.com/DioDiAltro/beltline) e su `claude-audit-kit`.

---

## Test

```bash
uv run pytest -v
```
