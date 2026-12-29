from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, datetime, timezone
from difflib import SequenceMatcher
from typing import Any

from .declarations import extraction_unavailable, resolve_vendor_declarations, usable_evidence


DOC_TYPES = (
    {"id": "coi", "name": "Certificate of Incorporation", "multiple": False, "required": True},
    {"id": "company_pan", "name": "Company PAN", "multiple": False, "required": True},
    {"id": "gst_cert", "name": "GST Registration Certificate", "multiple": True, "required": True},
    {"id": "udyam_cert", "name": "Udyam Certificate", "multiple": False, "required": False, "conditional": "msme_pair"},
    {"id": "msmed_declaration", "name": "MSMED Declaration", "multiple": False, "required": False, "conditional": "msme_pair"},
    {"id": "cbre_vendor_form", "name": "CBRE Vendor Form", "multiple": False, "required": True},
    {"id": "signed_agreement", "name": "Signed Agreement", "multiple": False, "required": True},
    {"id": "cancelled_cheque", "name": "Cancelled Cheque", "multiple": False, "required": True},
    {"id": "bank_certificate", "name": "Bank Certificate", "multiple": False, "required": True},
)
SUPPORTED_DOCUMENT_TYPES = frozenset(document["id"] for document in DOC_TYPES)
ALWAYS_REQUIRED_SLOTS = frozenset(
    {"coi", "company_pan", "gst_cert", "cbre_vendor_form", "signed_agreement", "cancelled_cheque", "bank_certificate"}
)

_PAN_RE = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][A-Z0-9]Z[A-Z0-9]$")
_CIN_RE = re.compile(r"^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$")
_UDYAM_RE = re.compile(r"^UDYAM-[A-Z]{2}-[0-9]{2}-[0-9]{7}$")
_IFSC_RE = re.compile(r"^[A-Z]{4}0[A-Z0-9]{6}$")
_ACCOUNT_RE = re.compile(r"^[0-9]{6,18}$")
_BASE36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

GST_STATE_CODES = {
    "01": "Jammu and Kashmir",
    "02": "Himachal Pradesh",
    "03": "Punjab",
    "04": "Chandigarh",
    "05": "Uttarakhand",
    "06": "Haryana",
    "07": "Delhi",
    "08": "Rajasthan",
    "09": "Uttar Pradesh",
    "10": "Bihar",
    "11": "Sikkim",
    "12": "Arunachal Pradesh",
    "13": "Nagaland",
    "14": "Manipur",
    "15": "Mizoram",
    "16": "Tripura",
    "17": "Meghalaya",
    "18": "Assam",
    "19": "West Bengal",
    "20": "Jharkhand",
    "21": "Odisha",
    "22": "Chhattisgarh",
    "23": "Madhya Pradesh",
    "24": "Gujarat",
    "25": "Daman and Diu",
    "26": "Dadra and Nagar Haveli and Daman and Diu",
    "27": "Maharashtra",
    "28": "Andhra Pradesh (old)",
    "29": "Karnataka",
    "30": "Goa",
    "31": "Lakshadweep",
    "32": "Kerala",
    "33": "Tamil Nadu",
    "34": "Puducherry",
    "35": "Andaman and Nicobar Islands",
    "36": "Telangana",
    "37": "Andhra Pradesh",
    "38": "Ladakh",
    "97": "Other Territory",
}


def normalize_identifier(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def normalize_name(value: Any) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", str(value or "").casefold()))


_NAME_WORDS = {"pvt": "private", "ltd": "limited", "co": "company", "corp": "corporation"}
_LEGAL_FORM_WORDS = frozenset({"private", "limited", "llp"})
# Fourth PAN character: the type of holder. Letters outside this map are not judged here.
_PAN_HOLDER_TYPES = {
    "A": "an association of persons", "B": "a body of individuals", "C": "a company",
    "F": "a firm or LLP", "G": "a government body", "H": "a Hindu undivided family",
    "J": "an artificial juridical person", "L": "a local authority", "P": "an individual", "T": "a trust",
}


def company_name_words(value: Any) -> list[str]:
    """Split a business name into words, treating equivalent legal forms as equal."""
    text = re.sub(r"^\s*m/s\.?\s+", "", str(value or "").casefold())
    text = re.sub(r"\bl\.\s*l\.\s*p\b", "llp", text).replace("&", " and ")
    words = [_NAME_WORDS.get(word, word) for word in normalize_name(text).split()]
    return [
        "private" if word == "p" and words[index + 1:index + 2] == ["limited"] else word
        for index, word in enumerate(words)
    ]


def compare_names(expected: Any, candidate: Any, *, auto_pass: float, review_floor: float) -> str:
    """Return pass, review or fail for two business names.

    Every distinctive word must reach ``auto_pass`` by itself, and the legal form must
    be the same. Whole-name similarity is not enough to pass: a long shared ending such
    as "Traders Private Limited" would hide a different company. It only decides
    whether a mismatch goes to a reviewer or fails.
    """
    left, right = company_name_words(expected), company_name_words(candidate)
    if not left or not right:
        return "fail"
    if "".join(left) == "".join(right):
        return "pass"

    def split(words: list[str]) -> tuple[list[str], list[str]]:
        end = len(words)
        while end and words[end - 1] in _LEGAL_FORM_WORDS:
            end -= 1
        return words[:end], words[end:]

    (left_core, left_form), (right_core, right_form) = split(left), split(right)

    def same_word(a: str, b: str) -> bool:
        if a == b:
            return True
        if any(char.isdigit() for char in a + b):
            return False
        return SequenceMatcher(None, a, b).ratio() >= auto_pass

    if left_core and left_form == right_form and len(left_core) == len(right_core) and all(
        same_word(a, b) for a, b in zip(left_core, right_core)
    ):
        return "pass"
    return "review" if SequenceMatcher(None, " ".join(left), " ".join(right)).ratio() >= review_floor else "fail"


def expected_pan_holder(legal_name: str, cin: str) -> str:
    """PAN holder letter implied by the vendor's legal form, or "" when it is not certain."""
    words = company_name_words(legal_name)
    if words[-1:] == ["llp"]:
        return "F"
    # "Limited" alone is not proof: co-operative societies use it too. A CIN is.
    if words[-2:] == ["private", "limited"] or is_valid_cin(cin):
        return "C"
    return ""


def is_valid_pan(pan: str) -> bool:
    return bool(_PAN_RE.fullmatch(pan.strip().upper()))


def gstin_check_digit(body: str) -> str:
    candidate = body.strip().upper()
    if len(candidate) != 14 or any(char not in _BASE36 for char in candidate):
        raise ValueError("GSTIN body must contain 14 base-36 characters")
    factor, total = 2, 0
    for char in reversed(candidate):
        product = _BASE36.index(char) * factor
        total += product // 36 + product % 36
        factor = 1 if factor == 2 else 2
    return _BASE36[(36 - total % 36) % 36]


def build_gstin(state_code: str, pan: str, entity_code: str = "1") -> str:
    body = f"{state_code}{pan.upper()}{entity_code}Z"
    return body + gstin_check_digit(body)


def is_valid_gstin(gstin: str) -> bool:
    candidate = gstin.strip().upper()
    return bool(_GSTIN_RE.fullmatch(candidate)) and candidate[-1] == gstin_check_digit(candidate[:14])


def is_valid_cin(cin: str) -> bool:
    return bool(_CIN_RE.fullmatch(cin.strip().upper()))


def is_valid_udyam(udyam: str) -> bool:
    return bool(_UDYAM_RE.fullmatch(udyam.strip().upper()))


def is_valid_ifsc(ifsc: str) -> bool:
    return bool(_IFSC_RE.fullmatch(ifsc.strip().upper()))


def is_valid_account_number(account_number: str) -> bool:
    return bool(_ACCOUNT_RE.fullmatch(account_number.strip()))


def identifiers_match(left: str, right: str) -> bool:
    normalized = normalize_identifier(left)
    return bool(normalized) and normalized == normalize_identifier(right)


def duplicate_values(values: Iterable[str]) -> set[str]:
    return {value for value, count in Counter(values).items() if value and count > 1}


def _first_value(metadata: dict[str, Any], *keys: str) -> str:
    for key in keys:
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _metadata_gstins(metadata: dict[str, Any]) -> list[str]:
    values: list[str] = []
    for key in ("gstins", "gstin"):
        value = metadata.get(key)
        if isinstance(value, str) and value.strip():
            values.append(value.strip().upper())
        elif isinstance(value, list):
            values.extend(str(item).strip().upper() for item in value if str(item).strip())
    return list(dict.fromkeys(values))


def _fields(document: dict[str, Any]) -> dict[str, Any]:
    stage2 = document.get("stage2") or {}
    fields = stage2.get("extracted_fields") or {}
    return fields if isinstance(fields, dict) else {}


def _extracted_value(documents: list[dict[str, Any]], slots: set[str], *keys: str) -> str:
    for document in documents:
        if document["slot"] not in slots:
            continue
        value = _first_value(_fields(document), *keys)
        if value:
            return value
    return ""


def _signal(document: dict[str, Any], name: str) -> bool | None:
    stage2 = document.get("stage2") or {}
    signals = stage2.get("signals") or {}
    value = signals.get(name, stage2.get(name))
    return value if isinstance(value, bool) else None


def _parse_iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    try:
        return date.fromisoformat(candidate[:10])
    except ValueError:
        return None


def evaluate_rule_matrix(
    metadata: dict[str, Any],
    documents: list[dict[str, Any]],
    other_submissions: list[dict[str, Any]],
    aop_aliases: dict[str, Any],
    other_document_hashes: Iterable[str] = (),
) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    aop_config = aop_aliases
    aliases = aop_config.get("aliases", aop_config)
    policies = {
        "max_bank_letter_age_days": None,
        "require_msme_pair_when_declared": True,
        "allow_trade_name_on_bank_letter": False,
        "require_counterparty_signature": True,
        "require_company_stamp_on_cbre_form": True,
    }
    policies.update({key: value for key, value in aop_config.items() if key in policies})
    thresholds = {
        "legal_name_auto_pass_threshold": 0.90,
        "legal_name_review_floor": 0.75,
        "bank_name_auto_pass_threshold": 0.90,
        "bank_name_review_floor": 0.75,
        "near_dup_name_threshold": 0.75,
        "gstin_retry_budget": 1,
    }
    thresholds.update({key: value for key, value in aop_config.items() if key in thresholds})
    strict_form = metadata.get("declaration_source") == "vendor_form"
    unavailable_docs = [d for d in documents if extraction_unavailable(d, strict=strict_form)]
    evidence_docs = [d for d in documents if not extraction_unavailable(d, strict=strict_form)
                     and (not strict_form or usable_evidence(d))]
    effective_metadata = resolve_vendor_declarations(metadata, documents)
    if not strict_form:
        if not _first_value(effective_metadata, "legal_name", "company_name", "company_legal_name", "vendor_name"):
            effective_metadata["legal_name"] = _extracted_value(
                evidence_docs, {"coi", "company_pan", "gst_cert", "cbre_vendor_form"}, "legal_name", "company_name"
            )
        if not _first_value(effective_metadata, "pan", "company_pan"):
            effective_metadata["pan"] = _extracted_value(evidence_docs, {"company_pan"}, "pan")
        if not _metadata_gstins(effective_metadata):
            extracted_gstins = [
                _first_value(_fields(document), "gstin", "gstin_number")
                for document in evidence_docs
                if document["slot"] == "gst_cert"
            ]
            effective_metadata["gstins"] = [value.upper() for value in extracted_gstins if value]
        if not _first_value(effective_metadata, "cin", "cin_number"):
            effective_metadata["cin"] = _extracted_value(evidence_docs, {"coi"}, "cin")
        if not _first_value(effective_metadata, "udyam_number", "udyam_no"):
            effective_metadata["udyam_number"] = _extracted_value(evidence_docs, {"udyam_cert"}, "udyam_number")
        if not _first_value(effective_metadata, "ifsc", "ifsc_code"):
            effective_metadata["ifsc"] = _extracted_value(evidence_docs, {"bank_certificate", "cancelled_cheque"}, "ifsc", "ifsc_code")
        if not _first_value(effective_metadata, "account_number", "bank_account_number", "bank_account_no"):
            effective_metadata["account_number"] = _extracted_value(
                evidence_docs, {"bank_certificate", "cancelled_cheque"}, "account_number", "bank_account_number"
            )
        if not _first_value(effective_metadata, "bank_holder", "bank_account_holder", "account_holder_name", "account_holder"):
            effective_metadata["bank_holder"] = _extracted_value(
                evidence_docs, {"bank_certificate", "cancelled_cheque"}, "bank_holder", "account_holder"
            )

    def add(code: str, result: str, severity: str, message: str, **evidence: Any) -> None:
        checks.append(
            {
                "code": code,
                "status": result,
                "severity": severity,
                "message": message,
                "evidence": evidence,
            }
        )

    processing_failures = [d for d in documents if d in unavailable_docs or
                           (d.get("stage2") or {}).get("reprocessing_required") is True]
    if processing_failures:
        add("extraction_unavailable", "review", "warning",
            "Technical extraction failure: dependent validations are not conclusive. Recover processing before requesting a document correction.",
            documents=[{"slot": d["slot"], "document_id": d.get("id"),
                        **{k: v for k, v in ((d.get("stage2") or {}).get("technical_failure") or d.get("stage2") or {}).items()
                           if k in ("error_code", "http_status", "message")}}
                       for d in processing_failures])
    if strict_form and effective_metadata["declaration_provenance"]["status"] == "unavailable" and not any(d["slot"] == "cbre_vendor_form" for d in unavailable_docs):
        add("form_declarations_unavailable", "review", "warning",
            "Vendor-form declarations could not be verified.", slot="cbre_vendor_form")
    if strict_form and effective_metadata["declaration_provenance"]["status"] == "extracted":
        required_declarations = ["legal_name", "pan", "gstins", "cin", "ifsc", "account_number",
                                 "bank_holder", "state_declared", "is_msme"]
        if effective_metadata.get("is_msme") is True:
            required_declarations.append("udyam_number")
        undeclared = [key for key in required_declarations if effective_metadata.get(key) in (None, "", [])]
        if undeclared:
            add("form_declarations_missing", "review", "warning",
                "Required declarations are missing or unreadable in the completed vendor form.",
                missing_fields=undeclared, slot="cbre_vendor_form")
    declaration_evidence = {"slot": "cbre_vendor_form"} if strict_form else {}
    # Absent evidence is not a malformed identifier. Legacy mock runs keep their existing behavior.
    suppress_missing = strict_form or bool(unavailable_docs)

    doc_slots = {document["slot"] for document in documents}
    msme_value = effective_metadata.get("is_msme")
    if msme_value is None:
        status = str(effective_metadata.get("msme_status", "")).casefold()
        msme_value = status in {"msme", "micro", "small", "medium", "true", "yes"}
        if _first_value(effective_metadata, "udyam_number", "udyam_no") or "udyam_cert" in doc_slots:
            msme_value = True

    msme_docs_required = bool(policies["require_msme_pair_when_declared"]) and (
        bool(msme_value) or bool({"udyam_cert", "msmed_declaration"} & doc_slots)
    )
    required_slots = set(ALWAYS_REQUIRED_SLOTS)
    if msme_docs_required:
        required_slots.update({"udyam_cert", "msmed_declaration"})
    missing = sorted(slot for slot in required_slots if slot not in doc_slots)
    add(
        "required_documents",
        "fail" if missing else "pass",
        "error",
        "Required documents are missing" if missing else "All required documents are present",
        missing_slots=missing,
        conditional_msme_rule="both_msme_documents" if msme_docs_required else "optional_pair",
    )

    legal_name = _first_value(effective_metadata, "legal_name", "company_name", "company_legal_name", "vendor_name")
    pan = _first_value(effective_metadata, "pan", "company_pan").upper()
    gstins = _metadata_gstins(effective_metadata)
    state_declared = normalize_name(effective_metadata.get("state_declared", ""))
    cin = _first_value(effective_metadata, "cin", "cin_number").upper()
    udyam = _first_value(effective_metadata, "udyam_number", "udyam_no").upper()
    ifsc = _first_value(effective_metadata, "ifsc", "ifsc_code").upper()
    account = _first_value(effective_metadata, "account_number", "bank_account_number", "bank_account_no")
    bank_holder = _first_value(effective_metadata, "bank_holder", "bank_account_holder", "account_holder_name", "account_holder")

    if legal_name or not suppress_missing:
        add("legal_name_present", "pass" if legal_name else "fail", "error", "Legal name is required")
    if pan or not suppress_missing:
        add("pan_format", "pass" if is_valid_pan(pan) else "fail", "error", "PAN format is valid" if is_valid_pan(pan) else "PAN format is invalid", pan=pan, **declaration_evidence)
    expected_holder_type = expected_pan_holder(legal_name, cin)
    pan_holder_type = pan[3] if is_valid_pan(pan) else ""
    if expected_holder_type and pan_holder_type in _PAN_HOLDER_TYPES:
        holder_matches = pan_holder_type == expected_holder_type
        add(
            "pan_holder_type",
            "pass" if holder_matches else "fail",
            "error",
            "PAN holder type matches the vendor's legal form"
            if holder_matches
            else f"PAN belongs to {_PAN_HOLDER_TYPES[pan_holder_type]}, but the vendor is {_PAN_HOLDER_TYPES[expected_holder_type]}",
            pan_holder_type=pan_holder_type,
            expected_holder_type=expected_holder_type,
        )
    if gstins or not suppress_missing:
        add("gstin_present", "pass" if gstins else "fail", "error", "At least one GSTIN is required")
    for index, gstin in enumerate(gstins):
        valid = is_valid_gstin(gstin)
        add(
            f"gstin_mod36_{index + 1}",
            "pass" if valid else "fail",
            "error",
            "GSTIN checksum is valid" if valid else "GSTIN format or Mod-36 checksum is invalid",
            gstin=gstin, **declaration_evidence,
        )
        state_known = gstin[:2] in GST_STATE_CODES
        add(
            f"gstin_state_{index + 1}",
            "pass" if state_known else "fail",
            "error",
            f"GST state code maps to {GST_STATE_CODES[gstin[:2]]}" if state_known else "GST state code is not recognized",
            state_code=gstin[:2],
        )
        if state_declared and state_known:
            mapped_state = normalize_name(GST_STATE_CODES[gstin[:2]])
            state_aliases = {mapped_state}
            if gstin[:2] == "28":
                state_aliases.add(normalize_name("Andhra Pradesh"))
            add(
                f"gstin_declared_state_{index + 1}",
                "pass" if state_declared in state_aliases else "fail",
                "error",
                "GSTIN state matches the declared state" if state_declared in state_aliases else "GSTIN state does not match the declared state",
                declared_state=effective_metadata.get("state_declared"),
                gstin_state=GST_STATE_CODES[gstin[:2]],
            )
        if pan or not suppress_missing:
            linked = valid and gstin[2:12] == pan
            add(
                f"gstin_pan_link_{index + 1}",
                "pass" if linked else "fail",
                "error",
                "GSTIN PAN matches the company PAN" if linked else "GSTIN PAN does not exactly match the company PAN",
                pan=pan,
                gstin_pan=gstin[2:12],
            )
    gstin_retry_count = 0
    for document in documents:
        stage2 = document.get("stage2") or {}
        retry_count = stage2.get("retry_count", 0) if isinstance(stage2, dict) else 0
        if document.get("slot") == "gst_cert" and isinstance(retry_count, (int, float)) and not isinstance(retry_count, bool):
            gstin_retry_count += int(retry_count)
    retry_budget = int(thresholds["gstin_retry_budget"])
    add(
        "gstin_retry_budget",
        "fail" if gstin_retry_count > retry_budget else "pass",
        "error" if gstin_retry_count > retry_budget else "info",
        "GSTIN extraction retries exceed the configured budget"
        if gstin_retry_count > retry_budget
        else "GSTIN extraction retries are within the configured budget",
        retry_count=gstin_retry_count,
        retry_budget=retry_budget,
    )

    entity_type = str(effective_metadata.get("entity_type", "company")).casefold()
    if cin:
        add("cin_format", "pass" if is_valid_cin(cin) else "fail", "error", "CIN format is valid" if is_valid_cin(cin) else "CIN format is invalid", cin=cin, **declaration_evidence)
    elif not suppress_missing and entity_type in {"company", "private limited", "public limited", "limited"}:
        add("cin_present", "review", "warning", "CIN was not supplied in metadata")
    if msme_docs_required:
        extracted_udyam = udyam
        if not extracted_udyam and not strict_form:
            for document in evidence_docs:
                extracted_udyam = str(_fields(document).get("udyam_number", "")).strip().upper()
                if extracted_udyam:
                    break
        valid_udyam = bool(extracted_udyam and is_valid_udyam(extracted_udyam))
        if extracted_udyam or not suppress_missing:
            add(
                "udyam_format",
                "pass" if valid_udyam else ("review" if not extracted_udyam else "fail"),
                "error",
                "Udyam number is valid" if valid_udyam else "Udyam number is missing or invalid", **declaration_evidence,
            )

    if ifsc or not suppress_missing:
        add("ifsc_format", "pass" if is_valid_ifsc(ifsc) else "fail", "error", "IFSC format is valid" if is_valid_ifsc(ifsc) else "IFSC format is invalid", ifsc=ifsc, **declaration_evidence)
    if account or not suppress_missing:
        add(
            "account_number_format",
            "pass" if is_valid_account_number(account) else "fail",
            "error",
            "Bank account number format is valid" if is_valid_account_number(account) else "Bank account number must contain 6-18 digits", **declaration_evidence,
        )

    normalized_pan = normalize_identifier(pan)
    normalized_account = normalize_identifier(account)
    duplicate_pan = False
    duplicate_account = False
    for other in other_submissions:
        other_metadata = other.get("metadata") or {}
        if normalized_pan and normalized_pan == normalize_identifier(other_metadata.get("pan", "")):
            duplicate_pan = True
        other_account = _first_value(other_metadata, "account_number", "bank_account_number")
        if normalized_account and normalized_account == normalize_identifier(other_account):
            duplicate_account = True
    if normalized_pan or not suppress_missing:
        add(
            "cross_vendor_pan",
            "fail" if duplicate_pan else "pass",
            "error",
            "PAN is already associated with another submission" if duplicate_pan else "No cross-vendor PAN duplicate found",
        )
    if normalized_account or not suppress_missing:
        add(
            "cross_vendor_account",
            "fail" if duplicate_account else "pass",
            "error",
            "Bank account is already associated with another submission" if duplicate_account else "No cross-vendor account duplicate found",
        )
    local_hashes = [str(document.get("sha256", "")) for document in documents if document.get("sha256")]
    duplicate_files = duplicate_values(local_hashes) | (set(local_hashes) & set(other_document_hashes))
    add(
        "duplicate_document_content",
        "fail" if duplicate_files else "pass",
        "error",
        "Document content is duplicated across files or submissions" if duplicate_files else "No duplicate document content found",
        duplicate_hashes=sorted(duplicate_files),
    )

    def name_key(value: Any) -> str:
        return " ".join(company_name_words(value))

    legal_aliases = {
        name_key(value)
        for value in (aliases.get("legal_names") or [])
        if isinstance(value, str) and name_key(value)
    }
    bank_aliases = {
        name_key(value)
        for value in (aliases.get("bank_holders") or [])
        if isinstance(value, str) and name_key(value)
    }
    identity_outcomes: list[str] = []
    bank_identity_outcomes: list[str] = []
    for document in evidence_docs:
        if strict_form and document["slot"] == "cbre_vendor_form":
            continue
        fields = _fields(document)
        candidate_name = _first_value(fields, "legal_name", "company_name", "vendor_name")
        if candidate_name and legal_name:
            identity_outcomes.append(
                "pass"
                if name_key(candidate_name) in legal_aliases
                else compare_names(
                    legal_name,
                    candidate_name,
                    auto_pass=float(thresholds["legal_name_auto_pass_threshold"]),
                    review_floor=float(thresholds["legal_name_review_floor"]),
                )
            )
        candidate_holder = _first_value(fields, "bank_holder", "bank_account_holder", "account_holder")
        trade_name_matches = (
            document.get("slot") == "bank_certificate"
            and policies["allow_trade_name_on_bank_letter"]
            and bool(candidate_name)
            and name_key(candidate_name) == name_key(legal_name)
        )
        if (
            not candidate_holder
            and document.get("slot") == "bank_certificate"
            and policies["allow_trade_name_on_bank_letter"]
        ):
            candidate_holder = candidate_name
        if candidate_holder and bank_holder:
            candidate_holder_key = name_key(candidate_holder)
            if (
                candidate_holder_key in bank_aliases
                or trade_name_matches
                or (
                    document.get("slot") == "bank_certificate"
                    and policies["allow_trade_name_on_bank_letter"]
                    and candidate_holder_key == name_key(legal_name)
                )
            ):
                bank_identity_outcomes.append("pass")
            else:
                bank_identity_outcomes.append(
                    compare_names(
                        bank_holder,
                        candidate_holder,
                        auto_pass=float(thresholds["bank_name_auto_pass_threshold"]),
                        review_floor=float(thresholds["bank_name_review_floor"]),
                    )
                )
    identity_status = "fail" if "fail" in identity_outcomes else "review" if "review" in identity_outcomes or not identity_outcomes else "pass"
    bank_identity_status = "fail" if "fail" in bank_identity_outcomes else "review" if "review" in bank_identity_outcomes or not bank_identity_outcomes else "pass"
    if identity_outcomes or not suppress_missing:
        add("identity_name_match", identity_status, "error" if identity_status == "fail" else "warning", "Document names match the legal name or approved AOP alias" if identity_status == "pass" else "Legal-name identity needs reviewer attention")
    if bank_identity_outcomes or not suppress_missing:
        add("bank_holder_match", bank_identity_status, "error" if bank_identity_status == "fail" else "warning", "Bank holder matches the declared holder or approved AOP alias" if bank_identity_status == "pass" else "Bank-holder identity needs reviewer attention")

    # The documents can agree with each other and still pay someone else, so the declared
    # holder is also compared with the vendor. Proprietors and trade names can differ
    # legitimately, so a mismatch goes to a reviewer instead of failing.
    if legal_name and bank_holder:
        holder_is_vendor = name_key(bank_holder) in bank_aliases or compare_names(
            legal_name,
            bank_holder,
            auto_pass=float(thresholds["bank_name_auto_pass_threshold"]),
            review_floor=float(thresholds["bank_name_review_floor"]),
        ) == "pass"
        add(
            "bank_holder_is_vendor",
            "pass" if holder_is_vendor else "review",
            "info" if holder_is_vendor else "warning",
            "Bank account is held in the vendor's name"
            if holder_is_vendor
            else "Bank account is not held in the vendor's name; confirm who will be paid",
        )

    normalized_legal = normalize_name(legal_name)
    similar_vendor_names = []
    for other in other_submissions:
        other_metadata = other.get("metadata") or {}
        other_name = _first_value(other_metadata, "legal_name", "company_name", "company_legal_name")
        normalized_other = normalize_name(other_name)
        if normalized_legal and normalized_other and normalized_legal != normalized_other:
            similarity = SequenceMatcher(None, normalized_legal, normalized_other).ratio()
            if similarity >= float(thresholds["near_dup_name_threshold"]):
                similar_vendor_names.append(other_name)
    if normalized_legal or not suppress_missing:
        add(
            "near_duplicate_vendor_name",
            "review" if similar_vendor_names else "pass",
            "warning" if similar_vendor_names else "info",
            "A similar vendor legal name exists and should be reviewed"
            if similar_vendor_names
            else "No near-duplicate vendor legal names found",
            similar_names=similar_vendor_names,
            threshold=thresholds["near_dup_name_threshold"],
        )

    max_bank_letter_age = policies["max_bank_letter_age_days"]
    if max_bank_letter_age is not None:
        for document in evidence_docs:
            if document.get("slot") != "bank_certificate":
                continue
            fields = _fields(document)
            issued = _parse_iso_date(fields.get("issue_date") or fields.get("bank_letter_date"))
            age_days = (datetime.now(timezone.utc).date() - issued).days if issued else None
            add(
                f"bank_letter_age_{document.get('id', 'document')}",
                "fail" if age_days is not None and age_days > int(max_bank_letter_age) else "review" if age_days is None else "pass",
                "error" if age_days is not None and age_days > int(max_bank_letter_age) else "warning",
                "Bank letter is older than the configured maximum age"
                if age_days is not None and age_days > int(max_bank_letter_age)
                else "Bank-letter date could not be verified"
                if age_days is None
                else "Bank letter is within the configured age limit",
                age_days=age_days,
                max_age_days=max_bank_letter_age,
            )

    for document in documents:
        slot = document["slot"]
        if extraction_unavailable(document, strict=strict_form):
            continue
        classification = document.get("classification")
        if classification == "unknown" or not classification:
            add(f"classification_{document['id']}", "review", "warning", "Document classification is unavailable")
        elif classification != slot:
            add(f"classification_{document['id']}", "fail", "error", "Document classification does not match its upload slot", expected=slot, classified=classification)
        if strict_form and not usable_evidence(document):
            continue
        fields = _fields(document)
        if strict_form:
            expected_fields = {
                "coi": ("legal_name", "cin"),
                "company_pan": ("legal_name", "pan"),
                "gst_cert": ("legal_name", "gstin"),
                "udyam_cert": ("legal_name", "udyam_number"),
                "bank_certificate": ("bank_holder", "account_number", "ifsc"),
                "cancelled_cheque": ("bank_holder", "account_number", "ifsc"),
            }.get(slot, ())
            missing_evidence = [key for key in expected_fields if not _first_value(fields, key)
                                and not (key == "bank_holder" and slot == "bank_certificate"
                                         and policies["allow_trade_name_on_bank_letter"] and _first_value(fields, "legal_name"))]
            if missing_evidence:
                add(f"evidence_fields_missing_{document['id']}", "review", "warning",
                    "Supporting document has missing or unreadable verification fields.",
                    slot=slot, missing_fields=missing_evidence)
            # A present independent identifier must itself satisfy the existing format rules.
            format_rules = {"pan": is_valid_pan, "gstin": is_valid_gstin, "cin": is_valid_cin,
                            "udyam_number": is_valid_udyam, "ifsc": is_valid_ifsc,
                            "account_number": is_valid_account_number}
            for key in expected_fields:
                value = _first_value(fields, key)
                if value and key in format_rules and not format_rules[key](value):
                    add(f"evidence_{key}_format_{document['id']}", "fail", "error",
                        "Supporting document contains an invalid identifier.", slot=slot, field=key)
        # Only compare read values against actual declarations. In form-driven
        # mode a successful independent match is also recorded for auditability.
        def compare(code: str, left: str, right: str, message: str, *, exact: bool = False) -> None:
            if not left or (not right and suppress_missing):
                return
            matched = left == right if exact else identifiers_match(left, right)
            if not matched or strict_form:
                add(f"{code}_{document['id']}", "pass" if matched else "fail",
                    "info" if matched else "error",
                    "Supporting identifier matches the declared value" if matched else message, slot=slot)
        if slot == "company_pan":
            compare("document_pan_match", _first_value(fields, "pan"), pan,
                    "PAN on the document does not match submission metadata")
        if slot == "coi":
            compare("document_cin_match", _first_value(fields, "cin"), cin,
                    "CIN on the document does not match submission metadata")
        if slot == "udyam_cert":
            compare("document_udyam_match", _first_value(fields, "udyam_number"), udyam,
                    "Udyam number on the document does not match submission metadata")
        if slot == "gst_cert" and (gstins or not suppress_missing) and fields.get("gstin"):
            matched = str(fields["gstin"]).strip().upper() in gstins
            if not matched or strict_form:
                add(f"document_gstin_match_{document['id']}", "pass" if matched else "fail",
                    "info" if matched else "error", "GSTIN matches a declared GSTIN" if matched
                    else "GSTIN on the document is not an exact submitted GSTIN", slot=slot)
        if slot in {"bank_certificate", "cancelled_cheque"}:
            compare("document_account_match", _first_value(fields, "account_number", "bank_account_number"),
                    account, "Bank account on the document does not match submission metadata")
            compare("document_ifsc_match", _first_value(fields, "ifsc", "ifsc_code").upper(),
                    ifsc, "IFSC on the document does not match submission metadata", exact=True)

    if strict_form and gstins:
        evidence_gstins = {_first_value(_fields(d), "gstin").upper()
                           for d in evidence_docs if d["slot"] == "gst_cert"}
        unverified = set(gstins) - evidence_gstins
        if unverified and not any(d["slot"] == "gst_cert" for d in unavailable_docs):
            add("declared_gstin_evidence_missing", "review", "warning",
                "Not every declared GSTIN has a readable matching registration certificate.",
                unverified_count=len(unverified), slot="gst_cert")

    for slot, expected_signals in {
        "signed_agreement": ("signature_present", "stamp_present"),
        "cbre_vendor_form": ("signature_present", "stamp_present"),
        "bank_certificate": ("signature_present", "stamp_present"),
    }.items():
        if slot == "signed_agreement" and not policies["require_counterparty_signature"]:
            expected_signals = tuple(signal for signal in expected_signals if signal != "signature_present")
        if slot == "cbre_vendor_form" and not policies["require_company_stamp_on_cbre_form"]:
            expected_signals = tuple(signal for signal in expected_signals if signal != "stamp_present")
        matching = [document for document in evidence_docs if document["slot"] == slot]
        if not matching:
            continue
        for signal_name in expected_signals:
            values = [_signal(document, signal_name) for document in matching]
            code = f"{slot}_{signal_name}"
            if any(value is True for value in values):
                result, severity = "pass", "info"
            elif any(value is False for value in values):
                result, severity = "fail", "error"
            else:
                result, severity = "review", "warning"
            add(code, result, severity, f"{signal_name.replace('_', ' ').title()} evidence for {slot}")

    cheque = next((doc for doc in evidence_docs if doc["slot"] == "cancelled_cheque"), None)
    if cheque:
        cancelled = _signal(cheque, "cancelled_mark_present")
        add(
            "cancelled_cheque_mark",
            "pass" if cancelled is True else "fail" if cancelled is False else "review",
            "error" if cancelled is False else "warning",
            "Cancelled-cheque mark is present" if cancelled is True else "Cancelled-cheque mark could not be confirmed",
        )
    return checks


def route_decision(checks: list[dict[str, Any]], *, reviewer_hint: bool = False) -> str:
    if any(
        check["status"] == "fail" and check["severity"] == "error" and check["code"] != "required_documents"
        for check in checks
    ):
        return "rejected"
    if any(check["code"] == "required_documents" and check["status"] == "fail" for check in checks):
        return "incomplete"
    if reviewer_hint or any(check["status"] == "review" for check in checks):
        return "needs_review"
    return "approved"
