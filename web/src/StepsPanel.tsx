import type { Step } from "./api";

export type Turn = { message: string; steps: Step[] };

const STATE = { working: "Now", done: "Done", refused: "Refused" };

/** What the agent did for each message, newest message first. */
export function StepsPanel({ turns }: { turns: Turn[] }) {
  const wide = window.matchMedia("(min-width: 60rem)").matches;
  return (
    <details className="steps" open={wide}>
      <summary>What the agent is doing</summary>
      {turns.length === 0 && (
        <p className="empty">Send a message and each step shows up here as it happens: the price it looks up, the plumbers it finds, the visit it holds.</p>
      )}
      {[...turns].reverse().map((turn, i) => (
        <section key={turns.length - i}>
          <h2>{turn.message}</h2>
          <ol>
            {turn.steps.map((step) => (
              <li key={step.number} className={step.state}>
                <div className="step">
                  <b>{step.title}</b>
                  <span className="state">{STATE[step.state]}</span>
                </div>
                {step.summary && <p>{step.summary}</p>}
                {step.result && step.tool !== "ask_model" && (
                  <details className="raw">
                    <summary>
                      <code>{step.tool}</code> data
                    </summary>
                    <pre>{JSON.stringify({ given: step.given, result: step.result }, null, 2)}</pre>
                  </details>
                )}
              </li>
            ))}
          </ol>
        </section>
      ))}
    </details>
  );
}
