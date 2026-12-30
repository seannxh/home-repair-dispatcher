import type { Times } from "./api";

type Props = { plumbers: Times[]; busy: boolean; onPick: (starts: string, pro: string) => void };

/** One card per open plumber. None is picked for the homeowner. The server decides the order. */
export function PlumberCards({ plumbers, busy, onPick }: Props) {
  return (
    <div className="plumbers">
      {plumbers.map((plumber) => (
        <section className="plumber" key={plumber.pro}>
          <header>
            <h3>{plumber.pro}</h3>
            <b>{plumber.price}</b>
          </header>
          <p className="rating" aria-label={`Rated ${plumber.rating} out of 5`}>
            <svg viewBox="0 0 24 24" aria-hidden="true">
              <path d="m12 2.5 2.9 6.1 6.6.9-4.8 4.6 1.2 6.6-5.9-3.2-5.9 3.2 1.2-6.6L2.5 9.5l6.6-.9Z" />
            </svg>
            {plumber.rating} out of 5
          </p>
          <div className="times">
            {byDay(plumber.starts).map(([day, starts]) => (
              <div key={day}>
                <span>{day}</span>
                {starts.map((start) => (
                  <button
                    key={start}
                    type="button"
                    className="quiet"
                    disabled={busy}
                    aria-label={`${start} with ${plumber.pro}`}
                    onClick={() => onPick(start, plumber.pro)}
                  >
                    {start.split(" at ")[1]}
                  </button>
                ))}
              </div>
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}

/** "Thursday, Dec 31 at 8:00 AM" is grouped under "Thursday, Dec 31". */
function byDay(starts: string[]): [string, string[]][] {
  const days = new Map<string, string[]>();
  for (const start of starts) {
    const day = start.split(" at ")[0];
    days.set(day, [...(days.get(day) ?? []), start]);
  }
  return [...days];
}
