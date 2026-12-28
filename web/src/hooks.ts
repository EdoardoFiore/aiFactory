import { useEffect, useRef, useState } from "react";
import { api, eventsUrl, type FactoryEvent, type Job } from "./api";

/* One SSE connection for the whole page (browsers allow ~6 HTTP/1.1 connections per host,
   so a stream per pane would starve the other requests). Views subscribe to it. */
type Listener = (batch: FactoryEvent[]) => void;
const listeners = new Set<Listener>();
let source: EventSource | null = null;
let lastId = 0;
let pending: FactoryEvent[] = [];
let flushTimer: number | undefined;

function ensureStream() {
  if (source) return;
  source = new EventSource(eventsUrl(null, lastId));
  source.onmessage = (m) => {
    const e = JSON.parse(m.data) as FactoryEvent;
    if (e.id) {
      // id 0: a live-only notice (state changed, fetch it), never replayed
      if (e.id <= lastId) return;
      lastId = e.id;
    }
    pending.push(e);
    if (flushTimer === undefined) {
      flushTimer = window.setTimeout(() => {
        const batch = pending;
        pending = [];
        flushTimer = undefined;
        listeners.forEach((l) => l(batch));
      }, 100);
    }
  };
  source.onerror = () => {
    source?.close();
    source = null;
    window.setTimeout(ensureStream, 2000);
  };
}

export function useLive(listener: Listener) {
  const saved = useRef(listener);
  saved.current = listener;
  useEffect(() => {
    ensureStream();
    const l: Listener = (b) => saved.current(b);
    listeners.add(l);
    return () => {
      listeners.delete(l);
    };
  }, []);
}

/** Events of one run: REST backlog, then live events from the shared stream. */
export function useRunEvents(runId: string | null, cap = 1500): FactoryEvent[] {
  const [events, setEvents] = useState<FactoryEvent[]>([]);
  const maxId = useRef(0);
  const current = useRef<string | null>(null);

  useEffect(() => {
    current.current = runId;
    setEvents([]);
    maxId.current = 0;
    if (!runId) return;
    let alive = true;
    api
      .runEvents(runId)
      .then((backlog) => {
        if (!alive) return;
        setEvents((live) => {
          const merged = backlog.concat(live.filter((e) => e.id > (backlog[backlog.length - 1]?.id || 0)));
          maxId.current = merged.length ? merged[merged.length - 1].id : 0;
          return merged.slice(-cap);
        });
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [runId, cap]);

  useLive((batch) => {
    // portal-wide events (run_id null: jobs, settings) belong to the Monitor, not to a run's log
    if (!current.current) return;
    const mine = batch.filter((e) => e.run_id === current.current && e.id > maxId.current);
    if (!mine.length) return;
    maxId.current = mine[mine.length - 1].id;
    setEvents((prev) => {
      const next = prev.concat(mine);
      return next.length > cap ? next.slice(next.length - cap) : next;
    });
  });

  return events;
}

export function useInterval(fn: () => void, ms: number, deps: unknown[] = []) {
  const saved = useRef(fn);
  saved.current = fn;
  useEffect(() => {
    saved.current();
    const t = window.setInterval(() => saved.current(), ms);
    return () => clearInterval(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [ms, ...deps]);
}

export function isTyping(e: KeyboardEvent): boolean {
  const t = e.target as HTMLElement | null;
  if (!t) return false;
  const tag = t.tagName;
  return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || t.isContentEditable;
}

/** Keyboard shortcuts that ignore keystrokes typed into form fields. */
export function useKeys(handler: (e: KeyboardEvent) => void, deps: unknown[]) {
  const saved = useRef(handler);
  saved.current = handler;
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      if (isTyping(e) && e.key !== "Escape") return;
      if (document.querySelector(".modal")) return; // an open modal owns the keyboard
      saved.current(e);
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
}

/** Background activities of the portal (clones, sandbox preparation…), kept live by `job` events.
    With an id, the full record of that job, refreshed while it runs. */
export function useJobs(q: { project_id?: string; limit?: number } = {}): Job[] {
  const [jobs, setJobs] = useState<Job[]>([]);
  const key = JSON.stringify(q);
  const load = () => api.jobs(q).then(setJobs).catch(() => undefined);
  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);
  useLive((batch) => {
    if (batch.some((e) => e.kind === "job")) load();
  });
  return jobs;
}

export function useJob(id: string | null): Job | null {
  const [job, setJob] = useState<Job | null>(null);
  useEffect(() => {
    setJob(null);
    if (id) api.job(id).then(setJob).catch(() => setJob(null));
  }, [id]);
  useLive((batch) => {
    if (id && batch.some((e) => e.kind === "job" && e.data.id === id)) api.job(id).then(setJob).catch(() => undefined);
  });
  return job;
}

/** `patch` merged into `base` (objects recursively, everything else replaced): the shape the server
 * gives back after saving a partial update, used to show a change at once. */
export function deepMerge<T>(base: T, patch: unknown): T {
  if (!patch || typeof patch !== "object" || Array.isArray(patch) || !base || typeof base !== "object") return patch as T;
  const out: Record<string, unknown> = { ...(base as Record<string, unknown>) };
  for (const [k, v] of Object.entries(patch as Record<string, unknown>)) out[k] = deepMerge(out[k], v);
  return out as T;
}
