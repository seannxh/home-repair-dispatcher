import { useEffect, useState } from "react";
import { Chat } from "./Chat";
import { ScoresPage } from "./ScoresPage";

const pageFromAddress = () => (window.location.hash === "#scores" ? "scores" : "chat");

export function App() {
  const [page, setPage] = useState(pageFromAddress);

  useEffect(() => {
    const change = () => setPage(pageFromAddress());
    window.addEventListener("hashchange", change);
    return () => window.removeEventListener("hashchange", change);
  }, []);

  return (
    <>
      <header className="top">
        <strong>Home repair dispatcher</strong>
        <nav aria-label="Pages">
          <a href="#chat" aria-current={page === "chat" ? "page" : undefined}>
            Chat
          </a>
          <a href="#scores" aria-current={page === "scores" ? "page" : undefined}>
            Scores
          </a>
        </nav>
      </header>
      {/* The chat stays on the page while hidden, so looking at the scores doesn't lose it. */}
      <div hidden={page !== "chat"}>
        <Chat />
      </div>
      {page === "scores" && <ScoresPage />}
    </>
  );
}
