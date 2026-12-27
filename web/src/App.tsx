import { useCallback, useEffect, useRef, useState } from "react";
import { api, usd, type Decision, type FactoryState, type Project, type Run } from "./api";
import { Bar, Kbd } from "./components/ui";
import { ProviderIcon, setLocalServers } from "./components/Provider";
import { GettingStarted, Tour, checklist } from "./components/Tour";
import { tourSteps } from "./tourSteps";
import { useInterval, useKeys, useLive } from "./hooks";
import { KnowledgeView, ProjectsView } from "./views/Config";
import MonitorView from "./views/Monitor";
import NewRunView, { type RunPreset } from "./views/NewRun";
import RunsView from "./views/Runs";
import SettingsView from "./views/Settings";
import AssistantView from "./views/Assistant";
import PlansView from "./views/Plans";
import OverseerView from "./views/Overseer";
import ActivityView from "./views/Activity";
import { Crash } from "./components/Crash";

// The work flow first (talk to the overseer, see projects and what was done); the pipeline tools of the
// previous flow stay reachable under «avanzate».
const VIEWS = [
  { key: "0", id: "chat", label: "Sovrintendente", adv: false },
  { key: "1", id: "projects", label: "Progetti", adv: false },
  { key: "2", id: "activity", label: "Attività", adv: false },
  { key: "3", id: "settings", label: "Impostazioni", adv: false },
  { key: "4", id: "runs", label: "Run", adv: true },
  { key: "5", id: "new", label: "Avvia pipeline", adv: true },
  { key: "6", id: "plans", label: "Piani", adv: true },
  { key: "7", id: "monitor", label: "Monitor", adv: true },
  { key: "8", id: "knowledge", label: "Knowledge", adv: true },
  { key: "9", id: "assistant", label: "Assistente setup", adv: true },
] as const;
type ViewId = (typeof VIEWS)[number]["id"];

const HINTS: Record<ViewId, [string, string][]> = {
  chat: [["Enter", "invia"], ["Maiusc+Enter", "a capo"]],
  activity: [],
  runs: [["j k", "muovi"], ["Tab", "pannello"], ["Enter", "apri"], ["a", "approva"], ["r", "rifiuta"], ["x", "ferma"], ["f", "filtra eventi"], ["n", "nuovo"]],
  monitor: [["c s k", "chiamate / costo / token"], ["[ ]", "finestra"], ["t", "tabella"]],
  new: [["j k", "pipeline"], ["Enter", "avvia"]],
  projects: [],
  knowledge: [],
  settings: [["j k", "sezione"]],
  assistant: [["Enter", "invia"], ["Maiusc+Enter", "a capo"]],
  plans: [],
};

/** Calls per minute over the last 30 minutes: a glance at whether the factory is busy. */
function Spark({ data, onClick }: { data: number[]; onClick: () => void }) {
  const w = 64;
  const h = 14;
  const max = Math.max(1, ...data);
  const pts = data.map((v, i) => `${(i / Math.max(1, data.length - 1)) * w},${h - 1 - (v / max) * (h - 2)}`).join(" ");
  const last = data[data.length - 1] || 0;
  const total = data.reduce((a, b) => a + b, 0);
  return (
    <button className="topbar__item spark" onClick={onClick} title={`Chiamate LLM al minuto, ultimi 30 minuti: ${total} in tutto`}>
      <svg width={w} height={h} aria-hidden="true">
        <polyline points={pts} fill="none" className="spark__line" />
        <circle cx={w} cy={h - 1 - (last / max) * (h - 2)} r="2" className="spark__dot" />
      </svg>
      <span>{last}/min</span>
    </button>
  );
}

function parseHash(): { view: ViewId; run: string | null; conv: string | null } {
  // old links: the pipeline list is now part of «Avvia», skills a section of the settings
  if (location.hash === "#pipelines") history.replaceState(null, "", "#new");
  if (location.hash === "#skills") history.replaceState(null, "", "#settings/skills");
  const [v, rest] = location.hash.slice(1).split("/");
  const view = (VIEWS.some((x) => x.id === v) ? v : "chat") as ViewId;
  return { view, run: view === "runs" && rest ? rest : null, conv: view === "chat" && rest ? rest : null };
}

/** Everything waiting for the user (runs, plans, assistant): one list, each entry opens where it is answered. */
function DecisionsMenu(props: { count: number; go: (hash: string) => void }) {
  const [open, setOpen] = useState(false);
  const [items, setItems] = useState<Decision[] | null>(null);
  useEffect(() => {
    if (open) api.decisions().then((r) => setItems(r.items)).catch(() => setItems([]));
  }, [open, props.count]);
  const SRC: Record<string, string> = { run: "run", plan: "piano", assistant: "assistente" };
  return (
    <span className="decmenu">
      <button className="topbar__item topbar__alert" onClick={() => setOpen(!open)} aria-expanded={open}>
        {props.count} in attesa di decisione
      </button>
      {open && (
        <div className="decmenu__list" role="menu">
          {items === null && <div className="dim small">…</div>}
          {items?.length === 0 && <div className="dim small">niente in attesa</div>}
          {items?.map((d) => (
            <button
              key={d.id}
              role="menuitem"
              className="decmenu__item"
              onClick={() => {
                setOpen(false);
                props.go(d.where);
              }}
            >
              <span className="tag">{SRC[d.source] || d.source}</span> {d.title}
              <span className="dim small"> {d.text.split("\n")[0].slice(0, 90)}</span>
            </button>
          ))}
        </div>
      )}
    </span>
  );
}

export default function App() {
  const initial = parseHash();
  const [view, setView] = useState<ViewId>(initial.view);
  const [state, setState] = useState<FactoryState | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [selected, setSelected] = useState<string | null>(initial.run);
  const [help, setHelp] = useState(false);
  const [toast, setToast] = useState<{ msg: string; tone: string } | null>(null);
  const [offline, setOffline] = useState(false);
  const [tour, setTour] = useState(false);
  const [preset, setPreset] = useState<RunPreset | null>(null);
  const [convs, setConvs] = useState(0); // overseer conversations, for the first steps
  useEffect(() => {
    api.ovList().then((l) => setConvs(l.length)).catch(() => {});
  }, [view]);

  const notify = useCallback((msg: string, tone = "") => {
    setToast({ msg, tone });
    window.setTimeout(() => setToast((t) => (t?.msg === msg ? null : t)), 4500);
  }, []);

  const refreshRuns = useCallback(() => {
    api
      .runs()
      .then((r) => {
        setRuns(r);
        setOffline(false);
        setSelected((s) => s ?? r[0]?.id ?? null);
      })
      .catch(() => setOffline(true));
  }, []);
  const refreshProjects = useCallback(() => {
    api.projects().then(setProjects).catch(() => {});
  }, []);

  const refreshState = useCallback(() => {
    api
      .state()
      .then((st) => {
        setLocalServers(st.local_models);
        setState(st);
      })
      .catch(() => setOffline(true));
  }, []);
  useInterval(refreshState, 5000);
  useInterval(refreshRuns, 15000);
  // the panel is in use (visible, touched in the last 2 minutes): Telegram stays silent meanwhile
  const touched = useRef(Date.now());
  useEffect(() => {
    const mark = () => (touched.current = Date.now());
    const evs = ["pointerdown", "keydown", "mousemove", "wheel"];
    evs.forEach((n) => window.addEventListener(n, mark, { passive: true }));
    return () => evs.forEach((n) => window.removeEventListener(n, mark));
  }, []);
  useInterval(() => {
    if (document.visibilityState === "visible" && Date.now() - touched.current < 120_000) api.presence().catch(() => undefined);
  }, 30_000);
  useEffect(refreshProjects, []);
  useEffect(() => {
    // keep sub-paths (#runs/<id>, #settings/<section>) that belong to the current view
    if (location.hash.slice(1).split("/")[0] !== view) history.replaceState(null, "", `#${view}`);
  }, [view]);
  useEffect(() => {
    const onHash = () => {
      const h = parseHash();
      setView(h.view);
      if (h.run) setSelected(h.run);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  const openRun = (id: string) => {
    setSelected(id);
    setView("runs");
  };
  const go = (hash: string) => {
    setHelp(false);
    if (location.hash === hash) window.dispatchEvent(new HashChangeEvent("hashchange"));
    else location.hash = hash;
  };

  // first visit: start the tour once the API answered
  useEffect(() => {
    if (state && !localStorage.getItem("factoryTour")) setTour(true);
  }, [state === null]);
  const closeTour = () => {
    localStorage.setItem("factoryTour", "done");
    setTour(false);
  };

  const startDemo = async () => {
    try {
      const p = await api.createDemo();
      refreshProjects();
      setPreset({ pipeline: "onboarding", projectId: p.id, simulate: true });
      setHelp(false);
      setView("new");
      notify("Progetto demo pronto: premi «Avvia run» per l'onboarding simulato", "ok");
    } catch (e) {
      notify(String(e), "bad");
    }
  };
  const steps = checklist(state, projects, convs, { hash: go, demo: startDemo });
  const required = steps.filter((s) => !s.optional);
  const doneCount = required.filter((s) => s.done).length;

  // global stream: refresh the run list when any run changes status
  useLive((batch) => {
    if (batch.some((e) => e.kind === "run" || e.kind === "approval" || e.kind === "questions")) refreshRuns();
    if (batch.some((e) => e.kind === "project")) refreshProjects(); // a new-project run registered one
    if (batch.some((e) => e.kind === "job" && e.data.status !== "running")) {
      refreshState();
      refreshProjects(); // a clone registers a project
      const done = batch.filter((e) => e.kind === "job" && e.data.status !== "running");
      for (const e of done)
        notify(`${e.data.title}: ${e.data.status === "done" ? "completata" : e.data.status === "failed" ? "non riuscita" : e.data.status}`, e.data.status === "done" ? "ok" : "bad");
    } else if (batch.some((e) => e.kind === "job")) refreshState();
  });

  useKeys(
    (e) => {
      const v = VIEWS.find((x) => x.key === e.key);
      if (v) {
        setView(v.id);
        return;
      }
      if (e.key === "?") setHelp((h) => !h);
      else if (e.key === "Escape") setHelp(false);
      else if (e.key === "n" && view === "runs") setView("new");
    },
    [view],
  );

  const waiting = runs.filter((r) => r.status === "waiting").length;
  const active = state?.active_runs.length || 0;

  return (
    <div className="app">
      <header className="topbar">
        <span className="brand">
          <img className="brand__logo" src="/logo.png" alt="" width="18" height="18" />
          aiFactory
        </span>
        <span className="topbar__item">
          oggi {usd(state?.spend_today)}
          {state?.daily_usd ? <span className="dim"> / {usd(state.daily_usd)}</span> : null}{" "}
          <Bar value={state?.spend_today || 0} max={state?.daily_usd || 1} width={8} />
        </span>
        <span className="topbar__item">
          mese {usd(state?.spend_month)}
          {state?.monthly_usd ? <span className="dim"> / {usd(state.monthly_usd)}</span> : null}
        </span>
        <span className="topbar__item">{active} attivi</span>
        {state && <Spark data={state.spark || []} onClick={() => setView("monitor")} />}
        {(state?.active_jobs || 0) > 0 && (
          <button className="topbar__item linklike topbar__jobs" onClick={() => setView("monitor")} title="Clonazioni, preparazione sandbox… (Monitor → Attività del portale)">
            ◐ {state!.active_jobs} attività in corso
          </button>
        )}
        {((state?.decisions ?? waiting) || 0) > 0 && <DecisionsMenu count={state?.decisions ?? waiting} go={go} />}
        <span className="topbar__spacer" />
        {state?.messaging?.telegram && (
          <span className="topbar__item tag" title="Bot Telegram in ascolto">
            <ProviderIcon provider="telegram" size={12} /> attivo
          </span>
        )}
        {state?.mock && <span className="topbar__item tag tag--mock" title={state.mock_forced ? "forzato da FACTORY_MOCK" : "modificabile in Impostazioni → Generale"}>mock</span>}
        {state?.model_profile && state.model_profile !== "prod" && (
          <span className="topbar__item tag" title="template modelli attivo: si cambia in Impostazioni → Modelli">
            modelli: {state.model_profile_label || state.model_profile}
          </span>
        )}
        {state && !state.docker && <span className="topbar__item tag tag--warn">no docker</span>}
        {state && !state.node && <span className="topbar__item tag tag--warn">no node</span>}
        {offline && <span className="topbar__item tag tag--bad">API offline</span>}
        {state && doneCount < required.length && (
          <button className="topbar__item linklike start__nudge" onClick={() => setHelp(true)} title="Apri la lista dei primi passi">
            primi passi {doneCount}/{required.length}
          </button>
        )}
        <button className="topbar__item linklike asst__top" onClick={() => setView("chat")} title="Sovrintendente (0)">
          ✦ sovrintendente
        </button>
        <button className="topbar__item linklike" onClick={() => setHelp(true)}>
          <Kbd>?</Kbd> aiuto
        </button>
      </header>

      <nav className="tabs" aria-label="Sezioni">
        {VIEWS.map((v, i) => [
          v.adv && !VIEWS[i - 1]?.adv ? (
            <span key="sep" className="tabs__sep" aria-hidden="true">
              avanzate ·
            </span>
          ) : null,
          <button
            key={v.id}
            className={`tab ${view === v.id ? "tab--on" : ""} ${v.adv ? "tab--adv" : ""}`}
            onClick={() => setView(v.id)}
            aria-current={view === v.id ? "page" : undefined}
          >
            <span className="tab__key">{v.key}</span>
            {v.label}
          </button>,
        ])}
      </nav>

      <main className="main">
        <Crash key={view} label={view}>
        {view === "activity" && <ActivityView openConv={(id) => (location.hash = `#chat/${id}`)} openRuns={() => setView("runs")} />}
        {view === "chat" && (
          <OverseerView
            notify={notify}
            initial={initial.view === "chat" ? initial.conv : null}
            onOpen={(id) => history.replaceState(null, "", id ? `#chat/${id}` : "#chat")}
          />
        )}
        {view === "runs" && (
          <RunsView
            runs={runs}
            projects={projects}
            selected={selected}
            onSelect={setSelected}
            onNew={() => setView("new")}
            onEdit={(pr) => {
              setPreset(pr);
              setView("new");
            }}
            refreshRuns={refreshRuns}
            notify={notify}
            empty={<GettingStarted items={steps} onTour={() => setTour(true)} />}
          />
        )}
        {view === "new" && (
          <NewRunView
            projects={projects}
            state={state}
            notify={notify}
            preset={preset}
            onStarted={(id) => {
              setPreset(null);
              refreshRuns();
              setSelected(id);
              setView("runs");
            }}
          />
        )}
        {view === "projects" && (
          <ProjectsView
            projects={projects}
            reload={refreshProjects}
            notify={notify}
            onOnboard={(pid) => {
              setPreset({ pipeline: "onboarding", projectId: pid });
              setView("new");
            }}
            onNewProject={() => {
              setPreset({ pipeline: "new-project" });
              setView("new");
            }}
            onStarted={(id) => {
              refreshRuns();
              setSelected(id);
              setView("runs");
            }}
            onFeatureMore={(pid, inputs) => {
              setPreset({ pipeline: "feature", projectId: pid, inputs });
              setView("new");
            }}
            onRunPreset={(pipeline, pid, inputs) => {
              setPreset({ pipeline, projectId: pid, inputs });
              setView("new");
            }}
          />
        )}
        {view === "knowledge" && <KnowledgeView projects={projects} notify={notify} />}
        {view === "monitor" && <MonitorView onOpenRun={openRun} />}
        {view === "plans" && <PlansView projects={projects} onOpenRun={openRun} notify={notify} />}
        {view === "settings" && (
          <SettingsView
            state={state}
            notify={notify}
            refreshState={refreshState}
            onExplore={(cid) => {
              setPreset({ pipeline: "integration-explore", projectId: projects[0]?.id, inputs: { connection: cid } });
              setView("new");
            }}
          />
        )}
        {view === "assistant" && (
          <AssistantView projects={projects} notify={notify} openRun={openRun} refreshProjects={refreshProjects} />
        )}
        </Crash>
      </main>

      <footer className="statusbar">
        {HINTS[view].map(([k, l]) => (
          <span key={k} className="hint">
            <Kbd>{k}</Kbd> {l}
          </span>
        ))}
        <span className="hint">
          <Kbd>0-9</Kbd> sezioni
        </span>
        <span className="topbar__spacer" />
        {toast && <span className={`toast t-${toast.tone}`}>{toast.msg}</span>}
      </footer>

      {tour && <Tour steps={tourSteps()} onNavigate={go} onClose={closeTour} />}

      {help && (
        <div className="overlay" role="dialog" aria-modal="true" aria-label="Aiuto" onClick={() => setHelp(false)}>
          <div className="pane pane--focus help" onClick={(e) => e.stopPropagation()}>
            <header className="pane__title">
              <span>Aiuto</span>
            </header>
            <div className="pane__body">
              <GettingStarted
                items={steps}
                compact
                onTour={() => {
                  setHelp(false);
                  setTour(true);
                }}
              />
              <div className="section-title">Tasti</div>
              <table className="table">
                <tbody>
                  {[
                    ["1 … 8", "cambia sezione"],
                    ["c s k · [ ]", "monitor: misura e finestra del grafico"],
                    ["Tab / Shift+Tab", "pannello successivo / precedente"],
                    ["j k ↑ ↓", "muovi la selezione"],
                    ["Enter", "apri (run → step → output)"],
                    ["g / G", "primo / ultimo step"],
                    ["a / r", "approva / rifiuta la decisione in attesa"],
                    ["x", "ferma il run selezionato"],
                    ["f", "eventi: tutti o solo dello step selezionato"],
                    ["n", "nuovo run"],
                    ["?", "questo aiuto · Esc chiude"],
                  ].map(([k, d]) => (
                    <tr key={k}>
                      <td>
                        <Kbd>{k}</Kbd>
                      </td>
                      <td>{d}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="dim small">I tasti non agiscono mentre scrivi in un campo.</p>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
