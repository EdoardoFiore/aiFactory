import { useEffect, useRef, useState } from "react";
import { ago, api, type GhAppStatus, type FactoryState, type KeyStatus, type Messaging, type PrefsInfo, type Sweep } from "../api";
import { Empty, Pane } from "../components/ui";
import { ProviderIcon } from "../components/Provider";
import { deepMerge, useInterval, useKeys } from "../hooks";
import { LimitsView, ModelsView, SkillsView } from "./Config";
import ConnectionsPane from "./Connections";
import DemoEnvsPane from "./DemoEnvs";
import EvalsPane from "./Evals";

type Notify = (msg: string, tone?: string) => void;

const SECTIONS = [
  { id: "keys", label: "Chiavi API", sub: "provider LLM, ricerca web" },
  { id: "connections", label: "Connessioni", sub: "API di terze parti, gestionali" },
  { id: "demo", label: "Ambienti demo", sub: "server SSH sacrificabili per provare il prodotto" },
  { id: "messaging", label: "Messaggistica", sub: "Telegram, Discord" },
  { id: "models", label: "Modelli", sub: "template, server locali" },
  { id: "limits", label: "Limiti", sub: "spesa, durata, sandbox" },
  { id: "evals", label: "Eval", sub: "prove della factory su app di esempio, confronto modelli" },
  { id: "skills", label: "Skill", sub: "flussi del Sovrintendente e istruzioni delle pipeline" },
  { id: "general", label: "Generale", sub: "mock, URL, server" },
  { id: "maintenance", label: "Manutenzione", sub: "container, copie di lavoro, immagini" },
] as const;
type SectionId = (typeof SECTIONS)[number]["id"];

export default function SettingsView(props: {
  state: FactoryState | null;
  notify: Notify;
  refreshState: () => void;
  onExplore: (connectionId: string) => void;
}) {
  const initial = (location.hash.split("/")[1] as SectionId) || "keys";
  const [sec, setSec] = useState<SectionId>(SECTIONS.some((s) => s.id === initial) ? initial : "keys");
  useEffect(() => {
    history.replaceState(null, "", `#settings/${sec}`);
  }, [sec]);
  useEffect(() => {
    const onHash = () => {
      const s = location.hash.split("/")[1] as SectionId;
      if (SECTIONS.some((x) => x.id === s)) setSec(s);
    };
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useKeys(
    (e) => {
      const i = SECTIONS.findIndex((s) => s.id === sec);
      if (e.key === "j" || e.key === "ArrowDown") setSec(SECTIONS[Math.min(SECTIONS.length - 1, i + 1)].id);
      if (e.key === "k" || e.key === "ArrowUp") setSec(SECTIONS[Math.max(0, i - 1)].id);
    },
    [sec],
  );

  return (
    <div className="grid-settings">
      <Pane title="Impostazioni" className="area-left" focused>
        <ul className="list" role="tablist" aria-label="Sezioni delle impostazioni">
          {SECTIONS.map((s) => (
            <li key={s.id} role="tab" aria-selected={s.id === sec} className={`row ${s.id === sec ? "row--sel" : ""}`} onClick={() => setSec(s.id)}>
              <span className="row__main">
                <span className="row__title">{s.label}</span>
                <span className="row__sub">{s.sub}</span>
              </span>
            </li>
          ))}
        </ul>
      </Pane>
      <div className="settings__body">
        {sec === "keys" && <KeysPane notify={props.notify} refreshState={props.refreshState} />}
        {sec === "connections" && <ConnectionsPane notify={props.notify} onExplore={props.onExplore} />}
        {sec === "demo" && <DemoEnvsPane notify={props.notify} />}
        {sec === "messaging" && <MessagingPane notify={props.notify} />}
        {sec === "models" && <ModelsView state={props.state} notify={props.notify} refreshState={props.refreshState} />}
        {sec === "limits" && <LimitsView state={props.state} notify={props.notify} />}
        {sec === "evals" && <EvalsPane notify={props.notify} />}
        {sec === "skills" && <SkillsView />}
        {sec === "general" && <GeneralPane notify={props.notify} refreshState={props.refreshState} />}
        {sec === "maintenance" && <MaintenancePane notify={props.notify} />}
      </div>
    </div>
  );
}

/* ---------------------------------------------------------------- keys */

const GROUPS: [KeyStatus["group"], string][] = [
  ["llm", "Modelli LLM"],
  ["search", "Ricerca web (pipeline research)"],
  ["code", "Codice (GitHub: elenco e clonazione dei repository)"],
  ["messaging", "Messaggistica"],
];

function KeyRow(props: { k: KeyStatus; onSaved: (list: KeyStatus[]) => void; notify: Notify }) {
  const { k } = props;
  const [value, setValue] = useState("");
  const [busy, setBusy] = useState(false);
  const [check, setCheck] = useState<{ ok: boolean; message: string } | null>(null);

  const save = async (v: string | null) => {
    setBusy(true);
    setCheck(null);
    try {
      props.onSaved(await api.setKey(k.name, v));
      setValue("");
      props.notify(v ? `${k.label}: chiave salvata` : `${k.label}: chiave rimossa`, "ok");
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };

  return (
    <tr>
      <td>
        <ProviderIcon provider={k.provider} label />
      </td>
      <td>
        <code className="small">{k.name}</code>
      </td>
      <td className="keystate">
        {k.set ? (
          <>
            <span className="ok">● </span>
            {k.source === "app" ? "salvata qui" : "da .env"} <span className="dim">{k.hint}</span>
          </>
        ) : (
          <span className="dim">○ assente</span>
        )}
        {check && <div className={`small ${check.ok ? "ok" : "bad"}`}>{check.ok ? "✓ " : "✕ "}{check.message}</div>}
      </td>
      <td>
        <form
          className="keyform"
          onSubmit={(e) => {
            e.preventDefault();
            if (value.trim()) save(value.trim());
          }}
        >
          <input
            type="password"
            autoComplete="off"
            spellCheck={false}
            className="cell"
            placeholder={k.set ? "sostituisci…" : k.name === "DISCORD_WEBHOOK_URL" ? "https://discord.com/api/webhooks/…" : "incolla la chiave"}
            value={value}
            onChange={(e) => setValue(e.target.value)}
            aria-label={`Valore per ${k.label}`}
          />
          <button className="btn btn--small" disabled={busy || !value.trim()}>
            Salva
          </button>
          {k.set && k.verifiable && (
            <button
              type="button"
              className="btn btn--small"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                try {
                  setCheck(await api.verifyKey(k.name));
                } finally {
                  setBusy(false);
                }
              }}
            >
              Verifica
            </button>
          )}
          {k.source === "app" && (
            <button type="button" className="btn btn--small btn--bad" disabled={busy} onClick={() => save(null)}>
              Rimuovi
            </button>
          )}
          {k.server ? (
            <span className="dim small">anche in Modelli → Server locali</span>
          ) : (
            <a className="linklike small" href={k.url} target="_blank" rel="noreferrer noopener">
              dove trovarla
            </a>
          )}
        </form>
      </td>
    </tr>
  );
}

function KeysPane(props: { notify: Notify; refreshState: () => void }) {
  const [keys, setKeys] = useState<KeyStatus[] | null>(null);
  useEffect(() => {
    api.keys().then(setKeys).catch((e) => props.notify(String(e), "bad"));
  }, []);
  const onSaved = (list: KeyStatus[]) => {
    setKeys(list);
    props.refreshState();
  };
  return (
    <div className="grid-one">
      <Pane title="Chiavi API">
        <p className="lead">
          Le chiavi vengono salvate sul server in <code>secrets.json</code> (permessi 600) e non tornano mai al browser: qui
          vedi solo le ultime 4 cifre. Un valore salvato qui vale più di quello in <code>.env</code> e si applica subito, senza
          riavviare. «Verifica» fa una sola richiesta di lettura al servizio, gratuita. Gli agenti nella sandbox non vedono
          nessuna chiave.
        </p>
        {!keys ? (
          <Empty>Caricamento…</Empty>
        ) : (
          GROUPS.map(([g, title]) => (
            <section key={g}>
              <div className="section-title">{title}</div>
              {g === "code" && <GitHubAppBox notify={props.notify} />}
              <table className="table keys">
                <tbody>
                  {keys
                    .filter((k) => k.group === g)
                    .map((k) => (
                      <KeyRow key={k.name} k={k} onSaved={onSaved} notify={props.notify} />
                    ))}
                </tbody>
              </table>
            </section>
          ))
        )}
      </Pane>
    </div>
  );
}

/** The factory's own GitHub App: created and installed from here, in place of a personal token. */
function GitHubAppBox(props: { notify: Notify }) {
  const [st, setSt] = useState<{ app?: GhAppStatus; via?: string | null; user: Record<string, unknown> | null } | null>(null);
  const [org, setOrg] = useState("");
  const load = () => api.githubMe().then(setSt).catch(() => setSt({ user: null }));
  useEffect(() => {
    load();
    const t = setInterval(load, 10000); // the connection ends in another tab
    return () => clearInterval(t);
  }, []);
  const app = st?.app;
  const connect = async () => {
    try {
      const f = await api.githubAppStart(org.trim());
      const form = document.createElement("form");
      form.method = "post";
      form.action = f.action;
      form.target = "_blank";
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = "manifest";
      input.value = f.manifest;
      form.appendChild(input);
      document.body.appendChild(form);
      form.submit();
      form.remove();
      props.notify("Conferma su GitHub nella nuova scheda, poi scegli i repository", "ok");
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    }
  };
  const login = async () => {
    try {
      window.open((await api.githubAppLogin()).url, "_blank");
    } catch (e) {
      props.notify(String((e as Error).message), "bad");
    }
  };
  const disconnect = async () => {
    if (!confirm("Scollegare l'app GitHub dalla factory? Le sue credenziali vengono cancellate qui; l'app resta su GitHub finché non la elimini.")) return;
    const r = await api.githubAppDisconnect();
    props.notify("App scollegata" + (r.settings_url ? ": per eliminarla del tutto aprila su GitHub (Advanced → Delete)" : ""), "ok");
    if (r.settings_url) window.open(r.settings_url, "_blank");
    load();
  };
  return (
    <div className="ghapp small">
      {!app?.app ? (
        <>
          <p>
            <b>App GitHub della factory</b> (consigliato, al posto del token personale): la factory crea una sua app privata sul tuo
            account, tu la installi scegliendo «All repositories» (anche quelli futuri) o solo alcuni, e da lì usa un token che si
            rinnova da solo e vale solo dove l'app è installata. Nessun token da copiare.
          </p>
          <div className="actions">
            <button className="btn btn--primary" onClick={connect}>
              Collega GitHub
            </button>
            <label>
              per un'organizzazione (facoltativo){" "}
              <input value={org} onChange={(e) => setOrg(e.target.value)} placeholder="nome-organizzazione" size={18} />
            </label>
          </div>
        </>
      ) : (
        <>
          <p>
            <b>App GitHub</b>{" "}
            <a href={app.app.html_url} target="_blank" rel="noreferrer">
              {app.app.name}
            </a>{" "}
            di {app.app.owner}:{" "}
            {app.connected ? (
              <span className="t-ok">
                collegata come {app.user}
                {app.expires ? ` · token rinnovato da solo (scade ${ago(app.expires)})` : ""}
              </span>
            ) : (
              <span className="t-warn">da autorizzare</span>
            )}
            {st?.via === "token" && <span className="dim"> · ora si usa il token personale</span>}
          </p>
          {app.error && <p className="bad">{app.error}</p>}
          <div className="actions">
            {app.install_url && (
              <a className="btn" href={app.install_url} target="_blank" rel="noreferrer">
                Scegli i repository
              </a>
            )}
            {app.needs_login && (
              <button className="btn btn--primary" onClick={login}>
                Accedi di nuovo
              </button>
            )}
            <button className="btn btn--bad" onClick={disconnect}>
              Scollega
            </button>
          </div>
        </>
      )}
    </div>
  );
}

/* ---------------------------------------------------------------- messaging */

const EVENTS: [string, string][] = [
  ["approval", "Serve una decisione (con pulsanti Approva / Rifiuta su Telegram)"],
  ["questions", "Domande degli agenti: su Telegram arrivano con i pulsanti per rispondere"],
  ["budget_warning", "Soglia di spesa raggiunta (pausa in attesa di conferma)"],
  ["done", "Run completato"],
  ["failed", "Run fallito o budget superato"],
  ["started", "Run avviato"],
  ["cancelled", "Run fermato"],
];

function MessagingPane(props: { notify: Notify }) {
  const [m, setM] = useState<Messaging | null>(null);
  const [pair, setPair] = useState<{ code: string; until: number; username: string | null } | null>(null);
  const [now, setNow] = useState(Date.now());
  const saving = useRef(0);
  // a poll that started before a save would bring back the old value: ignore polls while saving
  const load = () =>
    api
      .messaging()
      .then((v) => saving.current === 0 && setM(v))
      .catch(() => {});
  useInterval(load, 4000);
  useInterval(() => setNow(Date.now()), 1000);

  // paired from the phone: the code disappears server-side, so close it here too
  useEffect(() => {
    if (pair && m && !m.telegram.pairing) setPair(null);
  }, [m?.telegram.pairing, m?.telegram.chats.length]);

  if (!m) return <Empty>Caricamento…</Empty>;
  const p = m.prefs;
  const save = async (patch: object, msg?: string) => {
    const before = m;
    setM({ ...m, prefs: deepMerge(m.prefs, patch) }); // the tick shows at once; undone if the save fails
    saving.current++;
    try {
      await api.savePrefs(patch);
      if (msg) props.notify(msg, "ok");
    } catch (e) {
      setM(before);
      props.notify(String(e), "bad");
    } finally {
      saving.current--;
    }
    await load();
  };
  const tg = m.telegram;
  const left = pair ? Math.max(0, Math.round((pair.until - now) / 1000)) : 0;

  return (
    <div className="grid-two grid-two--even">
      <Pane title="Telegram" right={<ProviderIcon provider="telegram" />}>
        <div className="output">
          <p className="lead">
            Notifiche e decisioni dal telefono: approvi o rifiuti con un tocco, e puoi usare /status, /runs, /pending, /stop.
            Funziona senza esporre il server su internet.
          </p>
          <ol className="steps">
            <li className={tg.configured ? "done" : ""}>
              Crea un bot con <a className="linklike" href="https://t.me/BotFather" target="_blank" rel="noreferrer noopener">@BotFather</a> (
              <code>/newbot</code>) e incolla il token in <b>Chiavi API → Telegram bot token</b>.
              {tg.configured ? <span className="ok"> ✓ token presente</span> : null}
            </li>
            <li className={tg.enabled ? "done" : ""}>
              <label className="field field--check">
                <input type="checkbox" checked={tg.enabled} disabled={!tg.configured} onChange={(e) => save({ telegram: { enabled: e.target.checked } })} />
                <span>Attiva il bot</span>
              </label>
              <div className="small">
                {tg.running ? (
                  tg.error ? (
                    <span className="bad">✕ {tg.error}</span>
                  ) : (
                    <span className="ok">● in ascolto{tg.username ? ` come @${tg.username}` : ""}{tg.last_poll ? ` · ultimo contatto ${ago(tg.last_poll)} fa` : ""}</span>
                  )
                ) : (
                  <span className="dim">○ fermo</span>
                )}
              </div>
            </li>
            <li className={tg.chats.length ? "done" : ""}>
              Collega la tua chat:{" "}
              <button
                className="btn btn--small btn--primary"
                disabled={!tg.running}
                onClick={async () => {
                  try {
                    const r = await api.pairTelegram();
                    setPair({ code: r.code, until: Date.now() + r.expires_in * 1000, username: r.username });
                  } catch (e) {
                    props.notify(String(e), "bad");
                  }
                }}
              >
                Genera codice
              </button>
              {pair && left > 0 && (
                <div className="paircode">
                  Invia al bot{pair.username ? ` @${pair.username}` : ""}: <code className="paircode__code">/pair {pair.code}</code>
                  <span className="dim small"> scade tra {Math.floor(left / 60)}:{String(left % 60).padStart(2, "0")}</span>
                </div>
              )}
            </li>
          </ol>
          <div className="section-title">Chat collegate</div>
          {tg.chats.length === 0 ? (
            <Empty>Nessuna chat. Solo le chat collegate possono dare comandi o approvare.</Empty>
          ) : (
            <ul className="plain">
              {tg.chats.map((c) => (
                <li key={c.id} className="chatrow">
                  <span>{c.title}</span> <span className="dim small">id {c.id} · {ago(c.added_at)} fa</span>
                  <button
                    className="btn btn--small btn--bad"
                    onClick={async () => {
                      if (!confirm(`Scollegare ${c.title}? Non potrà più approvare né ricevere notifiche.`)) return;
                      setM(await api.unpairTelegram(c.id));
                    }}
                  >
                    Scollega
                  </button>
                </li>
              ))}
            </ul>
          )}
          <div className="section-title">Discord</div>
          <p className="lead">
            Solo notifiche, tramite webhook di un canale (Impostazioni canale → Integrazioni → Webhook). Incolla l'URL in{" "}
            <b>Chiavi API → Discord webhook URL</b>. Le decisioni restano su UI e Telegram.
          </p>
          <label className="field field--check">
            <input type="checkbox" checked={m.discord.enabled} disabled={!m.discord.configured} onChange={(e) => save({ discord: { enabled: e.target.checked } })} />
            <span>
              <ProviderIcon provider="discord" /> Invia notifiche su Discord {m.discord.configured ? "" : <span className="dim">(manca il webhook)</span>}
            </span>
          </label>
          <p className="dim small">
            WhatsApp non è incluso: la sua API richiede un account Meta Business verificato e un endpoint HTTPS pubblico per i
            webhook. Telegram dà le stesse funzioni senza esporre il server.
          </p>
        </div>
      </Pane>

      <Pane title="Notifiche">
        <div className="output">
          <div className="section-title">Quando avvisare</div>
          {EVENTS.map(([k, l]) => (
            <label key={k} className="field field--check">
              <input type="checkbox" checked={!!p.notify.events[k]} onChange={(e) => save({ notify: { events: { [k]: e.target.checked } } })} />
              <span>{l}</span>
            </label>
          ))}
          <div className="section-title">Assistente su Telegram</div>
          <label className="field field--check">
            <input
              type="checkbox"
              checked={p.telegram.assistant !== false}
              onChange={(e) => save({ telegram: { assistant: e.target.checked } })}
            />
            <span>
              I messaggi liberi nelle chat collegate vanno all'assistente (Sonnet): stato dei lavori, verifiche, report, avvio di ricerche,
              progettazioni e nuovi progetti. Ogni azione chiede conferma con un pulsante; spesa nel limite giornaliero dell'assistente.
            </span>
          </label>
          <label className="field field--check">
            <input
              type="checkbox"
              checked={!!p.telegram.digest?.enabled}
              onChange={(e) => save({ telegram: { digest: { ...p.telegram.digest, enabled: e.target.checked, hour: p.telegram.digest?.hour ?? 8 } } })}
            />
            <span>
              Riepilogo giornaliero alle{" "}
              <select
                value={p.telegram.digest?.hour ?? 8}
                onChange={(e) => save({ telegram: { digest: { ...p.telegram.digest, enabled: !!p.telegram.digest?.enabled, hour: Number(e.target.value) } } })}
                aria-label="Ora del riepilogo"
              >
                {Array.from({ length: 24 }, (_, h) => (
                  <option key={h} value={h}>
                    {String(h).padStart(2, "0")}:00
                  </option>
                ))}
              </select>{" "}
              (run, spesa, errori, cosa aspetta te; senza chiamate ai modelli). Anche con /digest.
            </span>
          </label>
          <label className="field field--check">
            <input
              type="checkbox"
              checked={!!p.telegram.digest?.summary}
              onChange={(e) => save({ telegram: { digest: { enabled: !!p.telegram.digest?.enabled, hour: p.telegram.digest?.hour ?? 8, summary: e.target.checked } } })}
            />
            <span>
              Aggiungi al riepilogo una sintesi del modello (ruolo <code>digest</code>, Haiku: circa $0,001, massimo $0,03 a riepilogo, nel limite
              giornaliero dell'assistente). Una volta sola: <code>/digest ai</code>.
            </span>
          </label>
          <label className="field field--check">
            <input type="checkbox" checked={!!p.telegram.voice} onChange={(e) => save({ telegram: { voice: e.target.checked } })} />
            <span>
              Messaggi vocali: trascritti (ruolo <code>transcriber</code>, di default gpt-4o-mini-transcribe di OpenAI, circa $0,003 al minuto;
              l'API di Claude non accetta audio) e poi trattati come testo scritto. Il testo trascritto ti torna in chat. L'audio non viene
              salvato. Serve la chiave del provider del modello.
            </span>
          </label>
          <div className="section-title">Telegram senza doppioni</div>
          <label className="field field--check">
            <input type="checkbox" checked={p.notify.live !== false} onChange={(e) => save({ notify: { live: e.target.checked } })} />
            <span>Un solo messaggio per run, aggiornato man mano (passo, spesa, attese); a fine run diventa il messaggio finale</span>
          </label>
          <label className="field field--check">
            <input
              type="checkbox"
              checked={p.notify.quiet_when_panel !== false}
              onChange={(e) => save({ notify: { quiet_when_panel: e.target.checked } })}
            />
            <span>Senza suono mentre il pannello è aperto e in uso</span>
          </label>
          <p className="dim small">
            Domande e approvazioni arrivano una volta sola, nella prima chat collegata; quando rispondi (qui o nel pannello) il messaggio
            viene aggiornato, senza un secondo messaggio.
          </p>
          <div className="section-title">Contenuto</div>
          <label className="field field--check">
            <input type="checkbox" checked={p.notify.include_details} onChange={(e) => save({ notify: { include_details: e.target.checked } })} />
            <span>Includi il testo delle decisioni e degli errori (piano, findings)</span>
          </label>
          <p className="dim small">
            Questo testo descrive il tuo codice ed esce dalla macchina verso i server di Telegram o Discord. Disattivalo per
            ricevere solo titolo, stato e link.
          </p>
          <label className="field field--check">
            <input type="checkbox" checked={p.notify.skip_mock} onChange={(e) => save({ notify: { skip_mock: e.target.checked } })} />
            <span>Non avvisare per i run simulati (mock)</span>
          </label>
          <div className="section-title">Link nei messaggi</div>
          <p className="dim small">
            I messaggi puntano a <code>{p.base_url || "—"}</code>. Si cambia in Generale.
          </p>
          <div className="actions">
            <button
              className="btn btn--primary"
              disabled={!(tg.running && tg.chats.length) && !(m.discord.enabled && m.discord.configured)}
              onClick={async () => {
                try {
                  const r = await api.testMessage();
                  const ok = Object.values(r.results).filter(Boolean).length;
                  props.notify(`Messaggio di prova inviato a ${ok}/${Object.keys(r.results).length} destinazioni`, ok ? "ok" : "bad");
                } catch (e) {
                  props.notify(String(e), "bad");
                }
              }}
            >
              Invia messaggio di prova
            </button>
          </div>
        </div>
      </Pane>
    </div>
  );
}

/* ---------------------------------------------------------------- general */

function GeneralPane(props: { notify: Notify; refreshState: () => void }) {
  const [info, setInfo] = useState<PrefsInfo | null>(null);
  const [base, setBase] = useState("");
  useEffect(() => {
    api.prefs().then((i) => {
      setInfo(i);
      setBase(i.prefs.base_url);
    });
  }, []);
  if (!info) return <Empty>Caricamento…</Empty>;
  const save = async (patch: object, msg: string) => {
    const before = info;
    setInfo({ ...info, prefs: deepMerge(info.prefs, patch) });
    try {
      const i = await api.savePrefs(patch);
      setInfo(i);
      props.refreshState();
      props.notify(msg, "ok");
    } catch (e) {
      setInfo(before);
      props.notify(String(e), "bad");
    }
  };
  const mockMode = info.prefs.mock === null ? "config" : info.prefs.mock ? "on" : "off";
  return (
    <div className="grid-two grid-two--even">
      <Pane title="Generale">
        <div className="output">
          <div className="section-title">Modalità simulata (mock)</div>
          <p className="lead">Con il mock nessuna chiamata va ai provider: risposte finte, costo simulato, utile per provare le pipeline.</p>
          <div className="seg" role="radiogroup" aria-label="Modalità mock">
            {[
              ["config", "segui models.yaml"],
              ["on", "attiva"],
              ["off", "disattiva"],
            ].map(([v, l]) => (
              <button
                key={v}
                role="radio"
                aria-checked={mockMode === v}
                className={`seg__btn ${mockMode === v ? "seg__btn--on" : ""}`}
                disabled={info.mock_forced}
                onClick={() => save({ mock: v === "config" ? null : v === "on" }, `Mock: ${l}`)}
              >
                {l}
              </button>
            ))}
          </div>
          <p className="small">
            Ora: {info.mock ? <span className="warn">mock attivo</span> : <span className="ok">chiamate reali</span>}
            {info.mock_forced && <span className="dim"> · forzato da FACTORY_MOCK=1 all'avvio del server</span>}
          </p>
          <div className="section-title">Indirizzo del pannello</div>
          <form
            className="keyform"
            onSubmit={(e) => {
              e.preventDefault();
              save({ base_url: base }, "Indirizzo salvato");
            }}
          >
            <input className="cell" value={base} onChange={(e) => setBase(e.target.value)} aria-label="Indirizzo del pannello" />
            <button className="btn btn--small" disabled={base === info.prefs.base_url}>
              Salva
            </button>
          </form>
          <p className="dim small">Usato nei link dei messaggi Telegram e Discord.</p>
        </div>
      </Pane>
      <Pane title="Server">
        <dl className="kv kv--wide">
          <dt>dati</dt>
          <dd title={info.data_dir}>{info.data_dir}</dd>
          <dt>configurazione</dt>
          <dd title={info.config_dir}>{info.config_dir}</dd>
          <dt>token di accesso</dt>
          <dd>{info.token ? <span className="ok">impostato</span> : <span className="dim">no: solo accesso locale</span>}</dd>
          <dt>docker</dt>
          <dd>{info.docker ? <span className="ok">disponibile</span> : <span className="warn">assente: niente test e lint in sandbox</span>}</dd>
          <dt>node</dt>
          <dd>{info.node ? <span className="ok">disponibile</span> : <span className="warn">assente: niente skill security-audit</span>}</dd>
          {Object.entries(info.tools).map(([t, ok]) => (
            <FragmentRow key={t} name={t} ok={ok} />
          ))}
        </dl>
      </Pane>
    </div>
  );
}

function FragmentRow({ name, ok }: { name: string; ok: boolean }) {
  return (
    <>
      <dt>{name}</dt>
      <dd>{ok ? <span className="ok">disponibile</span> : <span className="dim">non installato</span>}</dd>
    </>
  );
}

/* ---------------------------------------------------------------- maintenance */

const gb = (b: number) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.round(b / 1e6)} MB`);

function MaintenancePane(props: { notify: Notify }) {
  const [data, setData] = useState<{ preview: Sweep; summary: string; last: Sweep | null } | null>(null);
  const [busy, setBusy] = useState(false);
  const load = () => api.maintenance().then(setData).catch((e) => props.notify(String(e), "bad"));
  useEffect(() => {
    load();
  }, []);
  const p = data?.preview;
  const stale = p ? p.images.filter((i) => !i.keep) : [];
  const todo = p ? p.containers.length + p.workspaces.length + stale.length + p.events_removed : 0;
  const clean = async () => {
    setBusy(true);
    try {
      const r = await api.cleanup();
      props.notify(r.summary, "ok");
      await load();
    } catch (e) {
      props.notify(String(e), "bad");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Pane title="Manutenzione" focused>
      <p className="lead">
        Il portale pulisce da solo all'avvio e ogni 6 ore. Rimuove i container rimasti da un arresto improvviso, le copie
        di lavoro senza più un run o un'attività, le immagini sandbox che nessun progetto usa più (dopo 24 ore) e gli
        eventi di avanzamento vecchi. Il lavoro non concluso di un run che modifica codice viene salvato sul suo branch
        prima di rimuoverne la copia.
      </p>
      {!p && <Empty>Controllo…</Empty>}
      {p && (
        <>
          <ul className="maint small">
            <li>
              <b>Container rimasti</b>: {p.containers.length ? p.containers.map((c) => `${c.name} (${c.state})`).join(", ") : <span className="dim">nessuno</span>}
            </li>
            <li>
              <b>Copie di lavoro senza proprietario</b>:{" "}
              {p.workspaces.length ? p.workspaces.map((w) => w.name + (w.branch ? ` (branch ${w.branch}: il lavoro viene salvato)` : "")).join(", ") : <span className="dim">nessuna</span>}
            </li>
            <li>
              <b>Immagini sandbox</b>:
              <ul>
                {p.images.length === 0 && <li className="dim">nessuna</li>}
                {p.images.map((i) => (
                  <li key={i.tag} className={i.keep ? "" : "warn"}>
                    <code>{i.tag}</code> · {gb(i.size)} · {i.why}
                    {i.created ? <span className="dim"> · {ago(i.created)}</span> : null}
                  </li>
                ))}
              </ul>
            </li>
            <li>
              <b>Eventi di avanzamento vecchi</b>: {p.events_removed || <span className="dim">nessuno</span>}
            </li>
          </ul>
          <div className="actions">
            <button className="btn btn--primary" disabled={busy || todo === 0} onClick={clean}>
              {busy ? "Pulizia…" : todo ? `Pulisci ora (${todo})` : "Niente da pulire"}
            </button>
            <button className="btn" onClick={load} disabled={busy}>
              Ricontrolla
            </button>
            {data?.last && <span className="dim small">ultima pulizia automatica {ago(data.last.at)}</span>}
          </div>
          <p className="dim small">
            Le immagini superate si possono ricreare: «Prepara sandbox» le ricostruisce in pochi minuti. I branch
            <code> factory/…</code> non vengono mai toccati.
          </p>
        </>
      )}
    </Pane>
  );
}
