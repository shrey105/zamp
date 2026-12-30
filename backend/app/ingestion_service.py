"""Suggest slots without accepting ambiguous or conflicting uploads automatically."""
import base64
import io
import re
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.errors import PyPdfError

from .security import UnsafeUpload, UploadTooLarge
from .gemini import classify_and_extract
from .validators import ALWAYS_REQUIRED_SLOTS

# Only generated PDFs are sent back to the browser for preview and draft upload.
MAX_ENCODED_SPLIT_BYTES = 48 * 1024 * 1024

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


def _split_pdf(reader, documents, filename, max_bytes):
    for doc in documents:
        start, end = doc["start_page"], doc["end_page"]
        writer = PdfWriter()
        for page in range(start - 1, end):
            writer.add_page(reader.pages[page])
        output = io.BytesIO()
        writer.write(output)
        if output.tell() > max_bytes:
            raise UploadTooLarge("A split document exceeds the upload limit. Upload a smaller PDF.")
        suffix = str(start) if start == end else f"{start}-{end}"
        yield {**doc, "filename": f"{Path(filename).stem[:100]}-p{suffix}.pdf",
               "pdf_base64": base64.b64encode(output.getbuffer()).decode("ascii")}


async def classify_bulk(files, config, msme=False):
    suggestions = []
    used = set()
    split_bytes = 0
    for i, item in enumerate(files):
        filename = item["original_filename"]
        reader = None
        if config.mock_mode or not config.gemini_review_enabled:
            result = {"classification": filename_hint(filename), "source": "filename_hint"}
        else:
            mode = "auto"
            if item["media_type"] == "application/pdf":
                reader = PdfReader(io.BytesIO(item["content"]), strict=True)
                if len(reader.pages) > 1:
                    mode = f"packet:{len(reader.pages)}"
            result = await classify_and_extract(
                item["content"], item["media_type"], mode,
                mock_mode=False, api_key=config.gemini_api_key,
                model_name=config.gemini_model, database_path=config.database_path,
            )
        source = result.get("source", "unavailable")
        diagnostic = {k: result[k] for k in ("error_code", "http_status", "message")
                      if source == "unavailable" and k in result}
        documents = result.get("documents") or [result]
        if len(suggestions) + len(documents) + len(files) - i - 1 > 32:
            raise UnsafeUpload("This batch exceeds 32 documents after splitting. Upload smaller batches.")
        if len(documents) > 1:
            try:
                parts = []
                for part in _split_pdf(reader, documents, filename, config.max_upload_bytes):
                    split_bytes += len(part["pdf_base64"])
                    if split_bytes > MAX_ENCODED_SPLIT_BYTES:
                        raise UploadTooLarge("Split PDFs are too large together. Upload smaller batches.")
                    parts.append(part)
                documents = parts
            except (PyPdfError, KeyError, IndexError) as exc:
                raise UnsafeUpload("Could not separate this PDF. Upload the documents individually.") from exc
        for doc in documents:
            slot = doc.get("classification", "unknown")
            conflict = slot != "gst_cert" and slot in used
            assigned = slot != "unknown" and not conflict and (
                not doc.get("needs_human_review", True) or source == "filename_hint")
            if assigned:
                used.add(slot)
            suggestion = {"index": len(suggestions), "input_index": i, "filename": doc.get("filename", filename),
                          "suggested_slot": slot, "assigned": assigned, "source": source, "needs_confirmation": True,
                          "reason": diagnostic.get("message") or ("Conflicting slot; choose manually" if conflict
                              else "Confirm suggested slot" if assigned else "Uncertain classification; choose manually"),
                          **diagnostic}
            if reader and len(reader.pages) > 1:
                suggestion["page_count"] = len(reader.pages)
                if "start_page" in doc:
                    suggestion.update(start_page=doc["start_page"], end_page=doc["end_page"])
                if len(documents) > 1:
                    suggestion["pdf_base64"] = doc["pdf_base64"]
            suggestions.append(suggestion)
    required = set(ALWAYS_REQUIRED_SLOTS)
    if msme or used & {"udyam_cert", "msmed_declaration"}:
        required.update({"udyam_cert", "msmed_declaration"})
    return {"suggestions": suggestions, "missing_slots": sorted(required - used)}
