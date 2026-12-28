import { useCallback, useEffect, useRef, useState } from "react";
import { ago, api, usd, type Detection, type DeployInfo, type DetectionAI, type EnvSpec, type FactoryState, type Job, type Json, type LocalModel, type LocalModels, type ModelTemplates, type Pipeline, type ProbeResult, type Project, type RoleSettings, type Skill } from "../api";
import { Bar, Empty, Markdown, Pane } from "../components/ui";
import { ProviderIcon } from "../components/Provider";
import { ImportProject } from "./ImportProject";
import { JobCard } from "../components/Jobs";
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

/** A request about this project: it opens a new conversation in the chat. */
function AskBox(props: { project: string; onAsk: (text: string) => void }) {
  const [text, setText] = useState("");
  return (
    <div className="quickfeat">
      <div className="quickfeat__title">Chiedi al sovrintendente</div>
      <textarea
        rows={3}
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder={`Cosa fare su ${props.project}: una funzione, una correzione, una revisione…`}
        aria-label="Richiesta per il progetto"
      />
      <div className="actions">
        <button type="button" className="btn btn--primary" disabled={text.trim().length < 4} onClick={() => props.onAsk(text.trim())}>
          Apri nella chat
        </button>
      </div>
    </div>
  );
}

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
          <span className="dim">Descrivi l'idea nella chat: il sovrintendente ti intervista, crea il progetto e lo costruisce con i goldfish.</span>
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
          <AskBox project={p.name} onAsk={(request) => props.onFeatureMore(p.id, { request })} />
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
                Onboarding (chat)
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
              <button
                type="button"
                className="btn btn--bad"
                title="Conversazioni, run, copie di lavoro, knowledge e dati del progetto; il repository solo se l'ha clonato la factory. La storia dei costi resta."
                onClick={async () => {
                  if (!confirm(`Eliminare ${p.name} e tutto ciò che la factory ha creato per lui (conversazioni, run, copie di lavoro, knowledge${p.path.includes("/data/repos/") ? ", il clone del repository" : ""})? Non si può annullare.`)) return;
                  try {
                    await api.deleteProject(p.id, true);
                    props.notify(`${p.name} eliminato`, "ok");
                    setSel(null);
                    props.reload();
                  } catch (e) {
                    props.notify(String((e as Error).message), "bad");
                  }
                }}
              >
                Elimina tutto
              </button>
            </div>
            {job && <JobCard id={job.id} notify={props.notify} />}
          </form>
        )}
        {p && ptab === "settings" && <EnvPane pid={p.id} notify={props.notify} />}
        {p && ptab === "settings" && <DeployPane pid={p.id} notify={props.notify} />}
      </Pane>
    </div>
  );
}

const LEVEL: Record<string, string> = {
  A: "A · Docker: tutto in userland",
  B: "B · Docker + servizi simulati",
  C: "C · serve un ambiente esterno",
};

/** The project's environment: what the repository declares or the factory proposes, and what is confirmed. */
function EnvPane({ pid, notify }: { pid: string; notify: Notify }) {
  const [d, setD] = useState<{ found: EnvSpec; confirmed: EnvSpec | null } | null>(null);
  const [show, setShow] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    api.projectEnv(pid).then(setD).catch(() => setD(null));
  }, [pid]);
  useEffect(load, [load]);
  if (!d) return null;
  const f = d.found;
  const c = d.confirmed;
  const same = c && JSON.stringify(c.services) === JSON.stringify(f.services) && JSON.stringify(c.app_env) === JSON.stringify(f.app_env);
  const confirm = async (commit: boolean) => {
    setBusy(true);
    try {
      const r = await api.confirmEnv(pid, commit);
      notify(r.job ? "Ambiente confermato; i file vanno su un branch nuovo (vedi Attività)" : "Ambiente confermato", "ok");
      load();
    } catch (e) {
      notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="envpane">
      <div className="envpane__head">
        <b>Ambiente</b>
        <span className={`tag ${f.level === "C" ? "tag--warn" : ""}`}>{LEVEL[f.level]}</span>
        <span className="dim small">da {f.source === "proposta" ? "proposta della factory (manifest)" : f.source}</span>
        {c ? <span className="tag tag--ok">confermato{same ? "" : " · il repository è cambiato"}</span> : <span className="tag">da confermare</span>}
      </div>
      <p className="dim small">
        Una sola descrizione per controlli, demo della chat e anteprime: servizi di appoggio con valori di prova (mai segreti veri),
        variabili per l'app, dati di prova.
      </p>
      {f.services.length > 0 ? (
        <table className="table small">
          <thead>
            <tr>
              <th>servizio</th>
              <th>immagine</th>
              <th>porta</th>
              <th>perché</th>
            </tr>
          </thead>
          <tbody>
            {f.services.map((s) => (
              <tr key={s.name}>
                <td>{s.name}</td>
                <td>{s.image}</td>
                <td>{s.port || "—"}</td>
                <td className="dim">{(f.evidence || []).find((e) => e.startsWith(s.name + ":"))?.slice(s.name.length + 2) || f.source}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <div className="dim small">Nessun servizio di appoggio: l'app gira da sola.</div>
      )}
      {Object.keys(f.app_env).length > 0 && (
        <div className="small">
          variabili per l'app: <span className="dim">{Object.keys(f.app_env).sort().join(", ")}</span>
        </div>
      )}
      {f.seed.length > 0 && (
        <div className="small">
          dati di prova: <code>{f.seed.join(" && ")}</code>
        </div>
      )}
      {f.level === "C" && (
        <ul className="plain small t-warn">
          {f.reasons.map((r) => (
            <li key={r}>⚠ {r}</li>
          ))}
        </ul>
      )}
      {f.files && (
        <div className="small">
          file proposti:{" "}
          {Object.keys(f.files).map((k) => (
            <button key={k} type="button" className="linklike" onClick={() => setShow(show === k ? null : k)}>
              {k}{" "}
            </button>
          ))}
          {show && <pre className="envpane__file">{f.files[show]}</pre>}
        </div>
      )}
      <div className="row">
        {(!c || !same) && (
          <button type="button" className="btn btn--primary" disabled={busy} onClick={() => confirm(false)}>
            Conferma
          </button>
        )}
        {f.files && (
          <button type="button" className="btn" disabled={busy} onClick={() => confirm(true)} title="Conferma e scrive i file proposti su un branch nuovo del repository (niente push)">
            Conferma e aggiungi al repository
          </button>
        )}
        {c && (
          <button type="button" className="btn" disabled={busy} onClick={() => api.forgetEnv(pid).then(load)}>
            Dimentica
          </button>
        )}
      </div>
    </div>
  );
}

/** Where the product goes, the package the repository has for it, and the last install trial. */
function DeployPane({ pid, notify }: { pid: string; notify: Notify }) {
  const [d, setD] = useState<DeployInfo | null>(null);
  const [type, setType] = useState("");
  const [why, setWhy] = useState("");
  const [job, setJob] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .projectDeploy(pid)
      .then((x) => {
        setD(x);
        setType(x.target?.type || x.detected.type || "");
        setWhy(x.target?.why || x.detected.why || "");
      })
      .catch(() => setD(null));
  }, [pid]);
  useEffect(load, [load]);
  if (!d) return null;
  const t = d.target;
  const tr = t?.last_trial;
  return (
    <div className="envpane">
      <div className="envpane__head">
        <b>Installazione</b>
        {t?.type ? <span className="tag tag--ok">{d.targets[t.type]?.label || t.type}</span> : <span className="tag">target da decidere</span>}
        {!t?.type && d.detected.type && <span className="dim small">il repository suggerisce: {d.targets[d.detected.type]?.label} ({d.detected.why})</span>}
        {tr && (
          <span className={`tag ${tr.ok ? "tag--ok" : "tag--warn"}`}>
            prova {tr.ok ? "riuscita" : "fallita"} · {tr.ref.slice(0, 8)} · {ago(tr.at)}
          </span>
        )}
      </div>
      <p className="dim small">
        Il target si decide in progettazione e condiziona lo stack. Il goldfish «package» scrive deploy/target.json, configurazione e
        INSTALL.md; a ogni consegna la factory installa il commit in un container dedicato, senza modalità demo, e controlla che risponda.
      </p>
      <div className="row">
        <select value={type} onChange={(e) => setType(e.target.value)} aria-label="Target di installazione">
          <option value="">—</option>
          {Object.entries(d.targets).map(([k, v]) => (
            <option key={k} value={k}>
              {v.label}
            </option>
          ))}
        </select>
        <input className="grow" value={why} onChange={(e) => setWhy(e.target.value)} placeholder="perché (vincoli, hosting, sistema operativo)" />
        <button
          type="button"
          className="btn btn--primary"
          disabled={!type || (type === t?.type && why === (t?.why || ""))}
          onClick={() =>
            api
              .setDeploy(pid, type, why)
              .then(() => (notify("Target registrato", "ok"), load()))
              .catch((e) => notify(String(e), "bad"))
          }
        >
          {t?.type ? "Cambia target" : "Conferma target"}
        </button>
      </div>
      {type && d.targets[type] && <div className="dim small">{d.targets[type].hint}</div>}
      {d.manifest ? (
        <div className="small">
          deploy/target.json: <code>{String(d.manifest.type)}</code>
          {d.problems && d.problems.length > 0 ? (
            <ul className="plain t-warn">
              {d.problems.map((x) => (
                <li key={x}>⚠ {x}</li>
              ))}
            </ul>
          ) : (
            <span className="dim"> · completo</span>
          )}
        </div>
      ) : (
        <div className="dim small">Nessun deploy/target.json sul branch principale: lo scrive il goldfish «package» (dalla chat).</div>
      )}
      {tr && (
        <ul className="plain small">
          {tr.steps.map((s, i) => (
            <li key={i} className={s.ok ? "" : "t-bad"} title={s.detail}>
              {s.ok ? "✓" : "✗"} {s.name}
            </li>
          ))}
        </ul>
      )}
      <div className="row">
        <button
          type="button"
          className="btn"
          disabled={!d.manifest}
          title="Installa l'ultimo commit del branch principale come dice deploy/target.json, in un container dedicato poi rimosso"
          onClick={() =>
            api
              .deployTrial(pid)
              .then((j) => setJob(j.id))
              .catch((e) => notify(String(e), "bad"))
          }
        >
          Prova installazione
        </button>
      </div>
      {job && <JobCard id={job} notify={notify} onClose={() => (setJob(null), load())} />}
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

const KIND_LABEL: Record<string, string> = {
  unsloth: "Unsloth Studio",
  openai: "compatibile OpenAI (llama.cpp, vLLM, LM Studio)",
  ollama: "Ollama",
};
const EFFORTS = ["none", "minimal", "low", "medium", "high", "xhigh", "max"];
const jsonText = (v: unknown) => (v === undefined || v === null || (typeof v === "object" && !Object.keys(v as object).length) ? "" : typeof v === "string" ? v : JSON.stringify(v));

/** A role's settings as the editor holds them: lists as comma-separated text. */
interface RoleDraft {
  model: string;
  fallback: string;
  light: string;
  escalate: string;
  effort: string;
  max_tokens: string;
}

const toDraft = (r?: RoleSettings | string | null): RoleDraft => {
  const s: RoleSettings = typeof r === "string" ? { model: r } : r || { model: "" };
  return {
    model: s.model || "",
    fallback: (s.fallback || []).join(", "),
    light: s.light || "",
    escalate: (s.escalate || []).join(", "),
    effort: s.params?.reasoning_effort || "",
    max_tokens: s.max_tokens ? String(s.max_tokens) : "",
  };
};

const list = (v: string) =>
  v
    .split(",")
    .map((x) => x.trim())
    .filter(Boolean);

const fromDraft = (d: RoleDraft): RoleSettings => {
  const out: RoleSettings = { model: d.model.trim() };
  if (list(d.fallback).length) out.fallback = list(d.fallback);
  if (d.light.trim()) out.light = d.light.trim();
  if (list(d.escalate).length) out.escalate = list(d.escalate);
  if (d.effort) out.params = { reasoning_effort: d.effort };
  if (Number(d.max_tokens) > 0) out.max_tokens = Number(d.max_tokens);
  return out;
};

const same = (a: RoleDraft, b: RoleDraft) => JSON.stringify(a) === JSON.stringify(b);

/** Model templates: a model setup per role, as tabs. Produzione is models.yaml; the others are the user's. */
function TemplatesPane(props: { state: FactoryState | null; notify: Notify; rev: number; onChange: () => void }) {
  const [data, setData] = useState<ModelTemplates | null>(null);
  const [prices, setPrices] = useState<Json>({});
  const [yaml, setYaml] = useState("");
  const [raw, setRaw] = useState(false);
  const [sel, setSel] = useState("prod");
  const [edit, setEdit] = useState<Record<string, RoleDraft>>({});
  const [meta, setMeta] = useState<{ label: string; description: string; def: string } | null>(null);
  const [bulk, setBulk] = useState("");
  const [creating, setCreating] = useState<{ label: string; from: string } | null>(null);
  const [busy, setBusy] = useState(false);

  const loadYaml = () =>
    api.config("models").then((c) => {
      setPrices(c.data?.prices || {});
      setYaml(c.yaml);
    });
  const load = (j?: ModelTemplates) => (j ? Promise.resolve(j) : api.templates()).then(setData);
  useEffect(() => {
    load();
    loadYaml();
  }, [props.rev]);

  const t = data?.templates.find((x) => x.id === sel) || data?.templates[0];
  useEffect(() => {
    setEdit({});
    setMeta(t ? { label: t.label, description: t.description, def: typeof t.default === "string" ? t.default : t.default?.model || "" } : null);
    setBulk("");
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [t?.id, data]);
  if (!data || !t || !meta) return null;

  const dirty =
    Object.keys(edit).length > 0 ||
    (!t.builtin && (meta.label !== t.label || meta.description !== t.description || meta.def !== (typeof t.default === "string" ? t.default : t.default?.model || "")));
  const choose = (id: string) => {
    if (dirty && !confirm("Ci sono modifiche non salvate in questo template: lasciarle?")) return;
    setSel(id);
    setCreating(null);
  };
  const act = async (f: () => Promise<ModelTemplates>, ok: string, then?: (j: ModelTemplates) => void) => {
    setBusy(true);
    try {
      const j = await f();
      setData(j);
      then?.(j);
      props.onChange();
      props.notify(ok, "ok");
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };
  const save = () => {
    const saved = Object.fromEntries(Object.entries(t.roles).map(([r, v]) => [r, toDraft(v)]));
    const merged: Record<string, RoleDraft> = { ...saved, ...edit };
    const roles: Record<string, RoleSettings> = {};
    for (const [r, d] of Object.entries(t.builtin ? edit : merged)) if (d.model.trim()) roles[r] = fromDraft(d);
    return act(
      async () => {
        const j = await api.saveTemplate(t.id, t.builtin ? { roles } : { label: meta.label, description: meta.description, roles, default: meta.def.trim() || null });
        if (t.builtin) loadYaml();
        return j;
      },
      t.builtin ? "models.yaml salvato" : `template «${meta.label}» salvato`,
    );
  };
  const models = [...Object.keys(data.servers), ...Object.entries(data.servers).filter(([, m]) => m).map(([s, m]) => `${s}/${m}`), ...data.known_models];

  return (
    <Pane
      title="Template modelli"
      focused
      right={
        t.builtin ? (
          <button className="linklike" onClick={() => setRaw((v) => !v)}>
            {raw ? "tabella" : "YAML"}
          </button>
        ) : undefined
      }
    >
      <p className="lead">
        Un template dice quale modello usa ogni ruolo (con fallback, modello leggero, escalation, effort e limite di output). Ne
        puoi avere quanti vuoi, per esempio uno potente e costoso e uno economico; uno è attivo e un run può sceglierne un altro
        solo per sé. Un run tiene la copia del template con cui è partito. «Produzione» è <code>config/models.yaml</code>.
        {props.state?.mock ? " Modalità mock attiva: nessuna chiamata reale." : ""}
      </p>
      <datalist id="tpl-models">
        {models.map((m) => (
          <option key={m} value={m} />
        ))}
      </datalist>
      <nav className="tabs tpl-tabs" aria-label="Template modelli">
        {data.templates.map((x) => (
          <button key={x.id} className={`tab ${x.id === t.id && !creating ? "tab--on" : ""}`} onClick={() => choose(x.id)}>
            {x.label}
            {x.id === data.active && <span className="ok" title="attivo"> ●</span>}
            {x.problems.length > 0 && <span className="warn" title={x.problems.join("\n")}> !</span>}
          </button>
        ))}
        <button className={`tab ${creating ? "tab--on" : ""}`} onClick={() => !dirty || confirm("Lasciare le modifiche non salvate?") ? setCreating({ label: "", from: t.id }) : null}>
          + nuovo
        </button>
      </nav>

      {creating ? (
        <form
          className="tpl-new"
          onSubmit={(e) => {
            e.preventDefault();
            act(() => api.createTemplate(creating.label, creating.from || undefined), `template «${creating.label}» creato`, (j) => {
              setCreating(null);
              if (j.created) setSel(j.created);
            });
          }}
        >
          <label className="field">
            <span>Nome</span>
            <input autoFocus value={creating.label} placeholder="es. Economico, Potente, Locale Qwen" onChange={(e) => setCreating({ ...creating, label: e.target.value })} />
          </label>
          <label className="field">
            <span>Parti da</span>
            <select value={creating.from} onChange={(e) => setCreating({ ...creating, from: e.target.value })}>
              {data.templates.map((x) => (
                <option key={x.id} value={x.id}>
                  copia di {x.label}
                </option>
              ))}
              <option value="">vuoto (i ruoli restano come Produzione)</option>
            </select>
          </label>
          <button className="btn btn--small btn--primary" disabled={busy || !creating.label.trim()}>
            Crea
          </button>
          <button type="button" className="btn btn--small" onClick={() => setCreating(null)}>
            Annulla
          </button>
        </form>
      ) : raw && t.builtin ? (
        <YamlEditor
          value={yaml}
          onSave={async (y) => {
            try {
              const c = await api.saveConfig("models", y);
              setPrices(c.data?.prices || {});
              setYaml(c.yaml);
              load();
              props.notify("models.yaml salvato", "ok");
            } catch (e) {
              props.notify(String(e), "bad");
            }
          }}
        />
      ) : (
        <>
          <div className="tpl-head">
            {t.builtin ? (
              <div className="dim">{t.description}</div>
            ) : (
              <div className="tpl-head__fields">
                <label className="field">
                  <span>Nome</span>
                  <input value={meta.label} onChange={(e) => setMeta({ ...meta, label: e.target.value })} />
                </label>
                <label className="field">
                  <span>Descrizione</span>
                  <input value={meta.description} placeholder="a cosa serve" onChange={(e) => setMeta({ ...meta, description: e.target.value })} />
                </label>
                <label className="field" title="per i ruoli che il template non elenca, anche quelli aggiunti in futuro a models.yaml; vuoto: come Produzione">
                  <span>Ruoli non elencati</span>
                  <input list="tpl-models" value={meta.def} placeholder="come Produzione" onChange={(e) => setMeta({ ...meta, def: e.target.value })} />
                </label>
              </div>
            )}
            <div className="localsrv__actions">
              {t.id === data.active ? (
                <span className="tag">attivo</span>
              ) : (
                <button
                  className="btn btn--small btn--primary"
                  disabled={busy || dirty || t.problems.length > 0}
                  title={dirty ? "salva prima le modifiche" : t.problems.join("\n")}
                  onClick={() => act(() => api.setProfile(t.id), `template attivo: ${t.label}`)}
                >
                  Usa questo template
                </button>
              )}
              <button className="btn btn--small" disabled={busy} onClick={() => setCreating({ label: `${t.label} (copia)`, from: t.id })}>
                Duplica
              </button>
              {!t.builtin && (
                <button
                  className="btn btn--small btn--bad"
                  disabled={busy}
                  onClick={() => confirm(`Eliminare il template «${t.label}»? I run già partiti con questo template tengono la loro copia.`) && act(() => api.deleteTemplate(t.id), `template «${t.label}» eliminato`, () => setSel("prod"))}
                >
                  Elimina
                </button>
              )}
              {dirty && (
                <>
                  <button className="btn btn--small btn--primary" disabled={busy} onClick={save}>
                    {t.builtin ? "Salva in models.yaml" : "Salva template"}
                  </button>
                  <button className="btn btn--small" disabled={busy} onClick={() => setData({ ...data })}>
                    Annulla modifiche
                  </button>
                </>
              )}
            </div>
            {t.problems.map((x) => (
              <div key={x} className="warn small">
                {x}
              </div>
            ))}
            {!t.builtin && (
              <form
                className="tpl-bulk"
                onSubmit={(e) => {
                  e.preventDefault();
                  const m = bulk.trim();
                  if (!m) return;
                  setEdit(Object.fromEntries(data.roles.map((r) => [r, { ...toDraft({ model: m }) }])));
                  setMeta({ ...meta, def: m });
                }}
              >
                <label className="field">
                  <span>Un modello per tutti i ruoli</span>
                  <input list="tpl-models" value={bulk} placeholder="es. il nome di un server locale" onChange={(e) => setBulk(e.target.value)} />
                </label>
                <button className="btn btn--small" disabled={!bulk.trim()} title="tutti i ruoli su questo modello, senza fallback, modello leggero né escalation">
                  Applica a tutti
                </button>
              </form>
            )}
          </div>
          <div className="tpl-table">
            <table className="table">
              <thead>
                <tr>
                  <th>ruolo</th>
                  <th>modello</th>
                  <th title="provati in ordine se il modello non risponde">fallback</th>
                  <th title="per i passi piccoli e non sensibili (light_if)">leggero</th>
                  <th title="modelli più forti per i passi che salgono di livello">escalation</th>
                  <th>effort</th>
                  <th className="num" title="primo limite di output per chiamata: se la risposta viene tagliata si riprova con di più">max token</th>
                  <th className="num">$/M in</th>
                  <th className="num">$/M out</th>
                </tr>
              </thead>
              <tbody>
                {data.roles.map((role) => {
                  const saved = toDraft(t.roles[role]);
                  const listed = !!t.roles[role];
                  const d = edit[role] || saved;
                  const changed = !!edit[role] && !same(edit[role], saved);
                  const eff = t.effective[role];
                  const setF = (k: keyof RoleDraft, v: string) => {
                    const nd = { ...d, [k]: v };
                    if (same(nd, saved)) {
                      const { [role]: _, ...rest } = edit;
                      setEdit(rest);
                    } else setEdit({ ...edit, [role]: nd });
                  };
                  const entry = prices[d.model || eff];
                  const price: number[] | undefined = Array.isArray(entry) ? entry : entry?.price;
                  const tiers = entry && !Array.isArray(entry) ? priceNote(entry) : "";
                  const local = data.servers[(d.model || eff).split("/")[0]] !== undefined;
                  const cell = (k: keyof RoleDraft, label: string, ph = "") => (
                    <input className={`cell ${k === "model" ? "cell--model" : ""}`} list="tpl-models" value={d[k]} title={d[k] || ph} placeholder={ph} onChange={(e) => setF(k, e.target.value)} aria-label={`${label} per ${role}`} />
                  );
                  return (
                    <tr key={role} className={changed ? "row--changed" : ""}>
                      <td>{role}</td>
                      <td className="cell-with-icon" title={eff && eff !== d.model ? `in uso: ${eff}` : ""}>
                        <ProviderIcon model={d.model || eff} />
                        {cell("model", "Modello", listed ? "" : `${eff} (${meta.def ? "ruoli non elencati" : "come Produzione"})`)}
                      </td>
                      <td>{cell("fallback", "Fallback")}</td>
                      <td>{cell("light", "Modello leggero")}</td>
                      <td>{cell("escalate", "Escalation")}</td>
                      <td>
                        <select className="cell" value={d.effort} onChange={(e) => setF("effort", e.target.value)} aria-label={`Effort per ${role}`}>
                          <option value="">—</option>
                          {data.efforts.map((x) => (
                            <option key={x} value={x}>
                              {x}
                            </option>
                          ))}
                        </select>
                      </td>
                      <td className="num">
                        <input className="cell cell--num" inputMode="numeric" value={d.max_tokens} placeholder="auto" onChange={(e) => setF("max_tokens", e.target.value.replace(/\D/g, ""))} aria-label={`Max token per ${role}`} />
                      </td>
                      <td className="num" title={tiers}>
                        {local ? "0" : price ? price[0] : <span className="warn">?</span>}
                        {tiers && <span className="dim">*</span>}
                      </td>
                      <td className="num" title={tiers}>
                        {local ? "0" : price ? price[1] : <span className="warn">?</span>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="dim small">
            Un modello senza prezzo in <code>prices</code> di models.yaml non entra nel calcolo dei limiti. Un server locale si scrive col suo nome
            (il suo modello predefinito) o come <code>server/modello</code>; costa zero. L'effort non vale per i modelli locali.
          </p>
        </>
      )}
    </Pane>
  );
}

/** Local model servers, each with its own API key: a model "<name>/<model>" runs there, at no cost per token. */
function LocalModelsPane(props: { notify: Notify; onSaved: () => void }) {
  const [info, setInfo] = useState<LocalModels | null>(null);
  const [items, setItems] = useState<LocalModel[]>([]);
  const [keys, setKeys] = useState<Record<number, string>>({});
  const [dirty, setDirty] = useState(false);
  const [probe, setProbe] = useState<Record<number, ProbeResult>>({});
  const [testing, setTesting] = useState<number | null>(null);
  const [loading, setLoading] = useState<number | null>(null);

  const load = (j: LocalModels) => {
    setInfo(j);
    setItems(j.items.map((x) => ({ ...x, was: x.name })));
    setKeys({});
    setDirty(false);
  };
  useEffect(() => {
    api.localModels().then(load);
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
  const saveAll = async () => {
    try {
      let j = await api.saveLocalModels(items);
      for (const [i, v] of Object.entries(keys)) {
        const name = items[Number(i)]?.name;
        const slot = name && j.keys[name];
        if (slot && v.trim()) await api.setKey(slot.name, v.trim());
      }
      if (Object.keys(keys).length) j = await api.localModels();
      load(j);
      props.onSaved();
      props.notify("server locali salvati", "ok");
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  return (
    <Pane title="Server locali">
      <p className="lead">
        Un server di modelli sulla tua rete (es. un PC con GPU). Unsloth Studio, llama.cpp (<code>llama-server --jinja</code>), vLLM e LM
        Studio espongono un'API compatibile OpenAI: l'indirizzo finisce di solito con <code>/v1</code>. Per Ollama usa{" "}
        <code>http://host:11434</code>. Nei template il server si usa col suo nome (il modello predefinito) o come{" "}
        <code>nome/modello</code>. Costo per token: zero; i limiti di tempo e chiamate del run restano. La API key di ogni server
        (Unsloth Studio: Settings → API) si imposta qui o in Impostazioni → Chiavi API: è la stessa, salvata sul server e mai
        rimandata al browser.
      </p>
      {items.map((it, i) => {
        const st = info.keys[it.was || it.name];
        return (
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
                <span>API key {st?.set ? <span className="ok">● impostata {st.hint}</span> : <span className="dim">○ nessuna</span>}</span>
                <input
                  type="password"
                  autoComplete="off"
                  spellCheck={false}
                  value={keys[i] || ""}
                  placeholder={st?.set ? "sostituisci…" : "se il server la chiede"}
                  onChange={(e) => {
                    setKeys({ ...keys, [i]: e.target.value });
                    setDirty(true);
                  }}
                />
              </label>
              <label className="field">
                <span>Modello predefinito</span>
                <input
                  value={it.model}
                  list={`local-models-${i}`}
                  placeholder="usa «Prova» per l'elenco"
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
              <label className="field" title="quando il ruolo non ne chiede uno; adattato ai livelli che il modello supporta">
                <span>Effort predefinito</span>
                <select value={it.effort_default || ""} onChange={(e) => set(i, { effort_default: e.target.value })}>
                  <option value="">quello del modello</option>
                  {(it.effort_levels?.length ? it.effort_levels : EFFORTS).map((x) => (
                    <option key={x} value={x}>
                      {x}
                    </option>
                  ))}
                </select>
              </label>
              {it.kind !== "ollama" && (
                <label className="field field--check" title="manda reasoning_effort (del ruolo o predefinito) al server">
                  <input type="checkbox" checked={it.send_effort ?? it.kind === "unsloth"} onChange={(e) => set(i, { send_effort: e.target.checked })} />
                  <span>Inoltra l'effort al server{it.effort_levels?.length ? ` (livelli: ${it.effort_levels.join(", ")})` : ""}</span>
                </label>
              )}
            </div>
            {it.kind !== "ollama" && (
              <label className="field localsrv__wide" title="campi JSON aggiunti a ogni richiesta; non quelli che attivano strumenti sul server">
                <span>Parametri per ogni richiesta (JSON)</span>
                <input
                  value={jsonText(it.extra_body)}
                  placeholder={it.kind === "unsloth" ? '{"preserve_thinking": false}' : '{"temperature": 0.6}'}
                  onChange={(e) => set(i, { extra_body: e.target.value })}
                  spellCheck={false}
                />
              </label>
            )}
            {it.kind === "unsloth" && (
              <>
                <label className="field localsrv__wide" title="campi di POST /api/inference/load: il modello è quello predefinito">
                  <span>Parametri di caricamento del modello (JSON)</span>
                  <input
                    value={jsonText(it.load)}
                    placeholder='{"max_seq_length": 32768, "cache_ram": 1024, "ctx_checkpoints": 4, "reasoning_budget": 4096}'
                    onChange={(e) => set(i, { load: e.target.value })}
                    spellCheck={false}
                  />
                </label>
                <div className="localsrv__checks">
                  <label className="field field--check" title="se il modello non è caricato, un run lo carica con questi parametri prima di partire (serve una API key con accesso completo)">
                    <input type="checkbox" checked={!!it.auto_load} onChange={(e) => set(i, { auto_load: e.target.checked })} />
                    <span>Carica il modello prima di un run, se non è caricato</span>
                  </label>
                  <label className="field field--check" title="il ruolo web_helper usa la ricerca web di Studio (solo web_search, nessun altro strumento) nei progetti con accesso web aperto">
                    <input type="checkbox" checked={!!it.web_search} onChange={(e) => set(i, { web_search: e.target.checked })} />
                    <span>Ricerca web del server per il ruolo web_helper</span>
                  </label>
                </div>
              </>
            )}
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
                    // the stored key is found by the saved name; a key typed here is tried before saving it
                    const r = await api.testLocalModel({ ...it, name: it.was || it.name, api_key: keys[i]?.trim() || undefined });
                    setProbe((p) => ({ ...p, [i]: r }));
                    if (r.ok) {
                      // the default model (or the loaded one): its context and effort levels, as the server reports them
                      const loadedName = Object.entries(r.details || {}).find(([, d]) => d.loaded)?.[0];
                      const model = it.model || loadedName || r.models[0] || "";
                      const d = r.details?.[model];
                      const patch: Partial<LocalModel> = {};
                      if (model !== it.model) patch.model = model;
                      if (d?.context && d.context !== it.context) patch.context = d.context;
                      if (d?.effort_levels?.length && d.effort_levels.join() !== (it.effort_levels || []).join()) patch.effort_levels = d.effort_levels;
                      if (Object.keys(patch).length) set(i, patch);
                    }
                  } catch (e) {
                    setProbe((p) => ({ ...p, [i]: { ok: false, message: `prova non riuscita: ${String(e)}`, models: [] } }));
                  } finally {
                    setTesting(null);
                  }
                }}
              >
                {testing === i ? "Prova in corso…" : "Prova"}
              </button>
              {it.kind === "unsloth" && it.was && it.model && (
                <button
                  className="btn btn--small"
                  disabled={loading !== null || dirty}
                  title={dirty ? "salva prima le modifiche" : "carica il modello predefinito con i parametri di caricamento (serve una API key con accesso completo)"}
                  onClick={async () => {
                    setLoading(i);
                    try {
                      const r = await api.loadLocalModel(it.was || it.name);
                      setProbe((p) => ({ ...p, [i]: { ok: r.ok, message: r.message, models: p[i]?.models || [] } }));
                    } catch (e) {
                      props.notify(String(e), "bad");
                    } finally {
                      setLoading(null);
                    }
                  }}
                >
                  {loading === i ? "Caricamento…" : "Carica modello"}
                </button>
              )}
              {st?.set && (
                <button
                  className="btn btn--small"
                  onClick={async () => {
                    if (!confirm(`Rimuovere la API key del server «${it.was || it.name}»?`)) return;
                    try {
                      await api.setKey(st.name, null);
                      const j = await api.localModels();
                      setInfo(j);
                      props.notify("API key rimossa", "ok");
                    } catch (e) {
                      props.notify(String(e), "bad");
                    }
                  }}
                >
                  Rimuovi key
                </button>
              )}
              <button
                className="btn btn--small"
                onClick={() => {
                  setItems(items.filter((_, j) => j !== i));
                  setKeys(Object.fromEntries(Object.entries(keys).filter(([k]) => Number(k) !== i).map(([k, v]) => [Number(k) > i ? Number(k) - 1 : Number(k), v])));
                  setProbe({});
                  setDirty(true);
                }}
              >
                Rimuovi server
              </button>
              {probe[i] && (
                <span className={probe[i].ok ? "ok" : "bad"}>
                  {probe[i].message}
                  {probe[i].ok && probe[i].models.length ? `: ${probe[i].models.slice(0, 8).join(", ")}` : ""}
                </span>
              )}
            </div>
          </div>
        );
      })}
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
          <button className="btn btn--small btn--primary" onClick={saveAll}>
            Salva
          </button>
        )}
      </div>
    </Pane>
  );
}

export function ModelsView(props: { state: FactoryState | null; notify: Notify; refreshState?: () => void }) {
  const [rev, setRev] = useState(0);
  return (
    <div className="stack-panes">
      <TemplatesPane state={props.state} notify={props.notify} rev={rev} onChange={() => props.refreshState?.()} />
      <LocalModelsPane
        notify={props.notify}
        onSaved={() => {
          setRev((r) => r + 1);
          props.refreshState?.();
        }}
      />
      {props.state?.usage_today?.length ? (
        <Pane title="Uso di oggi">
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
        </Pane>
      ) : null}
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
  const where = (x: Skill) =>
    x.plugin
      ? x.user_only
        ? "Sovrintendente, solo se lo chiedi (/" + x.name + ")"
        : "Sovrintendente"
      : usedBy(x.name).length
        ? `usata da ${usedBy(x.name).join(", ")}`
        : "non usata dalle pipeline";
  const groups = [
    ["Sovrintendente: flussi di lavoro e plugin", skills.filter((x) => x.plugin)],
    ["Pipeline", skills.filter((x) => !x.plugin)],
  ] as const;
  return (
    <div className="grid-two">
      <Pane title="Skill" className="area-left" focused>
        {skills.length === 0 && <Empty>Nessuna skill. Esegui python scripts/install_skills.py</Empty>}
        {groups.map(([label, xs]) =>
          xs.length ? (
            <div key={label}>
              <div className="section-title">{label}</div>
              <ul className="list">
                {xs.map((x) => {
                  const i = skills.indexOf(x);
                  return (
                    <li key={x.name} className={`row ${i === sel ? "row--sel" : ""}`} onClick={() => setSel(i)}>
                      <span className="row__main">
                        <span className="row__title">{x.name}</span>
                        <span className="row__sub">
                          {where(x)} · {x.source}
                        </span>
                      </span>
                    </li>
                  );
                })}
              </ul>
            </div>
          ) : null,
        )}
      </Pane>
      <Pane title={s ? s.name : "—"} className="area-right">
        {s && (
          <div className="output">
            <p className="lead">{s.description}</p>
            <p className="dim small">
              {s.plugin
                ? s.user_only
                  ? `Fa parte del plugin ${s.plugin}. Il Sovrintendente la usa solo se glielo chiedi: scrivi /${s.name} nella chat.`
                  : `Fa parte del plugin ${s.plugin}: il Sovrintendente la carica da solo quando il lavoro lo richiede, o se gliela nomini in chat.`
                : "Una skill è un pacchetto di istruzioni (SKILL.md) e di script che i passi delle pipeline caricano quando servono: non si avvia da sola. Per usarla avvia una pipeline che la usa."}
            </p>
            <dl className="kv">
              <dt>usata da</dt>
              <dd>{s.plugin ? where(s) : usedBy(s.name).join(", ") || "nessuna pipeline"}</dd>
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
