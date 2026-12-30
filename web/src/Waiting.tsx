import { useEffect, useState } from "react";

/** Water running through a pipe, with what's happening in words. CSS keeps it hidden for the first
 *  0.4 seconds, so a quick answer never flashes a loading screen. */
export function Waiting({ text, big = false }: { text: string; big?: boolean }) {
  const [slow, setSlow] = useState(false);

  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 6000);
    return () => clearTimeout(timer);
  }, []);

  return (
    <div className={big ? "loading big" : "loading"} role="status">
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d="M12 3s6.5 7 6.5 11.5a6.5 6.5 0 0 1-13 0C5.5 10 12 3 12 3Z" />
      </svg>
      <div className="pipe" aria-hidden="true">
        <i />
      </div>
      <p>{text}</p>
      {slow && <p className="slow">Still going. If the server was asleep, waking it can take a minute.</p>}
    </div>
  );
}
