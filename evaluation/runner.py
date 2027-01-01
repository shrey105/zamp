"""Run the production API in-process against isolated, labelled benchmark cases."""
from __future__ import annotations

import hashlib
import json
import secrets
import tempfile
import time
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

from backend.app.aop_service import active_aop_config
from backend.app.config import Settings
from backend.app.db import connect
from backend.app.gemini import SLOT_FIELDS
from backend.app.main import create_app
from backend.app.security import inspect_and_sanitize
from backend.app.validators import evaluate_rule_matrix, route_decision

from .benchmark import Case, META
from .documents import Artifact
from .scoring import comparison, score_exceptions, score_extraction, score_rules, step_passed


class EvaluationError(RuntimeError):
    pass


class ProviderMeter:
    """Count actual Gemini HTTP attempts (including failed and advisory calls).

    The patch is scoped to the benchmark subprocess. It never changes payloads,
    retry policy, model selection, tokens, or application behavior.
    """
    def __init__(self, live: bool):
        self.live = live
        self.phase = "setup"
        self.calls = []
        self.original = httpx.AsyncClient.post

    def context(self):
        async def observed(client, url, *args, **kwargs):
            parsed = urlparse(str(url))
            if parsed.hostname != "generativelanguage.googleapis.com":
                raise EvaluationError("Unexpected outbound HTTP request blocked by benchmark")
            if not self.live:
                raise EvaluationError("Offline evaluation must never call Gemini")
            entry = {"phase": self.phase, "endpoint": "generateContent" if parsed.path.endswith(":generateContent") else "interactions",
                     "http_status": None, "latency_seconds": None}
            self.calls.append(entry)
            start = time.perf_counter()
            try:
                response = await self.original(client, url, *args, **kwargs)
                entry["http_status"] = response.status_code
                try:
                    value = response.json()
                    usage = value.get("usageMetadata") or value.get("usage") or {}
                    # Provider can omit usage metadata, including on failed requests.
                    for label, keys in {
                        "input_tokens": ("promptTokenCount", "total_input_tokens", "input_tokens"),
                        "output_tokens": ("candidatesTokenCount", "total_output_tokens", "output_tokens"),
                        "total_tokens": ("totalTokenCount", "total_tokens"),
                    }.items():
                        for key in keys:
                            if type(usage.get(key)) is int:
                                entry[label] = usage[key]
                                break
                except (ValueError, TypeError, AttributeError):
                    pass
                return response
            except Exception as exc:
                entry["error_type"] = type(exc).__name__
                raise
            finally:
                entry["latency_seconds"] = round(time.perf_counter() - start, 3)
        return patch.object(httpx.AsyncClient, "post", observed)


def checked(response, expected_status):
    if response.status_code not in expected_status:
        # Only return the application's bounded error detail, not credentials or payloads.
        try:
            detail = response.json().get("detail")
        except (ValueError, AttributeError):
            detail = None
        raise EvaluationError(f"{response.request.method} {response.request.url.path}: HTTP {response.status_code}"
                              + (f" ({str(detail)[:400]})" if detail else ""))
    return response.json()


def detail(client, sid):
    return checked(client.get(f"/api/submissions/{sid}"), {200})


def clean_bytes(artifact, config):
    return inspect_and_sanitize(artifact.path.name, artifact.content, max_bytes=config.max_upload_bytes,
                               max_pdf_pages=config.max_pdf_pages, max_image_pixels=config.max_image_pixels).content


def oracle_stage(artifact: Artifact):
    doc = artifact.document
    return {"classification": doc.classification, "source": "benchmark_oracle",
            "available": True, "needs_human_review": False,
            "extracted_fields": {k: deepcopy(v) for k, v in doc.fields.items() if v is not None},
            "signals": {k: v for k, v in doc.signals.items() if v is not None}}


def _fixture_extractor(artifacts, config):
    truth = {}
    calls = []
    for artifact in artifacts:
        sha = hashlib.sha256(clean_bytes(artifact, config)).hexdigest()
        if sha in truth and truth[sha] != oracle_stage(artifact):
            raise EvaluationError(f"Ambiguous benchmark oracle for {artifact.document.key}")
        truth[sha] = oracle_stage(artifact)
    async def extract(content, media_type, slot, **kwargs):
        sha = hashlib.sha256(content).hexdigest()
        calls.append({"slot": slot, "sha256": sha, "force_extract": bool(kwargs.get("force_extract"))})
        if sha not in truth:
            raise EvaluationError("Unlabelled document encountered by offline fixture extractor")
        return deepcopy(truth[sha])
    return extract, calls


def _document_keys(result, artifacts):
    keys = {a.path.name: a.document.key for a in artifacts}
    return {d["id"]: keys.get(d["original_filename"], d["slot"]) for d in result["documents"]}


def _multipart(artifacts):
    return [(a.document.slot, (a.path.name, a.content, a.media_type)) for a in artifacts]


def _save(client, sid, artifacts, *, remove_slots=()):
    current = detail(client, sid)
    data = {"metadata_json": json.dumps(META), "expected_updated_at": current["updated_at"],
            "remove_slots_json": json.dumps(list(remove_slots))}
    start = time.perf_counter()
    checked(client.put(f"/api/submissions/{sid}/draft", data=data, files=_multipart(artifacts)), {200})
    return round(time.perf_counter() - start, 3)


def _submit(client, sid):
    start = time.perf_counter()
    accepted = checked(client.post(f"/api/submissions/{sid}/verify"), {200, 202})
    result = detail(client, accepted["id"])
    return result, round(time.perf_counter() - start, 3)


def _score_deterministic(current, expected, config, aop):
    docs = [{"id": "oracle-" + a.document.key, "slot": a.document.slot,
             "sha256": hashlib.sha256(clean_bytes(a, config)).hexdigest(),
             "classification": a.document.classification, "stage2": oracle_stage(a)} for a in current]
    checks = evaluate_rule_matrix(META, docs, [], aop)
    return score_rules(checks, route_decision(checks), expected,
                       {d["id"]: a.document.key for d, a in zip(docs, current)})


def _evaluate_step(result, current, expected, config, aop, mode, phase, upload_seconds, verify_seconds):
    keys = _document_keys(result, current)
    report = result.get("exception_report") or {}
    expected_hashes = {a.path.name: hashlib.sha256(clean_bytes(a, config)).hexdigest() for a in current}
    observed_hashes = {d["original_filename"]: d["sha256"] for d in result["documents"]}
    step = {
        "phase": phase, "aop_version": result.get("aop_version"),
        "upload_seconds": upload_seconds, "verification_seconds": verify_seconds,
        "deterministic": _score_deterministic(current, expected, config, aop),
        "rules": score_rules(result["rule_matrix"], result["status"], expected, keys),
        "exceptions": score_exceptions(result, expected, keys),
        "advisory": {"source": report.get("source"), "issues": len(report.get("issues", [])),
                     "with_ai_suggestion": sum(bool(i.get("ai_suggestion")) for i in report.get("issues", []))},
        "workflow": [comparison("saved_document_count", len(current), len(result["documents"])),
                     comparison("stored_file_integrity", expected_hashes, observed_hashes),
                     comparison("terminal_status", True, result["status"] not in {"draft", "processing", "processing_failed"})],
        "extraction": score_extraction(result["documents"], current, SLOT_FIELDS) if mode == "live" else None,
    }
    return step


def _bulk(client, artifacts):
    files = [("files", (a.path.name, a.content, a.media_type)) for a in artifacts]
    start = time.perf_counter()
    result = checked(client.post("/api/ingestion/classify", files=files), {200})
    by_index = {s["index"]: s for s in result["suggestions"]}
    return {"seconds": round(time.perf_counter() - start, 3), "classification": [
        comparison(a.document.key, a.document.classification, by_index.get(i, {}).get("suggested_slot"),
                   source=by_index.get(i, {}).get("source"), error_code=by_index.get(i, {}).get("error_code"))
        for i, a in enumerate(artifacts)]}


def _immutable_snapshot(result):
    return (result["status"], result["metadata"], result["rule_matrix"],
            [(d["id"], d["sha256"], d["stage2"]) for d in result["documents"]])


def run_case(case: Case, artifact_index, env: Settings, mode: str, *, bulk=False):
    resources = [a for (cid, _, _), a in artifact_index.items() if cid == case.id]
    initial = [artifact_index[(case.id, "documents", doc.key)] for doc in case.documents]
    record = {"id": case.id, "group": case.group, "description": case.description, "notes": case.notes,
              "steps": [], "bulk": None, "provider_requests": [], "error": None}
    started = time.perf_counter()
    meter = ProviderMeter(mode == "live")
    try:
        # One temporary DB per scenario: no cross-case contamination or real vendor data.
        with tempfile.TemporaryDirectory(prefix="zamp-eval-") as tmp:
            password = secrets.token_urlsafe(24)
            config = replace(env, database_path=Path(tmp)/"benchmark.sqlite3", upload_dir=Path(tmp)/"uploads",
                             reviewer_password=password, reviewer_cookie_secure=False, onboarding_demo_mode=False,
                             allow_duplicate_demo_submissions=False,
                             # The isolated benchmark uses a reserved .invalid address and no external DNS.
                             public_app_url="http://localhost:5173", email_delivery="outbox", check_contact_domain=False,
                             smtp_host="", smtp_username="", smtp_password="", smtp_from="", operations_email="",
                             mock_mode=mode == "offline", gemini_review_enabled=mode == "live",
                             gemini_api_key=env.gemini_api_key if mode == "live" else "")
            from contextlib import nullcontext
            fixture, fixture_calls = _fixture_extractor(resources, config) if mode == "offline" else (None, [])
            with meter.context(), (patch("backend.app.lifecycle.classify_and_extract", fixture) if fixture else nullcontext()):
                with TestClient(create_app(config)) as client:
                    checked(client.post("/api/auth/login", json={"password": password}), {200})
                    with connect(config.database_path) as conn:
                        version, aop = active_aop_config(conn)
                    record["aop_version"], record["aop_config"] = version, aop
                    if bulk:
                        meter.phase = "bulk_classification"
                        record["bulk"] = _bulk(client, initial)
                    meter.phase = "initial"
                    sid = checked(client.post("/api/submissions/drafts"), {201})["id"]
                    upload_seconds = _save(client, sid, initial)
                    result, seconds = _submit(client, sid)
                    current = initial[:]
                    step = _evaluate_step(result, current, case.expected, config, aop, mode, "initial", upload_seconds, seconds)
                    step["workflow"].append(comparison("case_identity", sid, result.get("case_id")))
                    record["steps"].append(step)
                    # Revision tests use the same saved case, not a new registration.
                    for i, revision in enumerate(case.revisions):
                        phase = f"revision_{i+1}_{revision.mode}"
                        meter.phase = phase
                        previous = result
                        prior_id = previous["id"]
                        snapshot = _immutable_snapshot(previous)
                        before_calls = len(fixture_calls)
                        reopened = checked(client.post(f"/api/submissions/{prior_id}/reopen",
                            json={"mode": revision.mode, "reason": "Synthetic benchmark revision"}), {200})
                        rid = reopened["id"]
                        update = [artifact_index[(case.id, f"revision_{i+1}", d.key)] for d in revision.documents]
                        upload_seconds = 0.0
                        if revision.mode == "replace":
                            current = [a for a in current if a.document.slot not in revision.replaced_slots] + update
                            upload_seconds = _save(client, rid, update, remove_slots=revision.replaced_slots)
                        result, seconds = _submit(client, rid)
                        step = _evaluate_step(result, current, revision.expected, config, aop, mode, phase, upload_seconds, seconds)
                        before_docs = {d["original_filename"]: d for d in previous["documents"]}
                        expected_inherited = sorted(a.path.name for a in current if revision.mode == "replace"
                            and a.document.slot not in revision.replaced_slots and a.path.name in before_docs
                            and before_docs[a.path.name]["stage2"].get("available") is True
                            and before_docs[a.path.name]["stage2"].get("source") not in {"mock", "pending", "unavailable"})
                        actual_inherited = sorted(d["original_filename"] for d in result["documents"] if d["is_inherited"])
                        step["workflow"] += [
                            comparison("new_revision", True, rid != prior_id),
                            comparison("same_case", sid, result.get("case_id")),
                            comparison("parent_revision", prior_id, result.get("parent_submission_id")),
                            comparison("retained_extraction_results", expected_inherited, actual_inherited),
                            comparison("previous_decision_immutable", True, snapshot == _immutable_snapshot(detail(client, prior_id))),
                        ]
                        if mode == "offline":
                            step["workflow"].append(comparison("fixture_extractions", len(current)-len(expected_inherited), len(fixture_calls)-before_calls))
                            if revision.mode == "rerun":
                                step["workflow"].append(comparison("force_fresh_extraction", True,
                                    all(c["force_extract"] for c in fixture_calls[before_calls:])))
                        elif revision.mode == "rerun":
                            step["workflow"].append(comparison("force_fresh_extraction", True,
                                all(d["stage2"].get("cached") is False for d in result["documents"])))
                        if revision.repeat_application:
                            meter.phase = "duplicate_application"
                            before_count, before_fixture = len(meter.calls), len(fixture_calls)
                            repeat = checked(client.post("/api/submissions/drafts"), {201})["id"]
                            _save(client, repeat, current)
                            duplicate, _ = _submit(client, repeat)
                            matches = duplicate.get("duplicate_candidates", [])
                            step["workflow"] += [
                                comparison("repeat_registration_flagged", "duplicate_candidate", duplicate["status"]),
                                comparison("repeat_links_to_current_case", True,
                                    any(m.get("case_id") == sid and m.get("submission_id") == result["id"] for m in matches)),
                                comparison("duplicate_preflight_no_extraction", 0,
                                    len(meter.calls)-before_count+len(fixture_calls)-before_fixture),
                            ]
                        record["steps"].append(step)
                    record["fixture_extractions"] = len(fixture_calls) if mode == "offline" else None
    except EvaluationError as exc:
        record["error"] = str(exc)
    except Exception as exc:
        # Generic network/provider exceptions are handled by the production app.
        # Avoid printing raw exceptions that could contain configuration or request details.
        record["error"] = f"Benchmark execution error: {type(exc).__name__}"
    finally:
        record["provider_requests"] = meter.calls
        record["elapsed_seconds"] = round(time.perf_counter()-started, 3)
    record["passed"] = (record["error"] is None and len(record["steps"]) == 1+len(case.revisions)
                        and all(step_passed(s) and step_passed({**s, "rules":s["deterministic"],
                                        "exceptions": [], "workflow": [], "extraction": None}) for s in record["steps"])
                        and (not bulk or record["bulk"] is not None and all(r["correct"] for r in record["bulk"]["classification"])))
    return record
