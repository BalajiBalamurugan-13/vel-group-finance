"""
VEL Finance — Dashboard Schemas
================================
Pydantic response models for GET /api/v1/dashboard.

Per docs/07_API_SPECIFICATION.md — Module 7, Dashboard Summary.
All monetary fields use Decimal to preserve financial precision.
No float arithmetic anywhere in these models.
"""
from datetime import date
from decimal import Decimal
from typing import Optional

from pydantic import BaseModel, Field


class GroupLocationSummary(BaseModel):
    """Active group count per business location."""

    location: str
    active_groups: int
    active_members: int


class RecentCollection(BaseModel):
    """
    A single recent paid collection record for dashboard display.
    Per docs/04_ACCOUNTING_RULES.md — Weekly Collection Rules.
    """

    id: str
    receipt_code: Optional[str] = None
    member_id: str
    member_code: Optional[str] = None
    member_name: Optional[str] = None
    group_id: str
    group_code: Optional[str] = None
    group_name: Optional[str] = None
    location: Optional[str] = None
    collector_name: Optional[str] = None
    week_number: int
    amount_paid: Decimal = Field(decimal_places=2)
    payment_date: date
    payment_status: str

    model_config = {}


class DashboardResponse(BaseModel):
    """
    Complete dashboard summary response.

    Financial formulas (docs/05_BUSINESS_FORMULAS.md):
    - Formula 11: Current Cash = Cash In − Cash Out
      Cash In  = Total Paid Collections
      Cash Out = Total Loan Cash Given (cash_given)
    - Formula 5:  Outstanding Per Member = remaining_installments × weekly_installment
    - Formula 19: Group Outstanding = Sum of active members' outstanding

    Per docs/04_ACCOUNTING_RULES.md:
    - Cash In  = Total Weekly Collections
    - Cash Out = Total Loan Disbursements
    """

    # ── Cash Position ─────────────────────────────────────────────────────────
    available_cash: Decimal = Field(
        decimal_places=2,
        description="Total Cash In − Total Loan Cash Given + Migration Offset (Formula 11)",
    )
    total_cash_in: Decimal = Field(
        decimal_places=2,
        description="SUM of all Paid collections + Owner Investments",
    )
    total_cash_out: Decimal = Field(
        decimal_places=2,
        description="SUM of all loan_transactions.cash_given",
    )
    total_investment: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of all owner capital investments added",
    )
    total_collection: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of all Paid collections",
    )
    migration_offset: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Migration calibration offset applied to zero historical balance",
    )
    total_expenses: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of all expenses and lender repayments (all-time)",
    )
    operating_expenses_total: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of all operating expenses excluding lender repayments (all-time)",
    )
    lender_repayments_total: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of all lender repayment withdrawals (all-time)",
    )
    expenses_count: int = Field(
        default=0,
        description="Exact count of all expense and lender repayment records (uncapped)",
    )
    is_migration_completed: bool = Field(
        default=False,
        description="Whether initial customer/group migration has been completed",
    )

    # ── Opening Cash Checkpoint Breakdown (Authoritative when active) ─────────
    is_opening_cash_active: bool = Field(
        default=False,
        description="True when a dated opening cash checkpoint is active in settings",
    )
    opening_cash_balance: Optional[Decimal] = Field(
        default=None,
        decimal_places=2,
        description="Confirmed opening cash balance at opening_cash_date checkpoint",
    )
    opening_cash_date: Optional[str] = Field(
        default=None,
        description="ISO date (YYYY-MM-DD) when opening cash checkpoint begins",
    )
    excluded_loan_tx_count: int = Field(
        default=0,
        description="Count of checkpoint-excluded loan_transactions matched in DB",
    )
    excluded_loan_tx_amount: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Total cash_given of checkpoint-excluded loan_transactions matched in DB",
    )
    period_collections: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of Paid collections on or after opening_cash_date (or all-time if inactive)",
    )
    period_collections_count: int = Field(
        default=0,
        description="Count of Paid collections included in period_collections",
    )
    period_investments: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of investments on or after opening_cash_date (or all-time if inactive)",
    )
    period_investments_count: int = Field(
        default=0,
        description="Count of investments included in period_investments",
    )
    period_disbursements: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of loan_transactions.cash_given on or after opening_cash_date (excluding checkpoint IDs)",
    )
    period_loan_principal: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of loan_transactions.loan_amount for loans in period_disbursements",
    )
    period_note_cost: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of loan_transactions.note_cost for loans in period_disbursements",
    )
    period_disbursement_count: int = Field(
        default=0,
        description="Count of loan disbursements included in period_disbursements",
    )
    period_operating_expenses: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of operating expenses (non-lender repayments) on or after opening_cash_date",
    )
    period_operating_expenses_count: int = Field(
        default=0,
        description="Count of operating expenses included in period_operating_expenses",
    )
    period_lender_repayments: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of Lender Repayment withdrawals on or after opening_cash_date",
    )
    period_lender_repayments_count: int = Field(
        default=0,
        description="Count of Lender Repayment withdrawals included in period_lender_repayments",
    )
    period_expenses_total: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of period_operating_expenses + period_lender_repayments",
    )

    # ── Today's Activity (Asia/Kolkata business date) ─────────────────────────
    business_date: str = Field(
        default="",
        description="Authoritative business date in Asia/Kolkata (YYYY-MM-DD) used for today metrics",
    )
    todays_collection: Decimal = Field(
        decimal_places=2,
        description="SUM(amount_paid WHERE payment_date=today_ist AND status=Paid)",
    )
    todays_collection_count: int = Field(
        default=0,
        description="COUNT(collections WHERE payment_date=today_ist AND status=Paid)",
    )
    todays_operating_expenses: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of operating expenses (excluding lender repayments) dated today in Asia/Kolkata",
    )
    todays_operating_expenses_count: int = Field(
        default=0,
        description="COUNT of operating expenses (excluding lender repayments) dated today in Asia/Kolkata",
    )
    todays_lender_repayments: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="SUM of Lender Repayment withdrawals dated today in Asia/Kolkata",
    )
    todays_lender_repayments_count: int = Field(
        default=0,
        description="COUNT of Lender Repayment withdrawals dated today in Asia/Kolkata",
    )

    # ── Weekly Activity (Consolidated) ────────────────────────────────────────
    weekly_expected: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Expected weekly collection across all active groups",
    )
    weekly_collected: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Actual weekly collections paid this business week",
    )
    weekly_pending: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Pending weekly collection across all active groups",
    )
    weekly_progress: float = Field(
        default=0.0,
        description="Weekly collection progress percentage (0 - 100)",
    )
    weekly_opening_cash: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Opening cash / collection baseline for the active weekly cycle",
    )
    weekly_investment: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="Additional owner investments added in this active cycle",
    )
    weekly_disbursement: Decimal = Field(
        default=Decimal("0.00"),
        decimal_places=2,
        description="New loans disbursed in this active cycle",
    )
    weekly_disbursement_count: int = Field(
        default=0,
        description="Count of new loans disbursed in this active cycle",
    )

    # ── Loan Totals ───────────────────────────────────────────────────────────
    total_disbursement: Decimal = Field(
        decimal_places=2,
        description="SUM(loan_transactions.cash_given) — actual cash handed to members (net of note cost)",
    )
    total_loan_amount: Decimal = Field(
        decimal_places=2,
        description="SUM(loan_transactions.loan_amount) — gross loan principal issued (Formula 16)",
    )
    total_note_cost: Decimal = Field(
        decimal_places=2,
        description="SUM(loan_transactions.note_cost) — note cost income recognised on disbursement",
    )
    total_outstanding: Decimal = Field(
        decimal_places=2,
        description="SUM over active loan cycles: remaining_installments × weekly_installment (Formula 5/19)",
    )

    # ── Count Metrics ─────────────────────────────────────────────────────────
    active_groups: int = Field(description="COUNT(groups WHERE status=Active)")
    active_members: int = Field(description="COUNT(members WHERE status=Active)")
    total_groups: int = Field(description="COUNT(all groups)")
    total_members: int = Field(description="COUNT(all members)")

    # ── Location Breakdown ────────────────────────────────────────────────────
    groups_by_location: list[GroupLocationSummary] = Field(
        default_factory=list,
        description="Active groups and members grouped by location",
    )

    # ── Recent Collections ────────────────────────────────────────────────────
    recent_collections: list[RecentCollection] = Field(
        default_factory=list,
        description="Latest 10 paid collection records for quick visibility",
    )

    model_config = {}


class DisbursementAuditItem(BaseModel):
    """
    Minimal authorized audit record for one loan disbursement transaction.
    Excludes PII not needed for cash audit (no phone, address, ID proof, photo).
    """

    id: str
    transaction_code: Optional[str] = None
    member_id: str
    member_code: Optional[str] = None
    member_name: Optional[str] = None
    group_id: Optional[str] = None
    group_code: Optional[str] = None
    group_name: Optional[str] = None
    loan_cycle_id: Optional[str] = None
    cycle_number: Optional[int] = None
    round_number: Optional[int] = None
    disbursement_date: date
    loan_amount: Decimal = Field(decimal_places=2)
    note_cost: Decimal = Field(decimal_places=2)
    cash_given: Decimal = Field(decimal_places=2)

    model_config = {}


class DisbursementAuditResponse(BaseModel):
    """
    Reconciled list of loan disbursements matching the CashDrawer
    'New Loans Disbursed' deduction exactly.
    When is_opening_cash_active is True, `items` contains ONLY post-checkpoint
    loans NOT in opening_cash_excluded_loan_tx_ids; those excluded pre-counted
    loans are returned separately under `excluded_items` (NOT deducted).
    """

    is_opening_cash_active: bool = False
    opening_cash_date: Optional[str] = None
    count: int = 0
    total_loan_amount: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    total_note_cost: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    total_cash_given: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    items: list[DisbursementAuditItem] = Field(default_factory=list)
    excluded_count: int = 0
    excluded_total_loan_amount: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    excluded_total_note_cost: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    excluded_total_cash_given: Decimal = Field(default=Decimal("0.00"), decimal_places=2)
    excluded_items: list[DisbursementAuditItem] = Field(default_factory=list)

    model_config = {}


class MigrationStatusResponse(BaseModel):
    """Status of the pre-migration calibration offset."""
    completed: bool = Field(description="Whether initial migration calibration has been completed")
    completed_at: Optional[str] = Field(default=None, description="Timestamp when migration was completed")
    offset_amount: Decimal = Field(default=Decimal("0.00"), description="Applied migration offset amount")
    current_balance: Decimal = Field(default=Decimal("0.00"), description="Current Available Cash balance")


class CompleteMigrationResponse(BaseModel):
    """Response returned upon completing or recalibrating initial migration."""
    message: str = Field(description="Confirmation message")
    offset_amount: Decimal = Field(description="Calculated migration offset amount to zero balance")
    completed_at: str = Field(description="Timestamp of completion")
