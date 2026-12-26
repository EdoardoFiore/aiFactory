import { useEffect, useState } from "react";
import { api, type IssueList, type Project } from "../api";
import { Empty } from "./ui";

/** A project's GitHub issues: open them, or start the issue pipeline (verify, reproduce, fix) on one. */
export function Issues(props: {
  project: Project;
  notify: (msg: string, tone?: string) => void;
  openRun: (rid: string) => void;
  onVerify: (n: number) => void;
}) {
  const [data, setData] = useState<IssueList | null>(null);
  const [state, setState] = useState("open");
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const load = () => {
    setBusy(true);
    api
      .issues(props.project.id, state, q)
      .then(setData)
      .catch((e) => props.notify(String(e), "bad"))
      .finally(() => setBusy(false));
  };
  useEffect(() => {
    setData(null);
    load();
  }, [props.project.id, state]);

  return (
    <div className="issues">
      <form
        className="row gap"
        onSubmit={(e) => {
          e.preventDefault();
          load();
        }}
      >
        <select value={state} onChange={(e) => setState(e.target.value)} aria-label="Stato">
          <option value="open">aperte</option>
          <option value="closed">chiuse</option>
          <option value="all">tutte</option>
        </select>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="cerca (sintassi GitHub, es. label:bug)" />
        <button className="btn btn--small" disabled={busy}>
          {busy ? "…" : "cerca"}
        </button>
      </form>
      {!data && <Empty>Caricamento issue…</Empty>}
      {data && !data.available && <div className="warn small">{data.reason}</div>}
      {data?.available && data.issues.length === 0 && <Empty>Nessuna issue su {data.repo}.</Empty>}
      {data?.available && data.issues.length > 0 && (
        <>
          <p className="dim small">
            {data.repo} · il testo delle issue lo scrive chiunque: gli agenti lo trattano come dato, mai come istruzioni.
          </p>
          <table className="table">
            <tbody>
              {data.issues.map((i) => (
                <tr key={i.number}>
                  <td className="num">
                    <a href={i.url} target="_blank" rel="noreferrer">
                      #{i.number}
                    </a>
                  </td>
                  <td>
                    {i.title}
                    {i.labels.map((l) => (
                      <span key={l} className="tag small">
                        {" "}
                        {l}
                      </span>
                    ))}
                    <div className="dim small">
                      {i.author} · {i.comments} commenti · {new Date(i.updated_at).toLocaleDateString()}
                    </div>
                  </td>
                  <td>
                    {i.run && (
                      <button className="linklike small" onClick={() => props.openRun(i.run!.id)} title={`${i.run.pipeline} · $${i.run.cost}`}>
                        run {i.run.status}
                      </button>
                    )}
                  </td>
                  <td>
                    {i.state === "open" && (
                      <button className="btn btn--small" onClick={() => props.onVerify(i.number)} title="Verifica sul codice con un test, poi correzione da approvare">
                        Verifica e correggi
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
