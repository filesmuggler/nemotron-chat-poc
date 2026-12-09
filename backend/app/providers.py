"""Model access: hosted NVIDIA endpoints, or a deterministic offline fake.

Callers pass a `task` name and a structured `context` alongside the prompt. The NVIDIA
provider ignores both (the prompt carries everything); the fake provider uses them to
produce plausible, deterministic output without parsing prompts.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import AsyncIterator
from functools import lru_cache
from typing import Any, Protocol

import httpx
from openai import AsyncOpenAI

from .config import Settings, get_settings

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_WORD_RE = re.compile(r"[a-zA-Z][a-zA-Z\-]{2,}")
STOPWORDS = set(
    """the and for are but not you all any can had her was one our out has have his how its
    may new now old see two who did get let put say she too use that with this from they
    will would there their what when which while into than then them these those been
    being were also such more most some each other only over under very just about after
    before between both because does doing during through where why your yours here""".split()
)


class Provider(Protocol):
    async def embed(self, texts: list[str], input_type: str) -> list[list[float]]: ...

    async def rerank(self, query: str, passages: list[str]) -> list[int]: ...

    def chat_stream(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> AsyncIterator[str]: ...

    async def chat(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> str: ...


class NvidiaProvider:
    def __init__(self, settings: Settings):
        if not settings.nvidia_api_key:
            raise RuntimeError("NVIDIA_API_KEY is not set (or use PROVIDER=fake)")
        self.s = settings
        self.client = AsyncOpenAI(base_url=settings.nvidia_base_url, api_key=settings.nvidia_api_key)
        self.http = httpx.AsyncClient(timeout=60)

    def _chat_kwargs(self, messages: list[dict], model: str | None) -> dict:
        return dict(
            model=model or self.s.chat_model,
            messages=messages,
            temperature=self.s.chat_temperature,
            top_p=self.s.chat_top_p,
            max_tokens=self.s.chat_max_tokens,
            extra_body={"chat_template_kwargs": {"enable_thinking": self.s.chat_enable_thinking}},
        )

    async def embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), self.s.embed_batch):
            resp = await self.client.embeddings.create(
                model=self.s.embed_model,
                input=texts[i : i + self.s.embed_batch],
                dimensions=self.s.embed_dim,
                extra_body={"input_type": input_type, "truncate": "END"},
            )
            out.extend(d.embedding for d in sorted(resp.data, key=lambda d: d.index))
        return out

    async def rerank(self, query: str, passages: list[str]) -> list[int]:
        resp = await self.http.post(
            self.s.rerank_url,
            headers={"Authorization": f"Bearer {self.s.nvidia_api_key}", "Accept": "application/json"},
            json={
                "model": self.s.rerank_model,
                "query": {"text": query},
                "passages": [{"text": p} for p in passages],
                "truncate": "END",
            },
        )
        resp.raise_for_status()
        rankings = resp.json()["rankings"]
        return [r["index"] for r in sorted(rankings, key=lambda r: r["logit"], reverse=True)]

    async def chat_stream(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> AsyncIterator[str]:
        stream = await self.client.chat.completions.create(stream=True, **self._chat_kwargs(messages, model))
        in_think = False
        async for chunk in stream:
            if not chunk.choices:
                continue
            # reasoning_content (if any) is deliberately dropped; only the answer streams.
            delta = chunk.choices[0].delta.content or ""
            # Guard against inline <think> blocks in case the template emits them.
            while delta:
                if in_think:
                    end = delta.find("</think>")
                    if end < 0:
                        delta = ""
                    else:
                        in_think, delta = False, delta[end + 8 :]
                else:
                    start = delta.find("<think>")
                    if start < 0:
                        yield delta
                        delta = ""
                    else:
                        if start:
                            yield delta[:start]
                        in_think, delta = True, delta[start + 7 :]

    async def chat(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> str:
        resp = await self.client.chat.completions.create(**self._chat_kwargs(messages, model))
        return _THINK_RE.sub("", resp.choices[0].message.content or "").strip()


# --------------------------------------------------------------------------- fake


def keywords(text: str, n: int = 5) -> list[str]:
    words = [w.lower() for w in _WORD_RE.findall(text) if w.lower() not in STOPWORDS]
    return [w for w, _ in Counter(words).most_common(n)]


def _tokens(text: str) -> set[str]:
    return {w.lower() for w in _WORD_RE.findall(text) if w.lower() not in STOPWORDS}


def _first_sentence_with(text: str, word: str) -> str:
    for sent in re.split(r"(?<=[.!?])\s+", text):
        if word.lower() in sent.lower():
            return sent.strip()[:300]
    return text.strip()[:300]


class FakeProvider:
    """Deterministic stand-in: lexical hash embeddings and template answers."""

    def __init__(self, settings: Settings):
        self.dim = settings.embed_dim
        self.models_used: list[str | None] = []

    async def embed(self, texts: list[str], input_type: str) -> list[list[float]]:
        vecs = []
        for t in texts:
            v = [0.0] * self.dim
            for w in _WORD_RE.findall(t.lower()):
                if w in STOPWORDS:
                    continue
                h = int(hashlib.md5(w.encode()).hexdigest(), 16)
                v[h % self.dim] += 1.0
            norm = math.sqrt(sum(x * x for x in v)) or 1.0
            vecs.append([x / norm for x in v])
        return vecs

    async def rerank(self, query: str, passages: list[str]) -> list[int]:
        q = _tokens(query)
        scores = [len(q & _tokens(p)) for p in passages]
        return sorted(range(len(passages)), key=lambda i: -scores[i])

    async def chat_stream(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> AsyncIterator[str]:
        text = await self.chat(messages, task, context, model)
        for word in re.findall(r"\S+\s*", text):
            yield word

    async def chat(
        self, messages: list[dict], task: str = "tutor", context: dict | None = None, model: str | None = None
    ) -> str:
        self.models_used.append(model)
        ctx = context or {}
        if task == "extract":
            return json.dumps(self._extract(ctx["pages"]))
        if task == "evaluate":
            return json.dumps(self._evaluate(ctx))
        if task == "question":
            src = ctx["sources"][0]
            kw = (keywords(src["text"], 1) or ["this topic"])[0]
            return json.dumps(
                {
                    "concept": kw,
                    "question": f"In your own words, what does the material say about {kw}?",
                    "reference_answer": _first_sentence_with(src["text"], kw),
                }
            )
        if task == "summary":
            return (
                "## Session summary\n\n"
                f"- Attempts: {ctx.get('attempts', 0)}\n"
                f"- Strong concepts: {', '.join(ctx.get('strong', [])) or 'none yet'}\n"
                f"- Needs work: {', '.join(ctx.get('weak', [])) or 'none yet'}\n\n"
                "Next step: review the weak concepts and take another oral exam."
            )
        sources = ctx.get("sources", [])
        if not sources:
            return "I could not find this in your uploaded material. Try rephrasing or upload a relevant PDF."
        s = sources[0]
        kw = (keywords(ctx.get("question", ""), 1) or [""])[0]
        excerpt = _first_sentence_with(s["text"], kw) if kw else s["text"][:300]
        if task == "socratic":
            return f'Let\'s work it out together. The material says: "{excerpt}" [S1]. What do you think follows from that?'
        return f"According to your material: {excerpt} [S1]"

    def _extract(self, pages: list[dict]) -> dict:
        concepts, questions = [], []
        for p in pages:
            for kw in keywords(p["text"], 2):
                if any(c["name"] == kw for c in concepts):
                    continue
                sent = _first_sentence_with(p["text"], kw)
                concepts.append({"name": kw, "summary": sent, "pages": [p["page"]]})
                questions.append(
                    {
                        "concept": kw,
                        "question": f"Explain what the material says about {kw}.",
                        "reference_answer": sent,
                        "pages": [p["page"]],
                        "difficulty": 2,
                    }
                )
        return {"concepts": concepts[:12], "questions": questions[:12]}

    def _evaluate(self, ctx: dict) -> dict:
        ref, ans = _tokens(ctx["reference_answer"]), _tokens(ctx["answer"])
        score = round(len(ref & ans) / max(1, len(ref)), 2)
        verdict = "correct" if score >= 0.7 else "partial" if score >= 0.3 else "incorrect"
        miss = None if score >= 0.7 else f"Misses the key idea of {ctx.get('concept') or 'the question'}"
        return {
            "score": score,
            "verdict": verdict,
            "feedback": "Good answer." if verdict == "correct" else "Your answer is incomplete.",
            "misconception": miss,
            "correct_explanation": ctx["reference_answer"],
            "citations": ["S1"] if ctx.get("sources") else [],
            "follow_up_question": None if verdict == "correct" else "Can you try again, focusing on the source?",
        }


@lru_cache
def get_provider() -> Provider:
    s = get_settings()
    return FakeProvider(s) if s.provider == "fake" else NvidiaProvider(s)


def parse_json(text: str) -> Any:
    """Parse the first JSON object in a model response (tolerates fences/prose)."""
    text = _THINK_RE.sub("", text).strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object in model output")
    obj, _ = json.JSONDecoder().raw_decode(text[start:])
    return obj
