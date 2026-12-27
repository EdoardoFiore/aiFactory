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
            progetto. Lui ti fa le domande che servono, pianifica e affida ogni compito a un agente dedicato (un goldfish), controlla
            il lavoro e te lo consegna verificato, con una demo funzionante.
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
      title: "Cinque sezioni",
      body: (
        <p>
          <Kbd>1</Kbd> <b>Chat</b>, dove lavori; <Kbd>2</Kbd> <b>Lavori</b>, consegne, demo e progetti; <Kbd>3</Kbd> <b>Attività</b>,
          cosa è stato fatto e quanto è costato; <Kbd>4</Kbd> <b>Monitor</b>, tutto quello che succede adesso; <Kbd>5</Kbd>{" "}
          <b>Impostazioni</b>. <Kbd>?</Kbd> apre l'aiuto.
        </p>
      ),
    },
    {
      id: "chat",
      hash: "#chat",
      target: ".ov-chat",
      title: "1. Chiedi al Sovrintendente",
      body: (
        <>
          <p>
            Scrivi l'idea o la modifica. Il Sovrintendente fa studiare le necessità del dominio, poi ti intervista a round: le
            schede hanno le risposte consigliate già selezionate, e puoi premere «Decidi tu il resto».
          </p>
          <p>
            Il piano passa da un critico di un altro provider; poi, in modalità guidata, aspetta il tuo «Avvia la costruzione».
            Push, PR, cancellazioni e cambi di budget arrivano come schede da approvare.
          </p>
        </>
      ),
    },
    {
      id: "goldfish",
      hash: "#chat",
      target: ".ov-sidepane",
      title: "I goldfish",
      body: (
        <p>
          Il Sovrintendente non fa tutto da solo: affida compiti singoli a <b>goldfish</b>, agenti senza memoria della
          conversazione. Analisi delle necessità, costruzione di una fetta (più fette in parallelo, ognuna sul suo branch),
          revisione, sicurezza, revisione del design, verifica finale. Ognuno è un run con costo e log; li vedi qui a destra.
        </p>
      ),
    },
    {
      id: "quick",
      hash: "#chat",
      target: ".ov-quick",
      title: "Comandi rapidi",
      body: (
        <p>
          <b>/stato</b>: cosa sta facendo la factory e quanto ha speso. <b>/errori</b>: i problemi delle ultime 24 ore.{" "}
          <b>/oggi</b>: consegne, goldfish e costi della giornata. Gli stessi comandi funzionano su Telegram.
        </p>
      ),
    },
    {
      id: "work",
      hash: "#work",
      target: ".main",
      title: "2. Lavori",
      body: (
        <p>
          Le consegne con la demo, il verdetto del verificatore e il branch. In <b>Progetti</b> colleghi un tuo repository e
          chiedi una modifica: si apre una conversazione. Ogni conversazione lavora sul suo branch <code>factory/ov-…</code>, e
          niente viene pubblicato senza la tua approvazione.
        </p>
      ),
    },
    {
      id: "activity",
      hash: "#activity",
      target: ".main",
      title: "3. Attività",
      body: (
        <p>
          Filtra per conversazione, progetto e periodo: spesa per giorno (Sovrintendente e goldfish), chiamate ai modelli, azioni,
          consegne e problemi. Sotto, la cronologia di ogni passo, i goldfish con modelli, costi e durata, i turni e gli errori.
        </p>
      ),
    },
    {
      id: "monitor",
      hash: "#monitor",
      target: ".main",
      title: "4. Monitor",
      body: (
        <p>
          La vista live: le conversazioni al lavoro con i loro goldfish, le chiamate ai modelli aperte, i run in corso e le
          attività del portale, con il grafico delle chiamate per provider.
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
            Il Sovrintendente e i costruttori usano i modelli Claude, quindi serve una chiave <b>Anthropic</b>; critico e
            verificatore usano un altro provider (DeepSeek o Gemini). In <b>Modelli</b> scegli un template: ogni ruolo ha il suo
            modello, uno economico serve per le prove.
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
          Il Sovrintendente segue skill precise: intervista con glossario e decisioni (ADR), nuovo prodotto, modifica,
          revisione, consegna. I costruttori seguono la skill <b>frontend-design</b> per interfacce curate. Qui vedi cosa
          contiene ognuna.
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
          I compiti dei goldfish sono pipeline YAML: le trovi qui con i loro run. Puoi avviarne una a mano quando vuoi un
          procedimento fisso, ma di solito lo fa il Sovrintendente.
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
          Telegram diventa una seconda chat: <b>/chats</b> per riprendere una conversazione, <b>/new</b> per iniziarne una, testo o
          vocali al Sovrintendente, domande e approvazioni con i pulsanti, /stato /errori /oggi. Ti avvisa di domande, consegne,
          errori e budget all'80%, senza esporre il pannello su internet.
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
            Scrivi nella Chat un'idea, per esempio «un gestionale per uno studio di fisioterapia». Rispondi alle domande e dai il
            via al piano; alla fine troverai la consegna verificata e la demo da aprire nel browser.
          </p>
          <p className="dim small">
            La lista dei primi passi resta in <Kbd>?</Kbd>. Il tour si riapre da lì.
          </p>
        </>
      ),
    },
  ];
}
