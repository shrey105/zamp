"""Suggest slots without accepting ambiguous or conflicting uploads automatically."""
import re
from .gemini import classify_and_extract
from .validators import DOC_TYPES, ALWAYS_REQUIRED_SLOTS

HINTS = {
    "gst_cert": ("gst", "gstin"), "company_pan": ("pan",), "coi": ("coi", "incorporation"),
    "udyam_cert": ("udyam",), "msmed_declaration": ("msmed", "msme declaration"),
    "cbre_vendor_form": ("cbre", "vendor form"), "signed_agreement": ("agreement", "contract"),
    "cancelled_cheque": ("cheque", "check"), "bank_certificate": ("bank certificate", "bank letter"),
}


def filename_hint(filename):
    text = re.sub(r"[^a-z0-9]+", " ", filename.lower())
    matches = [slot for slot, hints in HINTS.items()
               if any(re.search(r"\b" + re.escape(hint) + r"\b", text) for hint in hints)]
    return matches[0] if len(matches) == 1 else "unknown"


async def classify_bulk(files, config, msme=False):
    suggestions = []
    used = set()
    for i, item in enumerate(files):
        diagnostic = {}
        if config.mock_mode or not config.gemini_review_enabled:
            slot = filename_hint(item["original_filename"])
            source = "filename_hint"
            review = True
        else:
            result = await classify_and_extract(
                item["content"], item["media_type"], "auto",
                mock_mode=False, api_key=config.gemini_api_key,
                model_name=config.gemini_model, database_path=config.database_path,
            )
            slot = result.get("classification", "unknown")
            source = result.get("source", "unavailable")
            review = bool(result.get("needs_human_review", True))
            if source == "unavailable":
                diagnostic = {k: result[k] for k in ("error_code", "http_status", "message") if k in result}
        conflict = slot != "gst_cert" and slot in used
        assigned = slot != "unknown" and not conflict and (not review or source == "filename_hint")
        if assigned:
            used.add(slot)
        suggestions.append({"index": i, "filename": item["original_filename"], "suggested_slot": slot,
                            "assigned": assigned, "source": source, "needs_confirmation": True,
                            "reason": diagnostic.get("message") or ("Conflicting slot; choose manually" if conflict else "Confirm suggested slot" if assigned else "Uncertain classification; choose manually"), **diagnostic})
    required = set(ALWAYS_REQUIRED_SLOTS)
    if msme or used & {"udyam_cert", "msmed_declaration"}:
        required.update({"udyam_cert", "msmed_declaration"})
    return {"suggestions": suggestions, "missing_slots": sorted(required - used)}
