import { useEffect, useState } from "react";
import { ago, api, usd, type OvActivity, type OvTurn, type Project } from "../api";
import { Empty, Pane } from "../components/ui";
import { useLive } from "../hooks";

const AGENT: Record<string, string> = {
  goldfish: "revisore senza contesto",
  worker: "costruttore",
  explorer: "esploratore",
  Explore: "esploratore",
  Plan: "pianificatore",
  "general-purpose": "agente generico",
};

export function agentLabel(t: string): string {
  return AGENT[t] || t.replace(/^egm:/, "egm · ");
}

export function shortModel(m: string): string {
  return m.replace(/^anthropic\//, "").replace(/^claude-/, "").replace(/-(\d+)-(\d+)$/, " $1.$2");
}

export function minutes(t: OvTurn): string {
  const s = Math.max(0, Math.round((t.ended || 0) - (t.started || 0)));
  return s < 90 ? `${s}s` : `${Math.round(s / 60)} min`;
}

/** One turn: what was asked, how long, how much, which agents and models, what ended in git. */
export function TurnCard({ t, compact = false }: { t: OvTurn; compact?: boolean }) {
  const [open, setOpen] = useState(!compact);
  const tools = Object.entries(t.tools || {}).sort((a, b) => b[1] - a[1]);
  const nTools = tools.reduce((a, [, n]) => a + n, 0) + (t.agents || []).reduce((a, x) => a + (x.tools || 0), 0);
  const models = Object.entries(t.models || {});
  return (
    <div className={`ov-turn ${compact ? "ov-turn--compact" : ""}`}>
      <button className="ov-turn__head linklike" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span>{open ? "▾" : "▸"} turno {t.n}</span>
        <span>{minutes(t)}</span>
        <span>{usd(t.cost)}</span>
        <span>{(t.agents || []).length} agenti</span>
        <span>{nTools} azioni</span>
        {!!t.commits?.length && <span>{t.commits.length} commit</span>}
        {t.status !== "idle" && <span className="bad">{t.status}</span>}
        {compact && <span className="ov-turn__snip">{t.auto ? "sollecito automatico" : t.request.split("\n").find((l) => l.trim() && !/^Risposte alle domande/.test(l))?.slice(0, 90)}</span>}
      </button>
      {open && (
        <div className="ov-turn__body">
          {<div className="ov-turn__req">{t.auto ? "(sollecito automatico della factory)" : t.request}</div>}
          {!!models.length && (
            <div className="small">
              <span className="dim">modelli </span>
              {models.map(([m, u]) => (
                <span key={m} className="ov-chip">
                  {shortModel(m)} {usd(u.cost)} · {Math.round(u.tokens_in / 1000)}k→{Math.round(u.tokens_out / 1000)}k tok
                </span>
              ))}
              {!!(t.cache_read || t.cache_write) && (
                <span
                  className="ov-chip dim"
                  title="Cache del contesto: letta costa un decimo, scritta 1,25× (5 minuti) o 2× (1 ora). Molta scrittura = il contesto è stato riscritto dopo un'attesa."
                >
                  cache letta {Math.round((t.cache_read || 0) / 1000)}k · scritta {Math.round((t.cache_write || 0) / 1000)}k
                  {t.cache_write_1h ? ` (1 h ${Math.round(t.cache_write_1h / 1000)}k)` : ""}
                </span>
              )}
            </div>
          )}
          {!!t.skills?.length && (
            <div className="small">
              <span className="dim">skill </span>
              {t.skills.map((s, i) => (
                <span key={i} className="ov-chip">
                  {s}
                </span>
              ))}
            </div>
          )}
          {!!t.agents?.length && (
            <ul className="plain small ov-turn__agents">
              {t.agents.map((a, i) => (
                <li key={i}>
                  <span className="ov-act__tool">{agentLabel(a.type)}</span> {a.task} <span className="dim">· {shortModel(a.model || "?")} · {a.tools} azioni</span>
                </li>
              ))}
            </ul>
          )}
          {!!tools.length && (
            <div className="small dim">
              strumenti del sovrintendente: {tools.map(([n, c]) => `${n} ${c}`).join(" · ")}
            </div>
          )}
          {!!t.commits?.length && (
            <ul className="plain small ov-turn__commits">
              {t.commits.map((c) => (
                <li key={c}>
                  <code>{c.slice(0, 7)}</code> {c.slice(8)}
                </li>
              ))}
              {t.shortstat && <li className="dim">{t.shortstat}</li>}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

const TASK: Record<string, string> = {
  needs: "analisi necessità",
  "plan-check": "critico del piano",
  build: "costruttore",
  review: "revisione",
  security: "sicurezza",
  verify: "verificatore",
  "design-review": "revisione design",
  research: "ricerca",
  "security-audit": "audit sicurezza",
  onboarding: "onboarding",
};
const EV: Record<string, string> = {
  request: "richiesta",
  card_questions: "domande",
  card_plan: "piano",
  card_action: "approvazione",
  task: "goldfish",
  plan: "critico",
  checks: "controlli",
  verify: "verifica",
  delivery: "consegna",
  turn: "turno",
  demo: "demo",
  project: "progetto",
  job: "azione",
  error: "errore",
  autonomy: "autonomia",
};
// categorical slots 1-2 of the dataviz reference palette, validated on the panel surface (#121a21)
const C_EL = "#338ced";
const C_GF = "#e76624";

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="act-tile">
      <div className="act-tile__value">{value}</div>
      <div className="act-tile__label">{label}</div>
      {sub && <div className="act-tile__sub dim small">{sub}</div>}
    </div>
  );
}

/** Cost per day, elephant and goldfish stacked; hover shows the day's numbers. */
function DailyChart({ data }: { data: OvActivity["daily"] }) {
  const [hover, setHover] = useState<number | null>(null);
  const [table, setTable] = useState(false);
  if (!data.length) return <div className="dim small">Nessuna spesa nel periodo.</div>;
  const W = 640;
  const H = 120;
  const pad = 18;
  const max = Math.max(0.01, ...data.map((d) => d.elephant + d.goldfish));
  const bw = Math.max(4, Math.min(28, (W - pad) / data.length - 4));
  const x = (i: number) => pad + i * ((W - pad) / data.length) + 2;
  const y = (v: number) => (v / max) * (H - 16);
  const h = hover !== null ? data[hover] : null;
  return (
    <div className="act-chart">
      <div className="act-chart__legend small">
        <span>
          <i style={{ background: C_EL }} /> sovrintendente
        </span>
        <span>
          <i style={{ background: C_GF }} /> goldfish
        </span>
        <span className="dim">massimo {usd(max)} al giorno</span>
        <button className="linklike small" onClick={() => setTable(!table)}>
          {table ? "grafico" : "tabella"}
        </button>
      </div>
      {table ? (
        <table className="table small">
          <thead>
            <tr>
              <th>giorno</th>
              <th>sovrintendente</th>
              <th>goldfish</th>
              <th>totale</th>
            </tr>
          </thead>
          <tbody>
            {data.map((d) => (
              <tr key={d.day}>
                <td>{d.day}</td>
                <td>{usd(d.elephant)}</td>
                <td>{usd(d.goldfish)}</td>
                <td>{usd(d.elephant + d.goldfish)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      ) : (
        <svg viewBox={`0 0 ${W} ${H + 14}`} className="act-chart__svg" role="img" aria-label="spesa per giorno" onMouseLeave={() => setHover(null)}>
          <line x1={pad} x2={W} y1={H} y2={H} className="act-chart__axis" />
          {data.map((d, i) => {
            const he = y(d.elephant);
            const hg = y(d.goldfish);
            return (
              <g key={d.day} onMouseEnter={() => setHover(i)}>
                <rect x={x(i) - 2} y={0} width={bw + 4} height={H} fill="transparent" />
                {he > 0 && <rect x={x(i)} y={H - he} width={bw} height={Math.max(1, he - (hg > 0 ? 1 : 0))} rx={hg > 0 ? 0 : 2} fill={C_EL} />}
                {hg > 0 && <rect x={x(i)} y={H - he - hg - (he > 0 ? 1 : 0)} width={bw} height={Math.max(1, hg)} rx={2} fill={C_GF} />}
                {(i === 0 || i === data.length - 1 || hover === i) && (
                  <text x={x(i) + bw / 2} y={H + 12} textAnchor="middle" className="act-chart__tick">
                    {d.day.slice(5)}
                  </text>
                )}
              </g>
            );
          })}
        </svg>
      )}
      {h && !table && (
        <div className="act-chart__tip small">
          {h.day}: sovrintendente {usd(h.elephant)} · goldfish {usd(h.goldfish)} · totale {usd(h.elephant + h.goldfish)}
        </div>
      )}
    </div>
  );
}

const PERIODS: [string, number][] = [
  ["oggi", 1],
  ["7 giorni", 7],
  ["30 giorni", 30],
  ["tutto", 0],
];

export default function ActivityView(props: { projects: Project[]; initialConv: string | null }) {
  const [a, setA] = useState<OvActivity | null>(null);
  const [all, setAll] = useState<OvActivity["conversations"]>([]);
  const [cid, setCid] = useState<string>(props.initialConv || "");
  const [project, setProject] = useState("");
  const [days, setDays] = useState(30);
  const [tab, setTab] = useState<"timeline" | "goldfish" | "turns" | "errors">("timeline");
  const load = () => {
    const since = days ? (days === 1 ? new Date(new Date().setHours(0, 0, 0, 0)).getTime() / 1000 : Date.now() / 1000 - days * 86400) : undefined;
    api.ovActivity({ cid: cid || undefined, project: project || undefined, since }).then(setA).catch(() => {});
    api.ovActivity().then((x) => setAll(x.conversations)).catch(() => {});
  };
  useEffect(load, [cid, project, days]); // eslint-disable-line react-hooks/exhaustive-deps
  useLive((batch) => {
    if (batch.some((e) => (e.kind === "ov" && e.data.status !== "working") || e.kind === "run")) load();
  });
  if (!a) return <div className="dim">…</div>;
  const t = a.totals;
  // one row per model: the same model can be recorded with and without its provider prefix
  const merged: Record<string, OvActivity["by_model"][string]> = {};
  for (const [m, u] of Object.entries(a.by_model)) {
    const k = shortModel(m);
    const o = merged[k] || { cost: 0, tokens_in: 0, tokens_out: 0, calls: 0 };
    merged[k] = { ...o, cost: o.cost + u.cost, tokens_in: o.tokens_in + u.tokens_in, tokens_out: o.tokens_out + u.tokens_out, calls: (o.calls || 0) + (u.calls || 0) };
  }
  const models = Object.entries(merged).sort((x, y) => y[1].cost - x[1].cost);
  const tasks = Object.entries(a.by_task).sort((x, y) => y[1].cost - x[1].cost);
  const projs = props.projects.filter((p) => all.some((c) => c.project_id === p.id));
  return (
    <div className="act">
      <div className="act-filters">
        <label>
          conversazione{" "}
          <select value={cid} onChange={(e) => setCid(e.target.value)}>
            <option value="">tutte</option>
            {all.map((c) => (
              <option key={c.id} value={c.id}>
                {c.title.slice(0, 60)}
              </option>
            ))}
          </select>
        </label>
        <label>
          progetto{" "}
          <select value={project} onChange={(e) => setProject(e.target.value)}>
            <option value="">tutti</option>
            {projs.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </label>
        <span className="seg">
          {PERIODS.map(([l, d]) => (
            <button key={l} className={`seg__btn ${days === d ? "seg__btn--on" : ""}`} onClick={() => setDays(d)}>
              {l}
            </button>
          ))}
        </span>
        {cid && (
          <a className="btn btn--small" href={`#chat/${cid}`}>
            apri la chat
          </a>
        )}
      </div>
      <div className="act-tiles">
        <Tile label="spesa" value={usd(t.cost)} sub={`sovrintendente ${usd(t.elephant)} · goldfish ${usd(t.goldfish)}`} />
        <Tile label="goldfish" value={String(t.tasks)} sub={`${tasks.length} tipi di compito`} />
        <Tile label="chiamate ai modelli" value={String(t.calls)} sub={`${t.turns} turni del sovrintendente`} />
        <Tile label="azioni" value={String(t.actions)} sub="strumenti usati dal sovrintendente" />
        <Tile label="consegne" value={String(t.deliveries)} sub={`${t.conversations} conversazioni`} />
        <Tile label="problemi" value={String(t.errors)} sub="errori, controlli e verifiche fallite" />
      </div>
      <div className="act-grid">
        <Pane title="Spesa per giorno" className="act-cost">
          <DailyChart data={a.daily} />
        </Pane>
        <Pane title="Per modello" className="act-models">
          <table className="table small">
            <thead>
              <tr>
                <th>modello</th>
                <th>costo</th>
                <th>chiamate</th>
                <th>token</th>
              </tr>
            </thead>
            <tbody>
              {models.map(([m, u]) => (
                <tr key={m}>
                  <td>{m}</td>
                  <td>{usd(u.cost)}</td>
                  <td>{u.calls || "—"}</td>
                  <td>
                    {Math.round(u.tokens_in / 1000)}k → {Math.round(u.tokens_out / 1000)}k
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          <div className="section-title">Per tipo di goldfish</div>
          <table className="table small">
            <tbody>
              {tasks.map(([k, v]) => (
                <tr key={k}>
                  <td>{TASK[k] || k}</td>
                  <td>× {v.count}</td>
                  <td>{usd(v.cost)}</td>
                  <td className={v.failed ? "bad" : "dim"}>{v.failed ? `${v.failed} falliti` : "—"}</td>
                </tr>
              ))}
              {Object.entries(a.by_agent).map(([k, n]) => (
                <tr key={k} className="dim">
                  <td>subagente {agentLabel(k)}</td>
                  <td>× {n}</td>
                  <td colSpan={2}>nel costo del sovrintendente</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Pane>
        <Pane
          title="Cosa è stato fatto"
          className="act-main"
          right={
            <span className="tabs-mini" role="tablist">
              {(
                [
                  ["timeline", "Cronologia"],
                  ["goldfish", `Goldfish ${a.tasks.length}`],
                  ["turns", `Turni ${a.turns.length}`],
                  ["errors", `Problemi ${a.errors.length}`],
                ] as const
              ).map(([k, l]) => (
                <button key={k} role="tab" aria-selected={tab === k} className={`linklike small ${tab === k ? "on" : ""}`} onClick={() => setTab(k)}>
                  {l}
                </button>
              ))}
            </span>
          }
        >
          {tab === "timeline" &&
            (a.events.length ? (
              <ul className="plain act-events">
                {a.events.map((e, i) => (
                  <li key={i} className={`act-ev act-ev--${e.kind}`}>
                    <span className="dim small act-ev__ts">{new Date(e.ts * 1000).toLocaleString("it-IT", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</span>
                    <span className={`tag act-ev__k ${e.status === "fail" || e.status === "failed" ? "tag--bad" : ""}`}>{EV[e.kind] || e.kind}</span>
                    <span className="act-ev__text">
                      {e.text}
                      {e.cost ? <span className="dim"> · {usd(e.cost)}</span> : null}
                      {e.status && !["ok", "idle", "pass", "done", "approve"].includes(e.status) && <span className="dim"> · {e.status}</span>}
                    </span>
                    {!cid && (
                      <a className="dim small act-ev__conv" href={`#chat/${e.cid}`}>
                        {e.title.slice(0, 40)}
                      </a>
                    )}
                    {e.run && (
                      <a className="linklike small" href={`#runs/${e.run}`}>
                        run
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>Niente nel periodo.</Empty>
            ))}
          {tab === "goldfish" && (
            <table className="table small">
              <thead>
                <tr>
                  <th>compito</th>
                  <th>conversazione</th>
                  <th>modelli</th>
                  <th>stato</th>
                  <th>costo</th>
                  <th>chiamate</th>
                  <th>durata</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {a.tasks.map((x) => (
                  <tr key={x.id} title={x.error || ""}>
                    <td>
                      {TASK[x.task] || x.task}
                      {x.label && <span className="dim"> · {x.label.slice(0, 40)}</span>}
                    </td>
                    <td className="dim">{x.title.slice(0, 30)}</td>
                    <td className="dim">{x.models.map(shortModel).join(", ") || "—"}</td>
                    <td className={x.status === "done" ? "" : x.status === "running" ? "t-warn" : "bad"}>
                      {x.status}
                      {x.merge?.merged ? " · unito" : x.merge && !x.merge.merged ? " · conflitto" : ""}
                    </td>
                    <td>{usd(x.cost)}</td>
                    <td>{x.calls}</td>
                    <td className="dim">{x.ended ? `${Math.max(1, Math.round((x.ended - x.started) / 60))} min` : ago(x.started)}</td>
                    <td>
                      <a className="linklike" href={`#runs/${x.id}`}>
                        apri
                      </a>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {tab === "turns" && (a.turns.length ? a.turns.map((x, i) => <TurnCard key={`${x.cid}-${x.n}-${i}`} t={x} compact />) : <Empty>Nessun turno nel periodo.</Empty>)}
          {tab === "errors" &&
            (a.errors.length ? (
              <ul className="plain act-events">
                {a.errors.map((e, i) => (
                  <li key={i} className="act-ev">
                    <span className="dim small act-ev__ts">{new Date(e.ts * 1000).toLocaleString("it-IT", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })}</span>
                    <span className="tag tag--bad act-ev__k">{e.source}</span>
                    <span className="act-ev__text">{e.text}</span>
                    <a className="dim small act-ev__conv" href={`#chat/${e.cid}`}>
                      {e.title.slice(0, 40)}
                    </a>
                    {e.run && (
                      <a className="linklike small" href={`#runs/${e.run}`}>
                        run
                      </a>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <Empty>Nessun problema nel periodo.</Empty>
            ))}
        </Pane>
      </div>
    </div>
  );
}
