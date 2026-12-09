"use client";

import { useRef, useState } from "react";
import { api, type Concept, type Doc, type Progress } from "@/lib/api";

const STATUS_LABEL: Record<Concept["status"], string> = {
  untested: "Not tested",
  gap: "Gap",
  learning: "Learning",
  mastered: "Mastered",
};

export function Sidebar({
  docs,
  progress,
  onDocsChanged,
  onQuizConcept,
  onSummary,
  onReset,
}: {
  docs: Doc[];
  progress: Progress | null;
  onDocsChanged: () => void;
  onQuizConcept: (c: Concept) => void;
  onSummary: () => void;
  onReset: () => void;
}) {
  const input = useRef<HTMLInputElement>(null);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [drag, setDrag] = useState(false);

  async function upload(file: File | undefined) {
    if (!file) return;
    setError(null);
    setUploading(true);
    try {
      await api.upload(file);
      onDocsChanged();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setUploading(false);
      if (input.current) input.current.value = "";
    }
  }

  const stats = progress?.stats;
  const concepts = progress?.concepts ?? [];
  const counts = concepts.reduce<Record<string, number>>((acc, c) => ((acc[c.status] = (acc[c.status] ?? 0) + 1), acc), {});

  return (
    <nav className="sidebar">
      <section>
        <h3>Materials</h3>
        <div
          className={`dropzone ${drag ? "drag" : ""}`}
          onClick={() => input.current?.click()}
          onDragOver={(e) => {
            e.preventDefault();
            setDrag(true);
          }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => {
            e.preventDefault();
            setDrag(false);
            upload(e.dataTransfer.files[0]);
          }}
          role="button"
          tabIndex={0}
        >
          {uploading ? "Reading PDF…" : "Drop a PDF or click to upload"}
          <small>Textbook, article or lecture notes · max 20 MB</small>
        </div>
        <input ref={input} type="file" accept="application/pdf" hidden onChange={(e) => upload(e.target.files?.[0])} />
        {error && <p className="error">{error}</p>}
        <ul className="docs">
          {docs.map((d) => (
            <li key={d.id}>
              <div className="doc-name" title={d.filename}>
                {d.filename}
              </div>
              <div className="doc-meta">
                {d.page_count} pages · <DocStatus d={d} />
                <button
                  className="link danger"
                  onClick={async () => {
                    await api.deleteDocument(d.id);
                    onDocsChanged();
                  }}
                >
                  delete
                </button>
              </div>
            </li>
          ))}
        </ul>
      </section>

      <section>
        <h3>Your understanding</h3>
        {stats && stats.attempts > 0 ? (
          <div className="stats">
            <div>
              <b>{stats.attempts}</b>
              <span>answers</span>
            </div>
            <div>
              <b>{Math.round(stats.avg_score * 100)}%</b>
              <span>avg score</span>
            </div>
            <div>
              <b>{counts.mastered ?? 0}</b>
              <span>mastered</span>
            </div>
          </div>
        ) : (
          <p className="muted">Take an oral exam to see what you actually understand.</p>
        )}
        <ul className="concepts">
          {concepts.map((c) => (
            <li key={c.id} className={`concept ${c.status}`}>
              <button className="concept-btn" onClick={() => onQuizConcept(c)} title={c.summary || "Quiz me on this"}>
                <span className="concept-name">{c.name}</span>
                <span className="concept-status">{STATUS_LABEL[c.status]}</span>
              </button>
              <div className="bar">
                <span style={{ width: `${Math.round(c.mastery * 100)}%` }} />
              </div>
            </li>
          ))}
        </ul>
        {concepts.length > 0 && <p className="hint">Click a concept to be examined on it.</p>}
      </section>

      {progress && progress.mistakes.length > 0 && (
        <section>
          <h3>Misconceptions to fix</h3>
          <ul className="mistakes">
            {progress.mistakes.map((m) => (
              <li key={m.id}>
                {m.misconception}
                {m.count > 1 && <span className="badge">×{m.count}</span>}
              </li>
            ))}
          </ul>
        </section>
      )}

      <section className="session-actions">
        <button className="secondary" onClick={onSummary} disabled={!stats?.attempts}>
          Session summary
        </button>
        <button
          className="link danger"
          onClick={() => {
            if (confirm("Delete this session, its documents and all progress?")) onReset();
          }}
        >
          Delete session & data
        </button>
        <p className="fine">No account needed. Sessions and uploads are deleted after 24h of inactivity.</p>
      </section>
    </nav>
  );
}

function DocStatus({ d }: { d: Doc }) {
  if (d.status === "failed") return <span className="error">failed{d.error ? `: ${d.error}` : ""}</span>;
  if (d.status === "processing") return <span className="pending">indexing…</span>;
  if (d.concepts_status === "extracting") return <span className="pending">ready · finding concepts…</span>;
  if (d.concepts_status === "ready") return <span className="ok">{d.concept_count} concepts · {d.question_count} questions</span>;
  return <span className="ok">ready</span>;
}
