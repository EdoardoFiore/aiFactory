import { useEffect, useRef, useState } from "react";
import { api, usd, type Detection, type DetectionAI, type FactoryState, type Job, type Json, type LocalModel, type LocalModels, type Pipeline, type Profiles, type Project, type Skill } from "../api";
import { Bar, Empty, Markdown, Pane } from "../components/ui";
import { ProviderIcon } from "../components/Provider";
import { ImportProject } from "./ImportProject";
import { JobCard } from "../components/Jobs";
import { QuickFeature } from "../components/QuickFeature";
import { useJobs } from "../hooks";
import { Issues } from "../components/Issues";
import { Branches } from "../components/Branches";

type Notify = (msg: string, tone?: string) => void;

/* ---------------------------------------------------------------- Projects */

/** The non-standard prices of a model, for a tooltip: long prompts, off-peak hours, scheduled changes. */
function priceNote(e: Json): string {
  const out: string[] = [];
  for (const [n, v] of Object.entries(e.above || {})) out.push(`prompt oltre ${Number(n) / 1000}K token: ${(v as number[]).slice(0, 2).join(" / ")}`);
  if (e.offpeak) out.push(`fuori picco: ${e.offpeak.price.slice(0, 2).join(" / ")} (picco UTC ${(e.offpeak.peak_utc || []).map((r: number[]) => r.join("–")).join(", ")})`);
  for (const [d, v] of Object.entries(e.since || {})) out.push(`dal ${d}: ${(v as number[]).slice(0, 2).join(" / ")}`);
  return out.join("\n");
}

const SETTINGS: [string, string, string][] = [
  ["sandbox_image", "Immagine sandbox Docker", "es. node:22-bookworm, python:3.12-slim"],
  ["sandbox_network", "Rete sandbox", "none (default) o bridge per installare dipendenze"],
  ["sandbox_egress", "Host raggiungibili dalla sandbox (solo questi, via proxy)", "es. fonts.googleapis.com, fonts.gstatic.com, *.example.com"],
  ["install_command", "Comando install (una volta, in un'immagine preparata, solo verso registry e toolchain)", "es. pip install -r requirements.txt"],
  ["sandbox_install_egress", "Host in più per l'install (oltre a registry e toolchain noti)", "es. registry interno, mirror: pkgs.example.com"],
  ["sandbox_install_network", "Rete dell'install", "proxy (default: solo host consentiti) o bridge (tutta la rete)"],
  ["test_command", "Comando test", "vuoto = rilevato dall'onboarding"],
  ["lint_command", "Comando lint", ""],
  ["typecheck_command", "Comando typecheck", ""],
  ["build_command", "Comando build (su una copia: i file che cambia non finiscono nel commit)", "es. npm run build"],
  ["preview_command", "Comando anteprima (avvia l'app)", "vuoto = da Procfile, script dev/start di package.json o Makefile"],
  ["preview_port", "Porta dell'anteprima", "es. 8000"],
  ["related_projects", "Fonti collegate (lette in sola lettura dai run)", "altri progetti, owner/repo o URL di siti, separati da virgola"],
];

export function ProjectsView(props: {
  projects: Project[];
  reload: () => void;
  notify: Notify;
  onOnboard: (pid: string) => void;
  onNewProject: () => void;
  onStarted: (rid: string) => void;
  onFeatureMore: (pid: string, inputs: Json) => void;
  onRunPreset: (pipeline: string, pid: string, inputs: Json) => void;
}) {
  const [sel, setSel] = useState<string | null>(null);
  const [ptab, setPtab] = useState<"settings" | "branches" | "issues">(
    location.hash.endsWith("/branches") ? "branches" : location.hash.endsWith("/issues") ? "issues" : "settings",
  );
  const [settings, setSettings] = useState<Json>({});
  const [det, setDet] = useState<Detection | null>(null);
  const [detAsked, setDetAsked] = useState(false); // shown even when nothing differs: the user asked
  const [detBusy, setDetBusy] = useState(false);
  const p = props.projects.find((x) => x.id === sel) || props.projects[0];
  const pjobs = useJobs({ project_id: p?.id, limit: 1 });
  const job = pjobs[0] && (pjobs[0].status === "running" || Date.now() / 1000 - (pjobs[0].finished || 0) < 1800) ? pjobs[0] : null;
  const applied = useRef<string | null>(null);
  // the AI detection job finished: merge its proposal into the panel (rules first, the model fills gaps)
  useEffect(() => {
    if (!job || !["detect", "repair"].includes(job.kind) || job.status !== "done" || !job.result || applied.current === job.id) return;
    applied.current = job.id;
    setDet((d) => (d ? (job.kind === "repair" ? withRepair(d, job) : withAi(d, job)) : d));
    setDetAsked(true);
    setTimeout(() => document.querySelector(".detect")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  }, [job?.id, job?.status, !!det]);

  useEffect(() => {
    if (p) setSettings(p.settings || {});
    setDet(null);
    setDetAsked(false);
    // read the repository right away and offer what is missing or different
    if (p) api.detectProject(p.id).then(setDet).catch(() => setDet(null));
  }, [p?.id]);

  const changed = p
    ? [...SETTINGS.map(([k]) => k), "web_access", "web_domains", "web_blocked"].some((k) => (settings[k] ?? "") !== (p.settings?.[k] ?? "")) ||
      JSON.stringify(settings.components || []) !== JSON.stringify(p.settings?.components || [])
    : false;

  return (
    <div className="grid-two grid-two--wide">
      <Pane title="Progetti" className="area-left" focused>
        <ul className="list">
          {props.projects.map((x) => (
            <li key={x.id} className={`row ${x.id === p?.id ? "row--sel" : ""}`} onClick={() => setSel(x.id)}>
              <span className="row__main">
                <span className="row__title">{x.name}</span>
                <span className="row__sub">{x.path}</span>
              </span>
            </li>
          ))}
        </ul>
        <div className="newproj">
          <button type="button" className="btn btn--primary" onClick={props.onNewProject}>
            ✦ Nuovo progetto da zero
          </button>
          <span className="dim">
            Un'idea, tante domande, ricerca, scelta dello stack: poi il repository con spec e constitution, e la prima feature.
          </span>
        </div>
        <ImportProject
          notify={props.notify}
          onAdded={(id) => {
            setSel(id);
            props.reload();
          }}
        />
      </Pane>
      <Pane
        title={p ? `${ptab === "branches" ? "Branch" : ptab === "issues" ? "Issue" : "Impostazioni"} · ${p.name}` : "Impostazioni"}
        className="area-right"
        right={
          p ? (
            <span className="tabs-mini" role="tablist">
              {(
                [
                  ["settings", "Impostazioni"],
                  ["branches", "Branch"],
                  ["issues", "Issue"],
                ] as const
              ).map(([k, l]) => (
                <button key={k} role="tab" aria-selected={ptab === k} className={`linklike small ${ptab === k ? "on" : ""}`} onClick={() => setPtab(k)}>
                  {l}
                </button>
              ))}
            </span>
          ) : undefined
        }
      >
        {p && ptab === "issues" && (
          <Issues project={p} notify={props.notify} openRun={props.onStarted} onVerify={(n) => props.onRunPreset("issue", p.id, { issue: n })} />
        )}
        {p && ptab === "branches" && <Branches project={p} notify={props.notify} openRun={props.onStarted} reloadProjects={props.reload} />}
        {!p && <Empty>Aggiungi un progetto: il percorso di un repository git locale.</Empty>}
        {p && ptab === "settings" && (
          <QuickFeature project={p} notify={props.notify} onStarted={props.onStarted} onMore={(inputs) => props.onFeatureMore(p.id, inputs)} />
        )}
        {p && ptab === "settings" && (
          <form
            className="form"
            onSubmit={async (e) => {
              e.preventDefault();
              try {
                await api.saveProjectSettings(p.id, settings);
                props.reload();
                props.notify("Impostazioni salvate", "ok");
              } catch (err) {
                props.notify(String(err), "bad");
              }
            }}
          >
            <p className="lead">
              I run lavorano in un git worktree separato: il repository originale non viene modificato. Le pipeline di
              scrittura fanno commit solo sul branch <code>factory/&lt;run&gt;</code>.
            </p>
            {det && (detAsked || Object.values(detDiff(det, settings)).some((v) => v !== "same") || !p.settings?.sandbox_image) && (
              <div className="detect">
                <div className="detect__head">
                  <b>Rilevato dal repository</b>
                  {det.ai && <span className="tag tag--ai">con AI</span>}
                  <button type="button" className="linklike small" onClick={() => { setDet(null); setDetAsked(false); }}>chiudi</button>
                  <span className="dim small">{det.components.map((c) => `${c.language} (${c.where.slice(0, 2).join(", ")})`).join(" · ") || "stack non riconosciuto"}</span>
                </div>
                {Object.keys(det.suggestions).length > 0 ? (
                  <>
                    <ul className="detect__list small">
                      {SETTINGS.filter(([k]) => det.suggestions[k]).map(([k, l]) => {
                        const st = detDiff(det, settings)[k];
                        return (
                          <li key={k} className={st === "same" ? "detect__same" : ""}>
                            <span className="dim">{l}:</span> <DetMark s={st} />
                            {det.ai?.fields.includes(k) && <span className="tag tag--ai" title="proposto dal modello: verificalo">AI</span>}{" "}
                            {String(det.suggestions[k]).includes("\n") ? <pre className="code small">{det.suggestions[k]}</pre> : <code>{det.suggestions[k]}</code>}
                          </li>
                        );
                      })}
                    </ul>
                    {(det.suggestions.components as unknown as Json[] | undefined)?.map((c) => (
                      <div key={c.name} className="small">
                        <span className="tag">componente {c.name}</span> <DetMark s={detDiff(det, settings)[`component:${c.name}`]} /> in <code>{c.dir || "."}</code>: <code>{c.image}</code>
                        {["lint_command", "test_command", "typecheck_command", "build_command"].filter((k) => c[k]).map((k) => (
                          <span key={k}>
                            {" · "}
                            {k.replace("_command", "")} <code>{c[k]}</code>
                          </span>
                        ))}
                      </div>
                    ))}
                    {det.evidence.length > 0 && <p className="dim small">Da: {det.evidence.join("; ")}.</p>}
                    {det.ai && <AiNote ai={det.ai} />}
                  </>
                ) : (
                  <p className="small">Nessun comando riconosciuto: compila i campi a mano o lascia fare all'onboarding.</p>
                )}
                {det.notes.map((n) => (
                  <p key={n} className="warn small">
                    {n}
                  </p>
                ))}
                <div className="actions">
                  {Object.values(detDiff(det, settings)).every((v) => v === "same") && (
                    <span className="ok small">Le impostazioni corrispondono già a quanto rilevato: niente da cambiare.</span>
                  )}
                  {Object.values(detDiff(det, settings)).some((v) => v !== "same") && (
                    <button
                      type="button"
                      className="btn btn--small"
                      onClick={() => {
                        const s = det.suggestions;
                        const have = ((settings.components as Json[]) || []).filter((c) => !((s.components as Json[]) || []).some((n) => n.name === c.name));
                        setSettings({ ...settings, ...s, components: [...have, ...((s.components as Json[]) || [])] });
                      }}
                    >
                      Usa questi valori
                    </button>
                  )}
                  <span className="dim small">poi controlla e premi «Salva impostazioni»</span>
                </div>
              </div>
            )}
            {SETTINGS.map(([k, l, ph]) => (
              <label key={k} className="field">
                <span>{l}</span>
                <CmdField k={k} value={settings[k] ?? ""} placeholder={ph} onChange={(v) => setSettings({ ...settings, [k]: v })} />
              </label>
            ))}
            <Components value={(settings.components as Json[]) || []} onChange={(components) => setSettings({ ...settings, components })} />
            <fieldset className="limits">
              <legend>Accesso web degli agenti che leggono il codice (modifica rapida)</legend>
              <label className="field">
                <span>Web</span>
                <select value={settings.web_access ?? ""} onChange={(e) => setSettings({ ...settings, web_access: e.target.value })}>
                  <option value="">predefinito (limits.yaml: solo documentazione)</option>
                  <option value="off">spento</option>
                  <option value="docs">solo documentazione (registri dei pacchetti, documentazione ufficiale, GitHub)</option>
                  <option value="open">aperto, con domini bloccati</option>
                </select>
              </label>
              {(settings.web_access || "docs") === "docs" && (
                <label className="field">
                  <span>Domini in più (uno per riga)</span>
                  <textarea rows={2} value={settings.web_domains ?? ""} placeholder="es. docs.ilmioframework.dev" onChange={(e) => setSettings({ ...settings, web_domains: e.target.value })} />
                </label>
              )}
              {settings.web_access === "open" && (
                <label className="field">
                  <span>Domini bloccati (uno per riga)</span>
                  <textarea rows={2} value={settings.web_blocked ?? ""} onChange={(e) => setSettings({ ...settings, web_blocked: e.target.value })} />
                </label>
              )}
              <p className="dim small">
                Le pagine le legge Anthropic (strumenti lato server), non questo computer: niente accesso al pannello né alla rete locale, solo
                indirizzi trovati da una ricerca o scritti da te. La sandbox dei comandi resta senza rete. Ogni pagina letta compare nel run.
              </p>
            </fieldset>
            <div className="actions">
              <button className="btn btn--primary">Salva impostazioni</button>
              <button
                type="button"
                className="btn"
                disabled={detBusy}
                onClick={async () => {
                  setDetBusy(true);
                  try {
                    const d = await api.detectProject(p.id);
                    setDet(d);
                    setDetAsked(true);
                    if (!d.suggestions.test_command) {
                      // the rules found no test command: a small model reads build files, CI and docs
                      try {
                        await api.detectAi(p.id);
                        applied.current = null;
                        props.notify("Le regole non trovano un comando di test: lo chiedo a un modello piccolo (pochi centesimi), segui l'attività qui sotto", "info");
                      } catch (e) {
                        props.notify(`Nessun comando di test rilevato. ${String(e).replace(/^Error:\s*/, "")}`, "warn");
                      }
                      return;
                    }
                    const diff = Object.values(detDiff(d, settings)).filter((v) => v !== "same").length;
                    props.notify(diff ? `Rilevato: ${diff} valori nuovi o diversi, vedi il riquadro in alto` : "Rilevato: le impostazioni corrispondono già al repository", diff ? "ok" : "info");
                    document.querySelector(".detect")?.scrollIntoView({ behavior: "smooth", block: "start" });
                    setTimeout(() => document.querySelector(".detect")?.scrollIntoView({ behavior: "smooth", block: "start" }), 50);
                  } catch (e) {
                    props.notify(String(e), "bad");
                  } finally {
                    setDetBusy(false);
                  }
                }}
                title="Legge CI e manifest del repository (non esegue codice, non avvia lavori) e confronta con le impostazioni"
              >
                {detBusy ? "Rilevo…" : "Rileva dal repository"}
              </button>
              <button
                type="button"
                className="btn"
                disabled={changed || !(p.settings?.sandbox_image || p.settings?.components?.length) || job?.status === "running"}
                title={changed ? "salva prima le impostazioni" : !p.settings?.sandbox_image ? "serve un'immagine sandbox" : "installa le dipendenze nell'immagine e prova il comando di test"}
                onClick={() =>
                  api
                    .prepareProject(p.id)
                    .then(() => props.notify("Preparazione avviata: la segui qui sotto o in Monitor → Attività del portale", "ok"))
                    .catch((e) => props.notify(String(e), "bad"))
                }
              >
                Prepara sandbox e prova i test
              </button>
              {job?.kind === "prepare" && job.status === "failed" && !changed && (
                <button
                  type="button"
                  className="btn"
                  title="un modello piccolo legge gli errori e propone correzioni, provate davvero nella sandbox (al massimo 3 tentativi, $0.10); niente viene salvato da solo"
                  onClick={() =>
                    api
                      .repairProject(p.id)
                      .then(() => {
                        applied.current = null;
                        props.notify("Riparazione avviata: la segui qui sotto", "ok");
                      })
                      .catch((e) => props.notify(String(e), "bad"))
                  }
                >
                  Ripara ambiente con AI
                </button>
              )}
              <button
                type="button"
                className="btn"
                disabled={changed || !p.settings?.sandbox_image}
                title={
                  changed
                    ? "salva prima le impostazioni"
                    : "avvia l'applicazione del branch corrente nella sandbox, senza rete verso l'esterno, visibile solo da questo computer"
                }
                onClick={() =>
                  api
                    .projectPreview(p.id)
                    .then(() => props.notify("Anteprima in avvio: link e stop in Monitor → Attività", "ok"))
                    .catch((e) => props.notify(String(e), "bad"))
                }
              >
                ▶ Anteprima
              </button>
              <button type="button" className="btn" onClick={() => props.onOnboard(p.id)}>
                Avvia onboarding
              </button>
              <button
                type="button"
                className="btn btn--bad"
                onClick={async () => {
                  if (!confirm(`Rimuovere ${p.name} dalla lista? Repository e knowledge restano su disco.`)) return;
                  await api.deleteProject(p.id);
                  setSel(null);
                  props.reload();
                }}
              >
                Rimuovi dalla lista
              </button>
            </div>
            {job && <JobCard id={job.id} notify={props.notify} />}
          </form>
        )}
      </Pane>
    </div>
  );
}

/** Merge an AI detection job result into the rule-based detection: rules win where they found a value. */
function withAi(d: Detection, job: Job): Detection {
  const r = job.result as Json;
  const s = r.suggestions || {};
  const fields = Object.keys(s).filter((k) => k !== "components" && !d.suggestions[k]);
  const have = new Set(((d.suggestions.components as Json[]) || []).map((c) => c.name));
  const comps = [...((d.suggestions.components as Json[]) || []), ...((s.components as Json[]) || []).filter((c) => !have.has(c.name))];
  const sug: Json = { ...d.suggestions };
  for (const k of fields) sug[k] = s[k];
  if (comps.length) sug.components = comps;
  const ai: DetectionAI = { model: r.model, confidence: r.confidence, cost_usd: r.cost_usd, cached: r.cached, fields,
    evidence: r.evidence || [], notes: r.notes || [] };
  return { ...d, suggestions: sug, ai };
}

/** A repair job's result: the settings it changed (tried in the sandbox) win over the rules. */
function withRepair(d: Detection, job: Job): Detection {
  const r = job.result as Json;
  const s = r.suggestions || {};
  const fields = Object.keys(s);
  const tries = (r.attempts || []).length;
  const notes = [
    r.ok ? `Verificato nella sandbox dopo ${tries} ${tries === 1 ? "tentativo" : "tentativi"}: salva e prepara di nuovo per aggiornare la baseline.`
      : "Nessuna proposta ha riparato l'ambiente: controlla gli errori nell'attività.",
    ...(r.notes || []),
  ];
  const ai: DetectionAI = { model: r.model, confidence: r.confidence, cost_usd: r.cost_usd, cached: false, fields,
    evidence: r.evidence || [], notes };
  return { ...d, suggestions: { ...d.suggestions, ...s }, ai };
}

const CONF: Record<string, string> = { low: "bassa", medium: "media", high: "alta" };

function AiNote({ ai }: { ai: DetectionAI }) {
  return (
    <div className="ainote small">
      <p className={ai.confidence === "low" ? "warn" : ""}>
        Le regole non bastavano: {ai.fields.length ? `${ai.fields.length} valori` : "nessun valore"} proposti da{" "}
        <code>{ai.model}</code> · confidenza {CONF[ai.confidence] || ai.confidence} ·{" "}
        {ai.cached ? "dalla cache (stesso commit)" : usd(ai.cost_usd, 4)}. Controlla i comandi prima di salvarli: girano
        comunque solo nella sandbox.
      </p>
      {ai.evidence.length > 0 && (
        <ul className="dim">
          {ai.evidence.map((e, i) => (
            <li key={i} className={e.found ? "" : "warn"}>
              {e.field} ← <code>{e.file}</code>{e.found ? "" : " (file non trovato)"}: {e.why}
            </li>
          ))}
        </ul>
      )}
      {ai.notes.map((n) => (
        <p key={n} className="dim">{n}</p>
      ))}
    </div>
  );
}

/** A command: one line, or a script (install steps copied from a CI) in a textarea that keeps newlines. */
function CmdField(props: { k: string; value: string; placeholder?: string; onChange: (v: string) => void }) {
  const multi = props.k === "install_command" || props.value.includes("\n");
  return multi ? (
    <textarea
      className="cmd"
      rows={Math.min(14, Math.max(2, props.value.split("\n").length))}
      spellCheck={false}
      value={props.value}
      placeholder={props.placeholder}
      onChange={(e) => props.onChange(e.target.value)}
    />
  ) : (
    <input value={props.value} placeholder={props.placeholder} onChange={(e) => props.onChange(e.target.value)} />
  );
}

type DetState = "new" | "changed" | "same";

/** How each detected value compares with the settings in the form. */
function detDiff(det: Detection, st: Json): Record<string, DetState> {
  const s = det.suggestions;
  const out: Record<string, DetState> = {};
  for (const k of Object.keys(s)) {
    if (k === "components" || !s[k]) continue;
    out[k] = !st[k] ? "new" : String(st[k]).trim() === String(s[k]).trim() ? "same" : "changed";
  }
  const cur = new Map(((st.components as Json[]) || []).map((c) => [c.name, c]));
  for (const c of (s.components as Json[]) || []) {
    const have = cur.get(c.name);
    const same = have && COMP_FIELDS.every(([k]) => String(have[k] || "").trim() === String(c[k] || "").trim()) && (have.dir || "") === (c.dir || "");
    out[`component:${c.name}`] = !have ? "new" : same ? "same" : "changed";
  }
  return out;
}

const DET_LABEL: Record<DetState, string> = { new: "nuovo", changed: "diverso da quello attuale", same: "uguale" };

function DetMark({ s }: { s?: DetState }) {
  return s ? <span className={`detmark detmark--${s}`}>{DET_LABEL[s]}</span> : null;
}

const COMP_FIELDS: [string, string, string][] = [
  ["image", "Immagine Docker", "es. rust:1-bookworm, golang:1.23-bookworm, node:22-bookworm"],
  ["install_command", "Install (una volta, con rete)", "es. cargo fetch --locked"],
  ["test_command", "Test", "es. cargo test --offline"],
  ["lint_command", "Lint", "es. cargo clippy --offline -- -D warnings"],
  ["typecheck_command", "Typecheck", ""],
  ["build_command", "Build", "es. cargo build --offline"],
];

/** Other stacks of the repository, each checked in its own image from its own directory. */
function Components(props: { value: Json[]; onChange: (v: Json[]) => void }) {
  const set = (i: number, patch: Json) => props.onChange(props.value.map((c, j) => (j === i ? { ...c, ...patch } : c)));
  return (
    <fieldset className="comps">
      <legend>Componenti con un altro linguaggio</legend>
      <p className="dim small">
        Per i repository con più linguaggi (es. backend Python e demone Rust): ogni componente ha la sua immagine e i suoi comandi,
        eseguiti dalla sua cartella. I controlli girano per tutti i componenti e gli agenti possono usarne la sandbox.
      </p>
      {props.value.map((c, i) => (
        <div key={i} className="comp">
          <div className="form-row">
            <label className="field">
              <span>Nome</span>
              <input value={c.name || ""} onChange={(e) => set(i, { name: e.target.value.toLowerCase() })} placeholder="rust" />
            </label>
            <label className="field">
              <span>Cartella</span>
              <input value={c.dir || ""} onChange={(e) => set(i, { dir: e.target.value })} placeholder="es. services/api" />
            </label>
            <label className="field">
              <span>Rete per i comandi</span>
              <select value={c.network || ""} onChange={(e) => set(i, { network: e.target.value })}>
                <option value="">none</option>
                <option value="registries">registries (solo registry, via proxy)</option>
                <option value="bridge">bridge</option>
              </select>
            </label>
          </div>
          {COMP_FIELDS.map(([k, l, ph]) => (
            <label key={k} className="field">
              <span>{l}</span>
              <CmdField k={k} value={c[k] || ""} placeholder={ph} onChange={(v) => set(i, { [k]: v })} />
            </label>
          ))}
          <button type="button" className="linklike small bad" onClick={() => props.onChange(props.value.filter((_, j) => j !== i))}>
            rimuovi componente
          </button>
        </div>
      ))}
      <button type="button" className="btn btn--small" onClick={() => props.onChange([...props.value, { name: "", dir: "", image: "" }])}>
        Aggiungi componente
      </button>
    </fieldset>
  );
}

/* ---------------------------------------------------------------- Knowledge */

export function KnowledgeView(props: { projects: Project[]; notify: Notify }) {
  const [pid, setPid] = useState<string>("");
  const [files, setFiles] = useState<string[]>([]);
  const [dir, setDir] = useState("");
  const [file, setFile] = useState<string | null>(null);
  const [text, setText] = useState("");

  useEffect(() => {
    if (!pid && props.projects.length) setPid(props.projects[0].id);
  }, [props.projects]);
  useEffect(() => {
    if (!pid) return;
    api.knowledge(pid).then((k) => {
      setFiles(k.files);
      setDir(k.dir);
      setFile(k.files.includes("PROJECT.md") ? "PROJECT.md" : k.files[0] || null);
    });
  }, [pid]);
  useEffect(() => {
    if (pid && file) api.knowledgeFile(pid, file).then(setText).catch(() => setText(""));
    else setText("");
  }, [pid, file]);

  return (
    <div className="grid-two">
      <Pane title="Knowledge" className="area-left" focused>
        <label className="field">
          <span>Progetto</span>
          <select value={pid} onChange={(e) => setPid(e.target.value)}>
            {props.projects.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        {files.length === 0 && <Empty>Nessuna knowledge. Avvia la pipeline di onboarding su questo progetto.</Empty>}
        <ul className="list">
          {files.map((f) => (
            <li key={f} className={`row ${f === file ? "row--sel" : ""}`} onClick={() => setFile(f)}>
              <span className="row__main">
                <span className="row__title">{f}</span>
              </span>
            </li>
          ))}
        </ul>
        {dir && <div className="dim small">{dir}</div>}
      </Pane>
      <Pane title={file || "—"} className="area-right">
        {file?.endsWith(".md") ? <Markdown text={text} /> : <pre className="code">{text}</pre>}
      </Pane>
    </div>
  );
}

/* ---------------------------------------------------------------- Models */

/** Model profiles (models.yaml `profiles`): which models the roles use. The run form can pick one per run. */
function ProfilesPane(props: { profiles: Profiles | null; onChange: (p: Profiles) => void; notify: Notify }) {
  const p = props.profiles;
  if (!p) return null;
  return (
    <Pane title="Profilo modelli">
      <p className="lead">
        Il profilo decide quali modelli usano i ruoli. «Produzione» sono i modelli della tabella sotto; gli altri profili
        (definiti in <code>profiles</code> di models.yaml) li sostituiscono, per esempio con un modello locale a costo zero.
        Un run tiene il profilo con cui è partito; nel modulo del run puoi sceglierne un altro solo per quel run.
      </p>
      <table className="table">
        <tbody>
          {p.profiles.map((pr) => (
            <tr key={pr.name}>
              <td>
                <label className="field field--check">
                  <input
                    type="radio"
                    name="model-profile"
                    checked={p.active === pr.name}
                    disabled={pr.problems.length > 0 && p.active !== pr.name}
                    onChange={async () => {
                      try {
                        props.onChange(await api.setProfile(pr.name));
                        props.notify(`profilo modelli: ${pr.label}`, "ok");
                      } catch (e) {
                        props.notify(String(e), "bad");
                      }
                    }}
                  />
                  <span>
                    <strong>{pr.label}</strong> <span className="dim">({pr.name})</span>
                  </span>
                </label>
              </td>
              <td>
                {pr.description}
                {pr.name !== "prod" && (
                  <div className="dim small">
                    {pr.changed.length ? `${pr.changed.length} ruoli cambiano modello` : "nessun ruolo cambia"}
                  </div>
                )}
                {pr.problems.map((x) => (
                  <div key={x} className="warn small">
                    {x}
                  </div>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Pane>
  );
}

const KIND_LABEL: Record<string, string> = {
  openai: "compatibile OpenAI (Unsloth Studio, llama.cpp, vLLM, LM Studio)",
  ollama: "Ollama",
};

/** Local model servers: a model "<name>/<model>" runs there, at no cost per token. */
function LocalModelsPane(props: { notify: Notify; onSaved: () => void }) {
  const [info, setInfo] = useState<LocalModels | null>(null);
  const [items, setItems] = useState<LocalModel[]>([]);
  const [dirty, setDirty] = useState(false);
  const [probe, setProbe] = useState<Record<number, { ok: boolean; message: string; models: string[] }>>({});
  const [testing, setTesting] = useState<number | null>(null);

  useEffect(() => {
    api.localModels().then((j) => {
      setInfo(j);
      setItems(j.items);
    });
  }, []);
  if (!info) return null;
  const blank = (): LocalModel => ({
    name: items.some((i) => i.name === "local") ? `local${items.length + 1}` : "local",
    kind: "openai",
    base_url: "http://192.168.1.20:8888/v1",
    model: "",
    context: Number(info.defaults.context ?? 32768),
    output: Number(info.defaults.output ?? 8192),
    concurrency: Number(info.defaults.concurrency ?? 1),
    timeout_s: Number(info.defaults.timeout_s ?? 1800),
  });
  const set = (i: number, patch: Partial<LocalModel>) => {
    setItems(items.map((x, j) => (j === i ? { ...x, ...patch } : x)));
    setDirty(true);
  };
  const num = (i: number, k: keyof LocalModel, label: string, title: string) => (
    <label className="field" title={title}>
      <span>{label}</span>
      <input
        type="number"
        value={Number(items[i][k])}
        onChange={(e) => set(i, { [k]: Number(e.target.value) } as Partial<LocalModel>)}
      />
    </label>
  );

  return (
    <Pane title="Modelli locali">
      <p className="lead">
        Un server di modelli sulla tua rete (es. un PC con GPU). Unsloth Studio, llama.cpp (<code>llama-server</code>), vLLM e LM
        Studio espongono un'API compatibile OpenAI: l'indirizzo finisce di solito con <code>/v1</code>. Per Ollama usa{" "}
        <code>http://host:11434</code>. Un ruolo usa il server con il modello <code>nome/modello</code>, o con il solo{" "}
        <code>nome</code> nei profili (il suo modello predefinito). Costo per token: zero; i limiti di tempo e chiamate del run restano.
        {info.key_set ? " API key impostata." : " Se il server chiede una API key (Unsloth Studio: Settings → API) impostala in Chiavi API → Modelli locali."}
      </p>
      {items.map((it, i) => (
        <div key={i} className="localsrv">
          <div className="localsrv__grid">
            <label className="field">
              <span>Nome</span>
              <input value={it.name} onChange={(e) => set(i, { name: e.target.value.toLowerCase() })} />
            </label>
            <label className="field">
              <span>Tipo</span>
              <select value={it.kind} onChange={(e) => set(i, { kind: e.target.value })}>
                {info.kinds.map((k) => (
                  <option key={k} value={k}>
                    {KIND_LABEL[k] || k}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>Indirizzo</span>
              <input value={it.base_url} onChange={(e) => set(i, { base_url: e.target.value })} />
            </label>
            <label className="field">
              <span>Modello predefinito</span>
              <input
                value={it.model}
                list={`local-models-${i}`}
                placeholder="es. qwen3-14b (usa «Prova» per l'elenco)"
                onChange={(e) => set(i, { model: e.target.value })}
              />
              <datalist id={`local-models-${i}`}>
                {(probe[i]?.models || []).map((m) => (
                  <option key={m} value={m} />
                ))}
              </datalist>
            </label>
            {num(i, "context", "Contesto (token)", "il contesto con cui il server carica il modello: i prompt e la compattazione si adeguano")}
            {num(i, "output", "Output massimo (token)", "al massimo metà del contesto")}
            {num(i, "concurrency", "Chiamate in parallelo", "una GPU ne serve una o due alla volta; le altre aspettano in coda")}
            {num(i, "timeout_s", "Timeout per chiamata (s)", "un modello locale lento può impiegare minuti per una risposta lunga")}
          </div>
          <div className="localsrv__actions">
            <button
              className="btn btn--small"
              disabled={testing !== null}
              onClick={async () => {
                setTesting(i);
                setProbe((p) => {
                  const { [i]: _, ...rest } = p;
                  return rest;
                });
                try {
                  const r = await api.testLocalModel(it);
                  setProbe((p) => ({ ...p, [i]: r }));
                  if (r.ok && !it.model && r.models[0]) set(i, { model: r.models[0] });
                } catch (e) {
                  setProbe((p) => ({ ...p, [i]: { ok: false, message: `prova non riuscita: ${String(e)}`, models: [] } }));
                } finally {
                  setTesting(null);
                }
              }}
            >
              {testing === i ? "Prova in corso…" : "Prova"}
            </button>
            <button
              className="btn btn--small"
              onClick={() => {
                setItems(items.filter((_, j) => j !== i));
                setDirty(true);
              }}
            >
              Rimuovi
            </button>
            {probe[i] && (
              <span className={probe[i].ok ? "ok" : "bad"}>
                {probe[i].message}
                {probe[i].ok && probe[i].models.length ? `: ${probe[i].models.slice(0, 8).join(", ")}` : ""}
              </span>
            )}
          </div>
        </div>
      ))}
      <div className="localsrv__actions">
        <button
          className="btn btn--small"
          onClick={() => {
            setItems([...items, blank()]);
            setDirty(true);
          }}
        >
          Aggiungi server
        </button>
        {dirty && (
          <button
            className="btn btn--small btn--primary"
            onClick={async () => {
              try {
                const j = await api.saveLocalModels(items);
                setInfo(j);
                setItems(j.items);
                setDirty(false);
                props.onSaved();
                props.notify("modelli locali salvati", "ok");
              } catch (e) {
                props.notify(String(e), "bad");
              }
            }}
          >
            Salva
          </button>
        )}
      </div>
    </Pane>
  );
}

export function ModelsView(props: { state: FactoryState | null; notify: Notify }) {
  const [data, setData] = useState<Json | null>(null);
  const [yaml, setYaml] = useState("");
  const [raw, setRaw] = useState(false);
  const [edit, setEdit] = useState<Json>({});
  const [profiles, setProfiles] = useState<Profiles | null>(null);

  const load = () =>
    api.config("models").then((c) => {
      setData(c.data);
      setYaml(c.yaml);
    });
  const loadProfiles = () => api.profiles().then(setProfiles);
  useEffect(() => {
    load();
    loadProfiles();
  }, []);
  const active = profiles?.profiles.find((p) => p.name === profiles.active);
  const effective = active && active.name !== "prod" ? active.models : null;

  const roles: [string, Json][] = Object.entries(data?.roles || {}).map(([k, v]) => [k, typeof v === "string" ? { model: v } : (v as Json)]);
  const prices: Json = data?.prices || {};

  return (
    <div className="stack-panes">
      <ProfilesPane profiles={profiles} onChange={setProfiles} notify={props.notify} />
      <LocalModelsPane notify={props.notify} onSaved={loadProfiles} />
      <Pane
        title="Modelli per ruolo"
        focused
        right={
          <button className="linklike" onClick={() => setRaw((v) => !v)}>
            {raw ? "tabella" : "YAML"}
          </button>
        }
      >
        {raw ? (
          <YamlEditor
            value={yaml}
            onSave={async (y) => {
              try {
                const c = await api.saveConfig("models", y);
                setData(c.data);
                setYaml(c.yaml);
                props.notify("models.yaml salvato", "ok");
              } catch (e) {
                props.notify(String(e), "bad");
              }
            }}
          />
        ) : (
          <>
            <p className="lead">
              {props.state?.mock ? "Modalità mock attiva: nessuna chiamata reale. " : ""}
              Le chiavi dei provider si gestiscono in Impostazioni → Chiavi API.
            </p>
            <table className="table">
              <thead>
                <tr>
                  <th>ruolo</th>
                  <th>modello</th>
                  <th>fallback</th>
                  {effective && <th>con «{active?.label}»</th>}
                  <th className="num">$/M in</th>
                  <th className="num">$/M out</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {roles.map(([role, rc]) => {
                  const e = edit[role];
                  const entry = prices[e?.model ?? rc.model];
                  // [in, out, cached] or {price, since, above, offpeak}: the standard price, with the rest in a tooltip
                  const price: number[] | undefined = Array.isArray(entry) ? entry : entry?.price;
                  const tiers = entry && !Array.isArray(entry) ? priceNote(entry) : "";
                  return (
                    <tr key={role}>
                      <td>{role}</td>
                      <td className="cell-with-icon">
                        <ProviderIcon model={e?.model ?? rc.model} />
                        <input
                          className="cell"
                          value={e?.model ?? rc.model}
                          onChange={(ev) => setEdit({ ...edit, [role]: { ...(e || rc), model: ev.target.value } })}
                          aria-label={`Modello per ${role}`}
                        />
                      </td>
                      <td>
                        <input
                          className="cell"
                          value={e?.fallbackText ?? (rc.fallback || []).join(", ")}
                          onChange={(ev) => setEdit({ ...edit, [role]: { ...(e || rc), fallbackText: ev.target.value } })}
                          aria-label={`Fallback per ${role}`}
                        />
                      </td>
                      {effective && (
                        <td className="cell-with-icon">
                          {effective[role] && effective[role] !== rc.model ? (
                            <>
                              <ProviderIcon model={effective[role]} /> {effective[role]}
                            </>
                          ) : (
                            <span className="dim">uguale</span>
                          )}
                        </td>
                      )}
                      <td className="num" title={tiers}>
                        {price ? price[0] : <span className="warn">?</span>}
                        {tiers && <span className="dim">*</span>}
                      </td>
                      <td className="num" title={tiers}>
                        {price ? price[1] : <span className="warn">?</span>}
                      </td>
                      <td>
                        {e && (
                          <button
                            className="btn btn--small"
                            onClick={async () => {
                              const fb = (e.fallbackText ?? (rc.fallback || []).join(","))
                                .split(",")
                                .map((s: string) => s.trim())
                                .filter(Boolean);
                              try {
                                const c = await api.saveRole(role, e.model ?? rc.model, fb);
                                setData(c.data);
                                setYaml(c.yaml);
                                const { [role]: _, ...rest } = edit;
                                setEdit(rest);
                                props.notify(`${role} → ${e.model ?? rc.model}`, "ok");
                              } catch (err) {
                                props.notify(String(err), "bad");
                              }
                            }}
                          >
                            salva
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <p className="dim small">
              Un modello senza prezzo in <code>prices</code> non entra nel calcolo dei limiti: aggiungilo dal YAML.
            </p>
            {props.state?.usage_today?.length ? (
              <>
                <div className="section-title">Uso di oggi</div>
                <table className="table">
                  <thead>
                    <tr>
                      <th>modello</th>
                      <th>ruolo</th>
                      <th className="num">chiamate</th>
                      <th className="num">token in</th>
                      <th className="num">token out</th>
                      <th className="num">costo</th>
                    </tr>
                  </thead>
                  <tbody>
                    {props.state.usage_today.map((u, i) => (
                      <tr key={i}>
                        <td>
                          <ProviderIcon model={u.model} /> {String(u.model).replace(/^mock:/, "")}
                        </td>
                        <td>{u.role}</td>
                        <td className="num">{u.calls}</td>
                        <td className="num">{(u.tin || 0).toLocaleString("it-IT")}</td>
                        <td className="num">{(u.tout || 0).toLocaleString("it-IT")}</td>
                        <td className="num">
                          {usd(u.cost, 4)}
                          {u.mock ? " (sim.)" : ""}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </>
            ) : null}
          </>
        )}
      </Pane>
    </div>
  );
}

/* ---------------------------------------------------------------- Limits */

export function LimitsView(props: { state: FactoryState | null; notify: Notify }) {
  const [yaml, setYaml] = useState("");
  const [data, setData] = useState<Json>({});
  useEffect(() => {
    api.config("limits").then((c) => {
      setYaml(c.yaml);
      setData(c.data);
    });
  }, []);
  const s = props.state;
  const g = data.global || {};
  const r = data.run_defaults || {};
  return (
    <div className="grid-two grid-two--wide">
      <Pane title="Spesa" className="area-left" focused>
        <dl className="kv kv--wide">
          <dt>oggi</dt>
          <dd>
            {usd(s?.spend_today)} / {usd(g.daily_usd)} <Bar value={s?.spend_today || 0} max={g.daily_usd || 1} width={16} />
          </dd>
          <dt>mese</dt>
          <dd>
            {usd(s?.spend_month)} / {usd(g.monthly_usd)} <Bar value={s?.spend_month || 0} max={g.monthly_usd || 1} width={16} />
          </dd>
          <dt>per progetto/giorno</dt>
          <dd>{usd(g.project_daily_usd)}</dd>
          <dt>run concorrenti</dt>
          <dd>{g.max_concurrent_runs}</dd>
          <dt>chiamate parallele</dt>
          <dd>{g.max_parallel_llm_calls}</dd>
          <dt>run: spesa max</dt>
          <dd>
            {usd(r.max_usd)} · avviso al {Math.round((r.warn_ratio || 0) * 100)}%{r.pause_on_warn ? " con pausa" : ""}
          </dd>
          <dt>run: durata max</dt>
          <dd>{r.max_wall_minutes} min</dd>
          <dt>sandbox</dt>
          <dd>
            {data.sandbox?.mode} · rete {data.sandbox?.network} · docker {s?.docker ? "✓" : "assente"}
          </dd>
        </dl>
        <p className="dim small">La spesa simulata della modalità mock non conta nei limiti giornalieri e mensili.</p>
      </Pane>
      <Pane title="limits.yaml" className="area-right">
        <YamlEditor
          value={yaml}
          onSave={async (y) => {
            try {
              const c = await api.saveConfig("limits", y);
              setYaml(c.yaml);
              setData(c.data);
              props.notify("Limiti salvati: valgono dalla prossima chiamata", "ok");
            } catch (e) {
              props.notify(String(e), "bad");
            }
          }}
        />
      </Pane>
    </div>
  );
}

function YamlEditor(props: { value: string; onSave: (v: string) => void }) {
  const [v, setV] = useState(props.value);
  useEffect(() => setV(props.value), [props.value]);
  const dirty = v !== props.value;
  return (
    <div className="editor">
      <textarea
        className="editor__text"
        spellCheck={false}
        value={v}
        onChange={(e) => setV(e.target.value)}
        onKeyDown={(e) => {
          if ((e.metaKey || e.ctrlKey) && e.key === "s") {
            e.preventDefault();
            props.onSave(v);
          }
        }}
        aria-label="Editor YAML"
      />
      <div className="actions">
        <button className="btn btn--primary" disabled={!dirty} onClick={() => props.onSave(v)}>
          Salva
        </button>
        <span className="dim small">⌘S / Ctrl+S · {dirty ? "modifiche non salvate" : "salvato"}</span>
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- Skills & pipelines */

export function SkillsView() {
  const [skills, setSkills] = useState<Skill[]>([]);
  const [pipes, setPipes] = useState<Pipeline[]>([]);
  const [sel, setSel] = useState(0);
  useEffect(() => {
    api.skills().then(setSkills);
    api.pipelines().then(setPipes).catch(() => setPipes([]));
  }, []);
  const s = skills[sel];
  const usedBy = (n: string) => pipes.filter((p) => (p.skills || []).includes(n)).map((p) => p.title);
  return (
    <div className="grid-two">
      <Pane title="Skill" className="area-left" focused>
        {skills.length === 0 && <Empty>Nessuna skill. Esegui python scripts/install_skills.py</Empty>}
        <ul className="list">
          {skills.map((x, i) => (
            <li key={x.name} className={`row ${i === sel ? "row--sel" : ""}`} onClick={() => setSel(i)}>
              <span className="row__main">
                <span className="row__title">{x.name}</span>
                <span className="row__sub">
                  {usedBy(x.name).length ? `usata da ${usedBy(x.name).join(", ")}` : "non usata dalle pipeline"} · {x.source}
                </span>
              </span>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane title={s ? s.name : "—"} className="area-right">
        {s && (
          <div className="output">
            <p className="lead">{s.description}</p>
            <p className="dim small">
              Una skill è un pacchetto di istruzioni (SKILL.md) e di script che i passi delle pipeline caricano quando servono: non si
              avvia da sola. Per usarla avvia una pipeline che la usa.
            </p>
            <dl className="kv">
              <dt>usata da</dt>
              <dd>{usedBy(s.name).join(", ") || "nessuna pipeline"}</dd>
              <dt>origine</dt>
              <dd>{s.source}</dd>
              <dt>cartella</dt>
              <dd>{s.dir}</dd>
              <dt>SKILL.md</dt>
              <dd>{(s.chars / 1000).toFixed(1)}k caratteri</dd>
            </dl>
            <div className="section-title">File di riferimento</div>
            <ul className="plain">
              {s.files.map((f) => (
                <li key={f}>{f}</li>
              ))}
            </ul>
          </div>
        )}
      </Pane>
    </div>
  );
}
