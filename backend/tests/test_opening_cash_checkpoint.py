"""
VEL Finance — Opening Cash Checkpoint & Reconciliation Regression Tests
=======================================================================
Uses strictly synthetic test data (no production amounts, row counts,
timestamps, customer records, or real UUIDs).

Covers:
  - PostgREST 1,000-row pagination across collections (> 1,000 rows)
  - Dated opening cash checkpoint (synthetic baseline)
  - Excluding only configured loan transaction IDs
  - Ignoring stale legacy migration_offset_amount when checkpoint is active
  - Historical correction isolation (< checkpoint date)
  - Subsequent real transaction types on/after checkpoint date (incl. other loans on same date)
  - Lender Repayment vs Operating Expense categorization & separation
  - Missing expenses table (PGRST205) explicit handling vs real DB errors failing loudly
  - Deduplication between public.expenses table and settings['business_expenses']
  - Uncapped ExpenseService summary totals (> 200 items)
  - Legacy complete_migration blocked (HTTP 409) when checkpoint is active
  - Malformed checkpoint settings validation errors
"""
import json
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException

from app.schemas.expense import LENDER_REPAYMENT_CATEGORY
from app.services.dashboard_service import (
    DashboardService,
    SETTINGS_KEY_MIGRATION_COMPLETED,
    SETTINGS_KEY_MIGRATION_OFFSET,
    SETTINGS_KEY_OPENING_BALANCE,
    SETTINGS_KEY_OPENING_DATE,
    SETTINGS_KEY_OPENING_EXCLUDED_LOANS,
)
from app.services.expense_service import ExpenseService


CHECKPOINT_DATE = "2026-12-27"
SYNTH_OPENING_BALANCE = "25000.00"
SYNTH_LEGACY_OFFSET = "-1200.00"
EXCLUDED_SYNTH_IDS = [f"00000000-0000-0000-0000-{i:012d}" for i in range(1, 6)]


class _FakeQuery:
    """Minimal in-memory PostgREST query simulator enforcing the 1,000-row cap."""

    def __init__(self, rows: list[dict], error: Exception | None = None):
        self._rows = list(rows)
        self._error = error
        self._eq_filters: list[tuple[str, object]] = []
        self._in_filters: list[tuple[str, set]] = []
        self._order_col: str | None = None
        self._order_desc: bool = False
        self._range: tuple[int, int] | None = None
        self._limit: int | None = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, col: str, val):
        self._eq_filters.append((col, val))
        return self

    def in_(self, col: str, vals):
        self._in_filters.append((col, set(vals)))
        return self

    def gte(self, col: str, val):
        self._rows = [r for r in self._rows if str(r.get(col, "")) >= str(val)]
        return self

    def lte(self, col: str, val):
        self._rows = [r for r in self._rows if str(r.get(col, "")) <= str(val)]
        return self

    def order(self, col: str, desc: bool = False):
        self._order_col = col
        self._order_desc = desc
        return self

    def range(self, start: int, end: int):
        self._range = (start, end)
        return self

    def limit(self, n: int):
        self._limit = n
        return self

    def execute(self):
        if self._error is not None:
            raise self._error
        data = list(self._rows)
        for col, val in self._eq_filters:
            data = [r for r in data if r.get(col) == val]
        for col, vals in self._in_filters:
            data = [r for r in data if r.get(col) in vals]
        if self._order_col:
            data.sort(key=lambda r: str(r.get(self._order_col, "")), reverse=self._order_desc)
        if self._range is not None:
            start, end = self._range
            effective_end = min(end + 1, start + 1000)
            data = data[start:effective_end]
        else:
            data = data[:1000]
        if self._limit is not None:
            data = data[: self._limit]
        return MagicMock(data=data)


def _fake_db(tables: dict[str, list[dict]], errors: dict[str, Exception] | None = None):
    db = MagicMock()
    err_map = errors or {}

    def table_side_effect(name: str):
        t = MagicMock()
        t.select.side_effect = lambda *_a, **_kw: _FakeQuery(tables.get(name, []), err_map.get(name))
        t.insert.return_value = _FakeQuery([], err_map.get(name))
        t.update.return_value = _FakeQuery([], err_map.get(name))
        t.delete.return_value = _FakeQuery([], err_map.get(name))
        return t

    db.table.side_effect = table_side_effect
    return db


def _base_checkpoint_settings(excluded_ids=None) -> list[dict]:
    return [
        {"key": SETTINGS_KEY_MIGRATION_COMPLETED, "value": "2026-10-01T00:00:00+00:00"},
        {"key": SETTINGS_KEY_MIGRATION_OFFSET, "value": SYNTH_LEGACY_OFFSET},
        {"key": SETTINGS_KEY_OPENING_BALANCE, "value": SYNTH_OPENING_BALANCE},
        {"key": SETTINGS_KEY_OPENING_DATE, "value": CHECKPOINT_DATE},
        {
            "key": SETTINGS_KEY_OPENING_EXCLUDED_LOANS,
            "value": json.dumps(EXCLUDED_SYNTH_IDS if excluded_ids is None else excluded_ids),
        },
    ]


def _excluded_loans() -> list[dict]:
    # 5 synthetic loans x 8000 = 40000 cash_given
    return [
        {
            "id": tx_id,
            "loan_amount": "8100.00",
            "note_cost": "100.00",
            "cash_given": "8000.00",
            "disbursement_date": CHECKPOINT_DATE,
        }
        for tx_id in EXCLUDED_SYNTH_IDS
    ]


class TestPaginationAndBaseline:
    def test_paginates_over_1000_collections_accurately(self):
        # 2,400 synthetic Paid collections of 500 each (spans 3 pages)
        collections = [
            {
                "id": f"col-{i:05d}",
                "amount_paid": "500.00",
                "payment_date": "2026-12-20",
                "payment_status": "Paid",
            }
            for i in range(2400)
        ]
        # Non-paid record must never be counted
        collections.append(
            {
                "id": "col-pending-1",
                "amount_paid": "5000.00",
                "payment_date": "2026-12-28",
                "payment_status": "Pending",
            }
        )
        settings = _base_checkpoint_settings()
        settings.append(
            {
                "key": "business_expenses",
                "value": json.dumps([
                    {"id": "exp-pre-1", "amount": 75.0, "date": "2026-12-26", "category": "General", "note": "Synth pre"},
                ]),
            }
        )
        db = _fake_db(
            tables={
                "settings": settings,
                "collections": collections,
                "loan_transactions": _excluded_loans(),
                "investments": [
                    {"id": "inv-1", "amount": "100000.00", "investment_date": "2026-08-09"},
                ],
                "groups": [],
                "members": [],
                "loan_cycles": [],
            },
            errors={"expenses": Exception("PGRST205: Could not find the table 'public.expenses' in the schema cache")},
        )
        summary = DashboardService(db).get_summary(force_refresh=True)

        assert summary.total_collection == Decimal("1200000.00")  # 2400 * 500
        assert summary.is_opening_cash_active is True
        assert summary.opening_cash_balance == Decimal(SYNTH_OPENING_BALANCE)
        assert summary.opening_cash_date == CHECKPOINT_DATE
        # Legacy migration offset MUST be ignored when checkpoint is active
        assert summary.migration_offset == Decimal("0.00")
        assert summary.excluded_loan_tx_count == 5
        assert summary.excluded_loan_tx_amount == Decimal("40000.00")
        # Pre-checkpoint expense excluded from period outflows, still tracked all-time
        assert summary.total_expenses == Decimal("75.00")
        assert summary.period_expenses_total == Decimal("0.00")
        assert summary.available_cash == Decimal(SYNTH_OPENING_BALANCE)


class TestHistoricalIsolationAndSubsequentFlows:
    def test_historical_correction_does_not_distort_opening_balance(self):
        settings = _base_checkpoint_settings()
        db_before = _fake_db(
            tables={
                "settings": settings,
                "collections": [
                    {"id": "c-old-1", "amount_paid": "1000.00", "payment_date": "2026-12-20", "payment_status": "Paid"}
                ],
                "loan_transactions": _excluded_loans(),
                "investments": [],
                "groups": [],
                "members": [],
                "loan_cycles": [],
            },
            errors={"expenses": Exception("PGRST205: missing table expenses")},
        )
        db_after_correction = _fake_db(
            tables={
                "settings": settings,
                "collections": [
                    {"id": "c-old-1", "amount_paid": "1000.00", "payment_date": "2026-12-20", "payment_status": "Paid"},
                    {"id": "c-old-fix", "amount_paid": "18000.00", "payment_date": "2026-11-15", "payment_status": "Paid"},
                ],
                "loan_transactions": _excluded_loans() + [
                    {"id": "lt-old-fix", "loan_amount": "10000.00", "note_cost": "100.00", "cash_given": "9900.00", "disbursement_date": "2026-10-10"}
                ],
                "investments": [
                    {"id": "inv-old-fix", "amount": "50000.00", "investment_date": "2026-09-01"},
                ],
                "groups": [],
                "members": [],
                "loan_cycles": [],
            },
            errors={"expenses": Exception("PGRST205: missing table expenses")},
        )

        s1 = DashboardService(db_before).get_summary(force_refresh=True)
        s2 = DashboardService(db_after_correction).get_summary(force_refresh=True)

        assert s1.available_cash == Decimal(SYNTH_OPENING_BALANCE)
        assert s2.available_cash == Decimal(SYNTH_OPENING_BALANCE)
        assert s2.total_collection == Decimal("19000.00")

    def test_all_subsequent_transaction_types_reconcile_exactly(self):
        settings = _base_checkpoint_settings()
        settings.append(
            {
                "key": "business_expenses",
                "value": json.dumps([
                    {"id": "exp-pre", "amount": 75.0, "date": "2026-12-26", "category": "General", "note": "Pre"},
                    {"id": "exp-op-1", "amount": 1200.0, "date": "2026-12-27", "category": "Travel / Petrol", "note": "Fuel"},
                    {"id": "exp-lr-1", "amount": 15000.0, "date": "2026-12-28", "category": LENDER_REPAYMENT_CATEGORY, "note": "Repayment"},
                ]),
            }
        )
        db = _fake_db(
            tables={
                "settings": settings,
                "collections": [
                    {"id": "c-post-1", "amount_paid": "60000.00", "payment_date": "2026-12-27", "payment_status": "Paid"},
                    {"id": "c-post-2", "amount_paid": "1500.00", "payment_date": "2026-12-28", "payment_status": "Paid"},
                    {"id": "c-post-pend", "amount_paid": "9999.00", "payment_date": "2026-12-27", "payment_status": "Pending"},
                    {"id": "c-post-waiv", "amount_paid": "760.00", "payment_date": "2026-12-27", "payment_status": "Waived"},
                ],
                "investments": [
                    {"id": "inv-post-1", "amount": "20000.00", "investment_date": "2026-12-28"},
                ],
                "loan_transactions": _excluded_loans() + [
                    # Another real loan dated 2026-12-27 (not excluded) MUST reduce cash
                    {"id": "new-loan-same-date", "loan_amount": "20000.00", "note_cost": "200.00", "cash_given": "19800.00", "disbursement_date": "2026-12-27"},
                    {"id": "new-loan-later-date", "loan_amount": "5000.00", "note_cost": "100.00", "cash_given": "4900.00", "disbursement_date": "2026-12-29"},
                ],
                "groups": [],
                "members": [],
                "loan_cycles": [],
            },
            errors={"expenses": Exception("PGRST205: missing table expenses")},
        )

        s = DashboardService(db).get_summary(force_refresh=True)

        assert s.opening_cash_balance == Decimal(SYNTH_OPENING_BALANCE)
        assert s.excluded_loan_tx_count == 5
        assert s.excluded_loan_tx_amount == Decimal("40000.00")
        assert s.period_collections == Decimal("61500.00")
        assert s.period_collections_count == 2
        assert s.period_investments == Decimal("20000.00")
        assert s.period_investments_count == 1
        assert s.period_disbursements == Decimal("24700.00")
        assert s.period_loan_principal == Decimal("25000.00")
        assert s.period_note_cost == Decimal("300.00")
        assert s.period_disbursement_count == 2
        assert s.period_operating_expenses == Decimal("1200.00")
        assert s.period_operating_expenses_count == 1
        assert s.period_lender_repayments == Decimal("15000.00")
        assert s.period_lender_repayments_count == 1
        assert s.period_expenses_total == Decimal("16200.00")

        reconciled = (
            s.opening_cash_balance
            + s.period_collections
            + s.period_investments
            - s.period_disbursements
            - s.period_operating_expenses
            - s.period_lender_repayments
        )
        assert s.available_cash == reconciled == Decimal("65600.00")


class TestFailLoudAndExpenseSafety:
    def test_non_missing_table_error_fails_loudly_in_dashboard(self):
        db = _fake_db(
            tables={"settings": _base_checkpoint_settings()},
            errors={"collections": RuntimeError("timeout connecting to Supabase")},
        )
        with pytest.raises(RuntimeError, match="timeout"):
            DashboardService(db).get_summary(force_refresh=True)

    def test_non_missing_table_error_fails_loudly_in_expenses(self):
        db = _fake_db(
            tables={"settings": []},
            errors={"expenses": RuntimeError("permission denied for table expenses")},
        )
        with pytest.raises(RuntimeError, match="permission denied"):
            ExpenseService(db).get_total_expenses()

    def test_deduplicates_expenses_across_table_and_settings(self):
        shared_id = "exp-shared-001"
        db = _fake_db(
            tables={
                "expenses": [
                    {"id": shared_id, "amount": 500.0, "date": "2026-12-27", "category": "General", "note": "Shared"}
                ],
                "settings": [
                    {
                        "key": "business_expenses",
                        "value": json.dumps([
                            {"id": shared_id, "amount": 500.0, "date": "2026-12-27", "category": "General", "note": "Shared"},
                            {"id": "exp-only-settings", "amount": 250.0, "date": "2026-12-27", "category": LENDER_REPAYMENT_CATEGORY, "note": "Legacy"},
                        ]),
                    }
                ],
            }
        )
        summary = ExpenseService(db).get_summary(target_date=date(2026, 12, 27))
        assert summary["count"] == 2
        assert summary["total_expense"] == Decimal("750.00")
        assert summary["operating_expense_total"] == Decimal("500.00")
        assert summary["lender_repayment_total"] == Decimal("250.00")

    def test_expense_summary_totals_not_capped_at_200(self):
        items = [
            {
                "id": f"exp-{i:04d}",
                "amount": 100.0,
                "date": "2026-12-27",
                "category": LENDER_REPAYMENT_CATEGORY if i % 5 == 0 else "General",
                "note": f"Synth {i}",
            }
            for i in range(250)
        ]
        db = _fake_db(
            tables={"settings": [{"key": "business_expenses", "value": json.dumps(items)}]},
            errors={"expenses": Exception("PGRST205: missing table expenses")},
        )
        summary = ExpenseService(db).get_summary(target_date=date(2026, 12, 27))
        assert summary["count"] == 250
        assert len(summary["expenses"]) == 200
        assert summary["total_expense"] == Decimal("25000.00")
        assert summary["lender_repayment_total"] == Decimal("5000.00")
        assert summary["operating_expense_total"] == Decimal("20000.00")

    def test_complete_migration_blocked_when_checkpoint_active(self):
        db = _fake_db(tables={"settings": _base_checkpoint_settings()})
        with pytest.raises(HTTPException) as exc_info:
            DashboardService(db).complete_migration()
        assert exc_info.value.status_code == 409

    def test_incomplete_checkpoint_config_raises_value_error(self):
        db = _fake_db(
            tables={"settings": [{"key": SETTINGS_KEY_OPENING_BALANCE, "value": SYNTH_OPENING_BALANCE}]}
        )
        with pytest.raises(ValueError, match="Incomplete opening cash checkpoint"):
            DashboardService(db).get_summary(force_refresh=True)

    def test_malformed_excluded_ids_json_raises_value_error(self):
        settings = _base_checkpoint_settings()
        for row in settings:
            if row["key"] == SETTINGS_KEY_OPENING_EXCLUDED_LOANS:
                row["value"] = "{not-a-json-list}"
        db = _fake_db(tables={"settings": settings})
        with pytest.raises(ValueError):
            DashboardService(db).get_summary(force_refresh=True)
