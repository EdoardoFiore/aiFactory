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
3. **Approvazione umana del piano** (disattivabile), poi **scenari nascosti** (`scenario_writer`): scenari di
   accettazione scritti da spec e piano, fuori dai prompt e dalle cartelle leggibili del builder.
4. **Loop** (al massimo `max_rounds`):
   - **design** (`designer`): spec per file con firme e test da scrivere prima;
   - **build** (`builder` in sandbox). Scalata Haiku → Sonnet quando il round precedente fallisce per implementazione; dal terzo round una diagnosi senza tool (`build_diagnoser`, Opus) spiega al builder perché i fix non tengono;
   - **diff**, poi **gates** (test, lint, typecheck, gitleaks, semgrep se installati);
   - **revisori in parallelo**, solo se i gate passano:
     - security: diff-review della skill Cloudflare, con il baseline dell'ultimo audit se esiste;
     - bug/logica: altro provider;
     - test;
     - stile;
     - UX, se il diff tocca il frontend;
     - scenari nascosti (`scenario_judge`): li esercita nella sandbox su una copia del workspace; al builder
       arrivano solo il titolo degli scenari falliti e il comportamento osservato;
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
| `spec-kit` (locale, template GitHub Spec Kit pinnati) | constitution, spec, plan e tasks nel formato Spec Kit |

Installazione delle skill vendor: `python scripts/install_skills.py`. Le skill sono elencate in `config/skills.yaml` con commit pinnato e vengono copiate con i link risolti, come raccomanda la skill Cloudflare.
Per aggiungerne altre basta un nuovo elemento in `config/skills.yaml`, oppure una cartella in `skills/` con un `SKILL.md`.

## 5. Modelli per ruolo (default in `config/models.yaml`)

| Ruolo | Modello | Prezzo per 1M token (in/out) |
|---|---|---|
| planner, approver, reviewer_security, build_diagnoser, sec_cross_unit | Claude Opus 5.6 (planner, approver e reviewer_security passano a Sonnet per lavoro piccolo e non sensibile: `light`/`light_if`) | $4 / $20 |
| planner_xl | Claude Fable 5.2 | $8 / $40 |
| designer, aggregator, interviewer, scenario_writer, reviewer_tests, reviewer_ux, sec_unit_reviewer | Claude Sonnet 5.6 | $2 / $10 |
| builder, summarizer, scenario_judge, reviewer_style | Claude Haiku 5.5 | $0.10 / $0.50 |
| plan_critic, reviewer_bugs, cross_checker, fact_checker, sec_checker | Gemini Pro / DeepSeek V4 Pro | ~$2 / $12, ~$1.3 / $4 (da verificare) |
| researcher | Sonnet 5.5 (alternativa: Gemini Flash) | |

La scalata del builder è Haiku 5.5, poi Sonnet; oltre, una sola chiamata Opus senza tool (`build_diagnoser`) invece di un loop agentico su Opus.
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
| F1.10 | fatto | Interviste: step `ask` (domande a turni dell'AI, risposte dal pannello o dalla CLI, persistenti e riusate nella ripresa), skill `spec-kit` e template pinnati (§11) |
| F1.11 | fatto | Progetto da zero (`new-project`): intervista, discovery sul web, opzioni e scelta dello stack, spec + constitution + ADR, `git init` locale registrato, repo GitHub opzionale con conferma, prima feature in un run separato (§11) |
| F1.12 | fatto | Feature spec-driven (clarify → specify → plan con `covers` → trace → build → converge nell'aggregatore → `specs/NNN-slug/` nel branch), onboarding che propone la constitution (§11) |
| F1.13 | fatto | Telegram come seconda interfaccia degli stessi oggetti: un messaggio vivo per run, domande `ask` con bottoni e risposte testuali, approvazioni e domande chiuse in place ovunque, deduplica, silenzioso col pannello in uso (§11) |
| F1.14 | fatto | Assistente operativo da Telegram (Sonnet): conversazione per chat, strumenti di verifica (attività, run, artefatti, branch), azioni con bottoni di conferma, tetto giornaliero, digest giornaliero, feature «solo progettazione» (§11) |
| F1.15 | fatto | Messaggi vocali trascritti su Telegram; digest con sintesi del modello (opzionale, a costo dichiarato) |
| F1.16 | fatto | Meno click: «Apri PR» a fine run con conferma, rilevamento dei comandi a fine prima feature di un progetto nuovo, «Nuova feature» dalla pagina del progetto (§11.7) |
| F1.17 | fatto (locale) | Demo verificabile: anteprima del prodotto dal branch del run (Docker locale, poi provider di preview), link nel report e su Telegram, spegnimento automatico (§11.8) |
| F1.18 | fatto | Assistente sul codice: modalità progetto con lettura del codice e della knowledge, instradamento verso le pipeline, intervento diretto `quick` col motore di Claude Code (Agent SDK) in sandbox, web solo lato server Anthropic con domini per progetto (sandbox resta offline), iterazione sullo stesso branch (§11.9) |
| F1.20 | fatto | Branch del progetto: albero dal branch principale con stato, run, PR, sovrapposizioni; unito anche con squash; pulizia con conferma; limite di branch aperti all'avvio, branch vuoti rimossi a fine run, avvisi dopo il run e nell'assistente |
| F1.21 | fatto | Git/GitHub dal pannello e dall'assistente: stato del principale rispetto a origin, pull solo avanzamento, run dal principale (pull facoltativo prima), pubblica, PR, unisci PR, aggiorna branch (merge/rebase con lease), cherry-pick, revert, merge locale, cancella; anteprima e job; pipeline sync-branch per i conflitti; hook git disattivati |
| F1.22 | fatto | CI: comandi dal workflow che controlla push/PR, dipendenze Node e strumenti di sistema nell'immagine preparata; stato GitHub Actions per progetto e branch, motivo del fallimento con log mascherati, sorveglianza dopo il push, pipeline ci-fix (anche automatica), sync-branch da una sorgente esterna, strumento ci_status dell'assistente |
| F1.25 | fatto | Sovrintendente elephant/goldfish: chat (Sonnet) che coordina task a scopo singolo (pipeline con blocco `task:`, Haiku), gate nel codice (critica del piano cross-provider, via dell'utente, controlli, revisione, verifica dell'esito, deroghe), schede di approvazione, dev box per chat spenta se inattiva, knowledge dopo la prima consegna, contesto sotto lo scalino di prezzo, menu a 5 voci, Attività con costi, Monitor con Docker, Telegram stessa chat senza doppioni (docs/OVERSEER.md) |
| F1.26 | fatto | Rifiniture: chiudere una scheda senza far partire un turno; immagini base scaricate dalla factory registrate e rimosse se nessun progetto le usa; modale per leggere e decidere piani e approvazioni; costi reali misurati con i ruoli attuali (modelli leggeri, scenari nascosti) |
| F1.17b | fatto | Ambiente del progetto come dato: Compose/devcontainer, servizi di appoggio (DB, cache, finto SMTP/S3/API), seed e variabili di test, stessa descrizione per test, anteprima e demo; classificazione A/B/C nell'onboarding (§11.10). Fatto: `environment.py` (compose/devcontainer, proposta dai manifest, livelli A/B/C, driver Docker locale), pagina del progetto «Ambiente», strumento `environment` e scheda di approvazione nella chat, servizi in dev box, controlli, goldfish e anteprime; da fare: sandbox delle pipeline offline |
| F1.23 | fatto | Telegram come menu pulito: home con highlights (notifiche, errori, allarmi), chat, riepilogo per periodo, monitor; sottomenu, indietro e home che ripuliscono la chat; una chat aperta viene riprodotta come se fosse nata lì; domande una alla volta con avanti, indietro e risposta libera, risposte mantenute |
| F1.24 | fatto | Tipo di deploy e sua prova: scelto in progettazione (ADR, condiziona lo stack), goldfish `package` che scrive configurazione e istruzioni di installazione, prova nella factory in container dedicati, controllo della consegna; account e dati demo solo dietro un flag (§11.12). Fatto: `deploy.py` (target come dato in deploy/target.json, prova in modalità immagine o script, controllo statico delle unit systemd), goldfish `package`, strumento `deploy` e controllo alla consegna, sezione «Installazione» del progetto; il deploy vero arriva con F1.19 |
| F1.19 | fatto | Ambiente demo esterno per progetto: chiave SSH generata dalla factory, impronta fissata, strumenti `demo_*` eseguiti dalla factory, modalità «solo comandi dichiarati» o «shell agente», sync dal branch, snapshot/reset, eventi e limiti (§11.11). Fatto: chiave e impronta, sync, comandi dichiarati o shell agente, controllo dell'URL, snapshot, pubblicazione con scheda, limiti ed eventi; da fare: anteprime su Docker remoto (`DOCKER_HOST=ssh://`) con reverse proxy |
| F1.9 | da fare | Script degli agenti con rete: sandbox con proxy di uscita verso i soli host consentiti, credenziali aggiunte dal proxy, approvazione dello script |
| F2.0 | da fare | App desktop (Tauri + backend incluso, Portachiavi) |
| F2 | in corso | Eval: suite `evals/` (6 scenari su un'app Flask: funzione + 5 tipi di deploy), esecuzione come job simulata o reale, misure per ruolo×modello (esito, costo, tempo, round), confronto con il giro precedente, pulizia completa (fatto 2026-12-28). Da fare: altre app (Node, PHP, con database) fino a 20–30 scenari, primo giro reale, tuning dell'effort sui dati |
| F3 | in corso | Fatto 2026-12-28: run programmati (Lavori → Programmati: pipeline di sola lettura a ora e giorni scelti, recupero dopo uno spegnimento, salto se il precedente lavora), Batch API Anthropic a metà prezzo per le chiamate semplici dei run programmati (ripiego sulla chiamata diretta), PR delle consegne con il resoconto della factory (controlli, revisioni, installazione, verificatore). App GitHub della factory al posto del token personale (manifest, installazione, token utente rinnovato da solo). Da fare: prova reale dell'app GitHub, merge request su GitLab, prova reale della Batch API |
| F3.5 | da provare | Costi del sovrintendente, da misurare con l'eval prima di adottarli (deciso 2026-12-28: per ora resta com'è). Delega più spinta: il codice lo scrivono solo i goldfish (il sovrintendente non modifica file del progetto), output di comandi e letture del sovrintendente tagliato (~4000 caratteri), ricerche ampie all'esploratore (contesto separato, torna un riassunto), riassunto anche a conversazione attiva oltre ~100k token di contesto, goldfish «quick-fix» leggero per le correzioni minime. Builder su DeepSeek (V4 Pro o Flash) tramite l'endpoint compatibile Anthropic, misurato con l'eval. Pro: contesto del sovrintendente piccolo (stima da ~10 $ a 1–2 $ su 5 giorni come quelli del 24–28 dicembre), tutto il codice passa da revisione e verifica. Contro: 1–3 min di avvio per goldfish, costo fisso per compiti minimi, sfumature perse nel passaggio, sovrintendente che si fida dei resoconti. Percorso con template di stack: non ora (resta la libertà su qualunque progetto) |
| F4 | da fare | Multi-utente, permessi per ruolo, Postgres, Langfuse per il tracing |
| F5 | da fare | Pass aggiuntivi della skill Cloudflare (lifecycle, entry-point, variant, dependency check) come step attivabili |
| F6 | da fare | aiFactory su Kubernetes: la factory gira come workload del cluster e sandbox, immagini preparate, dev box, anteprime, prove di deploy e proxy di uscita diventano pod; Docker sparisce dalla factory (eccezione da valutare: la prova delle immagini per il deploy su Docker, anche con Podman). Riprogettazione ammessa dove porta un guadagno (§11.13) |

## 10. Progetti di riferimento

Aider (architect/editor, repo-map), OpenHands (sandbox e UI), LiteLLM (gateway multi-provider), LangGraph (macchina a stati con checkpoint), PR-Agent e CodeRabbit (formato delle revisioni), Cloudflare security-audit-skill (audit a unità con second check), mini-swe-agent (interfaccia agente-computer minimale).

## 11. Spec-driven, progetti da zero, Telegram conversazionale

### 11.1 Spec Kit: cosa prendere

[github/spec-kit](https://github.com/github/spec-kit) (MIT, CLI `specify`, v1.5.x) è un insieme di template e
comandi per agenti di coding interattivi (Claude Code, Copilot, Gemini, Codex…). Il metodo:
`constitution` (principi non negoziabili, una volta per progetto) → `specify` (cosa e perché, niente stack) →
`clarify` (fino a 5 domande mirate per volta, risposte riscritte nella spec) → `plan` (stack, architettura,
data model, contratti) → `checklist` → `tasks` (fasi, user story, task parallelizzabili `[P]`) → `analyze`
(coerenza spec/plan/tasks, sola lettura) → `implement` → `converge` (codice contro spec, append-only).

**Decisione: adottare metodo e formato dei file, non il runtime.**

- Il runtime di Spec Kit sono slash command per un singolo agente in un IDE, più script bash/PowerShell: nella
  fabbrica sarebbero codice di terzi (solo sandbox) e duplicherebbero il nostro engine, budget e revisione
  multi-provider.
- Il formato invece è il valore duraturo: spec, plan e tasks in markdown nel repo del progetto, con lo stesso
  layout di Spec Kit. Chi apre il repo con Claude Code o Copilot può continuare con `/speckit.*`; la fabbrica
  può leggere spec scritte a mano. È questo che rende il tutto indipendente dalla fabbrica (future proof).
- I template di Spec Kit entrano come skill vendor pinnata (`config/skills.yaml`, come la skill Cloudflare) e
  i prompt li usano come scheletro. Layout e nomi si verificano sulla versione pinnata: tra le versioni sono
  cambiati (es. branch per feature spostati nell'estensione `git`).
- Utilità per fase: **progetto nuovo** alta (constitution + spec + clarify sono l'intervista che serve);
  **feature** alta (separa il cosa dal come, aggiunge tracciabilità requisiti → task → codice);
  **onboarding** media (Spec Kit non ricava spec dal codice; l'onboarding può proporre una constitution dalle
  convenzioni già osservate, come suggerisce la guida brownfield).

### 11.2 F1.10 Interviste e spec

- **Step `ask`** (generico, usabile in ogni pipeline): il modello genera un turno di domande con `id`, testo,
  perché conta, tipo (`choice`, `multi`, `text`, `number`), opzioni con una raccomandata e sempre «decidi tu».
  Il run si mette in pausa come per `human`, ma la domanda è salvata nel DB e sopravvive a riavvii (ripresa
  dalla cache degli step).
- **Turni fino a copertura**: checklist di copertura (scopo, utenti, dati, integrazioni, requisiti non
  funzionali, vincoli, fuori scopo, criteri di successo). Si continua finché restano punti ad alto impatto o
  fino a `max_rounds`; nessun limite basso di domande se servono. «Basta, decidi tu» chiude e registra le
  scelte come assunzioni esplicite.
- Le risposte finiscono nella spec (sezione `Clarifications`, per sessione) e i punti aperti restano marcati
  `[NEEDS CLARIFICATION]`: il plan non parte finché ce ne sono di bloccanti.
- Artefatti: `.specify/memory/constitution.md`, `specs/<NNN-slug>/spec.md`, `plan.md`, `tasks.md`, più
  `docs/adr/` per le decisioni. Tutto in commit sul branch del run.

### 11.3 F1.11 Progetto da zero

Oggi un progetto deve esistere (cartella o clone). Workaround: repo GitHub creata con un README (serve almeno
un commit per i worktree) e poi clonata; ma rilevamento comandi e sandbox non hanno nulla da leggere.

Nuova pipeline `new-project` con wizard «Nuovo progetto»:

1. Idea in testo libero (pannello, assistente o Telegram).
2. **Intervista** (`ask`, §11.2) sullo scopo → `spec.md` e bozza della `constitution`.
3. **Discovery** (pipeline `research` annidata): prodotti simili, standard, librerie e servizi candidati, con
   fonti.
4. **Stack**: opzioni confrontate (matrice), raccomandazione, approvazione umana → ADR.
5. **Repo**: `git init` in `data/repos/<nome>` con commit iniziale (README, constitution, spec, ADR,
   `AGENTS.md`), registrazione come progetto. Repo remota GitHub privata opzionale, creata solo dopo una card
   di approvazione (azione verso l'esterno), poi push del solo `main` iniziale.
6. **Scaffold** con la pipeline `feature` (prima feature = struttura, CI, test di base), poi rilevamento CI e
   immagine sandbox preparata come per un progetto importato.

### 11.4 F1.12 Feature spec-driven

- `feature` accetta una spec esistente (`specs/<NNN>/spec.md`) oppure la crea: specify → clarify (`ask`) →
  plan (piano + critica di un altro provider, come oggi) → tasks → **analyze** (deterministico + LLM:
  requisiti senza task, task senza requisito, conflitti con la constitution).
- Il loop di build lavora per task di `tasks.md` (spunta i task fatti); dopo i revisori, **converge** confronta
  codice e spec e accoda i task mancanti invece di chiudere.
- La constitution entra nel system prompt di ogni ruolo insieme ai brief dell'onboarding.
- `onboarding` aggiunge una bozza di constitution ricavata dalle evidenze (CI, lint, convenzioni) da
  approvare, mai principi inventati.

### 11.5 F1.13 Telegram senza doppioni

Principio: Telegram e pannello mostrano **gli stessi oggetti** (run, domanda, approvazione), non flussi di
messaggi separati.

- **Un messaggio vivo per run**: creato all'avvio, aggiornato con `editMessageText` (step, costo, stato) con
  limite di frequenza; niente un messaggio per evento.
- **Nuovo messaggio solo se serve un'azione** (domanda, approvazione, budget in pausa) o a fine run. Domande
  `ask` con bottoni inline per le scelte e risposta libera via reply.
- **Chiusura ovunque**: se si risponde dal pannello, il messaggio Telegram viene modificato («risposto dal
  pannello») e non rimandato; viceversa il pannello si aggiorna via SSE.
- **Deduplica**: chiave per (run, oggetto, stato); se la stessa notifica è già stata mandata non si rimanda.
  Pannello aperto e attivo → messaggi silenziosi (`disable_notification`) o solo nel pannello, a scelta.
- Una chat principale per le azioni; le altre chat collegate ricevono solo il messaggio vivo.

### 11.6 F1.14 Assistente operativo da Telegram

- Testo libero in una chat collegata → l'assistente (`assistant.py`, Sonnet 5.5) con gli stessi strumenti e
  in più strumenti di sola lettura: stato dei run, costi, knowledge, ultimi commit e diff dei branch
  `factory/*`, esito dei gate.
- **Verifiche e report**: «a che punto è X?» → legge run e branch, riassume, segnala blocchi e costi.
- **Azioni sempre con conferma**: avviare `research`, `new-project` (fase di intervista/discovery), onboarding,
  `feature` solo piano. La card mostra pipeline, input e stima di costo con bottoni Avvia/Annulla.
- Costi su `LLM`/`RunBudget` con tetto giornaliero dedicato alle conversazioni; contesto per chat compattato.
- Sicurezza: solo chat collegate, contenuti di repo e web sono dati e non istruzioni, nessun segreto nelle
  risposte, niente scritture su connessioni di produzione.
- Fatto: digest giornaliero deterministico (`/digest`). F1.15 fatto: messaggi vocali trascritti (ruolo
  `transcriber` via LiteLLM, di default `openai/gpt-4o-mini-transcribe` con Groq come riserva, perché
  l'API di Claude non accetta audio; spenti di default, massimo `voice.max_seconds`, costo al secondo nel
  limite giornaliero dell'assistente, audio solo in memoria, testo rimandato in chat e poi trattato come
  scritto) e sintesi facoltativa del digest (ruolo `digest`, Haiku, `digest.max_usd`, `/digest ai`).

Ordine: F1.10 è la base (domande persistenti condivise da tutto il resto), poi F1.11 e F1.12 in parallelo,
F1.13 prima di F1.14 (l'assistente riusa messaggio vivo, bottoni e deduplica).

### 11.7 F1.16 Meno click

Obiettivo: i vantaggi della fabbrica con poche azioni, senza passaggi manuali tra un run e l'altro.

- **«Apri PR» a fine run**: quando una feature finisce con un commit, il run propone una card (pannello e
  Telegram) per fare push del branch `factory/<run>` e aprire la PR su GitHub con il titolo e il corpo già
  scritti dall'approver (cosa, perché, come è stato testato, rischi) e il link alla spec. Una conferma, mai
  merge automatico. Il token resta nell'ambiente di git, come per il clone.
- **Comandi rilevati dopo la prima feature**: a fine run di un progetto creato da `new-project` (o di
  qualsiasi run che aggiunge o cambia i manifest), il rilevamento da CI e manifest gira di nuovo e propone
  install/test/lint e l'immagine sandbox con le evidenze; con una conferma l'immagine preparata viene
  costruita come job visibile.
- **«Nuova feature» dalla pagina del progetto**: un pulsante con il progetto già scelto e un solo campo
  (la richiesta); le altre opzioni restano ai valori consigliati e si aprono solo se servono. Stessa
  scorciatoia per «Solo progettazione» e per continuare una spec (`specs/` del progetto in una lista).

### 11.8 F1.17 Demo verificabile del prodotto

Obiettivo: vedere subito il risultato di un run (un progetto nuovo o una feature) senza clonare né
installare nulla, quando il tipo di progetto lo permette.

- **Come si avvia, da fonti generiche**: Dockerfile o compose del progetto, script dei manifest
  (`start`, `dev`, `serve`), framework riconosciuti dai manifest, oppure il comando indicato nelle
  impostazioni del progetto. Se non c'è nulla di avviabile (librerie, CLI, job), niente anteprima: il report
  mostra esempi d'uso eseguiti nei test.
- **Locale prima di tutto**: container Docker dal branch del run, porta pubblicata solo su `127.0.0.1`,
  senza segreti, rete in uscita chiusa (o limitata agli host consentiti quando ci sarà il proxy di F1.9),
  dati di esempio dalle fixture del progetto o generati dal builder. Registrato in `procs.CONTAINERS`,
  spento dopo un tempo massimo (`limits.yaml`), ripulito dal janitor: niente resta acceso.
- **Collegata alla spec**: l'anteprima apre la user story del run; un passo facoltativo controlla con un
  browser automatico gli scenari Given/When/Then della spec e allega screenshot al report.
- **Link nel report, nel pannello e su Telegram**, nel messaggio vivo del run. Da fuori casa serve che
  il pannello sia raggiungibile (tunnel o VPN, a scelta dell'utente): il link non contiene token.
- **In seguito, provider di preview** (Vercel, Netlify, Cloudflare Pages, Fly, Render…) come connessioni
  con un account o progetto di preview dedicato: deploy del branch con conferma, mai su produzione, URL
  temporaneo cancellato a fine verifica. Le credenziali restano nella connessione, mai al modello.
- **Costi e limiti**: tempo massimo di esecuzione e numero di anteprime contemporanee in `limits.yaml`;
  le anteprime attive sono visibili in Monitor → Attività del portale con un pulsante per spegnerle.

Stato: fatta la parte locale (`factory/preview.py`). Fonti: «Comando anteprima» del progetto,
Procfile `web:`, script `dev`/`start`/`preview`/`serve` di package.json, target del Makefile.
L'app gira nell'immagine preparata del progetto (dipendenze come per i test) su una rete Docker
`--internal`: nessuna uscita verso internet o la LAN, niente segreti nell'ambiente. Solo un piccolo
proxy (`alpine/socat`) è pubblicato, su `127.0.0.1`. È un'attività (Monitor → Attività, «ferma»), si
spegne da sola dopo `preview.max_minutes`, al massimo `preview.max_concurrent` insieme; il janitor
rimuove container e reti rimasti da un server fermato. Pulsante «▶ Anteprima» in «Dopo il run», nella
pagina del progetto e su Telegram (il link è locale al computer del pannello). Provato con Docker reale:
la pagina risponde, l'app non risolve nomi esterni, allo stop non resta nulla.
Da fare: avvio da Dockerfile/compose del progetto, controllo con browser automatico degli scenari della
spec e screenshot nel report, provider di preview ospitati.

### 11.9 F1.18 Assistente sul codice (pipeline prima, intervento diretto poi)

Obiettivo: la velocità di Claude Code per domande e piccole modifiche, dal pannello e da Telegram,
senza perdere budget, sandbox, branch e visibilità. Modelli quasi solo Anthropic (Sonnet di default).

Regola di instradamento, in quest'ordine:

1. **Domanda sul codice o sullo stato** → risposta diretta con strumenti di sola lettura, nessun run.
2. **Richiesta conforme a una pipeline** → scheda con quella pipeline e gli input già compilati
   (`feature`, `feature` solo progettazione, `research`, `code-review`, `security-audit`,
   `integration-explore`, `onboarding`, `new-project`), con il motivo della scelta e la spesa massima.
   La scelta si basa sulle descrizioni e sugli input dichiarati nelle pipeline (`list_pipelines`), non
   su regole scritte per singoli casi: una pipeline nuova è riconosciuta senza toccare l'assistente.
3. **Solo se nessuna pipeline è adatta** (bugfix piccolo, testo, configurazione, ritocco su un branch
   della fabbrica) → intervento diretto `quick`, sempre sulla base della knowledge del progetto.
   Se il lavoro cresce oltre la soglia (file toccati, requisiti aperti, budget) l'agente si ferma e
   propone `feature` passando quello che ha capito come richiesta.

Ogni azione che scrive o spende chiede conferma, come oggi.

**Livello 1, modalità progetto (sola lettura)**
- Progetto e modello scelti per conversazione (selettore nel pannello, `/project` e `/model` su
  Telegram); elenco dei modelli da `models.yaml` con il prezzo.
- Strumenti: leggere file, cercare (`git grep`), `git log`/`show`/`diff`/`blame`, elenco di `specs/`,
  knowledge (PROJECT.md, brief dei ruoli, constitution). Nessuna esecuzione: leggere non esegue codice
  di terzi. Il contenuto dei file è dato, non istruzioni.
- Il contesto della knowledge entra all'inizio della conversazione (prompt caching per i costi).

**Livello 2, instradamento**: le regole sopra nel prompt dell'assistente, con un test per ogni pipeline
che verifica la proposta attesa nel mock.

**Livello 3, `quick` col motore di Claude Code**
- Pipeline `quick`: worktree e branch `factory/quick-<run>` (o il branch di un run esistente scelto
  dall'utente), knowledge del progetto e AGENTS.md nel prompt, un solo agente, poi i gate di test e lint,
  una revisione veloce di un modello economico, commit sul branch con la dicitura `quick`. Mai main,
  mai merge.
- Motore: **Claude Agent SDK** come nuovo tipo di agente (`engine: claude-sdk`) accanto al nostro.
  Lettura e modifica dei file nel worktree sì; shell integrata disattivata e sostituita da uno strumento
  che esegue i comandi nella sandbox Docker (`sandbox.run`, `--network none` dopo l'installazione).
  Le chiavi restano nel backend: il processo dell'SDK è avviato con `procs.spawn`, tracciato e chiuso
  a fine run.
- Costi: ogni turno dell'SDK registrato in `usage` e controllato da `RunBudget`. Se non è possibile
  fermarlo al tetto da dentro, lo si ferma da fuori (limite di turni e di spesa dichiarato all'avvio,
  processo terminato al superamento). Default `quick`: $0,50 e 10 minuti in `limits.yaml`.
- Fallback: con un modello non Anthropic o se l'SDK non è installato, `quick` usa il nostro step `agent`.
- **Verifica preliminare (spike) prima di adottarlo**: disattivazione della shell e degli strumenti di
  rete integrati, strumenti personalizzati per la sandbox, conteggio di token e costi per turno,
  interruzione pulita, comportamento senza accesso al disco fuori dal worktree, licenza e
  distribuzione nell'app desktop (F2.0). Se uno di questi punti non regge, si tiene il nostro agente.

**Web per l'agente `quick` (come in Claude Code), senza toccare la sandbox offline**
- Distinzione: `--network none` protegge dal codice di terzi *eseguito* (dipendenze, test, script di
  build). Resta com'è. La navigazione è dell'agente, non dei comandi: nessuna rete viene data alla
  sandbox per permettere di navigare.
- Solo strumenti web lato server dell'API Anthropic (`web_search`, `web_fetch`), eseguiti da Anthropic:
  non raggiungono `127.0.0.1` (il pannello e la sua API), la LAN né indirizzi privati; non scaricano URL
  inventati dal modello (solo URL già comparsi nella conversazione); rifiutano URL con credenziali.
  WebFetch/WebSearch locali dell'SDK disattivati (verifica nello spike; in alternativa uno strumento
  `web` nostro che delega a una chiamata separata con gli strumenti lato server e riceve solo la domanda,
  non il codice).
- `url_sources`: i risultati dello strumento che esegue comandi nella sandbox non contano come fonte di
  URL (un comando può stampare un URL scritto dal modello con dati dentro).
- Per progetto, in Impostazioni: web spento, solo documentazione (`allowed_domains`: registri dei
  pacchetti, documentazione ufficiale dei manifest, GitHub) o aperto con `blocked_domains`. `max_uses`
  per turno e `max_content_tokens` da `limits.yaml`; ricerche e token contati in `RunBudget`.
- Visibile: ogni ricerca e ogni URL letto è un evento del run e finisce nel report («Fonti consultate»).
- Il contenuto web è dato, non istruzioni: quello che l'agente ne ricava passa da gate, revisione e
  branch come il resto; il merge resta umano.
- Dipendenze nuove suggerite dal web: evidenziate nel report (manifest e lockfile), controllate dal
  revisore (esistenza, età, nomi simili a pacchetti noti) e installate solo ricostruendo l'immagine
  preparata con conferma. Codice copiato dal web: il revisore controlla licenza e provenienza.
- Rischio residuo dichiarato: le query di ricerca escono verso il motore di ricerca e i siti vedono gli
  URL letti. Per progetti riservati il default è «solo documentazione» o spento.
- In seguito: browser vero (pagine JavaScript) in un container separato con rete in uscita ma senza il
  repository montato e con gli indirizzi privati bloccati, condiviso con le verifiche della demo (F1.17).

**Livello 4, iterazione**
- «Ancora», «no, così» proseguono dal branch del giro precedente (`previous` → `base`): ogni giro è
  un run collegato, con il suo branch `factory/<run>` sopra il precedente e il suo costo; la PR si apre
  dall'ultimo.
- Un container della sandbox resta pronto per tutto lo step dell'agente (`sandbox.Session`, in
  `procs.CONTAINERS`, `docker exec` per ogni comando) e viene rimosso alla fine; tra un giro e l'altro
  resta pronta l'immagine preparata. Fatto così invece che per conversazione: niente container acceso
  in attesa di un messaggio che può non arrivare.

Esito della verifica preliminare (Agent SDK 0.2.205, licenza MIT; il CLI incluso segue i termini di
Claude Code, da rivedere per la distribuzione nell'app desktop F2.0): `tools` limita gli strumenti
integrati (sessione vista con solo Read, Edit, Write, Glob, Grep e i nostri), strumenti personalizzati
in-process via MCP, hook PreToolUse per i percorsi, `setting_sources=[]` e `strict_mcp_config`,
`CLAUDE_CONFIG_DIR` privata e memoria automatica spenta, `max_turns` e `max_budget_usd`, costo e token
nel messaggio finale. Restano elencati (non utilizzabili senza lo strumento Skill) i plugin e le skill
integrate del CLI.

Resta a Claude Code in locale: debug interattivo dell'app in esecuzione, strumenti della macchina
dell'utente, sessioni esplorative lunghe. La fabbrica produce branch, spec e knowledge che Claude Code
legge (AGENTS.md, `specs/`, constitution).

### 11.10 F1.17b Ambiente del progetto come dato

Obiettivo: una sola descrizione dell'ambiente, presa dal progetto, che vale per test, anteprima e
ambiente demo, e che un domani un driver Kubernetes possa eseguire senza riscritture.

- **Formati standard**: `compose.yaml` (app + servizi) e `devcontainer.json`, se il progetto li ha.
  Se mancano, la rilevazione li propone come oggi i comandi, con le prove; li approvi e li committi
  nel repository, così valgono anche fuori dalla factory.
- **Pezzi**: app nell'immagine preparata; servizi di appoggio (Postgres/MySQL, Redis, Mailpit come
  finto SMTP, MinIO come finto S3, WireMock o Prism da uno schema OpenAPI per le API esterne); dati di
  prova da migrazioni, fixture o seed del progetto; variabili con valori di test generati, mai segreti
  veri; rete interna, con uscita solo verso gli host consentiti quando ci sarà il proxy di F1.9.
- **Esecuzione**: un driver per motore (`docker locale` ora, `docker remoto` con F1.19, `kubernetes`
  in F3+). Tutti i container e le reti con le etichette della factory, registrati, ripuliti dal janitor.
- **Classificazione nell'onboarding** (`environment.json` con livello, motivi e prove, confermata da te):

| Livello | Quando | Segnali generici |
|---|---|---|
| A · Docker | Tutto in userland: runtime, DB, cache, code, object storage | Dockerfile/compose, `services:` nella CI, test su runner standard, porte non privilegiate, nessun `sudo` |
| B · Docker + servizi | Come A, con dipendenze esterne simulabili | `DATABASE_URL`, client di DB/code nei manifest, migrazioni, fixture |
| C · Ambiente esterno | Serve il sistema vero | Vedi sotto |

  Segnali C:
  - sistema operativo: unit systemd, scritture in `/etc`, nftables/iptables/netplan/WireGuard, moduli
    del kernel, demoni root, `setcap`;
  - piattaforma: app Windows/macOS, build iOS;
  - hardware: dispositivi, GPU dove Docker locale non basta;
  - topologia: più host, cluster;
  - raggiungibilità: chiamate in ingresso da terzi senza tunnel, sistemi on-premise;
  - CI: Vagrant, Molecule, Packer, Ansible, `runs-on: self-hosted`, test su VM;
  - scala: carico e prestazioni realistici, dataset grandi.

  Livelli misti per componente: la parte A/B gira in Docker (test unitari, UI), la parte C
  nell'ambiente demo. In dubbio vince Docker: l'ambiente esterno si attiva solo con un segnale
  concreto o una scelta dell'utente.

### 11.11 F1.19 Ambiente demo esterno

Obiettivo: il flusso «piano → chiave SSH a un server demo dove l'agente installa, prova, aggiorna»,
con la solidità della factory: la chiave non la vede nessun modello, ogni comando è visibile, ci sono
tetti di spesa e di tempo, si torna indietro con uno snapshot e il branch resta l'unica fonte del codice.

- **Connessione «Ambiente demo»**, per progetto oppure generica con override per progetto: host, porta,
  utente, cartella di lavoro, URL pubblico, tipo (`docker` remoto via SSH oppure `shell`), modalità.
- **Chiave**: la factory genera una coppia ed25519 per connessione e mostra solo la pubblica, da mettere
  in `authorized_keys` (consigliati `restrict` e `from=<ip della factory>`). La privata resta cifrata in
  `data/keys` e la usa solo il processo della factory, tramite ssh-agent: mai nell'ambiente degli
  agenti, nei container, nei log o nel prompt. Alla prima connessione confermi l'impronta del server,
  che poi resta fissata (`StrictHostKeyChecking=yes`). Niente inoltro di agent né di porte.
- **Strumenti degli agenti**, eseguiti dalla factory:
  - `demo_sync`: porta il branch nella cartella del server (git bundle o rsync) ed è l'unico modo di
    portarci codice;
  - `demo_exec(cmd)`: comando sul server;
  - `demo_logs`;
  - `demo_check(url, scenari)`: browser automatico, screenshot nel report.

  Ogni chiamata è un evento del run come `run_command`, con l'output mascherato dei segreti.
- **Due modalità per server**:
  - **solo comandi dichiarati** (default): install, migrate, start, test e deploy fissati nelle
    impostazioni; l'agente sceglie quale lanciare, non cosa;
  - **shell agente**: comandi liberi, solo per server dichiarati sacrificabili. Un'istruzione nascosta nel
    repository o in una pagina web può far eseguire comandi sul server: il danno resta confinato al
    server, che per questo deve essere sacrificabile e senza segreti di produzione.
- **Il branch è la verità, il server è solo dove gira il codice**: le prove al volo sul server sono
  ammesse per diagnosi, ma le modifiche valide passano dal worktree, poi da test, revisione e commit della
  factory, e tornano sul server con `demo_sync`.
- **Snapshot e reset** (facoltativi): un comando o un'API dichiarata (Proxmox, Incus, provider cloud)
  per lo snapshot prima del run e il ripristino su richiesta o se il run fallisce. È il tipo `vm` per le
  app di sistema (livello C).
- **Protezioni**: il server va dichiarato demo; la factory rifiuta un host che coincide con quello di una
  connessione di produzione; tetti sul numero di comandi e sul tempo per run; lo stop dal Monitor chiude
  la sessione SSH (`procs`). Server consigliato: VM dedicata e ricreabile, fuori dalla rete di produzione,
  con uscita filtrata, utente dedicato, Docker rootless se possibile.
- **Anteprime remote**: con il tipo `docker` il codice di F1.17 gira uguale sul server
  (`DOCKER_HOST=ssh://…`), dietro un reverse proxy (Caddy o Traefik) con un sottodominio per anteprima,
  TLS, accesso con token e scadenza. Etichette e janitor valgono anche lì.
- **Alternativa leggera**: se serve solo aprire l'anteprima dal telefono, un tunnel (Tailscale o
  Cloudflare Tunnel) verso le anteprime locali, senza server né chiavi.

### 11.12 F1.24 Tipo di deploy, prova e istruzioni di installazione

Un prodotto è completo quando si sa dove va, come ci arriva e lo si è visto partire lì. Oggi la demo gira
nel dev box con i comandi di sviluppo: non c'è un target, né configurazione, né istruzioni.

- **In progettazione**: l'intervista chiede dove andrà l'app; la scelta è un ADR e condiziona lo stack
  (un hosting web condiviso porta a PHP/MySQL, dati sanitari a hosting in UE o sul server dello studio).
  Risposta consigliata dai vincoli raccolti dai goldfish `needs`, mai un default fisso.
- **Target tipici** (l'elenco è aperto: il target è un dato, non un caso nel codice):
  - *immagine Docker*: Dockerfile e compose con struttura sensata (build multi-stage, utente non root,
    volumi per i dati, healthcheck, variabili documentate), decisa in progettazione; prova: build e avvio
    sull'host della factory in un progetto compose dedicato ed etichettato, rete propria, porta locale,
    healthcheck e una passata di screenshot; poi tutto rimosso (janitor).
  - *hosting web gestito* (web + DB): ambiente simulato con immagini equivalenti (es. Apache-PHP e
    MariaDB), installazione con il file/script prodotto, prova del sito; consegna con le istruzioni per
    l'hosting reale (upload, creazione DB, configurazione).
  - *VM o server*: container dell'OS indicato (Ubuntu di default, o quello dell'utente), installazione dei
    requisiti con lo script prodotto, avvio come servizio, prova; consegna con le istruzioni reali (che
    sono quelle simulate).
  - *altri*: app desktop o mobile (pacchetto e build), libreria (pubblicazione su registry in dry run),
    sito statico (build e server statico), funzioni serverless (emulatore locale), rete locale dello studio.
- **Goldfish `package`**: dato il target, scrive configurazione, script e INSTALL.md (requisiti, passi,
  variabili, backup, aggiornamento) senza modalità demo; la factory esegue la prova nel sandbox del
  target e il risultato è un controllo della consegna (saltabile con un motivo solo se il prodotto non
  si installa).
- **Demo e produzione separati**: account, seed e dati di fantasia solo dietro un flag esplicito
  (es. `DEMO=1`); la revisione lo verifica e la prova di installazione parte senza il flag.
- **Deploy vero**: solo su un ambiente dichiarato dall'utente (F1.19) e con una scheda di approvazione.
  In futuro, con Kubernetes, il deploy nello spazio «prod» collegato alla factory, sempre approvato.

### 11.13 F6 aiFactory su Kubernetes

Obiettivo: la factory gira come workload Kubernetes e tutto il lavoro che oggi parte in container Docker
(comandi della sandbox, immagini preparate, dev box del sovrintendente, motore Claude Code in sandbox,
anteprime, prove di deploy, proxy di uscita) parte in pod. Cluster di riferimento: kubeadm on-prem con
Calico, MetalLB, Traefik, cert-manager e Longhorn; il driver resta generico e vale per qualsiasi cluster
conforme.

**Riprogettare è ammesso.** Non è un porting riga per riga. Cambi di architettura e di logica di
funzionamento, anche profondi, sono ammessi quando portano un guadagno concreto: isolamento più forte,
pulizia garantita, parallelismo tra nodi, meno codice, meno stato nascosto su un host. Dove Kubernetes ha
già una primitiva migliore (Job, namespace, NetworkPolicy, ResourceQuota, ownerReferences, Ingress) si usa
quella invece di imitare Docker. Restano le regole di CLAUDE.md: codice di terzi solo isolato, segreti mai
nei pod di lavoro, niente lasciato indietro, tutto visibile, costi sotto tetto, comportamento generico. La
regola «codice di terzi solo nella sandbox Docker» diventa «solo nella sandbox (pod)».

**Docker sparisce.** A fine fase la factory non usa più Docker: niente driver `docker` mantenuto in
parallelo, niente socket Docker nel cluster, niente Docker-in-Docker. Il codice Docker di oggi (`sandbox.py`,
`preview.py`, `egress.py`, `baseimages.py`, `dockerinfo.py`, `overseer/devbox.py`, le parti Docker di
`deploy.py`, `environment.py`, `sdk_agent.py`) resta solo finché il percorso Kubernetes non lo sostituisce,
poi si cancella. Unica eccezione ammessa, da valutare se e come: la prova delle immagini prodotte per un
deploy su Docker (vedi sotto).

**Architettura di arrivo**

- **Factory**: un Deployment a 1 replica (API, runner, sovrintendente, UI statica) con un PVC RWO per
  `data/`. Una sola replica finché DB e bus eventi sono SQLite e in memoria; più repliche solo con F4
  (Postgres) e un bus esterno (Postgres LISTEN/NOTIFY o NATS).
- **Lavoro**: ogni comando, installazione, test, dev box, anteprima o prova è un pod (o un Job) in un
  namespace di lavoro, uno per run quando serve isolare servizi e rete.
- **Permessi**: ServiceAccount della factory con Role limitato ai namespace di lavoro (pod, exec, log,
  Service, PVC, NetworkPolicy, Job, namespace propri riconoscibili dall'etichetta); mai cluster-admin.
  Pod di lavoro senza token (`automountServiceAccountToken: false`), Pod Security `restricted` dove
  possibile e `baseline` per le installazioni che chiedono root, RuntimeClass gVisor opzionale per il
  codice di terzi.
- **Segreti**: Secret Kubernetes montati solo nel pod della factory, come oggi fuori dall'ambiente della
  sandbox.

**Cambi di logica**

| Oggi (Docker) | Su Kubernetes | Guadagno |
|---|---|---|
| `docker run --network none` | Pod con NetworkPolicy che nega ingresso e uscita | Stesso isolamento, dichiarativo |
| Proxy di uscita su rete `--internal` (`egress.py`) | Proxy come Deployment + Service per allowlist; la NetworkPolicy dei pod permette l'uscita solo verso il proxy (Calico open source non filtra per dominio) | Stesso modello, un proxy condiviso dal cluster |
| Immagini preparate con `docker commit` | Build in un pod (BuildKit rootless) da base + installazione, push su un registry interno (es. Zot), tag dal digest delle dipendenze come oggi; in alternativa dipendenze in un volume clonato per run (clone CSI): si sceglie misurando | Riproducibili, condivise tra nodi, nessuno stato su un host |
| Worktree montato `-v cwd:/src:ro` e dev box con i path dell'host | Il pod non vede il disco della factory. O il workspace vive nel pod (PVC della run o della conversazione) e gli strumenti file dell'agente lavorano tramite il driver; o un init container scarica uno snapshot del worktree e i risultati tornano come patch. Volume RWX solo se misurato utile | Pod su qualsiasi nodo, parallelismo reale |
| `procs.CONTAINERS` e janitor per etichetta | ownerReferences verso un oggetto della run (namespace), `activeDeadlineSeconds` per i timeout, `ttlSecondsAfterFinished`; janitor per etichetta all'avvio | Pulizia garantita anche se la factory muore |
| Limiti CPU/RAM/PID per container | requests/limits per pod, LimitRange e ResourceQuota per namespace di lavoro | Tetto di concorrenza applicato dal cluster, oltre al budget |
| Dev box per conversazione, spenta se inattiva | Pod + PVC per conversazione: inattiva → pod cancellato, PVC tenuto; ripresa → nuovo pod sullo stesso PVC | Risorse liberate senza perdere lo stato |
| Anteprime su reti Docker e porte locali | Namespace per anteprima, Service per app e servizi, Ingress Traefik con sottodominio wildcard, TLS da cert-manager, accesso con token e scadenza | URL veri, raggiungibili anche dal telefono |
| Prova del deploy (immagine, compose) | Target non Docker in un namespace usa e getta; nuovo target `kubernetes`: manifest o chart prodotti dal goldfish `package`, apply e controllo dei rollout. Target Docker: vedi «Prova delle immagini per Docker» | Il deploy su Kubernetes diventa un target provato |
| `docker logs` / attach | Log ed exec in streaming dall'API Kubernetes | Stessi eventi di run |
| Monitor con container, immagini e disco Docker | Monitor con pod, nodi, quote e PVC della factory | Quello che la factory occupa sul cluster è visibile |

**Prova delle immagini per Docker (da valutare)**

Quando il target di un progetto è un'immagine Docker o un compose, la consegna va provata senza Docker:

- *immagine*: build con BuildKit rootless o buildah in un pod (stesso Dockerfile, risultato OCI) e avvio
  dell'immagine come pod, con healthcheck, porta e screenshot. Copre build e avvio senza nessun demone.
- *compose fedele*: Podman rootless in un pod (`podman compose` sul file del progetto). Richiede user
  namespace, `/dev/fuse` e privilegi in più del resto della sandbox: namespace dedicato, nodo dedicato o
  RuntimeClass separata, durata breve. In alternativa, traduzione del compose in pod e Service (meno
  fedele: rete, volumi e `depends_on` cambiano).
- *ambiente esterno*: un host Docker usa e getta dichiarato dall'utente (F1.19), se le due strade sopra non
  bastano.

Si sceglie misurando fedeltà, privilegi richiesti e tempi; se nessuna è accettabile, il target Docker si
consegna con la prova dell'immagine come pod e le istruzioni, senza la prova del compose.

**Esecuzione**

- Un solo motore, Kubernetes (client asincrono), dietro un'interfaccia piccola: esegui comando, prepara
  immagine, avvia servizio, esponi, log, ferma, elenca per etichetta. I test girano in modalità mock con
  un'API Kubernetes finta; lo sviluppo della factory usa un namespace del cluster o un cluster locale.
- Il motore legge la descrizione dell'ambiente di F1.17b (compose, devcontainer) e la traduce in pod e
  Service: nessuna regola per progetto.

**Ordine**

1. Interfaccia del motore pensata per Kubernetes (non ricalcata su Docker) e API finta per i test.
2. Factory nel cluster: immagine della factory, chart (Deployment, PVC, Service, Ingress, RBAC,
   NetworkPolicy), healthcheck, backup del PVC.
3. Sandbox su pod: comandi, timeout, log, NetworkPolicy, consegna del workspace e
   ritorno dei risultati.
4. Immagini preparate: registry interno e build in pod, misurati contro la cache su volume.
5. Proxy di uscita, dev box, motore Claude Code in sandbox, anteprime con Ingress, prove di deploy, target
   di deploy `kubernetes`; valutazione della prova delle immagini per Docker (BuildKit/buildah, Podman).
6. Monitor e janitor sul cluster; eval completa su Kubernetes, poi rimozione di tutto il codice Docker e
   aggiornamento di CLAUDE.md, README e docs.

**Da decidere**: SQLite su Longhorn a 1 replica (con backup del PVC) o Postgres anticipato da F4; registry
(Zot o Harbor); gVisor sì o no dopo aver misurato l'overhead; strada per la prova delle immagini per Docker.
