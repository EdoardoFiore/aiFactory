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
  if (!f || (!f.commits && !f.pr.pr && !f.detect && !f.issue)) return null;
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
      {f.issue && (
        <div className="afterrun__row">
          {f.issue.posted ? (
            <span>
              💬 <a href={f.issue.posted.url} target="_blank" rel="noreferrer">commento sulla issue #{f.issue.number}</a>
            </span>
          ) : f.issue.available ? (
            <>
              <button
                className="btn btn--small"
                disabled={busy}
                onClick={() => {
                  if (confirm(`Pubblicare questo commento sulla issue #${f.issue!.number} di ${f.issue!.owner}/${f.issue!.repo}?\n\n${f.issue!.text}`))
                    act(() => api.commentIssue(props.runId), "Commento in pubblicazione");
                }}
                title={f.issue.text}
              >
                💬 Commenta la issue #{f.issue.number}
              </button>
              <span className="dim small">pubblico su GitHub, con il link alla PR se aperta</span>
            </>
          ) : (
            <span className="dim small">Issue #{f.issue.number}: {f.issue.reason}</span>
          )}
        </div>
      )}
      {(f.preview || f.preview_plan) && (
        <div className="afterrun__row">
          {f.preview?.status === "ready" ? (
            <span>
              ▶ <a href={f.preview.url} target="_blank" rel="noreferrer">{f.preview.url}</a>
              <span className="dim small">
                {" "}
                · anteprima del branch, si spegne alle {new Date((f.preview.until || 0) * 1000).toLocaleTimeString().slice(0, 5)} (o da Monitor → Attività)
              </span>
            </span>
          ) : f.preview_plan?.available ? (
            <>
              <button
                className="btn btn--small"
                disabled={busy}
                onClick={() => act(() => api.runPreview(props.runId), "Anteprima in avvio (Monitor → Attività): il link compare qui")}
                title={`${f.preview_plan.command} (da ${f.preview_plan.source}), nella sandbox senza rete verso l'esterno, visibile solo da questo computer`}
              >
                ▶ Anteprima
              </button>
              <span className="dim small">
                <code>{f.preview_plan.command}</code> da {f.preview_plan.source}
                {f.preview?.status === "failed" && <span className="bad"> · ultima prova non riuscita: {f.preview.error}</span>}
              </span>
            </>
          ) : (
            <span className="dim small">Anteprima: {f.preview_plan?.reason}</span>
          )}
        </div>
      )}
      {f.ci && (
        <div className="afterrun__row small">
          CI su GitHub di <code>{f.ci.branch}</code>:{" "}
          <b className={f.ci.state === "success" ? "ok" : f.ci.state === "failure" ? "bad" : "dim"}>
            {{ success: "✓ passata", failure: "✕ fallita", pending: "in corso", none: "nessun workflow", timeout: "nessun esito entro il tempo" }[f.ci.state] || f.ci.state}
          </b>
          {f.ci.runs.map((r) => (
            <span key={r.id}>
              {" "}
              ·{" "}
              <a href={r.url} target="_blank" rel="noreferrer">
                {r.workflow}
              </a>{" "}
              {r.conclusion || r.status}
            </span>
          ))}
          {f.ci.state === "failure" && <span className="dim"> · Progetti → Branch → «Correggi la CI»</span>}
        </div>
      )}
      {f.branch && (f.branch.overlaps.length > 0 || f.branch.open > f.branch.limit) && (
        <div className="afterrun__row warn small">
          {f.branch.overlaps.length > 0 && (
            <span>
              ⚠ Questo branch modifica gli stessi file di {f.branch.overlaps.map((o) => `${o.branch} (${o.files.slice(0, 3).join(", ")})`).join("; ")}: unisci
              uno dei due prima, poi aggiorna l'altro.{" "}
            </span>
          )}
          {f.branch.open > f.branch.limit && <span>{f.branch.open} branch aperti nel progetto (limite {f.branch.limit}): vedi Progetti → Branch.</span>}
        </div>
      )}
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
