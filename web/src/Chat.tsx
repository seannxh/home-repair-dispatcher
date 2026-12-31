import { type FormEvent, type KeyboardEvent, useEffect, useRef, useState } from "react";
import { ChatGone, type Mode, type Price, type Step, type Times, type Visit, confirmVisit, getMode, sendMessage, startChat } from "./api";
import { PlumberCards } from "./PlumberCards";
import { type Turn, StepsPanel } from "./StepsPanel";
import { Waiting } from "./Waiting";

type Line = { from: "you" | "agent" | "error"; text: string; danger?: boolean; prices?: Price[]; times?: Times[]; by?: string };

const EXAMPLES = ["My toilet won't stop running", "Kitchen sink is clogged", "AC is blowing warm air"];
const dollars = (low: number, high: number) => `$${low.toLocaleString("en-US")} to $${high.toLocaleString("en-US")}`;

export function Chat() {
  const [lines, setLines] = useState<Line[]>([]);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [visits, setVisits] = useState<Visit[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [mode, setMode] = useState<Mode | null>(null);
  const [checking, setChecking] = useState(true); // asking the server which mode it's in
  const chat = useRef<number | null>(null);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (lines.length) end.current?.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "nearest" });
  }, [lines, visits, busy]);

  useEffect(() => {
    // Without an answer the page still works, just with no notice.
    getMode()
      .then(setMode, () => {})
      .finally(() => setChecking(false));
  }, []);

  const add = (line: Line) => setLines((old) => [...old, line]);

  // A step arrives when it starts and again when it ends. The second one replaces the first.
  function showStep(step: Step) {
    setTurns((old) => {
      const now = old[old.length - 1];
      const others = now.steps.filter((s) => s.number !== step.number);
      return [...old.slice(0, -1), { ...now, steps: [...others, step] }];
    });
  }

  function forget() {
    chat.current = null;
    setLines([]);
    setTurns([]);
    setVisits([]);
  }

  async function send(text: string) {
    const message = text.trim();
    if (!message || busy) return;
    setDraft("");
    setBusy(true);
    add({ from: "you", text: message });
    setTurns((old) => [...old, { message, steps: [] }]);
    try {
      if (chat.current === null) {
        const started = await startChat();
        chat.current = started.conversation_id;
      }
      const answer = await sendMessage(chat.current, message, showStep);
      add({
        from: "agent",
        text: answer.reply,
        danger: answer.action === "emergency",
        prices: answer.prices,
        times: answer.times,
        by: answer.scripted ? "Scripted answer" : "Answered by Claude",
      });
      setVisits(answer.visits);
      setMode((old) => old && { ...old, practice: answer.scripted });
    } catch (problem) {
      if (problem instanceof ChatGone) forget();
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
      if (problem instanceof ChatGone) forget();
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

  const doing = turns[turns.length - 1]?.steps.find((step) => step.state === "working")?.title;

  return (
    <main className="desk">
      <section className="chat" aria-live="polite" aria-label="Conversation">
        <div className="intro">
          <h1>What needs fixing?</h1>
          <p>Say what's going on. You'll get a rough price, and a plumber's visit if you want one.</p>
        </div>
        {checking && !busy && <Waiting text="Connecting to the server" />}
        {mode?.demo && (
          <p className="practice">
            <strong>This is a demo.</strong> The plumbers are made up and nothing is really booked.{" "}
            {mode.practice
              ? "Right now the answers are scripted instead of AI."
              : "Claude, a real AI, answers until the demo's daily budget runs out. Then scripted answers take over. Your messages are sent to Claude."}{" "}
            Please don't type personal details.{" "}
            {mode.saves_chats
              ? "Your chat is saved, so a restart doesn't lose it. It closes after 30 minutes without use, and is then deleted the next time the site is awake."
              : "This site doesn't save chats."}{" "}
            The AI's test results are on the <a href="#scores">Scores page</a>.
          </p>
        )}
        {mode?.practice && !mode.demo && <p className="practice">Practice mode: these are canned answers, not AI. The steps are real.</p>}
        {lines.length === 0 && (
          <div className="examples">
            {EXAMPLES.map((example) => (
              <button key={example} type="button" className="quiet" onClick={() => void send(example)}>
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
            {i === lines.length - 1 && !!line.times?.length && (
              <PlumberCards plumbers={line.times} busy={busy} onPick={(starts, pro) => void send(`${starts} with ${pro}`)} />
            )}
            {mode?.demo && line.by && <small className="by">{line.by}</small>}
          </article>
        ))}
        {busy && <Waiting text={doing ?? "Reading your message"} />}
        {visits.map((visit) => (
          <article key={visit.id} className={`visit ${visit.status}`}>
            <h2>{visit.status === "booked" ? (mode?.demo ? "Booked in the demo, not for real" : "Your visit is booked") : "Held for you, not booked yet"}</h2>
            <dl>
              <dt>Who</dt>
              <dd>
                {visit.pro}, rated {visit.rating}
              </dd>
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
            {confirming === visit.id && <Waiting text="Booking your visit" />}
          </article>
        ))}
        <div ref={end} className="end" />
      </section>

      <StepsPanel turns={turns} />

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
        <small>
          Smell gas, or see smoke or fire? Leave now, then call 911 from outside. This is a demo with made-up plumbers.
        </small>
      </form>
    </main>
  );
}
