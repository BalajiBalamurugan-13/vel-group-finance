"""
VEL Finance — Expense Schemas
=============================
Defines Pydantic models for operational business expenses.
"""
from datetime import date as dt_date, datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


from app.core.business_week import get_ist_today

LENDER_REPAYMENT_CATEGORY = "Lender Repayment"

EXPENSE_CATEGORIES = (
    "General",
    "Travel / Petrol",
    "Printing / Paper",
    "Tea / Refreshments",
    "Office",
    LENDER_REPAYMENT_CATEGORY,
)


def is_lender_repayment_category(category: Optional[str]) -> bool:
    """Returns True when an expense entry represents a lender repayment withdrawal."""
    return (category or "").strip().lower() == LENDER_REPAYMENT_CATEGORY.lower()


class ExpenseCreate(BaseModel):
    amount: Decimal = Field(gt=0, description="Expense amount in INR (> 0)")
    note: str = Field(min_length=1, max_length=500, description="Description or note for the expense")
    date: dt_date = Field(default_factory=get_ist_today, description="Business date of the expense (Asia/Kolkata)")
    category: Optional[str] = Field(default="General", max_length=100, description="Expense category")


class ExpenseUpdate(BaseModel):
    amount: Optional[Decimal] = Field(None, gt=0, description="Expense amount in INR (> 0)")
    note: Optional[str] = Field(None, min_length=1, max_length=500, description="Description or note for the expense")
    date: Optional[dt_date] = Field(None, description="Date of the expense")
    category: Optional[str] = Field(None, max_length=100, description="Expense category")


class ExpenseResponse(BaseModel):
    id: str = Field(description="Unique identifier for the expense")
    amount: Decimal = Field(description="Expense amount in INR")
    note: str = Field(description="Description or note")
    date: dt_date = Field(description="Date of expense")
    category: Optional[str] = Field(default="General")
    created_at: Optional[datetime] = None


class ExpenseSummaryResponse(BaseModel):
    business_date: Optional[str] = Field(default=None, description="IST business date used for today's totals")
    total_expense: Decimal
    today_expense: Decimal
    today_operating_expense: Decimal = Field(default=Decimal("0.00"))
    today_operating_expense_count: int = Field(default=0)
    today_lender_repayment: Decimal = Field(default=Decimal("0.00"))
    today_lender_repayment_count: int = Field(default=0)
    operating_expense_total: Decimal = Field(default=Decimal("0.00"))
    lender_repayment_total: Decimal = Field(default=Decimal("0.00"))
    count: int
    expenses: list[ExpenseResponse]
