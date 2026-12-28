"""Resolve independent vendor declarations without filling them from supporting evidence."""
from typing import Any

DECLARATION_KEYS = {
    "legal_name": ("legal_name_declared", "legal_name", "company_name", "company_legal_name", "vendor_name"),
    "pan": ("pan", "company_pan"),
    "gstins": ("gstins", "gstin", "gstin_numbers"),
    "cin": ("cin", "cin_number"),
    "udyam_number": ("udyam_number", "udyam_no"),
    "ifsc": ("ifsc", "ifsc_code"),
    "account_number": ("account_number", "bank_account_number", "bank_account_no"),
    "bank_holder": ("bank_holder", "bank_account_holder", "account_holder_name", "account_holder"),
    "state_declared": ("state_declared",),
    "is_msme": ("is_msme", "declared_msme", "is_msme_vendor", "msme_status"),
    "entity_type": ("entity_type",),
}


def extraction_unavailable(document: dict, *, strict: bool = False) -> bool:
    stage = document.get("stage2") or {}
    return stage.get("source") == "unavailable" or (strict and stage.get("source") == "mock")


def usable_evidence(document: dict) -> bool:
    stage = document.get("stage2") or {}
    return (not extraction_unavailable(document, strict=True)
            and stage.get("available") is not False
            and document.get("classification", stage.get("classification")) == document.get("slot"))


def resolve_vendor_declarations(metadata: dict[str, Any], documents: list[dict]) -> dict[str, Any]:
    if metadata.get("declaration_source") != "vendor_form":
        return dict(metadata)
    result = dict(metadata)
    for aliases in DECLARATION_KEYS.values():
        for key in aliases:
            result.pop(key, None)
    form = next((d for d in documents if d.get("slot") == "cbre_vendor_form"), None)
    provenance = {"source": "vendor_form", "document_id": form.get("id") if form else None,
                  "status": "missing" if not form else "unavailable", "fields": []}
    if form and usable_evidence(form):
        fields = (form.get("stage2") or {}).get("extracted_fields") or {}
        for key in DECLARATION_KEYS:
            value = fields.get(key)
            if key == "gstins":
                values = value if isinstance(value, list) else []
                if isinstance(fields.get("gstin"), str):
                    values = [*values, fields["gstin"]]
                value = list(dict.fromkeys(v.strip().upper() for v in values if isinstance(v, str) and v.strip()))
            elif key == "is_msme":
                if not isinstance(value, bool):
                    continue
            elif isinstance(value, str):
                value = value.strip()
            else:
                continue
            if value or value is False:
                result[key] = value
                provenance["fields"].append(key)
        provenance["status"] = "extracted"
    result["declaration_provenance"] = provenance
    return result
