import type { ReactNode } from "react";

/* Provider identity: a simplified mark in the provider's series colour, always next to a text label
   or a title, so colour is never the only cue. Series colours follow a validated categorical order
   (dark surface #121a21): gemini, anthropic, deepseek, openrouter, openai, moonshot. */

export interface ProviderInfo {
  id: string;
  label: string;
  color: string;
}

export const PROVIDERS: Record<string, ProviderInfo> = {
  gemini: { id: "gemini", label: "Gemini", color: "#338ced" },
  anthropic: { id: "anthropic", label: "Anthropic", color: "#e76624" },
  deepseek: { id: "deepseek", label: "DeepSeek", color: "#00a888" },
  openrouter: { id: "openrouter", label: "OpenRouter", color: "#d28e05" },
  openai: { id: "openai", label: "OpenAI", color: "#e24d8b" },
  moonshot: { id: "moonshot", label: "Kimi", color: "#9887ef" },
  local: { id: "local", label: "Locale", color: "#9fc46a" },
  other: { id: "other", label: "Altro", color: "#7d8b98" },
  // non-LLM services, used in Settings only
  tavily: { id: "tavily", label: "Tavily", color: "#8fb3c9" },
  brave: { id: "brave", label: "Brave", color: "#8fb3c9" },
  telegram: { id: "telegram", label: "Telegram", color: "#2aabee" },
  discord: { id: "discord", label: "Discord", color: "#7983f5" },
  github: { id: "github", label: "GitHub", color: "#c3ccd4" },
};

/** Names of the local model servers (from /api/state): their models are shown as "Locale". */
const LOCAL = new Set<string>(["local"]);
export function setLocalServers(names: string[] | undefined): void {
  LOCAL.clear();
  LOCAL.add("local");
  for (const n of names || []) LOCAL.add(n);
}

export function providerOf(model: string | null | undefined): string {
  const m = (model || "").replace(/^mock:/, "").toLowerCase();
  const head = m.includes("/") ? m.split("/")[0] : "";
  if (LOCAL.has(head || m)) return "local"; // "<server>/<model>", or the bare server name (its default model)
  if (head === "vertex_ai" || head === "google" || head === "gemini") return "gemini";
  if (head && PROVIDERS[head]) return head;
  const rules: [string, string][] = [
    ["claude", "anthropic"],
    ["gemini", "gemini"],
    ["deepseek", "deepseek"],
    ["gpt", "openai"],
    ["kimi", "moonshot"],
    ["moonshot", "moonshot"],
  ];
  for (const [k, p] of rules) if (m.startsWith(k) || m.includes(`/${k}`)) return p;
  return "other";
}

export function isMock(model: string | null | undefined): boolean {
  return !!model && model.startsWith("mock:");
}

export function shortModel(model: string | null | undefined): string {
  return (model || "").replace(/^mock:/, "").split("/").pop() || "";
}

function Mark({ id }: { id: string }): ReactNode {
  switch (id) {
    case "anthropic":
      return (
        <g stroke="currentColor" strokeWidth="1.9" strokeLinecap="round">
          {[0, 45, 90, 135, 180, 225, 270, 315].map((a) => {
            const r = (a * Math.PI) / 180;
            return (
              <line key={a} x1={8 + Math.cos(r) * 1.6} y1={8 + Math.sin(r) * 1.6} x2={8 + Math.cos(r) * 6.6} y2={8 + Math.sin(r) * 6.6} />
            );
          })}
        </g>
      );
    case "gemini":
      return <path fill="currentColor" d="M8 .8C8.4 4.6 11.4 7.6 15.2 8 11.4 8.4 8.4 11.4 8 15.2 7.6 11.4 4.6 8.4.8 8 4.6 7.6 7.6 4.6 8 .8Z" />;
    case "deepseek":
      return (
        <g fill="currentColor">
          <path d="M1.2 8.6C1.2 5.9 3.6 4 6.7 4c2.8 0 4.9 1.5 5.5 3.7l1.9-1.9c.5 1.1.4 2.4-.3 3.3.6.8.7 1.9.4 2.8l-2-1.2C11.4 12.8 9.4 14 6.9 14 3.7 14 1.2 11.8 1.2 8.6Z" />
          <circle cx="5" cy="7.6" r="0.9" fill="#121a21" />
        </g>
      );
    case "openai":
      return (
        <g fill="none" stroke="currentColor" strokeWidth="1.5">
          <ellipse cx="8" cy="8" rx="6.4" ry="2.9" />
          <ellipse cx="8" cy="8" rx="6.4" ry="2.9" transform="rotate(60 8 8)" />
          <ellipse cx="8" cy="8" rx="6.4" ry="2.9" transform="rotate(120 8 8)" />
        </g>
      );
    case "openrouter":
      return (
        <g fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
          <path d="M1.5 8h3.2c2.2 0 2.8-4.4 5.4-4.4h3.6" />
          <path d="M4.7 8c2.2 0 2.8 4.4 5.4 4.4h3.6" />
          <path d="M11.7 1.6l2 2-2 2M11.7 10.4l2 2-2 2" />
        </g>
      );
    case "moonshot":
      return <path fill="currentColor" d="M10.6 1.4A6.8 6.8 0 1 0 14.6 11 5.6 5.6 0 0 1 10.6 1.4Z" />;
    case "telegram":
      return <path fill="currentColor" d="M1.2 7.4 14.6 2.2c.6-.2 1.1.2.9.9l-2.3 10.7c-.2.7-.6.9-1.2.5L8.6 11.8l-1.7 1.6c-.2.2-.4.3-.7.3l.3-3.5 6.3-5.7c.3-.2-.1-.4-.4-.2L4.6 9.2 1.3 8.2c-.7-.2-.7-.6-.1-.8Z" />;
    case "discord":
      return (
        <g fill="currentColor">
          <path d="M13.3 3.4A12.5 12.5 0 0 0 10.2 2.4l-.4.8a11.6 11.6 0 0 0-3.6 0l-.4-.8a12.5 12.5 0 0 0-3.1 1C.7 6.4.2 9.3.4 12.1a12.6 12.6 0 0 0 3.8 1.9l.8-1.3a8 8 0 0 1-1.3-.6l.3-.2a9 9 0 0 0 8 0l.3.2a8 8 0 0 1-1.3.6l.8 1.3a12.6 12.6 0 0 0 3.8-1.9c.3-3.3-.5-6.1-2.3-8.7Z" />
          <circle cx="5.6" cy="9.2" r="1.2" fill="#121a21" />
          <circle cx="10.4" cy="9.2" r="1.2" fill="#121a21" />
        </g>
      );
    case "github":
      return (
        <g fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
          <circle cx="4.5" cy="3.4" r="1.7" />
          <circle cx="4.5" cy="12.6" r="1.7" />
          <circle cx="11.5" cy="5.4" r="1.7" />
          <path d="M4.5 5.1v5.8M11.5 7.1c0 2.6-2.4 2.8-5.2 4.3" />
        </g>
      );
    case "tavily":
    case "brave":
      return (
        <g fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round">
          <circle cx="6.8" cy="6.8" r="4.6" />
          <path d="M10.3 10.3 14.4 14.4" />
        </g>
      );
    case "local":
      return (
        <g fill="none" stroke="currentColor" strokeWidth="1.5">
          <rect x="2" y="3" width="12" height="8" rx="1.2" />
          <path d="M5.5 14h5M8 11v3" />
        </g>
      );
    default:
      return <rect x="4" y="4" width="8" height="8" rx="1.5" fill="currentColor" />;
  }
}

export function ProviderIcon(props: { provider?: string; model?: string | null; size?: number; label?: boolean }) {
  const id = props.provider || providerOf(props.model);
  const info = PROVIDERS[id] || PROVIDERS.other;
  const mock = isMock(props.model);
  const size = props.size ?? 14;
  const title = `${info.label}${mock ? " · simulato (mock)" : ""}`;
  return (
    <span className={`prov ${mock ? "prov--mock" : ""}`} title={title} style={{ color: info.color }}>
      <svg width={size} height={size} viewBox="0 0 16 16" aria-hidden="true" focusable="false">
        <Mark id={id} />
      </svg>
      {props.label ? <span className="prov__label">{info.label}</span> : <span className="sr-only">{title}</span>}
    </span>
  );
}

/** Icon + short model name, e.g. in step rows and logs. */
export function ModelTag({ model }: { model: string | null | undefined }) {
  if (!model) return null;
  return (
    <span className="modeltag">
      <ProviderIcon model={model} />
      <span className="modeltag__name">{shortModel(model)}</span>
      {isMock(model) && <span className="modeltag__mock">sim</span>}
    </span>
  );
}
