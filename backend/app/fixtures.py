from __future__ import annotations

from typing import Any

from .validators import build_gstin


def demo_fixtures() -> list[dict[str, Any]]:
    first_pan = "ABCDE1234F"
    second_pan = "FGHIJ5678K"
    return [
        {
            "key": "demo-clean",
            "metadata": {
                "legal_name": "Aster Facilities Private Limited",
                "pan": first_pan,
                "gstins": [build_gstin("27", first_pan)],
                "cin": "U12345MH2020PTC123456",
                "ifsc": "HDFC0001234",
                "account_number": "123456789012",
                "bank_holder": "Aster Facilities Private Limited",
                "is_msme": False,
                "entity_type": "company",
            },
            "documents": _complete_documents(
                "Aster Facilities Private Limited",
                first_pan,
                build_gstin("27", first_pan),
                "123456789012",
                "U12345MH2020PTC123456",
            ),
            "needs_human_review": False,
        },
        {
            "key": "demo-review",
            "metadata": {
                "legal_name": "Blue Oak Services Limited",
                "pan": second_pan,
                "gstins": [build_gstin("29", second_pan, "2")],
                "cin": "U54321KA2021PLC654321",
                "ifsc": "ICIC0000456",
                "account_number": "987654321098",
                "bank_holder": "Blue Oak Services Limited",
                "is_msme": True,
                "udyam_number": "UDYAM-KA-03-1234567",
                "entity_type": "company",
            },
            "documents": _complete_documents(
                "Blue Oak Service Limited",
                second_pan,
                build_gstin("29", second_pan, "2"),
                "987654321098",
                "U54321KA2021PLC654321",
                is_msme=True,
                udyam_number="UDYAM-KA-03-1234567",
                needs_human_review=True,
            ),
            "needs_human_review": True,
        },
        {
            "key": "demo-duplicate",
            "metadata": {
                "legal_name": "Cedar Works Private Limited",
                "pan": first_pan,
                "gstins": [build_gstin("27", first_pan)],
                "cin": "U67890MH2019PTC987654",
                "ifsc": "HDFC0001234",
                "account_number": "123456789012",
                "bank_holder": "Cedar Works Private Limited",
                "is_msme": False,
                "entity_type": "company",
            },
            "documents": _complete_documents(
                "Cedar Works Private Limited",
                first_pan,
                build_gstin("27", first_pan),
                "123456789012",
                "U67890MH2019PTC987654",
            ),
            "needs_human_review": False,
        },
    ]


def _complete_documents(
    legal_name: str,
    pan: str,
    gstin: str,
    account_number: str,
    cin: str,
    *,
    is_msme: bool = False,
    udyam_number: str = "",
    needs_human_review: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    common_fields = {"legal_name": legal_name}
    result: dict[str, list[dict[str, Any]]] = {
        "coi": [{"extracted_fields": {**common_fields, "cin": cin}, "signals": {}}],
        "company_pan": [{"extracted_fields": {**common_fields, "pan": pan}, "signals": {}}],
        "gst_cert": [{"extracted_fields": {**common_fields, "gstin": gstin}, "signals": {}}],
        "cbre_vendor_form": [
            {"extracted_fields": common_fields, "signals": {"signature_present": True, "stamp_present": True}}
        ],
        "signed_agreement": [
            {
                "extracted_fields": common_fields,
                "signals": {"signature_present": True, "stamp_present": True},
                "needs_human_review": needs_human_review,
            }
        ],
        "cancelled_cheque": [
            {
                "extracted_fields": {**common_fields, "account_number": account_number},
                "signals": {"cancelled_mark_present": True},
            }
        ],
        "bank_certificate": [
            {
                "extracted_fields": {**common_fields, "account_number": account_number, "bank_holder": legal_name},
                "signals": {"signature_present": True, "stamp_present": True},
            }
        ],
    }
    if is_msme:
        result["udyam_cert"] = [
            {
                "extracted_fields": {**common_fields, "udyam_number": udyam_number},
                "signals": {},
            }
        ]
        result["msmed_declaration"] = [
            {"extracted_fields": common_fields, "signals": {"signature_present": True}}
        ]
    return result
