# Parser PSH (`parser-psh`) — Design Blueprint

> **Nome progetto:** Parser PSH (*Plugins, Skills & Hooks*)  
> **Repository:** `parser-psh`  
> **Comando CLI:** `ppsh`  
> **Stato:** Design iniziale pronto per l'avvio della nuova repository

---

## 1. Cos'è e perché esiste

**`ppsh`** è un convertitore/transpiler ibrido (deterministico + LLM opzionale, ispirato a **Graphify**) che legge configurazioni di un coding agent sorgente — **Plugin, Skill, Hook, Subagent, Rules e MCP** — e le adatta a un coding agent target, producendo:

1. Un **pacchetto nativo target** pronto all'uso (senza mai modificare i file sorgenti).
2. Un **`REPORT.md` trasparente a 3 fasce** (100% / ~50% / 0%-mancante) che dichiara cosa è stato convertito fedelmente, cosa adattato e quali gap architetturali reali esistono.
3. Un **database dichiarativo estensibile** che cresce nel tempo quando nuove mappature o adattatori vengono validati.

### Cosa **non** promette
- Non promette conversioni magiche al 100% per eventi runtime proprietari, allow-list di permessi o formati interni non documentati (es. `transcript.jsonl`). Quando manca un equivalente, **`ppsh` lo dichiara esplicitamente** (o propone un workaround `[AI-DRAFT]`) invece di generare configurazioni che falliscono in silenzio.

---

## 2. Stack tecnico

**Python 3.11+ distribuito con `uv`** — scelta allineata sia alla preferenza personale sia a **Graphify** (`uv tool install graphifyy` / `pip install graphifyy`).

| Ruolo | Scelta consigliata | Motivo |
|---|---|---|
| Core CLI & engine | Python 3.11+ (`uv`, `pyproject.toml`) | Ottimo per parsing YAML/JSON/TOML, grafi leggeri, prompt/text processing e integrazione LLM; installazione rapida via `uv tool install`. |
| Validazione schemi | `pydantic` | Modelli rigorosi per IR, record del DB e contratti payload (es. strict protojson). |
| CLI | `typer` (o `click`) | Comandi puliti, `--help` leggibile, zero boilerplate. |
| Config / DB | YAML o JSON versionati in git | Leggibili, diffabili, facili da contribuire tramite PR. |
| Test | `pytest` | Fixture reali (es. snapshot di `beltline`) e smoke test sugli shim generati. |
| Shim runtime generati | **Stesso linguaggio dello script wrappato** | Se un hook è in Node.js (come `beltline`), lo shim generato resta Node.js puro senza aggiungere dipendenze runtime Python a chi usa il plugin convertito. |

---

## 3. Architettura

```mermaid
flowchart TD
    A["Sorgente (es. Claude Code)"] --> B["Input Adapter (Parser deterministico)"]
    B --> C["IR Comune + DAG leggero in memoria"]
    D[("Knowledge DB (comando | descrizione | modello)")] <--> E["Conversion Engine"]
    C --> E
    E -->|"--no-llm (offline)"| F["Trasformazioni deterministiche + Shim noti"]
    E -->|"--llm (BYOK / Ollama) o --emit-tasks (skill ospite)"| G["Adattamento semantico + Bozze [AI-DRAFT]"]
    F --> H["Output Emitter (Plugin nativo target)"]
    G --> H
    H --> I["Check / Smoke Test minimi"]
    I --> J["REPORT.md (100% / ~50% / 0%)"]
```

### A. IR Comune + DAG leggero in memoria
Non serve un database a grafo pesante (es. Neo4j): basta un **DAG JSON/Python in memoria** costruito staticamente con parser + regex/AST.

**Perché il grafo ha utilità reale su plugin complessi (come `beltline`):**
1. **Propagazione d'impatto:** se manca un evento (`SubagentStop`), il grafo mostra tutta la catena a valle (`SubagentStop → cost-meter.js → costs.jsonl → costs.js → lessons`).
2. **Estrazione selettiva (closure):** convertendo una sola skill (es. `verify`), `ppsh` include esattamente gli agenti e script necessari (`inspector`, `scout`, `reviewer`, `cacciatori`) lasciando fuori il resto (`worktree.js`).
3. **Gap nascosti:** evidenzia archi spezzati come `guard-bash.js --legge--> payload.agent_type --prodotto-da--> Claude Hook Runtime` quando il target non fornisce quell'arco.

*(Su una singola `SKILL.md` o pochi file di regole il grafo resta trasparente / a un nodo solo, senza complicazioni.)*

### B. Knowledge DB dichiarativo (`comando | descrizione | modello`)
Per evitare un'esplosione $N^2$ di regole coppia-per-coppia, il DB è organizzato **per modello/harness** (un file per ciascuno: `claude-code.yaml`, `antigravity.yaml`, `cursor.yaml`, `codex.yaml`, `gemini-cli.yaml`).

Struttura base snella voluta nel design: **`comando`**, **`descrizione`**, **`modello`**, arricchita con pochi campi opzionali per evitare conversioni ambigue:

```yaml
# db/entries/claude-code.yaml (esempio concettuale)
- model: claude-code
  kind: event            # tool | event | field | env_var | frontmatter_key | model_tier | format
  command: SubagentStop
  description: Fires when a spawned subagent finishes its execution loop.
  canonical: event.subagent_stop
  contract:
    payload_fields: [agent_type, agent_id, agent_transcript_path, last_assistant_message, stop_hook_active]
    output_block: { decision: block, reason: string }

# db/entries/antigravity.yaml (esempio concettuale)
- model: antigravity
  kind: event
  command: Stop
  description: Fires when the main execution loop terminates.
  canonical: event.session_stop
  contract:
    payload_fields: [executionNum, terminationReason, fullyIdle, continuationActive]
    output_continue: { decision: continue, reason: string }
    notes: "Non scatta per singoli subagent; solo sul loop principale."
```

**Lookup a due fasi:**
1. **Fast path deterministico:** match esatto tramite `canonical` (e schemi noti) → zero ambiguità, zero costo LLM, grado `exact` o `shim`.
2. **Fallback semantico per descrizione:** quando manca il `canonical`, cerca nello stesso `kind` del target usando la `descrizione` (keyword/embedding/LLM). Ogni match trovato così nasce **sempre** come `inferred` / `partial` nel `REPORT.md`, mai applicato silenziosamente.

**Gradi di fedeltà della mappatura:**
- `exact` — stessa semantica 1:1 (es. `Read` → `read_file`).
- `shim` — stessa semantica, cambia formato/payload (es. `PreToolUse` con adapter stdin/stdout).
- `partial` / `inferred` — simile ma non identico, o trovato per descrizione (es. `SubagentStop` → `Stop`, `PostToolUse.additionalContext` → `PreInvocation.injectSteps`). **Obbligatorio segnalare la differenza.**
- `missing` — nessun equivalente (es. `payload.agent_type`, formato interno di `transcript.jsonl`).

**Effetto volano (self-growing DB):**
Una mappatura trovata per descrizione o uno shim generato da LLM possono essere promossi nel DB locale una volta validati dall'utente (`ppsh db promote`), diventando deterministici e gratuiti alle esecuzioni successive.

### C. Engine ibrido "alla Graphify" (3 modalità d'uso)
1. **Offline deterministico (`--no-llm`, default):** gratis, riproducibile, veloce. Converte tutto ciò che è strutturale/noto, applica shim esistenti, genera `REPORT.md` e mette in coda i pezzi `needs_llm`.
2. **CLI con LLM (`--llm`, BYOK / Ollama):** usa API key configurata per riscrivere i testi in linguaggio naturale (`SKILL.md`, `agents/*.md`), risolvere mappature ambigue tramite `descrizione` e — con `--fill-missing` — generare bozze di adattatori/pezzi mancanti per il target.
3. **Modalità skill / agent ospite (`--emit-tasks`):** esporta un JSON compatto dei soli frammenti ambigui (`needs_llm`) così l'agent in cui stai già lavorando (Claude Code, Antigravity, Codex…) li risolve **senza bisogno di una API key separata**.

### D. Formati diversi & guardrail per `[AI-DRAFT]`
- **Formati noti:** trasformazione **sempre** deterministica e testata (frontmatter YAML, `hooks.json`, schemi JSON stdin/stdout, path relativi / env var di plugin).
- **Formati sconosciuti o pezzi mancanti con `--fill-missing`:**
  1. Tutto ciò che è scritto dall'LLM viene marcato **`[AI-DRAFT]`** nel `REPORT.md` (separato dal deterministico).
  2. Viene sottoposto a un **check minimo automatico** (validazione JSON contro schema target, `node --check` / `python -m py_compile`, smoke test con payload finto).
  3. Se il gap è **strutturale del target**, l'LLM non deve fingere che la feature esista: deve produrre un **workaround esplicito** (es. checklist dentro una skill) spiegando cosa cambia.

---

## 4. `REPORT.md` a 3 fasce

Ogni esecuzione produce un `REPORT.md` immediatamente leggibile:

- **✅ 100% — Convertito (deterministico):** file/mappature `exact` o `shim` validati.
- **🟡 ~50% — Adattato / Da verificare:** mappature `partial`/`inferred`, prompt riscritti, bozze `[AI-DRAFT]`, shim con differenze di timing/semantica.
- **🔴 0% — Mancante / Azione richiesta:** gap strutturali del target, campi o eventi `missing`, formati sconosciuti non ancora risolti offline (con impatto propagato dal DAG!).

---

## 5. Esempi CLI

```bash
# 1. Solo analisi offline (dry-run): grafo, DB locale, REPORT.md, nessuna scrittura del pacchetto
ppsh convert DioDiAltro/beltline --from claude --to antigravity --dry-run

# 2. Conversione offline: converte tutto ciò che è deterministico e segnala il resto in REPORT.md
ppsh convert ./beltline --from claude --to antigravity -o ./beltline-agy

# 3. Conversione completa con LLM: adatta prompt e genera bozze [AI-DRAFT] per i pezzi mancanti
ppsh convert DioDiAltro/beltline --from claude --to antigravity --llm --fill-missing -o ./beltline-agy

# 4. Modalità agent ospite (senza API key): esporta la coda JSON di soli frammenti ambigui
ppsh convert ./beltline --from claude --to antigravity --emit-tasks

# 5. Promuove nel DB locale una mappatura/bozza validata dal REPORT.md
ppsh db promote ./beltline-agy/REPORT.md
```

---

## 6. Caso studio di riferimento: `DioDiAltro/beltline` (v0.3.1, 41 file)

Verificato direttamente sul repository reale — è la **prima fixture di test perfetta** per la v0.1 (`Claude Code → Antigravity`).

### ✅ 100% / Quasi 1:1
- `.claude-plugin/plugin.json` → `plugin.json` nella root del plugin.
- Script Node puri senza dipendenze: `scripts/worktree.js`, `scripts/bite.js`, `skills/sweep/check.js`.
- Struttura delle 9 skill (`capo`, `council`, `design`, `ledger`, `lessons`, `recruit`, `schematic`, `sweep`, `verify`) in `skills/<name>/SKILL.md` (garantendo `name` matching cartella + `description`).

### 🟡 ~50% / Adattamento semantico + shim
- **Corpo delle 9 skill:**
  - `${CLAUDE_PLUGIN_ROOT}` → `PLUGIN_ROOT` / path relativi al plugin.
  - `Agent` / `subagent_type: beltline:worker` / `SendMessage` → `invoke_subagent` / `send_message`.
  - Tier modelli `haiku → sonnet → opus → fable` con `effort` → tier equivalenti target / tabella configurabile.
  - Nomi tool nei prompt (`Read`, `Edit`, `Write`, `Bash`, `Grep`, `Glob`) → `read_file`, `edit_file`, `write_file`, `run_command`.
  - Comandi shell `cd <checkout> && …` (incompatibili con Windows PowerShell 5.1).
  - Riferimenti opzionali a `superpowers:*` (mantenuti come fallback opzionale).
- **7 subagent** (`worker`, `inspector`, `scout`, `reviewer`, `silent-failure-hunter`, `test-analyzer`, `simplifier`):
  - `agents/<name>.md` con `subagent: true`, `mainAgent: false`, `tools: [...]` mappati (`Read/Glob/Grep` → `read_file`, `Edit/MultiEdit` → `edit_file`, `Write` → `write_file`, `Bash` → `run_command, manage_task`).
  - Rimuovere `model`, `effort`, `disallowedTools` (basta non concedere tool di delega).
- **Hook schema & shim I/O** (`hooks/hooks.json` → `hooks.json` **alla root** del plugin nativo):
  - Struttura top-level `{ "<nome-hook>": { "<Evento>": [...] } }` e `command` stringa unica (non `command` + `args`).
  - Matcher tool: `Bash|PowerShell` → `run_command`; `Edit|Write|MultiEdit|NotebookEdit` → `edit_file|write_file`; `Agent|Task|Bash|PowerShell|Read` → `invoke_subagent|run_command|read_file`.
  - Traduzione payload (snake_case Claude ↔ camelCase strict protojson Antigravity):
    - `tool_input.command` ↔ `toolCall.args.CommandLine`
    - `deny()` (`hookSpecificOutput.permissionDecision`) ↔ `{ "decision": "deny", "reason": "..." }`
    - `SessionStart` `addContext()` (`context-restore.js`) ↔ `{ "injectSteps": [{ "systemMessage": { "systemMessage": "..." } }] }`
    - **`PostToolUse` non supporta `additionalContext`** (solo `overwriteResult`): `context-meter.js` va spostato su **`PreInvocation`** (con debounce su file di stato in `scratch/`).
  - Soluzione pulita: **shim Node.js** iniettato davanti agli script esistenti senza riscrivere la logica di `guard-bash.js` e `guard-files.js`.

### 🔴 0% / I 3 veri gap architetturali
1. **Assenza di `SubagentStop`:** `done-gate.js` e `cost-meter.js` girano quando termina un singolo subagent; Antigravity espone `SessionStart`, `PreToolUse`, `PostToolUse`, `PreInvocation`, `PostInvocation`, `Stop`. *Workaround:* verifica report esplicita dentro `verify`/`capo` o su `Stop` con consapevolezza del cambio di semantica.
2. **Assenza di `agent_type` in `PreToolUse`:** i muri di `beltline` valgono *solo* per i subagent del kit (`beltline:worker`, ecc.), non per capo/utente. Senza `agent_type` nel payload JSON, il filtro va ripensato (es. per worktree/branch del task).
3. **Formato interno di `transcript.jsonl` diverso:** `context-meter.js`, `cost-meter.js` e `capo-meter.js` parsano `message.usage.*` e blocchi `tool_use`/`tool_result` specifici di Claude Code. *Impatto DAG:* anche `scripts/costs.js` e la parte costi di `lessons` dipendono da `costs.jsonl`.

---

## 7. Struttura proposta della repository

```text
parser-psh/
├── pyproject.toml              # Pacchetto Python (uv), entry point CLI: ppsh
├── README.md
├── DESIGN.md                   # Questo documento
├── db/
│   ├── schema.json             # Schema validazione per le schede DB
│   └── models/
│       ├── claude-code.yaml
│       ├── antigravity.yaml
│       ├── cursor.yaml         # (v0.2+)
│       └── codex.yaml          # (v0.2+)
├── src/
│   └── ppsh/
│       ├── cli.py              # Comandi: convert, db promote, inspect
│       ├── ir.py               # Modelli Pydantic IR + DAG dipendenze
│       ├── db.py               # Loader DB + lookup 2-fasi (canonical + descrizione)
│       ├── parsers/
│       │   └── claude_code.py
│       ├── emitters/
│       │   └── antigravity.py
│       ├── shims/
│       │   └── templates/      # Template shim (es. hook-bridge-node.js)
│       ├── llm.py              # Layer opzionale BYOK / Ollama / --emit-tasks
│       ├── validator.py        # Smoke test / validazione JSON e sintassi
│       └── report.py           # Generatore REPORT.md (100% / ~50% / 0%)
├── skill/
│   └── SKILL.md                # Skill per usare ppsh direttamente dentro un agent ospite
└── tests/
    ├── fixtures/               # Mini-plugin di test + snapshot struttura beltline
    └── test_*.py
```

---

## 8. Roadmap decisa

- **v0.1 (MVP offline end-to-end su `beltline`):**
  - Python 3.11+ con `uv`, CLI minima: `ppsh convert <src> --from claude --to antigravity [--dry-run] [-o <out>]` e `ppsh inspect <src>`.
  - `db/models/claude-code.yaml` + `db/models/antigravity.yaml` (`model`, `kind`, `command`, `description`, `canonical`, `contract`).
  - Parser deterministico `claude_code.py` (manifest, `skills/`, `agents/`, `hooks/hooks.json`, script collegati, eventuali `rules/` e MCP).
  - IR Pydantic + DAG leggero in memoria (dipendenze e propagazione dei gap).
  - Emitter `antigravity.py` (`plugin.json`, `skills/`, `agents/`, `hooks.json` alla root, script puri).
  - Shim Node.js per `PreToolUse` e `SessionStart` + **smoke test automatici** (payload finto Antigravity in stdin → validazione output strict camelCase in stdout).
  - `REPORT.md` a 3 fasce (100% / ~50% / 0%) con elenco puntuale di ciò che andrà in coda `needs_llm` (senza ancora chiamare alcun LLM).
- **v0.2 (Ibrido alla Graphify):** `--llm` (BYOK / Ollama), `--fill-missing` con marker `[AI-DRAFT]` + smoke validation, `--emit-tasks` + `skill/SKILL.md` (modalità agent ospite senza API key), `ppsh db promote`.
- **v0.3 (Multi-harness):** aggiungere `cursor.yaml`, `codex.yaml`, `gemini-cli.yaml`, conversioni bidirezionali (`antigravity → claude`, ecc.) ed estrazione selettiva di una singola skill tramite closure sul DAG.

---

## 9. Appendice — Ottimizzazione comunicazione inter-agente

Nota emersa durante la progettazione (separata dal transpiler, utile per eventuali plugin generati o per un'evoluzione futura):

- **Ciò che funziona già e fa risparmiare davvero:** messaggi strutturati compatti (JSON minimo) + **pass-by-reference** (path di file, commit hash, righe fallite) al posto di prosa o log completi, e **orchestrazione deterministica in codice** per i passaggi `Agente A → Check → Agente B` che non richiedono di ripassare ogni volta dall'orchestratore LLM ("capo").
- **Ciò che oggi non conviene/non è praticabile nei coding agent:** comunicazione diretta senza token in spazio latente / KV-cache tra agenti — richiede lo stesso modello/pesi (incompatibile via API chiuse e tra tier diversi), fa perdere debuggabilità e validabilità da parte degli hook (`done-gate.js`), e incide molto meno della dimensione del contesto riletto a ogni turno.

---

## 10. Checklist rapida per aprire la nuova repo

- [x] Verificata disponibilità nomi (controllo del 2026-12-23):
  - **PyPI:** `parser-psh` libero (404), `ppsh` libero (404), `parserpsh` libero (404).
  - **GitHub:** nessun repository chiamato esattamente `parser-psh` (4 match solo per nomi simili come `pshParser`/`Param_Parser`); `ppsh` invece ha già 386 repo correlati — quindi `parser-psh` come nome repo + `ppsh` come comando CLI è la scelta migliore.
- [ ] Inizializzare progetto con `uv init --package`.
- [ ] Copiare questo documento come `DESIGN.md` nella root della repo.
- [ ] Implementare `v0.1` partendo da `db/models/claude-code.yaml` + `db/models/antigravity.yaml` usando `DioDiAltro/beltline` come prima fixture end-to-end.
