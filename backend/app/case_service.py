"""Find vendor case lineage without treating a shared identifier as authorization."""
from collections import defaultdict
import json

from .validators import is_valid_pan

NON_CASE = {"duplicate_candidate"}


def case_index(connection):
    rows = {r["id"]: dict(r) for r in connection.execute(
        "SELECT id,parent_submission_id,status,decision_source,metadata_json,created_at,updated_at FROM submissions ORDER BY created_at,id")}
    roots = {}
    for sid in rows:
        current, seen = sid, set()
        while rows.get(current, {}).get("parent_submission_id") in rows and current not in seen:
            seen.add(current)
            current = rows[current]["parent_submission_id"]
        roots[sid] = current
    latest = {}
    for sid, row in rows.items():
        if row["status"] not in NON_CASE:
            latest[roots[sid]] = sid
    return rows, roots, latest


def case_details(connection, sid):
    rows, roots, latest = case_index(connection)
    if sid not in rows:
        return None
    root = roots[sid]
    current = latest.get(root, sid)
    return {"case_id": root, "latest_submission_id": current,
            "latest_status": rows[current]["status"], "is_latest": sid == current}


def demo_replays(connection, submission_id, documents):
    """Exclude only repeat applications with the same browser owner and identical form."""
    forms = {d["sha256"] for d in documents if d["slot"] == "cbre_vendor_form"}
    if not forms:
        return set()
    _, roots, _ = case_index(connection)
    root = roots.get(submission_id)
    owned = {r["root_id"] for r in connection.execute(
        "SELECT root_id FROM vendor_portal_cases WHERE owner_hash="
        "(SELECT owner_hash FROM vendor_portal_cases WHERE root_id=?)", (root,))}
    if not owned:
        return set()
    repeated = {roots[d["submission_id"]] for d in connection.execute(
        "SELECT submission_id,sha256 FROM documents WHERE slot='cbre_vendor_form'")
        if d["sha256"] in forms and roots.get(d["submission_id"]) in owned}
    return {sid for sid, family in roots.items() if family in repeated and family != root}


def find_candidates(connection, submission_id, metadata, documents, *, before_extraction=False, excluded=()):
    """Report candidate cases, never auto-merge. Bank numbers and names alone are not identity."""
    rows, roots, latest = case_index(connection)
    own_root = roots.get(submission_id, submission_id)
    own = rows.get(submission_id, {})
    pan = str(metadata.get("pan") or "").upper().strip()
    form_hashes = {d["sha256"] for d in documents if d.get("slot") == "cbre_vendor_form" and d.get("sha256")}
    form_matches = defaultdict(set)
    if form_hashes:
        for d in connection.execute("SELECT submission_id,sha256 FROM documents WHERE slot='cbre_vendor_form'"):
            if d["sha256"] in form_hashes:
                form_matches[d["submission_id"]].add("same_vendor_form")
    prior_pans = {}
    if not before_extraction and is_valid_pan(pan):
        for doc in connection.execute("SELECT submission_id,classification,stage2_json FROM documents WHERE slot='company_pan'"):
            try:
                stage = json.loads(doc["stage2_json"])
                candidate = str((stage.get("extracted_fields") or {}).get("pan") or "").upper().strip()
                if doc["classification"]=="company_pan" and stage.get("available") and is_valid_pan(candidate):
                    prior_pans[doc["submission_id"]] = candidate
            except (TypeError,ValueError,AttributeError):
                continue
    candidates = defaultdict(set)
    for sid, row in rows.items():
        root = roots[sid]
        if sid in excluded or root == own_root or row["status"] in NON_CASE:
            continue
        # Two drafts must not point at each other; the oldest draft is the resume target.
        if row["status"] == "draft" and (row["created_at"], sid) >= (own.get("created_at", ""), submission_id):
            continue
        if row["status"] in {"draft", "processing", "processing_failed"}:
            # A stored form can locate an unfinished application, but never use unverified draft PAN.
            reasons = form_matches.get(sid, set())
        else:
            reasons = set(form_matches.get(sid, set()))
            old = json.loads(row["metadata_json"])
            old_pan = str(old.get("pan") or prior_pans.get(sid,"")).upper().strip()
            if not before_extraction and is_valid_pan(pan) and pan == old_pan:
                reasons.add("matching_pan")
        if reasons:
            candidates[root].update(reasons)
    return [{"case_id": root, "submission_id": latest[root], "status": rows[latest[root]]["status"],
             "reasons": sorted(reasons)} for root, reasons in sorted(candidates.items()) if root in latest]
