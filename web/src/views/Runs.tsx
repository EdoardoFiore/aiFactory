import type { RunPreset } from "./NewRun";
import type React from "react";
import { useEffect, useMemo, useRef, useState } from "react";
import { ago, api, duration, usd, type FactoryEvent, type HttpCall, type Json, type Project, type Run, type RunDetail, type Step } from "../api";
import { CallTable } from "./Connections";
import { ArtifactView, Bar, Empty, Markdown, Modal, Pane, Status } from "../components/ui";
import { useKeys, useRunEvents } from "../hooks";
import { ModelTag, ProviderIcon } from "../components/Provider";
import { AfterRun } from "../components/AfterRun";
import { Questions } from "../components/Questions";

const ACTIVE = new Set(["queued", "running", "waiting"]);
/** How a run ended, beyond its status (set by the server when the run ends). */
const OUTCOME: Record<string, [string, string]> = {
  changed: ["con modifiche sul branch", "ok"],
  no_change: ["senza modifiche", "dim"],
  rejected: ["rifiutato da te", "warn"],
  blocked_env: ["ambiente non disponibile", "bad"],
};
const RESUMABLE = new Set(["failed", "cancelled", "budget_exceeded", "interrupted"]);

function depth(id: string): number {
  return (id.match(/\./g) || []).length;
}

function label(s: Step): string {
  const last = s.step_id.split(".").pop() || s.step_id;
  const item = s.step_id.match(/\[(\d+)\]\.[^.]+$/);
  const base = s.name && s.name !== last ? s.name : last;
  return item ? `#${item[1]} ${base}` : base;
}

function eventLine(e: FactoryEvent): { text: string; tone: string; model?: string } {
  const d = e.data || {};
  switch (e.kind) {
    case "step":
      return { text: `${d.status} ${e.step_id}${d.error ? ` — ${d.error}` : ""}`, tone: d.status === "failed" ? "bad" : "dim" };
    case "llm_start":
      return { text: `→ ${d.role} · ${d.model}`, tone: "dim", model: d.model };
    case "llm_end":
      return {
        text: `← ${d.model} in ${d.tokens_in} out ${d.tokens_out}${d.cached_in ? ` cache ${d.cached_in}` : ""} ${usd(d.cost, 4)} ${d.seconds}s${d.tool_calls?.length ? ` tools: ${d.tool_calls.join(", ")}` : ""}`,
        tone: "llm",
        model: d.model,
      };
    case "tool":
      // the factory's agent sends {tool, args}; the Claude Code engine sends {name, target}
      return {
        text: `⚙ ${d.tool ?? d.name ?? "?"} ${(d.args !== undefined ? JSON.stringify(d.args) : String(d.target ?? "")).slice(0, 140)}${d.error ? " ✕" : ""}`,
        tone: d.error ? "bad" : "tool",
      };
    case "http":
      return {
        text: `⇄ ${d.connection} ${d.method} ${d.path || "/"} → ${d.status ?? (d.error ? "✕ " + d.error : "—")} ${d.ms ?? ""}ms`,
        tone: d.error || (d.status || 0) >= 400 ? "bad" : d.read ? "tool" : "warn",
      };
    case "warning":
      return { text: `! ${d.message}`, tone: "warn" };
    case "approval":
      return { text: `? approval ${d.status}${d.note ? ` — ${d.note}` : ""}`, tone: "warn" };
    case "questions":
      return { text: `? domande ${d.status === "pending" ? `in attesa: ${d.message}` : d.status === "answered" ? `risposte (${d.via})${d.stop ? ", intervista chiusa" : ""}` : d.status}`, tone: "warn" };
    case "artifact":
      return { text: `▤ ${d.name}`, tone: "dim" };
    case "run":
      return { text: `run ${d.status}${d.error ? ` — ${d.error}` : ""}`, tone: d.status === "done" ? "ok" : d.status === "failed" ? "bad" : "" };
    default:
      return { text: `${d.message || JSON.stringify(d).slice(0, 200)}`, tone: "" };
  }
}

function time(ts: number): string {
  return new Date(ts * 1000).toLocaleTimeString("it-IT", { hour12: false });
}

export default function RunsView(props: {
  runs: Run[];
  projects: Project[];
  selected: string | null;
  onSelect: (id: string) => void;
  onNew: () => void;
  onEdit: (preset: RunPreset) => void;
  refreshRuns: () => void;
  notify: (msg: string, tone?: string) => void;
  empty?: React.ReactNode;
}) {
  const { runs, selected, onSelect } = props;
  const [focus, setFocus] = useState(0);
  const [detail, setDetail] = useState<RunDetail | null>(null);
  const [stepIdx, setStepIdx] = useState(0);
  const [artifact, setArtifact] = useState<{ name: string; text: string } | null>(null);
  const [note, setNote] = useState("");
  const [approvalOpen, setApprovalOpen] = useState(false);
  const [stepOnly, setStepOnly] = useState(false);
  const [filter, setFilter] = useState("");
  const events = useRunEvents(selected);
  const logRef = useRef<HTMLDivElement>(null);
  const projName = useMemo(() => Object.fromEntries(props.projects.map((p) => [p.id, p.name])), [props.projects]);

  const visibleRuns = useMemo(
    () => runs.filter((r) => !filter || `${r.pipeline} ${projName[r.project_id || ""] || ""} ${r.status}`.includes(filter)),
    [runs, filter, projName],
  );

  // load run detail, then refresh it when its events arrive
  const load = useRef<() => void>(() => {});
  load.current = () => {
    if (!selected) return;
    api.run(selected).then(setDetail).catch(() => setDetail(null));
  };
  useEffect(() => {
    setDetail(null);
    setStepIdx(0);
    setArtifact(null);
    load.current();
  }, [selected]);
  const lastKind = events.length ? events[events.length - 1] : null;
  useEffect(() => {
    if (!lastKind) return;
    if (["step", "run", "approval", "questions", "artifact"].includes(lastKind.kind)) {
      const t = setTimeout(() => load.current(), 250);
      return () => clearTimeout(t);
    }
    if (lastKind.kind === "llm_end") {
      const t = setTimeout(() => load.current(), 1200);
      return () => clearTimeout(t);
    }
  }, [lastKind?.id]);
  useEffect(() => {
    if (lastKind?.kind === "run") props.refreshRuns();
  }, [lastKind?.id]);

  const steps = detail?.steps || [];
  const step = steps[Math.min(stepIdx, steps.length - 1)];
  const waiting = (detail?.approvals || []).filter((a) => a.status === "pending");
  const pending = waiting.filter((a) => a.kind !== "questions");
  const asking = waiting.find((a) => a.kind === "questions");
  const maxCost = Math.max(0.000001, ...steps.map((s) => s.cost_usd));

  // show the artifact of the selected step
  useEffect(() => {
    if (!selected || !step?.output_name || !detail) return setArtifact(null);
    const file = detail.artifacts.find((f) => f === `${step.output_name}.md` || f === `${step.output_name}.json`);
    if (!file) return setArtifact(null);
    api.artifact(selected, file).then((text) => setArtifact({ name: file, text })).catch(() => setArtifact(null));
  }, [selected, step?.step_id, step?.status, detail?.artifacts.length]);

  // third-party API calls of the selected step (agents with the http tool)
  const [calls, setCalls] = useState<HttpCall[]>([]);
  const [call, setCall] = useState<{ id: number; rec: Json } | null>(null);
  const httpCount = step ? events.filter((e) => e.kind === "http" && e.step_id === step.step_id).length : 0;
  useEffect(() => {
    setCall(null);
    if (!selected || !step || !httpCount) return setCalls([]);
    api
      .runHttp(selected)
      .then((all) => setCalls(all.filter((c) => c.step_id === step.step_id)))
      .catch(() => setCalls([]));
  }, [selected, step?.step_id, httpCount]);

  // follow the tail unless the reader scrolled up; decided on scroll, before new lines grow the log
  const stick = useRef(true);
  useEffect(() => {
    const el = logRef.current;
    if (el && stick.current) el.scrollTop = el.scrollHeight;
  }, [events.length]);
  useEffect(() => {
    stick.current = true;
  }, [selected]);
  useEffect(() => {
    document.querySelector(".tree .row--sel")?.scrollIntoView({ block: "nearest" });
  }, [stepIdx]);

  const decide = async (decision: "approve" | "reject") => {
    if (!selected || !pending.length) return;
    try {
      await api.decide(selected, pending[0].step_id, decision, note || undefined);
      setNote("");
      props.notify(decision === "approve" ? "Approvato" : "Rifiutato", decision === "approve" ? "ok" : "warn");
      load.current();
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  const stop = async () => {
    if (!selected || !detail || !ACTIVE.has(detail.run.status)) return;
    if (!confirm("Fermare questo run? Gli step in corso vengono annullati.")) return;
    await api.cancel(selected);
    props.notify("Run fermato", "warn");
  };

  const [resumeUsd, setResumeUsd] = useState("");
  const again = async (how: "resume" | "rerun") => {
    if (!selected || !detail) return;
    if (how === "rerun" && !confirm(`Rieseguire «${detail.run.pipeline}» da capo? Tutti i passi vengono rifatti con nuove chiamate (spesa fino a ${usd(Number(resumeUsd) || detail.run.limits.max_usd || 0)}).`)) return;
    try {
      const lim = resumeUsd ? { max_usd: Number(resumeUsd) } : {};
      const r = how === "resume" ? await api.resume(selected, lim) : await api.rerun(selected, lim);
      setResumeUsd("");
      props.notify(how === "resume" ? "Run ripreso: i passi già completati non vengono rifatti" : "Nuovo run avviato da capo", "ok");
      onSelect(r.id);
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };
  const editAgain = () => {
    if (!detail) return;
    const r = detail.run;
    const limits: Json = {};
    for (const k of ["max_usd", "max_wall_minutes", "max_llm_calls", "max_web_searches", "max_web_fetches", "max_http_calls", "output_style"])
      if (r.limits[k] !== undefined) limits[k] = r.limits[k];
    props.onEdit({ pipeline: r.pipeline, projectId: r.project_id || undefined, simulate: !!r.limits.mock, inputs: r.inputs, limits });
  };

  useKeys(
    (e) => {
      if (e.key === "Tab") {
        e.preventDefault();
        setFocus((f) => (f + (e.shiftKey ? 3 : 1)) % 4);
        return;
      }
      const move = e.key === "j" || e.key === "ArrowDown" ? 1 : e.key === "k" || e.key === "ArrowUp" ? -1 : 0;
      if (move) {
        e.preventDefault();
        if (focus === 0 && visibleRuns.length) {
          const i = Math.max(0, visibleRuns.findIndex((r) => r.id === selected));
          const n = visibleRuns[Math.min(visibleRuns.length - 1, Math.max(0, i + move))];
          if (n) onSelect(n.id);
        } else if (focus === 1) {
          setStepIdx((i) => Math.min(steps.length - 1, Math.max(0, i + move)));
        }
        return;
      }
      if (e.key === "Enter" && focus === 0) setFocus(1);
      else if (e.key === "Enter" && focus === 1) setFocus(2);
      else if (e.key === "a") decide("approve");
      else if (e.key === "r") decide("reject");
      else if (e.key === "x") stop();
      else if (e.key === "f") setStepOnly((v) => !v);
      else if (e.key === "g") setStepIdx(0);
      else if (e.key === "G") setStepIdx(Math.max(0, steps.length - 1));
    },
    [focus, visibleRuns, selected, steps.length, pending.length, note, detail?.run.status],
  );

  const shown = stepOnly && step ? events.filter((e) => e.step_id === step.step_id || e.step_id?.startsWith(step.step_id + ".") || e.step_id?.startsWith(step.step_id + "[")) : events;
  const stepEvents = step ? events.filter((e) => e.step_id === step.step_id) : [];
  const run = detail?.run;

  return (
    <div className="grid-runs">
      <Pane
        title="Run"
        hotkey="1"
        focused={focus === 0}
        onFocus={() => setFocus(0)}
        className="area-list"
        right={<span className="dim">{runs.length}</span>}
      >
        <input
          className="filter"
          placeholder="filtra…"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
          aria-label="Filtra i run"
        />
        {visibleRuns.length === 0 && (
          <Empty>
            Nessun run. Premi <kbd className="kbd">n</kbd> per avviarne uno.
          </Empty>
        )}
        <ul className="list" role="listbox" aria-label="Run">
          {visibleRuns.map((r) => (
            <li
              key={r.id}
              role="option"
              aria-selected={r.id === selected}
              className={`row ${r.id === selected ? "row--sel" : ""}`}
              onClick={() => onSelect(r.id)}
            >
              <Status s={r.status} />
              <span className="row__main">
                <span className="row__title">{r.pipeline}</span>
                <span className="row__sub">
                  {projName[r.project_id || ""] || "—"}
                  {r.limits?.mock ? <span className="tag tag--mock tag--tiny">sim</span> : null}
                </span>
              </span>
              <span className="row__meta">
                <span>{usd(r.cost_usd)}</span>
                <span className="dim">{ago(r.created_at)}</span>
              </span>
            </li>
          ))}
        </ul>
      </Pane>

      <Pane
        title={run ? `Step · ${run.pipeline}` : "Step"}
        hotkey="↹"
        focused={focus === 1}
        onFocus={() => setFocus(1)}
        className="area-steps"
        right={
          run && (
            <span>
              <Status s={run.status} label /> {run.outcome && OUTCOME[run.outcome] && <span className={OUTCOME[run.outcome][1]}>· {OUTCOME[run.outcome][0]} </span>}
              <span className="dim">{duration(run.started_at, run.finished_at)}</span>
            </span>
          )
        }
      >
        {!run && (runs.length === 0 && props.empty ? props.empty : <Empty>Seleziona un run.</Empty>)}
        {run && (
          <>
            <div className="runhead">
              <div>
                <span className="dim">costo </span>
                <b>{usd(run.cost_usd, 3)}</b>
                <span className="dim"> / {usd(run.limits.max_usd)} </span>
                <Bar value={run.cost_usd} max={run.limits.max_usd || 1} width={12} />
              </div>
              <div className="dim">
                {run.llm_calls} chiamate · {(run.tokens_in / 1000).toFixed(1)}k in · {(run.tokens_out / 1000).toFixed(1)}k out
                {run.branch ? ` · ${run.branch}` : ""}
              </div>
              {run.error && <div className="bad">{run.error}</div>}
              {run.limits.resume_from && <div className="dim">ripresa del run {String(run.limits.resume_from)}</div>}
              {run.resumed_by && (
                <div className="ok">
                  ripreso nel run{" "}
                  <button className="linklike" onClick={() => onSelect(run.resumed_by!)}>
                    {run.resumed_by}
                  </button>
                </div>
              )}
              {!ACTIVE.has(run.status) && !run.resumed_by && (
                <div className="again">
                  <div className="again__row">
                    {RESUMABLE.has(run.status) && (
                      <button className="btn btn--primary" onClick={() => again("resume")}>
                        ↺ Riprendi da dove si è fermato
                      </button>
                    )}
                    <button className={RESUMABLE.has(run.status) ? "btn" : "btn btn--primary"} onClick={() => again("rerun")}>
                      ↻ Riesegui da capo
                    </button>
                    <button className="btn" onClick={editAgain}>
                      ✎ Modifica e riesegui
                    </button>
                    <label className="dim small">
                      limite $ <input type="number" min="0" step="any" value={resumeUsd} placeholder={String(run.limits.max_usd ?? "")} onChange={(e) => setResumeUsd(e.target.value)} aria-label="Limite di spesa del nuovo run" />
                    </label>
                  </div>
                  <ul className="again__help dim small">
                    {RESUMABLE.has(run.status) && (
                      <li>
                        <b>Riprendi</b>: stessi input e stesso commit; i passi già completati vengono riusati senza nuove chiamate, si paga solo il lavoro mancante.
                      </li>
                    )}
                    <li>
                      <b>Riesegui da capo</b>: stessi input e limiti, sull'ultimo commit del progetto; tutti i passi vengono rifatti (spesa piena).
                    </li>
                    <li>
                      <b>Modifica e riesegui</b>: apre «Avvia» con questi input e limiti già compilati, da cambiare prima di avviare.
                    </li>
                    {run.pipeline === "onboarding" && (
                      <li>Un nuovo onboarding riscrive la conoscenza del progetto; la versione precedente di ogni file resta in data/knowledge-history.</li>
                    )}
                  </ul>
                </div>
              )}
            </div>
            {selected && run.status === "done" && run.branch && (
              <AfterRun
                runId={selected}
                reloadKey={events.filter((e) => e.kind === "followup").length}
                notify={props.notify}
              />
            )}
            {asking && selected && (
              <Questions
                pending={asking}
                onSubmit={async (answers, stopIt, n) => {
                  try {
                    await api.answer(selected, asking.step_id, answers, stopIt, n || undefined);
                    props.notify(stopIt ? "Intervista chiusa: il resto lo decidono gli agenti" : "Risposte inviate", "ok");
                    load.current();
                  } catch (e) {
                    props.notify(String(e), "bad");
                  }
                }}
              />
            )}
            {pending.length > 0 && (
              <div className="approval" role="alert">
                <div className="approval__title">
                  Serve una decisione · {pending[0].step_id}{" "}
                  <button className="linklike small" onClick={() => setApprovalOpen(true)}>
                    leggi tutto
                  </button>
                </div>
                <pre className="approval__msg">{pending[0].message}</pre>
                {approvalOpen && (
                  <Modal
                    title={`Serve una decisione · ${pending[0].step_id}`}
                    onClose={() => setApprovalOpen(false)}
                    keys={{ a: () => (setApprovalOpen(false), decide("approve")), r: () => (setApprovalOpen(false), decide("reject")) }}
                    actions={
                      <>
                        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="nota (opzionale)" aria-label="Nota per la decisione" />
                        <button className="btn btn--ok" onClick={() => (setApprovalOpen(false), decide("approve"))}>
                          <kbd className="kbd">a</kbd> Approva
                        </button>
                        <button className="btn btn--bad" onClick={() => (setApprovalOpen(false), decide("reject"))}>
                          <kbd className="kbd">r</kbd> Rifiuta
                        </button>
                      </>
                    }
                  >
                    <Markdown text={pending[0].message || ""} />
                  </Modal>
                )}
                <div className="approval__actions">
                  <input
                    value={note}
                    onChange={(e) => setNote(e.target.value)}
                    placeholder="nota (opzionale)"
                    aria-label="Nota per la decisione"
                  />
                  <button className="btn btn--ok" onClick={() => decide("approve")}>
                    <kbd className="kbd">a</kbd> Approva
                  </button>
                  <button className="btn btn--bad" onClick={() => decide("reject")}>
                    <kbd className="kbd">r</kbd> Rifiuta
                  </button>
                </div>
              </div>
            )}
            <ul className="tree" role="listbox" aria-label="Step">
              {steps.map((s, i) => (
                <li
                  key={s.step_id}
                  role="option"
                  aria-selected={i === stepIdx}
                  className={`tree__row ${i === stepIdx ? "row--sel" : ""} ${s.status === "skipped" ? "is-skipped" : ""}`}
                  style={{ paddingLeft: `${0.6 + depth(s.step_id) * 1.2}ch` }}
                  onClick={() => {
                    setStepIdx(i);
                    setFocus(1);
                  }}
                >
                  <Status s={s.status} />
                  <span className="tree__name">
                    {label(s)}
                    {s.round && depth(s.step_id) === 2 ? <span className="dim"> r{s.round}</span> : null}
                  </span>
                  <span className="tree__model">{s.model ? <ModelTag model={s.model} /> : s.type}</span>
                  <span className="tree__cost">
                    {s.cost_usd > 0 ? (
                      <>
                        <Bar value={s.cost_usd} max={maxCost} width={6} relative /> {usd(s.cost_usd, 3)}
                      </>
                    ) : (
                      <span className="dim">{duration(s.started_at, s.finished_at)}</span>
                    )}
                  </span>
                </li>
              ))}
            </ul>
          </>
        )}
      </Pane>

      <Pane
        title={step ? `Output · ${step.step_id}` : "Output"}
        focused={focus === 2}
        onFocus={() => setFocus(2)}
        className="area-output"
        right={step && <Status s={step.status} label />}
      >
        {!step && <Empty>Seleziona uno step.</Empty>}
        {step && (
          <div className="output">
            <dl className="kv">
              <dt>tipo</dt>
              <dd>{step.type}</dd>
              {step.role && (
                <>
                  <dt>ruolo</dt>
                  <dd>{step.role}</dd>
                </>
              )}
              {step.model && (
                <>
                  <dt>modello</dt>
                  <dd>
                    <ProviderIcon model={step.model} label /> {step.model.replace(/^mock:/, "")}
                    {step.model.startsWith("mock:") && <span className="dim"> (simulato)</span>}
                  </dd>
                </>
              )}
              {step.llm_calls > 0 && (
                <>
                  <dt>token</dt>
                  <dd>
                    {step.tokens_in.toLocaleString("it-IT")} in · {step.tokens_out.toLocaleString("it-IT")} out · {step.llm_calls} chiamate · {usd(step.cost_usd, 4)}
                  </dd>
                </>
              )}
              <dt>durata</dt>
              <dd>{duration(step.started_at, step.finished_at) || "—"}</dd>
            </dl>
            {step.error && <pre className="code code--bad">{step.error}</pre>}
            {calls.length > 0 && (
              <>
                <div className="section-title">chiamate a sistemi esterni ({calls.length})</div>
                <CallTable
                  calls={calls}
                  selected={call?.id}
                  onOpen={(c) =>
                    call?.id === c.id ? setCall(null) : api.httpCall(c.id).then((rec) => setCall({ id: c.id, rec })).catch(() => setCall(null))
                  }
                />
                {call && <CallDetail rec={call.rec} />}
              </>
            )}
            {artifact ? (
              <>
                <div className="section-title">{artifact.name}</div>
                <ArtifactView name={artifact.name} text={artifact.text} />
              </>
            ) : (
              stepEvents.length > 0 && (
                <>
                  <div className="section-title">attività dello step</div>
                  <div className="log log--inline">
                    {stepEvents.slice(-120).map((e) => {
                      const l = eventLine(e);
                      return (
                        <div key={e.id} className={`log__line t-${l.tone}`}>
                          <span className="log__time">{time(e.ts)}</span> {l.model && <ProviderIcon model={l.model} size={12} />} {l.text}
                          {e.kind === "tool" && e.data.output ? <pre className="log__out">{String(e.data.output).slice(0, 800)}</pre> : null}
                          {e.kind === "log" && e.data.output ? <pre className="log__out">{String(e.data.output)}</pre> : null}
                        </div>
                      );
                    })}
                  </div>
                </>
              )
            )}
          </div>
        )}
      </Pane>

      <Pane
        title="Eventi"
        focused={focus === 3}
        onFocus={() => setFocus(3)}
        className="area-events"
        right={
          <button className="linklike" onClick={() => setStepOnly((v) => !v)} title="f">
            {stepOnly ? "solo step selezionato" : "tutti"} <kbd className="kbd">f</kbd>
          </button>
        }
      >
        <div
          className="log"
          ref={logRef}
          aria-live="polite"
          onScroll={(e) => {
            const el = e.currentTarget;
            stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40;
          }}
        >
          {shown.length === 0 && <Empty>{selected ? "In attesa di eventi…" : "—"}</Empty>}
          {shown.map((e) => {
            const l = eventLine(e);
            return (
              <div key={e.id} className={`log__line t-${l.tone}`}>
                <span className="log__time">{time(e.ts)}</span> {l.model && <ProviderIcon model={l.model} size={12} />} {l.text}
              </div>
            );
          })}
        </div>
      </Pane>
    </div>
  );
}

function CallDetail({ rec }: { rec: Json }) {
  const resp = rec.response || {};
  let body = String(resp.body ?? "");
  try {
    body = JSON.stringify(JSON.parse(body), null, 1);
  } catch {
    /* not json */
  }
  return (
    <div className="calldetail">
      <div className="small">
        <b>{rec.method}</b> <code>{rec.url}</code>
        <span className="dim"> · {rec.read ? "lettura" : "scrittura"} · {rec.purpose || "—"}</span>
      </div>
      {rec.request_body && <pre className="code">{String(rec.request_body).slice(0, 4000)}</pre>}
      {rec.error && <pre className="code code--bad">{rec.error}</pre>}
      {resp.headers && Object.keys(resp.headers).length > 0 && <pre className="code dim">{JSON.stringify(resp.headers, null, 1)}</pre>}
      {body && <pre className="code">{body.slice(0, 20000)}</pre>}
      <div className="dim small">Dati già ripuliti: credenziali e token sostituiti, dati personali oscurati se attivo sulla connessione.</div>
    </div>
  );
}
