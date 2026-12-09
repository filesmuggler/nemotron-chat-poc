import io
import os
import time

os.environ.setdefault("PROVIDER", "fake")
os.environ.setdefault("DATABASE_URL", "postgresql://studylab:studylab@localhost:5433/studylab_test")
os.environ.setdefault("RERANK_ENABLED", "true")
os.environ.setdefault("SESSION_RATE_PER_HOUR", "1000")

import pytest
from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

PAGES = [
    "Photosynthesis converts light energy into chemical energy. Chlorophyll in the chloroplasts "
    "absorbs red and blue light. The light-dependent reactions split water and release oxygen.",
    "The Calvin cycle fixes carbon dioxide into glucose using ATP and NADPH. Rubisco is the enzyme "
    "that captures carbon dioxide. The cycle runs in the stroma of the chloroplast.",
    "Cellular respiration releases energy from glucose. Mitochondria produce ATP through oxidative "
    "phosphorylation. Respiration consumes oxygen and releases carbon dioxide.",
]


def make_pdf(pages: list[str]) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    for text in pages:
        t = c.beginText(40, 800)
        words, line = text.split(), ""
        for w in words:
            if len(line) + len(w) > 90:
                t.textLine(line)
                line = ""
            line += w + " "
        t.textLine(line)
        c.drawText(t)
        c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture(scope="session")
def pdf_bytes() -> bytes:
    return make_pdf(PAGES)


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app) as c:
        yield c


def new_session(client) -> dict:
    r = client.post("/api/sessions")
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['token']}"}


def upload_and_wait(client, headers, pdf: bytes, name="bio.pdf") -> dict:
    r = client.post("/api/documents", headers=headers, files={"file": (name, pdf, "application/pdf")})
    assert r.status_code == 200, r.text
    doc_id = r.json()["id"]
    for _ in range(100):
        docs = client.get("/api/documents", headers=headers).json()
        doc = next(d for d in docs if d["id"] == doc_id)
        if doc["concepts_status"] in ("ready", "failed"):
            return doc
        time.sleep(0.05)
    raise AssertionError("ingestion did not finish")
