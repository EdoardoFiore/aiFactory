import { useEffect, useRef, useState } from "react";
import { api, duration, type Job, type Json } from "../api";
import { useJob } from "../hooks";

const STATUS: Record<string, [string, string]> = {
  running: ["◐", "in corso"],
  done: ["✓", "completata"],
  failed: ["✕", "non riuscita"],
  cancelled: ["■", "fermata"],
  interrupted: ["!", "interrotta dal riavvio del server"],
};

export const KIND_LABEL: Record<string, string> = { clone: "clone", prepare: "sandbox", repair: "riparazione AI", detect: "rilevazione AI", preview: "anteprima", pr: "pull request" };

export function JobStatus({ s }: { s: string }) {
  const [g, l] = STATUS[s] || ["?", s];
  return (
    <span className={`jobst jobst--${s}`} title={l}>
      <span aria-hidden="true">{g}</span> {l}
    </span>
  );
}

/** One activity: live while it runs, with its step, log and result. */
export function JobCard(props: { id: string; full?: boolean; onClose?: () => void; notify?: (m: string, t?: string) => void }) {
  const job = useJob(props.id);
  const [all, setAll] = useState(!!props.full);
  const [now, setNow] = useState(Date.now() / 1000);
  const logRef = useRef<HTMLPreElement>(null);
  useEffect(() => {
    if (job?.status !== "running") return;
    const t = setInterval(() => setNow(Date.now() / 1000), 1000);
    return () => clearInterval(t);
  }, [job?.status]);
  useEffect(() => {
    if (all && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight;
  }, [job?.log.length, all]);
  if (!job) return null;
  const lines = all ? job.log : job.log.slice(-4);
  const targets: Json[] = job.result?.targets || [];

  return (
    <div className={`jobcard jobcard--${job.status}`} role="status" aria-live="polite">
      <div className="jobcard__head">
        <JobStatus s={job.status} />
        <b>{job.title}</b>
        <span className="dim small">{duration(job.started, job.status === "running" ? now : job.finished)}</span>
        <span className="topbar__spacer" />
        {job.status === "running" && (
          <button
            className="linklike small bad"
            onClick={async () => {
              if (!confirm("Fermare questa attività? Il container in esecuzione viene arrestato.")) return;
              try {
                await api.cancelJob(job.id);
              } catch (e) {
                props.notify?.(String(e), "bad");
              }
            }}
          >
            ferma
          </button>
        )}
        <button className="linklike small" onClick={() => setAll((v) => !v)}>
          {all ? "meno righe" : `log completo (${job.log.length})`}
        </button>
        {props.onClose && (
          <button className="linklike small" onClick={props.onClose} aria-label="Chiudi">
            ✕
          </button>
        )}
      </div>
      {job.step && <div className="small">{linkLocal(job.step)}</div>}
      {lines.length > 0 && (
        <pre ref={logRef} className={`jobcard__log ${all ? "jobcard__log--all" : ""}`}>
          {lines.join("\n")}
        </pre>
      )}
      {targets.map((x) => (
        <div key={x.name} className="small">
          <b>{x.name}</b> <span className="dim">{x.image}</span>{" "}
          {x.error ? (
            <span className="bad">preparazione non riuscita</span>
          ) : x.test ? (
            <span className={x.test.code === 0 ? "ok" : "bad"}>test {x.test.code === 0 ? "superati" : `falliti (exit ${x.test.code})`}</span>
          ) : (
            <span className="dim">nessun comando di test</span>
          )}
          {!x.error && x.build && (
            <>
              {" · "}
              <span className={x.build.code === 0 ? "ok" : "bad"}>build {x.build.code === 0 ? "riuscita" : `fallita (exit ${x.build.code})`}</span>
            </>
          )}
        </div>
      ))}
      {job.kind === "detect" && job.status === "done" && (
        <div className="ok small">Proposte pronte nel riquadro «Rilevato dal repository»: controllale prima di salvarle.</div>
      )}
      {job.result?.project_id && job.kind === "clone" && <div className="ok small">Progetto «{job.result.name}» registrato in {job.result.path}</div>}
      {job.error && job.status !== "done" && <pre className="jobcard__log bad">{job.error.slice(-1500)}</pre>}
    </div>
  );
}

export function JobRow(props: { job: Job; selected: boolean; onClick: () => void }) {
  const j = props.job;
  return (
    <li className={`row ${props.selected ? "row--sel" : ""}`} onClick={props.onClick}>
      <span className="row__main">
        <span className="row__title">
          <JobStatus s={j.status} /> {j.title}
        </span>
        <span className="row__sub">
          {KIND_LABEL[j.kind] || j.kind} · {new Date(j.started * 1000).toLocaleTimeString()} · {duration(j.started, j.finished)}
          {j.step ? ` · ${j.step}` : ""}
        </span>
      </span>
    </li>
  );
}

/** Turn the local preview address in a step text into a link (only http://127.0.0.1:<port>/). */
function linkLocal(text: string) {
  const m = text.match(/http:\/\/127\.0\.0\.1:\d{2,5}\//);
  if (!m || m.index === undefined) return text;
  return (
    <>
      {text.slice(0, m.index)}
      <a href={m[0]} target="_blank" rel="noreferrer">
        {m[0]}
      </a>
      {text.slice(m.index + m[0].length)}
    </>
  );
}
