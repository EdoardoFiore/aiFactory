import { useEffect, useState } from "react";
import { ago, api, usd, type OvActivity, type Project } from "../api";
import { Markdown, Pane } from "../components/ui";
import { useLive } from "../hooks";
import { KnowledgeView, ProjectsView } from "./Config";
import SchedulesView from "./Schedules";

type Notify = (msg: string, tone?: string) => void;
type Conv = OvActivity["conversations"][number];

const ST: Record<string, string> = {
  idle: "pronto",
  queued: "in coda",
  working: "al lavoro",
  waiting_user: "attende te",
  interrupted: "interrotto",
  error: "errore",
};

/** What the chat produced: each conversation's delivery, demo and branch, newest first. */
function Deliveries({ convs }: { convs: Conv[] }) {
  if (!convs.length) return <div className="dim">Nessun lavoro ancora: scrivi la prima richiesta nella Chat.</div>;
  return (
    <div className="work-cards">
      {convs.map((c) => (
        <article key={c.id} className={`work-card ${c.waiting ? "work-card--wait" : ""}`}>
          <header className="work-card__head">
            <a className="work-card__title" href={`#chat/${c.id}`}>
              {c.title}
            </a>
            <span className={`ov-st ov-st--${c.status}`}>{c.waiting ? "attende te" : ST[c.status] || c.status}</span>
          </header>
          <div className="work-card__meta dim small">
            {c.project || "nessun progetto"}
            {c.branch ? ` · ${c.branch}` : ""} · {usd(c.spent)} · {c.turns} turni · {c.tasks} goldfish · {c.commits} commit · {ago(c.updated_at)}
          </div>
          {c.last_delivery ? (
            <div className="work-card__delivery">
              <span className="tag tag--ok">consegnato {ago(c.last_delivery.ts)}</span>
              {c.last_delivery.verify && (
                <span className={`tag ${c.last_delivery.verify === "pass" ? "tag--ok" : "tag--bad"}`}>
                  verificatore: {c.last_delivery.verify === "pass" ? "ok" : "rilievi aperti"}
                </span>
              )}
              {c.last_delivery.waivers > 0 && <span className="tag tag--warn">{c.last_delivery.waivers} deroghe</span>}
              <div className="work-card__summary">
                <Markdown text={c.last_delivery.summary.split("\n").slice(0, 6).join("\n")} />
              </div>
            </div>
          ) : (
            <div className="dim small">non ancora consegnato</div>
          )}
          <footer className="work-card__actions">
            {c.demo && (
              <a className="btn btn--primary btn--small" href={c.demo} target="_blank" rel="noreferrer">
                apri la demo ↗
              </a>
            )}
            <a className="btn btn--small" href={`#chat/${c.id}`}>
              apri la chat
            </a>
            <a className="btn btn--small" href={`#activity/${c.id}`}>
              attività
            </a>
          </footer>
        </article>
      ))}
    </div>
  );
}

export default function WorkView(props: {
  projects: Project[];
  reload: () => void;
  notify: Notify;
  ask: (text: string) => void;
  openRun: (id: string) => void;
}) {
  const sub = location.hash.split("/")[1];
  const [tab, setTab] = useState<"deliveries" | "projects" | "knowledge" | "schedules">(
    sub === "projects" || sub === "knowledge" || sub === "schedules" ? sub : "deliveries",
  );
  const [act, setAct] = useState<OvActivity | null>(null);
  const load = () => api.ovActivity().then(setAct).catch(() => {});
  useEffect(() => {
    load();
  }, []);
  useLive((b) => {
    if (b.some((e) => e.kind === "ov" && e.data.status !== "working")) load();
  });
  const go = (t: typeof tab) => {
    setTab(t);
    history.replaceState(null, "", `#work${t === "deliveries" ? "" : "/" + t}`);
  };
  const name = (pid: string) => props.projects.find((p) => p.id === pid)?.name || pid;
  return (
    <div className="work">
      <div className="tabs-mini work__tabs" role="tablist">
        {(
          [
            ["deliveries", "Consegne e demo"],
            ["projects", "Progetti"],
            ["knowledge", "Knowledge"],
            ["schedules", "Programmati"],
          ] as const
        ).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} className={`linklike ${tab === k ? "on" : ""}`} onClick={() => go(k)}>
            {l}
          </button>
        ))}
      </div>
      {tab === "deliveries" && (
        <Pane title={`Lavori della chat${act ? ` · ${act.conversations.length}` : ""}`} className="work__pane">
          {act ? <Deliveries convs={act.conversations} /> : <div className="dim">…</div>}
        </Pane>
      )}
      {tab === "projects" && (
        <ProjectsView
          projects={props.projects}
          reload={props.reload}
          notify={props.notify}
          onOnboard={(pid) => props.ask(`Studia il progetto ${name(pid)} (id ${pid}) e scrivi la sua knowledge: lancia l'onboarding.`)}
          onNewProject={() => props.ask("")}
          onStarted={props.openRun}
          onFeatureMore={(pid, inputs) => props.ask(`Sul progetto ${name(pid)} (id ${pid}): ${String(inputs.request || "")}`)}
          onRunPreset={(pipeline, pid, inputs) =>
            props.ask(
              pipeline === "issue"
                ? `Sul progetto ${name(pid)} (id ${pid}) verifica la issue #${String(inputs.issue)} e, se è reale, correggila e dimostralo.`
                : `Sul progetto ${name(pid)} (id ${pid}): ${pipeline} ${JSON.stringify(inputs)}`,
            )
          }
        />
      )}
      {tab === "knowledge" && <KnowledgeView projects={props.projects} notify={props.notify} />}
      {tab === "schedules" && <SchedulesView projects={props.projects} notify={props.notify} openRun={props.openRun} />}
    </div>
  );
}
