"use client";

import { useEffect, useRef, useState } from "react";
import { api, streamChat, type Source } from "@/lib/api";
import { Markdown, SourceList } from "./Markdown";

type Turn = {
  role: "user" | "assistant";
  content: string;
  sources: Source[];
  model?: string | null;
  streaming?: boolean;
  error?: string;
};

const STARTERS: Record<"explain" | "socratic", string[]> = {
  explain: ["Give me an overview of the main ideas", "Explain the hardest concept simply", "What should I learn first?"],
  socratic: ["Help me understand the key mechanism", "Test my reasoning on the main argument"],
};

export function ChatView({
  mode,
  hasDocs,
  onCite,
  modelLabel,
}: {
  mode: "explain" | "socratic";
  hasDocs: boolean;
  onCite: (s: Source) => void;
  modelLabel: (id: string) => string;
}) {
  const [turns, setTurns] = useState<Turn[]>([]);
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const end = useRef<HTMLDivElement>(null);

  useEffect(() => {
    api
      .messages()
      .then((ms) =>
        setTurns(ms.reverse().map((m) => ({ role: m.role, content: m.content, sources: m.citations ?? [], model: m.model }))),
      )
      .catch(() => {});
  }, []);

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [turns]);

  async function send(text: string) {
    text = text.trim();
    if (!text || busy) return;
    setInput("");
    setBusy(true);
    setTurns((t) => [...t, { role: "user", content: text, sources: [] }, { role: "assistant", content: "", sources: [], streaming: true }]);
    const update = (fn: (t: Turn) => Turn) => setTurns((ts) => [...ts.slice(0, -1), fn(ts[ts.length - 1])]);
    try {
      for await (const ev of streamChat(text, mode)) {
        if (ev.type === "sources") update((t) => ({ ...t, sources: ev.sources }));
        else if (ev.type === "token") update((t) => ({ ...t, content: t.content + ev.text }));
        else if (ev.type === "done") update((t) => ({ ...t, model: ev.model }));
        else if (ev.type === "error") update((t) => ({ ...t, error: ev.message }));
      }
    } catch (e) {
      update((t) => ({ ...t, error: (e as Error).message }));
    } finally {
      update((t) => ({ ...t, streaming: false }));
      setBusy(false);
    }
  }

  return (
    <div className="chat">
      <div className="thread">
        {turns.length === 0 && (
          <div className="empty">
            <h2>{mode === "socratic" ? "Learn by reasoning it out" : "Ask anything about your material"}</h2>
            <p className="muted">
              {hasDocs
                ? mode === "socratic"
                  ? "The tutor guides you with questions instead of handing you the answer."
                  : "Answers are grounded in your PDF, with page citations you can check."
                : "Upload a PDF on the left to get started."}
            </p>
            {hasDocs && (
              <div className="starters">
                {STARTERS[mode].map((s) => (
                  <button key={s} className="secondary" onClick={() => send(s)}>
                    {s}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {turns.map((t, i) => (
          <div key={i} className={`turn ${t.role}`}>
            {t.role === "user" ? (
              <p>{t.content}</p>
            ) : (
              <>
                {t.content ? <Markdown text={t.content} sources={t.sources} onCite={onCite} /> : t.streaming && <p className="muted typing">Reading your material…</p>}
                {t.error && <p className="error">{t.error}</p>}
                {!t.streaming && <SourceList sources={t.sources} onCite={onCite} />}
                {t.model && <div className="model-tag">{modelLabel(t.model)}</div>}
              </>
            )}
          </div>
        ))}
        <div ref={end} />
      </div>
      <form
        className="composer"
        onSubmit={(e) => {
          e.preventDefault();
          send(input);
        }}
      >
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send(input);
            }
          }}
          placeholder={hasDocs ? (mode === "socratic" ? "Tell the tutor what you want to understand…" : "Ask about your material…") : "Upload a PDF first"}
          disabled={!hasDocs}
          rows={2}
          maxLength={4000}
        />
        <button type="submit" disabled={!hasDocs || busy || !input.trim()}>
          Send
        </button>
      </form>
    </div>
  );
}
