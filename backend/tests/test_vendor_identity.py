"""Look-alike company names, third-party bank accounts and PAN holder types."""
import pytest

from backend.app.automation_service import HARD_PREFIXES
from backend.app.validators import build_gstin, compare_names, evaluate_rule_matrix, route_decision

NAME = "Sharma Traders Private Limited"
LIMITS = {"auto_pass": 0.90, "review_floor": 0.75}


def evaluate(*, name=NAME, holder=None, pan="ZZZCZ1234Z", cin="U12345MH2020PTC123456", names=None, config=None):
    """A complete, consistent vendor-form package except for the supplied values."""
    holder = holder or name
    bank = {"bank_holder": holder, "account_number": "001234567890", "ifsc": "ABCD0123456"}
    gstin = build_gstin("27", pan)
    form = {"legal_name": name, "pan": pan, "gstins": [gstin], "cin": cin, **bank,
            "is_msme": False, "state_declared": "Maharashtra", "entity_type": "company"}
    fields = {
        "coi": {"legal_name": name, "cin": cin}, "company_pan": {"legal_name": name, "pan": pan},
        "gst_cert": {"legal_name": name, "gstin": gstin}, "cbre_vendor_form": form,
        "signed_agreement": {"legal_name": name}, "cancelled_cheque": bank, "bank_certificate": bank,
    }
    for slot, value in (names or {}).items():
        fields[slot] = {**fields[slot], "legal_name": value}
    signals = {"signature_present": True, "stamp_present": True, "cancelled_mark_present": True}
    documents = [{"id": slot, "slot": slot, "sha256": slot, "classification": slot,
                  "stage2": {"classification": slot, "source": "gemini", "available": True,
                             "extracted_fields": value, "signals": signals}} for slot, value in fields.items()]
    checks = evaluate_rule_matrix({"declaration_source": "vendor_form"}, documents, [], config or {})
    return route_decision(checks), {check["code"]: check for check in checks}


@pytest.mark.parametrize("other", [
    "Sharma Traders Pvt. Ltd.", "SHARMA TRADERS PRIVATE LIMITED.", "Sharma Traders (P) Ltd",
    "M/s Sharma Traders Pvt Ltd", "Sharma  Traders Private Limited",
])
def test_equivalent_names_pass(other):
    assert compare_names(NAME, other, **LIMITS) == "pass"
    assert evaluate(names={"company_pan": other})[0] == "approved"


@pytest.mark.parametrize(("left", "right"), [
    ("A & B Logistics LLP", "A and B Logistics L.L.P."),
    ("Logi Tech Private Limited", "LogiTech Pvt Ltd"),
    ("Blue Oak Services Limited", "Blue Oak Service Limited"),
])
def test_small_reading_differences_pass(left, right):
    assert compare_names(left, right, **LIMITS) == "pass"


@pytest.mark.parametrize(("left", "right"), [
    (NAME, "Verma Traders Private Limited"),
    ("Apex Logistics Private Limited", "Apex Plastics Private Limited"),
    ("Shree Ganesh Enterprises Private Limited", "Shree Mahesh Enterprises Private Limited"),
    ("Sai Tech Solutions Private Limited", "Sri Tech Solutions Private Limited"),
    ("Unit 1000000001 Holdings Private Limited", "Unit 1000000002 Holdings Private Limited"),
    ("Sharma Traders Private Limited", "Sharma Traders Limited"),
    ("Sharma Traders Private Limited", "Sharma Traders LLP"),
])
def test_lookalike_companies_never_pass(left, right):
    assert compare_names(left, right, **LIMITS) != "pass"
    assert compare_names(right, left, **LIMITS) != "pass"


def test_unrelated_or_unreadable_names_fail():
    assert compare_names(NAME, "Unrelated Example Company", **LIMITS) == "fail"
    assert compare_names(NAME, "---", **LIMITS) == "fail"


def test_lookalike_agreement_goes_to_a_reviewer():
    status, checks = evaluate(names={"signed_agreement": "Verma Traders Private Limited"})
    assert status == "needs_review"
    assert checks["identity_name_match"]["status"] == "review"


def test_account_held_by_someone_else_needs_review_even_when_documents_agree():
    status, checks = evaluate(holder="Ramesh Kumar")
    assert status == "needs_review"
    assert checks["bank_holder_match"]["status"] == "pass"
    assert checks["bank_holder_is_vendor"]["status"] == "review"
    assert "Ramesh" not in str(checks["bank_holder_is_vendor"])
    approved_alias = {"aliases": {"legal_names": [], "bank_holders": ["Ramesh Kumar"]}}
    assert evaluate(holder="Ramesh Kumar", config=approved_alias)[0] == "approved"


@pytest.mark.parametrize(("name", "pan", "cin", "expected"), [
    (NAME, "ZZZPZ1234Z", "U12345MH2020PTC123456", "fail"),
    (NAME, "ZZZFZ1234Z", "", "fail"),
    ("Sharma Industries Limited", "ZZZPZ1234Z", "L12345MH2020PLC123456", "fail"),
    ("Sharma Traders LLP", "ZZZCZ1234Z", "", "fail"),
    ("Sharma Traders LLP", "ZZZFZ1234Z", "", "pass"),
    (NAME, "ZZZCZ1234Z", "U12345MH2020PTC123456", "pass"),
    ("Sharma Traders", "ZZZPZ1234Z", "", None),
    ("Pune Workers Co-operative Society Limited", "ZZZAZ1234Z", "", None),
])
def test_pan_holder_type_follows_legal_form(name, pan, cin, expected):
    status, checks = evaluate(name=name, pan=pan, cin=cin)
    assert checks.get("pan_holder_type", {}).get("status") == expected
    if expected == "fail":
        assert status == "rejected"


def test_new_checks_are_routed_to_a_reviewer_not_the_vendor():
    assert "bank_holder_is_vendor".startswith(HARD_PREFIXES)
    assert "pan_holder_type".startswith(HARD_PREFIXES)
