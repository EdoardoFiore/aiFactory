import { Fragment, useEffect, useState } from "react";
import { ago, api, usd, type EvalRun, type EvalScenario, type ModelTemplates } from "../api";
import { Empty, Pane } from "../components/ui";
import { useInterval } from "../hooks";

type Notify = (msg: string, tone?: string) => void;

const OUTCOME: Record<string, string> = {
  delivered: "consegnato",
  timeout: "tempo scaduto",
  budget: "budget finito",
  stalled: "fermo senza consegna",
  stopped: "fermato",
  error: "errore",
  skipped: "saltato",
};

function delta(v: number | undefined, unit: (n: number) => string) {
  if (v === undefined || Math.abs(v) < 1e-9) return null;
  return (
    <span className={v > 0 ? "t-warn" : "t-ok"}>
      {" "}
      ({v > 0 ? "+" : "−"}
      {unit(Math.abs(v))})
    </span>
  );
}

export default function EvalsPane(props: { notify: Notify }) {
  const [data, setData] = useState<{ scenarios: EvalScenario[]; estimate_usd: number; runs: EvalRun[] } | null>(null);
  const [tpl, setTpl] = useState<ModelTemplates | null>(null);
  const [pick, setPick] = useState<Set<string>>(new Set());
  const [template, setTemplate] = useState("");
  const [open, setOpen] = useState<EvalRun | null>(null);
  const [busy, setBusy] = useState(false);
  const load = () => api.evals().then(setData).catch((e) => props.notify(String(e), "bad"));
  useEffect(() => {
    load();
    api.templates().then(setTpl).catch(() => undefined);
  }, []);
  const running = !!data?.runs.some((r) => r.status === "running");
  useInterval(() => {
    if (running) {
      load();
      if (open) api.evalRun(open.id).then(setOpen).catch(() => undefined);
    }
  }, 5000, [running, open?.id]);
  if (!data) return <Empty>Carico…</Empty>;
  const chosen = data.scenarios.filter((s) => !pick.size || pick.has(s.id));
  const cap = chosen.reduce((n, s) => n + s.budget, 0);
  const start = async (simulate: boolean) => {
    if (!simulate && !confirm(`Eval reale di ${chosen.length} scenari: spende fino a ${usd(cap)} (ogni scenario ha il suo budget; il tetto giornaliero resta). Procedere?`)) return;
    setBusy(true);
    try {
      const r = await api.evalStart([...pick], simulate, template);
      props.notify(`Eval avviata (${r.id})`, "ok");
      await load();
      setOpen(await api.evalRun(r.id));
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  const toggle = (id: string) => {
    const n = new Set(pick);
    if (n.has(id)) n.delete(id);
    else n.add(id);
    setPick(n);
  };
  return (
    <>
      <Pane title="Eval della factory" focused>
        <p className="lead">
          Richieste vere su piccole app di esempio (<code>evals/</code>): per ogni scenario la factory crea un progetto nuovo, lo affida
          al Sovrintendente in modalità delegata, risponde «decidi tu» alle domande, misura il risultato (consegna, prova di
          installazione, costo per ruolo e modello, tempo, giri del verificatore) e poi cancella tutto ciò che ha creato. Ogni giro si
          confronta con il precedente dello stesso scenario e dello stesso modello. In simulazione non costa nulla e controlla solo il
          meccanismo; il giro reale spende davvero.
        </p>
        <table className="table small">
          <thead>
            <tr>
              <th />
              <th>scenario</th>
              <th>destinazione</th>
              <th>successo se</th>
              <th className="num">budget</th>
              <th className="num">tempo max</th>
            </tr>
          </thead>
          <tbody>
            {data.scenarios.map((s) => (
              <tr key={s.id} title={s.request}>
                <td>
                  <input type="checkbox" checked={pick.has(s.id)} onChange={() => toggle(s.id)} aria-label={`scegli ${s.id}`} />
                </td>
                <td>
                  {s.id} <span className="dim">· {s.app}</span>
                </td>
                <td className="dim">{s.target || "—"}</td>
                <td className="dim">{s.expect.map((e) => (e === "trial" ? "installazione riuscita" : "consegnato")).join(" + ")}</td>
                <td className="num">{usd(s.budget)}</td>
                <td className="num">{s.minutes} min</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="actions">
          <label className="small">
            Modelli{" "}
            <select value={template} onChange={(e) => setTemplate(e.target.value)}>
              <option value="">quelli attivi{tpl ? ` (${tpl.templates.find((t) => t.id === tpl.active)?.label || tpl.active})` : ""}</option>
              {tpl?.templates.map((t) => (
                <option key={t.id} value={t.id}>
                  {t.label}
                </option>
              ))}
            </select>
          </label>
          <button className="btn" disabled={busy || running} onClick={() => start(true)}>
            Simula {pick.size ? `${pick.size} scenari` : "tutti"}
          </button>
          <button className="btn btn--bad" disabled={busy || running} onClick={() => start(false)}>
            Esegui reale (fino a {usd(cap)})
          </button>
          {running && <span className="t-warn small">un'eval è in corso (la vedi anche tra le attività in background)</span>}
        </div>
      </Pane>
      <Pane title="Giri">
        {!data.runs.length && <Empty>Nessun giro ancora.</Empty>}
        {!!data.runs.length && (
          <table className="table small">
            <thead>
              <tr>
                <th>quando</th>
                <th>tipo</th>
                <th>modelli</th>
                <th>stato</th>
                <th className="num">riusciti</th>
                <th className="num">costo</th>
                <th className="num">tempo</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.runs.map((r) => (
                <tr key={r.id} className={open?.id === r.id ? "row--sel" : ""}>
                  <td>{ago(r.started)}</td>
                  <td className={r.simulate ? "dim" : ""}>{r.simulate ? "simulata" : "reale"}</td>
                  <td className="dim">{r.template}</td>
                  <td className={r.status === "done" ? "" : r.status === "running" ? "t-warn" : "bad"}>{r.status}</td>
                  <td className="num">
                    {r.totals.ok ?? 0}/{r.totals.scenarios ?? 0}
                  </td>
                  <td className="num">{usd(r.totals.cost)}</td>
                  <td className="num">{r.totals.minutes ?? 0} min</td>
                  <td>
                    <button className="linklike" onClick={() => api.evalRun(r.id).then(setOpen)}>
                      dettagli
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Pane>
      {open && (
        <Pane title={`Giro ${open.id} · ${open.simulate ? "simulato" : "reale"} · ${open.template}`}>
          <table className="table small">
            <thead>
              <tr>
                <th>scenario</th>
                <th>esito</th>
                <th className="num">costo (vs prima)</th>
                <th className="num">sovrintendente / goldfish</th>
                <th className="num">tempo</th>
                <th className="num">turni</th>
                <th className="num">verifiche</th>
                <th className="num">installazioni</th>
              </tr>
            </thead>
            <tbody>
              {open.scenarios.map((s) => (
                <Fragment key={s.id}>
                  <tr title={s.error || ""}>
                    <td>{s.id}</td>
                    <td className={s.ok ? "t-ok" : "bad"}>
                      {s.ok ? "✓ " : "✗ "}
                      {OUTCOME[s.outcome || ""] || s.outcome}
                      {s.delta?.ok_before !== undefined && s.delta.ok_before !== s.ok && <span className="dim"> (prima {s.delta.ok_before ? "✓" : "✗"})</span>}
                    </td>
                    <td className="num">
                      {usd(s.cost)}
                      {delta(s.delta?.cost, (n) => usd(n))}
                    </td>
                    <td className="num dim">
                      {usd(s.cost_overseer)} / {usd(s.cost_tasks)}
                    </td>
                    <td className="num">
                      {s.minutes} min{delta(s.delta?.minutes, (n) => `${n.toFixed(0)} min`)}
                    </td>
                    <td className="num">{s.turns ?? "—"}</td>
                    <td className="num">
                      {s.verify_rounds ?? "—"}
                      {delta(s.delta?.verify_rounds, (n) => String(n))}
                    </td>
                    <td className="num" title={s.expect_skipped?.includes("trial") ? "in simulazione non si scrive codice: nessuna prova d'installazione" : ""}>
                      {s.trials ? `${s.trials_ok}/${s.trials}` : s.expect_skipped?.includes("trial") ? "n/a" : "—"}
                    </td>
                  </tr>
                  {!!s.by_role && Object.keys(s.by_role).length > 0 && (
                    <tr>
                      <td />
                      <td colSpan={7} className="dim">
                        {Object.entries(s.by_role)
                          .sort((a, b) => b[1].cost - a[1].cost)
                          .map(([k, v]) => `${k} ${usd(v.cost)}`)
                          .join(" · ")}
                        {s.tasks && Object.keys(s.tasks).length > 0 && <> · compiti: {Object.entries(s.tasks).map(([k, n]) => `${k}×${n}`).join(", ")}</>}
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
          {!open.scenarios.length && <Empty>Il primo scenario è in corso…</Empty>}
        </Pane>
      )}
    </>
  );
}
