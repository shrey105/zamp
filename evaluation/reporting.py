"""Aggregate and report actual benchmark results (no AI-generated scores)."""
from __future__ import annotations

import json
from collections import Counter
from statistics import mean, median
from pathlib import Path

from .scoring import measurement


def metric(rows):
    m = measurement(rows)
    return {**m, "rate": round(m["correct"]/m["total"], 6) if m["total"] else None}


def ratio(n, d):
    return {"numerator": n, "denominator": d, "rate": round(n/d, 6) if d else None}


def _diffs(step, prefix, values):
    return [{"phase": step["phase"], "component": prefix, **r} for r in values if not r["correct"]]


def failures(record):
    out = []
    for step in record["steps"]:
        for group in ("deterministic", "rules"):
            s = step[group]
            out += _diffs(step, group, [s["decision"], *s["checks"], *s["unexpected_exceptions"]])
        out += _diffs(step, "exceptions", step["exceptions"])
        out += _diffs(step, "workflow", step["workflow"])
        if step["extraction"]:
            for group in ("classification", "fields", "signals"):
                out += _diffs(step, group, step["extraction"][group])
    if record["bulk"]:
        out += _diffs({"phase": "bulk"}, "bulk_classification", record["bulk"]["classification"])
    return out


def summarize(records, metadata):
    steps = [s for c in records for s in c["steps"]]
    decision = [s["rules"]["decision"] for s in steps]
    approved = [x for x in decision if x["expected"] == "approved"]
    unapproved = [x for x in decision if x["expected"] != "approved"]
    expected_steps = metadata["expected_verification_steps"]
    elapsed = [s["verification_seconds"] for s in steps]
    provider = [p for c in records for p in c["provider_requests"]]
    fresh = [s["extraction"] for s in steps if s["extraction"] is not None]
    diagnostics = [d for s in fresh for d in s["diagnostics"]]
    classifications = [r for s in fresh for r in s["classification"] if not r["inherited"]]
    fields = [r for s in fresh for r in s["fields"] if not r["inherited"]]
    signals = [r for s in fresh for r in s["signals"] if not r["inherited"]]
    bulk = [r for c in records if c["bulk"] for r in c["bulk"]["classification"]]
    offline = metadata["mode"] == "offline"
    errors = sum(c["error"] is not None for c in records)
    check_labels = sorted({r["target"] for s in steps for r in s["deterministic"]["checks"]})
    details = {
        "metadata": metadata,
        "cases": {"passed": sum(c["passed"] for c in records), "total": len(records), "execution_errors": errors},
        "verification_steps": {"completed": len(steps), "planned": expected_steps},
        "metrics": {
            "case_pass_rate": metric([{"correct": c["passed"]} for c in records]),
            "deterministic_decisions": metric([s["deterministic"]["decision"] for s in steps]),
            "deterministic_checks": metric([r for s in steps for r in s["deterministic"]["checks"]+s["deterministic"]["unexpected_exceptions"]]),
            "end_to_end_decisions": metric(decision),
            "end_to_end_checks": metric([r for s in steps for r in s["rules"]["checks"]+s["rules"]["unexpected_exceptions"]]),
            "exception_resolution": metric([r for s in steps for r in s["exceptions"]]),
            "workflow_assertions": metric([r for s in steps for r in s["workflow"]]),
            "critical_mismatch_detection": metric([r for s in steps for r in s["rules"]["critical"]]),
            "false_rejection_rate": ratio(sum(x["actual"] == "rejected" for x in approved), len(approved)),
            "unnecessary_review_rate": ratio(sum(x["actual"] == "needs_review" for x in approved), len(approved)),
            "nonapproval_rate_for_valid": ratio(sum(x["actual"] != "approved" for x in approved), len(approved)),
            "unsafe_approval_rate": ratio(sum(x["actual"] == "approved" for x in unapproved), len(unapproved)),
            # Do not grant artificial 100% accuracy to the offline fixture oracle.
            "live_classification": None if offline else metric(classifications),
            "live_readable_field_extraction": None if offline else metric([r for r in fields if r["readable"]]),
            "live_critical_field_extraction": None if offline else metric([r for r in fields if r["critical"] and r["readable"]]),
            "live_unreadable_or_absent_field_handling": None if offline else metric([r for r in fields if not r["readable"]]),
            "live_signature_stamp_cheque_signals": None if offline else metric(signals),
            "live_bulk_classification": metric(bulk) if metadata["bulk"] else None,
        },
        "performance": {
            "mean_verification_seconds": round(mean(elapsed), 3) if elapsed else None,
            "median_verification_seconds": round(median(elapsed), 3) if elapsed else None,
            "total_case_seconds": round(sum(c["elapsed_seconds"] for c in records), 3),
            "provider_http_requests": len(provider),
            "provider_requests_per_case": round(len(provider)/len(records), 3) if records else None,
            "provider_http_failures": sum((p.get("http_status") or 0) >= 400 or bool(p.get("error_type")) for p in provider),
            "provider_requests_by_endpoint": dict(Counter(p["endpoint"] for p in provider)),
            "observed_input_tokens": sum(p["input_tokens"] for p in provider if "input_tokens" in p) if any("input_tokens" in p for p in provider) else None,
            "observed_output_tokens": sum(p["output_tokens"] for p in provider if "output_tokens" in p) if any("output_tokens" in p for p in provider) else None,
            "input_token_usage_response_count": sum("input_tokens" in p for p in provider),
            "output_token_usage_response_count": sum("output_tokens" in p for p in provider),
            "extraction_transport_retries": sum(d["transport_retries"] for d in diagnostics),
            "targeted_rereads": sum(d["retry_count"] for d in diagnostics),
            "extraction_diagnostics": dict(Counter(
                code for d in diagnostics for code in
                ([d.get("error_code") or "unknown"] if d.get("source") == "unavailable" else d["retry_errors"])
            )),
            "advisory_issues": sum(s["advisory"]["issues"] for s in steps),
            "advisory_issues_with_ai_suggestion": sum(s["advisory"]["with_ai_suggestion"] for s in steps),
        },
        "rule_coverage": {"labelled_check_targets": check_labels, "count": len(check_labels),
                          "note": "Counts explicitly labelled stable check targets, not every possible AOP branch."},
        "case_summaries": [
            {"id": c["id"], "group": c["group"], "description": c["description"], "passed": c["passed"],
             "error": c["error"], "decision_sequence": [s["rules"]["decision"] for s in c["steps"]],
             "failed_targets": [{"phase": f["phase"], "component": f["component"], "target": f["target"]}
                                for f in failures(c)]} for c in records
        ],
    }
    return details


def compare(current, previous):
    a, b = current["metadata"], previous["metadata"]
    for name in ("dataset_fingerprint", "mode", "selected_cases", "bulk"):
        if a[name] != b[name]:
            raise ValueError(f"Cannot compare runs with different {name}; use the same dataset, mode, cases and bulk setting.")
    rows = []
    for name, value in current["metrics"].items():
        prior = previous["metrics"].get(name)
        if value is not None and prior is not None and value["rate"] is not None and prior["rate"] is not None:
            rows.append({"metric": name, "previous_rate": prior["rate"], "current_rate": value["rate"],
                         "delta_percentage_points": round((value["rate"]-prior["rate"])*100, 3)})
    before = {c["id"]: c["passed"] for c in previous["case_summaries"]}
    return {"previous_model": b["model"], "current_model": a["model"], "metrics": rows,
            "regressions": [c["id"] for c in current["case_summaries"] if before.get(c["id"]) is True and not c["passed"]],
            "improved": [c["id"] for c in current["case_summaries"] if before.get(c["id"]) is False and c["passed"]]}


def _format_metric(value):
    if value is None or value["rate"] is None:
        return "Not measured"
    n = value.get("correct", value.get("numerator"))
    d = value.get("total", value.get("denominator"))
    return f"{value['rate']*100:.2f}% ({n}/{d})"


def report_markdown(summary, records):
    m = summary["metadata"]
    c = summary["cases"]
    lines = ["# Vendor onboarding benchmark", "",
             f"- Mode: **{m['mode']}**", f"- Dataset: {m['dataset_version']} (fingerprint `{m['dataset_fingerprint']}`)",
             f"- Model: {m['model'] or 'not called'}", f"- Git revision: `{m['git_revision']}` (local modifications: {m['git_dirty']})",
             f"- Cases passed: **{c['passed']}/{c['total']}**; execution errors: {c['execution_errors']}",
             f"- Verification steps completed: {summary['verification_steps']['completed']}/{summary['verification_steps']['planned']}", "",
             "Offline mode injects independently labelled readings into the real backend. It does **not** measure AI extraction, document recognition, real-world accuracy or provider latency. Live mode scores fresh reads; reused evidence is checked in workflow assertions. Failed or uncompleted cases are shown explicitly.", "",
             "## Metrics", "", "| Metric | Result |", "|---|---:|"]
    for k, value in summary["metrics"].items():
        lines.append(f"| {k.replace('_', ' ').title()} | {_format_metric(value)} |")
    lines.extend(["", "## Performance and provider use", "", "| Metric | Value |", "|---|---:|"])
    for k, value in summary["performance"].items():
        lines.append(f"| {k.replace('_', ' ').title()} | {json.dumps(value) if isinstance(value, dict) else value if value is not None else 'Not available'} |")
    lines.extend(["", "Token counts are only for responses exposing usage metadata; they are not billing totals. Verification latency includes in-process backend work and completion of post-verification automation; it excludes frontend/network-to-backend latency. Advisory text quality is not automatically graded.", "",
                  "## Scenario results", "", "| ID | Scenario | Result | Decisions (expected → actual) |", "|---|---|---|---|"])
    for case in summary["case_summaries"]:
        seq = "; ".join(f"{r['expected']} → {r['actual']}" for r in case["decision_sequence"]) or "Not completed"
        lines.append(f"| {case['id']} | {case['description']} | {'PASS' if case['passed'] else 'ERROR' if case['error'] else 'FAIL'} | {seq} |")
    lines.extend(["", "## Failure details", ""])
    for case in records:
        if case["passed"]:
            continue
        lines.append(f"### {case['id']} — {case['description']}")
        if case["notes"]:
            lines.extend(["", case["notes"]])
        if case["error"]:
            lines.extend(["", "*Execution error:* " + case["error"]])
        lines.append("")
        for f in failures(case):
            expected = json.dumps(f["expected"], ensure_ascii=False)
            actual = json.dumps(f["actual"], ensure_ascii=False)
            lines.append(f"- **{f['phase']} / {f['component']} / {f['target']}**: expected `{expected}`; actual `{actual}`.")
        lines.append("")
    if "comparison" in summary:
        comp = summary["comparison"]
        lines.extend(["## Comparison with previous run", "", f"Improved cases: {', '.join(comp['improved']) or 'none'}",
                      f"Regressions: {', '.join(comp['regressions']) or 'none'}", "", "| Metric | Change (percentage points) |", "|---|---:|"])
        lines.extend(f"| {r['metric']} | {r['delta_percentage_points']:+.3f} |" for r in comp["metrics"])
    return "\n".join(lines) + "\n"


def write_reports(directory: Path, summary, records):
    directory.mkdir(parents=True, exist_ok=False)
    (directory / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    (directory / "details.json").write_text(json.dumps(records, indent=2, ensure_ascii=False)+"\n", encoding="utf-8")
    (directory / "report.md").write_text(report_markdown(summary, records), encoding="utf-8")
