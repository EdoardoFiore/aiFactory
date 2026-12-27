import { useEffect, useState } from "react";
import { ago, api, usd, type OvActivity, type OvTurn } from "../api";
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

export default function ActivityView(props: { openConv: (id: string) => void; openRuns: () => void }) {
  const [a, setA] = useState<OvActivity | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const load = () => api.ovActivity().then(setA).catch(() => {});
  useEffect(() => {
    load();
  }, []);
  useLive((batch) => {
    if (batch.some((e) => e.kind === "ov" && e.data.status !== "working")) load();
  });
  if (!a) return <div className="dim">…</div>;
  const turns = sel ? a.turns.filter((t) => t.cid === sel) : a.turns;
  const models = Object.entries(a.by_model).sort((x, y) => y[1].cost - x[1].cost);
  const agents = Object.entries(a.by_agent).sort((x, y) => y[1] - x[1]);
  return (
    <div className="ov-grid ov-grid--activity">
      <Pane title="Lavori" className="ov-list">
        {a.conversations.length === 0 && <Empty>Ancora nessun lavoro: inizia dal Sovrintendente.</Empty>}
        <ul className="list">
          <li className={`row ${!sel ? "row--sel" : ""}`} onClick={() => setSel(null)}>
            <span className="row__main">
              <span className="row__title">Tutti</span>
              <span className="row__sub">
                {a.totals.conversations} lavori · {a.totals.turns} turni · {usd(a.totals.cost)}
              </span>
            </span>
          </li>
          {a.conversations.map((c) => (
            <li key={c.id} className={`row ${sel === c.id ? "row--sel" : ""}`} onClick={() => setSel(c.id)}>
              <span className="row__main">
                <span className="row__title">{c.title}</span>
                <span className="row__sub">
                  {c.project || "nessun progetto"} · {c.turns} turni · {c.agents} agenti · {c.commits} commit · {usd(c.spent)}
                  {c.delivered ? " · consegnato" : ""} · {ago(c.updated_at)}
                </span>
              </span>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane
        title={sel ? a.conversations.find((c) => c.id === sel)?.title || "Turni" : "Cronologia dei turni"}
        className="ov-chat"
        focused
        right={
          sel ? (
            <button className="linklike small" onClick={() => props.openConv(sel)}>
              apri la conversazione →
            </button>
          ) : undefined
        }
      >
        {turns.length === 0 && <Empty>Nessun turno registrato.</Empty>}
        <div className="ov-turns">
          {turns.map((t) => (
            <div key={`${t.cid}-${t.n}-${t.started}`}>
              {!sel && (
                <div className="small dim">
                  <button className="linklike" onClick={() => setSel(t.cid || null)}>
                    {t.title}
                  </button>{" "}
                  · {ago(t.started)}
                </div>
              )}
              <TurnCard t={t} compact />
            </div>
          ))}
        </div>
      </Pane>
      <Pane title="Riepilogo" className="ov-sidepane">
        <dl className="kv">
          <dt>spesa</dt>
          <dd>{usd(a.totals.cost)}</dd>
          <dt>turni</dt>
          <dd>{a.totals.turns}</dd>
          <dt>agenti avviati</dt>
          <dd>{a.totals.agents}</dd>
        </dl>
        <div className="section-title">Per modello</div>
        <ul className="plain small">
          {models.map(([m, u]) => (
            <li key={m}>
              {shortModel(m)} · {usd(u.cost)} · {Math.round(u.tokens_in / 1000)}k in · {Math.round(u.tokens_out / 1000)}k out
            </li>
          ))}
          {!models.length && <li className="dim">—</li>}
        </ul>
        <div className="section-title">Per tipo di agente</div>
        <ul className="plain small">
          {agents.map(([t, n]) => (
            <li key={t}>
              {agentLabel(t)} · {n}
            </li>
          ))}
          {!agents.length && <li className="dim">nessun subagente</li>}
        </ul>
        <p className="dim small">
          I run delle pipeline (il flusso precedente) restano consultabili in{" "}
          <button className="linklike" onClick={props.openRuns}>
            Avanzate → Run
          </button>
          .
        </p>
      </Pane>
    </div>
  );
}
