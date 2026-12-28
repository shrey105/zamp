from backend.app.fixtures import demo_fixtures
from backend.app.validators import (
    GST_STATE_CODES,
    build_gstin,
    evaluate_rule_matrix,
    is_valid_cin,
    is_valid_gstin,
    is_valid_ifsc,
    is_valid_pan,
    is_valid_udyam,
    route_decision,
)


def test_pan_gstin_mod36_state_mapping_cin_udyam_and_ifsc() -> None:
    pan = "ABCDE1234F"
    gstin = build_gstin("27", pan)
    assert is_valid_pan(pan)
    assert is_valid_gstin(gstin)
    assert is_valid_gstin("27AAPFU0939F1ZV")
    assert not is_valid_gstin(gstin[:-1] + ("0" if gstin[-1] != "0" else "1"))
    assert GST_STATE_CODES["27"] == "Maharashtra"
    assert not is_valid_gstin("00" + gstin[2:])
    assert is_valid_cin("U12345MH2020PTC123456")
    assert not is_valid_cin("BAD")
    assert is_valid_udyam("UDYAM-MH-01-1234567")
    assert not is_valid_udyam("UDYAM-XX-00-1")
    assert is_valid_ifsc("HDFC0001234")
    assert not is_valid_ifsc("HDFC1234567")


def test_pan_gst_linkage_duplicates_aliases_and_signature_matrix() -> None:
    fixture = demo_fixtures()[0]
    metadata = fixture["metadata"]
    document_id = 0
    documents = []
    for slot, items in fixture["documents"].items():
        for item in items:
            document_id += 1
            documents.append(
                {
                    "id": str(document_id),
                    "slot": slot,
                    "classification": slot,
                    "stage2": {**item, "source": "mock_fixture"},
                }
            )
    checks = evaluate_rule_matrix(metadata, documents, [], {"legal_names": [], "bank_holders": []})
    assert route_decision(checks) == "approved"

    document_only_metadata = {
        key: value for key, value in metadata.items() if key not in {"pan", "gstins", "cin", "account_number", "ifsc", "bank_holder"}
    }
    extracted_checks = evaluate_rule_matrix(
        document_only_metadata,
        documents,
        [],
        {"legal_names": [], "bank_holders": []},
    )
    assert next(check for check in extracted_checks if check["code"] == "pan_format")["status"] == "pass"
    assert next(check for check in extracted_checks if check["code"] == "gstin_pan_link_1")["status"] == "pass"
    assert next(check for check in extracted_checks if check["code"] == "cin_format")["status"] == "pass"

    bad_gstin = build_gstin("29", "FGHIJ5678K")
    bad_metadata = {**metadata, "gstins": [bad_gstin]}
    bad_checks = evaluate_rule_matrix(bad_metadata, documents, [], {"legal_names": [], "bank_holders": []})
    assert any(check["code"] == "gstin_pan_link_1" and check["status"] == "fail" for check in bad_checks)
    assert route_decision(bad_checks) == "rejected"

    duplicate_checks = evaluate_rule_matrix(
        metadata,
        documents,
        [{"metadata": metadata}],
        {"legal_names": [], "bank_holders": []},
    )
    assert any(check["code"] == "cross_vendor_pan" and check["status"] == "fail" for check in duplicate_checks)

    aliases = {"legal_names": ["Aster Facilities Ltd"], "bank_holders": ["Aster Facilities Ltd"]}
    alias_docs = [
        {
            **document,
            "stage2": {
                **document["stage2"],
                "extracted_fields": {
                    **document["stage2"].get("extracted_fields", {}),
                    **({"legal_name": "Aster Facilities Ltd"} if document["slot"] != "bank_certificate" else {}),
                    **({"bank_holder": "Aster Facilities Ltd"} if document["slot"] == "bank_certificate" else {}),
                },
            },
        }
        for document in documents
    ]
    alias_checks = evaluate_rule_matrix(metadata, alias_docs, [], aliases)
    assert next(check for check in alias_checks if check["code"] == "identity_name_match")["status"] == "pass"
    assert next(check for check in alias_checks if check["code"] == "bank_holder_match")["status"] == "pass"


def test_msme_conditional_rule_and_execution_signals_route_for_review() -> None:
    fixture = demo_fixtures()[0]
    documents = []
    for slot, items in fixture["documents"].items():
        for index, item in enumerate(items):
            documents.append(
                {
                    "id": f"{slot}-{index}",
                    "slot": slot,
                    "classification": slot,
                    "stage2": item,
                }
            )
    metadata = {**fixture["metadata"], "is_msme": True}
    checks = evaluate_rule_matrix(metadata, documents, [], {"legal_names": [], "bank_holders": []})
    required_check = next(check for check in checks if check["code"] == "required_documents")
    assert "udyam_cert" in required_check["evidence"]["missing_slots"]
    assert route_decision(checks) == "incomplete"

    review_checks = evaluate_rule_matrix(
        fixture["metadata"],
        documents,
        [],
        {"legal_names": [], "bank_holders": []},
    )
    assert route_decision(review_checks, reviewer_hint=True) == "needs_review"


def test_msme_documents_are_optional_as_a_pair_and_required_together_when_triggered() -> None:
    fixture = demo_fixtures()[0]
    documents = [
        {
            "id": f"{slot}-{index}",
            "slot": slot,
            "classification": slot,
            "stage2": item,
        }
        for slot, items in fixture["documents"].items()
        if slot not in {"udyam_cert", "msmed_declaration"}
        for index, item in enumerate(items)
    ]
    aliases = {"legal_names": [], "bank_holders": []}

    optional_checks = evaluate_rule_matrix(
        {**fixture["metadata"], "is_msme": False},
        documents,
        [],
        aliases,
    )
    required = next(check for check in optional_checks if check["code"] == "required_documents")
    assert required["status"] == "pass"
    assert required["evidence"]["missing_slots"] == []

    one_doc = documents + [
        {
            "id": "msmed",
            "slot": "msmed_declaration",
            "classification": "msmed_declaration",
            "stage2": {},
        }
    ]
    paired_checks = evaluate_rule_matrix(
        {**fixture["metadata"], "is_msme": False},
        one_doc,
        [],
        aliases,
    )
    paired_required = next(check for check in paired_checks if check["code"] == "required_documents")
    assert paired_required["status"] == "fail"
    assert paired_required["evidence"]["missing_slots"] == ["udyam_cert"]

    declared_msme_checks = evaluate_rule_matrix(
        {**fixture["metadata"], "is_msme": True},
        documents,
        [],
        aliases,
    )
    declared_required = next(check for check in declared_msme_checks if check["code"] == "required_documents")
    assert declared_required["evidence"]["missing_slots"] == ["msmed_declaration", "udyam_cert"]


def test_declared_state_is_compared_to_gstin_state_mapping() -> None:
    fixture = demo_fixtures()[0]
    documents = [
        {
            "id": f"{slot}-{index}",
            "slot": slot,
            "classification": slot,
            "stage2": item,
        }
        for slot, items in fixture["documents"].items()
        for index, item in enumerate(items)
    ]
    checks = evaluate_rule_matrix(
        {**fixture["metadata"], "state_declared": "Maharashtra"},
        documents,
        [],
        {"legal_names": [], "bank_holders": []},
    )
    assert next(check for check in checks if check["code"] == "gstin_declared_state_1")["status"] == "pass"
    mismatch = evaluate_rule_matrix(
        {**fixture["metadata"], "state_declared": "Karnataka"},
        documents,
        [],
        {"legal_names": [], "bank_holders": []},
    )
    assert next(check for check in mismatch if check["code"] == "gstin_declared_state_1")["status"] == "fail"


def test_aop_policy_snapshot_controls_document_and_threshold_checks() -> None:
    fixture = demo_fixtures()[0]
    documents = [
        {
            "id": f"{slot}-{index}",
            "slot": slot,
            "classification": slot,
            "stage2": {**item},
        }
        for slot, items in fixture["documents"].items()
        for index, item in enumerate(items)
    ]
    bank = next(document for document in documents if document["slot"] == "bank_certificate")
    bank["stage2"]["extracted_fields"]["issue_date"] = "2020-01-01"
    bank["stage2"]["extracted_fields"]["legal_name"] = fixture["metadata"]["legal_name"]
    bank["stage2"]["extracted_fields"]["bank_holder"] = "Different Trade Account"
    gst = next(document for document in documents if document["slot"] == "gst_cert")
    gst["stage2"]["retry_count"] = 2

    base_config = {
        "aliases": {"legal_names": [], "bank_holders": []},
        "max_bank_letter_age_days": 90,
        "require_msme_pair_when_declared": False,
        "allow_trade_name_on_bank_letter": False,
        "require_counterparty_signature": False,
        "require_company_stamp_on_cbre_form": False,
        "gstin_retry_budget": 1,
        "near_dup_name_threshold": 0.75,
    }
    checks = evaluate_rule_matrix(
        {**fixture["metadata"], "is_msme": True},
        documents,
        [{"metadata": {"legal_name": "Aster Facilities Private Limitef"}}],
        base_config,
    )
    check_by_code = {check["code"]: check for check in checks}
    assert check_by_code["required_documents"]["status"] == "pass"
    assert check_by_code["bank_letter_age_bank_certificate-0"]["status"] == "fail"
    assert "signed_agreement_signature_present" not in check_by_code
    assert "cbre_vendor_form_stamp_present" not in check_by_code
    assert check_by_code["gstin_retry_budget"]["status"] == "fail"
    assert check_by_code["near_duplicate_vendor_name"]["status"] == "review"
    assert check_by_code["bank_holder_match"]["status"] == "fail"

    trade_name_checks = evaluate_rule_matrix(
        fixture["metadata"],
        documents,
        [],
        {**base_config, "allow_trade_name_on_bank_letter": True, "gstin_retry_budget": 2},
    )
    trade_by_code = {check["code"]: check for check in trade_name_checks}
    assert trade_by_code["bank_holder_match"]["status"] == "pass"
    assert trade_by_code["gstin_retry_budget"]["status"] == "pass"
