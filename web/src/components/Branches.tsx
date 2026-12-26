import { useEffect, useMemo, useState } from "react";
import { api, type BranchInfo, type BranchOverview, type CiOverview, type GitStatus, type Json, type Project } from "../api";
import { useJobs } from "../hooks";
import { CiBar, CiMark, GitBar, GitConfirm } from "./GitOps";

type Notify = (msg: string, tone?: string) => void;

const STATE: Record<BranchInfo["state"], [string, string, string]> = {
  default: ["principale", "brst--main", "il branch da cui partono i lavori e in cui si uniscono"],
  working: ["in lavorazione", "brst--work", "un run sta lavorando su questo branch"],
  pr: ["PR aperta", "brst--pr", "pull request aperta: da rivedere e unire su GitHub"],
  review: ["da rivedere", "brst--review", "lavoro finito e non ancora unito: apri la PR o uniscilo"],
  stale: ["fermo", "brst--stale", "non unito, fermo da tempo o molto indietro rispetto al principale"],
  unfinished: ["non concluso", "brst--bad", "il run si è fermato: decidi se riprenderlo o chiuderlo"],
  superseded: ["sostituito", "brst--done", "copia di un run interrotto e poi ripreso in un altro run"],
  merged: ["unito", "brst--done", "le sue modifiche sono già nel principale: si può cancellare"],
  other: ["non della fabbrica", "brst--other", "branch creato fuori dalla fabbrica: qui solo mostrato"],
};
const ORDER: BranchInfo["state"][] = ["working", "pr", "review", "unfinished", "stale", "other", "superseded", "merged"];

function ago(ts: number) {
  const d = (Date.now() / 1000 - ts) / 86400;
  return d < 1 ? "oggi" : d < 2 ? "ieri" : `${Math.round(d)} g fa`;
}

/** The project's branches as a tree rooted at the default branch, with what to do with each. */
export function Branches(props: { project: Project; notify: Notify; openRun: (id: string) => void; reloadProjects?: () => void }) {
  const [ov, setOv] = useState<BranchOverview | null>(null);
  const [busy, setBusy] = useState(false);
  const [showDone, setShowDone] = useState(false);
  const [open, setOpen] = useState<string | null>(null);
  const [gst, setGst] = useState<GitStatus | null>(null);
  const [ci, setCi] = useState<CiOverview | null>(null);
  const [op, setOp] = useState<{ op: string; args: Json } | null>(null);
  const jobs = useJobs({ project_id: props.project.id, limit: 5 });
  const refreshing = jobs.find((j) => j.kind === "branches" && j.status === "running");
  const gitRunning = jobs.find((j) => j.kind === "git" && j.status === "running");
  const load = () => {
    api.branches(props.project.id).then(setOv).catch((e) => props.notify(String(e), "bad"));
    api.gitStatus(props.project.id).then(setGst).catch(() => setGst(null));
    api.ci(props.project.id).then(setCi).catch((e) => setCi({ available: false, reason: String(e) }));
  };
  const lastCi = jobs.find((j) => j.kind === "ci");
  useEffect(() => {
    if (lastCi && lastCi.status !== "running") load();
  }, [lastCi?.id, lastCi?.status]);
  const startFix = (branch: string, run?: number) =>
    api
      .startRun({ project_id: props.project.id, pipeline: "ci-fix", inputs: { branch, ci_run: run ? String(run) : "" }, limits: {} })
      .then((r) => props.openRun(r.id))
      .catch((e) => props.notify(String(e), "bad"));
  const lastGit = jobs.find((j) => j.kind === "git");
  useEffect(() => {
    if (!lastGit || lastGit.status === "running") return;
    load();
    if (lastGit.status === "failed" && Date.now() / 1000 - (lastGit.finished || 0) < 30) props.notify(`${lastGit.title}: ${lastGit.error}`, "bad");
  }, [lastGit?.id, lastGit?.status]);
  const startSync = (branch: string) =>
    api
      .startRun({ project_id: props.project.id, pipeline: "sync-branch", inputs: { branch }, limits: {} })
      .then((r) => props.openRun(r.id))
      .catch((e) => props.notify(String(e), "bad"));
  useEffect(() => {
    setOv(null);
    load();
  }, [props.project.id]);
  const lastJob = jobs.find((j) => j.kind === "branches")?.status;
  useEffect(() => {
    if (lastJob === "done" || lastJob === "failed") load();
  }, [lastJob]);

  const rows = useMemo(() => (ov ? tree(ov, showDone) : []), [ov, showDone]);
  if (!ov) return <p className="dim">Lettura dei branch…</p>;
  if (!ov.git) return <p className="dim">{ov.warnings.join(" ")}</p>;
  const cleanup = ov.branches.filter((b) => b.action === "delete");
  const hidden = ov.branches.filter((b) => b.state === "merged" || b.state === "superseded").length;

  const del = async (names: string[], what: string) => {
    const onOrigin = ov.branches.filter((b) => names.includes(b.name) && b.on_origin).length;
    if (!confirm(`Cancellare ${what}?\n\n${names.join("\n")}\n\nSi cancellano i branch locali; il comando per ripristinarli resta nel messaggio.`)) return;
    const remote = onOrigin > 0 && confirm(`${onOrigin} di questi branch esistono anche su origin. Cancellarli anche lì (git push --delete)?`);
    setBusy(true);
    try {
      const r = await api.deleteBranches(props.project.id, names, remote);
      const err = r.errors.map((e) => `${e.branch}: ${e.error}`).join("; ");
      props.notify(
        `${r.deleted.length} branch cancellati${r.deleted.some((d) => d.remote_deleted) ? " (anche su origin)" : ""}` +
          (r.deleted.length ? ` · per ripristinare: ${r.deleted.map((d) => d.restore).join(" ; ")}` : "") +
          (err ? ` · non cancellati: ${err}` : ""),
        err ? "bad" : "ok",
      );
      load();
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="branches">
      <GitBar project={props.project} status={gst} busy={!!gitRunning} notify={props.notify} onOp={(o, a) => setOp({ op: o, args: a })} onSaved={() => { load(); props.reloadProjects?.(); }} />
      {gst?.github && <CiBar project={props.project} ci={ci} notify={props.notify} onFix={startFix} onSaved={() => props.reloadProjects?.()} />}
      {gitRunning && <div className="small dim">⏳ {gitRunning.title}{gitRunning.step ? ` · ${gitRunning.step}` : ""}</div>}
      {op && <GitConfirm project={props.project} op={op.op} args={op.args} notify={props.notify} onClose={() => setOp(null)} />}
      <div className="branches__head">
        <span>
          principale <code>{ov.default}</code> · <b>{ov.counts?.open ?? 0}</b> branch aperti
          <span className="dim"> (limite {ov.rules?.max_open})</span>
          {cleanup.length > 0 && <span> · {cleanup.length} da ripulire</span>}
        </span>
        <span className="actions">
          <button
            className="btn btn--small"
            disabled={!!refreshing}
            onClick={() =>
              api
                .refreshBranches(props.project.id)
                .then(() => props.notify("Aggiornamento da origin e dalle PR su GitHub (Monitor → Attività)", "ok"))
                .catch((e) => props.notify(String(e), "bad"))
            }
            title="git fetch --prune da origin, poi lo stato delle pull request su GitHub: così i branch uniti risultano uniti"
          >
            {refreshing ? "Aggiorno…" : "Aggiorna da origin"}
          </button>
          {cleanup.length > 0 && (
            <button className="btn btn--small" disabled={busy} onClick={() => del(cleanup.map((b) => b.name), `${cleanup.length} branch già uniti o sostituiti`)}>
              Ripulisci ({cleanup.length})
            </button>
          )}
        </span>
      </div>
      {ov.warnings.length > 0 && (
        <ul className="branches__warn">
          {ov.warnings.map((w) => (
            <li key={w} className="warn small">
              ⚠ {w}
            </li>
          ))}
        </ul>
      )}
      <div className="branches__tree" role="tree" aria-label={`Branch di ${props.project.name}`}>
        {rows.map(({ b, prefix }) => {
          const [label, cls, why] = STATE[b.state];
          const isOpen = open === b.name;
          return (
            <div key={b.name} role="treeitem" aria-expanded={isOpen} className={`br ${b.default ? "br--main" : ""}`}>
              <div className="br__line" onClick={() => setOpen(isOpen ? null : b.name)}>
                <span className="br__lane" aria-hidden="true">
                  {prefix}
                </span>
                <span className={`brst ${cls}`} title={why}>
                  {label}
                </span>
                <code className="br__name">{b.name}</code>
                {ci?.branches?.[b.name] && <CiMark state={ci.branches[b.name].state} title={`CI del branch: ${ci.branches[b.name].state} ${ci.branches[b.name].failed.join(", ")}`} />}
                {!b.default && (
                  <span className="br__ab small" title={`${b.ahead} commit propri, ${b.behind} commit del principale che non ha`}>
                    <span className="ok">+{b.ahead}</span> <span className="dim">−{b.behind}</span>
                  </span>
                )}
                <span className="br__title small">{b.run?.title || b.subject}</span>
                <span className="dim small br__age">{b.date ? ago(b.date) : ""}</span>
              </div>
              {(b.overlaps?.length || 0) > 0 && !isOpen && (
                <div className="br__note warn small">
                  {b.overlaps!.map((o) => `stessi file di ${o.branch} (${o.count})`).join(" · ")}
                </div>
              )}
              {isOpen && (
                <Detail
                  b={b}
                  ov={ov}
                  busy={busy || !!gitRunning}
                  openRun={props.openRun}
                  onDelete={() => del([b.name], b.name)}
                  onOp={(o, a) => setOp({ op: o, args: a })}
                  onSync={() => startSync(b.name)}
                  ciFailed={ci?.branches?.[b.name]?.state === "failure"}
                  onFixCi={() => startFix(b.name)}
                  github={!!gst?.github}
                  notify={props.notify}
                  reload={load}
                />
              )}
            </div>
          );
        })}
      </div>
      {hidden > 0 && (
        <button className="linklike small" onClick={() => setShowDone((v) => !v)}>
          {showDone ? "nascondi i branch già uniti o sostituiti" : `mostra anche ${hidden} branch già uniti o sostituiti`}
        </button>
      )}
      <p className="dim small branches__help">
        Ogni lavoro che scrive codice nasce su <code>factory/&lt;run&gt;</code> dal principale (o dal branch che continua, più rientrato
        nell'albero). Si unisce con la PR, mai in automatico. Per non accumulare branch: finisci e unisci un lavoro prima di aprirne
        altri sugli stessi file; oltre il limite un nuovo run chiede conferma; i branch senza commit vengono rimossi a fine run;
        quelli uniti si ripuliscono da qui.
      </p>
    </div>
  );
}

function Detail(props: {
  b: BranchInfo;
  ov: BranchOverview;
  busy: boolean;
  openRun: (id: string) => void;
  onDelete: () => void;
  onOp: (op: string, args: Json) => void;
  onSync: () => void;
  ciFailed: boolean;
  onFixCi: () => void;
  github: boolean;
  notify: Notify;
  reload: () => void;
}) {
  const { b } = props;
  const canDelete = b.factory && b.state !== "working" && !b.default;
  const prOpen = b.pr && b.pr.state === "open" && !b.pr.merged;
  const working = b.state === "working";
  return (
    <div className="br__detail small">
      {(b.notes || []).map((n) => (
        <div key={n}>· {n}</div>
      ))}
      {b.run && (
        <div>
          run{" "}
          <button className="linklike" onClick={() => props.openRun(b.run!.id)}>
            {b.run.id}
          </button>{" "}
          · {b.run.pipeline} · {b.run.status} · ${b.run.cost_usd}
        </div>
      )}
      {b.parent && b.parent !== props.ov.default && (
        <div>
          continua <code>{b.parent}</code> ({b.parent_ahead ?? 0} commit propri sopra di esso)
        </div>
      )}
      {b.pr && (
        <div>
          PR{" "}
          <a href={b.pr.url} target="_blank" rel="noreferrer">
            #{b.pr.number}
          </a>{" "}
          · {b.pr.merged ? "unita" : b.pr.draft ? "bozza" : b.pr.state}
        </div>
      )}
      <div className="dim">
        {b.on_origin ? "presente su origin" : "solo locale"} · ultimo commit {b.sha} di {b.author}: {b.subject}
      </div>
      {(b.overlaps || []).map((o) => (
        <div key={o.branch} className="warn">
          ⚠ modifica gli stessi file di <code>{o.branch}</code>: {o.files.join(", ")}
          {o.count > o.files.length ? ` e altri ${o.count - o.files.length}` : ""}. Unisci prima uno dei due, poi aggiorna l'altro.
        </div>
      ))}
      {(b.files_count || 0) > 0 && (
        <details>
          <summary className="dim">{b.files_count} file cambiati rispetto al principale</summary>
          <pre className="code small">{(b.files || []).join("\n")}</pre>
        </details>
      )}
      <div className="actions">
        {b.action === "pr" && b.run && !b.pr && (
          <button
            className="btn btn--small btn--primary"
            disabled={props.busy}
            onClick={() =>
              api
                .openPr(b.run!.id, false)
                .then(() => props.notify("PR in preparazione (Monitor → Attività)", "ok"))
                .catch((e) => props.notify(String(e), "bad"))
            }
          >
            🔀 Apri PR
          </button>
        )}
        {!b.default && !working && props.ciFailed && (
          <button className="btn btn--small btn--primary" disabled={props.busy} onClick={props.onFixCi} title="pipeline ci-fix sul branch: la PR si aggiorna">
            🔧 Correggi la CI
          </button>
        )}
        {!b.default && !working && (b.ahead ?? 0) > 0 && (
          <>
            {b.action === "pr" && !b.run && !b.pr && props.github && (
              <button className="btn btn--small btn--primary" disabled={props.busy} onClick={() => props.onOp("pr", { branch: b.name })}>
                🔀 Apri PR
              </button>
            )}
            {prOpen && (
              <button className="btn btn--small btn--primary" disabled={props.busy} onClick={() => props.onOp("merge_pr", { branch: b.name, number: b.pr!.number })}>
                ✔ Unisci PR #{b.pr!.number}
              </button>
            )}
            {!b.on_origin && (
              <button className="btn btn--small" disabled={props.busy} onClick={() => props.onOp("publish", { branch: b.name })} title="git push del branch, senza PR">
                ⬆ Pubblica
              </button>
            )}
            {(b.behind ?? 0) > 0 && (
              <button className="btn btn--small" disabled={props.busy} onClick={() => props.onOp("update_branch", { branch: b.name })} title={`porta i ${b.behind} commit nuovi del principale in questo branch`}>
                ⟳ Aggiorna col principale
              </button>
            )}
            {(b.behind ?? 0) > 0 && (
              <button className="btn btn--small" disabled={props.busy} onClick={props.onSync} title="pipeline sync-branch: un agente risolve i conflitti nella sandbox, i gate controllano, il branch avanza">
                🤖 Risolvi conflitti
              </button>
            )}
            <button className="btn btn--small" disabled={props.busy} onClick={() => props.onOp("merge_local", { branch: b.name })} title="merge nel principale senza pull request">
              Unisci in locale
            </button>
          </>
        )}
        {!b.default && !b.factory && (
          <button className="btn btn--small btn--bad" disabled={props.busy} onClick={() => props.onOp("delete_branch", { branch: b.name, any_branch: true })}>
            Cancella
          </button>
        )}
        {canDelete && (
          <button className={`btn btn--small ${b.state === "merged" || b.state === "superseded" ? "" : "btn--bad"}`} disabled={props.busy} onClick={props.onDelete}>
            {b.state === "merged" || b.state === "superseded" ? "Cancella" : "Chiudi senza unire"}
          </button>
        )}
      </div>
    </div>
  );
}

/** Rows of the tree: default branch first, then each branch under its parent, ordered by state. */
function tree(ov: BranchOverview, showDone: boolean) {
  const all = ov.branches.filter((b) => showDone || !(b.state === "merged" || b.state === "superseded"));
  const main = all.find((b) => b.default);
  const kids = (parent: string) =>
    all
      .filter((b) => !b.default && (b.parent || ov.default) === parent)
      .sort((a, b) => ORDER.indexOf(a.state) - ORDER.indexOf(b.state) || b.date - a.date);
  const names = new Set(all.map((b) => b.name));
  const out: { b: BranchInfo; prefix: string }[] = [];
  const walk = (parent: string, indent: string) => {
    const list = kids(parent);
    list.forEach((b, i) => {
      const last = i === list.length - 1;
      out.push({ b, prefix: indent + (last ? "└─ " : "├─ ") });
      walk(b.name, indent + (last ? "   " : "│  "));
    });
  };
  if (main) out.push({ b: main, prefix: "● " });
  walk(ov.default || "main", "");
  // branches whose parent is hidden or gone hang from the root
  for (const b of all) {
    if (!b.default && !out.some((r) => r.b.name === b.name) && !names.has(b.parent || "")) out.push({ b, prefix: "└┄ " });
  }
  return out;
}
