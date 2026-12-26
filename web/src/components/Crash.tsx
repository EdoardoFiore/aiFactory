import { Component, type ReactNode } from "react";

/** A rendering error in one view shows here, with a way back, instead of a blank page. */
export class Crash extends Component<{ children: ReactNode; label?: string }, { error: Error | null }> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error) {
    console.error("view crashed", error);
  }
  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div className="pane crash">
        <p className="bad">✕ Errore nella vista{this.props.label ? ` «${this.props.label}»` : ""}: {String(this.state.error.message || this.state.error)}</p>
        <p className="dim small">Il server e i run non sono toccati: è solo la pagina. Segnala il messaggio qui sopra.</p>
        <button className="btn btn--small" onClick={() => this.setState({ error: null })}>
          Riprova
        </button>{" "}
        <button className="btn btn--small" onClick={() => location.reload()}>
          Ricarica la pagina
        </button>
      </div>
    );
  }
}
