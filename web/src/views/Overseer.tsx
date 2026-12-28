import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ago, api, usd, type Json, type OvConv, type OvItem, type OvQuestion, type OvSummary } from "../api";
import { Markdown, Modal, Pane } from "../components/ui";
import { useLive } from "../hooks";
import { TurnCard, agentLabel, shortModel } from "./Activity";

type Notify = (msg: string, tone?: string) => void;

const STARTERS: [string, string][] = [
  ["Nuovo prodotto", "Vorrei realizzare un gestionale per uno studio di fisioterapia: agenda, pazienti, trattamenti e fatture."],
  ["Modifica a un progetto", "Sul progetto … vorrei cambiare …: occupatene tu, mostrami il risultato nella demo."],
  ["Correggi e verifica", "Nel progetto … c'è un problema: … Trovalo, correggilo e dimostrami che ora funziona."],
  ["Revisione", "Fai una revisione completa del progetto …: cosa è sbagliato, cosa manca, cosa è incoerente tra codice e documentazione."],
];

const STATUS: Record<OvConv["status"], string> = {
  idle: "pronto",
  queued: "in coda",
  working: "al lavoro",
  waiting_user: "attende te",
  interrupted: "interrotto",
  error: "errore",
};

const TOOL: Record<string, string> = {
  Read: "legge",
  Write: "scrive",
  Edit: "modifica",
  MultiEdit: "modifica",
  Glob: "cerca file",
  Grep: "cerca nel codice",
  Bash: "esegue",
  WebSearch: "cerca sul web",
  WebFetch: "legge dal web",
  TodoWrite: "aggiorna il piano",
  Agent: "delega a un agente",
  Task: "delega a un agente",
  Skill: "usa la skill",
  ToolSearch: "carica strumenti",
  ask_user: "ti fa domande",
  project_create: "crea il progetto",
  project_open: "apre il progetto",
  project_list: "elenca i progetti",
  demo: "avvia la demo",
  demo_stop: "ferma la demo",
  screenshot: "guarda la pagina",
  set_autonomy: "autonomia",
  budget: "controlla il budget",
  deliver: "consegna",
  task_start: "avvia un goldfish",
  task_wait: "attende i goldfish",
  task_status: "stato dei goldfish",
  task_cancel: "ferma un goldfish",
  plan_submit: "sottopone il piano",
  checks_run: "esegue i controlli",
  checks_list: "elenca i controlli",
  checks_set: "registra i controlli",
  factory_status: "stato della factory",
  project_settings: "impostazioni del progetto",
  project_clone: "clona un repository",
  request_action: "chiede un'approvazione",
};

const TASK: Record<string, string> = {
  needs: "analisi delle necessità",
  "plan-check": "critico del piano",
  build: "costruttore",
  review: "revisione",
  security: "verifica di sicurezza",
  verify: "verificatore",
  "design-review": "revisione del design",
  research: "ricerca",
  "security-audit": "audit di sicurezza",
  onboarding: "onboarding",
};
export const taskLabel = (t: string) => TASK[t] || t;

const RUN_ST: Record<string, string> = {
  queued: "in coda",
  running: "al lavoro",
  done: "finito",
  failed: "fallito",
  cancelled: "fermato",
  budget_exceeded: "budget finito",
  interrupted: "interrotto",
};

function TaskLine({ it }: { it: OvItem }) {
  const st = it.status || "running";
  const tone = st === "done" ? "ok" : st === "running" || st === "queued" ? "run" : "bad";
  return (
    <div className={`ov-task ov-task--${tone}`}>
      <span className="ov-task__fish" aria-hidden="true">
        ◇
      </span>
      <span className="ov-task__name">{taskLabel(it.task || "")}</span>
      {it.label && <span className="ov-task__label">{it.label}</span>}
      <span className={`ov-task__st ov-task__st--${tone}`}>{RUN_ST[st] || st}</span>
      {it.cost !== undefined && st !== "running" && <span className="dim small">{usd(it.cost)}</span>}
      {it.merged && <span className="tag tag--ok">unito al branch</span>}
      {it.conflict && <span className="tag tag--warn">conflitto: lo risolve il sovrintendente</span>}
      {it.run && (
        <a className="linklike small" href={`#runs/${it.run}`}>
          dettagli
        </a>
      )}
    </div>
  );
}

function useClose(conv: OvConv, item: OvItem, notify: Notify, onDone: (c: OvConv) => void) {
  return async (note = "") => {
    try {
      onDone(await api.ovClose(conv.id, item.id, note));
      notify("Scheda chiusa: l'agente non riparte", "ok");
    } catch (e) {
      notify(String((e as Error).message), "bad");
    }
  };
}

function doneTag(item: OvItem, yes: string, no: string) {
  if (!item.answered) return null;
  if (item.closed) return <span className="tag">chiusa</span>;
  return <span className={`tag ${item.approved ? "tag--ok" : "tag--warn"}`}>{item.approved ? yes : no}</span>;
}

function PlanBody({ item }: { item: OvItem }) {
  const ck = item.check;
  return (
    <>
      {!!item.slices?.length && (
        <ol className="ov-slices">
          {item.slices.map((x) => (
            <li key={x.id}>
              {x.title}
              {x.depends.length > 0 && <span className="dim small"> · dopo {x.depends.join(", ")}</span>}
              {x.parallel && x.depends.length === 0 && <span className="dim small"> · in parallelo</span>}
            </li>
          ))}
        </ol>
      )}
      {ck && (
        <div className="ov-plan__critic">
          <div className="dim small">{ck.summary}</div>
          {ck.must_fix.map((m, i) => (
            <div key={i} className="ov-plan__fix">
              ✗ {m.issue} <span className="dim">— {m.fix}</span>
            </div>
          ))}
          {(ck.questions_for_user || []).map((q, i) => (
            <div key={i} className="ov-plan__q">
              ? {q}
            </div>
          ))}
        </div>
      )}
    </>
  );
}

function PlanCard({ item, conv, notify, onDone }: { item: OvItem; conv: OvConv; notify: Notify; onDone: (c: OvConv) => void }) {
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [full, setFull] = useState(false);
  const close = useClose(conv, item, notify, onDone);
  const ck = item.check;
  const decide = async (ok: boolean) => {
    setBusy(true);
    try {
      onDone(await api.ovDecide(conv.id, item.id, ok, note));
      setFull(false);
    } catch (e) {
      notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  const head = (
    <>
      <span className="tag">piano</span>
      {ck && <span className={`tag ${ck.verdict === "approve" ? "tag--ok" : "tag--warn"}`}>critico: {ck.verdict === "approve" ? "approvato" : "chiede revisioni"}</span>}
      {!!item.estimate_usd && <span className="dim small">stima {usd(item.estimate_usd)}</span>}
      <span className="dim small">giro {item.round}</span>
      {doneTag(item, "avviato", "da rivedere")}
    </>
  );
  const actions = !item.answered && (
    <>
      <input className="ov-card__note" placeholder="modifiche o note (facoltative)" value={note} onChange={(e) => setNote(e.target.value)} />
      <button className="btn btn--primary" disabled={busy} onClick={() => decide(true)}>
        {full && <kbd className="kbd">a</kbd>} Avvia la costruzione
      </button>
      <button className="btn" disabled={busy} onClick={() => decide(false)}>
        {full && <kbd className="kbd">m</kbd>} Chiedi modifiche
      </button>
      <button className="btn" disabled={busy} onClick={() => close(note)} title="Chiude la scheda senza far lavorare l'agente">
        {full && <kbd className="kbd">c</kbd>} Chiudi
      </button>
    </>
  );
  return (
    <div className={`ov-card ov-plan ${item.answered ? "ov-card--done" : ""}`}>
      <div className="ov-plan__head">
        {head}
        <button className="linklike small" onClick={() => setFull(true)}>
          leggi il piano
        </button>
      </div>
      <PlanBody item={item} />
      {actions && <div className="ov-card__actions">{actions}</div>}
      {full && (
        <Modal
          title={<span className="ov-plan__head">{head}</span>}
          onClose={() => setFull(false)}
          actions={actions || undefined}
          keys={item.answered || busy ? undefined : { a: () => decide(true), m: () => decide(false), c: () => close(note) }}
        >
          <PlanBody item={item} />
          <Markdown text={item.plan || ""} />
          {item.answered && item.note && <div className="dim small">nota: {item.note}</div>}
        </Modal>
      )}
    </div>
  );
}

function ActionCard({ item, conv, notify, onDone }: { item: OvItem; conv: OvConv; notify: Notify; onDone: (c: OvConv) => void }) {
  const [busy, setBusy] = useState(false);
  const close = useClose(conv, item, notify, onDone);
  const d = (typeof item.detail === "object" && item.detail) || {};
  const decide = async (ok: boolean) => {
    setBusy(true);
    try {
      onDone(await api.ovDecide(conv.id, item.id, ok));
    } catch (e) {
      notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className={`ov-card ov-action ${item.answered ? "ov-card--done" : ""}`}>
      <div className="ov-plan__head">
        <span className="tag tag--warn">da approvare</span>
        <b>{d.title || item.label}</b>
        {doneTag(item, "approvata", "rifiutata")}
      </div>
      {item.why && <p className="small">{item.why}</p>}
      {!!d.steps?.length && (
        <ul className="plain small dim">
          {d.steps.map((x, i) => (
            <li key={i}>$ {x}</li>
          ))}
        </ul>
      )}
      {(d.warnings || []).map((w, i) => (
        <div key={i} className="small t-warn">
          ⚠ {w}
        </div>
      ))}
      {!item.answered && (
        <div className="ov-card__actions">
          <button className="btn btn--primary" disabled={busy} onClick={() => decide(true)}>
            Approva
          </button>
          <button className="btn" disabled={busy} onClick={() => decide(false)} title="L'agente legge il rifiuto e risponde">
            Rifiuta
          </button>
          <button className="btn" disabled={busy} onClick={() => close()} title="Chiude la scheda senza far lavorare l'agente: nessun costo">
            Chiudi
          </button>
        </div>
      )}
    </div>
  );
}

function shortTarget(t: string | undefined, ws: string | null): string {
  if (!t) return "";
  let s = t;
  if (ws && s.startsWith(ws)) s = s.slice(ws.length).replace(/^\//, "") || ".";
  s = s.replace(/^.*\/data\/overseer\/[a-f0-9]+\/scratch\/?/, "scratch/");
  return s.length > 140 ? s.slice(0, 140) + "…" : s;
}

function Activities({ items, ws, live }: { items: OvItem[]; ws: string | null; live: boolean }) {
  const [open, setOpen] = useState(false);
  const shown = open ? items : items.slice(-3);
  return (
    <div className={`ov-acts ${live ? "ov-acts--live" : ""}`}>
      {items.length > 3 && (
        <button className="linklike ov-acts__more" onClick={() => setOpen(!open)}>
          {open ? "▾ comprimi" : `▸ ${items.length} azioni`}
        </button>
      )}
      {shown.map((a) => (
        <div key={a.id} className={`ov-act ${a.sub ? "ov-act--sub" : ""}`}>
          <span className="ov-act__tool">{a.sub ? "↳ " : ""}{TOOL[a.tool || ""] || a.tool}</span>
          <span className="ov-act__target">{shortTarget(a.target, ws)}</span>
        </div>
      ))}
    </div>
  );
}

function QuestionCard({ item, conv, notify, onDone }: { item: OvItem; conv: OvConv; notify: Notify; onDone: (c: OvConv) => void }) {
  const qs = item.questions || [];
  const [ans, setAns] = useState<Record<string, string | string[]>>(() => {
    const a: Record<string, string | string[]> = {};
    for (const q of qs) a[q.id] = q.multiple ? (q.recommended ? [q.recommended] : []) : q.recommended || "";
    return a;
  });
  const [other, setOther] = useState<Record<string, string>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const done = !!item.answered;
  const value = (q: OvQuestion) => {
    const o = (other[q.id] || "").trim();
    const v = ans[q.id];
    if (q.multiple) return [...((v as string[]) || []), ...(o ? [o] : [])];
    return o || (v as string) || "";
  };
  const send = async (delegate: boolean) => {
    setBusy(true);
    try {
      const answers: Json = {};
      for (const q of qs) answers[q.id] = value(q);
      onDone(await api.ovAnswer(conv.id, item.id, answers, delegate, note));
    } catch (e) {
      notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  const closeQ = useClose(conv, item, notify, onDone);
  const given = (item.answers || {}) as Record<string, unknown>;
  return (
    <div className={`ov-card ${done ? "ov-card--done" : ""}`}>
      {item.intro && <Markdown text={item.intro} />}
      {qs.map((q) => (
        <fieldset key={q.id} className="ov-q" disabled={done || busy}>
          <legend>{q.question}</legend>
          {q.why && <div className="dim small">{q.why}</div>}
          {done ? (
            <div className="ov-q__given">→ {item.closed ? "chiusa senza risposta" : Array.isArray(given[q.id]) ? (given[q.id] as string[]).join(", ") : String(given[q.id] || (item.delegated ? "decide l'agente" : "—"))}</div>
          ) : (
            <>
              <div className="ov-q__opts">
                {q.options.map((o) => {
                  const on = q.multiple ? ((ans[q.id] as string[]) || []).includes(o) : ans[q.id] === o;
                  return (
                    <label key={o} className={`ov-opt ${on ? "ov-opt--on" : ""}`}>
                      <input
                        type={q.multiple ? "checkbox" : "radio"}
                        name={`${item.id}-${q.id}`}
                        checked={on}
                        onChange={() =>
                          setAns((a) => {
                            if (!q.multiple) return { ...a, [q.id]: o };
                            const cur = (a[q.id] as string[]) || [];
                            return { ...a, [q.id]: on ? cur.filter((x) => x !== o) : [...cur, o] };
                          })
                        }
                      />
                      {o}
                      {o === q.recommended && <span className="tag ov-rec">consigliata</span>}
                    </label>
                  );
                })}
              </div>
              <input
                className="ov-q__other"
                placeholder={q.options.length ? "altro / precisazioni…" : "la tua risposta…"}
                value={other[q.id] || ""}
                onChange={(e) => setOther({ ...other, [q.id]: e.target.value })}
              />
            </>
          )}
        </fieldset>
      ))}
      {!done && (
        <div className="ov-card__actions">
          <input className="ov-card__note" placeholder="nota per l'agente (facoltativa)" value={note} onChange={(e) => setNote(e.target.value)} />
          <button className="btn btn--primary" disabled={busy} onClick={() => send(false)}>
            Invia risposte
          </button>
          <button className="btn" disabled={busy} onClick={() => send(true)} title="Le domande senza risposta le decide l'agente">
            Decidi tu il resto
          </button>
          <button className="btn" disabled={busy} onClick={() => closeQ(note)} title="Chiude le domande senza far lavorare l'agente">
            Chiudi
          </button>
        </div>
      )}
    </div>
  );
}

function Delivery({ item }: { item: OvItem }) {
  const v = item.verify;
  return (
    <div className="ov-delivery">
      <div className="ov-delivery__head">
        <span className="tag tag--ok">consegna</span>
        {v && (
          <span className={`tag ${v.verdict === "pass" ? "tag--ok" : "tag--bad"}`} title={v.summary}>
            verificatore: {v.verdict === "pass" ? "dichiarazioni confermate" : "rilievi aperti"}
          </span>
        )}
        {item.demo && (
          <a href={item.demo} target="_blank" rel="noreferrer" className="btn btn--primary btn--small">
            apri la demo ↗
          </a>
        )}
        {item.branch && <span className="dim small">branch {item.branch}</span>}
        {item.head && <span className="dim small">commit {item.head.slice(0, 8)}</span>}
        {item.spent !== undefined && <span className="dim small">speso {usd(item.spent)}</span>}
      </div>
      <Markdown text={item.summary || ""} />
      {v && v.verdict !== "pass" && (
        <div className="ov-verify ov-verify--fail">
          <div className="section-title">Il verificatore non ha accettato</div>
          {v.blocking.map((b, i) => (
            <div key={i}>✗ {b}</div>
          ))}
          {(item.answers as unknown as { finding: string; reason: string }[] | undefined)?.map((a, i) => (
            <div key={i} className="dim small">
              risposta del sovrintendente su «{a.finding}»: {a.reason}
            </div>
          ))}
        </div>
      )}
      {!!item.claims?.length && (
        <>
          <div className="section-title">Cosa dichiara (controllato dal verificatore)</div>
          <ul className="plain ov-checks">
            {item.claims.map((c, i) => {
              const bad = v?.items?.find((x) => x.claim === c);
              return (
                <li key={i} className={bad ? "t-warn" : ""} title={bad?.evidence}>
                  {bad ? "?" : "✓"} {c}
                </li>
              );
            })}
          </ul>
        </>
      )}
      {!!item.checks?.length && (
        <>
          <div className="section-title">Controlli eseguiti dalla factory</div>
          <ul className="plain ov-checks small">
            {item.checks.map((c, i) => (
              <li key={i}>{c}</li>
            ))}
          </ul>
        </>
      )}
      {!!item.waivers?.length && (
        <>
          <div className="section-title">Deroghe</div>
          <ul className="plain small">
            {item.waivers.map((w, i) => (
              <li key={i} className="t-warn">
                ⚠ {w.check}: {w.reason}
              </li>
            ))}
          </ul>
        </>
      )}
      {!!item.open_points?.length && (
        <>
          <div className="section-title">Punti aperti</div>
          <ul className="plain">
            {item.open_points.map((c, i) => (
              <li key={i}>· {c}</li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function Thread({ conv, notify, setConv }: { conv: OvConv; notify: Notify; setConv: (c: OvConv) => void }) {
  const end = useRef<HTMLDivElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const blocks = useMemo(() => {
    const out: (OvItem | OvItem[])[] = [];
    for (const it of conv.items) {
      if (it.kind === "activity") {
        const last = out[out.length - 1];
        if (Array.isArray(last)) last.push(it);
        else out.push([it]);
      } else out.push(it);
    }
    return out;
  }, [conv.items]);
  useEffect(() => {
    if (stick.current) end.current?.scrollIntoView({ block: "end" });
  }, [conv.items.length]);
  const working = conv.status === "working" || !!conv.busy;
  return (
    <div
      className="ov-thread"
      ref={box}
      onScroll={() => {
        const b = box.current;
        if (b) stick.current = b.scrollHeight - b.scrollTop - b.clientHeight < 80;
      }}
    >
      {blocks.map((b, i) => {
        if (Array.isArray(b)) return <Activities key={`a${b[0].id}`} items={b} ws={conv.workspace} live={working && i === blocks.length - 1} />;
        const it = b;
        switch (it.kind) {
          case "user":
            if (it.auto)
              return (
                <div key={it.id} className="ov-sys" title={it.text}>
                  la factory ha chiesto all'agente di proseguire (aveva chiuso il turno senza consegnare)
                </div>
              );
            return (
              <div key={it.id} className="ov-user">
                <div className="ov-user__text">{it.text}</div>
                {it.queued && <div className="dim small">in coda: lo leggerà appena finisce il passo in corso</div>}
              </div>
            );
          case "assistant":
            return (
              <div key={it.id} className="ov-asst">
                <Markdown text={it.text || ""} />
              </div>
            );
          case "card":
            if (it.card === "plan") return <PlanCard key={it.id} item={it} conv={conv} notify={notify} onDone={setConv} />;
            if (it.card === "action") return <ActionCard key={it.id} item={it} conv={conv} notify={notify} onDone={setConv} />;
            return <QuestionCard key={it.id} item={it} conv={conv} notify={notify} onDone={setConv} />;
          case "task":
            return <TaskLine key={it.id} it={it} />;
          case "plan":
            return (
              <div key={it.id} className={`ov-sys ${it.verdict === "approve" ? "" : "t-warn"}`} title={(it.must_fix || []).map((m) => m.issue).join("\n")}>
                critico del piano (giro {it.round}): {it.verdict === "approve" ? "approvato" : `chiede ${(it.must_fix || []).length} revisioni`}
                {it.summary ? ` · ${it.summary.slice(0, 160)}` : ""}
              </div>
            );
          case "checks":
            return (
              <div key={it.id} className={`ov-sys ${it.ok ? "" : "t-bad"}`}>
                controlli della factory su {it.head?.slice(0, 8)}:{" "}
                {(it.results || []).map((r) => `${r.ok ? "✓" : "✗"} ${r.name}`).join("  ") || it.note || "nessun comando trovato"}
              </div>
            );
          case "verify":
            return (
              <div key={it.id} className="ov-verify ov-verify--fail">
                verificatore (giro {it.round}): consegna rifiutata · {(it.blocking || []).join(" · ").slice(0, 400)}
              </div>
            );
          case "deploy":
            return it.what === "target" ? (
              <div key={it.id} className="ov-sys">
                target di installazione: <b>{it.target}</b> {it.why ? `· ${it.why}` : ""}
              </div>
            ) : (
              <div key={it.id} className={`ov-sys ${it.ok ? "" : "t-bad"}`}>
                prova di installazione di {it.head?.slice(0, 8)} ({it.mode}): {(it.steps || []).map((x) => `${x.ok ? "✓" : "✗"} ${x.name}`).join("  ")}
                {it.seconds ? ` · ${Math.round(it.seconds)} s` : ""}
              </div>
            );
          case "remote":
            return (
              <div key={it.id} className={`ov-sys ${it.code ? "t-bad" : ""}`} title={it.tail}>
                ambiente demo {it.env}: {it.what} → exit {it.code}
                {it.seconds ? ` · ${it.seconds} s` : ""}
              </div>
            );
          case "closed":
            return (
              <div key={it.id} className="ov-sys">
                scheda chiusa senza seguito{it.label ? `: ${it.label}` : ""}{it.note ? ` · ${it.note}` : ""} · l'agente lo saprà al prossimo messaggio
              </div>
            );
          case "job":
            return (
              <div key={it.id} className="ov-sys">
                azione approvata in esecuzione: {it.title}
              </div>
            );
          case "demo":
            return (
              <div key={it.id} className="ov-sys">
                demo pubblicata:{" "}
                <a href={it.url} target="_blank" rel="noreferrer">
                  {it.url}
                </a>
              </div>
            );
          case "shot":
            return (
              <a key={it.id} className="ov-shot" href={api.ovShot(conv.id, it.file || "")} target="_blank" rel="noreferrer" title={`${it.path} · ${it.width}px`}>
                <img src={api.ovShot(conv.id, it.file || "")} alt={`schermata di ${it.path}`} loading="lazy" />
                <span className="dim small">
                  {it.path} · {it.width}px
                </span>
              </a>
            );
          case "recap":
            return (
              <details key={it.id} className="ov-sys">
                <summary>
                  sessione ripresa da un riassunto ({Math.round((it.tokens || 0) / 1000)}k token di contesto non riscritti
                  {it.cost ? ` · riassunto $${Number(it.cost).toFixed(3)}` : ""})
                </summary>
                <div className="md small">{it.text}</div>
              </details>
            );
          case "delivery":
            return <Delivery key={it.id} item={it} />;
          case "turn":
            return it.turn ? <TurnCard key={it.id} t={it.turn} compact /> : null;
          case "error":
            return (
              <div key={it.id} className="ov-error" title={typeof it.detail === "string" ? it.detail : undefined}>
                {it.text}
              </div>
            );
          case "project":
            return (
              <div key={it.id} className="ov-sys">
                {it.created ? "nuovo progetto" : "progetto"} <b>{it.name}</b> · branch {it.branch}
              </div>
            );
          case "autonomy":
            return (
              <div key={it.id} className="ov-sys">
                autonomia: <b>{it.mode === "delegated" ? "delegata" : "guidata"}</b> {it.note ? `· ${it.note}` : ""}
              </div>
            );
          default:
            return null;
        }
      })}
      {working && <div className="ov-working asst__typing">● al lavoro…</div>}
      <div ref={end} />
    </div>
  );
}

function Report({ conv }: { conv: OvConv }) {
  const log = conv.log || [];
  const agents: Record<string, number> = {};
  const models: Record<string, number> = {};
  let commits = 0;
  for (const t of log) {
    for (const a of t.agents || []) agents[a.type] = (agents[a.type] || 0) + 1;
    for (const [m, u] of Object.entries(t.models || {})) models[m] = (models[m] || 0) + (u.cost || 0);
    commits += (t.commits || []).length;
  }
  const nAgents = Object.values(agents).reduce((a, b) => a + b, 0);
  return (
    <div>
      <div className="section-title">Resoconto</div>
      <ul className="plain small">
        <li>
          {log.length} turni · {(conv.tasks || []).length} goldfish · {nAgents} subagenti · {commits} commit
        </li>
        {Object.entries(agents).map(([t, n]) => (
          <li key={t} className="dim">
            {agentLabel(t)} × {n}
          </li>
        ))}
        {Object.entries(models).map(([m, c]) => (
          <li key={m} className="dim">
            {shortModel(m)} · {usd(c)}
          </li>
        ))}
      </ul>
    </div>
  );
}

function Goldfish({ conv }: { conv: OvConv }) {
  const ts = conv.tasks || [];
  const running = ts.filter((t) => t.status === "running").length;
  return (
    <div>
      <div className="section-title">
        Goldfish {running ? `· ${running} al lavoro` : ""} · {usd(conv.tasks_spent || 0)}
      </div>
      <ul className="plain small ov-fish">
        {ts
          .slice(-14)
          .reverse()
          .map((t) => (
            <li key={t.id} className={`ov-fish__row ov-fish--${t.status}`}>
              <a href={`#runs/${t.id}`} className="linklike">
                {t.status === "running" ? "◐" : t.status === "done" ? "●" : "✗"} {taskLabel(t.task)}
              </a>
              {t.label && <span className="dim"> {t.label.slice(0, 40)}</span>}
              {t.cost !== undefined && <span className="dim"> · {usd(t.cost)}</span>}
            </li>
          ))}
      </ul>
    </div>
  );
}

function Side({ conv, setConv, notify }: { conv: OvConv; setConv: (c: OvConv) => void; notify: Notify }) {
  const [budget, setBudget] = useState(String(conv.max_usd));
  useEffect(() => setBudget(String(conv.max_usd)), [conv.max_usd]);
  const act = async (p: Promise<OvConv>) => {
    try {
      setConv(await p);
    } catch (e) {
      notify(String((e as Error).message), "bad");
    }
  };
  const todos = conv.todos || [];
  const doneN = todos.filter((t) => t.status === "completed").length;
  return (
    <div className="ov-side">
      <dl className="kv">
        <dt>stato</dt>
        <dd className={`ov-st ov-st--${conv.status}`}>{STATUS[conv.status] || conv.status}</dd>
        <dt>speso</dt>
        <dd title={`sovrintendente ${usd(conv.spent - (conv.tasks_spent || 0))} · goldfish ${usd(conv.tasks_spent || 0)}`}>
          {usd(conv.spent)} di{" "}
          <input
            className="ov-budget"
            value={budget}
            onChange={(e) => setBudget(e.target.value)}
            onBlur={() => Number(budget) !== conv.max_usd && act(api.ovSettings(conv.id, { max_usd: Number(budget) }))}
            aria-label="budget della conversazione in dollari"
          />{" "}
          $
        </dd>
        <dt>autonomia</dt>
        <dd>
          <span className="seg">
            {(["guided", "delegated"] as const).map((m) => (
              <button
                key={m}
                className={`seg__btn ${conv.autonomy === m ? "seg__btn--on" : ""}`}
                onClick={() => conv.autonomy !== m && act(api.ovSettings(conv.id, { autonomy: m }))}
                title={m === "guided" ? "chiede prima delle scelte che cambiano il risultato" : "decide da solo, registra le decisioni, chiede solo se bloccato"}
              >
                {m === "guided" ? "guidata" : "delegata"}
              </button>
            ))}
          </span>
        </dd>
        {conv.branch && (
          <>
            <dt>branch</dt>
            <dd className="small">{conv.branch}</dd>
          </>
        )}
      </dl>
      {conv.demo && (
        <div className="ov-demo">
          <a className="btn btn--primary" href={conv.demo.url.replace(/\/$/, "") + (conv.demo.path || "/")} target="_blank" rel="noreferrer">
            apri la demo ↗
          </a>
          {conv.demo.command && (
            <button className="btn btn--small" onClick={() => act(api.ovDemoRestart(conv.id))} title={conv.demo.command}>
              riavvia
            </button>
          )}
        </div>
      )}
      {(conv.status === "working" || conv.busy) && (
        <button className="btn btn--bad ov-stop" onClick={() => act(api.ovStop(conv.id))}>
          ■ ferma
        </button>
      )}
      {!!conv.tasks?.length && <Goldfish conv={conv} />}
      {!!conv.log?.length && <Report conv={conv} />}
      {todos.length > 0 && (
        <>
          <div className="section-title">
            Piano {doneN}/{todos.length}
          </div>
          <ul className="plain ov-todos">
            {todos.map((t, i) => (
              <li key={i} className={`ov-todo ov-todo--${t.status}`}>
                {t.status === "completed" ? "●" : t.status === "in_progress" ? "◐" : "◌"} {t.content}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export default function OverseerView(props: { notify: Notify; initial: string | null; onOpen: (id: string | null) => void }) {
  const [list, setList] = useState<OvSummary[]>([]);
  const [cid, setCid] = useState<string | null>(props.initial);
  const [conv, setConv] = useState<OvConv | null>(null);
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [report, setReport] = useState<string | null>(null);
  const seq = useRef(0);
  const loading = useRef(false);

  const refreshList = useCallback(() => api.ovList().then(setList).catch(() => {}), []);
  useEffect(() => {
    refreshList();
  }, [refreshList]);

  const load = useCallback(async (id: string, full = false) => {
    if (loading.current) return;
    loading.current = true;
    try {
      const after = full ? 0 : seq.current;
      const c = await api.ovGet(id, after);
      setConv((prev) => {
        if (!prev || prev.id !== id || !c.partial) {
          seq.current = c.seq;
          return c;
        }
        // partial: keep the items we have, replace those that changed (an answered card), add the new ones
        const known = new Map(prev.items.map((x) => [x.id, x]));
        for (const x of c.items) known.set(x.id, x);
        seq.current = c.seq;
        return { ...c, items: Array.from(known.values()).sort((a, b) => a.id - b.id) };
      });
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    } finally {
      loading.current = false;
    }
  }, [props]);

  useEffect(() => {
    seq.current = 0;
    setConv(null);
    if (cid) load(cid, true);
  }, [cid]); // eslint-disable-line react-hooks/exhaustive-deps

  useLive((batch) => {
    const mine = batch.filter((e) => e.kind === "ov");
    if (!mine.length) return;
    if (cid && mine.some((e) => e.run_id === `ov-${cid}`)) {
      // a card answered elsewhere changes an old item: fetch everything when the status changes
      const st = mine[mine.length - 1].data.status as string;
      load(cid, !!conv && st !== conv.status && st !== "working");
    }
    refreshList();
  });

  const open = (id: string | null) => {
    setCid(id);
    props.onOpen(id);
  };

  const send = async () => {
    const t = text.trim();
    if (!t || sending) return;
    setSending(true);
    try {
      if (!cid) {
        const c = await api.ovNew(t);
        setText("");
        seq.current = c.seq;
        setConv(c);
        setCid(c.id);
        props.onOpen(c.id);
        refreshList();
      } else {
        const c = await api.ovSend(cid, t);
        setText("");
        seq.current = c.seq;
        setConv(c);
      }
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    } finally {
      setSending(false);
    }
  };

  const remove = async (id: string) => {
    if (!confirm("Eliminare la conversazione? Il branch del progetto resta, il resto (dev box, schermate) viene rimosso.")) return;
    try {
      await api.ovDelete(id);
      if (id === cid) open(null);
      refreshList();
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    }
  };

  const waiting = conv?.items.some((i) => i.kind === "card" && !i.answered);
  return (
    <div className="ov-grid">
      <Pane title="Conversazioni" className="ov-list">
        <button className="btn btn--primary asst__new" onClick={() => open(null)}>
          + nuova richiesta
        </button>
        <ul className="list">
          {list.map((c) => (
            <li key={c.id} className={`row ${c.id === cid ? "row--sel" : ""}`} onClick={() => open(c.id)}>
              <span className="row__main">
                <span className="row__title">{c.title}</span>
                <span className="row__sub">
                  <span className={`ov-st ov-st--${c.status}`}>{STATUS[c.status] || c.status}</span> · {usd(c.spent)} · {ago(c.updated_at)}
                </span>
              </span>
              <button
                className="linklike dim small"
                onClick={(e) => {
                  e.stopPropagation();
                  remove(c.id);
                }}
                title="elimina"
              >
                ✕
              </button>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane title={conv ? conv.title : "Chat"} className="ov-chat asst__chat" focused>
        {!cid && (
          <div className="asst__thread">
            <div className="asst__intro">
              <p className="lead">Dimmi cosa vuoi ottenere. Me ne occupo dall'inizio alla fine.</p>
              <p className="dim">
                Ti faccio le domande che servono, poi progetto, costruisco, verifico e ti consegno il lavoro con una demo funzionante. Puoi
                lasciarmi decidere («decidi tu») oppure seguire ogni scelta. Per cambiare qualcosa dopo la consegna basta scriverlo qui.
              </p>
              <div className="asst__starters">
                {STARTERS.map(([t, p]) => (
                  <button key={t} className="preset" onClick={() => setText(p)}>
                    <b>{t}</b>
                    <span className="dim small">{p}</span>
                  </button>
                ))}
              </div>
            </div>
          </div>
        )}
        {cid && conv && <Thread conv={conv} notify={props.notify} setConv={setConv} />}
        {cid && !conv && <div className="asst__thread dim">…</div>}
        {report && (
          <div className="ov-report">
            <button className="linklike small ov-report__x" onClick={() => setReport(null)} aria-label="chiudi">
              ✕
            </button>
            <pre>{report}</pre>
          </div>
        )}
        <div className="ov-quick" aria-label="comandi rapidi">
          {(
            [
              ["stato", "Stato e spesa"],
              ["errori", "Errori 24 h"],
              ["oggi", "Oggi"],
            ] as const
          ).map(([k, l]) => (
            <button
              key={k}
              className="btn btn--small"
              onClick={() =>
                api
                  .ovReport(k)
                  .then((r) => setReport(r.text))
                  .catch((e) => props.notify(String(e), "bad"))
              }
              title={`come /${k} su Telegram`}
            >
              /{k} <span className="dim">{l}</span>
            </button>
          ))}
        </div>
        <div className="asst__input">
          <textarea
            value={text}
            placeholder={!cid ? "Descrivi la tua idea o la modifica che vuoi…" : waiting ? "Rispondi alle domande qui sopra, oppure scrivi liberamente…" : "Scrivi un messaggio (anche mentre lavora: lo legge al passo successivo)…"}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                send();
              }
            }}
            rows={3}
          />
          <button className="btn btn--primary" disabled={!text.trim() || sending} onClick={send}>
            invia
          </button>
        </div>
      </Pane>
      <Pane title="Lavoro" className="ov-sidepane">
        {conv ? <Side conv={conv} setConv={setConv} notify={props.notify} /> : <div className="dim small">Lo stato del lavoro compare qui: piano, demo, budget, autonomia.</div>}
      </Pane>
    </div>
  );
}
