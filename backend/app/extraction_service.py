"""Bounded, targeted re-reading of document evidence, never identifier repair."""
from contextlib import nullcontext
from io import BytesIO
from PIL import Image, ImageOps

from .validators import (
    is_valid_pan, is_valid_gstin, is_valid_cin, is_valid_udyam,
    is_valid_ifsc, is_valid_account_number,
)

FIELD_RULES = {
    "company_pan": {"pan": is_valid_pan},
    "gst_cert": {"gstin": is_valid_gstin},
    "coi": {"cin": is_valid_cin},
    "udyam_cert": {"udyam_number": is_valid_udyam},
    "bank_certificate": {"ifsc": is_valid_ifsc, "account_number": is_valid_account_number},
    "cancelled_cheque": {"ifsc": is_valid_ifsc, "account_number": is_valid_account_number},
}


def invalid_fields(slot, result):
    fields = result.get("extracted_fields") or {}
    return tuple(key for key, validate in FIELD_RULES.get(slot, {}).items()
                 if not isinstance(fields.get(key), str) or not validate(fields[key].strip().upper()))


async def extract_with_retries(extractor, item, *, gst_budget, events=None, **kwargs):
    slot = item["slot"]
    def stage(name, message):
        return events.stage(name, message) if events else nullcontext({})
    async def read(content=None, media_type=None, **extra):
        return await extractor(content if content is not None else item["content"],
                               media_type or item["media_type"], slot, **kwargs, **extra)
    with stage("extraction", f"Classifying and extracting {slot}") as event:
        result = await read()
        event["message"] = f"{slot}: {result.get('source', 'unknown')} {'(cache hit)' if result.get('cached') else ''}; classification {result.get('classification', 'unknown')}"
        if result.get("source") == "unavailable":
            event["status"] = "failed"
            event["message"] = f"{slot}: {result.get('error_code', 'unavailable')} — {result.get('message', 'Extraction unavailable')}"
    # Only Gemini is retried (not mock fixtures, unavailable config, or wrong document types).
    result = dict(result)
    retries = 0
    attempts = []
    budget = max(0, min(int(gst_budget), 2)) if slot == "gst_cert" else 1
    if kwargs.get("mock_mode") or not kwargs.get("api_key"):
        return result
    if result.get("source") != "gemini" or result.get("classification") != slot:
        return result
    missing = invalid_fields(slot, result)
    # An image retry may use a contrast-enhanced copy; original evidence remains immutable.
    retry_content, retry_media = item["content"], item["media_type"]
    enhanced = False
    if missing and budget and retry_media in {"image/jpeg", "image/png"}:
        try:
            with Image.open(BytesIO(retry_content)) as image:
                copy = ImageOps.autocontrast(ImageOps.grayscale(image))
                buffer = BytesIO()
                copy.save(buffer, format="PNG")
                if len(buffer.getvalue()) <= max(len(retry_content), 10 * 1024 * 1024):
                    retry_content, retry_media, enhanced = buffer.getvalue(), "image/png", True
        except (OSError, ValueError):
            pass
    initial_fields = dict(result.get("extracted_fields") or {})
    while missing and retries < budget:
        retries += 1
        with stage("extraction_retry", f"Re-reading {slot}: {', '.join(missing)} (attempt {retries})") as event:
            candidate = await read(retry_content, retry_media, focus=missing, retry_attempt=retries)
            recovered = []
            if candidate.get("available") and candidate.get("classification") == slot:
                fields = dict(result.get("extracted_fields") or {})
                candidate_fields = candidate.get("extracted_fields") or {}
                for key in missing:
                    val = candidate_fields.get(key)
                    if isinstance(val, str) and FIELD_RULES[slot][key](val.strip().upper()):
                        fields[key] = val
                        recovered.append(key)
                result["extracted_fields"] = fields
                # Preserve unrelated uncertainty; a retry cannot clear the initial review flag.
                result["needs_human_review"] = bool(result.get("needs_human_review") or candidate.get("needs_human_review"))
            attempts.append({"attempt": retries, "target_fields": list(missing), "recovered_fields": recovered,
                             "transport_attempts": candidate.get("transport_attempts", []),
                             "cached": bool(candidate.get("cached")), "source": candidate.get("source"), "enhanced_image": enhanced,
                             "readings": {key: (candidate.get("extracted_fields") or {}).get(key) for key in missing}})
            event["message"] = f"{slot}: recovered {', '.join(recovered) or 'no fields'}"
            if candidate.get("source") == "unavailable":
                event["status"] = "failed"
                event["message"] = f"{slot}: {candidate.get('error_code', 'unavailable')} — {candidate.get('message', 'Extraction unavailable')}"
                failure = {k: candidate[k] for k in ("error_code", "http_status", "message", "transport_attempts") if k in candidate}
                attempts[-1].update(failure)
                # Initial usable evidence is retained, but the failed targeted read
                # must be recoverable and must not trigger a vendor correction.
                result["reprocessing_required"] = True
                result["technical_failure"] = failure
                break
        missing = invalid_fields(slot, result)
    result.update(retry_count=retries, retry_attempts=attempts, unresolved_fields=list(missing))
    if attempts:
        result["initial_retry_field_values"] = {key: initial_fields.get(key) for key in FIELD_RULES.get(slot, {})}
    if missing:
        result["needs_human_review"] = True
    return result
