import DOMPurify from "dompurify";
import { marked } from "marked";
import { useEffect, useMemo, useRef, type ReactNode } from "react";

export function Pane(props: {
  title: ReactNode;
  focused?: boolean;
  onFocus?: () => void;
  right?: ReactNode;
  className?: string;
  children: ReactNode;
  hotkey?: string;
}) {
  return (
    <section
      className={`pane ${props.focused ? "pane--focus" : ""} ${props.className || ""}`}
      onMouseDown={props.onFocus}
    >
      <header className="pane__title">
        {props.hotkey && <kbd className="pane__key">{props.hotkey}</kbd>}
        <span>{props.title}</span>
        {props.right && <span className="pane__right">{props.right}</span>}
      </header>
      <div className="pane__body">{props.children}</div>
    </section>
  );
}

const GLYPH: Record<string, string> = {
  queued: "◌",
  pending: "◌",
  running: "◐",
  waiting: "⏸",
  done: "●",
  skipped: "○",
  reused: "↺",
  failed: "✕",
  cancelled: "■",
  budget_exceeded: "$",
  interrupted: "↯",
};

export function Status({ s, label = false }: { s: string; label?: boolean }) {
  return (
    <span className={`st st--${s}`} title={s}>
      <span className="st__g">{GLYPH[s] || "?"}</span>
      {label && <span className="st__label">{s.replace("_", " ")}</span>}
    </span>
  );
}

/** Fixed-width bar, characters only, so it aligns like a terminal. */
export function Bar(props: { value: number; max: number; width?: number; relative?: boolean }) {
  const { value, max, width = 10, relative = false } = props;
  const ratio = max > 0 ? Math.min(1, value / max) : 0;
  const full = Math.round(ratio * width);
  // a bar against a limit warms up near the limit; a bar relative to siblings stays neutral
  const tone = relative ? "" : ratio >= 0.9 ? "bar--hot" : ratio >= 0.7 ? "bar--warm" : "";
  return (
    <span className={`bar ${tone}`} aria-label={`${Math.round(ratio * 100)}%`}>
      <span className="bar__fill">{"█".repeat(full)}</span>
      <span className="bar__rest">{"░".repeat(width - full)}</span>
    </span>
  );
}

export function Markdown({ text }: { text: string }) {
  const html = useMemo(() => DOMPurify.sanitize(marked.parse(text || "", { async: false }) as string), [text]);
  return <div className="md" dangerouslySetInnerHTML={{ __html: html }} />;
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="empty">{children}</div>;
}

export function Kbd({ children }: { children: ReactNode }) {
  return <kbd className="kbd">{children}</kbd>;
}

export function ArtifactView({ name, text }: { name: string; text: string }) {
  if (name.endsWith(".md")) return <Markdown text={text} />;
  let pretty = text;
  if (name.endsWith(".json")) {
    try {
      pretty = JSON.stringify(JSON.parse(text), null, 2);
    } catch {
      /* keep raw */
    }
  }
  return <pre className="code">{pretty}</pre>;
}

/** A decision that needs focus: full content, actions at the bottom, Esc closes; `keys` maps a letter to an
 * action (ignored while typing in a field). */
export function Modal(props: {
  title: ReactNode;
  onClose: () => void;
  children: ReactNode;
  actions?: ReactNode;
  keys?: Record<string, () => void>;
}) {
  const box = useRef<HTMLDivElement>(null);
  const { onClose, keys } = props;
  useEffect(() => {
    box.current?.focus();
    const on = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
        return;
      }
      const t = e.target as HTMLElement | null;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable)) return;
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const fn = keys?.[e.key.toLowerCase()];
      if (fn) {
        e.preventDefault();
        fn();
      }
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, [onClose, keys]);
  return (
    <div className="modal" role="dialog" aria-modal="true" onMouseDown={(e) => e.target === e.currentTarget && onClose()}>
      <div className="modal__box" ref={box} tabIndex={-1}>
        <header className="modal__title">
          <span>{props.title}</span>
          <button className="linklike small" onClick={onClose} aria-label="Chiudi">
            <kbd className="kbd">esc</kbd> chiudi
          </button>
        </header>
        <div className="modal__body">{props.children}</div>
        {props.actions && <footer className="modal__actions">{props.actions}</footer>}
      </div>
    </div>
  );
}
