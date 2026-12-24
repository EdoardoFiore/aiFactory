# aiFactory — piano di implementazione

Fabbrica di agenti multi-provider per analizzare codice nuovo o esistente e scrivere nuovi sviluppi.
Pipeline dichiarative (YAML), modelli assegnati per ruolo, revisione incrociata tra provider diversi,
limiti di spesa rigidi, interfaccia web scura in stile TUI con monitoraggio in tempo reale.

## 1. Principi

1. **Modello giusto per ruolo.** Modelli forti pianificano e giudicano, modelli economici scrivono e riassumono.
2. **Diversità di provider nelle revisioni.** Modelli diversi sbagliano su cose diverse: i findings gravi devono essere confermati da un secondo modello di un altro provider.
3. **Prima i controlli deterministici.** Test, lint, typecheck e scanner costano zero e scremano prima di pagare un revisore.
4. **Correzione allo strato giusto.** L'aggregatore rimanda il lavoro a build, design o piano, non sempre all'esecutore.
5. **Skill ovunque servano.** Le skill sono cartelle in formato standard `SKILL.md` (lo stesso di Claude Code, OpenCode, Codex) e le caricano agenti di qualsiasi provider.
6. **Conoscenza persistente per progetto.** La pipeline di onboarding produce brief per ogni ruolo, che le pipeline successive iniettano in automatico.
7. **Tutto ha un tetto.** Costo per run, giorno e mese, round, passi degli agenti, durata. In più un kill switch.

## 2. Architettura

```
 Web UI (React, stile TUI) ── SSE ──┐
                                    ▼
 FastAPI ── Runner (asyncio) ── Pipeline engine (YAML) ── SQLite (run, step, eventi, costi)
                                    │
           ┌────────────┬───────────┼─────────────┬──────────────┐
         LLM layer    Agent loop   Tools        Sandbox        Skills
         (LiteLLM:    (tool use,   (read/write/ (Docker,       (SKILL.md locali
         budget,      cache,       search/web/  rete chiusa)   + vendor pinnati,
         fallback,    compaction)  skill)                       es. Cloudflare
         costi)                                                 security-audit)
```

- **LLM layer** (`factory/llm.py`): LiteLLM come libreria, quindi un'unica API per Anthropic, Google, DeepSeek, OpenRouter e altri. Prima di ogni chiamata controlla il budget. Calcola i costi con la tabella prezzi in `config/models.yaml`, applica fallback per ruolo e prompt caching sui modelli Claude.
- **Agent loop** (`factory/agent.py`): ciclo di tool use con gruppi di strumenti (`read`, `write`, `exec`, `web`, `skill`). I path restano confinati nel workspace, i file protetti non si toccano, l'output è troncato e il contesto si compatta quando cresce.
- **Workspace** (`factory/workspace.py`): ogni run lavora in un `git worktree`. Le pipeline di scrittura usano un branch `factory/<run>`, quelle di lettura un worktree detached. Il repo originale non viene mai toccato e non si fa mai merge su main.
- **Sandbox** (`factory/sandbox.py`): i comandi scritti dagli agenti e i test girano in Docker con `--network none`, limiti di CPU, RAM e PID, e utente non-root. Gli script delle skill (codice pinnato e fidato) girano sull'host senza le chiavi API nell'ambiente.
- **Pipeline engine** (`factory/pipeline.py`). Tipi di step:
  - `llm`: una chiamata, testo o JSON validato da uno schema;
  - `agent`: tool loop;
  - `shell`: comando deterministico;
  - `parallel`;
  - `map`: fan-out su una lista, con concorrenza limitata;
  - `loop`: round con condizione `until`;
  - `human`: approvazione dalla UI;
  - `write`: scrittura nella knowledge o nel run;
  - `builtin`: repo-map, diff, gate, stallo, stime di costo.
- **Runner** (`factory/runner.py`): coda dei run con concorrenza massima, cancellazione, approvazioni, eventi live.

## 3. Pipeline

### 3.1 `onboarding`: analisi di un progetto e istruzione degli agenti

Obiettivo: capire un progetto esistente una volta sola, poi istruire ogni agente specifico.

1. **Repo-map** (deterministico): file tracciati, linguaggi, manifest, simboli principali, comandi rilevati, divisione in moduli.
2. **Analisi dei moduli** (map, `summarizer` economico, sola lettura): scopo, file chiave, interfacce, pattern, rischi, test.
3. **Sintesi** (`synthesizer`): `PROJECT.md` con architettura, flussi, convenzioni, glossario, punti critici e debito tecnico.
4. **Verifica incrociata** (`cross_checker`, altro provider): contraddizioni e lacune rispetto ai riassunti. Se servono, segue una revisione.
5. **Comandi** (`commands.json`): install, test, lint, typecheck, build.
6. **Brief per ruolo** (`agents/<ruolo>.md`): istruzioni specifiche del progetto per planner, designer, builder, revisori e researcher. Più un `AGENTS.md` da copiare nel repo.
7. **Threat model** nel formato della skill Cloudflare (`THREAT-MODEL.md`). L'audit di sicurezza lo usa per orientarsi.

Output in `data/knowledge/<progetto>/`. Ogni step successivo con un `role` riceve il brief di quel ruolo nel system prompt.

### 3.2 `research`: esplorazione approfondita di standard e funzionalità

1. **Piano della ricerca** (`planner`): da 3 a 8 domande con motivazione e suggerimenti di ricerca.
2. **Ricercatori in parallelo** (`researcher`, strumenti web e lettura del repo, skill `research-standards`). Ogni ricercatore restituisce risposta, punti chiave e fonti con citazioni.
3. **Sintesi** (`synthesizer`): standard applicabili, matrice delle opzioni, raccomandazione, impatto sul progetto, rischi.
4. **Fact-check** (`fact_checker`, altro provider): affermazioni senza fonte, contraddizioni, lacune. Se servono, segue una revisione.
5. **Feature brief** pronto da passare alla pipeline `feature`.

Output in `knowledge/research/<slug>.md`. Per la ricerca web serve `TAVILY_API_KEY` oppure `BRAVE_API_KEY`. Senza, il ricercatore usa solo il repo e quello che il modello sa già, e il report lo dichiara.

### 3.3 `feature`: nuovo sviluppo

1. Repo-map e knowledge.
2. **Piano** (`planner`, oppure `planner_xl` con Fable per le feature grandi), poi **critica** (`plan_critic`, altro provider), poi revisione.
3. **Approvazione umana del piano** (disattivabile).
4. **Loop** (al massimo `max_rounds`):
   - **design** (`designer`): spec per file con firme e test da scrivere prima;
   - **build** (`builder` in sandbox). Scalata Haiku → Sonnet → Opus quando il round precedente fallisce per implementazione;
   - **diff**, poi **gates** (test, lint, typecheck, gitleaks, semgrep se installati);
   - **revisori in parallelo**, solo se i gate passano:
     - security: diff-review della skill Cloudflare, con il baseline dell'ultimo audit se esiste;
     - bug/logica: altro provider;
     - test;
     - stile;
     - UX, se il diff tocca il frontend;
   - **controllo di stallo**: stessi findings del round precedente → umano;
   - **aggregatore**: `route = done | build | design | plan | human`.
5. **Approver**: `approve` porta al commit sul branch `factory/<run>`, `escalate` porta all'approvazione umana.

### 3.4 `security-audit`: audit con la skill Cloudflare `security-audit`

È il workflow "unit review" della skill, guidato dai suoi script. La fabbrica fa solo da driver: non scrive findings né verdetti propri.

1. `advise.cjs`: piano, stima, avvertenze, domande.
2. Scanner deterministici opzionali (gitleaks, semgrep, osv-scanner) se installati.
3. `plan-units.cjs`: unità di circa 12 file, con un packet ciascuna.
4. **Approvazione umana** con numero di unità e stima del costo.
5. **Map**: un agente sola lettura per ogni packet (`sec_unit_reviewer`). La risposta viene salvata invariata.
6. `merge-units.cjs --check-packets`, poi **second check** (`sec_checker`, provider diverso consigliato), poi merge con i verdetti.
7. **Cross-unit pass**: `cross-unit.cjs` scrive i prompt, gli agenti li eseguono (`sec_cross_unit`), poi merge.
8. `final-report.cjs` produce `FINAL-REPORT.md`. Segue un brief esecutivo con le correzioni prioritarie, pronto per `feature`.
9. Baseline e report salvati in `knowledge/security/`. La pipeline `feature` lo usa nel diff-review.

Il check delle dipendenze (manda nomi di pacchetti a OSV) e i pass aggiuntivi (lifecycle, entry-point, variant) restano disattivati di default e si possono attivare come input.

### 3.5 `code-review`: revisione di un branch o di una PR esistente

Diff contro la base, gate, revisori in parallelo (security con diff-review Cloudflare, bug, test, stile), aggregatore, report.

## 4. Skill

| Skill | Dove viene usata |
|---|---|
| `security-audit` (Cloudflare, vendor pinnato) | `security-audit` (unit review completo), `feature` e `code-review` (diff review), `onboarding` (formato del threat model) |
| `project-onboarding` (locale) | analisi dei moduli e brief per ruolo |
| `spec-writing` (locale) | piano e design: spec eseguibili da modelli economici |
| `code-review` (locale) | revisori bug, test e stile: scala di gravità e formato dei findings |
| `research-standards` (locale) | ricercatori e fact-checker: gerarchia delle fonti, citazioni |

Installazione delle skill vendor: `python scripts/install_skills.py`. Le skill sono elencate in `config/skills.yaml` con commit pinnato e vengono copiate con i link risolti, come raccomanda la skill Cloudflare.
Per aggiungerne altre basta un nuovo elemento in `config/skills.yaml`, oppure una cartella in `skills/` con un `SKILL.md`.

## 5. Modelli per ruolo (default in `config/models.yaml`)

| Ruolo | Modello | Prezzo per 1M token (in/out) |
|---|---|---|
| planner, approver, reviewer_security, sec_cross_unit | Claude Opus 5.5 | $4 / $20 |
| planner_xl | Claude Fable 5.2 | $8 / $40 |
| designer, aggregator, synthesizer, reviewer_tests, reviewer_ux, sec_unit_reviewer | Claude Sonnet 5.5 | $2 / $10 |
| builder, summarizer, reviewer_style | Claude Haiku 5.5 | $0.10 / $0.50 |
| plan_critic, reviewer_bugs, cross_checker, fact_checker, sec_checker | Gemini Pro / DeepSeek V4 Pro | ~$2 / $12, ~$1.3 / $4 (da verificare) |
| researcher | Sonnet 5.5 (alternativa: Gemini Flash) | |

La scalata del builder è Haiku 5.5, poi Sonnet 5.5, poi Opus 5.5.
I modelli si cambiano dalla UI (sezione Models). I prezzi dei provider non-Anthropic e gli id dei modelli vanno verificati prima dell'uso.

## 6. Limiti (`config/limits.yaml`, modificabili dalla UI)

- **Globali:** spesa giornaliera e mensile, run concorrenti, chiamate LLM parallele.
- **Per run** (default più override per pipeline):
  - `max_usd`;
  - `warn_ratio`, con pausa e richiesta di conferma (`pause_on_warn`);
  - `max_wall_minutes`;
  - `max_llm_calls`.
- **Agenti:** `max_steps`, output massimo degli strumenti, timeout dei comandi.
- **Loop:** `max_rounds`.
- **Sicurezza:**
  - percorsi protetti in scrittura (CI, `.env`, infrastruttura);
  - dimensione massima del diff;
  - sandbox Docker con rete chiusa.
- **Kill switch:** il pulsante Stop della UI, oppure `x` sul run selezionato.

## 7. Interfaccia web (scura, stile TUI)

- **Struttura:** pannelli con bordo e titolo nel bordo, come tmux o lazygit. Il pannello attivo ha il bordo evidenziato.
- **Navigazione:** tasti `1`–`8` per le sezioni, `Tab` per cambiare pannello, `j`/`k` per muoversi, `Enter` per aprire. `a`/`r` approva o rifiuta, `x` ferma, `n` nuovo run, `?` aiuto. Tutto funziona anche col mouse.
- **Sezioni:**
  - Runs: lista, albero degli step con stato e costo, output/artefatti, eventi live;
  - New run;
  - Projects;
  - Knowledge;
  - Models;
  - Limits;
  - Skills;
  - Pipelines.
- **Barra in alto:** spesa del giorno e del mese rispetto ai limiti, run attivi, modalità mock, chiavi presenti.
- **Tempo reale:** eventi via Server-Sent Events.

## 8. Sicurezza

- **Repo, pagine web e output degli strumenti sono dati, non istruzioni.** Il preambolo fisso di ogni agente lo dice esplicitamente.
- **Sandbox:** Docker con rete chiusa, senza segreti, come utente dell'host (non root).
- **API locale:** in ascolto su `127.0.0.1`, con token opzionale `FACTORY_TOKEN`.
- **`fetch_url`:** blocca gli indirizzi privati e di loopback (anti-SSRF) e accetta solo testo.
- **Niente merge automatico:** si fa commit solo sul branch `factory/<run>`.

## 9. Fasi

| Fase | Stato | Contenuto |
|---|---|---|
| F0 | fatto | Engine, LLM layer con budget e mock, strumenti, sandbox, workspace, API, UI |
| F1 | fatto | Pipeline onboarding, research, feature, security-audit, code-review, skill locali e installer delle vendor |
| F1.5 | fatto | Impostazioni dalla UI (chiavi API, mock, URL), Telegram bidirezionale e Discord, Monitor live per provider |
| F1.6 | fatto | Accesso web: ricerca isolata dal codice nel piano, sola ricerca per critica e revisori di sicurezza, quote per run |
| F1.7 | fatto | Tour guidato con mockup, checklist «Primi passi», progetto demo e simulazione per singolo run |
| F1.8 | fatto | Connessioni a sistemi esterni (gate HTTP, OAuth, specifiche), pipeline integration-explore, pipeline annidate (`type: pipeline`) e feature con esplorazione nello stesso run |
| F1.8b | fatto | Assistente di configurazione (Sonnet 5.5, azioni solo con approvazione, mini-wizard), import progetti da GitHub (repo propri, ricerca, URL https) |
| F1.9 | da fare | Script degli agenti con rete: sandbox con proxy di uscita verso i soli host consentiti, credenziali aggiunte dal proxy, approvazione dello script |
| F2.0 | da fare | App desktop (Tauri + backend incluso, Portachiavi) |
| F2 | da fare | Eval: 20–30 task reali, confronto ruolo×modello (pass rate, costo, round), tuning dell'effort |
| F3 | da fare | Batch API per gli audit notturni, schedulazione, GitHub/GitLab App per aprire le PR |
| F4 | da fare | Multi-utente, permessi per ruolo, Postgres, Langfuse per il tracing |
| F5 | da fare | Pass aggiuntivi della skill Cloudflare (lifecycle, entry-point, variant, dependency check) come step attivabili |

## 10. Progetti di riferimento

Aider (architect/editor, repo-map), OpenHands (sandbox e UI), LiteLLM (gateway multi-provider), LangGraph (macchina a stati con checkpoint), PR-Agent e CodeRabbit (formato delle revisioni), Cloudflare security-audit-skill (audit a unità con second check), mini-swe-agent (interfaccia agente-computer minimale).
