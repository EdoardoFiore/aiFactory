import { useEffect, useState } from "react";
import type { Answer, Approval, Question } from "../api";

const IMPACT: Record<string, string> = { high: "alto impatto", medium: "medio", low: "basso" };
const COVER: Record<string, string> = { clear: "chiaro", partial: "parziale", open: "aperto" };

/** A round of interview questions from an `ask` step. Every question can be left to the agents
 * ("decidi tu"): it then takes the recommended option and is recorded as an assumption. */
export function Questions(props: {
  pending: Approval;
  onSubmit: (answers: Record<string, Answer>, stop: boolean, note: string) => Promise<void>;
}) {
  const round = props.pending.payload;
  const [answers, setAnswers] = useState<Record<string, Answer>>({});
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  useEffect(() => {
    setAnswers({});
    setNote("");
  }, [props.pending.step_id, round?.round]);
  if (!round) return null;

  const set = (q: Question, a: Answer) => setAnswers((cur) => ({ ...cur, [q.id]: a }));
  const answered = round.questions.filter((q) => {
    const a = answers[q.id];
    return a && (a.delegated || (a.value !== undefined && a.value !== "" && !(Array.isArray(a.value) && !a.value.length)));
  }).length;
  const submit = async (stop: boolean) => {
    setBusy(true);
    try {
      await props.onSubmit(answers, stop, note);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="approval questions" role="region" aria-label="Domande">
      <div className="approval__title">
        {round.title || "Domande"} · turno {round.round} di al massimo {round.max_rounds} · {answered}/{round.questions.length} risposte
      </div>
      {round.summary && <p className="questions__summary">{round.summary}</p>}
      {round.coverage?.length > 0 && (
        <ul className="questions__cover" aria-label="Copertura">
          {round.coverage.map((c) => (
            <li key={c.area} className={`cover cover--${c.status}`} title={c.note || ""}>
              {c.area}: {COVER[c.status] || c.status}
            </li>
          ))}
        </ul>
      )}
      <ol className="questions__list">
        {round.questions.map((q) => {
          const a = answers[q.id] || {};
          const delegated = !!a.delegated;
          return (
            <li key={q.id} className="question">
              <div className="question__text">
                {q.question} <span className={`tag ${q.impact === "high" ? "tag--warn" : ""}`}>{IMPACT[q.impact] || q.impact}</span>
              </div>
              {q.why && <div className="question__why">{q.why}</div>}
              <fieldset className="question__input" disabled={delegated || busy} aria-label={q.question}>
                {q.type === "choice" &&
                  q.options.map((o) => (
                    <label key={o} className="field--check">
                      <input type="radio" name={q.id} checked={a.value === o} onChange={() => set(q, { value: o })} />
                      <span>
                        {o}
                        {o === q.recommended && <em className="question__rec"> (consigliata)</em>}
                      </span>
                    </label>
                  ))}
                {q.type === "multi" &&
                  q.options.map((o) => {
                    const cur = Array.isArray(a.value) ? a.value : [];
                    return (
                      <label key={o} className="field--check">
                        <input
                          type="checkbox"
                          checked={cur.includes(o)}
                          onChange={(e) => set(q, { value: e.target.checked ? [...cur, o] : cur.filter((x) => x !== o) })}
                        />
                        <span>
                          {o}
                          {o === q.recommended && <em className="question__rec"> (consigliata)</em>}
                        </span>
                      </label>
                    );
                  })}
                {(q.type === "text" || q.type === "number") && (
                  <textarea
                    rows={q.type === "number" ? 1 : 2}
                    value={typeof a.value === "string" || typeof a.value === "number" ? String(a.value) : ""}
                    onChange={(e) => set(q, { value: q.type === "number" && e.target.value !== "" && !isNaN(Number(e.target.value)) ? Number(e.target.value) : e.target.value })}
                    placeholder={q.recommended ? `consigliata: ${q.recommended}` : ""}
                  />
                )}
              </fieldset>
              <label className="field--check question__delegate">
                <input type="checkbox" checked={delegated} disabled={busy} onChange={(e) => set(q, e.target.checked ? { delegated: true } : {})} />
                <span>Decidi tu{q.recommended ? ` (${q.recommended.slice(0, 80)})` : ""}</span>
              </label>
            </li>
          );
        })}
      </ol>
      <div className="approval__actions">
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="altro da aggiungere (opzionale)" aria-label="Nota libera" />
        <button className="btn btn--ok" disabled={busy} onClick={() => submit(false)}>
          Invia risposte
        </button>
        <button
          className="btn"
          disabled={busy}
          onClick={() => submit(true)}
          title="Le domande senza risposta prendono l'opzione consigliata; l'intervista finisce qui"
        >
          Basta domande, decidi tu
        </button>
      </div>
      <div className="question__why">Le domande senza risposta prendono l'opzione consigliata e restano registrate come assunzioni.</div>
    </div>
  );
}
