import { useEffect, useState } from "react";
import { api, type Followups } from "../api";

/** After a run that committed to its branch: open a PR, apply the commands detected on the branch. */
export function AfterRun(props: { runId: string; reloadKey: unknown; notify: (msg: string, tone?: string) => void }) {
  const [f, setF] = useState<Followups | null>(null);
  const [draft, setDraft] = useState(false);
  const [busy, setBusy] = useState(false);
  const load = () => api.followups(props.runId).then(setF).catch(() => setF(null));
  useEffect(() => {
    setF(null);
    load();
  }, [props.runId]);
  useEffect(() => {
    const t = setTimeout(load, 300);
    return () => clearTimeout(t);
  }, [props.reloadKey]);
  if (!f || (!f.commits && !f.pr.pr && !f.detect)) return null;
  const pr = f.pr;
  const det = f.detect;
  const sug = det ? Object.entries(det.suggestions) : [];

  const act = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try {
      await fn();
      props.notify(ok, "ok");
      load();
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="afterrun">
      <div className="afterrun__title">Dopo il run</div>
      <div className="afterrun__row">
        {pr.pr ? (
          <span>
            🔀 <a href={pr.pr.url} target="_blank" rel="noreferrer">PR #{pr.pr.number}</a>
            <span className="dim"> · {pr.pr.draft ? "bozza" : pr.pr.state}</span>
          </span>
        ) : pr.available ? (
          <>
            <button
              className="btn btn--primary btn--small"
              disabled={busy}
              onClick={() => act(() => api.openPr(props.runId, draft), "PR in preparazione: push del branch e apertura su GitHub")}
              title={`Push di ${pr.branch} su ${pr.owner}/${pr.repo} e PR con titolo e descrizione dell'approver. Nessun merge.`}
            >
              🔀 Apri PR su GitHub
            </button>
            <label className="small">
              <input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} /> bozza
            </label>
            <span className="dim small">
              {pr.commits} commit · «{pr.title}» → {pr.owner}/{pr.repo}
            </span>
          </>
        ) : (
          <span className="dim small">PR: {pr.reason}</span>
        )}
      </div>
      {pr.available && pr.body && (
        <details className="small">
          <summary className="dim">descrizione della PR</summary>
          <pre className="code small">{pr.body}</pre>
        </details>
      )}
      {det && sug.length > 0 && (
        <div className="afterrun__row afterrun__det">
          <span>
            ⚙ {det.applied ? "Comandi applicati al progetto" : "Comandi rilevati dal branch"}
            {det.build_files.length > 0 && <span className="dim small"> (cambiati: {det.build_files.slice(0, 4).join(", ")})</span>}
          </span>
          <ul className="small">
            {sug.map(([k, v]) => (
              <li key={k}>
                <span className="dim">{k.replace("_command", "").replace("_", " ")}:</span>{" "}
                {k === "components" ? `${(v as unknown[]).length} componenti` : <code>{String(v)}</code>}
              </li>
            ))}
          </ul>
          {det.evidence.length > 0 && <p className="dim small">Da: {det.evidence.slice(0, 4).join("; ")}.</p>}
          {!det.applied && (
            <div className="actions">
              <button className="btn btn--small" disabled={busy} onClick={() => act(() => api.applyFollowup(props.runId, false), "Impostazioni del progetto aggiornate")}>
                Applica al progetto
              </button>
              <button
                className="btn btn--small"
                disabled={busy}
                onClick={() => act(() => api.applyFollowup(props.runId, true), "Impostazioni aggiornate, preparazione della sandbox avviata (Monitor → Attività)")}
              >
                Applica e prepara la sandbox
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
