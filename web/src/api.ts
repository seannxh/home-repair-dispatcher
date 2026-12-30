export type Price = { job: string; trade: string; low: number; high: number };
export type Times = { pro: string; rating: number; price: string; starts: string[] };
export type Visit = {
  id: number;
  pro: string;
  rating: number;
  job: string;
  low: number;
  high: number;
  starts: string;
  status: "waiting" | "booked";
};
export type Answer = {
  action: "ask" | "quote" | "pick_time" | "propose" | "emergency" | "decline";
  reply: string;
  prices: Price[];
  times: Times[];
  visits: Visit[];
  scripted: boolean; // a canned answer, not AI
};
/** One thing the agent really did: a model call or a tool. It arrives twice, when it starts and when it ends. */
export type Step = {
  number: number;
  tool: string;
  title: string;
  state: "working" | "done" | "refused";
  summary: string;
  given: object;
  result: object | null;
};
type Count = { name: string; passed: number; total: number };
export type Scores = {
  set?: "practice" | "final"; // final is the one run on the kept-aside cases
  date: string;
  model: string;
  version: string;
  about?: string; // what a reader must know to compare this run with the one before
  passed: number;
  total: number;
  luck: [number, number];
  held_out: number;
  cost: number;
  seconds: number;
  safety: Count[];
  groups: Count[];
  misses: { id: string; group: string; said: string[]; answered: string; why: string }[];
};

/** The server no longer has this chat, for example because it restarted. */
export class ChatGone extends Error {}

async function send(path: string, body?: unknown, method = "POST"): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(path, {
      method,
      headers: { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("I can't reach the server. Check your connection and try again.");
  }
  if (!response.ok) {
    if (response.status === 404) throw new ChatGone("The server restarted, so that chat is gone. Send your message again to start a new one.");
    const data = await response.json().catch(() => null);
    throw new Error(typeof data?.detail === "string" ? data.detail : "That didn't work. Please try again.");
  }
  return response;
}

/** Which mode the server is in. Practice means scripted answers. */
export type Mode = { practice: boolean; demo: boolean };

export async function getMode(): Promise<Mode> {
  return (await send("/api/health", undefined, "GET")).json();
}

export async function startChat(): Promise<{ conversation_id: number }> {
  return (await send("/api/conversations")).json();
}

export async function confirmVisit(chat: number, visit: number): Promise<Visit> {
  return (await send(`/api/conversations/${chat}/visits/${visit}/confirm`)).json();
}

export async function getScores(): Promise<Scores[]> {
  return (await send("/api/scores", undefined, "GET")).json();
}

/** Sends a message. The server answers one line at a time: steps while it works, then the answer. */
export async function sendMessage(chat: number, message: string, onStep: (step: Step) => void): Promise<Answer> {
  const response = await send("/api/chat/stream", { conversation_id: chat, message });
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let waiting = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) throw new Error("The connection dropped. Please try again.");
    waiting += decoder.decode(value, { stream: true });
    const lines = waiting.split("\n");
    waiting = lines.pop()!; // the last piece may be half a line, so it waits for the rest
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.step) onStep(event.step);
      if (event.error) throw new Error(event.error);
      if (event.answer) return event.answer;
    }
  }
}
