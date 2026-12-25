import { useEffect, useState } from "react";
import { api, usd, type Json, type Project, type SpecEntry } from "../api";

/** "Nuova feature" on a project's page: the project is chosen, one field, the recommended options. */
export function QuickFeature(props: {
  project: Project;
  notify: (msg: string, tone?: string) => void;
  onStarted: (id: string) => void;
  onMore: (inputs: Json) => void;
}) {
  const [request, setRequest] = useState("");
  const [busy, setBusy] = useState(false);
  const [specs, setSpecs] = useState<SpecEntry[]>([]);
  const [cap, setCap] = useState<number | null>(null);
  useEffect(() => {
    setSpecs([]);
    api.projectSpecs(props.project.id).then(setSpecs).catch(() => setSpecs([]));
    api
      .pipelines()
      .then((ps) => setCap(Number(ps.find((p) => p.name === "feature")?.limits?.max_usd ?? 0) || null))
      .catch(() => setCap(null));
  }, [props.project.id]);

  const start = async (inputs: Json) => {
    setBusy(true);
    try {
      const r = await api.startRun({ project_id: props.project.id, pipeline: "feature", inputs, limits: {}, simulate: false });
      props.notify(`Feature avviata: ${r.id}. Le domande arrivano nel run (e su Telegram)`, "ok");
      props.onStarted(r.id);
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };
  const ready = request.trim().length > 3;

  return (
    <div className="quickfeat">
      <div className="quickfeat__title">Nuova feature</div>
      <textarea
        rows={3}
        value={request}
        onChange={(e) => setRequest(e.target.value)}
        placeholder="Cosa sviluppare, anche in due righe: le domande per chiarire arrivano dopo"
        aria-label="Cosa sviluppare"
      />
      <div className="actions">
        <button type="button" className="btn btn--primary" disabled={!ready || busy} onClick={() => start({ request })}>
          Avvia feature
        </button>
        <button
          type="button"
          className="btn"
          disabled={!ready || busy}
          onClick={() => start({ request, plan_only: true })}
          title="Domande, spec, piano e tracciabilità; ti fermi al piano approvato e il branch contiene solo specs/"
        >
          Solo progettazione
        </button>
        <button type="button" className="linklike small" onClick={() => props.onMore({ request })}>
          altre opzioni…
        </button>
        {cap && <span className="dim small">spesa massima {usd(cap)} · intervista, spec, piano da approvare, branch factory/…</span>}
      </div>
      {specs.length > 0 && (
        <details className="small" open={specs.some((s) => s.tasks_open > 0)}>
          <summary>Spec del progetto ({specs.length})</summary>
          <ul className="quickfeat__specs">
            {specs.map((s) => (
              <li key={`${s.dir}${s.branch}`}>
                <code>{s.dir}</code> {s.title}
                <span className="dim">
                  {" "}
                  · {s.tasks_done}/{s.tasks_open + s.tasks_done} task{s.branch ? ` · su ${s.branch}` : ""}
                </span>{" "}
                {s.tasks_open > 0 && (
                  <button
                    type="button"
                    className="btn btn--small"
                    disabled={busy}
                    title="Costruisce la spec così com'è: niente intervista, parte dal suo branch se non è ancora su quello principale"
                    onClick={() =>
                      start({ request: `Implementa la specifica ${s.dir}: ${s.title}`, spec: s.dir, interview: false, ...(s.branch ? { base: s.branch } : {}) })
                    }
                  >
                    Costruisci
                  </button>
                )}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}
