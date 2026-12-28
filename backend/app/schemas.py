from __future__ import annotations

from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator


class StrictSchema(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AddVerifiedAlias(StrictSchema):
    op: Literal["add_verified_alias"]
    legal_name: StrictStr | None = Field(default=None, min_length=1, max_length=200)
    bank_holder_alias: StrictStr = Field(default="", max_length=200)
    scope_note: StrictStr | None = Field(default=None, max_length=500)
    source_submission_id: StrictStr | None = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def require_alias(self) -> AddVerifiedAlias:
        if not self.legal_name and not self.bank_holder_alias:
            raise ValueError("At least one legal-name or bank-holder alias is required")
        return self


class UpdateThreshold(StrictSchema):
    op: Literal["update_threshold"]
    key: Literal[
        "legal_name_auto_pass_threshold",
        "legal_name_review_floor",
        "bank_name_auto_pass_threshold",
        "bank_name_review_floor",
        "near_dup_name_threshold",
        "gstin_retry_budget",
    ]
    value: StrictFloat | StrictInt

    @model_validator(mode="after")
    def validate_value_range(self) -> UpdateThreshold:
        if self.key == "gstin_retry_budget":
            if type(self.value) is not int or not 0 <= self.value <= 2:
                raise ValueError("gstin_retry_budget must be an integer between 0 and 2")
            return self
        if type(self.value) not in (int, float):
            raise ValueError(f"{self.key} must be numeric")
        value = float(self.value)
        minimum = 0.30 if self.key in {"legal_name_review_floor", "bank_name_review_floor"} else 0.50
        maximum = 0.99 if self.key in {"legal_name_review_floor", "bank_name_review_floor"} else 1.00
        if not minimum <= value <= maximum:
            raise ValueError(f"{self.key} must be between {minimum:.2f} and {maximum:.2f}")
        return self


class UpdatePolicyRule(StrictSchema):
    op: Literal["update_policy_rule"]
    key: Literal[
        "max_bank_letter_age_days",
        "require_msme_pair_when_declared",
        "allow_trade_name_on_bank_letter",
        "require_counterparty_signature",
        "require_company_stamp_on_cbre_form",
    ]
    value: StrictInt | StrictBool | None

    @model_validator(mode="after")
    def validate_policy_value(self) -> UpdatePolicyRule:
        if self.key == "max_bank_letter_age_days":
            if self.value is not None and (type(self.value) is not int or not 1 <= self.value <= 730):
                raise ValueError("max_bank_letter_age_days must be null or an integer between 1 and 730")
        elif type(self.value) is not bool:
            raise ValueError(f"{self.key} must be a boolean")
        return self


AopPatch = Annotated[
    Union[AddVerifiedAlias, UpdateThreshold, UpdatePolicyRule],
    Field(discriminator="op"),
]


class ProposeAopRequest(StrictSchema):
    override_note: StrictStr = Field(min_length=1, max_length=2000)
    reviewer_name: StrictStr = Field(min_length=1, max_length=120)
    source_submission_id: StrictStr | None = Field(default=None, max_length=100)


class MergeAopProposalRequest(StrictSchema):
    reviewer_name: StrictStr = Field(min_length=1, max_length=120)
    acknowledge_regressions: StrictBool = False


class DiscardAopProposalRequest(StrictSchema):
    reviewer_name: StrictStr = Field(min_length=1, max_length=120)
    reason: StrictStr | None = Field(default=None, max_length=1000)


class ResubmitLinkRequest(StrictSchema):
    reviewer_name: StrictStr = Field(min_length=1, max_length=120)
    expires_in_days: StrictInt = Field(default=7, ge=1)
