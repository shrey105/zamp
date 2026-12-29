"""Command-line entry point: python evaluation/run_evaluation.py --help"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

# Support direct script invocation from the repository root, including Windows.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.config import Settings
from backend.app.gemini import PROMPT_VERSION
from evaluation.benchmark import DATASET_VERSION, cases
from evaluation.documents import materialize
from evaluation.reporting import compare, summarize, write_reports
from evaluation.runner import run_case


def git_state():
    try:
        return (subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                bool(subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT, text=True).strip()))
    except (OSError, subprocess.CalledProcessError):
        return "unknown", None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Evaluate the Zamp onboarding pipeline on synthetic fixtures only.")
    parser.add_argument("--mode", choices=("offline", "live"), default="offline",
                        help="Offline: labelled oracle readings, zero API calls. Live: actual Gemini extraction.")
    parser.add_argument("--case", action="append", dest="case_ids", metavar="TC_001",
                        help="Select a case. Repeat for multiple cases; default all in offline mode.")
    parser.add_argument("--all", action="store_true", help="Explicitly authorize the full live suite (many provider requests).")
    parser.add_argument("--bulk", action="store_true", help="Also test live blind bulk classifier (extra Gemini calls).")
    parser.add_argument("--list-cases", action="store_true")
    parser.add_argument("--generate-only", action="store_true", help="Generate the complete reusable labelled dataset without testing.")
    parser.add_argument("--compare", type=Path, metavar="SUMMARY_JSON", help="Compare against a compatible earlier summary.json.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any completed case misses an expectation (errors exit 2).")
    parser.add_argument("--reports-dir", type=Path, default=ROOT/"evaluation"/"reports")
    args = parser.parse_args(argv)
    collection = cases()
    if args.list_cases:
        for case in collection:
            print(f"{case.id} [{case.group}] {case.description}")
        return 0
    if args.case_ids and args.all:
        parser.error("Use --case or --all, not both.")
    if args.case_ids and set(args.case_ids)-{c.id for c in collection}:
        parser.error(f"Unknown case: {', '.join(sorted(set(args.case_ids)-{c.id for c in collection}))}")
    if args.bulk and args.mode != "live":
        parser.error("--bulk is only available in live mode.")
    if args.mode == "live" and not args.generate_only and not (args.case_ids or args.all):
        parser.error("Live mode may incur provider costs. Select --case TC_001 or explicitly pass --all.")
    artifacts, manifest = materialize(ROOT/"evaluation"/"datasets", collection)
    print(f"Dataset: {DATASET_VERSION}; {len(collection)} scenarios, {len(artifacts)} files", flush=True)
    if args.generate_only:
        print(f"Generated in {ROOT/'evaluation'/'datasets'/DATASET_VERSION}")
        return 0
    selected = [c for c in collection if not args.case_ids or c.id in args.case_ids]
    env = Settings.from_env()
    if args.mode == "live" and not env.gemini_api_key:
        parser.error("GEMINI_API_KEY missing. Configure your existing backend/.env; do not pass credentials on the command line.")
    if args.mode == "live" and (env.mock_mode or not env.gemini_review_enabled):
        parser.error("Live evaluation requires MOCK_MODE=false and ENABLE_GEMINI_REVIEW=true in backend/.env.")
    revision, dirty = git_state()
    metadata = {
        "dataset_version": DATASET_VERSION, "dataset_fingerprint": manifest["fingerprint"],
        "mode": args.mode, "model": env.gemini_model if args.mode == "live" else None,
        "prompt_version": PROMPT_VERSION, "git_revision": revision, "git_dirty": dirty,
        "timestamp_utc": datetime.now(timezone.utc).isoformat(),
        "selected_cases": [c.id for c in selected], "bulk": args.bulk,
        "expected_verification_steps": sum(1+len(c.revisions) for c in selected),
        "security_limits": {"max_upload_bytes": env.max_upload_bytes, "max_pdf_pages": env.max_pdf_pages,
                            "max_image_pixels": env.max_image_pixels},
        "policy": "fresh database, application default AOP; no real email; synthetic inputs only",
    }
    previous = None
    if args.compare:
        try:
            previous = json.loads(args.compare.read_text(encoding="utf-8"))
            # Validate compatibility before spending provider quota.
            for name in ("dataset_fingerprint", "mode", "selected_cases", "bulk"):
                if metadata[name] != previous["metadata"][name]:
                    parser.error(f"Previous report has a different {name}. Choose matching settings.")
        except (OSError, KeyError, ValueError, TypeError) as exc:
            parser.error(f"Could not read compatible previous summary: {type(exc).__name__}")
    print(f"Mode: {args.mode} | Isolated temporary DBs | Cases: {len(selected)}"
          + (f" | configured model: {env.gemini_model}" if args.mode == "live" else " | no Gemini calls"), flush=True)
    records = []
    for case in selected:
        print(f"Running {case.id}: {case.description} ...", flush=True)
        record = run_case(case, artifacts, env, args.mode, bulk=args.bulk)
        records.append(record)
        print(f"  {'PASS' if record['passed'] else 'ERROR' if record['error'] else 'FAIL'} "
              f"({record['elapsed_seconds']:.2f}s; {len(record['provider_requests'])} Gemini requests)"
              + (f" — {record['error']}" if record["error"] else ""), flush=True)
    summary = summarize(records, metadata)
    if previous:
        summary["comparison"] = compare(summary, previous)
    folder = args.reports_dir / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")+"-"+args.mode)
    write_reports(folder, summary, records)
    score = summary["cases"]
    print(f"\nBenchmark: {score['passed']}/{score['total']} cases passed; {score['execution_errors']} execution errors.")
    print(f"Reports: {folder}")
    if score["execution_errors"]:
        return 2
    return 1 if args.strict and score["passed"] != score["total"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
