import { useEffect, useRef, useState } from "react";
import { ago, api, type AsstItem, type AsstSession, type Json, type Pipeline, type Project } from "../api";
import { Markdown, Pane } from "../components/ui";
import { ProviderIcon } from "../components/Provider";

type Notify = (msg: string, tone?: string) => void;

const STARTERS: [string, string][] = [
  ["Domanda sul codice", "Dove e come viene gestita l'autenticazione in questo progetto?"],
  ["Modifica rapida", "Correggi un piccolo bug: ti descrivo cosa succede e cosa mi aspetto."],
  ["Nuova feature", "Voglio implementare una nuova feature: aiutami a prepararla e a scrivere una richiesta precisa."],
  ["Onboarding", "Voglio fare l'onboarding di un progetto: controlla cosa serve e preparalo."],
  ["Importa da GitHub", "Voglio importare un'applicazione esistente da GitHub e prepararla per lavorarci."],
  ["Integrazione", "Devo integrare un sistema esterno (es. Microsoft 365 o un gestionale): come procedo?"],
  ["Audit di sicurezza", "Voglio un audit di sicurezza di un progetto: prepara il run."],
  ["Cosa manca?", "Controlla la configurazione del pannello e dimmi cosa manca per lavorare davvero."],
];

const TOOL_LABEL: Record<string, string> = {
  overview: "stato del pannello",
  list_pipelines: "pipeline disponibili",
  project_details: "dettagli del progetto",
  read_knowledge: "file della knowledge",
  run_status: "stato del run",
  github_repos: "repository GitHub",
  github_search: "ricerca su GitHub",
  github_issues: "issue del progetto",
  github_issue: "lettura di una issue",
  code_tree: "file del progetto",
  code_read: "lettura del codice",
  code_search: "ricerca nel codice",
  code_history: "storia git",
  activity: "attività recente",
  run_report: "report del run",
  read_run_artifact: "artefatto del run",
  project_branches: "branch della fabbrica",
  run_followups: "dopo il run",
};

const KIND_LABEL: Record<string, string> = {
  start_run: "Avvio run",
  add_project: "Nuovo progetto",
  clone_repo: "Clonazione repository",
  project_settings: "Impostazioni progetto",
  open_pr: "Apri PR",
  issue_comment: "Commento sulla issue",
  work_plan: "Piano di lavoro",
  git_op: "Git",
};

export default function AssistantView(props: { projects: Project[]; notify: Notify; openRun: (id: string) => void; refreshProjects: () => void }) {
  const [list, setList] = useState<{ id: string; title: string; updated_at: number; busy: number }[]>([]);
  const [sid, setSid] = useState<string | null>(null);
  const [s, setS] = useState<AsstSession | null>(null);
  const [text, setText] = useState("");
  const [pipelines, setPipelines] = useState<Pipeline[]>([]);
  const [models, setModels] = useState<string[]>([]);
  const [draftCtx, setDraftCtx] = useState<{ project_id?: string; model?: string }>({});
  const endRef = useRef<HTMLDivElement>(null);

  const reloadList = () => api.asstSessions().then(setList).catch(() => setList([]));
  useEffect(() => {
    reloadList().then(() => undefined);
    api.pipelines().then(setPipelines).catch(() => setPipelines([]));
    api.asstModels().then(setModels).catch(() => setModels([]));
  }, []);
  // project and model of the conversation: kept on the session (a new one gets the draft choice)
  const setCtx = async (patch: { project_id?: string; model?: string }) => {
    if (!s) return setDraftCtx({ ...draftCtx, ...patch });
    try {
      setS(await api.asstContext(s.id, patch));
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };
  const ctxProject = s ? s.project_id || "" : draftCtx.project_id || "";
  const ctxModel = s ? s.model || "" : draftCtx.model || "";
  useEffect(() => {
    if (!sid && list.length) setSid(list[0].id);
  }, [list.length]);
  useEffect(() => {
    if (!sid) return setS(null);
    api.asstGet(sid).then(setS).catch(() => setS(null));
  }, [sid]);
  // poll while the assistant works
  const lastDone = useRef<string>("");
  useEffect(() => {
    if (!s?.busy) return;
    const t = setInterval(() => {
      api.asstGet(s.id).then((n) => {
        setS(n);
        if (!n.busy) reloadList();
      });
    }, 900);
    return () => clearInterval(t);
  }, [s?.id, s?.busy]);
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
    // when a proposal finished, project lists may have changed
    const done = s?.items.filter((i) => i.type === "proposal" && i.status === "done").map((i) => i.id).join(",") || "";
    if (done !== lastDone.current) {
      lastDone.current = done;
      props.refreshProjects();
    }
  }, [s?.items.length, s?.busy]);

  const send = async (msg: string) => {
    if (!msg.trim()) return;
    try {
      let id = sid;
      if (!id) {
        const n = await api.asstNew();
        id = n.id;
        setSid(id);
        if (draftCtx.project_id || draftCtx.model) await api.asstContext(id, draftCtx);
      }
      setS(await api.asstSend(id, msg));
      setText("");
      reloadList();
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  const card = async (item: AsstItem, body: { action: string; value?: string; payload?: Json; note?: string }) => {
    if (!s) return;
    try {
      setS(await api.asstCard(s.id, item.id, body));
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  return (
    <div className="grid-asst">
      <Pane title="Assistente">
        <p className="dim small asst__sub">Prepara il lavoro con te e agisce solo con la tua approvazione.</p>
        <button
          className="btn btn--primary asst__new"
          onClick={async () => {
            const n = await api.asstNew();
            setSid(n.id);
            setS(n);
            reloadList();
          }}
        >
          Nuova conversazione
        </button>
        <ul className="list">
          {list.map((x) => (
            <li key={x.id} className={`row ${x.id === sid ? "row--sel" : ""}`} onClick={() => setSid(x.id)}>
              <span className="row__main">
                <span className="row__title">{x.title}</span>
                <span className="row__sub">
                  {x.busy ? "sta rispondendo…" : `${ago(x.updated_at)} fa`}
                </span>
              </span>
            </li>
          ))}
        </ul>
        {list.length === 0 && <p className="dim small">Nessuna conversazione. Scrivi a destra o scegli uno spunto.</p>}
      </Pane>

      <Pane
        title={s?.title && s.items.length ? s.title : "Cosa vuoi fare?"}
        right={
          s && s.items.length > 0 ? (
            <button
              className="linklike small"
              onClick={async () => {
                if (!confirm("Eliminare questa conversazione?")) return;
                await api.asstDelete(s.id);
                setSid(null);
                setS(null);
                reloadList();
              }}
            >
              elimina
            </button>
          ) : undefined
        }
        className="asst__chat"
      >
        <div className="asst__ctx small">
          <label>
            progetto{" "}
            <select value={ctxProject} onChange={(e) => setCtx({ project_id: e.target.value })} aria-label="Progetto della conversazione">
              <option value="">nessuno</option>
              {props.projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            modello{" "}
            <select value={ctxModel} onChange={(e) => setCtx({ model: e.target.value })} aria-label="Modello dell'assistente">
              <option value="">predefinito{models[0] ? ` (${models[0].split("/").pop()})` : ""}</option>
              {models.map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </label>
          <span className="dim">
            {ctxProject
              ? "domande sul codice lette da git (solo file versionati); richieste → pipeline adatta, altrimenti modifica rapida"
              : "scegli un progetto per domande sul codice e modifiche rapide"}
          </span>
        </div>
        <div className="asst__thread">
          {(!s || s.items.length === 0) && (
            <div className="asst__intro">
              <p className="lead">
                Descrivi cosa vuoi ottenere. L'assistente controlla lo stato del pannello, ti fa una domanda alla volta e prepara le
                azioni (avviare un run, aggiungere o clonare un progetto, cambiare le impostazioni): niente parte senza il tuo «Approva».
              </p>
              <div className="asst__starters">
                {STARTERS.map(([label, msg]) => (
                  <button key={label} className="btn preset" onClick={() => send(msg)}>
                    <b>{label}</b>
                    <span className="dim small">{msg}</span>
                  </button>
                ))}
              </div>
            </div>
          )}
          {s?.items.map((it) => (
            <Item key={it.id} it={it} busy={s.busy} projects={props.projects} pipelines={pipelines} onCard={card} openRun={props.openRun} />
          ))}
          {s?.busy && <div className="asst__typing dim">◐ l'assistente sta lavorando…</div>}
          <div ref={endRef} />
        </div>
        <form
          className="asst__input"
          onSubmit={(e) => {
            e.preventDefault();
            send(text);
          }}
        >
          <textarea
            className="cell"
            rows={2}
            value={text}
            placeholder="es. voglio aggiungere l'esportazione CSV degli ordini: predisponi tutto"
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send(text);
              }
            }}
            disabled={!!s?.busy}
            aria-label="Messaggio per l'assistente"
          />
          <button className="btn btn--primary" disabled={!text.trim() || !!s?.busy}>
            Invia
          </button>
        </form>
        <p className="dim small asst__hint">Invio per mandare, Maiusc+Invio per andare a capo. Non incollare chiavi o password qui.</p>
      </Pane>
    </div>
  );
}

function Item(props: {
  it: AsstItem;
  busy: boolean;
  projects: Project[];
  pipelines: Pipeline[];
  onCard: (it: AsstItem, body: { action: string; value?: string; payload?: Json; note?: string }) => void;
  openRun: (id: string) => void;
}) {
  const { it } = props;
  if (it.type === "user") return <div className="msg msg--user">{it.text}</div>;
  if (it.type === "assistant")
    return (
      <div className="msg msg--asst">
        {it.model && <ProviderIcon model={it.model} size={12} />}
        <Markdown text={it.text || ""} />
      </div>
    );
  if (it.type === "tool")
    return (
      <div className="msg--tool dim small">
        ⚙ ha letto: {TOOL_LABEL[it.name || ""] || it.name}
        {it.args && Object.keys(it.args).length ? ` (${Object.values(it.args).join(", ").slice(0, 80)})` : ""}
      </div>
    );
  if (it.type === "error") return <div className="msg msg--err bad">✕ {it.text}</div>;
  if (it.type === "plan")
    return (
      <div className="msg--tool small asst-plan">
        📋 <b>{it.title}</b>: {it.text} <span className="dim">(vista Piani, tasto 8)</span>
      </div>
    );
  if (it.type === "question") return <Question {...props} />;
  return <Proposal {...props} />;
}

function Question(props: { it: AsstItem; busy: boolean; onCard: (it: AsstItem, body: { action: string; value?: string }) => void }) {
  const { it } = props;
  const [free, setFree] = useState("");
  const pending = it.status === "pending";
  return (
    <div className={`card card--q ${pending ? "" : "card--closed"}`}>
      {it.details && (
        <div className="card__details">
          <Markdown text={it.details} />
        </div>
      )}
      <div className="card__title">? {it.question}</div>
      {pending ? (
        <>
          <div className="card__opts">
            {(it.options || []).map((o) => (
              <button key={o} className="btn" disabled={props.busy} onClick={() => props.onCard(it, { action: "answer", value: o })}>
                {o}
              </button>
            ))}
          </div>
          {it.allow_text !== false && (
            <form
              className="keyform"
              onSubmit={(e) => {
                e.preventDefault();
                if (free.trim()) props.onCard(it, { action: "answer", value: free.trim() });
              }}
            >
              <input className="cell" value={free} onChange={(e) => setFree(e.target.value)} placeholder="oppure scrivi la tua risposta" />
              <button className="btn btn--small" disabled={!free.trim() || props.busy}>
                Rispondi
              </button>
            </form>
          )}
        </>
      ) : (
        <div className="small dim">{it.status === "answered" ? `→ ${it.answer}` : "superata da un nuovo messaggio"}</div>
      )}
    </div>
  );
}

function Proposal(props: {
  it: AsstItem;
  busy: boolean;
  projects: Project[];
  pipelines: Pipeline[];
  onCard: (it: AsstItem, body: { action: string; payload?: Json; note?: string }) => void;
  openRun: (id: string) => void;
}) {
  const { it } = props;
  const [p, setP] = useState<Json>(it.payload || {});
  const [note, setNote] = useState("");
  useEffect(() => setP(it.payload || {}), [it.id, it.status]);
  const pending = it.status === "pending";
  const pl = props.pipelines.find((x) => x.name === p.pipeline);
  const set = (patch: Json) => setP({ ...p, ...patch });

  return (
    <div className={`card card--p card--${it.status}`}>
      <div className="card__head">
        <span className="tag">{KIND_LABEL[it.kind || ""] || it.kind}</span>
        <b>{it.title}</b>
        <span className={`card__st st-${it.status}`}>
          {{ pending: "da approvare", running: "in esecuzione…", done: "✓ eseguita", rejected: "rifiutata", failed: "✕ non riuscita" }[
            it.status as string
          ] || it.status}
        </span>
      </div>
      {it.explanation && <Markdown text={it.explanation} />}
      {it.warning && <div className="warn small">⚠ {it.warning}</div>}

      <fieldset className="card__fields" disabled={!pending || props.busy}>
        {it.kind === "start_run" && (
          <>
            <div className="form-row">
              <label className="field">
                <span>Pipeline</span>
                <input value={pl ? `${pl.title} (${p.pipeline})` : p.pipeline} disabled />
              </label>
              <label className="field">
                <span>Progetto</span>
                <select value={p.project_id || ""} onChange={(e) => set({ project_id: e.target.value || null })}>
                  <option value="">— nessuno —</option>
                  {props.projects.map((x) => (
                    <option key={x.id} value={x.id}>
                      {x.name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            {Object.entries(p.inputs || {}).map(([k, v]) => {
              const spec = pl?.inputs.find((i) => i.name === k);
              const label = spec?.label || k;
              const setIn = (nv: unknown) => set({ inputs: { ...p.inputs, [k]: nv } });
              if (typeof v === "boolean")
                return (
                  <label key={k} className="field field--check">
                    <input type="checkbox" checked={v} onChange={(e) => setIn(e.target.checked)} />
                    <span>{label}</span>
                  </label>
                );
              if (Array.isArray(v))
                return (
                  <label key={k} className="field">
                    <span>{label}</span>
                    <input value={v.join(", ")} onChange={(e) => setIn(e.target.value.split(/[,\s]+/).filter(Boolean))} />
                  </label>
                );
              if (typeof v === "number")
                return (
                  <label key={k} className="field">
                    <span>{label}</span>
                    <input type="number" value={v} onChange={(e) => setIn(Number(e.target.value))} />
                  </label>
                );
              const long = String(v ?? "").length > 80 || k === "request" || k === "goal" || k === "topic";
              return (
                <label key={k} className="field">
                  <span>{label}</span>
                  {long ? (
                    <textarea rows={Math.min(16, Math.max(4, String(v).split("\n").length + 1))} value={String(v ?? "")} onChange={(e) => setIn(e.target.value)} />
                  ) : (
                    <input value={String(v ?? "")} onChange={(e) => setIn(e.target.value)} />
                  )}
                </label>
              );
            })}
            <label className="field field--check">
              <input type="checkbox" checked={!!p.simulate} onChange={(e) => set({ simulate: e.target.checked })} />
              <span>Simulazione (nessuna chiamata ai provider, costo finto)</span>
            </label>
            {p.limits && Object.keys(p.limits).length > 0 && (
              <div className="small dim">Limiti per questo run: {Object.entries(p.limits).map(([k, v]) => `${k} = ${v}`).join(" · ")}</div>
            )}
          </>
        )}
        {it.kind === "add_project" && (
          <div className="form-row">
            <label className="field">
              <span>Nome</span>
              <input value={p.name || ""} onChange={(e) => set({ name: e.target.value })} />
            </label>
            <label className="field">
              <span>Percorso</span>
              <input value={p.path || ""} onChange={(e) => set({ path: e.target.value })} />
            </label>
          </div>
        )}
        {it.kind === "clone_repo" && (
          <>
            <label className="field">
              <span>Repository</span>
              <input value={p.source || ""} onChange={(e) => set({ source: e.target.value })} />
            </label>
            <div className="form-row">
              <label className="field">
                <span>Nome del progetto</span>
                <input value={p.name || ""} onChange={(e) => set({ name: e.target.value })} />
              </label>
              <label className="field">
                <span>Branch (vuoto = predefinito)</span>
                <input value={p.branch || ""} onChange={(e) => set({ branch: e.target.value })} />
              </label>
            </div>
            <div className="small dim">Il codice di terzi viene clonato nella cartella dati e gira solo nella sandbox Docker.</div>
          </>
        )}
        {it.kind === "work_plan" && (
          <>
            {p.goal && <div className="small">{p.goal}</div>}
            <ol className="small gitsteps">
              {(p.steps || []).map((s: { id: string; title: string; pipeline: string; depends_on: string[]; inputs: Record<string, unknown> }) => (
                <li key={s.id}>
                  <b>{s.title}</b> · {s.pipeline}
                  {s.depends_on?.length ? <span className="dim"> · dopo {s.depends_on.join(", ")}</span> : null}
                  <div className="dim">{String((s.inputs || {}).request || (s.inputs || {}).issue || "").slice(0, 200)}</div>
                </li>
              ))}
            </ol>
            <div className="form-row">
              <label className="field">
                <span>Spesa massima del piano ($)</span>
                <input type="number" step="0.5" value={p.max_usd ?? ""} onChange={(e) => set({ max_usd: Number(e.target.value) })} />
              </label>
              <label className="field">
                <span>Run al massimo</span>
                <input type="number" value={p.max_runs ?? ""} onChange={(e) => set({ max_runs: Number(e.target.value) })} />
              </label>
              <label className="field">
                <span>Ore al massimo</span>
                <input type="number" value={p.max_hours ?? ""} onChange={(e) => set({ max_hours: Number(e.target.value) })} />
              </label>
              <label className="field">
                <span>Decisioni intermedie</span>
                <select value={p.approval_policy || "ask"} onChange={(e) => set({ approval_policy: e.target.value })}>
                  <option value="ask">chiedile a me</option>
                  <option value="internal">le prende il piano (es. approvare il piano di un run)</option>
                </select>
              </label>
            </div>
            <div className="small dim">
              Approvi una volta: ogni passo parte quando i precedenti sono finiti; dopo ognuno un modello decide se andare avanti,
              aggiungere correzioni (quick, ci-fix, sync-branch, code-review, issue) entro i limiti, chiederti qualcosa o fermarsi.
              Altre pipeline aggiunte aspettano il tuo ok. Push, PR e unioni restano a te, run per run.
            </div>
          </>
        )}
        {it.kind === "issue_comment" && (
          <div className="small dim">Commento pubblico su GitHub per la issue del run {p.run_id}: il testo è nel report del run.</div>
        )}
        {it.kind === "git_op" && (
          <>
            <div className="small dim">
              {p.op_title || p.op} · progetto {props.projects.find((x) => x.id === p.project_id)?.name || p.project_id}
            </div>
            <ol className="small gitsteps">
              {(p.steps || []).map((s: string, i: number) => (
                <li key={i}>{s}</li>
              ))}
            </ol>
          </>
        )}
        {it.kind === "project_settings" && (
          <>
            <div className="small dim">Progetto: {props.projects.find((x) => x.id === p.project_id)?.name || p.project_id}</div>
            {Object.entries(p.settings || {}).map(([k, v]) => (
              <label key={k} className="field">
                <span>{k}</span>
                <input value={String(v)} onChange={(e) => set({ settings: { ...p.settings, [k]: e.target.value } })} />
              </label>
            ))}
          </>
        )}
      </fieldset>

      {pending && (
        <div className="card__actions">
          <button className="btn btn--ok" disabled={props.busy} onClick={() => props.onCard(it, { action: "approve", payload: p, note })}>
            Approva
          </button>
          <input className="cell" value={note} onChange={(e) => setNote(e.target.value)} placeholder="nota per l'assistente (facoltativa)" />
          <button className="btn btn--bad" disabled={props.busy} onClick={() => props.onCard(it, { action: "reject", note })}>
            Rifiuta
          </button>
        </div>
      )}
      {it.status === "done" && it.result && (
        <div className="card__result small">
          {it.result.run_id ? (
            <button className="linklike" onClick={() => props.openRun(it.result!.run_id)}>
              Apri il run {it.result.run_id}
            </button>
          ) : it.result.project_id ? (
            <span className="ok">
              Progetto «{it.result.name}» registrato{it.result.path ? ` in ${it.result.path}` : ""}
            </span>
          ) : (
            <span className="ok">Fatto</span>
          )}
        </div>
      )}
      {it.status === "failed" && <div className="bad small">{it.error}</div>}
      {it.status === "rejected" && it.note && <div className="dim small">Nota: {it.note}</div>}
    </div>
  );
}
