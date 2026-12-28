import io
import json
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Generator

from backend.tests.auth_helpers import ReviewerClient as TestClient, TEST_PASSWORD
from pypdf import PdfWriter

from backend.app.config import Settings
from backend.app.db import connect
from backend.app.main import create_app
from backend.app.validators import build_gstin


@contextmanager
def temporary_workspace() -> Generator[Path, None, None]:
    parent = Path(__file__).resolve().parent / ".test-data"
    workspace = parent / uuid.uuid4().hex
    workspace.mkdir(parents=True)
    try:
        yield workspace
    finally:
        shutil.rmtree(workspace, ignore_errors=True)
        try:
            parent.rmdir()
        except OSError:
            pass


def make_settings(directory: Path) -> Settings:
    return Settings(
        reviewer_password=TEST_PASSWORD,
        mock_mode=True,
        gemini_review_enabled=True,
        gemini_api_key="",
        gemini_model="gemini-flash-latest",
        database_path=directory / "onboarding.sqlite3",
        upload_dir=directory / "uploads",
        max_upload_bytes=1024 * 1024,
        max_pdf_pages=10,
        max_image_pixels=1_000_000,
    )


def sample_pdf(label: str = "fixture") -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=120, height=120)
    writer.add_metadata({"/Title": label})
    stream = io.BytesIO()
    writer.write(stream)
    return stream.getvalue()


def test_doc_types_health_and_demo_scenarios_are_idempotent() -> None:
    with temporary_workspace() as directory:
        with TestClient(create_app(make_settings(directory))) as client:
            assert client.get("/api/health").json()["mode"] == "mock"
            doc_types = client.get("/api/doc-types").json()
            assert {item["id"] for item in doc_types} == {
                "coi",
                "company_pan",
                "gst_cert",
                "udyam_cert",
                "msmed_declaration",
                "cbre_vendor_form",
                "signed_agreement",
                "cancelled_cheque",
                "bank_certificate",
            }
            doc_types_by_id = {item["id"]: item for item in doc_types}
            assert doc_types_by_id["udyam_cert"]["required"] is False
            assert doc_types_by_id["msmed_declaration"]["required"] is False
            assert doc_types_by_id["gst_cert"]["multiple"] is True
            first = client.post("/api/demo/seed").json()
            second = client.post("/api/demo/seed").json()
            assert first["created"] == 3
            assert second["created"] == 0
            assert {item["status"] for item in first["submissions"]} == {
                "approved",
                "needs_review",
                "rejected",
            }


def test_submission_multipart_listing_details_preview_parent_override_and_aop() -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            pan = "ABCDE1234F"
            metadata = {
                "legal_name": "Aster Example Private Limited",
                "pan": pan,
                "gstins": [build_gstin("27", pan)],
                "cin": "U12345MH2020PTC123456",
                "ifsc": "HDFC0001234",
                "account_number": "123456789012",
                "bank_holder": "Aster Example Private Limited",
                "is_msme": False,
            }
            file_parts = [
                (slot, (f"{slot}.pdf", sample_pdf(slot), "application/pdf"))
                for slot in (
                    "coi",
                    "company_pan",
                    "gst_cert",
                    "gst_cert",
                    "cbre_vendor_form",
                    "signed_agreement",
                    "cancelled_cheque",
                    "bank_certificate",
                    "msmed_declaration",
                )
            ]
            response = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps(metadata)},
                files=file_parts,
            )
            assert response.status_code == 201, response.text
            submission = response.json()
            detail = client.get(f"/api/submissions/{submission['id']}").json()
            assert detail["metadata"]["legal_name"] == metadata["legal_name"]
            assert len(detail["documents"]) == 9
            assert len([doc for doc in detail["documents"] if doc["slot"] == "gst_cert"]) == 2
            assert detail["checks"]

            document = detail["documents"][0]
            preview = client.get(document["preview_url"])
            assert preview.status_code == 200
            assert preview.headers["content-type"] == "application/pdf"
            uuid.UUID(next(path.name for path in settings.upload_dir.iterdir()))

            listed = client.get("/api/submissions", params={"status": submission["status"], "search": "Aster Example"})
            assert listed.json()["total"] == 1

            child = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {
                            **metadata,
                            "parent_submission_id": submission["id"],
                            "legal_name": "Aster Example Updated Limited",
                        }
                    )
                },
            )
            assert child.status_code == 201
            parent_detail = client.get(f"/api/submissions/{submission['id']}").json()
            child_detail = client.get(f"/api/submissions/{child.json()['id']}").json()
            assert parent_detail["children"][0]["id"] == child.json()["id"]
            assert len(child_detail["documents"]) == len(detail["documents"])
            assert {doc["slot"] for doc in child_detail["documents"]} == {doc["slot"] for doc in detail["documents"]}
            assert all(doc["id"] != parent_doc["id"] for doc, parent_doc in zip(child_detail["documents"], detail["documents"]))
            with connect(settings.database_path) as connection:
                parent_storage = {
                    row["storage_name"]
                    for row in connection.execute("SELECT storage_name FROM documents WHERE submission_id = ?", (submission["id"],))
                }
                child_storage = {
                    row["storage_name"]
                    for row in connection.execute("SELECT storage_name FROM documents WHERE submission_id = ?", (child.json()["id"],))
                }
            assert not parent_storage.intersection(child_storage)
            for storage_name in child_storage:
                assert str(uuid.UUID(storage_name)) == storage_name

            override = client.post(
                f"/api/submissions/{child.json()['id']}/override",
                json={
                    "decision": "approved",
                    "reviewer_name": "Reviewer A",
                    "reason": "Verified supporting evidence",
                    "save_alias_to_aop": True,
                    "alias_legal_name": "Aster Example Updated",
                },
            )
            assert override.status_code == 200, override.text
            assert override.json()["id"] == child.json()["id"]
            assert override.json()["metadata"]["legal_name"] == "Aster Example Updated Limited"
            assert isinstance(override.json()["documents"], list)
            assert isinstance(override.json()["checks"], list)
            assert isinstance(override.json()["audit"], list)
            aop = client.get("/api/aop").json()
            assert aop["active"]["version"] == 1
            assert "Aster Example Updated" not in aop["active"]["aliases"]["legal_names"]
            proposal_id = override.json()["aop_proposal_id"]
            proposal = client.get("/api/aop/proposals?status=DRAFT").json()[0]
            assert proposal["id"] == proposal_id
            assert proposal["status"] == "DRAFT"
            assert "Aster Example Updated" in proposal["proposed_config"]["aliases"]["legal_names"]
            assert any(event["event_type"] == "review_override" for event in client.get(f"/api/submissions/{child.json()['id']}").json()["audit"])

            merged = client.post(
                f"/api/aop/proposals/{proposal_id}/merge",
                json={"reviewer_name": "AOP Reviewer"},
            )
            assert merged.status_code == 200, merged.text
            assert client.get("/api/aop").json()["active"]["version"] == 2
            assert "Aster Example Updated" in client.get("/api/aop").json()["active"]["aliases"]["legal_names"]

            with connect(settings.database_path) as connection:
                try:
                    connection.execute("UPDATE audit_events SET event_type = 'tampered'")
                except sqlite3.IntegrityError as exc:
                    assert "append-only" in str(exc)
                else:
                    raise AssertionError("Audit events must be immutable")


def test_parent_must_exist_and_human_override_does_not_destroy_checks() -> None:
    with temporary_workspace() as directory:
        with TestClient(create_app(make_settings(directory))) as client:
            missing = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps({"parent_submission_id": str(uuid.uuid4())})},
            )
            assert missing.status_code == 404
            seeded = client.post("/api/demo/seed").json()["submissions"]
            rejected = next(item for item in seeded if item["status"] == "rejected")
            original = client.get(f"/api/submissions/{rejected['id']}").json()
            override = client.post(
                f"/api/submissions/{rejected['id']}/override",
                json={
                    "decision": "approved",
                    "reviewer_name": "Reviewer B",
                    "reason": "Explicit human exception",
                    "save_alias_to_aop": False,
                },
            )
            assert override.status_code == 200
            updated = client.get(f"/api/submissions/{rejected['id']}").json()
            assert updated["status"] == "approved"
            assert updated["rule_matrix"] == original["rule_matrix"]


def test_frontend_metadata_fields_and_override_decisions_are_supported() -> None:
    with temporary_workspace() as directory:
        with TestClient(create_app(make_settings(directory))) as client:
            metadata = {
                "legal_name_declared": "Frontend Vendor Limited",
                "contact_email": "vendor@example.com",
                "state_declared": "Maharashtra",
                "declared_msme": True,
            }
            response = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps(metadata)},
            )
            assert response.status_code == 201, response.text
            detail = client.get(f"/api/submissions/{response.json()['id']}").json()
            assert detail["metadata"]["legal_name"] == metadata["legal_name_declared"]
            assert detail["metadata"]["contact_email"] == metadata["contact_email"]
            assert detail["metadata"]["state_declared"] == metadata["state_declared"]
            assert detail["metadata"]["is_msme"] is True
            listed = client.get("/api/submissions", params={"search": "vendor@example.com"}).json()
            assert listed["total"] == 1
            assert listed["items"][0]["contact_email"] == "vendor@example.com"

            pending = client.post(
                f"/api/submissions/{response.json()['id']}/override",
                json={
                    "decision": "PENDING_RESUBMIT",
                    "reviewer_name": "Reviewer C",
                    "reason": "Please provide the missing MSME evidence",
                    "save_alias_to_aop": False,
                },
            )
            assert pending.status_code == 200, pending.text
            assert pending.json()["status"] == "pending_resubmit"
            for decision, expected_status in (("APPROVED", "approved"), ("REJECTED", "rejected")):
                result = client.post(
                    f"/api/submissions/{response.json()['id']}/override",
                    json={
                        "decision": decision,
                        "reviewer_name": "Reviewer C",
                        "reason": "Recorded decision",
                        "save_alias_to_aop": False,
                    },
                )
                assert result.status_code == 200, result.text
                assert result.json()["status"] == expected_status

            bad_msme = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {**metadata, "declared_msme": "true"}
                    )
                },
            )
            assert bad_msme.status_code == 422
            bad_email = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {**metadata, "contact_email": "not-an-email"}
                    )
                },
            )
            assert bad_email.status_code == 422
            bad_name = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {**metadata, "legal_name_declared": 123}
                    )
                },
            )
            assert bad_name.status_code == 422


def test_resubmission_replaces_single_slots_and_appends_multiple_slots() -> None:
    with temporary_workspace() as directory:
        with TestClient(create_app(make_settings(directory))) as client:
            metadata = {
                "legal_name": "Aster Example Private Limited",
                "pan": "ABCDE1234F",
                "gstins": [build_gstin("27", "ABCDE1234F")],
                "ifsc": "HDFC0001234",
                "account_number": "123456789012",
                "bank_holder": "Aster Example Private Limited",
                "is_msme": False,
            }
            slots = [
                "coi",
                "company_pan",
                "gst_cert",
                "gst_cert",
                "cbre_vendor_form",
                "signed_agreement",
                "cancelled_cheque",
                "bank_certificate",
                "msmed_declaration",
            ]
            parent = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps(metadata)},
                files=[(slot, (f"parent-{slot}-{index}.pdf", sample_pdf(f"{slot}-{index}"), "application/pdf")) for index, slot in enumerate(slots)],
            )
            assert parent.status_code == 201, parent.text
            parent_id = parent.json()["id"]

            child = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {
                            "legal_name_declared": "Aster Example Updated Private Limited",
                            "contact_email": "vendor@example.com",
                            "state_declared": "Maharashtra",
                            "declared_msme": False,
                            "parent_submission_id": parent_id,
                        }
                    )
                },
                files=[
                    ("company_pan", ("replacement-pan.pdf", sample_pdf("replacement-pan"), "application/pdf")),
                    ("gst_cert", ("additional-gst.pdf", sample_pdf("additional-gst"), "application/pdf")),
                ],
            )
            assert child.status_code == 201, child.text
            child_detail = client.get(f"/api/submissions/{child.json()['id']}").json()
            documents = child_detail["documents"]
            assert child_detail["metadata"]["pan"] == metadata["pan"]
            assert child_detail["metadata"]["gstins"] == metadata["gstins"]
            assert child_detail["metadata"]["ifsc"] == metadata["ifsc"]
            assert child_detail["metadata"]["account_number"] == metadata["account_number"]
            pan_docs = [document for document in documents if document["slot"] == "company_pan"]
            gst_docs = [document for document in documents if document["slot"] == "gst_cert"]
            assert len(pan_docs) == 1
            assert pan_docs[0]["original_filename"] == "replacement-pan.pdf"
            assert len(gst_docs) == 3


def test_resubmission_rejects_tampered_parent_file() -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            parent = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps({"legal_name": "Integrity Vendor Limited"})},
                files=[("coi", ("coi.pdf", sample_pdf("original"), "application/pdf"))],
            )
            assert parent.status_code == 201, parent.text
            with connect(settings.database_path) as connection:
                stored_name = connection.execute(
                    "SELECT storage_name FROM documents WHERE submission_id = ?",
                    (parent.json()["id"],),
                ).fetchone()["storage_name"]
            (settings.upload_dir / stored_name).write_bytes(sample_pdf("tampered"))

            child = client.post(
                "/api/submissions",
                data={
                    "metadata_json": json.dumps(
                        {
                            "legal_name": "Integrity Vendor Limited",
                            "parent_submission_id": parent.json()["id"],
                        }
                    )
                },
            )
            assert child.status_code == 409


def test_stage2_approval_cannot_override_pan_or_gstin_rule_failures(monkeypatch) -> None:
    async def ai_pass(content, media_type, slot, **kwargs):
        signals = {}
        if slot in {"signed_agreement", "cbre_vendor_form", "bank_certificate"}:
            signals = {"signature_present": True, "stamp_present": True}
        if slot == "cancelled_cheque":
            signals = {"cancelled_mark_present": True}
        return {
            "classification": slot,
            "extracted_fields": {},
            "signals": signals,
            "needs_human_review": False,
            "source": "gemini",
            "available": True,
        }

    monkeypatch.setattr("backend.app.pipeline.classify_and_extract", ai_pass)
    with temporary_workspace() as directory:
        settings = replace(make_settings(directory), mock_mode=False, gemini_api_key="test-key")
        with TestClient(create_app(settings)) as client:
            metadata = {
                "legal_name": "Invalid PAN Test Limited",
                "pan": "NOTAPAN",
                "gstins": [build_gstin("27", "ABCDE1234F")],
                "cin": "U12345MH2020PTC123456",
                "ifsc": "HDFC0001234",
                "account_number": "123456789012",
                "bank_holder": "Invalid PAN Test Limited",
                "is_msme": False,
            }
            slots = (
                "coi",
                "company_pan",
                "gst_cert",
                "cbre_vendor_form",
                "signed_agreement",
                "cancelled_cheque",
                "bank_certificate",
                "msmed_declaration",
            )
            response = client.post(
                "/api/submissions",
                data={"metadata_json": json.dumps(metadata)},
                files=[(slot, (f"{slot}.pdf", sample_pdf(slot), "application/pdf")) for slot in slots],
            )
            assert response.status_code == 201, response.text
            assert response.json()["status"] == "rejected"
            detail = client.get(f"/api/submissions/{response.json()['id']}").json()
            assert any(check["code"] == "pan_format" and check["status"] == "fail" for check in detail["checks"])
