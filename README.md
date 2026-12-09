# StudyLab — Nemotron tutor PoC

**Don't just read it. Learn it.** Upload a PDF, then learn it with a tutor grounded in that
document: explanations with page citations, Socratic questioning, and oral exams that
assess your answers, detect repeated misconceptions and track concept mastery. No
registration; each anonymous session is isolated and deleted after 24h of inactivity.

This is Idea 1 (StudyLab) from the *Nemotron Tutor — StudyLab & PPL4U concepts* plan.
It covers days 1, 2, 4 and 5 of the 7-day PoC, text only. Voice (day 3) and the
concept-map view (day 6) are not built yet.

## Architecture

```
frontend/ (Next.js 15)  ──HTTP/SSE──▶  backend/ (FastAPI)  ──▶  NVIDIA hosted API
                                          │                    chat:   nemotron-3.5-lightning-30b-a3b
                                          ▼                    embed:  nemotron-3.5-embed-1b (1024-d)
                                 Postgres + pgvector           rerank: llama-3.2-nv-rerankqa-1b-v2
```

* **Ingestion** ([backend/app/ingest.py](backend/app/ingest.py)): pypdf extracts the text of
  each page, which is split into overlapping chunks tagged with their page number, embedded
  with `input_type=passage` and stored. The raw PDF is not kept. A background step then
  extracts **concepts** and **oral-exam questions** (with reference answers and pages) from
  up to 8 sections of the document.
* **Tutor tools** ([backend/app/tools.py](backend/app/tools.py)): `search_materials` (exact
  cosine search within the session, then reranking), `get_student_progress`,
  `get_next_question` (prefers untested or weak concepts and those with repeated mistakes),
  `evaluate_answer` (scores the answer, gives feedback and a grounded correction, records the
  misconception and updates mastery with a moving average), `record_mistake` and
  `session_summary`. These tools are meant to be shared with the future voice pipeline.
* **Chat** streams over server-sent events: `sources`, then `token` deltas, then `done`.
  Answers cite `[S1]`-style sources that the UI shows as page chips; clicking one opens the
  passage and the full page text.
* **Model choice**: the top-bar dropdown sets the chat model for the current session. That
  model is used for tutoring, exam questions, grading, summaries, and concept extraction for
  PDFs uploaded afterwards. The choices come from `CHAT_MODELS` in `backend/.env`. Each
  answer and grade records which model produced it, so models can be compared. The
  embedding model is server-wide, because changing it means re-indexing.
* **Experiment arms** (`TUTOR_CONFIG`): `rag` = A, PDF RAG only; `rag_tools` = B, which adds
  the extracted concepts; `full` = C, which also adds the learner state (weak concepts,
  recorded misconceptions).

### Safety and limits

* PDFs and learner answers are treated as untrusted. They are wrapped in tagged blocks with
  any embedded tags removed, and every system prompt tells the model to ignore instructions
  inside them.
* Uploads are capped at 20 MB, 300 pages and 5 documents per session. The file must start
  with `%PDF-`, and encrypted or image-only PDFs are rejected.
* Rate limits per session cover chat, exam and summary calls (20/min) and uploads
  (10/hour). Session creation is limited to 10 per hour per IP. The limiter runs in memory,
  so it needs Redis once there is more than one worker.
* Every query is scoped by the session token. `DELETE /api/session` removes all of a
  session's data, and an hourly sweep deletes sessions idle for more than 24h.

## Run it

```bash
./dev.sh          # http://localhost:3000 — Ctrl+C stops everything
```

The first run creates `backend/.env` from `.env.example`. Put your `NVIDIA_API_KEY` in it, or
set `PROVIDER=fake`, then run `./dev.sh` again. The script starts the database (pgvector on
:5433), installs dependencies if they are missing, and runs the backend (:8000) and the
frontend (:3000).

`PROVIDER=fake` runs the whole app offline with lexical hash embeddings and template answers.
This is useful for UI work and is what the tests use.

### Tests

```bash
docker compose exec db psql -U studylab -c "create database studylab_test"   # once
cd backend && uv run pytest
```

The tests cover ingestion with page provenance, cited streaming chat, isolation between
sessions, oral exams with repeated-misconception detection, session deletion, the upload
limits and the prompt-injection tag neutralising.

## Not yet verified against the live NVIDIA API

The model IDs come from the public `integrate.api.nvidia.com/v1/models` list and the API
reference. These details have not been exercised with a real key:

* turning off Lightning's reasoning with `chat_template_kwargs.enable_thinking=false`
  (documented for turning it on);
* the `dimensions=1024` and `input_type` parameters for `nemotron-3.5-embed-1b`;
* the response shape of the reranker endpoint (if it fails, the code falls back to vector
  order).

## Next steps (from the plan)

1. **Voice (day 3)**: a Pipecat or LiveKit pipeline with Nemotron ASR Streaming and Magpie
   TTS that calls the same functions in `tools.py`. Hosted access to the speech models still
   needs to be confirmed; they appear to be NIM or Riva deployments.
2. **Concept map (day 6)**: draw `/api/progress` concepts as a graph coloured by status.
3. **Evaluation (day 7)**: 100 manually verified questions across subjects, run through each
   `TUTOR_CONFIG` arm; measure answer and citation accuracy, misconception detection,
   latency and cost per session.
