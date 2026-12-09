"use client";

import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Source } from "@/lib/api";

/** Markdown with [S1]-style citations rendered as clickable page chips. */
export function Markdown({
  text,
  sources = [],
  onCite,
}: {
  text: string;
  sources?: Source[];
  onCite?: (s: Source) => void;
}) {
  const linked = text.replace(/\[S(\d+)\]/g, (m, n) => (sources.some((s) => s.id === `S${n}`) ? `[S${n}](#cite-S${n})` : m));
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ href, children }) => {
            const id = href?.startsWith("#cite-") ? href.slice(6) : null;
            const src = id ? sources.find((s) => s.id === id) : undefined;
            if (src)
              return (
                <button className="cite" onClick={() => onCite?.(src)} title={`${src.filename}, page ${src.page}`}>
                  p.{src.page}
                </button>
              );
            return (
              <a href={href} target="_blank" rel="noreferrer noopener">
                {children}
              </a>
            );
          },
        }}
      >
        {linked}
      </ReactMarkdown>
    </div>
  );
}

export function SourceList({ sources, onCite }: { sources: Source[]; onCite: (s: Source) => void }) {
  if (!sources.length) return null;
  return (
    <div className="sources">
      {sources.map((s) => (
        <button key={s.id} className="source-chip" onClick={() => onCite(s)}>
          <span className="source-id">{s.id}</span> {s.filename} · p.{s.page}
        </button>
      ))}
    </div>
  );
}
