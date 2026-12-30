"""Live synthetic vendor-risk smoke test through real API routes, with isolated data.

Run one or more profiles explicitly, e.g.
python -m evaluation.run_risk_evaluation --profile low --profile incomplete
No real vendor records or emails are touched. Uses the configured paid API key.
"""
from __future__ import annotations

import argparse
from dataclasses import replace
from datetime import date
import json
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
from time import perf_counter, sleep

from fastapi.testclient import TestClient

from backend.app.config import Settings
from backend.app.main import create_app
from evaluation.risk_demo_documents import documents

EXPECTED = {
    "low": ("low", "recommended"),
    "medium": ("medium", "recommended_with_conditions"),
    "high": ("high", "not_recommended"),
    "incomplete": ("incomplete", "human_review_required"),
}


def run_profile(config: Settings, profile: str) -> dict:
    vendor, pdfs = documents("low" if profile == "incomplete" else profile, date.today())
    if profile == "incomplete":
        pdfs.pop("credit_report")
    started = perf_counter()
    with TemporaryDirectory(prefix="risk-live-") as tmp:
        path = Path(tmp)
        settings = replace(config, mock_mode=False, gemini_review_enabled=True, reviewer_password=secrets.token_urlsafe(24),
                           reviewer_cookie_secure=False, database_path=path/"onboarding.sqlite3",
                           upload_dir=path/"uploads", email_delivery="outbox", operations_email="")
        with TestClient(create_app(settings)) as client:
            client.post("/api/auth/login", json={"password":settings.reviewer_password}).raise_for_status()
            response = client.post("/api/risk-assessments", data={"vendor_name":vendor},
                                   files=[(slot,(slot+".pdf",content,"application/pdf")) for slot,content in pdfs.items()])
            response.raise_for_status()
            result = client.get("/api/risk-assessments/"+response.json()["id"])
            result.raise_for_status()
            case = result.json()
    report = case.get("report") or {}
    decision = report.get("decision") or {}
    expected_band,expected_decision = EXPECTED[profile]
    # Incomplete documents must stay unclassified, complete cases should not need
    # escalation. A deviation from the demo target is visible rather than hidden.
    passed = (case["status"]=="completed" and all(d["status"] == "read" for d in case["documents"].values())
              and report.get("classification")==expected_band
              and decision.get("recommendation")==expected_decision
              and (decision.get("source")=="gemini" if profile != "incomplete" else
                   report.get("overall_score") is None and any("Credit report" in m for m in report.get("missing", []))
                   and all(c["score"] is not None for c in report["categories"] if c["id"] != "financial")))
    return {"profile":profile, "passed":passed, "seconds":round(perf_counter()-started,2), 
            "expected_classification":expected_band, "expected_recommendation":expected_decision,
            "status":case["status"], "error":case.get("error"), "documents":case["documents"], "report":report}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", action="append", choices=EXPECTED, required=True, help="repeat for multiple profiles")
    parser.add_argument("--output", type=Path, help="optional JSON report of all results")
    parser.add_argument("--pause", type=int, default=0, help="seconds between profiles for rate-limited API access")
    args=parser.parse_args()
    config=Settings.from_env()
    if not config.gemini_api_key:
        parser.error("GEMINI_API_KEY must be configured in backend/.env or the environment")
    results=[]
    for profile in dict.fromkeys(args.profile):
        if results and args.pause > 0:
            sleep(args.pause)
        print(f"Running {profile} with {config.gemini_model}...", flush=True)
        try:
            result=run_profile(config,profile)
        except Exception as exc:
            result={"profile":profile,"passed":False,"status":"execution_error","error":type(exc).__name__}
        results.append(result)
        report=result.get("report") or {}
        decision=report.get("decision") or {}
        print(f"  {'PASS' if result['passed'] else 'FAIL'} — {report.get('classification','unavailable')}, "
              f"score={report.get('overall_score')}, decision={decision.get('recommendation','unavailable')}, "
              f"seconds={result.get('seconds','—')}")
        if not result["passed"]:
            print("  Inspect evidence, missing fields and escalation reasons:", decision.get("escalation_reasons",result.get("error")))
    if args.output:
        args.output.parent.mkdir(parents=True,exist_ok=True)
        args.output.write_text(json.dumps(results,indent=2,ensure_ascii=False,allow_nan=False),encoding="utf-8")
    print(f"Passed {sum(r['passed'] for r in results)}/{len(results)}. Live scores may vary; do not treat demo targets as validated ground truth.")
    return 0 if all(r["passed"] for r in results) else 1


if __name__=="__main__":
    raise SystemExit(main())
