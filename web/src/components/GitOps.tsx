import { useEffect, useState } from "react";
import { api, type CiFailure, type CiOverview, type GitPlan, type GitStatus, type Json, type Project } from "../api";

type Notify = (msg: string, tone?: string) => void;

/** Options the user can change on the confirmation, per operation (the plan is computed again on change). */
const OPTIONS: Record<string, { key: string; label: string; kind: "bool" | "choice"; choices?: [string, string][]; def?: unknown }[]> = {
  update_branch: [
    { key: "how", label: "Come", kind: "choice", choices: [["merge", "merge (aggiunge un commit, non riscrive)"], ["rebase", "rebase (riscrive i commit del branch)"]], def: "merge" },
    { key: "push", label: "Pubblica su origin (con rebase: push forzato con lease)", kind: "bool", def: undefined },
  ],
  merge_pr: [
    { key: "method", label: "Metodo", kind: "choice", choices: [["", "quello ammesso dal repository (squash se c'è)"], ["squash", "squash"], ["merge", "merge commit"], ["rebase", "rebase"]], def: "" },
    { key: "then_pull", label: "Poi aggiorna il principale locale", kind: "bool", def: true },
    { key: "then_delete", label: "Poi cancella il branch (locale e origin)", kind: "bool", def: true },
    { key: "force", label: "Unisci anche se controlli non obbligatori falliscono", kind: "bool", def: false },
  ],
  merge_local: [{ key: "push", label: "Poi pubblica il principale su origin", kind: "bool", def: false }],
  delete_branch: [{ key: "remote", label: "Cancella anche su origin", kind: "bool", def: false }],
  pr: [{ key: "draft", label: "Come bozza", kind: "bool", def: false }],
};

/** Confirmation of a git operation: the factory's plan (steps, warnings, why blocked), then the job. */
export function GitConfirm(props: { project: Project; op: string; args: Json; notify: Notify; onClose: (started: boolean) => void }) {
  const [args, setArgs] = useState<Json>(props.args);
  const [plan, setPlan] = useState<GitPlan | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setPlan(null);
    setErr(null);
    api.gitPlan(props.project.id, props.op, args).then(setPlan).catch((e) => setErr(String(e)));
  }, [props.op, JSON.stringify(args)]);
  const run = async () => {
    setBusy(true);
    try {
      await api.gitRun(props.project.id, props.op, args);
      props.notify(`${plan?.title}: in corso (Monitor → Attività)`, "ok");
      props.onClose(true);
    } catch (e) {
      props.notify(String(e), "bad");
      setBusy(false);
    }
  };
  return (
    <div className="gitconfirm" role="dialog" aria-label={plan?.title || props.op}>
      <div className="gitconfirm__head">
        <b>{plan?.title || props.op}</b>
        <button className="linklike small" onClick={() => props.onClose(false)}>
          chiudi
        </button>
      </div>
      {(OPTIONS[props.op] || []).map((o) =>
        o.kind === "bool" ? (
          <label key={o.key} className="check small">
            <input
              type="checkbox"
              checked={args[o.key] === undefined ? o.def !== false && o.def !== undefined : !!args[o.key]}
              onChange={(e) => setArgs({ ...args, [o.key]: e.target.checked })}
            />{" "}
            {o.label}
          </label>
        ) : (
          <label key={o.key} className="field small">
            <span>{o.label}</span>
            <select value={String(args[o.key] ?? o.def ?? "")} onChange={(e) => setArgs({ ...args, [o.key]: e.target.value || undefined })}>
              {o.choices!.map(([v, l]) => (
                <option key={v} value={v}>
                  {l}
                </option>
              ))}
            </select>
          </label>
        ),
      )}
      {err && <div className="bad small">{err}</div>}
      {!plan && !err && <div className="dim small">Calcolo dei passi…</div>}
      {plan && (
        <>
          <ol className="small gitsteps">
            {plan.steps.map((s) => (
              <li key={s}>{s}</li>
            ))}
          </ol>
          {plan.warnings.map((w) => (
            <div key={w} className="warn small">
              ⚠ {w}
            </div>
          ))}
          {plan.blocked && <div className="bad small">✕ {plan.blocked}</div>}
          <div className="actions">
            <button className="btn btn--small btn--primary" disabled={!!plan.blocked || busy} onClick={run}>
              Esegui
            </button>
            <button className="btn btn--small" onClick={() => props.onClose(false)}>
              Annulla
            </button>
          </div>
        </>
      )}
    </div>
  );
}

function ago(ts: number) {
  const m = (Date.now() / 1000 - ts) / 60;
  return m < 2 ? "ora" : m < 90 ? `${Math.round(m)} min fa` : m < 2880 ? `${Math.round(m / 60)} h fa` : `${Math.round(m / 1440)} g fa`;
}

/** The default branch against origin, the working copy, and the operations on them. */
export function GitBar(props: {
  project: Project;
  status: GitStatus | null;
  busy: boolean;
  notify: Notify;
  onOp: (op: string, args: Json) => void;
  onSaved: () => void;
}) {
  const st = props.status;
  const [adv, setAdv] = useState<"" | "cherry_pick" | "revert">("");
  const [sha, setSha] = useState("");
  const [onto, setOnto] = useState("");
  const saved = String(props.project.settings?.pull_before_run || "") === "true";
  const [pullBefore, setPullBefore] = useState(saved);
  useEffect(() => setPullBefore(saved), [saved, props.project.id]);
  if (!st || !st.git) return null;
  const togglePull = async () => {
    const next = !pullBefore;
    setPullBefore(next); // at once; undone if the save fails
    try {
      await api.saveProjectSettings(props.project.id, { ...props.project.settings, pull_before_run: next ? "true" : "false" });
      props.notify(next ? "Prima di ogni run il principale si aggiorna da origin (solo avanzamento)" : "I run partono dal principale locale", "ok");
      props.onSaved();
    } catch (e) {
      setPullBefore(!next);
      props.notify(String(e), "bad");
    }
  };
  return (
    <div className="gitbar">
      <div className="gitbar__line">
        <span>
          <code>{st.default}</code>{" "}
          {st.origin ? (
            st.no_remote_branch ? (
              <span className="dim">non ancora su origin</span>
            ) : st.behind || st.ahead ? (
              <>
                {st.behind ? <span className="warn">−{st.behind} da origin</span> : null}
                {st.behind && st.ahead ? " · " : ""}
                {st.ahead ? <span className="ok">+{st.ahead} non pubblicati</span> : null}
              </>
            ) : (
              <span className="ok">allineato a origin</span>
            )
          ) : (
            <span className="dim">nessun remote origin</span>
          )}
          {st.github && <span className="dim"> · {st.github}</span>}
          <span className="dim"> · controllato {st.fetched_at ? ago(st.fetched_at) : "mai"}</span>
        </span>
        <span className="actions">
          {st.origin && (
            <button className="btn btn--small btn--primary" disabled={props.busy} onClick={() => props.onOp("pull", {})} title="git fetch, poi avanza il principale solo in avanti: mai merge o sovrascritture">
              ⬇ Aggiorna dal remoto
            </button>
          )}
          <button className="btn btn--small" onClick={() => setAdv(adv ? "" : "cherry_pick")} title="copia o annulla singoli commit">
            Commit…
          </button>
        </span>
      </div>
      {(st.notes || []).map((n) => (
        <div key={n} className="warn small">
          ⚠ {n}
        </div>
      ))}
      <label className="check small">
        <input type="checkbox" checked={pullBefore} onChange={togglePull} /> aggiorna il principale da origin prima di ogni run (solo se avanza
        senza conflitti; altrimenti il run parte dal principale locale e lo segnala)
      </label>
      {adv && (
        <div className="gitbar__adv small">
          <select value={adv} onChange={(e) => setAdv(e.target.value as "cherry_pick" | "revert")}>
            <option value="cherry_pick">copia commit (cherry-pick)</option>
            <option value="revert">annulla un commit (revert, su un branch nuovo)</option>
          </select>
          <input className="cell" value={sha} onChange={(e) => setSha(e.target.value)} placeholder={adv === "revert" ? "hash del commit" : "hash dei commit, separati da spazi"} />
          {adv === "cherry_pick" && <input className="cell" value={onto} onChange={(e) => setOnto(e.target.value)} placeholder="su quale branch (vuoto = nuovo)" />}
          <button
            className="btn btn--small"
            disabled={!sha.trim()}
            onClick={() =>
              props.onOp(adv, adv === "revert" ? { commit: sha.trim() } : { commits: sha.trim().split(/[\s,]+/), onto: onto.trim() || "new" })
            }
          >
            Anteprima
          </button>
        </div>
      )}
    </div>
  );
}

const CI_MARK: Record<string, [string, string]> = {
  success: ["✓", "ok"],
  failure: ["✕", "bad"],
  pending: ["⏳", "dim"],
  none: ["–", "dim"],
};

export function CiMark(props: { state?: string; title?: string }) {
  const [m, cls] = CI_MARK[props.state || "none"] || CI_MARK.none;
  return (
    <span className={`ci-mark ${cls}`} title={props.title || `CI: ${props.state || "nessun run"}`}>
      CI {m}
    </span>
  );
}

/** The project's CI on GitHub: workflows of the default branch, why the last run failed, the fix. */
export function CiBar(props: { project: Project; ci: CiOverview | null; notify: Notify; onFix: (branch: string, run?: number) => void; onSaved: () => void }) {
  const [fail, setFail] = useState<CiFailure | null>(null);
  const [loading, setLoading] = useState<number | null>(null);
  const ci = props.ci;
  const saved = String(props.project.settings?.ci_autofix || "") === "true";
  const [autofix, setAutofix] = useState(saved);
  useEffect(() => setAutofix(saved), [saved, props.project.id]);
  if (!ci) return <div className="dim small">CI: lettura da GitHub…</div>;
  if (!ci.available) return <div className="dim small">CI: {ci.reason}</div>;
  const why = async (run: number) => {
    setLoading(run);
    try {
      setFail(await api.ciFailure(props.project.id, run));
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setLoading(null);
    }
  };
  const toggle = async () => {
    const next = !autofix;
    setAutofix(next);
    try {
      await api.saveProjectSettings(props.project.id, { ...props.project.settings, ci_autofix: next ? "true" : "false" });
      props.onSaved();
    } catch (e) {
      setAutofix(!next);
      props.notify(String(e), "bad");
    }
  };
  return (
    <div className="cibar">
      <div className="gitbar__line">
        <span>
          <CiMark state={ci.state} /> <span className="dim">CI di {ci.default} su GitHub</span>
          {(ci.workflows || []).length === 0 && <span className="dim"> · nessun workflow eseguito</span>}
        </span>
      </div>
      {(ci.workflows || []).map((w) => (
        <div key={w.workflow} className="cibar__wf small">
          <CiMark state={w.last.conclusion === "success" ? "success" : w.last.status !== "completed" ? "pending" : w.last.conclusion === "failure" ? "failure" : "none"} />{" "}
          <b>{w.workflow}</b> <span className="dim">({w.file})</span>{" "}
          <span className="cibar__hist" aria-label="ultimi run">
            {w.runs.map((r) => (
              <a key={r.id} href={r.url} target="_blank" rel="noreferrer" className={r.conclusion === "success" ? "ok" : r.conclusion === "failure" ? "bad" : "dim"} title={`${r.event} · ${r.created_at} · ${r.conclusion || r.status}`}>
                ●
              </a>
            ))}
          </span>
          {w.streak > 0 && <span className="bad"> fallisce da {w.streak} run</span>}
          {w.last.conclusion === "failure" && (
            <span className="actions">
              <button className="btn btn--small" disabled={loading === w.last.id} onClick={() => why(w.last.id)}>
                {loading === w.last.id ? "Leggo…" : "Perché?"}
              </button>
              <button className="btn btn--small btn--primary" onClick={() => props.onFix("", w.last.id)} title="pipeline ci-fix: trova la causa, la riproduce nella sandbox e la corregge">
                🔧 Correggi la CI
              </button>
            </span>
          )}
        </div>
      ))}
      {(ci.warnings || []).map((w) => (
        <div key={w} className="warn small">
          ⚠ {w}
        </div>
      ))}
      {fail && (
        <div className="cibar__fail small">
          <div className="gitconfirm__head">
            <span>
              Run{" "}
              <a href={fail.run.url} target="_blank" rel="noreferrer">
                {fail.run.id}
              </a>{" "}
              · {fail.run.workflow} · commit {fail.run.sha}
            </span>
            <button className="linklike small" onClick={() => setFail(null)}>
              chiudi
            </button>
          </div>
          {fail.failed_jobs.map((j) => (
            <details key={j.job_id} open>
              <summary>
                job <b>{j.job}</b>: {j.steps.join(", ") || "passo non indicato"}
              </summary>
              <pre className="code small">{j.log || "(log non disponibile)"}</pre>
            </details>
          ))}
        </div>
      )}
      <label className="check small">
        <input type="checkbox" checked={autofix} onChange={toggle} /> se la CI di una PR della factory fallisce, avvia da solo «Correggi la CI» (al
        massimo una volta per branch, entro i limiti di spesa)
      </label>
    </div>
  );
}
