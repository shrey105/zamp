from __future__ import annotations

import json
import shutil
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Generator

import pytest
from backend.tests.auth_helpers import ReviewerClient as TestClient, TEST_PASSWORD

from backend.app.aop_service import _classify_transition, apply_patch, normalize_aop_config, run_regression_dry_run
from backend.app.config import Settings
from backend.app.db import connect
from backend.app.main import create_app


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


def test_typed_patch_application_and_logical_threshold_validation() -> None:
    base = normalize_aop_config(None)
    patched, diffs = apply_patch(
        base,
        [
            {
                "op": "add_verified_alias",
                "legal_name": "Apex Freight Services",
                "bank_holder_alias": "Apex Freight",
                "scope_note": "Alias for Apex Logistics LLP",
            },
            {"op": "update_threshold", "key": "bank_name_auto_pass_threshold", "value": 0.85},
            {"op": "update_policy_rule", "key": "max_bank_letter_age_days", "value": 90},
            {"op": "update_policy_rule", "key": "require_company_stamp_on_cbre_form", "value": False},
        ],
    )
    assert patched["aliases"]["legal_names"] == ["Apex Freight Services"]
    assert patched["aliases"]["bank_holders"] == ["Apex Freight"]
    assert patched["bank_name_auto_pass_threshold"] == 0.85
    assert patched["max_bank_letter_age_days"] == 90
    assert patched["require_company_stamp_on_cbre_form"] is False
    assert {diff["path"] for diff in diffs} >= {
        "aliases.legal_names",
        "aliases.bank_holders",
        "bank_name_auto_pass_threshold",
        "max_bank_letter_age_days",
        "require_company_stamp_on_cbre_form",
    }

    with pytest.raises(ValueError, match="between"):
        apply_patch(base, [{"op": "update_threshold", "key": "bank_name_auto_pass_threshold", "value": 1.2}])
    with pytest.raises(ValueError, match="cannot exceed"):
        apply_patch(
            base,
            [
                {"op": "update_threshold", "key": "bank_name_review_floor", "value": 0.95},
                {"op": "update_threshold", "key": "bank_name_auto_pass_threshold", "value": 0.85},
            ],
        )
    with pytest.raises(ValueError, match="Invalid AOP patch"):
        apply_patch(base, [{"op": "execute_python", "code": "pass"}])
    assert _classify_transition("REJECTED", "NEEDS_REVIEW", [], []) == "regression"


def _make_rejected_submission_for_policy(settings: Settings, client: TestClient) -> str:
    seeded = client.post("/api/demo/seed").json()["submissions"]
    clean = next(item for item in seeded if item["status"] == "approved")
    with connect(settings.database_path) as connection:
        rows = connection.execute("SELECT id, metadata_json FROM submissions").fetchall()
        for row in rows:
            metadata = json.loads(row["metadata_json"])
            if metadata.get("legal_name") == "Cedar Works Private Limited":
                metadata["pan"] = "ZZZZZ0000Z"
                metadata["account_number"] = "000000000000"
                connection.execute(
                    "UPDATE submissions SET metadata_json = ? WHERE id = ?",
                    (json.dumps(metadata), row["id"]),
                )
        document = connection.execute(
            "SELECT id, stage2_json FROM documents WHERE submission_id = ? AND slot = 'signed_agreement'",
            (clean["id"],),
        ).fetchone()
        stage2 = json.loads(document["stage2_json"])
        stage2.setdefault("signals", {})["signature_present"] = False
        connection.execute(
            "UPDATE documents SET stage2_json = ? WHERE id = ?",
            (json.dumps(stage2), document["id"]),
        )
    return clean["id"]


def test_proposal_dry_run_is_read_only_and_merge_requires_regression_acknowledgement() -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            source_id = _make_rejected_submission_for_policy(settings, client)
            with connect(settings.database_path) as connection:
                before = {
                    table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("submissions", "documents", "run_checks", "audit_events", "aop_versions")
                }
                active = connection.execute(
                    "SELECT config_json FROM aop_versions ORDER BY version DESC LIMIT 1"
                ).fetchone()
            report = run_regression_dry_run(
                settings.database_path,
                {
                    **normalize_aop_config(json.loads(active["config_json"])),
                    "require_counterparty_signature": False,
                },
            )
            assert report["regression_count"] >= 1
            assert any(
                case["old_status"] == "REJECTED" and case["new_status"] == "APPROVED"
                and case["classification"] == "regression"
                for case in report["cases"]
            )
            with connect(settings.database_path) as connection:
                after = {
                    table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in before
                }
            assert after == before

            response = client.post(
                "/api/aop/propose",
                json={
                    "override_note": "Do not require counterparty signature",
                    "reviewer_name": "Reviewer",
                    "source_submission_id": source_id,
                },
            )
            assert response.status_code == 201, response.text
            proposal = response.json()
            assert proposal["dry_run_report"]["regression_count"] >= 1
            blocked = client.post(
                f"/api/aop/proposals/{proposal['id']}/merge",
                json={"reviewer_name": "Reviewer"},
            )
            assert blocked.status_code == 400
            merged = client.post(
                f"/api/aop/proposals/{proposal['id']}/merge",
                json={"reviewer_name": "Reviewer", "acknowledge_regressions": True},
            )
            assert merged.status_code == 200, merged.text
            assert merged.json()["status"] == "MERGED"
            assert merged.json()["merged_version"] == proposal["base_version"] + 1
            with connect(settings.database_path) as connection:
                created = connection.execute(
                    "SELECT event_type FROM audit_events WHERE submission_id = ? ORDER BY created_at DESC",
                    (source_id,),
                ).fetchall()
                assert any(row["event_type"] == "AOP_PROPOSAL_CREATED" for row in created)
                assert any(row["event_type"] == "AOP_PROPOSAL_MERGED" for row in created)


def test_proposals_reject_stale_base_versions_and_preserve_old_aop_snapshots() -> None:
    with temporary_workspace() as directory:
        settings = make_settings(directory)
        with TestClient(create_app(settings)) as client:
            first = client.post(
                "/api/aop/propose",
                json={"override_note": "Set bank name auto-pass threshold to 0.85", "reviewer_name": "A"},
            ).json()
            second = client.post(
                "/api/aop/propose",
                json={"override_note": "Bank letters older than 90 days", "reviewer_name": "B"},
            ).json()
            assert first["proposed_patch"][0]["value"] == 0.85
            merged = client.post(
                f"/api/aop/proposals/{first['id']}/merge",
                json={"reviewer_name": "A"},
            )
            assert merged.status_code == 200
            stale = client.post(
                f"/api/aop/proposals/{second['id']}/merge",
                json={"reviewer_name": "B"},
            )
            assert stale.status_code == 409
            with connect(settings.database_path) as connection:
                rows = connection.execute("SELECT version, config_json FROM aop_versions ORDER BY version").fetchall()
                assert len(rows) == 2
                assert rows[0]["config_json"] == "{}"
            aop = client.get("/api/aop").json()
            assert aop["active"]["version"] == 2
            assert aop["active"]["config"]["bank_name_auto_pass_threshold"] == 0.85


def test_note_parser_covers_age_threshold_and_unsupported_requests() -> None:
    with temporary_workspace() as directory:
        with TestClient(create_app(make_settings(directory))) as client:
            age = client.post(
                "/api/aop/propose",
                json={"override_note": "Reject bank letters older than 90 days", "reviewer_name": "Reviewer"},
            ).json()
            assert age["proposed_patch"] == [
                {"op": "update_policy_rule", "key": "max_bank_letter_age_days", "value": 90}
            ]
            alias = client.post(
                "/api/aop/propose",
                json={
                    "override_note": "Accept 'Apex Freight Services' as a billing alias for 'Apex Logistics LLP'",
                    "reviewer_name": "Reviewer",
                },
            ).json()
            assert alias["proposed_patch"][0]["legal_name"] == "Apex Freight Services"
            assert "Apex Logistics LLP" in alias["proposed_patch"][0]["scope_note"]
            unsupported = client.post(
                "/api/aop/propose",
                json={"override_note": "Check the live MCA API for all vendors", "reviewer_name": "Reviewer"},
            ).json()
            assert unsupported["unsupported_reason"]
            assert unsupported["proposed_patch"] == []
            blocked = client.post(
                f"/api/aop/proposals/{unsupported['id']}/merge",
                json={"reviewer_name": "Reviewer"},
            )
            assert blocked.status_code == 400
            refreshed = client.post(f"/api/aop/proposals/{age['id']}/dry-run")
            assert refreshed.status_code == 200
            assert refreshed.json()["dry_run_report"]["total_replayed"] == 0
            discarded = client.post(
                f"/api/aop/proposals/{age['id']}/discard",
                json={"reviewer_name": "Reviewer", "reason": "Policy changed"},
            )
            assert discarded.status_code == 200
            assert discarded.json()["status"] == "DISCARDED"

            stamp = client.post(
                "/api/aop/propose",
                json={
                    "override_note": "Do not require a company stamp on the CBRE form",
                    "reviewer_name": "Reviewer",
                },
            ).json()
            assert stamp["proposed_patch"] == [
                {
                    "op": "update_policy_rule",
                    "key": "require_company_stamp_on_cbre_form",
                    "value": False,
                }
            ]
