import { useEffect, useMemo, useRef, useState } from "react";
import { ago, api, usd, type DockerInfo, type Metric, type Metrics } from "../api";
import { Empty, Pane, Status } from "../components/ui";
import { ModelTag, PROVIDERS, ProviderIcon } from "../components/Provider";
import { useInterval, useJobs, useKeys, useLive } from "../hooks";
import { JobCard, JobRow } from "../components/Jobs";

const WINDOWS = [
  { key: "15m", minutes: 15, bucket: 30 },
  { key: "1h", minutes: 60, bucket: 60 },
  { key: "6h", minutes: 360, bucket: 600 },
  { key: "24h", minutes: 1440, bucket: 1800 },
];
const METRICS: { id: Metric; label: string; key: string }[] = [
  { id: "calls", label: "chiamate", key: "c" },
  { id: "cost", label: "costo", key: "s" },
  { id: "tokens", label: "token", key: "k" },
];

function fmt(metric: Metric, v: number): string {
  if (metric === "cost") return usd(v, 2);
  if (metric === "tokens") return v >= 1e6 ? `${(v / 1e6).toFixed(1)}M` : v >= 1e3 ? `${(v / 1e3).toFixed(1)}k` : String(Math.round(v));
  return String(Math.round(v));
}

function niceMax(v: number): number {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
  return 10 * p;
}

function clock(ts: number, withSec = false): string {
  return new Date(ts * 1000).toLocaleTimeString("it-IT", {
    hour: "2-digit",
    minute: "2-digit",
    second: withSec ? "2-digit" : undefined,
    hour12: false,
  });
}

function elapsed(s: number): string {
  if (s < 60) return `${s.toFixed(0)}s`;
  return `${Math.floor(s / 60)}m${String(Math.floor(s % 60)).padStart(2, "0")}s`;
}

export default function MonitorView(props: { onOpenRun: (id: string) => void }) {
  const [win, setWin] = useState(1);
  const [metric, setMetric] = useState<Metric>("calls");
  const [table, setTable] = useState(false);
  const [m, setM] = useState<Metrics | null>(null);
  const [now, setNow] = useState(Date.now() / 1000);
  const [chats, setChats] = useState<Awaited<ReturnType<typeof api.ovLive>>>([]);
  const last = useRef(0);
  const w = WINDOWS[win];

  const load = () => {
    last.current = Date.now();
    api.metrics(w.minutes, w.bucket).then(setM).catch(() => {});
  };
  useInterval(load, 4000, [win]);
  useInterval(() => api.ovLive().then(setChats).catch(() => {}), 3000);
  useInterval(() => setNow(Date.now() / 1000), 1000);
  // refresh on every finished or started LLM call, at most twice a second
  useLive((batch) => {
    if (batch.some((e) => e.kind === "llm_end" || e.kind === "llm_start" || e.kind === "step") && Date.now() - last.current > 500) load();
  });

  useKeys(
    (e) => {
      const mm = METRICS.find((x) => x.key === e.key);
      if (mm) setMetric(mm.id);
      if (e.key === "[") setWin((v) => Math.max(0, v - 1));
      if (e.key === "]") setWin((v) => Math.min(WINDOWS.length - 1, v + 1));
      if (e.key === "t") setTable((v) => !v);
    },
    [],
  );

  const totals = useMemo(() => {
    const out: Record<string, number> = {};
    if (!m) return out;
    for (const p of m.providers) out[p] = (m.series[p]?.[metric] || []).reduce((a, b) => a + b, 0);
    return out;
  }, [m, metric]);
  const grand = Object.values(totals).reduce((a, b) => a + b, 0);
  const inWindow = m ? m.providers.filter((p) => m.series[p]) : [];

  return (
    <div className="grid-monitor">
      <Pane
        title={`Attività LLM · ultimi ${w.key}`}
        focused
        className="area-chart"
        right={
          <span className="dim small">
            {m ? `${m.total_calls} chiamate` : ""}
            {m && m.mock_calls > 0 ? ` · ${m.mock_calls} simulate` : ""}
          </span>
        }
      >
        <div className="controls" role="toolbar" aria-label="Opzioni del grafico">
          <span className="seg" role="group" aria-label="Misura">
            {METRICS.map((x) => (
              <button key={x.id} className={`seg__btn ${metric === x.id ? "seg__btn--on" : ""}`} onClick={() => setMetric(x.id)} aria-pressed={metric === x.id}>
                <span className="tab__key">{x.key}</span>
                {x.label}
              </button>
            ))}
          </span>
          <span className="seg" role="group" aria-label="Finestra">
            {WINDOWS.map((x, i) => (
              <button key={x.key} className={`seg__btn ${win === i ? "seg__btn--on" : ""}`} onClick={() => setWin(i)} aria-pressed={win === i}>
                {x.key}
              </button>
            ))}
          </span>
          <span className="dim small">[ ] finestra</span>
          <span className="topbar__spacer" />
          <button className="linklike" onClick={() => setTable((v) => !v)}>
            <span className="tab__key">t</span>
            {table ? "grafico" : "tabella"}
          </button>
        </div>
        {inWindow.length > 0 && (
          <ul className="legend" aria-label="Legenda">
            {inWindow.map((p) => (
              <li key={p}>
                <span className="legend__swatch" style={{ background: (PROVIDERS[p] || PROVIDERS.other).color }} />
                <ProviderIcon provider={p} label />
                <span className="legend__val">{fmt(metric, totals[p] || 0)}</span>
              </li>
            ))}
            <li className="dim">
              totale <span className="legend__val">{fmt(metric, grand)}</span>
            </li>
          </ul>
        )}
        {!m ? (
          <Empty>Caricamento…</Empty>
        ) : inWindow.length === 0 ? (
          <Empty>Nessuna chiamata LLM negli ultimi {w.key}. Scrivi una richiesta nella Chat (tasto 1): il grafico si aggiorna da solo.</Empty>
        ) : table ? (
          <MetricTable m={m} metric={metric} providers={inWindow} />
        ) : (
          <StackedBars m={m} metric={metric} providers={inWindow} />
        )}
      </Pane>

      <Pane title="In corso" className="area-live" right={<span className="dim small">aggiornato ogni secondo</span>}>
        {chats.length > 0 && (
          <>
            <div className="section-title">Chat</div>
            <ul className="live">
              {chats.map((c) => (
                <li key={c.id} className="live__row live__row--chat">
                  <Status s={c.status === "working" ? "running" : "waiting"} />
                  <a className="live__what" href={`#chat/${c.id}`}>
                    {c.title.slice(0, 50)} <span className="dim">· {c.status === "waiting_user" ? "attende te" : c.status === "queued" ? "in coda" : c.doing}</span>
                  </a>
                  <span className="dim small">{usd(c.spent)}</span>
                  {c.tasks.map((t) => (
                    <button key={t.id} className="linklike live__run" onClick={() => props.onOpenRun(t.id)} title={t.label}>
                      ◇ {t.task} {elapsed(Math.max(0, now - t.started))}
                    </button>
                  ))}
                </li>
              ))}
            </ul>
          </>
        )}
        {!m || (m.inflight.length === 0 && m.running_steps.length === 0) ? (
          chats.length ? null : 
          <Empty>Niente in esecuzione.</Empty>
        ) : (
          <>
            {m.inflight.length > 0 && <div className="section-title">Chiamate LLM aperte</div>}
            <ul className="live">
              {m.inflight.map((c) => (
                <li key={c.id} className="live__row">
                  <span className="st st--running">
                    <span className="st__g">◐</span>
                  </span>
                  <ModelTag model={c.model} />
                  <span className="live__what">
                    {c.role} <span className="dim">· {c.step_id || "—"}</span>
                  </span>
                  <button className="linklike live__run" onClick={() => props.onOpenRun(c.run_id)}>
                    {c.run_id.slice(-4)}
                  </button>
                  <span className="live__time">{elapsed(Math.max(0, now - c.started))}</span>
                </li>
              ))}
            </ul>
            {m.running_steps.length > 0 && <div className="section-title">Step in esecuzione</div>}
            <ul className="live">
              {m.running_steps.map((s) => (
                <li key={s.run_id + s.step_id} className="live__row">
                  <Status s="running" />
                  {s.model ? <ModelTag model={s.model} /> : <span className="dim">{s.type}</span>}
                  <span className="live__what">
                    {s.name || s.step_id} <span className="dim">· {s.pipeline}</span>
                  </span>
                  <button className="linklike live__run" onClick={() => props.onOpenRun(s.run_id)}>
                    {s.run_id.slice(-4)}
                  </button>
                  <span className="live__time">{s.started_at ? elapsed(Math.max(0, now - s.started_at)) : ""}</span>
                </li>
              ))}
            </ul>
          </>
        )}
      </Pane>

      <JobsPane />

      <Pane title="Oggi per provider" className="area-today">
        <TodayByProvider m={m} />
      </Pane>

      <DockerPane onOpenRun={props.onOpenRun} />
    </div>
  );
}

function StackedBars({ m, metric, providers }: { m: Metrics; metric: Metric; providers: string[] }) {
  const box = useRef<HTMLDivElement>(null);
  const [size, setSize] = useState({ w: 800, h: 260 });
  const [hover, setHover] = useState<number | null>(null);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => setSize({ w: e.contentRect.width, h: Math.max(160, e.contentRect.height) }));
    ro.observe(el);
    return () => ro.disconnect();
  }, []);

  const n = m.n;
  const totals = Array.from({ length: n }, (_, i) => providers.reduce((a, p) => a + (m.series[p]?.[metric][i] || 0), 0));
  const max = niceMax(Math.max(...totals));
  const padL = 56;
  const padB = 22;
  const padT = 8;
  const W = size.w;
  const H = size.h;
  const plotW = Math.max(10, W - padL - 8);
  const plotH = Math.max(10, H - padB - padT);
  const slot = plotW / n;
  const barW = Math.max(1, Math.min(28, slot - 2));
  const y = (v: number) => padT + plotH - (v / max) * plotH;
  const ticks = [0, 0.5, 1].map((f) => f * max);
  const labelEvery = Math.max(1, Math.ceil(n / Math.max(2, Math.floor(plotW / 90))));

  const tip = hover !== null ? (
    <div
      className="tip"
      style={{
        left: Math.min(W - 230, Math.max(0, padL + hover * slot + slot / 2 - 110)),
        top: 4,
      }}
      role="status"
    >
      <div className="tip__title">
        {clock(m.start + hover * m.bucket)}–{clock(m.start + (hover + 1) * m.bucket)}
      </div>
      {providers
        .filter((p) => (m.series[p]?.[metric][hover] || 0) > 0)
        .map((p) => (
          <div key={p} className="tip__row">
            <ProviderIcon provider={p} label />
            <span>{fmt(metric, m.series[p][metric][hover])}</span>
          </div>
        ))}
      <div className="tip__row tip__total">
        <span>totale</span>
        <span>{fmt(metric, totals[hover])}</span>
      </div>
    </div>
  ) : null;

  return (
    <div className="chart" ref={box} onMouseLeave={() => setHover(null)}>
      <svg width={W} height={H} role="img" aria-label={`Barre impilate per provider, ${metric} per intervallo`}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={padL} x2={W - 8} y1={y(t)} y2={y(t)} className={t === 0 ? "axis" : "grid"} />
            <text x={padL - 8} y={y(t) + 4} className="tick" textAnchor="end">
              {fmt(metric, t)}
            </text>
          </g>
        ))}
        {totals.map((tot, i) => {
          const x = padL + i * slot + (slot - barW) / 2;
          let acc = 0;
          const segs = providers
            .map((p) => ({ p, v: m.series[p]?.[metric][i] || 0 }))
            .filter((s) => s.v > 0);
          return (
            <g key={i} className={hover === i ? "col col--hover" : "col"}>
              {segs.map((s, k) => {
                const y0 = y(acc);
                acc += s.v;
                const y1 = y(acc);
                const gap = k < segs.length - 1 && y0 - y1 > 3 ? 2 : 0;
                const h = Math.max(1, y0 - y1 - gap);
                const top = k === segs.length - 1;
                const r = top ? Math.min(3, barW / 2, h) : 0;
                const fill = (PROVIDERS[s.p] || PROVIDERS.other).color;
                return top && r > 0 ? (
                  <path
                    key={s.p}
                    fill={fill}
                    d={`M${x},${y1 + h} V${y1 + r} Q${x},${y1} ${x + r},${y1} H${x + barW - r} Q${x + barW},${y1} ${x + barW},${y1 + r} V${y1 + h} Z`}
                  />
                ) : (
                  <rect key={s.p} x={x} y={y1 + gap} width={barW} height={h} fill={fill} />
                );
              })}
              {tot === 0 && <rect x={x} y={y(0) - 1} width={barW} height={1} className="zero" />}
              <rect
                x={padL + i * slot}
                y={padT}
                width={slot}
                height={plotH}
                fill="transparent"
                onMouseEnter={() => setHover(i)}
                onFocus={() => setHover(i)}
              />
            </g>
          );
        })}
        {Array.from({ length: n }, (_, i) => i)
          .filter((i) => i % labelEvery === 0)
          .map((i) => (
            <text key={i} x={padL + i * slot + slot / 2} y={H - 6} className="tick" textAnchor="middle">
              {clock(m.start + i * m.bucket)}
            </text>
          ))}
        <text x={W - 8} y={H - 6} className="tick tick--now" textAnchor="end">
          ora
        </text>
      </svg>
      {tip}
    </div>
  );
}

function MetricTable({ m, metric, providers }: { m: Metrics; metric: Metric; providers: string[] }) {
  const rows = Array.from({ length: m.n }, (_, i) => i).filter((i) => providers.some((p) => (m.series[p]?.[metric][i] || 0) > 0)).reverse();
  return (
    <div className="chart chart--table">
      <table className="table">
        <thead>
          <tr>
            <th>intervallo</th>
            {providers.map((p) => (
              <th key={p} className="num">
                <ProviderIcon provider={p} label />
              </th>
            ))}
            <th className="num">totale</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((i) => (
            <tr key={i}>
              <td>{clock(m.start + i * m.bucket)}</td>
              {providers.map((p) => (
                <td key={p} className="num">
                  {fmt(metric, m.series[p]?.[metric][i] || 0)}
                </td>
              ))}
              <td className="num">{fmt(metric, providers.reduce((a, p) => a + (m.series[p]?.[metric][i] || 0), 0))}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function TodayByProvider({ m }: { m: Metrics | null }) {
  if (!m) return <Empty>Caricamento…</Empty>;
  const rows = Object.entries(m.today).sort((a, b) => b[1].cost - a[1].cost);
  if (!rows.length) return <Empty>Nessun uso oggi.</Empty>;
  const max = Math.max(...rows.map(([, r]) => r.cost), 1e-9);
  return (
    <table className="table today">
      <thead>
        <tr>
          <th>provider</th>
          <th>costo</th>
          <th className="num">chiamate</th>
          <th className="num">token</th>
        </tr>
      </thead>
      <tbody>
        {rows.map(([p, r]) => (
          <tr key={p}>
            <td>
              <ProviderIcon provider={p} label />
            </td>
            <td>
              <span className="hbar">
                <span className="hbar__fill" style={{ width: `${(r.cost / max) * 100}%`, background: (PROVIDERS[p] || PROVIDERS.other).color }} />
              </span>
              <span className="hbar__val">
                {usd(r.cost, 2)}
                {r.mock ? <span className="dim"> sim</span> : null}
              </span>
            </td>
            <td className="num">{r.calls}</td>
            <td className="num">{fmt("tokens", r.tokens)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** What the portal is doing besides runs: clones, sandbox preparation… live, and kept after a reload. */
function JobsPane() {
  const jobs = useJobs({ limit: 40 });
  const [sel, setSel] = useState<string | null>(null);
  const running = jobs.filter((j) => j.status === "running").length;
  const current = sel || jobs.find((j) => j.status === "running")?.id || null;
  return (
    <Pane title="Attività del portale" className="area-jobs" right={<span className="dim small">{running ? `${running} in corso` : "nessuna in corso"}</span>}>
      {jobs.length === 0 ? (
        <Empty>Nessuna attività. Clonazioni e preparazioni della sandbox compaiono qui, con il log in tempo reale.</Empty>
      ) : (
        <>
          {current && <JobCard id={current} full onClose={sel ? () => setSel(null) : undefined} />}
          <ul className="list jobs__list">
            {jobs.map((j) => (
              <JobRow key={j.id} job={j} selected={j.id === current} onClick={() => setSel(j.id)} />
            ))}
          </ul>
        </>
      )}
    </Pane>
  );
}

/** What Docker holds for the factory: containers with their purpose and owner, images by size, disk. */
function DockerPane(props: { onOpenRun: (id: string) => void }) {
  const [d, setD] = useState<DockerInfo | null>(null);
  const [allImages, setAllImages] = useState(false);
  useInterval(() => api.docker().then(setD).catch(() => {}), 10000);
  const running = d ? d.containers.filter((c) => c.state === "running").length : 0;
  const images = d ? (allImages ? d.images : d.images.filter((i) => i.factory || i.in_use)) : [];
  return (
    <Pane
      title="Docker"
      className="area-docker"
      right={<span className="dim small">{d ? (d.available ? `${running} container attivi · ogni 10 s` : "non disponibile") : ""}</span>}
    >
      {!d ? (
        <Empty>Caricamento…</Empty>
      ) : !d.available ? (
        <Empty>Docker non risponde: {d.error}</Empty>
      ) : (
        <div className="dock">
          <ul className="dock__disk plain">
            {d.disk.map((x) => (
              <li key={x.type}>
                <span className="dim">{x.type}</span> <b>{x.size}</b>{" "}
                <span className="dim small">
                  {x.count} ({x.active} in uso) · recuperabili {x.reclaimable}
                </span>
              </li>
            ))}
          </ul>
          <div className="dock__cols">
            <table className="table small">
              <thead>
                <tr>
                  <th>container della factory</th>
                  <th>di</th>
                  <th>stato</th>
                  <th>CPU</th>
                  <th>memoria</th>
                </tr>
              </thead>
              <tbody>
                {d.containers.map((c) => (
                  <tr key={c.name} title={`${c.name} · ${c.image}${c.ports ? " · " + c.ports : ""}`}>
                    <td>{c.kind}</td>
                    <td>
                      {c.owner === "chat" && c.ref ? (
                        <a href={`#chat/${c.ref}`}>chat {c.ref.slice(0, 6)}</a>
                      ) : c.owner === "run" && c.ref ? (
                        <button className="linklike" onClick={() => props.onOpenRun(c.ref!)}>
                          run {c.ref.slice(-4)}
                        </button>
                      ) : (
                        <span className="dim">{c.name}</span>
                      )}
                    </td>
                    <td className={c.state === "running" ? "" : "dim"}>{c.status}</td>
                    <td>{c.cpu || "—"}</td>
                    <td className="dim">{c.mem || "—"}</td>
                  </tr>
                ))}
                {!d.containers.length && (
                  <tr>
                    <td colSpan={5} className="dim">
                      Nessun container della factory.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
            <table className="table small">
              <thead>
                <tr>
                  <th>
                    immagini{" "}
                    <button className="linklike small" onClick={() => setAllImages(!allImages)}>
                      {allImages ? "solo factory" : `tutte (${d.images.length})`}
                    </button>
                  </th>
                  <th>dimensione</th>
                  <th>creata</th>
                </tr>
              </thead>
              <tbody>
                {images.map((i) => (
                  <tr key={i.id + i.name}>
                    <td>
                      {i.name}
                      {i.in_use && <span className="tag small"> in uso</span>}
                      {i.pulled ? (
                        <span className="dim small" title="Scaricata dalla factory: rimossa se nessun progetto la usa per 14 giorni">
                          {" "}· base della factory{i.last_used ? `, usata ${ago(i.last_used)}` : ""}
                        </span>
                      ) : (
                        !i.factory && <span className="dim small"> · esterna</span>
                      )}
                    </td>
                    <td>{i.size}</td>
                    <td className="dim">{i.created}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </Pane>
  );
}
