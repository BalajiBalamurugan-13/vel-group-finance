"""
VEL Group Finance — Cash Ledger Coordination Guard
==================================================
Provides a process-level re-entrant mutex (`cash_ledger_lock`) matching the
PostgreSQL advisory lock key in Migration 011 (`vel_group_finance_cash_ledger`).

Cross-worker / cross-process serialization is enforced by PostgreSQL inside
Migration 011 triggers and `renew_group_atomic()`. This Python lock ensures
consistent in-process ordering for tests and single-worker flows.
"""
import threading
from decimal import Decimal
from typing import Optional

from supabase import Client

# Shared lock across renewal, disbursement, investment, and expense writers
cash_ledger_lock = threading.RLock()


def get_authoritative_cash_snapshot(db: Client) -> dict:
    """
    Computes the authoritative Available Cash snapshot using DashboardService
    (opening-cash checkpoint aware, exact Decimal arithmetic, merged expenses).
    Never uses stale in-memory cache (`force_refresh=True`).
    """
    from app.services.dashboard_service import DashboardService

    summary = DashboardService(db).get_summary(force_refresh=True)
    return {
        "available_cash": Decimal(str(summary.available_cash)).quantize(Decimal("0.01")),
        "is_opening_cash_active": bool(summary.is_opening_cash_active),
        "opening_cash_date": summary.opening_cash_date,
        "opening_cash_balance": (
            Decimal(str(summary.opening_cash_balance)).quantize(Decimal("0.01"))
            if summary.opening_cash_balance is not None
            else None
        ),
        "total_collection": Decimal(str(summary.total_collection)).quantize(Decimal("0.01")),
        "total_investment": Decimal(str(summary.total_investment)).quantize(Decimal("0.01")),
        "total_disbursement": Decimal(str(summary.total_disbursement)).quantize(Decimal("0.01")),
        "total_expenses": Decimal(str(summary.total_expenses)).quantize(Decimal("0.01")),
    }


def compute_cash_sufficiency(
    available_cash: Decimal,
    net_cash_required: Decimal,
    new_owner_investment: Decimal = Decimal("0.00"),
) -> tuple[bool, Decimal, Decimal, Decimal]:
    """
    Returns (is_sufficient, effective_available, shortfall, projected_remaining).
    All values quantized to 2 decimal places using exact Decimal arithmetic.
    """
    avail = Decimal(str(available_cash)).quantize(Decimal("0.01"))
    required = Decimal(str(net_cash_required)).quantize(Decimal("0.01"))
    new_inv = max(Decimal("0.00"), Decimal(str(new_owner_investment)).quantize(Decimal("0.01")))
    effective = (avail + new_inv).quantize(Decimal("0.01"))
    shortfall = max(Decimal("0.00"), (required - effective).quantize(Decimal("0.01")))
    projected = (effective - required).quantize(Decimal("0.01"))
    return (shortfall == Decimal("0.00"), effective, shortfall, projected)
