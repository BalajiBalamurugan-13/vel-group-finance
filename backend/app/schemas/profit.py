"""
VEL Finance — Profit & Loan Risk Schemas
========================================
Schemas for Contractual Profit, Weekly Financial Information, and Loan Risk.
Per 13_Accounting_Profit_Loan_Risk_Model_Specification.md.
"""
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, List, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class ProfitSummary(BaseModel):
    """
    Contractual profit and overall financial model metrics.
    Separate from cash-in/cash-out.
    """
    total_owner_investment: Decimal = Decimal("0.00")
    total_initial_investment: Decimal = Decimal("0.00")
    total_additional_investment: Decimal = Decimal("0.00")

    # Loan Capital
    total_loan_capital_deployed: Decimal = Decimal("0.00")
    total_contractual_repayment: Decimal = Decimal("0.00")
    total_contractual_profit: Decimal = Decimal("0.00")

    # Cash Collections
    total_actual_collections: Decimal = Decimal("0.00")
    total_outstanding: Decimal = Decimal("0.00")

    # Principal Recovery (Section 21)
    principal_recovered: Decimal = Decimal("0.00")
    principal_remaining: Decimal = Decimal("0.00")

    # R10 Principal-First Recovered Profit Tracking (per individual loan cycle)
    total_recovered_profit: Decimal = Decimal("0.00")
    remaining_potential_profit: Decimal = Decimal("0.00")
    # Subset of total_recovered_profit — do NOT add again!
    settled_loans_profit: Decimal = Decimal("0.00")
    settled_loans_count: int = 0
    settled_completed_groups_count: int = 0
    settled_completed_groups_profit: Decimal = Decimal("0.00")
    settled_active_groups_count: int = 0
    settled_active_groups_profit: Decimal = Decimal("0.00")
    active_partial_profit: Decimal = Decimal("0.00")
    active_partial_profit_count: int = 0
    active_principal_only_count: int = 0
    # Expenses & separate accounting items
    operating_expenses_total: Decimal = Decimal("0.00")
    lender_repayments_total: Decimal = Decimal("0.00")
    recovered_profit_after_operating_expenses: Decimal = Decimal("0.00")
    total_note_cost: Decimal = Decimal("0.00")
    # Anomalous overpayments (capped out of recovered profit, flagged separately)
    total_overpayment_anomaly: Decimal = Decimal("0.00")
    overpayment_anomaly_count: int = 0

    # Counts
    total_groups_count: int = 0
    total_members_count: int = 0
    active_loan_cycles_count: int = 0
    groups_by_funding_source: Dict[str, int] = Field(default_factory=dict)


class GroupCreationSummary(BaseModel):
    id: UUID
    group_name: str
    group_code: Optional[str] = None
    location: str
    funding_source: str
    recycled_sub_type: Optional[str] = "Fully Recycled"
    owner_investment_amount: Optional[Decimal] = Decimal("0.00")
    member_count: int = 0
    loan_capital: Decimal = Decimal("0.00")


class WeeklyFinancialBreakdown(BaseModel):
    """
    Summary for a single Sunday-based business week.
    Per Section 23.
    """
    week_number: int
    start_date: date
    end_date: date

    # Investment that week
    initial_investment: Decimal = Decimal("0.00")
    additional_investment: Decimal = Decimal("0.00")
    total_investment: Decimal = Decimal("0.00")

    # Business growth that week
    groups_created_count: int = 0
    groups_created: List[GroupCreationSummary] = []
    members_added_count: int = 0
    loan_capital_deployed: Decimal = Decimal("0.00")
    funding_source_breakdown: Dict[str, int] = Field(default_factory=dict)

    # Collections that week
    expected_collection: Decimal = Decimal("0.00")
    actual_collection: Decimal = Decimal("0.00")
    collection_gap: Decimal = Decimal("0.00")

    # Contractual profit from loans initiated that week
    contractual_profit: Decimal = Decimal("0.00")


class LoanRiskMember(BaseModel):
    """
    Overdue/At-Risk member details for the dedicated Loan Risk page.
    Per Section 18 & 19.
    """
    member_id: UUID
    member_code: Optional[str] = None
    member_name: str
    phone_number: str
    group_id: UUID
    group_code: Optional[str] = None
    group_name: str
    location: str
    scheme_name: str
    loan_amount: Decimal
    weekly_installment: Decimal
    total_weeks: int
    joined_week: int
    expected_weeks_paid: int
    actual_weeks_paid: int
    weeks_overdue: int
    overdue_amount: Decimal
    outstanding_amount: Decimal
    total_paid_amount: Decimal
    last_payment_date: Optional[date] = None
    risk_status: str  # "Current", "Overdue", "At Risk" (NO Loan Loss auto-assigned)


class ProfitAuditGroupOption(BaseModel):
    id: str
    group_code: Optional[str] = None
    group_name: str
    status: str


class ProfitAuditMemberItem(BaseModel):
    """Single loan cycle row in the principal-first member-wise profit audit."""
    loan_cycle_id: str
    cycle_code: Optional[str] = None
    cycle_number: int = 1
    cycle_status: str
    member_id: str
    member_code: Optional[str] = None
    member_name: str
    member_status: str
    group_id: str
    group_code: Optional[str] = None
    group_name: str
    group_status: str
    location: str = ""
    scheme_name: str = ""
    scheme_principal: Decimal = Decimal("0.00")
    contractual_repayment: Decimal = Decimal("0.00")
    actual_paid: Decimal = Decimal("0.00")
    principal_recovered: Decimal = Decimal("0.00")
    agreed_profit: Decimal = Decimal("0.00")
    recovered_profit: Decimal = Decimal("0.00")
    remaining_profit: Decimal = Decimal("0.00")
    overpayment_amount: Decimal = Decimal("0.00")
    is_fully_settled: bool = False
    is_early_closure: bool = False
    has_overpayment_anomaly: bool = False
    # Chronological date-window allocation (populated when from_date/to_date provided)
    period_paid: Decimal = Decimal("0.00")
    period_principal_recovered: Decimal = Decimal("0.00")
    period_recovered_profit: Decimal = Decimal("0.00")


class ProfitAuditResponse(BaseModel):
    """Filtered, lazy-loaded member-wise principal-first profit audit."""
    date_filter_active: bool = False
    from_date: Optional[str] = None
    to_date: Optional[str] = None
    total_cycles: int = 0
    settled_count: int = 0
    active_partial_count: int = 0
    active_principal_only_count: int = 0
    overpayment_count: int = 0
    total_scheme_principal: Decimal = Decimal("0.00")
    total_contractual_repayment: Decimal = Decimal("0.00")
    total_actual_paid: Decimal = Decimal("0.00")
    total_principal_recovered: Decimal = Decimal("0.00")
    total_agreed_profit: Decimal = Decimal("0.00")
    total_recovered_profit: Decimal = Decimal("0.00")
    total_remaining_profit: Decimal = Decimal("0.00")
    total_overpayment_anomaly: Decimal = Decimal("0.00")
    total_period_paid: Decimal = Decimal("0.00")
    total_period_principal_recovered: Decimal = Decimal("0.00")
    total_period_recovered_profit: Decimal = Decimal("0.00")
    groups: List[ProfitAuditGroupOption] = Field(default_factory=list)
    items: List[ProfitAuditMemberItem] = Field(default_factory=list)


class LoanRiskSummary(BaseModel):
    """
    Overall loan risk summary and list of all members.
    """
    total_members_analyzed: int = 0
    current_count: int = 0
    overdue_count: int = 0
    at_risk_count: int = 0
    total_overdue_amount: Decimal = Decimal("0.00")
    total_outstanding_amount: Decimal = Decimal("0.00")
    members: List[LoanRiskMember] = []
