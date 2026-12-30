"""
VEL Group Finance — Group Loan Renewal Schemas
==============================================
Strict Pydantic models for eligibility, preview, atomic confirmation,
eligible customer search, and group round history.
"""
from datetime import date, datetime
from decimal import Decimal
import re
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator


FundingSourceType = Literal[
    "Initial Investment",
    "Additional Investment",
    "Recycled Collections",
]
RecycledSubType = Literal["Fully Recycled", "Recycled + Owner Investment"]


class RenewalParticipantInput(BaseModel):
    """
    One selected participant for a group renewal round.
    - Same-group returning member (Completed or early-closed Closed): provide `member_id` (and optional `customer_id`).
    - Cross-group returning customer: provide `customer_id` (no existing same-group member_id).
    - Brand-new customer: omit both IDs and supply `member_name`, `phone_number`, `address`.
    """

    member_id: Optional[UUID] = None
    customer_id: Optional[UUID] = None
    member_name: Optional[str] = Field(None, min_length=1, max_length=255)
    phone_number: Optional[str] = Field(None, min_length=10, max_length=20)
    address: Optional[str] = Field(None, min_length=1)
    photo_url: Optional[str] = None
    nominee: Optional[str] = Field(None, max_length=255)
    id_proof: Optional[str] = None
    remarks: Optional[str] = None

    @field_validator("member_name", "address")
    @classmethod
    def strip_optional_text(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Field cannot be empty or whitespace only.")
        return trimmed

    @field_validator("phone_number")
    @classmethod
    def validate_phone(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        trimmed = v.strip()
        if not re.match(r"^\d{10}$", trimmed):
            raise ValueError("Phone number must contain exactly 10 digits.")
        return trimmed

    @model_validator(mode="after")
    def validate_identity(self):
        if self.member_id is None and self.customer_id is None:
            if not self.member_name or not self.phone_number or not self.address:
                raise ValueError(
                    "New customer requires member_name, 10-digit phone_number, and address."
                )
        return self


class RenewalPreviewRequest(BaseModel):
    scheme_id: UUID
    start_date: date
    disbursement_date: Optional[date] = None
    weekly_installment: Optional[Decimal] = Field(default=None, gt=0)
    funding_source: FundingSourceType = "Recycled Collections"
    recycled_sub_type: RecycledSubType = "Fully Recycled"
    owner_investment_amount: Decimal = Field(default=Decimal("0.00"), ge=0)
    remarks: Optional[str] = None
    participants: list[RenewalParticipantInput] = Field(default_factory=list)


class RenewalConfirmRequest(RenewalPreviewRequest):
    idempotency_key: Optional[str] = Field(default=None, min_length=8, max_length=128)


class PreviousRoundMemberSummary(BaseModel):
    member_id: UUID
    customer_id: Optional[UUID] = None
    customer_code: Optional[str] = None
    member_code: Optional[str] = None
    member_name: str
    phone_number: str
    address: str
    nominee: Optional[str] = None
    id_proof: Optional[str] = None
    previous_status: str
    previous_round_status: Optional[str] = None
    is_eligible: bool = True
    ineligibility_reason: Optional[str] = None
    total_cycles_completed: int = 0
    previous_paid_amount: Decimal = Decimal("0.00")


class EligibleCustomerItem(BaseModel):
    customer_id: UUID
    customer_code: Optional[str] = None
    member_id: UUID
    member_code: Optional[str] = None
    member_name: str
    phone_number: str
    address: str
    last_group_id: UUID
    last_group_code: Optional[str] = None
    last_group_name: str
    last_status: str
    total_cycles: int = 1
    is_eligible: bool = True
    ineligibility_reason: Optional[str] = None


class RenewalPreviewResponse(BaseModel):
    group_id: UUID
    group_code: Optional[str] = None
    group_name: str
    group_status: str
    current_round_number: int = 1
    next_round_number: int = 2
    is_group_eligible: bool
    group_ineligibility_reasons: list[str] = Field(default_factory=list)

    # Preselected / validated participants
    previous_members: list[PreviousRoundMemberSummary] = Field(default_factory=list)
    selected_count: int = 0
    returning_count: int = 0
    cross_group_count: int = 0
    new_count: int = 0

    # Scheme & contractual preview
    scheme_id: Optional[UUID] = None
    scheme_name: Optional[str] = None
    loan_amount_per_member: Decimal = Decimal("0.00")
    note_cost_per_member: Decimal = Decimal("0.00")
    net_cash_per_member: Decimal = Decimal("0.00")
    scheme_weekly_installment: Decimal = Decimal("0.00")
    weekly_installment: Decimal = Decimal("0.00")
    total_weeks: int = 0
    scheduled_total_weeks: int = 0
    final_installment_amount: Decimal = Decimal("0.00")
    contractual_repayment_per_member: Decimal = Decimal("0.00")

    # Round totals
    total_principal: Decimal = Decimal("0.00")
    total_note_cost: Decimal = Decimal("0.00")
    total_net_cash_disbursed: Decimal = Decimal("0.00")
    total_contractual_repayment: Decimal = Decimal("0.00")
    total_agreed_profit: Decimal = Decimal("0.00")

    # Funding & strict cash safety
    funding_source: str = "Recycled Collections"
    recycled_sub_type: str = "Fully Recycled"
    owner_investment_amount: Decimal = Decimal("0.00")
    effective_new_investment: Decimal = Decimal("0.00")
    available_cash_before: Decimal = Decimal("0.00")
    effective_available_cash: Decimal = Decimal("0.00")
    cash_shortfall: Decimal = Decimal("0.00")
    projected_remaining_cash: Decimal = Decimal("0.00")
    is_cash_sufficient: bool = True
    is_opening_cash_active: bool = False
    opening_cash_date: Optional[str] = None
    max_prior_settlement_date: Optional[str] = None
    renewal_feature_enabled: bool = True

    # Blocking errors & warnings
    can_confirm: bool = False
    blocking_errors: list[str] = Field(default_factory=list)


class GroupRoundHistoryMember(BaseModel):
    member_id: UUID
    customer_id: Optional[UUID] = None
    customer_code: Optional[str] = None
    member_code: Optional[str] = None
    member_name: str
    membership_role: str
    member_status_in_round: str
    previous_member_status: Optional[str] = None
    joined_week: int = 1
    joined_date: Optional[date] = None
    loan_cycle_id: Optional[UUID] = None
    cycle_number: Optional[int] = None
    loan_amount: Decimal = Decimal("0.00")
    note_cost: Decimal = Decimal("0.00")
    cash_given: Decimal = Decimal("0.00")
    total_paid: Decimal = Decimal("0.00")
    outstanding: Decimal = Decimal("0.00")


class GroupRoundInvestment(BaseModel):
    id: UUID
    investment_code: Optional[str] = None
    investment_type: str
    amount: Decimal
    investment_date: date
    description: Optional[str] = None


class GroupRoundHistoryItem(BaseModel):
    round_id: UUID
    round_code: Optional[str] = None
    round_number: int
    status: str
    scheme_id: UUID
    scheme_code: Optional[str] = None
    scheme_name: str
    loan_amount: Decimal
    scheme_weekly_installment: Decimal
    weekly_installment: Decimal
    total_weeks: int
    note_cost: Decimal
    start_date: Optional[date] = None
    end_date: Optional[date] = None
    disbursement_date: Optional[date] = None
    funding_source: str
    recycled_sub_type: str
    owner_investment_amount: Decimal = Decimal("0.00")
    renewed_from_round_id: Optional[UUID] = None
    remarks: Optional[str] = None
    member_count: int = 0
    total_principal: Decimal = Decimal("0.00")
    total_note_cost: Decimal = Decimal("0.00")
    total_net_cash_disbursed: Decimal = Decimal("0.00")
    total_contractual_repayment: Decimal = Decimal("0.00")
    total_collected: Decimal = Decimal("0.00")
    total_outstanding: Decimal = Decimal("0.00")
    investments: list[GroupRoundInvestment] = Field(default_factory=list)
    members: list[GroupRoundHistoryMember] = Field(default_factory=list)
    created_at: Optional[datetime] = None


class RenewalConfirmResponse(BaseModel):
    group_id: UUID
    group_code: Optional[str] = None
    group_name: str
    group_status: str
    round_id: UUID
    round_number: int
    scheme_id: UUID
    scheme_name: str
    weekly_installment: Decimal
    start_date: date
    disbursement_date: date
    funding_source: str
    recycled_sub_type: str
    owner_investment_amount: Decimal = Decimal("0.00")
    investment_id: Optional[UUID] = None
    investment_code: Optional[str] = None
    participant_count: int
    total_principal: Decimal
    total_note_cost: Decimal
    total_net_cash_disbursed: Decimal
    total_contractual_repayment: Decimal
    available_cash_before: Decimal
    available_cash_after: Decimal
    participants: list[dict] = Field(default_factory=list)
    idempotent_replay: bool = False
