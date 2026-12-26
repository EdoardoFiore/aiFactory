import { useEffect, useState } from "react";
import { api, usd, type Plan, type PlanStep, type Project } from "../api";
import { Bar, Empty, Pane, Status } from "../components/ui";
import { useLive } from "../hooks";

const PLAN_ST: Record<string, string> = {
  active: "running",
  waiting_user: "waiting",
  paused: "waiting",
  done: "done",
  stopped: "cancelled",
  cancelled: "cancelled",
  failed: "failed",
};
const PLAN_LABEL: Record<string, string> = {
  active: "in corso",
  waiting_user: "aspetta te",
  paused: "in pausa",
  done: "concluso",
  stopped: "fermato",
  cancelled: "annullato",
  failed: "non riuscito",
};
const STEP_ST: Record<string, string> = { proposed: "waiting", rejected: "cancelled" };
const STEP_LABEL: Record<string, string> = {
  pending: "in attesa",
  running: "in corso",
  waiting: "aspetta una decisione",
  done: "fatto",
  failed: "non riuscito",
  skipped: "saltato",
  cancelled: "annullato",
  proposed: "proposto: serve il tuo ok",
  rejected: "rifiutato",
};

function when(ts: number): string {
  return new Date(ts * 1000).toLocaleString("it-IT", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
}

export default function PlansView(props: { projects: Project[]; onOpenRun: (id: string) => void; notify: (m: string, k?: "ok" | "bad") => void }) {
  const [plans, setPlans] = useState<Plan[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const load = () => api.plans().then(setPlans).catch(() => undefined);
  const loadOne = (id: string | null) => (id ? api.plan(id).then(setPlan).catch(() => setPlan(null)) : setPlan(null));
  useEffect(() => {
    load();
  }, []);
  useEffect(() => {
    loadOne(sel);
  }, [sel]);
  useEffect(() => {
    if (!sel && plans.length) setSel(plans[0].id);
  }, [plans, sel]);
  useLive((batch) => {
    if (batch.some((e) => e.kind === "plan" || (e.kind === "run" && e.data.status))) {
      load();
      loadOne(sel);
    }
  });
  const act = (p: Promise<Plan>, ok: string) =>
    p.then((x) => {
      setPlan({ ...x, supervised: plan?.supervised ?? false });
      load();
      props.notify(ok, "ok");
    }).catch((e) => props.notify(String(e.message || e), "bad"));

  return (
    <div className="grid-two grid-two--wide">
      <Pane title="Piani di lavoro">
        {!plans.length && (
          <Empty>
            Nessun piano. Chiedi all'assistente un obiettivo che richiede più run (es. «fai l'onboarding, poi aggiungi la
            funzione e aggiorna la documentazione»): ti propone un piano da approvare una volta sola.
          </Empty>
        )}
        <ul className="plans">
          {plans.map((p) => {
            const ok = p.steps.filter((s) => s.status === "done").length;
            return (
              <li key={p.id}>
                <button className={`plans__row linklike ${sel === p.id ? "plans__row--on" : ""}`} onClick={() => setSel(p.id)}>
                  <Status s={PLAN_ST[p.status] || "pending"} /> <b>{p.title}</b>
                  {p.simulate && <span className="tag tag--mock">mock</span>}
                  <div className="small dim">
                    {PLAN_LABEL[p.status] || p.status} · {ok}/{p.steps.length} passi · {usd(p.spent)} di {usd(p.max_usd)} · {when(p.created_at)}
                    {p.question && <span className="warn"> · ❔ domanda per te</span>}
                    {p.steps.some((s) => s.status === "proposed") && <span className="warn"> · passi da approvare</span>}
                  </div>
                </button>
              </li>
            );
          })}
        </ul>
      </Pane>
      <Pane title={plan ? plan.title : "Dettaglio"}>
        {plan ? <PlanDetail plan={plan} {...props} act={act} /> : <Empty>Scegli un piano.</Empty>}
      </Pane>
    </div>
  );
}

function PlanDetail(props: {
  plan: Plan;
  projects: Project[];
  onOpenRun: (id: string) => void;
  act: (p: Promise<Plan>, ok: string) => void;
}) {
  const { plan: p, act } = props;
  const [answer, setAnswer] = useState("");
  const live = ["active", "waiting_user", "paused"].includes(p.status);
  const runs = p.steps.filter((s) => s.run_id).length;
  const proj = (id: string | null) => props.projects.find((x) => x.id === id)?.name || "—";
  const hoursLeft = Math.max(0, (p.deadline - Date.now() / 1000) / 3600);
  return (
    <div className="plan">
      {p.goal && <p className="plan__goal">{p.goal}</p>}
      <div className="small">
        <Status s={PLAN_ST[p.status] || "pending"} label={false} /> {PLAN_LABEL[p.status] || p.status} · origine {p.origin}
        {live && !p.supervised && <span className="warn"> · supervisore fermo: premi Riprendi</span>}
      </div>
      <div className="plan__caps small">
        <span>
          spesa {usd(p.spent)} / {usd(p.max_usd)} <Bar value={p.spent} max={p.max_usd} width={10} />
        </span>
        <span>
          run {runs} / {p.max_runs}
        </span>
        <span>
          passi aggiunti {p.added} / {p.max_added}
        </span>
        <span title="decisioni intermedie dentro i run (es. approvare il piano di un run); le revisioni finali le chiedono sempre a te">
          {p.approval_policy === "internal" ? "decisioni intermedie: il piano" : "decisioni: tu"}
        </span>
        {live && <span>scade tra {hoursLeft.toFixed(1)} h</span>}
      </div>
      {live && (
        <div className="form-row">
          {p.status === "paused" || !p.supervised ? (
            <button className="btn btn--small" onClick={() => act(api.planControl(p.id, "resume"), "Piano ripreso")}>
              ▶ Riprendi
            </button>
          ) : (
            <button className="btn btn--small" onClick={() => act(api.planControl(p.id, "pause"), "Piano in pausa")}>
              ⏸ Pausa
            </button>
          )}
          <button
            className="btn btn--small btn--bad"
            onClick={() => {
              if (window.confirm("Fermare il piano? I suoi run in corso vengono fermati; i branch già fatti restano."))
                act(api.planControl(p.id, "stop"), "Piano fermato");
            }}
          >
            ⏹ Ferma
          </button>
        </div>
      )}
      {p.question && (
        <div className="plan__q">
          <div>
            ❔ <b>{p.question.text}</b>
          </div>
          <div className="form-row">
            {p.question.options.map((o) => (
              <button key={o} className="btn btn--small" onClick={() => act(api.planAnswer(p.id, o), "Risposta inviata")}>
                {o}
              </button>
            ))}
          </div>
          <div className="form-row">
            <input value={answer} placeholder="Oppure scrivi la tua risposta" onChange={(e) => setAnswer(e.target.value)} />
            <button
              className="btn btn--small btn--primary"
              disabled={!answer.trim()}
              onClick={() => {
                act(api.planAnswer(p.id, answer), "Risposta inviata");
                setAnswer("");
              }}
            >
              Invia
            </button>
          </div>
        </div>
      )}
      <table className="table plan__steps">
        <thead>
          <tr>
            <th></th>
            <th>passo</th>
            <th>pipeline</th>
            <th>progetto</th>
            <th>dopo</th>
            <th>run</th>
            <th>costo</th>
          </tr>
        </thead>
        <tbody>
          {p.steps.map((s: PlanStep) => (
            <tr key={s.id}>
              <td>
                <Status s={STEP_ST[s.status] || s.status} />
              </td>
              <td>
                {s.title}
                {s.added_by === "supervisor" && <span className="tag">aggiunto</span>}
                <div className="small dim">
                  {STEP_LABEL[s.status] || s.status}
                  {s.note ? ` · ${s.note}` : ""}
                  {s.why ? ` · ${s.why}` : ""}
                </div>
                {live && ["done", "failed", "skipped", "cancelled"].includes(s.status) && (
                  <div className="form-row">
                    <button
                      className="btn btn--small"
                      title="Un nuovo run dello stesso passo (es. dopo aver sistemato la sandbox); i passi dopo aspettano il nuovo run"
                      onClick={() => {
                        if (window.confirm(`Rifare «${s.title}» con un nuovo run? I passi che ne dipendono ripartono dopo.`))
                          act(api.planRetry(p.id, s.id), "Passo da rifare");
                      }}
                    >
                      ↻ Riprova
                    </button>
                  </div>
                )}
                {s.status === "proposed" && (
                  <div className="form-row">
                    <button className="btn btn--small btn--ok" onClick={() => act(api.planStep(p.id, s.id, true), "Passo approvato")}>
                      ✓ Approva
                    </button>
                    <button className="btn btn--small" onClick={() => act(api.planStep(p.id, s.id, false), "Passo rifiutato")}>
                      ✕ Rifiuta
                    </button>
                  </div>
                )}
              </td>
              <td>{s.pipeline}</td>
              <td>{proj(s.project_id)}</td>
              <td className="dim">{s.depends_on.join(", ") || "—"}</td>
              <td>
                {s.run_id ? (
                  <button className="linklike" onClick={() => props.onOpenRun(s.run_id!)}>
                    {s.run_id.slice(-4)}
                  </button>
                ) : (
                  "—"
                )}
              </td>
              <td>{s.run_id ? usd(s.cost) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="small dim">PR, push e unioni non fanno parte del piano: si decidono per ogni run (Dopo il run).</div>
      <h4>Diario</h4>
      <ul className="plan__log small">
        {[...p.log].reverse().map((l, i) => (
          <li key={i}>
            <span className="dim">{when(l.at)}</span> {l.text}
            {l.run_id && (
              <>
                {" "}
                <button className="linklike" onClick={() => props.onOpenRun(l.run_id!)}>
                  run {l.run_id.slice(-4)}
                </button>
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
