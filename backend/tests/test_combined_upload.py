"""Exercise combined upload through the public API without network calls."""
import base64
from dataclasses import replace
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader, PdfWriter

from backend.app.main import create_app
from backend.tests.test_api import make_settings
from backend.tests.test_vendor_portal import open_vendor


def packet(count):
    writer = PdfWriter()
    for i in range(count):
        writer.add_blank_page(width=300+i, height=500)
    data = BytesIO()
    writer.write(data)
    return data.getvalue()


def segment(first, last, slot, review=False):
    return {"start_page": first, "end_page": last, "classification": slot, "needs_human_review": review}


@pytest.fixture
def upload(tmp_path, monkeypatch):
    settings = replace(make_settings(tmp_path), mock_mode=False, gemini_api_key="test", max_pdf_pages=100)
    with TestClient(create_app(settings)) as client:
        open_vendor(client)

        def run(ranges, count=3, extra=False):
            async def generate(key, model, payload):
                schema = payload["generationConfig"]["responseJsonSchema"]
                if "documents" in schema["properties"]:
                    return {"documents": ranges}
                return {"classification": "company_pan", "needs_human_review": False,
                        "signals": {}, "extracted_fields": {}}

            monkeypatch.setattr("backend.app.gemini._generate_once", generate)
            files = [("files", ("bundle.pdf", packet(count), "application/pdf"))]
            if extra:
                files.append(("files", ("card.pdf", packet(1), "application/pdf")))
            return client.post("/api/vendor/ingestion/classify", files=files)

        yield run


def test_mixed_batch_preserves_pages_and_input_order(upload):
    response = upload([segment(1, 2, "signed_agreement"), segment(3, 3, "company_pan")], extra=True)
    assert response.status_code == 200
    rows = response.json()["suggestions"]
    assert [row["index"] for row in rows] == [0, 1, 2]
    assert [row["input_index"] for row in rows] == [0, 0, 1]
    assert [row["assigned"] for row in rows] == [True, True, False]
    assert [row["filename"] for row in rows] == ["bundle-p1-2.pdf", "bundle-p3.pdf", "card.pdf"]
    assert "pdf_base64" not in rows[2]
    for row, widths in zip(rows[:2], [[300, 301], [302]]):
        reader = PdfReader(BytesIO(base64.b64decode(row["pdf_base64"])), strict=True)
        assert [page.mediabox.width for page in reader.pages] == widths
        assert "source" not in row and "message" not in row


def test_one_multi_page_agreement_keeps_original(upload):
    row, = upload([segment(1, 3, "signed_agreement")]).json()["suggestions"]
    assert row["filename"] == "bundle.pdf" and row["assigned"]
    assert "pdf_base64" not in row


@pytest.mark.parametrize("ranges", [
    [], [segment(1, 2, "coi")], [segment(1, 4, "coi")],
    [segment(1, 1, "coi"), segment(3, 3, "company_pan")],
    [segment(1, 2, "coi"), segment(2, 3, "company_pan")],
    [segment(0, 3, "coi")], [segment(1, 3, "invented")],
])
def test_invalid_ranges_never_drop_pages_or_assign_a_type(upload, ranges):
    row, = upload(ranges).json()["suggestions"]
    assert row["filename"] == "bundle.pdf" and row["page_count"] == 3
    assert not row["assigned"] and "pdf_base64" not in row and "start_page" not in row


def test_multiple_gst_and_uncertain_page(upload):
    rows = upload([segment(1, 1, "gst_cert"), segment(2, 2, "gst_cert"),
                   segment(3, 3, "unknown", True)]).json()["suggestions"]
    assert [row["assigned"] for row in rows] == [True, True, False]
    assert rows[2]["pdf_base64"]


def test_split_respects_batch_limit(upload):
    response = upload([segment(i, i, "gst_cert") for i in range(1, 34)], count=33)
    assert response.status_code == 400 and "32 documents" in response.text
