import { ApprovalMockup, BarsMockup, FlowMockup, PipelinesMockup, TelegramMockup, TreeMockup, type TourStep } from "./components/Tour";
import { Kbd } from "./components/ui";

export function tourSteps(actions: { demo: () => void }): TourStep[] {
  return [
    {
      id: "welcome",
      title: "Benvenuto in aiFactory",
      body: (
        <>
          <p>
            aiFactory fa lavorare più modelli AI, anche di provider diversi, sul tuo codice. Un modello costoso pianifica, uno
            economico scrive il codice, altri lo controllano e rimandano indietro gli errori. Tu decidi nei punti importanti
            e fissi quanto si può spendere.
          </p>
          <p>Il tour dura un paio di minuti e ti porta nelle sezioni del pannello. Alla fine puoi provare tutto con un progetto demo, senza chiavi e senza spendere.</p>
        </>
      ),
      mock: <FlowMockup />,
    },
    {
      id: "topbar",
      hash: "#runs",
      target: ".topbar",
      title: "La barra di stato",
      body: (
        <p>
          Sempre in vista: spesa di oggi e del mese rispetto ai limiti, run attivi, chiamate LLM al minuto (clic per aprire il
          monitor) e le decisioni che ti aspettano. Il riquadro <b>mock</b> indica che le chiamate sono simulate.
        </p>
      ),
    },
    {
      id: "tabs",
      target: ".tabs",
      title: "Sezioni e tastiera",
      body: (
        <p>
          Le otto sezioni si aprono con il clic o con i tasti <Kbd>1</Kbd>…<Kbd>8</Kbd>. In ogni sezione la barra in fondo
          mostra i tasti disponibili, e <Kbd>?</Kbd> apre l'elenco completo. I tasti non agiscono mentre scrivi in un campo.
        </p>
      ),
    },
    {
      id: "keys",
      hash: "#settings/keys",
      target: ".settings__body",
      title: "1. Collega i provider",
      body: (
        <>
          <p>
            In <b>Impostazioni → Chiavi API</b> incolli le chiavi dei provider che vuoi usare: ne basta una. Restano sul server, il
            browser vede solo le ultime 4 cifre, e «Verifica» controlla che funzionino senza costi.
          </p>
          <p>Senza chiavi puoi comunque provare: ogni run ha l'opzione «Simulazione», che non chiama nessun provider.</p>
        </>
      ),
    },
    {
      id: "models",
      hash: "#settings/models",
      target: ".settings__body",
      title: "Chi fa cosa",
      body: (
        <p>
          Ogni ruolo (planner, builder, revisori…) ha un modello e dei modelli di riserva. Qui li cambi e vedi il prezzo per
          milione di token. I default mettono i modelli costosi dove serve ragionare e quelli economici dove serve volume.
        </p>
      ),
    },
    {
      id: "limits",
      hash: "#settings/limits",
      target: ".settings__body",
      title: "Limiti di spesa",
      body: (
        <p>
          Tetti per giorno, mese, progetto e singolo run, più durata e numero di chiamate. All'80% della spesa di un run la
          pipeline si ferma e ti chiede se continuare. Ogni run può avere limiti propri.
        </p>
      ),
    },
    {
      id: "project",
      hash: "#projects",
      target: ".import",
      title: "2. Aggiungi un progetto",
      body: (
        <>
          <p>
            Un progetto è un repository git: una cartella sul tuo computer, uno dei tuoi repository GitHub (collega il token in
            Chiavi API), un repository pubblico trovato con la ricerca o qualsiasi URL https. aiFactory non tocca mai il tuo
            repository: lavora in una copia separata e scrive solo su un branch <code>factory/…</code>, che unisci tu.
          </p>
          <p>
            Nelle impostazioni del progetto puoi indicare un'immagine Docker (es. <code>python:3.12-slim</code>): serve per far
            girare test e lint in una sandbox senza rete.
          </p>
        </>
      ),
    },
    {
      id: "pipelines",
      hash: "#new",
      target: ".area-left",
      title: "3. Scegli una pipeline",
      body: <p>Ogni pipeline è un processo completo. Comincia sempre con l'onboarding: gli altri lavori usano ciò che impara.</p>,
      mock: <PipelinesMockup />,
    },
    {
      id: "form",
      hash: "#new",
      target: ".area-right",
      title: "Avvia un run",
      body: (
        <p>
          Scegli il progetto, compila i campi della pipeline (per una feature basta descrivere cosa vuoi) e, se serve, limiti
          diversi per questo run. «Simulazione» fa girare tutto con risposte finte: utile per capire il flusso.
        </p>
      ),
    },
    {
      id: "runs",
      hash: "#runs",
      target: ".area-steps",
      title: "4. Segui il lavoro",
      body: (
        <p>
          A sinistra i run, al centro i passi del run selezionato con modello e costo di ciascuno, a destra il risultato del
          passo. L'icona colorata indica il provider. Ti muovi con <Kbd>j</Kbd> <Kbd>k</Kbd>, cambi pannello con <Kbd>Tab</Kbd>.
        </p>
      ),
      mock: <TreeMockup />,
    },
    {
      id: "approval",
      hash: "#runs",
      target: ".area-steps",
      title: "Le decisioni sono tue",
      body: (
        <p>
          Quando un passo richiede una persona (approvare il piano, un commit, superare la soglia di spesa) compare questo
          riquadro: approvi con <Kbd>a</Kbd>, rifiuti con <Kbd>r</Kbd>, e puoi lasciare una nota per gli agenti.
        </p>
      ),
      mock: <ApprovalMockup />,
    },
    {
      id: "events",
      hash: "#runs",
      target: ".area-events",
      title: "Eventi in tempo reale",
      body: (
        <p>
          Ogni chiamata ai modelli, strumento usato, file scritto e avviso appare qui mentre succede. <Kbd>f</Kbd> mostra solo
          gli eventi del passo selezionato.
        </p>
      ),
    },
    {
      id: "monitor",
      hash: "#monitor",
      target: ".area-chart",
      title: "Monitor",
      body: (
        <p>
          Attività minuto per minuto, divisa per provider: chiamate, costo o token (<Kbd>c</Kbd> <Kbd>s</Kbd> <Kbd>k</Kbd>), da 15
          minuti a 24 ore. Sotto vedi cosa sta girando adesso e la spesa di oggi per provider.
        </p>
      ),
      mock: <BarsMockup />,
    },
    {
      id: "knowledge",
      hash: "#knowledge",
      target: ".main",
      title: "Cosa ha imparato",
      body: (
        <p>
          L'onboarding scrive qui la descrizione del progetto, i comandi, il modello delle minacce e un brief per ogni tipo di
          agente. Le ricerche e gli audit di sicurezza si aggiungono nel tempo. Sono file Markdown: puoi leggerli e correggerli.
        </p>
      ),
    },
    {
      id: "connections",
      hash: "#settings/connections",
      target: ".settings__body",
      title: "Sistemi esterni",
      body: (
        <>
          <p>
            In <b>Connessioni</b> aggiungi le API con cui vuoi integrarti: Microsoft Graph, un gestionale OData o SOAP, qualsiasi
            REST o GraphQL. Le credenziali restano sul server: gli agenti vedono solo il nome della connessione.
          </p>
          <p>
            «Esplora con gli agenti» avvia chiamate di prova vere, decise in base alle risposte, e salva una guida con le risposte
            registrate. Se nella richiesta di una feature indichi la connessione, l'esplorazione avviene nello stesso run. Di
            default è tutto in sola lettura; le scritture solo su sandbox, con la tua approvazione per ogni chiamata.
          </p>
        </>
      ),
    },
    {
      id: "assistant",
      hash: "#assistant",
      target: ".asst__chat",
      title: "Chiedi all'assistente",
      body: (
        <>
          <p>
            Non sai da dove partire? Scrivi cosa vuoi ottenere, per esempio «voglio aggiungere l'export CSV degli ordini, predisponi
            tutto». L'assistente (Sonnet) controlla progetti, chiavi e onboarding, ti fa una domanda alla volta e scrive con te una
            richiesta precisa.
          </p>
          <p>
            Ogni azione arriva come scheda da approvare: avviare un run, clonare un repository, cambiare le impostazioni. Puoi
            modificare i campi prima di approvare. Niente parte senza il tuo «Approva».
          </p>
        </>
      ),
    },
    {
      id: "phone",
      hash: "#settings/messaging",
      target: ".settings__body",
      title: "Decidi dal telefono",
      body: (
        <p>
          Collega un bot Telegram: ricevi le notifiche e approvi o rifiuti con un tocco, senza esporre il pannello su internet.
          Discord riceve solo le notifiche.
        </p>
      ),
      mock: <TelegramMockup />,
    },
    {
      id: "try",
      hash: "#runs",
      title: "Prova adesso",
      body: (
        <>
          <p>
            Il modo più rapido per vedere tutto in azione: creo un piccolo progetto demo (un'API con un paio di difetti voluti) e
            preparo un onboarding in simulazione. Ti basta premere «Avvia run».
          </p>
          <p className="dim small">
            La simulazione non chiama nessun provider e non conta nei limiti. Quando vorrai lavorare davvero, aggiungi una chiave
            e il tuo progetto. La lista dei primi passi resta in <Kbd>?</Kbd>.
          </p>
        </>
      ),
      action: { label: "Crea progetto demo", run: actions.demo },
    },
  ];
}
