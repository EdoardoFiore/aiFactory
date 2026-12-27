import { useEffect, useMemo, useState } from "react";
import { api, type Connection, type FactoryState, type Json, type ModelTemplates, type Pipeline, type Project, type Skill, type Use } from "../api";
import { Empty, Pane } from "../components/ui";
import { useKeys } from "../hooks";
import { Readiness } from "./Connections";

export interface RunPreset {
  pipeline: string;
  projectId?: string;
  simulate?: boolean;
  inputs?: Json;
  /** limits of an earlier run, offered again ("Modifica e riesegui") */
  limits?: Json;
}

export default function NewRunView(props: {
  projects: Project[];
  state?: FactoryState | null;
  onStarted: (id: string) => void;
  notify: (msg: string, tone?: string) => void;
  preset?: RunPreset | null;
}) {
  const [pipelines, setPipelines] = useState<Pipeline[]>([]);
  const [sel, setSel] = useState(0);
  const [projectId, setProjectId] = useState<string>("");
  const [inputs, setInputs] = useState<Json>({});
  const [limits, setLimits] = useState<Json>({});
  const [busy, setBusy] = useState(false);
  const [simulate, setSimulate] = useState(false);
  const [conns, setConns] = useState<Connection[]>([]);
  const [profiles, setProfiles] = useState<ModelTemplates | null>(null);
  const [profile, setProfile] = useState("");  // "" = the panel's active model template

  const [tab, setTab] = useState<"start" | "how" | "yaml">("start");
  const [skills, setSkills] = useState<Skill[]>([]);
  const [src, setSrc] = useState("");
  useEffect(() => {
    api
      .pipelines()
      .then((l) => setPipelines([...l].sort((a, b) => catIndex(a) - catIndex(b))))
      .catch((e) => props.notify(String(e), "bad"));
    api.skills().then(setSkills).catch(() => setSkills([]));
    api.connections().then((i) => setConns(i.connections)).catch(() => setConns([]));
    api.templates().then(setProfiles).catch(() => setProfiles(null));
  }, []);
  useEffect(() => {
    if (!projectId && props.projects.length) setProjectId(props.projects[0].id);
  }, [props.projects]);
  // a preset from the tour or the getting-started list picks pipeline, project and simulation
  useEffect(() => {
    const pr = props.preset;
    if (!pr || !pipelines.length) return;
    const i = pipelines.findIndex((x) => x.name === pr.pipeline);
    if (i >= 0) setSel(i);
    if (pr.projectId) setProjectId(pr.projectId);
    setSimulate(!!pr.simulate);
  }, [props.preset, pipelines.length]);

  const p = pipelines[sel];
  useEffect(() => {
    if (p && tab === "yaml") api.pipelineSource(p.name).then(setSrc).catch(() => setSrc(""));
  }, [p?.name, tab]);
  useEffect(() => {
    if (!p) return;
    const d: Json = {};
    for (const i of p.inputs) if (i.default !== undefined) d[i.name] = i.default;
    for (const i of p.inputs) if (i.type === "connection" && d[i.name] === undefined && conns.length === 1) d[i.name] = conns[0].id;
    const pr = props.preset?.pipeline === p.name ? props.preset : null;
    if (pr?.inputs) Object.assign(d, pr.inputs);
    setInputs(d);
    setLimits(pr?.limits ? { ...pr.limits } : {});
  }, [p?.name, props.preset]);

  const missing = useMemo(
    () => (p ? p.inputs.filter((i) => i.required && (inputs[i.name] === undefined || inputs[i.name] === "")) : []),
    [p, inputs],
  );

  useKeys(
    (e) => {
      if (e.key === "j" || e.key === "ArrowDown") setSel((s) => Math.min(pipelines.length - 1, s + 1));
      if (e.key === "k" || e.key === "ArrowUp") setSel((s) => Math.max(0, s - 1));
    },
    [pipelines.length],
  );

  const start = async () => {
    if (!p || missing.length) return;
    setBusy(true);
    try {
      const lim: Json = {};
      for (const [k, v] of Object.entries(limits)) if (v !== "" && v !== undefined) lim[k] = k === "output_style" ? v : Number(v);
      if (profile) lim.model_profile = profile;
      const r = await api.startRun({
        project_id: p.needs_project || projectId ? projectId || null : null,
        pipeline: p.name,
        inputs,
        limits: lim,
        simulate,
      });
      props.notify(`Run avviato: ${r.id}`, "ok");
      props.onStarted(r.id);
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid-two">
      <Pane title="Cosa vuoi fare?" focused className="area-left">
        <p className="dim small startlist__hint">
          Ogni voce è una pipeline: un processo completo con i suoi limiti di spesa. Non sai quale scegliere?{" "}
          <a href="#assistant">Chiedi all'assistente</a>: sceglie la pipeline adatta e compila i campi con te.
        </p>
        <ul className="list" role="listbox" aria-label="Pipeline">
          {pipelines.map((x, i) => (
            <li key={x.name} className="startlist__item" role="none">
              {(i === 0 || catOf(pipelines[i - 1]) !== catOf(x)) && <div className="section-title">{CATS[catOf(x)] || "Altro"}</div>}
              <div
                role="option"
                aria-selected={i === sel}
                className={`row ${i === sel ? "row--sel" : ""}`}
                onClick={() => setSel(i)}
              >
                <span className="row__main">
                  <span className="row__title">{x.title}</span>
                  <span className="row__sub">{x.use_when || x.name}</span>
                </span>
              </div>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane
        title={p ? p.title : "Avvia"}
        className="area-right"
        right={
          p ? (
            <span className="tabs-mini" role="tablist">
              {(
                [
                  ["start", "Avvia"],
                  ["how", "Come funziona"],
                  ["yaml", "Definizione"],
                ] as const
              ).map(([k, l]) => (
                <button key={k} role="tab" aria-selected={tab === k} className={`linklike small ${tab === k ? "on" : ""}`} onClick={() => setTab(k)}>
                  {l}
                </button>
              ))}
            </span>
          ) : undefined
        }
      >
        {!p && <Empty>Caricamento pipeline…</Empty>}
        {p && tab === "how" && <HowItWorks p={p} skills={skills} />}
        {p && tab === "yaml" && (
          <>
            <p className="dim small">
              pipelines/{p.name}.yaml · per cambiarla modifica il file: il pannello la rilegge a ogni apertura.
            </p>
            <pre className="code code--yaml">{src}</pre>
          </>
        )}
        {p && tab === "start" && (
          <form
            className="form"
            onSubmit={(e) => {
              e.preventDefault();
              start();
            }}
          >
            <p className="lead">{p.use_when || p.description}</p>
            {p.produces && (
              <p className="small">
                <span className="dim">Risultato:</span> {p.produces}
              </p>
            )}
            <label className="field">
              <span>Progetto{p.needs_project ? "" : " (opzionale)"}</span>
              <select value={projectId} onChange={(e) => setProjectId(e.target.value)}>
                {!p.needs_project && <option value="">— nessuno —</option>}
                {props.projects.map((x) => (
                  <option key={x.id} value={x.id}>
                    {x.name} — {x.path}
                  </option>
                ))}
              </select>
            </label>
            {p.needs_project && props.projects.length === 0 && (
              <div className="warn">Aggiungi prima un progetto nella sezione Progetti (tasto 4).</div>
            )}
            <Uses p={p} project={props.projects.find((x) => x.id === projectId)} state={props.state} />
            {p.inputs.map((i) => (
              i.type === "projects" ? (
                <RelatedPick
                  key={i.name}
                  label={i.label || i.name}
                  projects={props.projects.filter((x) => x.id !== projectId)}
                  own={props.projects.find((x) => x.id === projectId)}
                  value={Array.isArray(inputs[i.name]) ? inputs[i.name] : []}
                  onChange={(v) => setInputs({ ...inputs, [i.name]: v })}
                />
              ) : i.type === "connections" ? (
                <fieldset key={i.name} className="field connpick">
                  <legend>{i.label || i.name}</legend>
                  {conns.length === 0 && <span className="dim small">Nessuna connessione: aggiungile in Impostazioni → Connessioni.</span>}
                  {conns.map((c) => {
                    const cur: string[] = Array.isArray(inputs[i.name]) ? inputs[i.name] : [];
                    return (
                      <label key={c.id} className="field field--check">
                        <input
                          type="checkbox"
                          checked={cur.includes(c.id)}
                          onChange={(e) =>
                            setInputs({ ...inputs, [i.name]: e.target.checked ? [...cur, c.id] : cur.filter((x) => x !== c.id) })
                          }
                        />
                        <span>
                          {c.name} <span className="dim small">· {c.env === "production" ? "produzione, sola lettura" : c.allow_writes ? "sandbox, scritture con approvazione" : "sandbox, sola lettura"}</span>
                        </span>
                      </label>
                    );
                  })}
                </fieldset>
              ) : (
              <label key={i.name} className={`field ${i.type === "bool" ? "field--check" : ""}`}>
                <span>
                  {i.label || i.name}
                  {i.required && <b className="req"> *</b>}
                </span>
                {i.type === "bool" ? (
                  <input
                    type="checkbox"
                    checked={!!inputs[i.name]}
                    onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.checked })}
                  />
                ) : i.type === "select" ? (
                  <select
                    value={inputs[i.name] ?? ""}
                    onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.value })}
                  >
                    {(i.options || []).map((o) => (
                      <option key={o}>{o}</option>
                    ))}
                  </select>
                ) : i.type === "connection" ? (
                  conns.length ? (
                    <>
                    <select value={inputs[i.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.value })}>
                      <option value="" disabled>
                        scegli…
                      </option>
                      {conns.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name} ({c.env === "production" ? "produzione" : "sandbox"})
                        </option>
                      ))}
                    </select>
                    {(() => {
                      const c = conns.find((x) => x.id === inputs[i.name]);
                      return c ? <Readiness r={c.readiness} compact /> : null;
                    })()}
                    </>
                  ) : (
                    <span className="warn small">Nessuna connessione: aggiungila in Impostazioni → Connessioni (tasto 6).</span>
                  )
                ) : i.type === "int" ? (
                  <input
                    type="number"
                    value={inputs[i.name] ?? ""}
                    onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.value === "" ? "" : Number(e.target.value) })}
                  />
                ) : i.name === "request" || i.name === "topic" || i.name === "goal" ? (
                  <textarea
                    rows={6}
                    value={inputs[i.name] ?? ""}
                    onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.value })}
                  />
                ) : (
                  <input value={inputs[i.name] ?? ""} onChange={(e) => setInputs({ ...inputs, [i.name]: e.target.value })} />
                )}
              </label>
              )
            ))}
            <label className="field field--check simulate">
              <input type="checkbox" checked={simulate} onChange={(e) => setSimulate(e.target.checked)} />
              <span>
                Simulazione: nessuna chiamata ai provider, risposte e costi finti
                <span className="dim small"> · per provare il flusso, non conta nei limiti</span>
              </span>
            </label>
            {profiles && profiles.templates.length > 1 && (
              <label className="field">
                <span>Template modelli di questo run</span>
                <select value={profile} onChange={(e) => setProfile(e.target.value)} aria-label="Template modelli del run">
                  <option value="">
                    quello attivo: {profiles.templates.find((x) => x.id === profiles.active)?.label || profiles.active}
                  </option>
                  {profiles.templates
                    .filter((x) => x.id !== profiles.active)
                    .map((x) => (
                      <option key={x.id} value={x.id} disabled={!simulate && x.problems.length > 0}>
                        {x.label}
                        {x.problems.length ? " (non configurato)" : ""}
                      </option>
                    ))}
                </select>
              </label>
            )}
            <fieldset className="limits">
              <legend>Limiti di questo run (vuoto = predefinito, in grigio · si cambiano in 6 Impostazioni → Limiti)</legend>
              {([
                ["max_usd", "Spesa massima $", "llm"],
                ["max_wall_minutes", "Durata massima (min)", ""],
                ["max_llm_calls", "Chiamate LLM massime", "llm"],
                ["max_web_searches", "Ricerche web massime", "web"],
                ["max_web_fetches", "Pagine web massime", "web"],
                ["max_http_calls", "Chiamate API di terze parti massime", "http"],
              ] as const).map(([k, l, need]) => {
                const off = !!need && !!p.uses && !p.uses[need];
                return (
                <label key={k} className={`field field--inline ${off ? "field--off" : ""}`}
                  title={off ? "Questa pipeline non lo usa: il limite non ha effetto" : undefined}>
                  <span>{l}{off && <span className="small"> · non usato</span>}</span>
                  <input
                    type="number"
                    step="any"
                    min="0"
                    disabled={off}
                    value={off ? "" : limits[k] ?? ""}
                    placeholder={p.limits?.[k] !== undefined ? String(p.limits[k]) : ""}
                    onChange={(e) => setLimits({ ...limits, [k]: e.target.value })}
                  />
                </label>
                );
              })}
              <label className={`field field--inline ${p.uses && !p.uses.llm ? "field--off" : ""}`}
                title="Come scrivono i modelli. I passi che producono documenti per le persone (report, threat model) restano «documento»">
                <span>Stile delle risposte</span>
                <select value={limits.output_style ?? ""} disabled={!!p.uses && !p.uses.llm}
                  onChange={(e) => setLimits({ ...limits, output_style: e.target.value })}>
                  <option value="">predefinito ({STYLE_LABEL[String(p.limits?.output_style || "terse")] || p.limits?.output_style})</option>
                  {Object.entries(STYLE_LABEL).map(([k, l]) => (
                    <option key={k} value={k}>{l}</option>
                  ))}
                </select>
              </label>
            </fieldset>
            <div className="actions">
              <button className="btn btn--primary" disabled={busy || missing.length > 0 || (p.needs_project && !projectId)}>
                {busy ? "Avvio…" : simulate ? "Avvia run simulato" : "Avvia run"}
              </button>
              {missing.length > 0 && <span className="dim">Compila: {missing.map((m) => m.label || m.name).join(", ")}</span>}
            </div>
          </form>
        )}
      </Pane>
    </div>
  );
}

const STYLE_LABEL: Record<string, string> = {
  terse: "sintetico: meno token, tutti i fatti",
  concise: "documento: frasi complete, senza riempitivi",
  full: "libero: nessuna indicazione di stile",
};

const USE_LABEL: Record<string, string> = {
  llm: "modelli AI",
  sandbox: "sandbox del progetto (test e comandi)",
  web: "ricerca e pagine web",
  http: "API di terze parti (connessioni)",
  approvals: "approvazioni tue durante il run",
  writes_code: "modifica il codice (su un branch nuovo)",
};

/** What the selected pipeline will use, with what is not used greyed out and what is missing flagged. */
function Uses(props: { p: Pipeline; project?: Project; state?: FactoryState | null }) {
  const u = props.p.uses;
  if (!u) return null;
  const s = props.project?.settings || {};
  const hasSandbox = !!s.sandbox_image;
  const webOk = !!props.state?.keys?.web_search;
  const note: Record<string, string> = {};
  if (u.sandbox) {
    note.sandbox = !props.project ? "" : hasSandbox
      ? "configurata · se l'immagine non è pronta viene preparata al primo uso (qualche minuto in più)"
      : "non configurata: i test non potranno girare. Progetti → Rileva dal repository → Prepara sandbox";
  }
  if (u.web && !webOk) note.web = "nessuna chiave di ricerca web: si usano solo le pagine richieste esplicitamente";
  if (u.web === "optional") note.web = (note.web ? note.web + " · " : "") + "solo se attivato negli input";
  if (u.approvals === "optional") note.approvals = "solo in alcuni casi";
  if (u.http === "optional") note.http = "solo se servono integrazioni esterne";
  const order: (keyof typeof u)[] = ["llm", "sandbox", "web", "http", "approvals", "writes_code"];
  const icon = (v: Use) => (v === true ? "●" : v === "optional" ? "◐" : "○");
  return (
    <div className="uses" aria-label="Cosa usa questa pipeline">
      <div className="uses__title dim small">Cosa usa questa pipeline</div>
      <ul>
        {order.map((k) => {
          const v = u[k];
          const bad = k === "sandbox" && v && props.project && !hasSandbox;
          return (
            <li key={k} className={`uses__i ${v ? "" : "uses__i--off"} ${bad ? "uses__i--bad" : ""}`}>
              <span className="uses__g">{icon(v)}</span> {USE_LABEL[k]}
              {!v && <span className="small"> · non usato</span>}
              {v && note[k] && <span className="small dim"> · {note[k]}</span>}
            </li>
          );
        })}
      </ul>
    </div>
  );
}

const CATS: Record<string, string> = {
  inizia: "Iniziare un progetto",
  costruisci: "Costruire e modificare",
  verifica: "Verificare",
  studia: "Studiare prima di decidere",
};
const CAT_ORDER = Object.keys(CATS);
const catOf = (p: Pipeline) => (p.category && CATS[p.category] ? p.category : "altro");
const catIndex = (p: Pipeline) => {
  const i = CAT_ORDER.indexOf(catOf(p));
  return i < 0 ? CAT_ORDER.length : i;
};

const STEP_KIND: Record<string, string> = {
  llm: "modello",
  agent: "agente con strumenti",
  ask: "domande a te",
  human: "tua approvazione",
  shell: "comando",
  parallel: "in parallelo",
  group: "gruppo",
  map: "per ogni elemento",
  loop: "ripetuto fino all'esito",
  write: "scrive un file",
  builtin: "operazione della fabbrica",
  pipeline: "altra pipeline",
};

/** What a pipeline does, read from its definition: steps in order, skills, limits. */
function HowItWorks(props: { p: Pipeline; skills: Skill[] }) {
  const { p } = props;
  return (
    <div className="output howto">
      <p>{p.description}</p>
      {p.produces && (
        <p>
          <span className="dim">Risultato:</span> {p.produces}
        </p>
      )}
      <div className="section-title">Passi, in ordine</div>
      <ol className="howto__steps">
        {(p.outline || []).map((st) => (
          <li key={st.id}>
            <b>{st.name}</b> <span className="dim small">· {STEP_KIND[st.type] || st.type}{st.role ? ` · ruolo ${st.role}` : ""}{st.when ? " · solo se serve" : ""}</span>
            {st.children.length > 0 && <div className="dim small">{st.children.join(" · ")}</div>}
          </li>
        ))}
      </ol>
      <div className="section-title">Skill usate</div>
      {(p.skills || []).length === 0 ? (
        <p className="dim small">Nessuna: solo i prompt della pipeline e la knowledge del progetto.</p>
      ) : (
        <ul className="plain">
          {(p.skills || []).map((n) => {
            const sk = props.skills.find((x) => x.name === n);
            return (
              <li key={n}>
                <b>{n}</b>
                {sk ? <span className="dim small"> · {sk.description.slice(0, 220)}</span> : <span className="warn small"> · non installata</span>}
              </li>
            );
          })}
        </ul>
      )}
      <p className="dim small">
        Le skill sono istruzioni e script riusati dai passi (in Impostazioni → Skill). I ruoli diventano modelli in Impostazioni → Modelli; i
        limiti predefiniti sono in Impostazioni → Limiti.
      </p>
      {p.limits && (
        <p className="small">
          <span className="dim">Limiti predefiniti:</span> massimo ${String(p.limits.max_usd ?? "—")} · {String(p.limits.max_wall_minutes ?? "—")} min ·{" "}
          {String(p.limits.max_llm_calls ?? "—")} chiamate
        </p>
      )}
    </div>
  );
}

/** Related sources of a run: other factory projects (ticked) plus online repositories and sites (typed). */
function RelatedPick(props: {
  label: string;
  projects: Project[];
  own?: Project;
  value: string[];
  onChange: (v: string[]) => void;
}) {
  const names = new Set(props.projects.map((x) => x.name));
  const picked = props.value.filter((v) => names.has(v));
  const others = props.value.filter((v) => !names.has(v));
  const [text, setText] = useState(others.join(", "));
  const set = (ps: string[], t: string) =>
    props.onChange([...ps, ...t.split(/[,\n]/).map((x) => x.trim()).filter(Boolean)]);
  const dflt = String(props.own?.settings?.related_projects || "").trim();
  return (
    <fieldset className="field connpick">
      <legend>{props.label}</legend>
      {props.projects.map((x) => (
        <label key={x.id} className="field field--check">
          <input
            type="checkbox"
            checked={picked.includes(x.name)}
            onChange={(e) => set(e.target.checked ? [...picked, x.name] : picked.filter((n) => n !== x.name), text)}
          />
          <span>{x.name}</span>
        </label>
      ))}
      <input
        value={text}
        placeholder="owner/repo, https://github.com/…, https://sito.example"
        onChange={(e) => {
          setText(e.target.value);
          set(picked, e.target.value);
        }}
        aria-label="Repository online o siti"
      />
      <span className="dim small">
        Codice e knowledge dei progetti, un clone dei repository e le pagine pubbliche dei siti: solo lettura, rimossi a fine run.
        {dflt && !props.value.length ? ` Vuoto = quelle del progetto: ${dflt}.` : ""}
      </span>
    </fieldset>
  );
}
