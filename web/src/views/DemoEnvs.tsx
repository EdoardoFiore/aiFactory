import { useCallback, useEffect, useState } from "react";
import { api, type DemoEnv, type Project } from "../api";
import { Empty, Pane } from "../components/ui";

type Notify = (msg: string, tone?: string) => void;
const COMMANDS = ["install", "migrate", "start", "stop", "test", "deploy", "logs"] as const;
const BLANK: Partial<DemoEnv> = { name: "", host: "", port: 22, user: "", workdir: "/srv/aifactory", url: "", kind: "shell", mode: "declared", disposable: false, demo: false, commands: {}, snapshot: {}, max_commands: 60, timeout_s: 900, project_id: "" };

/** External demo servers reached over SSH by the factory: the key is generated here, the server's fingerprint
 * confirmed and pinned, the agents only ask the factory to sync and run declared commands. */
export default function DemoEnvsPane({ notify }: { notify: Notify }) {
  const [envs, setEnvs] = useState<DemoEnv[]>([]);
  const [projects, setProjects] = useState<Project[]>([]);
  const [sel, setSel] = useState<string | null>(null);
  const [form, setForm] = useState<Partial<DemoEnv>>(BLANK);
  const [fps, setFps] = useState<string[] | null>(null);
  const [out, setOut] = useState("");
  const [busy, setBusy] = useState(false);
  const load = useCallback(() => {
    api.demoEnvs().then(setEnvs).catch(() => setEnvs([]));
  }, []);
  useEffect(() => {
    load();
    api.projects().then(setProjects).catch(() => setProjects([]));
  }, [load]);
  const cur = envs.find((e) => e.id === sel) || null;
  useEffect(() => {
    setForm(cur ? { ...cur } : BLANK);
    setFps(null);
    setOut("");
  }, [sel, cur?.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k: keyof DemoEnv, v: unknown) => setForm((f) => ({ ...f, [k]: v }));
  const op = async (fn: () => Promise<unknown>, ok: string) => {
    setBusy(true);
    try {
      const r = await fn();
      notify(ok, "ok");
      load();
      return r;
    } catch (e) {
      notify(String((e as Error).message), "bad");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="grid-conn">
      <Pane title="Ambienti demo" right={<button className="btn small" onClick={() => setSel(null)}>＋ nuovo</button>}>
        <p className="dim small">
          Server sacrificabili dove la factory installa e prova il prodotto via SSH (app di sistema, livello C, o una demo
          raggiungibile da fuori). La chiave la genera la factory e non la vede nessun agente; ogni comando è registrato.
        </p>
        {envs.length === 0 && <Empty>Nessun ambiente demo.</Empty>}
        <ul className="list">
          {envs.map((e) => (
            <li key={e.id} className={`row ${e.id === sel ? "row--sel" : ""}`} onClick={() => setSel(e.id)}>
              <span className="row__main">
                <span className="row__title">{e.name || e.host}</span>
                <span className="row__sub">
                  {e.user}@{e.host}:{e.port} · {e.mode === "agent" ? "shell agente" : "solo comandi dichiarati"} ·{" "}
                  {e.key && e.pinned ? "pronto" : !e.key ? "chiave da generare" : "impronta da confermare"}
                </span>
              </span>
            </li>
          ))}
        </ul>
      </Pane>
      <Pane title={cur ? `Ambiente · ${cur.name || cur.host}` : "Nuovo ambiente demo"}>
        <form
          className="form"
          onSubmit={async (ev) => {
            ev.preventDefault();
            const r = (await op(() => api.saveDemoEnv(form), "Ambiente salvato")) as DemoEnv | undefined;
            if (r) setSel(r.id);
          }}
        >
          <div className="form-row">
            <label className="field">
              <span>nome</span> <input value={form.name || ""} onChange={(e) => set("name", e.target.value)} />
            </label>
            <label className="field">
              <span>progetto</span>
              <select value={form.project_id || ""} onChange={(e) => set("project_id", e.target.value)}>
                <option value="">tutti</option>
                {projects.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>host</span> <input value={form.host || ""} onChange={(e) => set("host", e.target.value)} placeholder="demo.esempio.it" />
            </label>
            <label className="field">
              <span>porta</span> <input type="number" value={form.port || 22} onChange={(e) => set("port", Number(e.target.value))} />
            </label>
            <label className="field">
              <span>utente</span> <input value={form.user || ""} onChange={(e) => set("user", e.target.value)} placeholder="aifactory" />
            </label>
            <label className="field">
              <span>cartella di lavoro</span> <input value={form.workdir || ""} onChange={(e) => set("workdir", e.target.value)} />
            </label>
            <label className="field">
              <span>URL pubblico</span> <input value={form.url || ""} onChange={(e) => set("url", e.target.value)} placeholder="https://demo.esempio.it" />
            </label>
            <label className="field">
              <span>modalità</span>
              <select value={form.mode} onChange={(e) => set("mode", e.target.value)}>
                <option value="declared">solo comandi dichiarati</option>
                <option value="agent">shell agente (solo server sacrificabili)</option>
              </select>
            </label>
          </div>
          <label className="small">
            <input type="checkbox" checked={!!form.demo} onChange={(e) => set("demo", e.target.checked)} /> è un ambiente demo, non di produzione
          </label>
          <label className="small">
            <input type="checkbox" checked={!!form.disposable} onChange={(e) => set("disposable", e.target.checked)} /> sacrificabile: ricreabile, senza segreti né dati veri
          </label>
          <h4 className="dim small">Comandi dichiarati (eseguiti in cartella/app sul server)</h4>
          <div className="form-row">
            {COMMANDS.map((c) => (
              <label key={c} className="field">
                <span>{c}</span>
                <input value={form.commands?.[c] || ""} onChange={(e) => set("commands", { ...(form.commands || {}), [c]: e.target.value })} placeholder={c === "deploy" ? "sh deploy/install.sh && systemctl restart app" : ""} />
              </label>
            ))}
            <label className="field">
              <span>snapshot</span> <input value={form.snapshot?.create || ""} onChange={(e) => set("snapshot", { ...(form.snapshot || {}), create: e.target.value })} placeholder="comando sul server" />
            </label>
            <label className="field">
              <span>ripristino</span> <input value={form.snapshot?.restore || ""} onChange={(e) => set("snapshot", { ...(form.snapshot || {}), restore: e.target.value })} />
            </label>
            <label className="field">
              <span>comandi per conversazione</span> <input type="number" value={form.max_commands || 60} onChange={(e) => set("max_commands", Number(e.target.value))} />
            </label>
          </div>
          <div className="row">
            <button className="btn btn--primary" disabled={busy}>
              Salva
            </button>
            {cur && (
              <button type="button" className="btn btn--bad" onClick={() => confirm("Eliminare l'ambiente e la sua chiave?") && op(() => api.deleteDemoEnv(cur.id), "Eliminato").then(() => setSel(null))}>
                Elimina
              </button>
            )}
          </div>
        </form>
        {cur && (
          <div className="envpane">
            <div className="envpane__head">
              <b>Accesso</b>
              <span className={`tag ${cur.key ? "tag--ok" : ""}`}>{cur.key ? "chiave generata" : "nessuna chiave"}</span>
              <span className={`tag ${cur.pinned ? "tag--ok" : ""}`}>{cur.pinned ? "impronta fissata" : "impronta da confermare"}</span>
            </div>
            <div className="row">
              <button type="button" className="btn" disabled={busy} onClick={() => op(() => api.demoEnvOp(cur.id, "key"), "Chiave generata")}>
                {cur.key ? "Rigenera la chiave" : "1 · Genera la chiave"}
              </button>
              <button type="button" className="btn" disabled={busy} onClick={async () => setFps(((await op(() => api.demoEnvOp(cur.id, "scan"), "Impronta letta")) as { fingerprints: string[] } | undefined)?.fingerprints || null)}>
                2 · Leggi l'impronta del server
              </button>
              <button type="button" className="btn" disabled={busy || !cur.key || !cur.pinned} onClick={async () => setOut(((await op(() => api.demoEnvOp(cur.id, "test"), "Connessione provata")) as { output: string } | undefined)?.output || "")}>
                3 · Prova la connessione
              </button>
            </div>
            {cur.public_key && (
              <div className="small">
                Aggiungi questa riga a <code>~{cur.user}/.ssh/authorized_keys</code> sul server:
                <pre className="envpane__file">restrict {cur.public_key}</pre>
              </div>
            )}
            {fps && (
              <div className="small">
                Controlla che l'impronta sia quella del tuo server (es. <code>ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub</code> sul server):
                <pre className="envpane__file">{fps.join("\n")}</pre>
                <button type="button" className="btn btn--primary" onClick={() => op(() => api.demoEnvOp(cur.id, "pin"), "Impronta confermata e fissata").then(() => setFps(null))}>
                  Conferma l'impronta
                </button>
              </div>
            )}
            {out && <pre className="envpane__file">{out}</pre>}
          </div>
        )}
      </Pane>
    </div>
  );
}
