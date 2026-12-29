import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { type Price, type Times, type Visit, confirmVisit, sendMessage, startChat } from "./api";

type Line = { from: "you" | "agent" | "error"; text: string; danger?: boolean; prices?: Price[]; times?: Times[] };

const EXAMPLES = ["My toilet won't stop running", "Kitchen sink is clogged", "AC is blowing warm air"];
const dollars = (low: number, high: number) => `$${low.toLocaleString("en-US")} to $${high.toLocaleString("en-US")}`;

export function App() {
  const [lines, setLines] = useState<Line[]>([]);
  const [visits, setVisits] = useState<Visit[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [practice, setPractice] = useState(false);
  const chat = useRef<number | null>(null);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (lines.length) end.current?.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "end" });
  }, [lines, visits, busy]);

  const add = (line: Line) => setLines((old) => [...old, line]);

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    setDraft("");
    setBusy(true);
    add({ from: "you", text: message });
    try {
      if (chat.current === null) {
        const started = await startChat();
        chat.current = started.conversation_id;
        setPractice(started.practice);
      }
      const answer = await sendMessage(chat.current, message);
      add({
        from: "agent",
        text: answer.reply,
        danger: answer.action === "emergency",
        prices: answer.prices,
        times: answer.times,
      });
      setVisits(answer.visits);
    } catch (problem) {
      add({ from: "error", text: (problem as Error).message });
      setDraft((typed) => typed || message);
    } finally {
      setBusy(false);
    }
  }

  async function confirm(visit: Visit) {
    if (chat.current === null || confirming !== null) return;
    setConfirming(visit.id);
    try {
      const booked = await confirmVisit(chat.current, visit.id);
      setVisits((old) => old.map((v) => (v.id === booked.id ? booked : v)));
    } catch (problem) {
      add({ from: "error", text: (problem as Error).message });
      setVisits((old) => old.filter((v) => v.id !== visit.id));
    } finally {
      setConfirming(null);
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault();
    void send(draft);
  }

  function enterSends(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void send(draft);
    }
  }

  return (
    <main>
      <header>
        <h1>What needs fixing?</h1>
        <p>Say what's going on. You'll get a rough price, and a plumber's visit if you want one.</p>
        {practice && <p className="practice">Practice mode: these are canned answers, not AI.</p>}
      </header>

      <section className="chat" aria-live="polite" aria-label="Conversation">
        {lines.length === 0 && (
          <div className="examples">
            {EXAMPLES.map((example) => (
              <button key={example} type="button" onClick={() => void send(example)}>
                {example}
              </button>
            ))}
          </div>
        )}
        {lines.map((line, i) => (
          <article key={i} className={`line ${line.from}${line.danger ? " danger" : ""}`} role={line.danger ? "alert" : undefined}>
            {line.danger && <strong>Do this now</strong>}
            <p>{line.text}</p>
            {line.prices?.map((price) => (
              <div className="price" key={price.job}>
                <span>{price.job}</span>
                <b>{dollars(price.low, price.high)}</b>
              </div>
            ))}
            {i === lines.length - 1 &&
              line.times?.map((open) => (
                <div className="times" key={open.pro}>
                  <span>
                    {open.pro}, {open.price}
                  </span>
                  {open.starts.map((starts) => (
                    <button key={starts} type="button" disabled={busy} onClick={() => void send(`${starts} with ${open.pro}`)}>
                      {starts}
                    </button>
                  ))}
                </div>
              ))}
          </article>
        ))}
        {busy && <p className="working">Looking into it</p>}
        {visits.map((visit) => (
          <article key={visit.id} className={`visit ${visit.status}`}>
            <h2>{visit.status === "booked" ? "Booked" : "Waiting for your yes"}</h2>
            <dl>
              <dt>Who</dt>
              <dd>{visit.pro}</dd>
              <dt>When</dt>
              <dd>{visit.starts}</dd>
              <dt>{visit.job}</dt>
              <dd>{dollars(visit.low, visit.high)}</dd>
            </dl>
            {visit.status === "waiting" && (
              <button type="button" disabled={confirming !== null || busy} onClick={() => void confirm(visit)}>
                {confirming === visit.id ? "Booking" : "Confirm visit"}
              </button>
            )}
          </article>
        ))}
        <div ref={end} />
      </section>

      <form onSubmit={submit}>
        <label htmlFor="message">Your message</label>
        <textarea
          id="message"
          rows={2}
          maxLength={2000}
          value={draft}
          placeholder="Water under my kitchen sink"
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={enterSends}
        />
        <button type="submit" disabled={busy || !draft.trim()}>
          Send
        </button>
        <small>Smell gas, or see smoke or fire? Leave now, then call 911 from outside.</small>
      </form>
    </main>
  );
}
