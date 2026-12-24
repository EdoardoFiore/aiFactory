import { useEffect, useMemo, useState } from "react";
import { ago, api, type Connection, type ConnReadiness, type ConnectionsInfo, type ConnAuth, type HttpCall, type Json } from "../api";
import { Empty, Pane } from "../components/ui";

type Notify = (msg: string, tone?: string) => void;

const KIND_LABEL: Record<string, string> = { rest: "REST", odata: "OData", graphql: "GraphQL", soap: "SOAP" };
const AUTH_LABEL: Record<string, string> = {
  none: "nessuna",
  api_key: "chiave API",
  bearer: "token (Bearer)",
  basic: "utente e password",
  oauth2_client: "OAuth2 applicazione (client credentials)",
  oauth2_code: "OAuth2 utente (login nel browser)",
};
const SECRET_LABEL: Record<string, string> = {
  api_key: "Chiave API",
  token: "Token",
  password: "Password",
  client_secret: "Client secret",
};

type Draft = Omit<Connection, "secrets" | "spec_summary" | "authorized" | "token_expires_at" | "readiness"> & { isNew?: boolean };

function blank(): Draft {
  return {
    id: "",
    name: "",
    kind: "rest",
    base_url: "",
    allowed_hosts: [],
    env: "sandbox",
    allow_writes: false,
    auth: { type: "none" },
    headers: {},
    docs_url: "",
    notes: "",
    read_post_paths: [],
    spec: { source: "none", value: "" },
    rate_per_min: 30,
    timeout_s: 30,
    redact_pii: true,
    isNew: true,
  };
}

function slugify(s: string): string {
  return s
    .toLowerCase()
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-z0-9]+/g, "-")
    .replace(/^-+|-+$/g, "")
    .slice(0, 40);
}

const headersToText = (h: Record<string, string>) =>
  Object.entries(h)
    .map(([k, v]) => `${k}: ${v}`)
    .join("\n");
const textToHeaders = (t: string) =>
  Object.fromEntries(
    t
      .split("\n")
      .map((l) => l.split(/:(.*)/s))
      .filter((x) => x.length > 1 && x[0].trim())
      .map(([k, v]) => [k.trim(), (v || "").trim()]),
  );

export default function ConnectionsPane(props: { notify: Notify; onExplore: (id: string) => void }) {
  const [info, setInfo] = useState<ConnectionsInfo | null>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const reload = async (select?: string) => {
    const i = await api.connections();
    setInfo(i);
    const id = select ?? sel;
    const c = i.connections.find((x) => x.id === id) || (select === undefined ? i.connections[0] : undefined);
    if (c) {
      setSel(c.id);
      setDraft(toDraft(c));
    } else if (!i.connections.length) {
      setSel(null);
      setDraft(null);
    }
  };
  useEffect(() => {
    reload().catch((e) => props.notify(String(e), "bad"));
  }, []);
  if (!info) return <Empty>Caricamento…</Empty>;
  const current = info.connections.find((c) => c.id === sel) || null;

  return (
    <div className="grid-conn">
      <Pane title="Connessioni" right={<span className="dim">{info.connections.length}</span>}>
        <p className="lead small">
          I sistemi con cui vuoi integrarti (es. il gestionale dell'ufficio). Qui indichi solo dove si trova e come si accede:
          quali chiamate fare lo decidono gli agenti durante l'esplorazione. Le credenziali restano sul server.
        </p>
        <ul className="list">
          {info.connections.map((c) => (
            <li
              key={c.id}
              className={`row ${c.id === sel ? "row--sel" : ""}`}
              onClick={() => {
                setSel(c.id);
                setDraft(toDraft(c));
              }}
            >
              <span className="row__main">
                <span className="row__title">{c.name}</span>
                <span className="row__sub">
                  {KIND_LABEL[c.kind]} · {c.env === "production" ? <span className="warn">produzione</span> : "sandbox"}
                  {c.allow_writes && c.env === "sandbox" ? " · scritture" : " · sola lettura"}
                </span>
              </span>
            </li>
          ))}
        </ul>
        <div className="section-title">Aggiungi un sistema: che protocollo usa?</div>
        <p className="dim small">Il tipo precompila solo il modulo. Se non lo sai, scegli «API REST generica».</p>
        <div className="presets">
          {info.presets.map((p) => (
            <button
              key={p.preset}
              className="btn btn--small preset"
              onClick={() => {
                setSel(null);
                const d = { ...blank(), ...(p as unknown as Partial<Draft>), auth: { ...p.auth }, isNew: true };
                d.name = p.name || "";
                d.id = p.name ? slugify(p.name) : "";
                setDraft(d);
              }}
            >
              {p.label}
            </button>
          ))}
        </div>
      </Pane>
      {draft ? (
        <Editor
          key={(draft.isNew ? "new:" : "") + draft.id + (current?.spec_summary?.loaded_at || "")}
          draft={draft}
          current={current}
          info={info}
          notify={props.notify}
          onSaved={(id) => reload(id)}
          onDeleted={() => reload("")}
          onExplore={props.onExplore}
        />
      ) : (
        <Pane title="Dettaglio">
          <div className="lead">
            <p>Come funziona:</p>
            <ol className="steps">
              <li>Scegli il tipo di sistema nella colonna «Connessioni» (se non lo sai: «API REST generica»).</li>
              <li>Inserisci URL di base e credenziali (token, utente e password, OAuth), poi salva. Se esiste una documentazione o uno Swagger indicalo: aiuta ma non è obbligatorio.</li>
              <li>Premi «Esplora con gli agenti» e scrivi l'obiettivo, es. «leggere clienti, ordini e fatture». Gli agenti decidono da soli quali chiamate fare, leggono le risposte e proseguono, poi scrivono una guida all'integrazione con le risposte reali registrate.</li>
            </ol>
            <p className="dim small">Di default solo letture. Le scritture sono possibili solo su una connessione sandbox, con la tua approvazione per ogni chiamata.</p>
          </div>
        </Pane>
      )}
    </div>
  );
}

function toDraft(c: Connection): Draft {
  const { secrets: _s, spec_summary: _p, authorized: _a, token_expires_at: _t, readiness: _r, ...rest } = c;
  return { ...rest, auth: { ...c.auth }, isNew: false };
}

function Editor(props: {
  draft: Draft;
  current: Connection | null;
  info: ConnectionsInfo;
  notify: Notify;
  onSaved: (id: string) => void;
  onDeleted: () => void;
  onExplore: (id: string) => void;
}) {
  const [d, setD] = useState<Draft>(props.draft);
  const [hosts, setHosts] = useState(props.draft.allowed_hosts.join(", "));
  const [readPost, setReadPost] = useState(props.draft.read_post_paths.join(", "));
  const [headers, setHeaders] = useState(headersToText(props.draft.headers));
  const [busy, setBusy] = useState(false);
  const c = props.current;
  const set = (patch: Partial<Draft>) => setD({ ...d, ...patch });
  const setAuth = (patch: Partial<ConnAuth>) => setD({ ...d, auth: { ...d.auth, ...patch } });

  const save = async () => {
    setBusy(true);
    try {
      const { isNew, ...rest } = d;
      const data: Json = {
        ...rest,
        allowed_hosts: hosts.split(/[,\s]+/).filter(Boolean),
        read_post_paths: readPost.split(/[,\s]+/).filter(Boolean),
        headers: textToHeaders(headers),
      };
      const saved = isNew ? await api.createConnection(data) : await api.updateConnection(d.id, data);
      props.notify(`${saved.name}: connessione salvata`, "ok");
      props.onSaved(saved.id);
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  const tenantUsed = [d.base_url, d.auth.token_url || "", d.auth.authorize_url || ""].some((x) => x.includes("{tenant}"));

  return (
    <div className="conn-detail">
      <Pane title={d.isNew ? "Nuova connessione" : d.name} className="conn-form">
        <form
          className="form form--conn"
          onSubmit={(e) => {
            e.preventDefault();
            save();
          }}
        >
          <div className="form-row">
            <label className="field">
              <span>Nome <b className="req" title="obbligatorio per esplorare">*</b></span>
              <input
                value={d.name}
                onChange={(e) => set({ name: e.target.value, ...(d.isNew && (!d.id || d.id === slugify(d.name)) ? { id: slugify(e.target.value) } : {}) })}
                required
              />
            </label>
            <label className="field">
              <span>Id (per le pipeline)</span>
              <input value={d.id} disabled={!d.isNew} onChange={(e) => set({ id: slugify(e.target.value) })} required />
            </label>
            <label className="field">
              <span>Tipo</span>
              <select value={d.kind} onChange={(e) => set({ kind: e.target.value as Draft["kind"] })}>
                {props.info.kinds.map((k) => (
                  <option key={k} value={k}>
                    {KIND_LABEL[k] || k}
                  </option>
                ))}
              </select>
            </label>
          </div>
          <label className="field">
            <span>URL base <b className="req" title="obbligatorio per esplorare">*</b></span>
            <input value={d.base_url} onChange={(e) => set({ base_url: e.target.value })} placeholder="https://…" required spellCheck={false} />
          </label>
          {d.base_url.includes("{") && <div className="warn small">Sostituisci i segnaposto tra graffe nell'URL base, es. {"{environment}"}.</div>}

          <div className="section-title">Ambiente e regole</div>
          <div className="seg" role="radiogroup" aria-label="Ambiente">
            {(["sandbox", "production"] as const).map((v) => (
              <button
                type="button"
                key={v}
                role="radio"
                aria-checked={d.env === v}
                className={`seg__btn ${d.env === v ? "seg__btn--on" : ""}`}
                onClick={() => set({ env: v, ...(v === "production" ? { allow_writes: false } : {}) })}
              >
                {v === "sandbox" ? "sandbox / test" : "produzione"}
              </button>
            ))}
          </div>
          <label className="field field--check">
            <input type="checkbox" checked={d.allow_writes} disabled={d.env === "production"} onChange={(e) => set({ allow_writes: e.target.checked })} />
            <span>
              Permetti scritture di prova (POST, PUT, PATCH, DELETE)
              <span className="dim small">
                {" "}
                · solo su sandbox, solo nei run che lo chiedono, e ogni chiamata aspetta la tua approvazione
              </span>
            </span>
          </label>
          <div className="form-row">
            <label className="field">
              <span>Host consentiti (oltre a quello dell'URL base)</span>
              <input value={hosts} onChange={(e) => setHosts(e.target.value)} placeholder="es. *.sharepoint.com" spellCheck={false} />
            </label>
            <label className="field">
              <span>POST che sono letture</span>
              <input value={readPost} onChange={(e) => setReadPost(e.target.value)} placeholder="es. /search/query, /$batch" spellCheck={false} />
            </label>
          </div>
          <div className="form-row">
            <label className="field">
              <span>Chiamate al minuto</span>
              <input type="number" min={1} max={600} value={d.rate_per_min} onChange={(e) => set({ rate_per_min: Number(e.target.value) })} />
            </label>
            <label className="field">
              <span>Timeout (s)</span>
              <input type="number" min={3} max={120} value={d.timeout_s} onChange={(e) => set({ timeout_s: Number(e.target.value) })} />
            </label>
          </div>
          <label className="field field--check">
            <input type="checkbox" checked={d.redact_pii} onChange={(e) => set({ redact_pii: e.target.checked })} />
            <span>
              Oscura dati personali nelle risposte <span className="dim small">· email, telefoni, IBAN, codici fiscali, carte</span>
            </span>
          </label>

          <div className="section-title">Autenticazione</div>
          <label className="field">
            <span>Metodo</span>
            <select value={d.auth.type} onChange={(e) => setD({ ...d, auth: { ...d.auth, type: e.target.value as ConnAuth["type"] } })}>
              {props.info.auth_types.map((a) => (
                <option key={a} value={a}>
                  {AUTH_LABEL[a] || a}
                </option>
              ))}
            </select>
          </label>
          {d.auth.type === "api_key" && (
            <div className="form-row">
              <label className="field">
                <span>Dove</span>
                <select value={d.auth.in || "header"} onChange={(e) => setAuth({ in: e.target.value as "header" | "query" })}>
                  <option value="header">header</option>
                  <option value="query">parametro della query</option>
                </select>
              </label>
              <label className="field">
                <span>{d.auth.in === "query" ? "Nome del parametro" : "Nome dell'header"} <b className="req" title="obbligatorio per esplorare">*</b></span>
                <input
                  value={(d.auth.in === "query" ? d.auth.param : d.auth.header) || ""}
                  placeholder={d.auth.in === "query" ? "api_key" : "X-API-Key"}
                  onChange={(e) => setAuth(d.auth.in === "query" ? { param: e.target.value } : { header: e.target.value })}
                />
              </label>
              {d.auth.in !== "query" && (
                <label className="field">
                  <span>Prefisso</span>
                  <input value={d.auth.prefix || ""} placeholder="es. ApiKey " onChange={(e) => setAuth({ prefix: e.target.value })} />
                </label>
              )}
            </div>
          )}
          {d.auth.type === "basic" && (
            <label className="field">
              <span>Utente <b className="req" title="obbligatorio per esplorare">*</b></span>
              <input value={d.auth.username || ""} onChange={(e) => setAuth({ username: e.target.value })} autoComplete="off" />
            </label>
          )}
          {(d.auth.type === "oauth2_client" || d.auth.type === "oauth2_code") && (
            <>
              {d.auth.type === "oauth2_code" && (
                <label className="field">
                  <span>URL di autorizzazione <b className="req" title="obbligatorio per esplorare">*</b></span>
                  <input value={d.auth.authorize_url || ""} onChange={(e) => setAuth({ authorize_url: e.target.value })} spellCheck={false} />
                </label>
              )}
              <label className="field">
                <span>URL del token <b className="req" title="obbligatorio per esplorare">*</b></span>
                <input value={d.auth.token_url || ""} onChange={(e) => setAuth({ token_url: e.target.value })} spellCheck={false} />
              </label>
              <div className="form-row">
                <label className="field">
                  <span>Client id <b className="req" title="obbligatorio per esplorare">*</b></span>
                  <input value={d.auth.client_id || ""} onChange={(e) => setAuth({ client_id: e.target.value })} spellCheck={false} />
                </label>
                {tenantUsed && (
                  <label className="field">
                    <span>Tenant</span>
                    <input value={d.auth.tenant || ""} placeholder="id o dominio del tenant" onChange={(e) => setAuth({ tenant: e.target.value })} spellCheck={false} />
                  </label>
                )}
              </div>
              <label className="field">
                <span>Scope (permessi richiesti, separati da spazi)</span>
                <input value={d.auth.scopes || ""} onChange={(e) => setAuth({ scopes: e.target.value })} spellCheck={false} />
              </label>
              {d.auth.type === "oauth2_code" && (
                <p className="small">
                  Redirect URI da registrare nell'app: <code className="copyable">{props.info.redirect_uri}</code>
                  <span className="dim"> · cambia indirizzo in Impostazioni → Generale se apri il pannello da un altro URL</span>
                </p>
              )}
            </>
          )}

          <div className="section-title">Per gli agenti</div>
          <label className="field">
            <span>Documentazione (URL)</span>
            <input value={d.docs_url} onChange={(e) => set({ docs_url: e.target.value })} spellCheck={false} />
          </label>
          <label className="field">
            <span>Note: cos'è questo sistema, cosa non toccare, dati di test disponibili</span>
            <textarea rows={3} value={d.notes} onChange={(e) => set({ notes: e.target.value })} />
          </label>
          <label className="field">
            <span>Header fissi (uno per riga, «Nome: valore»; niente credenziali)</span>
            <textarea rows={2} value={headers} onChange={(e) => setHeaders(e.target.value)} spellCheck={false} placeholder="Accept-Language: it-IT" />
          </label>
          <label className="field">
            <span>Descrizione dell'API (percorso o URL: OpenAPI, $metadata, ?wsdl, Postman)</span>
            <input
              value={d.spec.value}
              onChange={(e) => set({ spec: { source: e.target.value ? "url" : "none", value: e.target.value } })}
              placeholder="es. /openapi.json oppure $metadata"
              spellCheck={false}
            />
          </label>

          <p className="dim small">
            <b className="req">*</b> obbligatorio per avviare l'esplorazione. Le credenziali (token, password, chiave, client secret) si salvano
            dopo, nel riquadro «Credenziali e prove».
          </p>
          <div className="actions">
            <button className="btn btn--primary" disabled={busy}>
              {d.isNew ? "Crea connessione" : "Salva modifiche"}
            </button>
            {!d.isNew && (
              <>
                <button
                  type="button"
                  className="btn"
                  disabled={!!c && !c.readiness.ok}
                  title={c && !c.readiness.ok ? "Manca: " + c.readiness.items.filter((i) => !i.ok).map((i) => i.label).join(", ") : ""}
                  onClick={() => props.onExplore(d.id)}
                >
                  Esplora con gli agenti
                </button>
                <button
                  type="button"
                  className="btn btn--bad"
                  onClick={async () => {
                    if (!confirm(`Eliminare la connessione ${d.name}? Credenziali e token salvati vengono cancellati.`)) return;
                    await api.deleteConnection(d.id);
                    props.notify(`${d.name}: connessione eliminata`, "ok");
                    props.onDeleted();
                  }}
                >
                  Elimina
                </button>
              </>
            )}
          </div>
        </form>
      </Pane>
      {c && !d.isNew && <ConnTools c={c} info={props.info} notify={props.notify} onChanged={() => props.onSaved(c.id)} />}
    </div>
  );
}

function SecretRow(props: { c: Connection; field: string; notify: Notify; onChanged: () => void }) {
  const [v, setV] = useState("");
  const st = props.c.secrets[props.field];
  const save = async (value: string | null) => {
    try {
      await api.setConnSecret(props.c.id, props.field, value);
      setV("");
      props.notify(value ? `${SECRET_LABEL[props.field] || props.field} salvato` : "Rimosso", "ok");
      props.onChanged();
    } catch (e) {
      props.notify(String(e), "bad");
    }
  };
  return (
    <form
      className="keyform"
      onSubmit={(e) => {
        e.preventDefault();
        if (v.trim()) save(v.trim());
      }}
    >
      <span className="keyform__label">{SECRET_LABEL[props.field] || props.field}</span>
      <span className="keystate small">{st?.set ? <span className="ok">● {st.hint}</span> : <span className="dim">○ assente</span>}</span>
      <input
        type="password"
        className="cell"
        autoComplete="off"
        spellCheck={false}
        value={v}
        placeholder={st?.set ? "sostituisci…" : "incolla"}
        onChange={(e) => setV(e.target.value)}
        aria-label={SECRET_LABEL[props.field] || props.field}
      />
      <button className="btn btn--small" disabled={!v.trim()}>
        Salva
      </button>
      {st?.set && (
        <button type="button" className="btn btn--small btn--bad" onClick={() => save(null)}>
          Rimuovi
        </button>
      )}
    </form>
  );
}

function ConnTools(props: { c: Connection; info: ConnectionsInfo; notify: Notify; onChanged: () => void }) {
  const { c } = props;
  const [path, setPath] = useState("");
  const [out, setOut] = useState<{ ok: boolean; output: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [paste, setPaste] = useState("");
  const [calls, setCalls] = useState<HttpCall[]>([]);
  const fields = props.info.secret_fields[c.auth.type] || [];
  useEffect(() => {
    api.connectionCalls(c.id).then(setCalls).catch(() => setCalls([]));
  }, [c.id, out]);
  const spec = c.spec_summary;
  const defaultPath = useMemo(() => (c.kind === "odata" ? "" : c.base_url.includes("graph.microsoft.com") ? "/me" : ""), [c]);

  return (
    <Pane title="Credenziali e prove">
      <div className="output">
        <Readiness r={c.readiness} />
        {fields.length > 0 && (
          <>
            <div className="section-title">Credenziali</div>
            <p className="dim small">Restano sul server (connections.json, permessi 600). Il browser e gli agenti non le vedono mai.</p>
            {fields.map((f) => (
              <SecretRow key={f} c={c} field={f} notify={props.notify} onChanged={props.onChanged} />
            ))}
          </>
        )}
        {c.auth.type === "oauth2_code" && (
          <>
            <div className="section-title">Login utente</div>
            <p className="small">
              {c.authorized ? (
                <span className="ok">● autorizzata{c.token_expires_at ? ` · token valido ancora ${ago(2 * Date.now() / 1000 - c.token_expires_at)}` : ""}</span>
              ) : (
                <span className="dim">○ non ancora autorizzata</span>
              )}
            </p>
            <div className="actions">
              <button
                className="btn btn--primary btn--small"
                onClick={async () => {
                  try {
                    const r = await api.oauthStart(c.id);
                    window.open(r.url, "_blank", "noopener");
                    props.notify("Completa il login nella scheda aperta, poi torna qui", "ok");
                  } catch (e) {
                    props.notify(String(e), "bad");
                  }
                }}
              >
                Autorizza
              </button>
              <button className="btn btn--small" onClick={props.onChanged}>
                Aggiorna stato
              </button>
              {c.authorized && (
                <button
                  className="btn btn--small btn--bad"
                  onClick={async () => {
                    await api.oauthForget(c.id);
                    props.onChanged();
                  }}
                >
                  Dimentica token
                </button>
              )}
            </div>
          </>
        )}

        <div className="section-title">Descrizione dell'API</div>
        <p className="small">
          {spec ? (
            <span className="ok">
              ● {spec.format} · {spec.count} operazioni{spec.title ? ` · ${spec.title}` : ""} · caricata {ago(spec.loaded_at)} fa
            </span>
          ) : (
            <span className="dim">○ nessuna: gli agenti esploreranno dalla documentazione e dalle risposte</span>
          )}
        </p>
        <div className="actions">
          <button
            className="btn btn--small"
            disabled={busy || !c.spec.value}
            onClick={async () => {
              setBusy(true);
              try {
                await api.loadSpec(c.id);
                props.notify("Descrizione caricata", "ok");
                props.onChanged();
              } catch (e) {
                props.notify(String(e), "bad");
              } finally {
                setBusy(false);
              }
            }}
          >
            Scarica da {c.spec.value || "URL (impostalo a sinistra)"}
          </button>
        </div>
        <details>
          <summary className="small">oppure incolla il documento (OpenAPI JSON/YAML, $metadata, WSDL, Postman, SDL)</summary>
          <textarea className="cell paste" rows={5} value={paste} onChange={(e) => setPaste(e.target.value)} spellCheck={false} />
          <button
            className="btn btn--small"
            disabled={!paste.trim() || busy}
            onClick={async () => {
              try {
                await api.loadSpec(c.id, paste);
                setPaste("");
                props.notify("Descrizione caricata", "ok");
                props.onChanged();
              } catch (e) {
                props.notify(String(e), "bad");
              }
            }}
          >
            Carica testo
          </button>
        </details>

        <div className="section-title">Chiamata di prova (GET)</div>
        <form
          className="keyform"
          onSubmit={async (e) => {
            e.preventDefault();
            setBusy(true);
            try {
              setOut(await api.testConnection(c.id, path || defaultPath));
            } finally {
              setBusy(false);
            }
          }}
        >
          <input className="cell" value={path} onChange={(e) => setPath(e.target.value)} placeholder={defaultPath || "percorso, es. /customers?$top=1"} spellCheck={false} aria-label="Percorso" />
          <button className="btn btn--small btn--primary" disabled={busy}>
            {busy ? "…" : "Prova"}
          </button>
        </form>
        {out && <pre className={`testout ${out.ok ? "" : "bad"}`}>{out.output}</pre>}

        <div className="section-title">Ultime chiamate</div>
        {calls.length ? <CallTable calls={calls.slice(0, 12)} /> : <p className="dim small">Nessuna chiamata registrata.</p>}
      </div>
    </Pane>
  );
}

export function CallTable(props: { calls: HttpCall[]; onOpen?: (c: HttpCall) => void; selected?: number | null }) {
  return (
    <table className="table calls">
      <tbody>
        {props.calls.map((x) => (
          <tr
            key={x.id}
            className={`${props.onOpen ? "clickable" : ""} ${props.selected === x.id ? "row--sel" : ""}`}
            onClick={() => props.onOpen?.(x)}
          >
            <td className={`method ${x.is_read ? "" : "warn"}`}>{x.method}</td>
            <td className="callurl" title={x.url}>
              {x.url.replace(/^https?:\/\/[^/]+/, "")}
            </td>
            <td className={`num ${x.error || (x.status || 0) >= 400 ? "bad" : "ok"}`}>{x.status ?? (x.error ? "✕" : "—")}</td>
            <td className="num dim">{x.ms} ms</td>
            <td className="num dim">{ago(x.ts)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

/** Checklist of what an exploration needs: required fields first, then what helps. */
export function Readiness({ r, compact }: { r: ConnReadiness; compact?: boolean }) {
  const missing = r.items.filter((i) => !i.ok);
  if (compact)
    return r.ok ? null : (
      <p className="warn small">Connessione incompleta, manca: {missing.map((i) => i.label).join(", ")}. Completala in Impostazioni → Connessioni (in simulazione si può avviare lo stesso).</p>
    );
  return (
    <div className={`ready ${r.ok ? "ready--ok" : "ready--no"}`}>
      <div className="section-title">{r.ok ? "Pronta per l'esplorazione" : "Per esplorare serve ancora"}</div>
      <ul className="ready__list">
        {r.items.map((i) => (
          <li key={i.field} className={i.ok ? "ok" : "bad"}>
            {i.ok ? "✓" : "✕"} {i.label}
          </li>
        ))}
        {r.optional.map((i) => (
          <li key={i.field} className="dim">
            {i.ok ? "✓" : "○"} {i.label}
          </li>
        ))}
      </ul>
    </div>
  );
}
