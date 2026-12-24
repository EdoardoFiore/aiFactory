import { useEffect, useRef, useState } from "react";
import { ago, api, type GhRepo } from "../api";
import { JobCard } from "../components/Jobs";
import { useJob } from "../hooks";
import { ProviderIcon } from "../components/Provider";

type Notify = (msg: string, tone?: string) => void;
type Mode = "local" | "mine" | "search" | "url";

/** Add a project: a local repository, one of the user's GitHub repositories, a public search result or any https git URL. */
export function ImportProject(props: { notify: Notify; onAdded: (id: string) => void }) {
  const [mode, setMode] = useState<Mode>("local");
  const [gh, setGh] = useState<{ connected: boolean; user: any } | null>(null);
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [q, setQ] = useState("");
  const [repos, setRepos] = useState<GhRepo[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState("");
  const [url, setUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [jobId, setJobId] = useState<string | null>(null);
  const job = useJob(jobId);
  const announced = useRef<string>("");

  useEffect(() => {
    // a clone still running from before (another page, a reload): show it again
    api.jobs({ active: true }).then((js) => {
      const c = js.find((j) => j.kind === "clone");
      if (c) setJobId(c.id);
    }).catch(() => undefined);
    api.githubMe().then(setGh).catch(() => setGh({ connected: false, user: null }));
  }, []);

  const load = async (m: Mode, query: string) => {
    setErr("");
    setLoading(true);
    try {
      setRepos(m === "mine" ? await api.githubRepos(query) : query.trim() ? await api.githubSearch(query) : []);
    } catch (e) {
      setErr(String(e));
      setRepos(null);
    } finally {
      setLoading(false);
    }
  };
  useEffect(() => {
    setRepos(null);
    if (mode === "mine" && gh?.connected) load("mine", "");
  }, [mode, gh?.connected]);

  // when the clone ends, select the new project (the job itself is tracked by the registry)
  useEffect(() => {
    if (job?.status === "done" && announced.current !== job.id) {
      announced.current = job.id;
      if (job.result?.project_id) props.onAdded(job.result.project_id);
    }
  }, [job?.status]);

  const clone = async (source: string, nm?: string, br?: string) => {
    try {
      setJobId((await api.clone(source, nm || undefined, br || undefined)).id);
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  const addLocal = async () => {
    try {
      const np = await api.addProject(name, path);
      setName("");
      setPath("");
      props.onAdded(np.id);
      props.notify("Progetto aggiunto. Avvia l'onboarding per istruire gli agenti.", "ok");
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };

  const busy = job?.status === "running";

  return (
    <div className="import">
      <div className="section-title">Aggiungi progetto</div>
      <div className="seg" role="tablist" aria-label="Origine del progetto">
        {(
          [
            ["local", "Cartella locale"],
            ["mine", "I miei repo GitHub"],
            ["search", "Cerca su GitHub"],
            ["url", "URL git"],
          ] as [Mode, string][]
        ).map(([m, l]) => (
          <button key={m} role="tab" aria-selected={mode === m} className={`seg__btn ${mode === m ? "seg__btn--on" : ""}`} onClick={() => setMode(m)}>
            {l}
          </button>
        ))}
      </div>

      {mode === "local" && (
        <form
          className="form form--compact"
          onSubmit={(e) => {
            e.preventDefault();
            addLocal();
          }}
        >
          <label className="field">
            <span>Nome</span>
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="my-app" />
          </label>
          <label className="field">
            <span>Percorso assoluto del repository git</span>
            <input value={path} onChange={(e) => setPath(e.target.value)} placeholder="/Users/…/my-app" />
          </label>
          <button className="btn" disabled={!path}>
            Aggiungi
          </button>
        </form>
      )}

      {(mode === "mine" || mode === "search") && (
        <div className="form form--compact">
          {mode === "mine" && gh && !gh.connected && (
            <p className="small">
              GitHub non è collegato. Crea un token personale (permesso <b>Contents: read</b> sui repository che vuoi usare) e incollalo in{" "}
              <a href="#settings/keys">Impostazioni → Chiavi API → GitHub</a>.
            </p>
          )}
          {mode === "mine" && gh?.connected && (
            <p className="small dim">
              <ProviderIcon provider="github" size={12} /> collegato come <b>{gh.user?.login}</b>
            </p>
          )}
          {(mode === "search" || gh?.connected) && (
            <form
              className="keyform"
              onSubmit={(e) => {
                e.preventDefault();
                load(mode, q);
              }}
            >
              <input
                className="cell"
                value={q}
                onChange={(e) => setQ(e.target.value)}
                placeholder={mode === "mine" ? "filtra per nome" : "es. fastapi crm language:python stars:>100"}
                aria-label="Cerca repository"
              />
              <button className="btn btn--small" disabled={loading}>
                {mode === "mine" ? "Filtra" : "Cerca"}
              </button>
            </form>
          )}
          {loading && <p className="dim small">caricamento…</p>}
          {err && <p className="bad small">{err}</p>}
          {repos && repos.length === 0 && !loading && <p className="dim small">Nessun repository.</p>}
          {repos && repos.length > 0 && (
            <ul className="list repolist">
              {repos.map((r) => (
                <li key={r.full_name} className="row repolist__row">
                  <span className="row__main">
                    <span className="row__title">
                      {r.full_name} {r.private && <span className="tag">privato</span>} {r.archived && <span className="tag">archiviato</span>}
                    </span>
                    <span className="row__sub">
                      {[r.language, r.stars ? `★ ${r.stars}` : "", r.updated_at ? `aggiornato ${ago(Date.parse(r.updated_at) / 1000)} fa` : "", r.size_kb > 50000 ? `${Math.round(r.size_kb / 1024)} MB` : ""]
                        .filter(Boolean)
                        .join("  ")}
                    </span>
                    {r.description && <span className="row__sub repolist__desc">{r.description}</span>}
                  </span>
                  <button className="btn btn--small" disabled={busy} onClick={() => clone(r.full_name, r.name)}>
                    Clona
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {mode === "url" && (
        <form
          className="form form--compact"
          onSubmit={(e) => {
            e.preventDefault();
            clone(url, name, branch);
          }}
        >
          <label className="field">
            <span>Repository</span>
            <input value={url} onChange={(e) => setUrl(e.target.value)} placeholder="owner/repo oppure https://gitlab.com/gruppo/progetto.git" />
          </label>
          <div className="form-row">
            <label className="field">
              <span>Nome (facoltativo)</span>
              <input value={name} onChange={(e) => setName(e.target.value)} />
            </label>
            <label className="field">
              <span>Branch (facoltativo)</span>
              <input value={branch} onChange={(e) => setBranch(e.target.value)} placeholder="predefinito" />
            </label>
          </div>
          <button className="btn" disabled={!url.trim() || busy}>
            Clona e aggiungi
          </button>
          <p className="dim small">Solo URL https. Il token GitHub viene usato solo per github.com; per altri host il repository deve essere pubblico.</p>
        </form>
      )}

      {jobId && <JobCard id={jobId} notify={props.notify} onClose={job?.status === "running" ? undefined : () => setJobId(null)} />}
      {(mode !== "local") && (
        <p className="dim small">
          Il codice viene clonato nella cartella dati della factory. Il codice di terzi non viene mai eseguito fuori dalla sandbox Docker.
        </p>
      )}
    </div>
  );
}
