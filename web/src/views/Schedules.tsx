import { useEffect, useState } from "react";
import { ago, api, usd, type Pipeline, type Project, type Schedule } from "../api";
import { Empty, Pane } from "../components/ui";

type Notify = (msg: string, tone?: string) => void;
const DAYS = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"];

function when(ts: number | null): string {
  if (!ts) return "—";
  return new Date(ts * 1000).toLocaleString("it-IT", { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Runs on a schedule: nightly audits, reviews, the knowledge kept fresh. */
export default function SchedulesView(props: { projects: Project[]; notify: Notify; openRun: (id: string) => void }) {
  const [data, setData] = useState<{ schedules: Schedule[]; pipelines: string[] } | null>(null);
  const [pipes, setPipes] = useState<Pipeline[]>([]);
  const [form, setForm] = useState<{ project_id: string; pipeline: string; at: string; days: number[]; max_usd: number; batch: boolean; inputs: Record<string, unknown> }>({
    project_id: "",
    pipeline: "security-audit",
    at: "03:00",
    days: [],
    max_usd: 2,
    batch: true,
    inputs: {},
  });
  const load = () => api.schedules().then(setData).catch((e) => props.notify(String(e), "bad"));
  useEffect(() => {
    load();
    api.pipelines().then(setPipes).catch(() => undefined);
  }, []);
  if (!data) return <Empty>Carico…</Empty>;
  const pname = (id: string) => props.projects.find((p) => p.id === id)?.name || id;
  const pipe = pipes.find((p) => p.name === form.pipeline);
  const act = async (fn: () => Promise<unknown>, ok: string) => {
    try {
      await fn();
      props.notify(ok, "ok");
      await load();
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    }
  };
  return (
    <>
      <Pane title={`Run programmati · ${data.schedules.length}`} className="work__pane" focused>
        <p className="lead">
          Pipeline che leggono il codice senza modificarlo (audit di sicurezza, revisioni, knowledge aggiornata) lanciate da sole a
          un'ora e in giorni scelti. Non si fermano per l'avviso di budget (di notte nessuno risponde): li ferma il loro tetto, e il
          tetto giornaliero della factory resta. Con <b>batch</b> le chiamate semplici ai modelli Anthropic passano dall'API batch, a
          metà prezzo (risposte in minuti od ore). Un run saltato a factory spenta parte una volta al riavvio. Il risultato arriva
          come ogni run (Run, Telegram).
        </p>
        {!data.schedules.length && <Empty>Nessun run programmato.</Empty>}
        {!!data.schedules.length && (
          <table className="table small">
            <thead>
              <tr>
                <th>cosa</th>
                <th>progetto</th>
                <th>quando</th>
                <th className="num">budget</th>
                <th>prossimo</th>
                <th>ultimo</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {data.schedules.map((s) => (
                <tr key={s.id} className={s.enabled ? "" : "dim"}>
                  <td>
                    {s.label} <span className="dim">· {s.pipeline}</span>
                    {s.batch && <span className="tag">batch</span>}
                  </td>
                  <td>{pname(s.project_id)}</td>
                  <td>{s.when}</td>
                  <td className="num">{usd(s.max_usd)}</td>
                  <td>{s.enabled ? when(s.next) : "in pausa"}</td>
                  <td title={s.last?.error || s.last?.skipped || ""}>
                    {!s.last ? (
                      "—"
                    ) : s.last.run ? (
                      <button className="linklike" onClick={() => props.openRun(s.last!.run!)}>
                        {ago(s.last.at)}
                      </button>
                    ) : (
                      <span className="bad">{ago(s.last.at)} · {s.last.error ? "errore" : "saltato"}</span>
                    )}
                  </td>
                  <td className="row-actions">
                    <button className="linklike" onClick={() => act(() => api.scheduleRun(s.id), `${s.label}: avviato`)}>
                      avvia ora
                    </button>{" "}
                    <button className="linklike" onClick={() => act(() => api.scheduleUpdate(s.id, { enabled: !s.enabled }), s.enabled ? "in pausa" : "riattivato")}>
                      {s.enabled ? "pausa" : "riattiva"}
                    </button>{" "}
                    <button
                      className="linklike bad"
                      onClick={() => confirm(`Eliminare «${s.label}»?`) && act(() => api.scheduleDelete(s.id), "eliminato")}
                    >
                      elimina
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Pane>
      <Pane title="Nuovo run programmato" className="work__pane">
        <div className="form-grid small">
          <label>
            Progetto{" "}
            <select value={form.project_id} onChange={(e) => setForm({ ...form, project_id: e.target.value })}>
              <option value="">scegli…</option>
              {props.projects.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
          </label>
          <label>
            Pipeline{" "}
            <select value={form.pipeline} onChange={(e) => setForm({ ...form, pipeline: e.target.value, inputs: {} })}>
              {data.pipelines.map((n) => (
                <option key={n} value={n}>
                  {pipes.find((p) => p.name === n)?.title || n}
                </option>
              ))}
            </select>
          </label>
          {pipe?.inputs
            .filter((i) => i.type !== "bool" && i.type !== "connection" && i.type !== "connections" && i.type !== "projects")
            .map((i) => (
              <label key={i.name}>
                {i.label || i.name}
                {i.required ? " *" : ""}{" "}
                <input
                  value={String(form.inputs[i.name] ?? i.default ?? "")}
                  onChange={(e) => setForm({ ...form, inputs: { ...form.inputs, [i.name]: e.target.value } })}
                />
              </label>
            ))}
          <label>
            Ora <input type="time" value={form.at} onChange={(e) => setForm({ ...form, at: e.target.value })} />
          </label>
          <span>
            Giorni{" "}
            {DAYS.map((d, i) => (
              <label key={d} className="inline">
                <input
                  type="checkbox"
                  checked={form.days.includes(i)}
                  onChange={() => setForm({ ...form, days: form.days.includes(i) ? form.days.filter((x) => x !== i) : [...form.days, i] })}
                />
                {d}
              </label>
            ))}
            <span className="dim"> (nessuno = ogni giorno)</span>
          </span>
          <label>
            Budget per run ${" "}
            <input type="number" min={0.1} max={50} step={0.1} value={form.max_usd} onChange={(e) => setForm({ ...form, max_usd: Number(e.target.value) })} />
          </label>
          <label className="inline">
            <input type="checkbox" checked={form.batch} onChange={(e) => setForm({ ...form, batch: e.target.checked })} /> batch (metà prezzo, più lento)
          </label>
        </div>
        <div className="actions">
          <button
            className="btn btn--primary"
            disabled={!form.project_id}
            onClick={() => act(() => api.scheduleCreate({ ...form, label: pipe?.title || form.pipeline }), "run programmato creato")}
          >
            Programma
          </button>
        </div>
      </Pane>
    </>
  );
}
