// Thin client for the StudyLab FastAPI backend. The session token lives in localStorage
// (no registration); a 401 transparently starts a fresh anonymous session.

export const API_BASE = process.env.NEXT_PUBLIC_API_BASE ?? "http://localhost:8000";
const TOKEN_KEY = "studylab.token";

export type Source = { id: string; document_id: string; filename: string; page: number; excerpt: string };
export type Doc = {
  id: string;
  filename: string;
  page_count: number;
  status: "processing" | "ready" | "failed";
  concepts_status: "pending" | "extracting" | "ready" | "failed";
  error: string | null;
  concept_count: number;
  question_count: number;
};
export type Concept = {
  id: number;
  name: string;
  summary: string;
  pages: number[];
  mastery: number;
  attempts: number;
  status: "untested" | "gap" | "learning" | "mastered";
};
export type Mistake = { id: number; misconception: string; count: number; concept: string | null };
export type Progress = {
  concepts: Concept[];
  mistakes: Mistake[];
  stats: { attempts: number; avg_score: number; correct: number };
};
export type Question = { id: number; prompt: string; pages: number[]; concept_id: number | null; concept: string | null; filename: string | null };
export type Evaluation = {
  question_id: number;
  concept: string | null;
  score: number;
  verdict: "correct" | "partial" | "incorrect";
  feedback: string;
  misconception: string | null;
  repeated_misconception: boolean;
  misconception_count: number;
  correct_explanation: string;
  follow_up_question: string | null;
  sources: Source[];
  model: string | null;
};
export type StoredMessage = {
  id: number;
  role: "user" | "assistant";
  mode: string;
  content: string;
  citations: Source[];
  model: string | null;
};
export type ModelOption = { id: string; label: string };

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function ensureToken(): Promise<string> {
  let token = localStorage.getItem(TOKEN_KEY);
  if (!token) {
    const res = await fetch(`${API_BASE}/api/sessions`, { method: "POST" });
    if (!res.ok) throw new ApiError(res.status, await errorText(res));
    token = (await res.json()).token as string;
    localStorage.setItem(TOKEN_KEY, token);
  }
  return token;
}

async function errorText(res: Response): Promise<string> {
  try {
    const body = await res.json();
    return typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
  } catch {
    return res.statusText;
  }
}

async function request(path: string, init: RequestInit = {}, retry = true): Promise<Response> {
  const token = await ensureToken();
  const res = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: { ...(init.headers ?? {}), Authorization: `Bearer ${token}` },
  });
  if (res.status === 401 && retry) {
    localStorage.removeItem(TOKEN_KEY);
    return request(path, init, false);
  }
  if (!res.ok) throw new ApiError(res.status, await errorText(res));
  return res;
}

const json = async <T,>(path: string, init?: RequestInit): Promise<T> => (await request(path, init)).json();
const post = <T,>(path: string, body?: unknown) =>
  json<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });

export const api = {
  ensureSession: ensureToken,
  models: async () => {
    const res = await fetch(`${API_BASE}/api/models`);
    if (!res.ok) throw new ApiError(res.status, await errorText(res));
    return (await res.json()) as { default: string; models: ModelOption[] };
  },
  session: () => json<{ session_id: string; chat_model: string; tutor_config: string }>("/api/session"),
  setModel: (chat_model: string) =>
    json<{ chat_model: string }>("/api/session", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_model }),
    }),
  documents: () => json<Doc[]>("/api/documents"),
  upload: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return json<Doc>("/api/documents", { method: "POST", body: form });
  },
  deleteDocument: (id: string) => json(`/api/documents/${id}`, { method: "DELETE" }),
  page: (docId: string, page: number) =>
    json<{ filename: string; page: number; chunks: string[] }>(`/api/documents/${docId}/pages/${page}`),
  messages: () => json<StoredMessage[]>("/api/messages"),
  progress: () => json<Progress>("/api/progress"),
  nextQuestion: (concept_id?: number) => post<Question>("/api/exam/next", { concept_id: concept_id ?? null }),
  answer: (question_id: number, answer: string) => post<Evaluation>("/api/exam/answer", { question_id, answer }),
  summary: () => post<{ markdown: string }>("/api/summary"),
  deleteSession: async () => {
    await request("/api/session", { method: "DELETE" });
    localStorage.removeItem(TOKEN_KEY);
  },
};

export type ChatEvent =
  | { type: "sources"; sources: Source[] }
  | { type: "token"; text: string }
  | { type: "done"; cited: string[]; model: string | null }
  | { type: "error"; message: string };

/** POST /api/chat and yield server-sent events as they arrive. */
export async function* streamChat(message: string, mode: "explain" | "socratic"): AsyncGenerator<ChatEvent> {
  const res = await request("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, mode }),
  });
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let sep: number;
    while ((sep = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      const payload = JSON.parse(data);
      if (event === "sources") yield { type: "sources", sources: payload };
      else if (event === "token") yield { type: "token", text: payload.t };
      else if (event === "done") yield { type: "done", cited: payload.cited, model: payload.model ?? null };
      else if (event === "error") yield { type: "error", message: payload.message };
    }
  }
}
