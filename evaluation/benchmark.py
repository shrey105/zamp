"""Version-controlled synthetic benchmark and independently specified expectations.

No IDs here are looked up in registries or used as real credentials. They are
format/checksum test values only. Expectations are authored before executing
the application; do not change an expectation to make a failing test pass.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, dataclass, field
from typing import Any

DATASET_VERSION = "vendor-onboarding-v1"
META = {"declaration_source": "vendor_form", "contact_email": "benchmark@example.invalid"}

HEADINGS = {
    "coi": "Certificate of Incorporation",
    "company_pan": "Company PAN Card",
    "gst_cert": "GST Registration Certificate",
    "cbre_vendor_form": "Vendor Onboarding Form (CBRE-style test fixture)",
    "signed_agreement": "Vendor Services Agreement",
    "cancelled_cheque": "Cancelled Cheque",
    "bank_certificate": "Bank Account Confirmation Letter",
    "udyam_cert": "Udyam Registration Certificate",
    "msmed_declaration": "MSMED Declaration",
}

@dataclass
class Document:
    key: str
    slot: str
    classification: str
    filename: str
    fields: dict[str, Any]
    signals: dict[str, bool | None] = field(default_factory=dict)
    style: str = "pdf"
    extra_lines: list[str] = field(default_factory=list)

@dataclass
class Expected:
    status: str
    checks: dict[str, str]
    requested_slots: list[str] = field(default_factory=list)
    causes: dict[str, str] = field(default_factory=dict)
    critical_checks: list[str] = field(default_factory=list)

@dataclass
class Revision:
    mode: str
    documents: list[Document]
    expected: Expected
    replaced_slots: list[str] = field(default_factory=list)
    repeat_application: bool = False

@dataclass
class Case:
    id: str
    group: str
    description: str
    documents: list[Document]
    expected: Expected
    revisions: list[Revision] = field(default_factory=list)
    notes: str = ""

    def to_dict(self):
        return asdict(self)


def gst_number(state: str, pan: str, entity: str = "1") -> str:
    """Independent fixture checksum calculation, not a call to app validators."""
    alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    body = state + pan + entity + "Z"
    total = 0
    for index, char in enumerate(reversed(body)):
        product = alphabet.index(char) * (2 if index % 2 == 0 else 1)
        total += sum(divmod(product, 36))
    return body + alphabet[(-total) % 36]


def _document(slot, fields, signals=None, key=None, filename=None, **kwargs):
    key = key or slot
    return Document(key, slot, slot, filename or f"{key}.pdf", dict(fields), signals or {}, **kwargs)


def package(n: int, *, msme=False, multi_gst=False) -> list[Document]:
    names = ["Alder", "Birch", "Cedar", "Dahlia", "Elm", "Fir", "Grove", "Hazel", "Iris", "Juniper",
             "Kapok", "Linden", "Maple", "Nettle", "Olive", "Pine", "Quince", "Rowan", "Spruce", "Teak"]
    legal_name = f"Benchmark {names[n-1]} Technical Services Private Limited"
    pan = f"ZZZCZ{1000+n:04d}Z"
    state, state_code = ("Maharashtra", "27") if n % 2 else ("Karnataka", "29")
    state_abbr = "MH" if state_code == "27" else "KA"
    gst = gst_number(state_code, pan)
    gstins = [gst, gst_number(state_code, pan, "2")] if multi_gst else [gst]
    cin = f"U74999{state_abbr}2024PTC{800000+n:06d}"
    bank = {"bank_holder": legal_name, "account_number": f"0000008{n:05d}", "ifsc": f"TEST0{n:06d}"}
    form = {"legal_name": legal_name, "pan": pan, "gstins": gstins, "cin": cin, **bank,
            "state_declared": state, "is_msme": msme, "entity_type": "company"}
    signs = {"signature_present": True, "stamp_present": True}
    docs = [
        _document("coi", {"legal_name": legal_name, "cin": cin}),
        _document("company_pan", {"legal_name": legal_name, "pan": pan}),
        _document("gst_cert", {"legal_name": legal_name, "gstin": gst}),
        _document("cbre_vendor_form", form, signs.copy()),
        _document("signed_agreement", {"legal_name": legal_name}, signs.copy()),
        _document("cancelled_cheque", bank, {"cancelled_mark_present": True}),
        _document("bank_certificate", {**bank, "legal_name": legal_name, "issue_date": "2026-12-15"}, signs.copy()),
    ]
    if multi_gst:
        docs.append(_document("gst_cert", {"legal_name": legal_name, "gstin": gstins[1]}, key="gst_cert_2"))
    if msme:
        udyam = f"UDYAM-{state_abbr}-01-{9000000+n:07d}"
        form["udyam_number"] = udyam
        next(d for d in docs if d.slot == "cbre_vendor_form").fields["udyam_number"] = udyam
        docs.extend([_document("udyam_cert", {"legal_name": legal_name, "udyam_number": udyam}),
                     _document("msmed_declaration", {"legal_name": legal_name, "udyam_number": udyam})])
    return docs


# Explicit expected checks for a readable, complete, internally consistent package
# under the default AOP. Dynamic document IDs are mapped to stable document keys.
BASE = {
    "required_documents": "pass", "legal_name_present": "pass", "pan_format": "pass",
    "gstin_present": "pass", "gstin_mod36_1": "pass", "gstin_state_1": "pass",
    "gstin_declared_state_1": "pass", "gstin_pan_link_1": "pass", "gstin_retry_budget": "pass",
    "cin_format": "pass", "ifsc_format": "pass", "account_number_format": "pass",
    "cross_vendor_pan": "pass", "cross_vendor_account": "pass", "duplicate_document_content": "pass",
    "identity_name_match": "pass", "bank_holder_match": "pass", "near_duplicate_vendor_name": "pass",
    "document_pan_match@company_pan": "pass", "document_cin_match@coi": "pass",
    "document_gstin_match@gst_cert": "pass",
    "document_account_match@bank_certificate": "pass", "document_ifsc_match@bank_certificate": "pass",
    "document_account_match@cancelled_cheque": "pass", "document_ifsc_match@cancelled_cheque": "pass",
    "signed_agreement_signature_present": "pass", "signed_agreement_stamp_present": "pass",
    "cbre_vendor_form_signature_present": "pass", "cbre_vendor_form_stamp_present": "pass",
    "bank_certificate_signature_present": "pass", "bank_certificate_stamp_present": "pass",
    "cancelled_cheque_mark": "pass",
}
MSME = {"udyam_format": "pass", "document_udyam_match@udyam_cert": "pass"}
MULTI_GST = {"gstin_mod36_2": "pass", "gstin_state_2": "pass", "gstin_declared_state_2": "pass",
             "gstin_pan_link_2": "pass", "document_gstin_match@gst_cert_2": "pass"}


def expect(status="approved", *, changes=None, absent=(), extra=None, slots=(), causes=None, critical=()):
    checks = {**BASE, **(extra or {}), **(changes or {})}
    for key in absent:
        del checks[key]
    return Expected(status, checks, sorted(slots), causes or {}, list(critical))


def doc(docs, key):
    return next(d for d in docs if d.key == key)


def cases() -> list[Case]:
    result = []
    def add(n, group, description, docs, expected=None, revisions=None, notes=""):
        result.append(Case(f"TC_{n:03}", group, description, docs, expected or expect(), revisions or [], notes))

    add(1, "valid", "Complete non-MSME vendor", package(1))
    add(2, "valid", "Complete MSME vendor with both conditional documents", package(2, msme=True), expect(extra=MSME))
    add(3, "valid", "Two GST registrations in the same declared state", package(3, multi_gst=True), expect(extra=MULTI_GST))

    d = [x for x in package(4) if x.slot != "bank_certificate"]
    add(4, "missing", "Bank confirmation letter missing", d, expect("incomplete", changes={"required_documents": "fail"},
        absent=("document_account_match@bank_certificate", "document_ifsc_match@bank_certificate",
                "bank_certificate_signature_present", "bank_certificate_stamp_present"),
        slots=("bank_certificate",), causes={"required_documents": "missing_document"}))
    d = [x for x in package(5, msme=True) if x.slot != "msmed_declaration"]
    add(5, "missing", "Declared MSME but declaration missing", d, expect("incomplete", extra=MSME,
        changes={"required_documents": "fail"}, slots=("msmed_declaration",), causes={"required_documents": "missing_document"}))

    d = package(6)
    doc(d, "company_pan").fields["pan"] = "ZZZCZ9999Z"
    add(6, "statutory", "Different but format-valid PAN on supporting card", d, expect("rejected",
        changes={"document_pan_match@company_pan": "fail"}, slots=("company_pan",),
        causes={"document_pan_match@company_pan": "identity_discrepancy"}, critical=("document_pan_match@company_pan",)))
    d = package(7)
    gst = doc(d, "gst_cert").fields["gstin"]
    invalid = gst[:-1] + ("0" if gst[-1] != "0" else "1")
    doc(d, "gst_cert").fields["gstin"] = invalid
    doc(d, "cbre_vendor_form").fields["gstins"] = [invalid]
    add(7, "statutory", "Invalid GSTIN checksum in form and certificate", d, expect("rejected",
        changes={"gstin_mod36_1": "fail", "gstin_pan_link_1": "fail", "evidence_gstin_format@gst_cert": "fail"},
        slots=("cbre_vendor_form", "gst_cert"), causes={"gstin_mod36_1": "format_error", "evidence_gstin_format@gst_cert": "format_error"},
        critical=("gstin_mod36_1", "evidence_gstin_format@gst_cert")))
    d = package(8)
    doc(d, "coi").fields["cin"] = "BAD-CIN"
    add(8, "statutory", "Malformed CIN on incorporation certificate", d, expect("rejected",
        changes={"evidence_cin_format@coi": "fail", "document_cin_match@coi": "fail"}, slots=("coi",),
        causes={"evidence_cin_format@coi": "format_error"}, critical=("evidence_cin_format@coi", "document_cin_match@coi")))

    d = package(9)
    doc(d, "bank_certificate").fields["account_number"] = "000000899999"
    add(9, "banking", "Different account number on bank letter", d, expect("rejected",
        changes={"document_account_match@bank_certificate": "fail"}, slots=("bank_certificate",),
        causes={"document_account_match@bank_certificate": "identity_discrepancy"}, critical=("document_account_match@bank_certificate",)))
    d = package(10)
    doc(d, "cancelled_cheque").fields["ifsc"] = "TEST0999999"
    add(10, "banking", "Different IFSC on cancelled cheque", d, expect("rejected",
        changes={"document_ifsc_match@cancelled_cheque": "fail"}, slots=("cancelled_cheque",),
        causes={"document_ifsc_match@cancelled_cheque": "identity_discrepancy"}, critical=("document_ifsc_match@cancelled_cheque",)))

    d = package(11)
    doc(d, "company_pan").fields["legal_name"] = doc(d, "company_pan").fields["legal_name"].upper() + "."
    add(11, "identity", "Case and punctuation only: same legal identity", d)
    d = package(12)
    original = doc(d, "company_pan").fields["legal_name"]
    for item in d:
        for key in ("legal_name", "bank_holder"):
            if item.fields.get(key) == original:
                item.fields[key] = "Benchmark Linden Private Limited"
    doc(d, "company_pan").fields["legal_name"] = "Benchmark Linden Pvt. Ltd."
    add(12, "identity", "Private Limited vs Pvt. Ltd. (legitimate abbreviation)", d,
        notes="Desired behavior is approval for known equivalent suffixes. A review or rejection is a measurable false positive, not a reason to weaken the ground truth.")
    d = package(13)
    doc(d, "company_pan").fields["legal_name"] = "Unrelated Example Trading Company"
    add(13, "identity", "Unrelated legal name on supporting PAN card", d, expect("rejected",
        changes={"identity_name_match": "fail"}, slots=("company_pan",),
        causes={"identity_name_match": "identity_discrepancy"}, critical=("identity_name_match",)),
        notes="The reviewer should be directed to the conflicting PAN document, not just given a generic identity error.")

    d = package(14)
    doc(d, "signed_agreement").signals["signature_present"] = False
    add(14, "signatures", "Agreement has no signature", d, expect("rejected",
        changes={"signed_agreement_signature_present": "fail"}, slots=("signed_agreement",),
        causes={"signed_agreement_signature_present": "missing_signature_or_stamp"}))
    d = package(15)
    doc(d, "bank_certificate").signals["stamp_present"] = False
    add(15, "signatures", "Bank letter has no stamp", d, expect("rejected",
        changes={"bank_certificate_stamp_present": "fail"}, slots=("bank_certificate",),
        causes={"bank_certificate_stamp_present": "missing_signature_or_stamp"}))

    d = package(16)
    scanned = doc(d, "company_pan")
    scanned.style, scanned.filename = "rotated_scan", "company_pan.png"
    add(16, "quality", "Readable rotated, low-contrast PAN scan", d,
        notes="Offline uses labelled readings. Only a live run measures the actual ability to read the rotated image.")
    d = package(17)
    unreadable = doc(d, "company_pan")
    unreadable.fields["pan"] = None
    unreadable.style, unreadable.filename = "redacted_scan", "company_pan.png"
    add(17, "quality", "Obscured PAN: do not invent the identifier", d, expect("needs_review",
        changes={"evidence_fields_missing@company_pan": "review"}, absent=("document_pan_match@company_pan",),
        slots=("company_pan",), causes={"evidence_fields_missing@company_pan": "unreadable_evidence"}))

    d = package(18)
    wrong = doc(d, "company_pan")
    wrong.classification, wrong.fields = "coi", deepcopy(doc(d, "coi").fields)
    wrong.extra_lines = ["Alternate copy of the fictional incorporation record."]
    add(18, "classification", "Incorporation certificate placed in the PAN slot", d, expect("rejected",
        changes={"classification@company_pan": "fail"}, absent=("document_pan_match@company_pan",),
        slots=("company_pan",), causes={"classification@company_pan": "unreadable_evidence"}))

    d = package(19)
    correct = deepcopy(doc(d, "bank_certificate"))
    correct.filename = "bank_certificate_corrected.pdf"
    doc(d, "bank_certificate").fields["account_number"] = "000000899998"
    add(19, "revision", "Correct a bank account mismatch within the original case", d, expect("rejected",
        changes={"document_account_match@bank_certificate": "fail"}, slots=("bank_certificate",),
        causes={"document_account_match@bank_certificate": "identity_discrepancy"}, critical=("document_account_match@bank_certificate",)),
        revisions=[Revision("replace", [correct], expect(), ["bank_certificate"]), Revision("rerun", [], expect())])
    d = package(20)
    correct = deepcopy(doc(d, "signed_agreement"))
    correct.filename = "signed_agreement_corrected.pdf"
    doc(d, "signed_agreement").signals["signature_present"] = False
    add(20, "revision", "Correct an unsigned agreement and prevent repeat vendor registration", d, expect("rejected",
        changes={"signed_agreement_signature_present": "fail"}, slots=("signed_agreement",),
        causes={"signed_agreement_signature_present": "missing_signature_or_stamp"}),
        revisions=[Revision("replace", [correct], expect(), ["signed_agreement"], repeat_application=True)])
    return result
