export type Price = { job: string; trade: string; low: number; high: number };
export type Visit = {
  id: number;
  pro: string;
  job: string;
  low: number;
  high: number;
  starts: string;
  status: "waiting" | "booked";
};
export type Times = { pro: string; price: string; starts: string[] };
export type Answer = {
  action: "ask" | "quote" | "pick_time" | "propose" | "emergency" | "decline";
  reply: string;
  prices: Price[];
  times: Times[];
  visits: Visit[];
};

async function post<T>(path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error("I can't reach the server. Check your connection and try again.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(typeof data?.detail === "string" ? data.detail : "That didn't work. Please try again.");
  }
  return data as T;
}

export const startChat = () => post<{ conversation_id: number; practice: boolean }>("/api/conversations");
export const sendMessage = (chat: number, message: string) =>
  post<Answer>("/api/chat", { conversation_id: chat, message });
export const confirmVisit = (chat: number, visit: number) =>
  post<Visit>(`/api/conversations/${chat}/visits/${visit}/confirm`);
