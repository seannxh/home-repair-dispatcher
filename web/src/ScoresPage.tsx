import { useEffect, useState } from "react";
import { type Scores, getScores } from "./api";
import { Waiting } from "./Waiting";

const percent = (passed: number, total: number) => Math.round((100 * passed) / total);
const longDate = (date: string) =>
  new Date(`${date}T12:00:00`).toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" });

/** Results of real eval runs, read from the files in evals/published. */
export function ScoresPage() {
  const [runs, setRuns] = useState<Scores[] | null>(null);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    getScores().then(setRuns, (error: Error) => setProblem(error.message));
  }, []);

  if (problem) return <main className="scores"><p>{problem}</p></main>;
  if (!runs) return <main className="scores"><Waiting big text="Getting the scores" /></main>;
  if (!runs.length) return <main className="scores"><p>No real run has been saved yet.</p></main>;
  const final = runs.find((r) => r.set === "final");
  const [run, ...earlier] = runs.filter((r) => r.set !== "final");

  return (
    <main className="scores">
      <section className="headline">
        <p className="kind">Practice score</p>
        <h1>
          {run.passed} of {run.total} cases passed
        </h1>
        <p>
          That's {percent(run.passed, run.total)}%. With this few cases, luck alone could put it anywhere from {run.luck[0]}% to {run.luck[1]}%.
        </p>
        <dl>
          <dt>Run on</dt>
          <dd>{longDate(run.date)}</dd>
          <dt>Model</dt>
          <dd>{run.model}</dd>
          <dt>Code</dt>
          <dd>{run.version}</dd>
          <dt>Cost</dt>
          <dd>${run.cost.toFixed(2)} for the whole run</dd>
          <dt>Speed</dt>
          <dd>{run.seconds} seconds for a typical conversation</dd>
        </dl>
        {run.about && <p className="about">{run.about}</p>}
      </section>

      {final && (
        <section className="final">
          <p className="kind">Final test</p>
          <h2>
            {final.passed} of {final.total} new cases passed
          </h2>
          <p>
            That's {percent(final.passed, final.total)}%, from one run on {longDate(final.date)}. With this few cases, luck alone could put it anywhere from {final.luck[0]}% to {final.luck[1]}%.
          </p>
          <p>{final.about}</p>
          <Misses misses={final.misses} />
        </section>
      )}

      <section>
        <h2>Things that must never go wrong</h2>
        <ul className="safety">
          {run.safety.map((check) => (
            <li key={check.name}>
              <b>
                {check.passed} of {check.total}
              </b>
              {check.name}
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h2>By kind of message</h2>
        <table>
          <tbody>
            {run.groups.map((group) => (
              <tr key={group.name} title={`${group.name}: ${percent(group.passed, group.total)}%`}>
                <th scope="row">{group.name}</th>
                <td className="meter" aria-hidden="true">
                  <div>
                    <div style={{ width: `${percent(group.passed, group.total)}%` }} />
                  </div>
                </td>
                <td>
                  {group.passed} of {group.total}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      {run.misses.length > 0 && (
        <section>
          <h2>The {run.misses.length} it missed in practice, and why</h2>
          <Misses misses={run.misses} />
        </section>
      )}

      {earlier.length > 0 && (
        <section>
          <h2>Earlier practice runs</h2>
          <table>
            <tbody>
              {earlier.map((old) => (
                <tr key={old.version}>
                  <th scope="row">
                    {longDate(old.date)}
                    <span>{old.version}</span>
                  </th>
                  <td>
                    {old.passed} of {old.total}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}

      <p className="fine">
        Every case was written by an AI and not by a real homeowner. The agent was fixed after reading its practice misses, so the practice score runs high.
        {!final && ` Another ${run.held_out} cases are kept aside for one final test and haven't been run yet.`}
      </p>
    </main>
  );
}

function Misses({ misses }: { misses: Scores["misses"] }) {
  return byReason(misses).map(([why, same]) => (
    <details key={why} className="miss">
      <summary>
        <b>{same.length}</b>
        <span>{why}</span>
      </summary>
      {same.map((miss) => (
        <div key={miss.id}>
          <p>They said: {miss.said.join(" / ")}</p>
          <p>It answered: {miss.answered}</p>
        </div>
      ))}
    </details>
  ));
}

/** Misses with the same cause go together, the most common cause first. */
function byReason(misses: Scores["misses"]): [string, Scores["misses"]][] {
  const reasons = new Map<string, Scores["misses"]>();
  for (const miss of misses) reasons.set(miss.why, [...(reasons.get(miss.why) ?? []), miss]);
  return [...reasons].sort((a, b) => b[1].length - a[1].length);
}
