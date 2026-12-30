from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, field_validator


class SubmissionMetadata(BaseModel):
    model_config = ConfigDict(extra="allow", str_strip_whitespace=True)

    parent_submission_id: str | None = None
    declaration_source: Literal["manual", "vendor_form"] | None = None
    legal_name: str | None = Field(default=None, max_length=200)
    company_name: str | None = Field(default=None, max_length=200)
    company_legal_name: str | None = Field(default=None, max_length=200)
    legal_name_declared: StrictStr | None = Field(default=None, max_length=200)
    contact_email: StrictStr | None = Field(default=None, max_length=254)
    state_declared: StrictStr | None = Field(default=None, max_length=100)
    declared_msme: StrictBool | None = None
    pan: str | None = Field(default=None, max_length=10)
    company_pan: str | None = Field(default=None, max_length=10)
    gstin: str | list[str] | None = None
    gstins: list[str] | None = None
    gstin_numbers: list[str] | None = None
    cin: str | None = Field(default=None, max_length=21)
    cin_number: str | None = Field(default=None, max_length=21)
    udyam_number: str | None = Field(default=None, max_length=25)
    udyam_no: str | None = Field(default=None, max_length=25)
    ifsc: str | None = Field(default=None, max_length=11)
    ifsc_code: str | None = Field(default=None, max_length=11)
    account_number: str | None = Field(default=None, max_length=34)
    bank_account_number: str | None = Field(default=None, max_length=34)
    bank_account_no: str | None = Field(default=None, max_length=34)
    bank_holder: str | None = Field(default=None, max_length=200)
    bank_account_holder: str | None = Field(default=None, max_length=200)
    account_holder_name: str | None = Field(default=None, max_length=200)
    is_msme: bool | None = None
    is_msme_vendor: bool | None = None
    entity_type: str | None = Field(default=None, max_length=40)

    @field_validator("pan", "cin", "udyam_number", "ifsc")
    @classmethod
    def uppercase_identifiers(cls, value: str | None) -> str | None:
        return value.upper() if value else value

    @field_validator("legal_name_declared", "state_declared")
    @classmethod
    def non_empty_declared_strings(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("Declared vendor fields cannot be blank")
        return value.strip() if value else value

    @field_validator("contact_email")
    @classmethod
    def validate_contact_email(cls, value: str | None) -> str | None:
        if value is not None and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value.strip()):
            raise ValueError("contact_email must be a valid email address")
        return value.strip() if value else value


class ReviewerFeedback(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    reviewer_name: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=2000)
    check_code: str = Field(min_length=1, max_length=200)


class OverrideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    decision: Literal[
        "approved",
        "rejected",
        "needs_review",
        "pending_resubmit",
        "approve",
        "reject",
        "request_changes",
    ]
    reviewer_name: str = Field(min_length=1, max_length=120)
    reason: str = Field(min_length=1, max_length=2000)
    save_alias_to_aop: bool
    alias_legal_name: str | None = Field(default=None, max_length=200)
    alias_bank_holder: str | None = Field(default=None, max_length=200)

    @field_validator("decision", mode="before")
    @classmethod
    def normalize_decision(cls, value: Any) -> Any:
        if isinstance(value, str):
            return {
                "approve": "approved",
                "reject": "rejected",
                "request_changes": "pending_resubmit",
                "pending_resubmit": "pending_resubmit",
            }.get(value.strip().lower(), value.strip().lower())
        return value

    @field_validator("alias_legal_name", "alias_bank_holder")
    @classmethod
    def clean_alias(cls, value: str | None) -> str | None:
        return value.strip() if value else value
