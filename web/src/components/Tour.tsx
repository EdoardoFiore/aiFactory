import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import type { FactoryState, Project } from "../api";
import { ModelTag, ProviderIcon } from "./Provider";
import { Kbd, Status } from "./ui";

/* ------------------------------------------------------------------ tour engine */

export interface TourStep {
  id: string;
  hash?: string; // where to go first, e.g. "#settings/keys"
  target?: string; // CSS selector to highlight; none = centred card
  title: string;
  body: ReactNode;
  mock?: ReactNode; // illustrative example, labelled as such
  action?: { label: string; run: () => void };
}

const PAD = 6;
const CARD_W = 440;

export function Tour(props: { steps: TourStep[]; onNavigate: (hash: string) => void; onClose: () => void }) {
  const { steps } = props;
  const [i, setI] = useState(0);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const [pos, setPos] = useState<{ left: number; top: number } | null>(null);
  const card = useRef<HTMLDivElement>(null);
  const primary = useRef<HTMLButtonElement>(null);
  const step = steps[i];
  const last = i === steps.length - 1;

  const next = () => (last ? props.onClose() : setI((v) => Math.min(steps.length - 1, v + 1)));
  const prev = () => setI((v) => Math.max(0, v - 1));

  // navigate, then wait for the target to appear (views load data first)
  useEffect(() => {
    if (step.hash && location.hash !== step.hash) props.onNavigate(step.hash);
    setRect(null);
    if (!step.target) return;
    let frames = 0;
    let raf = 0;
    const find = () => {
      const el = document.querySelector(step.target!) as HTMLElement | null;
      if (el && el.getBoundingClientRect().width > 0) {
        el.scrollIntoView({ block: "nearest" });
        setRect(el.getBoundingClientRect());
        return;
      }
      if (frames++ < 90) raf = requestAnimationFrame(find);
    };
    raf = requestAnimationFrame(find);
    const onResize = () => {
      const el = document.querySelector(step.target!) as HTMLElement | null;
      if (el) setRect(el.getBoundingClientRect());
    };
    window.addEventListener("resize", onResize);
    return () => {
      cancelAnimationFrame(raf);
      window.removeEventListener("resize", onResize);
    };
  }, [i]);

  // place the card beside the highlighted area, on the side with the most room
  useLayoutEffect(() => {
    const c = card.current;
    if (!c) return;
    const vw = window.innerWidth;
    const vh = window.innerHeight;
    const w = Math.min(CARD_W, vw - 24);
    const h = c.offsetHeight;
    if (!rect) {
      setPos({ left: (vw - w) / 2, top: Math.max(12, (vh - h) / 2) });
      return;
    }
    const clampX = (x: number) => Math.min(vw - w - 12, Math.max(12, x));
    const clampY = (y: number) => Math.min(vh - h - 12, Math.max(12, y));
    const room = {
      below: vh - rect.bottom - PAD,
      above: rect.top - PAD,
      right: vw - rect.right - PAD,
      left: rect.left - PAD,
    };
    if (room.below >= h + 16) setPos({ left: clampX(rect.left), top: rect.bottom + PAD + 12 });
    else if (room.right >= w + 16) setPos({ left: rect.right + PAD + 12, top: clampY(rect.top) });
    else if (room.left >= w + 16) setPos({ left: rect.left - PAD - 12 - w, top: clampY(rect.top) });
    else if (room.above >= h + 16) setPos({ left: clampX(rect.left), top: rect.top - PAD - 12 - h });
    else setPos({ left: vw - w - 24, top: vh - h - 24 }); // big target: inside its corner
  }, [rect, i]);

  useEffect(() => {
    primary.current?.focus({ preventScroll: true });
  }, [i, pos === null]);

  // the tour owns the keyboard while open: views' shortcuts must not fire underneath
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      e.stopImmediatePropagation();
      const onButton = (e.target as HTMLElement)?.tagName === "BUTTON";
      if (e.key === "Escape") props.onClose();
      else if (e.key === "ArrowRight" || (e.key === "Enter" && !onButton)) next();
      else if (e.key === "ArrowLeft") prev();
    };
    window.addEventListener("keydown", h, true);
    return () => window.removeEventListener("keydown", h, true);
  }, [i]);

  return (
    <div className="tour" role="dialog" aria-modal="true" aria-labelledby="tour-title">
      {rect ? (
        <div
          className="tour__spot"
          style={{ left: rect.left - PAD, top: rect.top - PAD, width: rect.width + PAD * 2, height: rect.height + PAD * 2 }}
        />
      ) : (
        <div className="tour__shade" />
      )}
      <div
        ref={card}
        className="pane pane--focus tour__card"
        style={{ width: Math.min(CARD_W, window.innerWidth - 24), left: pos?.left ?? -9999, top: pos?.top ?? 0 }}
      >
        <header className="pane__title">
          <span id="tour-title">{step.title}</span>
          <span className="pane__right">
            {i + 1}/{steps.length}
          </span>
        </header>
        <div className="pane__body tour__body">
          <div className="tour__text">{step.body}</div>
          {step.mock && (
            <figure className="mock">
              <figcaption>esempio</figcaption>
              {step.mock}
            </figure>
          )}
          <div className="tour__progress" aria-hidden="true">
            {steps.map((s, k) => (
              <span key={s.id} className={k === i ? "on" : k < i ? "past" : ""} />
            ))}
          </div>
          <div className="actions">
            {i > 0 && (
              <button className="btn" onClick={prev}>
                Indietro
              </button>
            )}
            {step.action && (
              <button
                ref={primary}
                className="btn btn--primary"
                onClick={() => {
                  step.action!.run();
                  props.onClose();
                }}
              >
                {step.action.label}
              </button>
            )}
            <button ref={step.action ? undefined : primary} className={`btn ${step.action ? "" : "btn--primary"}`} onClick={next}>
              {last ? "Chiudi il tour" : "Avanti"}
            </button>
            <span className="topbar__spacer" />
            {!last && (
              <button className="linklike small" onClick={props.onClose}>
                Salta il tour
              </button>
            )}
          </div>
          <p className="dim small tour__keys">
            <Kbd>→</Kbd> avanti · <Kbd>←</Kbd> indietro · <Kbd>Esc</Kbd> chiudi. Lo riapri da <Kbd>?</Kbd>
          </p>
        </div>
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ mockups */

function Box(props: { title: string; provider?: string; note?: string }) {
  return (
    <span className="flow__box">
      {props.provider && <ProviderIcon provider={props.provider} />}
      <span>{props.title}</span>
      {props.note && <span className="dim small">{props.note}</span>}
    </span>
  );
}

export function OverseerMockup() {
  return (
    <div className="flow" aria-label="Come lavora il Sovrintendente">
      <div className="flow__row">
        <Box title="La tua idea" note="chat o Telegram" />
        <span className="flow__arrow">→</span>
        <Box title="Intervista" note="necessità del dominio, domande a round" />
        <span className="flow__arrow">→</span>
        <Box title="Piano" provider="anthropic" note="critico di altro provider" />
      </div>
      <div className="flow__row">
        <span className="flow__arrow flow__arrow--down">↓ il tuo via</span>
      </div>
      <div className="flow__row">
        <Box title="Goldfish costruttori" note="in parallelo, un branch ciascuno" />
        <span className="flow__arrow">→</span>
        <Box title="Controlli, revisioni, design" note="goldfish senza contesto" />
        <span className="flow__arrow">→</span>
        <Box title="Verifica e consegna" note="verificatore di altro provider" />
      </div>
      <div className="flow__loop dim small">↺ ogni goldfish ha un solo compito ed è un run visibile; il Sovrintendente li coordina e unisce il lavoro</div>
    </div>
  );
}

export function FlowMockup() {
  return (
    <div className="flow" aria-label="Flusso della pipeline feature">
      <div className="flow__row">
        <Box title="Piano" provider="anthropic" note="Opus" />
        <span className="flow__arrow">→</span>
        <Box title="Critica" provider="gemini" note="altro provider" />
        <span className="flow__arrow">→</span>
        <Box title="Build" provider="anthropic" note="Haiku, economico" />
      </div>
      <div className="flow__row">
        <span className="flow__arrow flow__arrow--down">↓</span>
      </div>
      <div className="flow__row">
        <Box title="4 revisori in parallelo" note="sicurezza · bug · test · stile" />
        <span className="flow__arrow">→</span>
        <Box title="Aggregatore" provider="anthropic" />
        <span className="flow__arrow">→</span>
        <Box title="Approver" provider="anthropic" />
      </div>
      <div className="flow__loop dim small">↺ se servono correzioni il lavoro torna al build, al design o al piano (max 3 giri)</div>
    </div>
  );
}

export function PipelinesMockup() {
  const rows: [string, string, string][] = [
    ["onboarding", "studia il progetto e istruisce gli agenti", "per primo, una volta per progetto"],
    ["research", "ricerca standard e soluzioni con fonti", "prima di una feature grande"],
    ["feature", "piano, codice, revisioni, commit su un branch", "per sviluppare"],
    ["code-review", "rivede un branch esistente", "prima di un merge"],
    ["security-audit", "audit completo con la skill Cloudflare", "periodicamente"],
  ];
  return (
    <table className="table mock__table">
      <tbody>
        {rows.map(([n, what, when]) => (
          <tr key={n}>
            <td>
              <code>{n}</code>
            </td>
            <td>{what}</td>
            <td className="dim">{when}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function TreeMockup() {
  const rows: [string, string, string | null, string][] = [
    ["done", "Piano", "anthropic/claude-opus-5-6", "$0.031"],
    ["done", "Critica del piano", "gemini/gemini-3.1-pro-preview", "$0.008"],
    ["done", "Build r1", "anthropic/claude-haiku-5-5", "$0.004"],
    ["running", "Revisori r1", null, ""],
    ["waiting", "Decisione umana", null, ""],
  ];
  return (
    <ul className="tree mock__tree">
      {rows.map(([st, name, model, cost]) => (
        <li key={name} className="tree__row">
          <Status s={st} />
          <span className="tree__name">{name}</span>
          <span className="tree__model">{model ? <ModelTag model={model} /> : <span className="dim">{st === "running" ? "parallel" : "human"}</span>}</span>
          <span className="tree__cost">{cost}</span>
        </li>
      ))}
    </ul>
  );
}

export function ApprovalMockup() {
  return (
    <div className="approval mock__approval">
      <div className="approval__title">Serve una decisione · plan_approval</div>
      <div className="small">Piano per: Aggiungi paginazione a list_orders · 3 task · rischi: compatibilità API</div>
      <div className="approval__actions">
        <span className="btn btn--ok btn--small">
          <Kbd>a</Kbd> Approva
        </span>
        <span className="btn btn--bad btn--small">
          <Kbd>r</Kbd> Rifiuta
        </span>
      </div>
    </div>
  );
}

export function TelegramMockup() {
  return (
    <div className="tg">
      <div className="tg__msg tg__msg--me">/pair 482913</div>
      <div className="tg__msg">Chat collegata ad aiFactory.</div>
      <div className="tg__msg">
        <b>⏸ Serve una decisione: feature · demo-shop (9aaa)</b>
        <div className="dim small">step plan_approval</div>
        <div className="tg__buttons">
          <span>✅ Approva</span>
          <span>✖ Rifiuta</span>
        </div>
      </div>
    </div>
  );
}

export function BarsMockup() {
  const data = [
    [2, 1], [0, 0], [4, 1], [3, 2], [6, 2], [1, 0], [5, 3], [7, 2], [3, 1], [8, 3],
  ];
  return (
    <svg className="mock__bars" viewBox="0 0 200 60" role="img" aria-label="Esempio di barre impilate per provider">
      {data.map(([a, g], k) => {
        const x = 6 + k * 19;
        const ha = a * 5;
        const hg = g * 5;
        return (
          <g key={k}>
            {g > 0 && <rect x={x} y={56 - hg} width="12" height={hg} fill="#338ced" />}
            {a > 0 && <rect x={x} y={56 - hg - ha - (g > 0 ? 2 : 0)} width="12" height={ha} rx="2" fill="#e76624" />}
          </g>
        );
      })}
      <line x1="0" x2="200" y1="56.5" y2="56.5" stroke="#2a3642" />
    </svg>
  );
}

/* ------------------------------------------------------------------ getting started */


export interface ChecklistItem {
  id: string;
  label: string;
  hint: string;
  done: boolean;
  optional?: boolean;
  action: { label: string; run: () => void };
  alt?: { label: string; run: () => void };
}

export function checklist(
  state: FactoryState | null,
  projects: Project[],
  convs: number,
  go: {
    hash: (h: string) => void;
    demo: () => void;
  },
): ChecklistItem[] {
  const anthropic = !!state?.keys?.["anthropic"];
  return [
    {
      id: "keys",
      label: "Collega Anthropic",
      hint: "Il Sovrintendente lavora con i modelli Claude: incolla una chiave API Anthropic. Le altre chiavi servono alle pipeline.",
      done: anthropic || !!state?.mock,
      action: { label: "Chiavi API", run: () => go.hash("#settings/keys") },
    },
    {
      id: "request",
      label: "Fai la prima richiesta nella Chat",
      hint: "Un'idea da realizzare o una modifica a un progetto: il Sovrintendente ti intervista, fa lavorare i goldfish e consegna con una demo.",
      done: convs > 0,
      action: { label: "Chat", run: () => go.hash("#chat") },
    },
    {
      id: "project",
      label: "Collega un tuo repository",
      hint: "Per lavorare su codice che hai già. Per un prodotto nuovo il Sovrintendente crea il progetto da solo.",
      done: projects.length > 0,
      optional: true,
      action: { label: "Progetti", run: () => go.hash("#work/projects") },
    },
    {
      id: "activity",
      label: "Guarda cosa è stato fatto",
      hint: "Costi per giorno, goldfish, chiamate, azioni ed errori di ogni conversazione.",
      done: false,
      optional: true,
      action: { label: "Attività", run: () => go.hash("#activity") },
    },
    {
      id: "phone",
      label: "Continua dal telefono",
      hint: "Collega Telegram: le stesse conversazioni, domande e approvazioni con i pulsanti, /stato /errori /oggi.",
      done: !!(state?.messaging?.telegram || state?.messaging?.discord),
      optional: true,
      action: { label: "Messaggistica", run: () => go.hash("#settings/messaging") },
    },
  ];
}

export function GettingStarted(props: { items: ChecklistItem[]; onTour?: () => void; compact?: boolean }) {
  const required = props.items.filter((x) => !x.optional);
  const done = required.filter((x) => x.done).length;
  return (
    <div className="start">
      <div className="start__head">
        <span>
          Primi passi <span className="dim">{done}/{required.length}</span>
        </span>
        {props.onTour && (
          <button className="linklike small" onClick={props.onTour}>
            rifai il tour guidato
          </button>
        )}
      </div>
      <ol className="start__list">
        {props.items.map((x) => (
          <li key={x.id} className={x.done ? "is-done" : ""}>
            <span className={`start__mark ${x.done ? "ok" : "dim"}`} aria-hidden="true">
              {x.done ? "●" : "○"}
            </span>
            <span className="start__main">
              <span className="start__label">
                {x.label}
                {x.optional && <span className="dim small"> · facoltativo</span>}
                {x.done && <span className="sr-only"> (fatto)</span>}
              </span>
              {!props.compact && <span className="dim small">{x.hint}</span>}
            </span>
            {!x.done && (
              <span className="start__actions">
                {x.alt && (
                  <button className="btn btn--small" onClick={x.alt.run}>
                    {x.alt.label}
                  </button>
                )}
                <button className="btn btn--small btn--primary" onClick={x.action.run}>
                  {x.action.label}
                </button>
              </span>
            )}
          </li>
        ))}
      </ol>
    </div>
  );
}
