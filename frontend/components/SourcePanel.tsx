"use client";

import { useEffect, useState } from "react";
import { api, type Source } from "@/lib/api";

export function SourcePanel({ source, onClose }: { source: Source; onClose: () => void }) {
  const [page, setPage] = useState<string[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    setPage(null);
    setError(null);
    api
      .page(source.document_id, source.page)
      .then((p) => setPage(p.chunks))
      .catch((e) => setError(String(e.message ?? e)));
  }, [source]);

  return (
    <aside className="source-panel" aria-label="Source">
      <header>
        <div>
          <div className="eyebrow">Source {source.id}</div>
          <strong>
            {source.filename} · page {source.page}
          </strong>
        </div>
        <button className="icon-btn" onClick={onClose} aria-label="Close source">
          ×
        </button>
      </header>
      <h4>Cited passage</h4>
      <blockquote>{source.excerpt}</blockquote>
      <h4>Full page text</h4>
      {error && <p className="error">{error}</p>}
      {!page && !error && <p className="muted">Loading…</p>}
      {page?.map((c, i) => (
        <p key={i} className="page-text">
          {c}
        </p>
      ))}
    </aside>
  );
}
