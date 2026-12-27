import { OverseerMockup, PipelinesMockup, TelegramMockup, type TourStep } from "./components/Tour";
import { Kbd } from "./components/ui";

export function tourSteps(): TourStep[] {
  return [
    {
      id: "welcome",
      title: "Benvenuto in aiFactory",
      body: (
        <>
          <p>
            Qui parli con un solo agente, il <b>Sovrintendente</b>. Gli descrivi cosa vuoi, un prodotto nuovo o una modifica a un
            progetto. Lui ti fa le domande che servono, pianifica, costruisce, verifica e ti consegna il lavoro con una demo
            funzionante.
          </p>
          <p>Il tour dura un paio di minuti: ti mostra dove si lavora, dove vedi cosa è stato fatto e come fissi i limiti di spesa.</p>
        </>
      ),
      mock: <OverseerMockup />,
    },
    {
      id: "topbar",
      hash: "#chat",
      target: ".topbar",
      title: "La barra di stato",
      body: (
        <p>
          Sempre in vista: la spesa di oggi e del mese rispetto ai limiti, il template di modelli attivo e le decisioni che ti
          aspettano. Il riquadro <b>mock</b> indica che le chiamate sono simulate.
        </p>
      ),
    },
    {
      id: "tabs",
      target: ".tabs",
      title: "Sezioni e tastiera",
      body: (
        <p>
          Per lavorare bastano le prime quattro sezioni, tasti <Kbd>0</Kbd>…<Kbd>3</Kbd>: Sovrintendente, Progetti, Attività,
          Impostazioni. Le sezioni <b>avanzate</b>, tasti <Kbd>4</Kbd>…<Kbd>9</Kbd>, sono gli strumenti del flusso a pipeline:
          restano disponibili ma non servono. <Kbd>?</Kbd> apre l'aiuto.
        </p>
      ),
    },
    {
      id: "chat",
      hash: "#chat",
      target: ".ov-chat",
      title: "1. Chiedi",
      body: (
        <>
          <p>
            Scrivi l'idea o la modifica. Le domande arrivano come schede, con le risposte consigliate già selezionate. Rispondi
            tu, oppure premi «Decidi tu il resto». Prima di costruire qualcosa di grande ti chiede esplicitamente se procedere.
          </p>
          <p>
            Puoi scrivere anche mentre lavora: legge il messaggio al passo successivo. Dopo la consegna, per cambiare qualcosa basta
            scriverlo qui.
          </p>
        </>
      ),
    },
    {
      id: "side",
      hash: "#chat",
      target: ".ov-sidepane",
      title: "Il lavoro in corso",
      body: (
        <p>
          A destra trovi lo stato, il piano con i passi fatti e da fare, il link alla demo e il resoconto di turni, agenti e
          modelli. Ci sono anche il budget della conversazione e l'autonomia: <b>guidata</b> chiede prima delle scelte
          importanti, <b>delegata</b> decide e registra le decisioni. Con «ferma» lo interrompi.
        </p>
      ),
    },
    {
      id: "where",
      hash: "#projects",
      target: ".main",
      title: "2. Dove lavora",
      body: (
        <p>
          Ogni conversazione lavora su un progetto, su un suo branch <code>factory/ov-…</code>: la tua copia non viene toccata,
          e niente viene pubblicato senza che tu lo chieda. I comandi girano in un container Docker con il progetto montato. Per
          un prodotto nuovo il progetto lo crea il Sovrintendente; un tuo repository lo colleghi qui.
        </p>
      ),
    },
    {
      id: "activity",
      hash: "#activity",
      target: ".main",
      title: "3. Cosa è stato fatto",
      body: (
        <p>
          Per ogni lavoro e ogni turno: la richiesta, la durata, il costo e i modelli usati. Vedi anche quali subagenti sono
          partiti (costruttori, revisori senza contesto, esploratori), cosa hanno fatto e quali commit sono finiti sul branch.
        </p>
      ),
    },
    {
      id: "keys",
      hash: "#settings/keys",
      target: ".settings__body",
      title: "Chiavi e modelli",
      body: (
        <>
          <p>
            Il Sovrintendente usa i modelli Claude, quindi serve una chiave <b>Anthropic</b>. In <b>Modelli</b> scegli quale modello
            fa da sovrintendente, costruttore, revisore ed esploratore. Un template economico serve per le prove.
          </p>
          <p className="dim small">Le chiavi restano sul server: il browser ne vede solo le ultime 4 cifre.</p>
        </>
      ),
    },
    {
      id: "limits",
      hash: "#settings/limits",
      target: ".settings__body",
      title: "Limiti di spesa",
      body: (
        <p>
          Ci sono tetti per giorno, mese e progetto. Ogni conversazione ha in più un suo budget, che cambi dalla chat. Un turno
          non può superare il più stretto di questi limiti: arrivato lì si ferma e te lo dice.
        </p>
      ),
    },
    {
      id: "skills",
      hash: "#settings/skills",
      target: ".settings__body",
      title: "Flussi di lavoro come skill",
      body: (
        <p>
          Il Sovrintendente segue skill precise: nuovo prodotto, modifica a un progetto, revisione senza contesto, demo e
          consegna. Usa anche alcuni plugin esterni come ponytail ed elephant-goldfish. Qui vedi cosa contiene ognuna.
        </p>
      ),
    },
    {
      id: "advanced",
      hash: "#new",
      target: ".area-left",
      title: "Avanzate: le pipeline",
      body: (
        <p>
          Le pipeline YAML del flusso precedente (onboarding, ricerca, feature, audit di sicurezza…) si avviano ancora da qui,
          con i loro run, piani e monitor. Servono quando vuoi un procedimento fisso e ripetibile invece di una conversazione.
        </p>
      ),
      mock: <PipelinesMockup />,
    },
    {
      id: "phone",
      hash: "#settings/messaging",
      target: ".settings__body",
      title: "Notifiche sul telefono",
      body: (
        <p>
          Un bot Telegram ti avvisa e ti fa approvare i passi delle pipeline senza esporre il pannello su internet.
        </p>
      ),
      mock: <TelegramMockup />,
    },
    {
      id: "try",
      hash: "#chat",
      title: "Prova adesso",
      body: (
        <>
          <p>
            Apri il Sovrintendente e descrivi un'idea, per esempio «un gestionale per uno studio di fisioterapia». Rispondi alle
            domande; alla fine troverai la demo da aprire nel browser.
          </p>
          <p className="dim small">
            La lista dei primi passi resta in <Kbd>?</Kbd>. Il tour si riapre da lì.
          </p>
        </>
      ),
    },
  ];
}
