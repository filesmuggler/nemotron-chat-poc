"use client";

import { useCallback, useEffect, useState } from "react";
import { ChatView } from "@/components/ChatView";
import { ExamView } from "@/components/ExamView";
import { Markdown } from "@/components/Markdown";
import { Sidebar } from "@/components/Sidebar";
import { SourcePanel } from "@/components/SourcePanel";
import { api, type Doc, type ModelOption, type Progress, type Source } from "@/lib/api";

type Mode = "explain" | "socratic" | "exam";

const MODES: { id: Mode; label: string; hint: string }[] = [
  { id: "explain", label: "Explain", hint: "Grounded answers with citations" },
  { id: "socratic", label: "Socratic", hint: "Guided questions, not answers" },
  { id: "exam", label: "Oral exam", hint: "Check what you really understand" },
];

export default function Home() {
  const [ready, setReady] = useState(false);
  const [sessionKey, setSessionKey] = useState(0);
  const [mode, setMode] = useState<Mode>("explain");
  const [docs, setDocs] = useState<Doc[]>([]);
  const [progress, setProgress] = useState<Progress | null>(null);
  const [source, setSource] = useState<Source | null>(null);
  const [focus, setFocus] = useState<{ id: number; name: string } | null>(null);
  const [summary, setSummary] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [models, setModels] = useState<ModelOption[]>([]);
  const [model, setModel] = useState<string>("");
  const [modelError, setModelError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [d, p] = await Promise.all([api.documents(), api.progress()]);
      setDocs(d);
      setProgress(p);
      setError(null);
    } catch (e) {
      setError(`Cannot reach the StudyLab API: ${(e as Error).message}`);
    }
  }, []);

  useEffect(() => {
    api
      .ensureSession()
      .then(async () => {
        const [m, s] = await Promise.all([api.models(), api.session()]);
        setModels(m.models);
        setModel(s.chat_model);
        setReady(true);
      })
      .then(refresh)
      .catch((e) => setError(`Cannot reach the StudyLab API: ${(e as Error).message}`));
  }, [refresh, sessionKey]);

  // Poll while documents are being indexed or concepts extracted.
  const pending = docs.some((d) => d.status === "processing" || d.concepts_status === "extracting");
  useEffect(() => {
    if (!pending) return;
    const t = setInterval(refresh, 2000);
    return () => clearInterval(t);
  }, [pending, refresh]);

  const modelLabel = useCallback((id: string) => models.find((m) => m.id === id)?.label ?? id.split("/").pop() ?? id, [models]);

  async function changeModel(id: string) {
    const previous = model;
    setModel(id);
    setModelError(null);
    try {
      await api.setModel(id);
    } catch (e) {
      setModel(previous);
      setModelError((e as Error).message);
    }
  }

  const hasDocs = docs.some((d) => d.status === "ready");
  const hasQuestions = docs.some((d) => d.question_count > 0);

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">◆</span> StudyLab
          <span className="tagline">Don&apos;t just read it. Learn it.</span>
        </div>
        <div className="modes" role="tablist">
          {MODES.map((m) => (
            <button key={m.id} role="tab" aria-selected={mode === m.id} className={mode === m.id ? "active" : ""} onClick={() => setMode(m.id)} title={m.hint}>
              {m.label}
            </button>
          ))}
        </div>
        <label className="model-picker" title={modelError ?? "Model used for tutoring, exam questions, grading and summaries"}>
          <span>Model</span>
          <select value={model} onChange={(e) => changeModel(e.target.value)} disabled={!models.length}>
            {models.map((m) => (
              <option key={m.id} value={m.id}>
                {m.label}
              </option>
            ))}
          </select>
        </label>
      </header>

      {error && <div className="banner error">{error}</div>}
      {modelError && <div className="banner error">Could not switch model: {modelError}</div>}

      <div className="layout">
        {ready && (
          <Sidebar
            key={sessionKey}
            docs={docs}
            progress={progress}
            onDocsChanged={refresh}
            onQuizConcept={(c) => {
              setFocus({ id: c.id, name: c.name });
              setMode("exam");
            }}
            onSummary={async () => {
              setSummary("Writing your summary…");
              try {
                setSummary((await api.summary()).markdown);
              } catch (e) {
                setSummary(`Could not create a summary: ${(e as Error).message}`);
              }
            }}
            onReset={async () => {
              await api.deleteSession();
              setDocs([]);
              setProgress(null);
              setSource(null);
              setFocus(null);
              setReady(false);
              setSessionKey((k) => k + 1);
            }}
          />
        )}
        <main className="main" key={`${sessionKey}-${mode === "exam" ? "exam" : "chat"}`}>
          {ready &&
            (mode === "exam" ? (
              <ExamView
                hasDocs={hasDocs}
                hasQuestions={hasQuestions}
                focus={focus}
                onClearFocus={() => setFocus(null)}
                onAnswered={refresh}
                onCite={setSource}
                modelLabel={modelLabel}
              />
            ) : (
              <ChatView key={mode} mode={mode} hasDocs={hasDocs} onCite={setSource} modelLabel={modelLabel} />
            ))}
        </main>
        {source && <SourcePanel source={source} onClose={() => setSource(null)} />}
      </div>

      {summary && (
        <div className="modal-backdrop" onClick={() => setSummary(null)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <button className="icon-btn close" onClick={() => setSummary(null)} aria-label="Close summary">
              ×
            </button>
            <Markdown text={summary} />
          </div>
        </div>
      )}
    </div>
  );
}
