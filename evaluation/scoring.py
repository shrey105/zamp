"""Deterministic scoring against independently authored labels."""
from __future__ import annotations

from .benchmark import Expected
from .documents import Artifact

CRITICAL_FIELDS = {"pan", "gstin", "gstins", "cin", "udyam_number", "ifsc", "account_number"}
TEXT_FIELDS = {"legal_name", "bank_holder", "state_declared", "entity_type"}


def comparison(target, expected, actual, *, correct=None, **extra):
    return {"target": target, "expected": expected, "actual": actual,
            "correct": (type(expected) is type(actual) and expected == actual) if correct is None else correct, **extra}


def same_field(key, expected, actual):
    # Missing/unreadable is a labelled negative; guessing an identifier fails.
    if expected is None:
        return actual is None or actual == ""
    if type(expected) is not type(actual):
        return False
    if key == "gstins" and isinstance(expected, list):
        return all(isinstance(v, str) for v in actual) and sorted(expected) == sorted(v.strip() for v in actual)
    if isinstance(expected, str):
        if key in TEXT_FIELDS:
            return " ".join(expected.split()).casefold() == " ".join(actual.split()).casefold()
        return expected == actual.strip()  # especially no loss of leading zeroes
    return expected == actual


def measurement(rows):
    return {"correct": sum(row["correct"] for row in rows), "total": len(rows)}


def stable_code(code, document_keys):
    for doc_id, key in document_keys.items():
        suffix = "_" + doc_id
        if code.endswith(suffix):
            return code[:-len(suffix)] + "@" + key
    return code


def score_rules(checks, status, expected: Expected, document_keys):
    actual = {stable_code(c["code"], document_keys): c["status"] for c in checks}
    rows = [comparison(code, value, actual.get(code)) for code, value in expected.checks.items()]
    # Record extra non-passing checks, not additional passing audit checks.
    unexpected = [comparison(code, "no exception", value) for code, value in actual.items()
                  if code not in expected.checks and value in {"fail", "review"}]
    return {"decision": comparison("decision", expected.status, status),
            "checks": rows, "unexpected_exceptions": unexpected,
            "critical": [comparison(code, "fail", actual.get(code)) for code in expected.critical_checks]}


def score_extraction(documents, artifacts: list[Artifact], slot_fields):
    by_name = {item["original_filename"]: item for item in documents}
    classifications, fields, signals = [], [], []
    diagnostics = []
    for artifact in artifacts:
        spec = artifact.document
        actual = by_name.get(spec.filename, {})
        stage = actual.get("stage2") or {}
        available = stage.get("available") is True and stage.get("source") != "unavailable"
        classification = actual.get("classification") if available else None
        classifications.append(comparison(spec.key, spec.classification, classification,
                                          source=stage.get("source"), inherited=bool(actual.get("is_inherited"))))
        truth_fields = dict(spec.fields)
        # For wrong-slot inputs, the backend cannot request fields not in that slot's schema.
        # Still penalize inventing a PAN on a document with no PAN.
        if spec.classification != spec.slot:
            truth_fields = {k: v for k, v in truth_fields.items() if k in slot_fields[spec.slot]}
        for key in slot_fields[spec.slot]:
            if key in CRITICAL_FIELDS and key not in truth_fields:
                # The form schema requests gstins (array), not gstin (single).
                if spec.slot == "cbre_vendor_form" and key == "gstin":
                    continue
                truth_fields[key] = None
        for key, value in truth_fields.items():
            actual_value = (stage.get("extracted_fields") or {}).get(key)
            fields.append(comparison(f"{spec.key}.{key}", value, actual_value,
                                     correct=available and same_field(key, value, actual_value),
                                     critical=key in CRITICAL_FIELDS, readable=value is not None,
                                     inherited=bool(actual.get("is_inherited"))))
        for key, value in spec.signals.items():
            actual_value = (stage.get("signals") or {}).get(key)
            signals.append(comparison(f"{spec.key}.{key}", value, actual_value,
                                      correct=available and same_field(key, value, actual_value),
                                      inherited=bool(actual.get("is_inherited"))))
        rereads = stage.get("retry_attempts", [])
        transports = [read.get("transport_attempts", []) for read in [stage, *rereads]]
        retries = sum(max(0, len(group) - 1) for group in transports)
        if not actual.get("is_inherited") and (not available or rereads or retries):
            diagnostics.append({"document": spec.key, "source": stage.get("source"),
                                "transport_retries": retries,
                                "transport_errors": [a["error_code"] for group in transports for a in group if a.get("error_code")],
                                "error_code": stage.get("error_code"), "retry_count": stage.get("retry_count", 0),
                                "retry_errors": [a.get("error_code") for a in stage.get("retry_attempts", []) if a.get("error_code")]})
    return {"classification": classifications, "fields": fields, "signals": signals, "diagnostics": diagnostics}


def score_exceptions(result, expected: Expected, document_keys):
    report = result.get("exception_report")
    if not isinstance(report, dict):
        return [comparison("exception_report_present", True, False)]
    issues = {stable_code(i["check_code"], document_keys): i for i in report.get("issues", [])}
    actual_nonpass = {stable_code(c["code"], document_keys): c["status"]
                      for c in result["rule_matrix"] if c["status"] in {"fail", "review"}}
    labels = {k: v for k, v in expected.checks.items() if v in {"fail", "review"}}
    checks = [comparison("requested_slots", sorted(expected.requested_slots), sorted(report.get("requested_slots", []))),
              comparison("exception_report_consistency", actual_nonpass, {k: v["status"] for k, v in issues.items()}),
              comparison("expected_exception_checks", labels, {k: v["status"] for k, v in issues.items()})]
    checks += [comparison(f"cause:{code}", value, issues.get(code, {}).get("cause")) for code, value in expected.causes.items()]
    # Advisory wording is not scored as factual correctness; the rule labels and
    # requested slots are objectively testable. Record coverage separately.
    return checks


def step_passed(step):
    rows = [step["rules"]["decision"], *step["rules"]["checks"], *step["rules"]["unexpected_exceptions"],
            *step["exceptions"], *step["workflow"]]
    if step.get("extraction"):
        for group in ("classification", "fields", "signals"):
            rows.extend(step["extraction"][group])
    return all(row["correct"] for row in rows)
