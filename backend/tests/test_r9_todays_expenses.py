"""
VEL Finance — Requirement 9 Tests: Today's Operating Expenses (Asia/Kolkata)
===========================================================================
Synthetic tests only (no production IDs, amounts, or credentials).
Verifies:
1. Asia/Kolkata (IST, UTC+05:30) business date rollover at exact midnight IST.
2. Today's operating expenses exclude historical entries AND Lender Repayments.
3. Available Cash and all-time totals still include operating expenses & lender repayments.
4. Overnight IST rollover invalidates DashboardService's in-memory TTL cache immediately.
5. Expense edits/additions moving across dates update today's total cleanly.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import json
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.core.business_week import get_ist_today
from app.schemas.expense import ExpenseCreate, ExpenseUpdate
from app.services import dashboard_service
from app.services.dashboard_service import DashboardService, invalidate_dashboard_cache
from app.services.expense_service import ExpenseService


def _make_fake_db(settings_rows: list[dict]):
    db = MagicMock()

    def table_router(table_name: str):
        tbl = MagicMock()
        q = MagicMock()
        tbl.select.return_value = q
        tbl.insert.return_value = q
        tbl.update.return_value = q
        tbl.delete.return_value = q
        q.select.return_value = q
        q.eq.return_value = q
        q.in_.return_value = q
        q.gte.return_value = q
        q.lte.return_value = q
        q.order.return_value = q
        q.range.return_value = q
        q.limit.return_value = q

        if table_name == "expenses":
            q.execute.side_effect = Exception("PGRST205: Could not find the table 'public.expenses'")
        elif table_name == "settings":
            def exec_settings():
                return MagicMock(data=settings_rows)
            q.execute.side_effect = exec_settings
        else:
            q.execute.return_value = MagicMock(data=[])
        return tbl

    db.table.side_effect = table_router
    return db


class TestIstBusinessDate:
    def test_ist_midnight_boundary_from_utc(self):
        # 18:29:59 UTC == 23:59:59 IST (same day)
        before_midnight = datetime(2026, 12, 28, 18, 29, 59, tzinfo=timezone.utc)
        assert get_ist_today(before_midnight) == date(2026, 12, 28)

        # 18:30:00 UTC == 00:00:00 IST (next day!)
        at_midnight = datetime(2026, 12, 28, 18, 30, 0, tzinfo=timezone.utc)
        assert get_ist_today(at_midnight) == date(2026, 12, 29)

        # 23:59:59 UTC == 05:29:59 IST (still next day in IST)
        late_utc = datetime(2026, 12, 28, 23, 59, 59, tzinfo=timezone.utc)
        assert get_ist_today(late_utc) == date(2026, 12, 29)

    def test_naive_datetime_treated_as_utc(self):
        naive = datetime(2026, 12, 28, 18, 30, 0)
        assert get_ist_today(naive) == date(2026, 12, 29)


class TestExpenseSummaryIstSplit:
    def test_splits_today_operating_vs_lender_vs_historical(self):
        entries = [
            {"id": str(uuid4()), "amount": 100.0, "note": "Old tea", "date": "2026-12-26", "category": "General"},
            {"id": str(uuid4()), "amount": 120.0, "note": "Yesterday fuel", "date": "2026-12-27", "category": "Travel / Petrol"},
            {"id": str(uuid4()), "amount": 2000.0, "note": "Yesterday repayment", "date": "2026-12-27", "category": "Lender Repayment"},
            {"id": str(uuid4()), "amount": 200.0, "note": "Today stationery", "date": "2026-12-28", "category": "Office"},
            {"id": str(uuid4()), "amount": 75.0, "note": "Today refreshments", "date": "2026-12-28", "category": "Tea / Refreshments"},
            {"id": str(uuid4()), "amount": 5000.0, "note": "Today lender repayment", "date": "2026-12-28", "category": "Lender Repayment"},
        ]
        db = _make_fake_db([{"key": "business_expenses", "value": json.dumps(entries)}])
        svc = ExpenseService(db)

        summary = svc.get_summary(target_date=date(2026, 12, 28))
        assert summary["business_date"] == "2026-12-28"
        assert summary["today_operating_expense"] == Decimal("275.00")
        assert summary["today_operating_expense_count"] == 2
        assert summary["today_lender_repayment"] == Decimal("5000.00")
        assert summary["today_lender_repayment_count"] == 1
        assert summary["today_expense"] == Decimal("5275.00")
        assert summary["operating_expense_total"] == Decimal("495.00")
        assert summary["lender_repayment_total"] == Decimal("7000.00")
        assert summary["total_expense"] == Decimal("7495.00")

        # Next day rollover with zero new entries resets today to ₹0 while preserving history
        next_day = svc.get_summary(target_date=date(2026, 12, 29))
        assert next_day["business_date"] == "2026-12-29"
        assert next_day["today_operating_expense"] == Decimal("0.00")
        assert next_day["today_operating_expense_count"] == 0
        assert next_day["today_lender_repayment"] == Decimal("0.00")
        assert next_day["today_lender_repayment_count"] == 0
        assert next_day["operating_expense_total"] == Decimal("495.00")
        assert next_day["lender_repayment_total"] == Decimal("7000.00")
        assert next_day["total_expense"] == Decimal("7495.00")

    def test_default_date_uses_ist_today(self):
        with patch("app.core.business_week.datetime") as mock_dt:
            mock_dt.now.return_value = datetime(2026, 12, 28, 18, 45, 0, tzinfo=timezone.utc)
            mock_dt.side_effect = lambda *a, **kw: datetime(*a, **kw)
            exp = ExpenseCreate(amount=Decimal("50.00"), note="Midnight snack")
            assert exp.date == date(2026, 12, 29)


class TestDashboardTodaysOperatingExpensesAndRollover:
    def test_dashboard_excludes_historical_and_lender_repayment_but_reduces_cash(self):
        entries = [
            {"id": str(uuid4()), "amount": 80.0, "note": "Historical item", "date": "2026-12-26", "category": "General"},
            {"id": str(uuid4()), "amount": 200.0, "note": "Today travel", "date": "2026-12-28", "category": "Travel / Petrol"},
            {"id": str(uuid4()), "amount": 1000.0, "note": "Today family repayment", "date": "2026-12-28", "category": "Lender Repayment"},
        ]
        settings_rows = [
            {"key": "opening_cash_balance", "value": "30000.00"},
            {"key": "opening_cash_date", "value": "2026-12-27"},
            {"key": "opening_cash_excluded_loan_tx_ids", "value": "[]"},
            {"key": "business_expenses", "value": json.dumps(entries)},
        ]
        db = _make_fake_db(settings_rows)
        invalidate_dashboard_cache()

        with patch("app.services.dashboard_service.get_ist_today", return_value=date(2026, 12, 28)):
            summary = DashboardService(db).get_summary(force_refresh=True)

        assert summary.business_date == "2026-12-28"
        assert summary.todays_operating_expenses == Decimal("200.00")
        assert summary.todays_operating_expenses_count == 1
        assert summary.todays_lender_repayments == Decimal("1000.00")
        assert summary.todays_lender_repayments_count == 1
        # Historical ₹80 stays in all-time totals, excluded from post-checkpoint cash
        assert summary.operating_expenses_total == Decimal("280.00")
        assert summary.lender_repayments_total == Decimal("1000.00")
        assert summary.total_expenses == Decimal("1280.00")
        assert summary.period_operating_expenses == Decimal("200.00")
        assert summary.period_lender_repayments == Decimal("1000.00")
        # Both today's operating expense (₹200) and lender repayment (₹1,000) reduce cash
        assert summary.available_cash == Decimal("28800.00")

    def test_dashboard_cache_auto_invalidates_across_ist_midnight(self):
        """
        Even within the 60-second TTL, crossing midnight IST must invalidate the
        cached DashboardResponse so todays_operating_expenses resets to ₹0.
        """
        class FakeRealDB:
            def __init__(self, settings_rows):
                self._settings_rows = settings_rows
                self.calls = 0

            def table(self, table_name):
                parent = self
                class _Q:
                    def select(self, *a, **kw): return self
                    def eq(self, *a, **kw): return self
                    def in_(self, *a, **kw): return self
                    def order(self, *a, **kw): return self
                    def range(self, *a, **kw): return self
                    def limit(self, *a, **kw): return self
                    def execute(self):
                        parent.calls += 1
                        if table_name == "expenses":
                            raise Exception("PGRST205: table 'public.expenses' not found")
                        if table_name == "settings":
                            return MagicMock(data=parent._settings_rows)
                        return MagicMock(data=[])
                return _Q()

        entries = [
            {"id": str(uuid4()), "amount": 200.0, "note": "Late night expense", "date": "2026-12-28", "category": "General"},
        ]
        settings_rows = [
            {"key": "opening_cash_balance", "value": "30000.00"},
            {"key": "opening_cash_date", "value": "2026-12-27"},
            {"key": "opening_cash_excluded_loan_tx_ids", "value": "[]"},
            {"key": "business_expenses", "value": json.dumps(entries)},
        ]
        db = FakeRealDB(settings_rows)
        invalidate_dashboard_cache()

        # 23:59:55 IST on 28 Dec 2026
        with patch("app.services.dashboard_service.get_ist_today", return_value=date(2026, 12, 28)), \
             patch("app.services.dashboard_service.time.time", return_value=1000.0):
            s1 = DashboardService(db).get_summary()
            assert s1.business_date == "2026-12-28"
            assert s1.todays_operating_expenses == Decimal("200.00")

        calls_after_first = db.calls

        # Same IST day, 10s later -> cache hit (0 new DB calls)
        with patch("app.services.dashboard_service.get_ist_today", return_value=date(2026, 12, 28)), \
             patch("app.services.dashboard_service.time.time", return_value=1010.0):
            s2 = DashboardService(db).get_summary()
            assert s2.todays_operating_expenses == Decimal("200.00")
            assert db.calls == calls_after_first

        # 10s later (still inside 60s TTL!), IST date rolled over to 29 Dec 2026 -> cache MUST miss & reset to ₹0!
        with patch("app.services.dashboard_service.get_ist_today", return_value=date(2026, 12, 29)), \
             patch("app.services.dashboard_service.time.time", return_value=1020.0):
            s3 = DashboardService(db).get_summary()
            assert s3.business_date == "2026-12-29"
            assert s3.todays_operating_expenses == Decimal("0.00")
            assert s3.todays_operating_expenses_count == 0
            assert s3.operating_expenses_total == Decimal("200.00")
            assert s3.available_cash == Decimal("29800.00")
            assert db.calls > calls_after_first

        invalidate_dashboard_cache()

    def test_update_expense_date_invalidates_dashboard_cache(self):
        exp_id = str(uuid4())
        store = [{"id": exp_id, "amount": 150.0, "note": "Printing", "date": "2026-12-28", "category": "Printing / Paper"}]
        db = _make_fake_db([{"key": "business_expenses", "value": json.dumps(store)}])
        svc = ExpenseService(db)
        svc._load_expenses_from_settings = lambda: list(store)
        def _save(new_list):
            store.clear()
            store.extend(new_list)
        svc._save_expenses_to_settings = _save

        with patch("app.services.expense_service._invalidate_dashboard_cache") as mock_inv:
            updated = svc.update_expense(exp_id, ExpenseUpdate(date=date(2026, 12, 27)))
            assert updated["date"] == "2026-12-27"
            mock_inv.assert_called_once()

        summary = svc.get_summary(target_date=date(2026, 12, 28))
        assert summary["today_operating_expense"] == Decimal("0.00")
        assert summary["operating_expense_total"] == Decimal("150.00")
