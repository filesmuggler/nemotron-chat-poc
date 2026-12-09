"use client";

import { useEffect, useRef, useState } from "react";
import { api, type Evaluation, type Question, type Source } from "@/lib/api";
import { Markdown, SourceList } from "./Markdown";

type Round = { question: Question; answer?: string; result?: Evaluation };

const VERDICT_LABEL = { correct: "Correct", partial: "Partly right", incorrect: "Not yet" } as const;

export function ExamView({
  hasQuestions,
  hasDocs,
  focus,
  onClearFocus,
  onAnswered,
  onCite,
  modelLabel,
}: {
  hasQuestions: boolean;
  hasDocs: boolean;
  focus: { id: number; name: string } | null;
  onClearFocus: () => void;
  onAnswered: () => void;
  onCite: (s: Source) => void;
  modelLabel: (id: string) => string;
}) {
  const [rounds, setRounds] = useState<Round[]>([]);
  const [answer, setAnswer] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const end = useRef<HTMLDivElement>(null);
  const current = rounds[rounds.length - 1];
  const awaitingAnswer = current && !current.result;

  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [rounds, busy]);

  async function next() {
    setError(null);
    setBusy(true);
    try {
      const q = await api.nextQuestion(focus?.id);
      setRounds((r) => [...r, { question: q }]);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  // Asking about a specific concept from the sidebar starts a question right away.
  useEffect(() => {
    if (focus && !busy) next();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focus?.id]);

  async function submit() {
    if (!current || !answer.trim()) return;
    const text = answer.trim();
    setBusy(true);
    setError(null);
    try {
      const result = await api.answer(current.question.id, text);
      setRounds((r) => [...r.slice(0, -1), { ...current, answer: text, result }]);
      setAnswer("");
      onAnswered();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="chat">
      <div className="thread">
        {rounds.length === 0 && (
          <div className="empty">
            <h2>Oral exam</h2>
            <p className="muted">
              Answer in your own words. The examiner checks your answer against the source, spots misconceptions and
              tracks which concepts you have mastered.
            </p>
            {!hasDocs && <p className="muted">Upload a PDF first.</p>}
            {hasDocs && !hasQuestions && <p className="muted">Exam questions are still being prepared from your material; you can start anyway.</p>}
          </div>
        )}
        {rounds.map((r, i) => (
          <div key={i} className="round">
            <div className="turn assistant question">
              <div className="eyebrow">
                Question {i + 1}
                {r.question.concept ? ` · ${r.question.concept}` : ""}
                {r.question.pages?.length ? ` · p.${r.question.pages.join(", ")}` : ""}
              </div>
              <p className="q">{r.question.prompt}</p>
            </div>
            {r.answer && (
              <div className="turn user">
                <p>{r.answer}</p>
              </div>
            )}
            {r.result && <Result result={r.result} onCite={onCite} modelLabel={modelLabel} />}
          </div>
        ))}
        {error && <p className="error">{error}</p>}
        <div ref={end} />
      </div>
      {awaitingAnswer ? (
        <form
          className="composer"
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
        >
          <textarea
            value={answer}
            onChange={(e) => setAnswer(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                submit();
              }
            }}
            placeholder="Explain your answer in your own words…"
            rows={3}
            maxLength={4000}
            autoFocus
          />
          <button type="submit" disabled={busy || !answer.trim()}>
            {busy ? "Assessing…" : "Submit"}
          </button>
        </form>
      ) : (
        <div className="composer actions">
          {focus && (
            <span className="focus">
              Focus: <b>{focus.name}</b>{" "}
              <button className="link" onClick={onClearFocus}>
                clear
              </button>
            </span>
          )}
          <button onClick={next} disabled={busy || !hasDocs}>
            {busy ? "Preparing…" : rounds.length ? "Next question" : "Start oral exam"}
          </button>
        </div>
      )}
    </div>
  );
}

function Result({
  result,
  onCite,
  modelLabel,
}: {
  result: Evaluation;
  onCite: (s: Source) => void;
  modelLabel: (id: string) => string;
}) {
  return (
    <div className={`turn assistant result ${result.verdict}`}>
      <div className="verdict">
        <span className="pill">{VERDICT_LABEL[result.verdict]}</span>
        <span className="score">{Math.round(result.score * 100)}%</span>
      </div>
      <p>{result.feedback}</p>
      {result.misconception && (
        <div className="misconception">
          <b>{result.repeated_misconception ? `Recurring misconception (seen ${result.misconception_count}×)` : "Misconception spotted"}:</b>{" "}
          {result.misconception}
        </div>
      )}
      {result.correct_explanation && result.verdict !== "correct" && (
        <>
          <h4>What the material says</h4>
          <Markdown text={result.correct_explanation} sources={result.sources} onCite={onCite} />
        </>
      )}
      {result.follow_up_question && (
        <p className="follow-up">
          <b>Think about:</b> {result.follow_up_question}
        </p>
      )}
      <SourceList sources={result.sources} onCite={onCite} />
      {result.model && <div className="model-tag">graded by {modelLabel(result.model)}</div>}
    </div>
  );
}
