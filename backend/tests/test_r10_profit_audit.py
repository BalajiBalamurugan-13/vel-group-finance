"""
VEL Finance — Requirement 10 Tests: Member-Wise Recovered Profit Audit
=======================================================================
Synthetic tests only (no production IDs, amounts, or credentials).
Covers:
- Multiple schemes (no hardcoded ₹3,680)
- Group weekly installment override preserves original contractual profit
- Unpaid, principal-only, partially recovered (₹12,000 -> ₹10,000 prin + ₹2,000 profit + ₹1,680 rem), settled
- Valid early closure
- Loan renewals (strictly per loan_cycle_id, no double-counting)
- Payment reversal
- Overpayment anomaly capping & non-offsetting across cycles
- Chronological principal-first date-range allocation (never resets principal at from_date)
- Operating expenses vs Lender Repayments vs Note Costs separation
- Settled loans subset accounting (completed groups + active groups)
"""
from datetime import date
from decimal import Decimal
import json
from unittest.mock import MagicMock

from app.services.profit_service import ProfitService, compute_cycle_profit_metrics


def _build_mock_db(groups, members, cycles, collections, expenses=None, loan_txs=None, investments=None):
    db = MagicMock()
    settings_rows = []
    if expenses is not None:
        settings_rows.append({"key": "business_expenses", "value": json.dumps(expenses)})

    def table_router(name):
        t = MagicMock()
        q = MagicMock()
        t.select.return_value = q
        q.select.return_value = q
        q.eq.return_value = q
        q.in_.return_value = q
        q.order.return_value = q
        q.range.return_value = q
        q.limit.return_value = q

        if name == "expenses":
            q.execute.side_effect = Exception("PGRST205: table 'public.expenses' not found")
        elif name == "settings":
            q.execute.return_value = MagicMock(data=settings_rows)
        elif name == "groups":
            q.execute.return_value = MagicMock(data=groups)
        elif name == "members":
            q.execute.return_value = MagicMock(data=members)
        elif name == "loan_cycles":
            q.execute.return_value = MagicMock(data=cycles)
        elif name == "collections":
            q.execute.return_value = MagicMock(data=collections)
        elif name == "loan_transactions":
            q.execute.return_value = MagicMock(data=loan_txs or [])
        elif name == "investments":
            q.execute.return_value = MagicMock(data=investments or [])
        else:
            q.execute.return_value = MagicMock(data=[])
        return t

    db.table.side_effect = table_router
    return db


class TestComputeCycleProfitMetrics:
    def test_principal_first_partial_recovery(self):
        m = compute_cycle_profit_metrics(
            scheme_principal=Decimal("10000.00"),
            contractual_repayment=Decimal("13680.00"),
            actual_paid=Decimal("12000.00"),
            cycle_status="Active",
        )
        assert m["principal_recovered"] == Decimal("10000.00")
        assert m["agreed_profit"] == Decimal("3680.00")
        assert m["recovered_profit"] == Decimal("2000.00")
        assert m["remaining_profit"] == Decimal("1680.00")
        assert m["is_fully_settled"] is False
        assert m["has_overpayment_anomaly"] is False

    def test_unpaid_principal_only_and_settled(self):
        unpaid = compute_cycle_profit_metrics(Decimal("5000.00"), Decimal("6840.00"), Decimal("0.00"), "Active")
        assert unpaid["principal_recovered"] == Decimal("0.00")
        assert unpaid["recovered_profit"] == Decimal("0.00")
        assert unpaid["remaining_profit"] == Decimal("1840.00")

        prin_only = compute_cycle_profit_metrics(Decimal("20000.00"), Decimal("27000.00"), Decimal("15000.00"), "Active")
        assert prin_only["principal_recovered"] == Decimal("15000.00")
        assert prin_only["recovered_profit"] == Decimal("0.00")
        assert prin_only["remaining_profit"] == Decimal("7000.00")

        settled = compute_cycle_profit_metrics(Decimal("5000.00"), Decimal("6840.00"), Decimal("6840.00"), "Completed")
        assert settled["principal_recovered"] == Decimal("5000.00")
        assert settled["recovered_profit"] == Decimal("1840.00")
        assert settled["remaining_profit"] == Decimal("0.00")
        assert settled["is_fully_settled"] is True

    def test_early_closure_counts_as_settled(self):
        m = compute_cycle_profit_metrics(
            Decimal("10000.00"), Decimal("13680.00"), Decimal("13680.00"),
            cycle_status="Completed", member_status="Closed",
        )
        assert m["is_fully_settled"] is True
        assert m["is_early_closure"] is True
        assert m["recovered_profit"] == Decimal("3680.00")

    def test_overpayment_capped_and_flagged(self):
        m = compute_cycle_profit_metrics(Decimal("10000.00"), Decimal("13680.00"), Decimal("14000.00"), "Completed")
        assert m["principal_recovered"] == Decimal("10000.00")
        assert m["recovered_profit"] == Decimal("3680.00")
        assert m["remaining_profit"] == Decimal("0.00")
        assert m["overpayment_amount"] == Decimal("320.00")
        assert m["has_overpayment_anomaly"] is True

    def test_chronological_date_filter_never_resets_principal(self):
        entries = [
            {"id": "c1", "amount_paid": "8000.00", "payment_date": "2026-11-01", "created_at": "2026-11-01T10:00:00Z"},
            {"id": "c2", "amount_paid": "4000.00", "payment_date": "2026-11-15", "created_at": "2026-11-15T10:00:00Z"},
            {"id": "c3", "amount_paid": "1680.00", "payment_date": "2026-12-01", "created_at": "2026-12-01T10:00:00Z"},
        ]
        # Window covers only payment 2 (₹4,000): first ₹2,000 finishes principal, next ₹2,000 is profit
        m_mid = compute_cycle_profit_metrics(
            Decimal("10000.00"), Decimal("13680.00"), Decimal("13680.00"),
            cycle_status="Completed", paid_entries=entries,
            from_date_str="2026-11-15", to_date_str="2026-11-30",
        )
        assert m_mid["period_paid"] == Decimal("4000.00")
        assert m_mid["period_principal_recovered"] == Decimal("2000.00")
        assert m_mid["period_recovered_profit"] == Decimal("2000.00")

        # Window covers only payment 3 (₹1,680): principal already done -> 100% profit!
        m_end = compute_cycle_profit_metrics(
            Decimal("10000.00"), Decimal("13680.00"), Decimal("13680.00"),
            cycle_status="Completed", paid_entries=entries,
            from_date_str="2026-12-01", to_date_str="2026-12-31",
        )
        assert m_end["period_paid"] == Decimal("1680.00")
        assert m_end["period_principal_recovered"] == Decimal("0.00")
        assert m_end["period_recovered_profit"] == Decimal("1680.00")


class TestProfitServiceIntegration:
    def test_summary_and_audit_override_renewal_expenses_note_costs_and_anomaly(self):
        sc_10k = {"scheme_name": "Synth 10K", "loan_amount": "10000.00", "weekly_installment": "760.00", "total_weeks": 18}
        sc_5k = {"scheme_name": "Synth 5K", "loan_amount": "5000.00", "weekly_installment": "380.00", "total_weeks": 18}

        groups = [
            {"id": "g-comp", "group_code": "SG-1", "group_name": "Done Group", "location": "Loc A", "status": "Completed", "weekly_installment": "1000.00"},
            {"id": "g-act", "group_code": "SG-2", "group_name": "Active Group", "location": "Loc B", "status": "Active", "weekly_installment": None},
        ]
        members = [
            {"id": "m-1", "member_code": "SM-1", "member_name": "Member One", "group_id": "g-comp", "status": "Completed"},
            {"id": "m-2", "member_code": "SM-2", "member_name": "Member Two", "group_id": "g-act", "status": "Closed"},
            {"id": "m-3", "member_code": "SM-3", "member_name": "Member Three", "group_id": "g-act", "status": "Active"},
            {"id": "m-4", "member_code": "SM-4", "member_name": "Member Four", "group_id": "g-act", "status": "Active"},
        ]
        cycles = [
            # m-1 in Completed group with ₹1,000 override -> agreed profit STILL ₹3,680; overpaid ₹320 anomaly!
            {"id": "c-1", "cycle_code": "SC-1", "cycle_number": 1, "member_id": "m-1", "group_id": "g-comp", "status": "Completed", "scheme": sc_10k},
            # m-2 valid early closure in still-Active group -> settled!
            {"id": "c-2", "cycle_code": "SC-2", "cycle_number": 1, "member_id": "m-2", "group_id": "g-act", "status": "Completed", "scheme": sc_5k},
            # m-3 renewal: Cycle 1 completed + Cycle 2 active partial profit (must NOT double count!)
            {"id": "c-3a", "cycle_code": "SC-3A", "cycle_number": 1, "member_id": "m-3", "group_id": "g-comp", "status": "Completed", "scheme": sc_10k},
            {"id": "c-3b", "cycle_code": "SC-3B", "cycle_number": 2, "member_id": "m-3", "group_id": "g-act", "status": "Active", "scheme": sc_10k},
            # m-4 active principal-only stage
            {"id": "c-4", "cycle_code": "SC-4", "cycle_number": 1, "member_id": "m-4", "group_id": "g-act", "status": "Active", "scheme": sc_5k},
        ]
        collections = [
            {"id": "p1", "loan_cycle_id": "c-1", "amount_paid": "14000.00", "payment_date": "2026-11-01", "payment_status": "Paid"},
            {"id": "p2", "loan_cycle_id": "c-2", "amount_paid": "6840.00", "payment_date": "2026-11-05", "payment_status": "Paid"},
            {"id": "p3a", "loan_cycle_id": "c-3a", "amount_paid": "13680.00", "payment_date": "2026-11-10", "payment_status": "Paid"},
            {"id": "p3b", "loan_cycle_id": "c-3b", "amount_paid": "12000.00", "payment_date": "2026-12-01", "payment_status": "Paid"},
            {"id": "p4", "loan_cycle_id": "c-4", "amount_paid": "3000.00", "payment_date": "2026-12-05", "payment_status": "Paid"},
        ]
        expenses = [
            {"id": "e1", "amount": 250.0, "note": "Tea", "date": "2026-12-05", "category": "General"},
            {"id": "e2", "amount": 5000.0, "note": "Family debt repayment", "date": "2026-12-06", "category": "Lender Repayment"},
        ]
        loan_txs = [{"id": "t1", "note_cost": "100.00"}, {"id": "t2", "note_cost": "100.00"}]

        db = _build_mock_db(groups, members, cycles, collections, expenses=expenses, loan_txs=loan_txs)
        svc = ProfitService(db)

        summary = svc.get_profit_summary()
        # Principal: 10k + 5k + 10k + 10k + 5k = 40,000
        assert summary.total_loan_capital_deployed == Decimal("40000.00")
        # Agreed profit: 3680 + 1840 + 3680 + 3680 + 1840 = 14,720 (override ignored!)
        assert summary.total_contractual_profit == Decimal("14720.00")
        # Recovered profit: 3680 (capped!) + 1840 + 3680 + 2000 + 0 = 11,200
        assert summary.total_recovered_profit == Decimal("11200.00")
        assert summary.remaining_potential_profit == Decimal("3520.00")
        # Subset: 3 settled cycles (2 in completed group: 7360; 1 early-closure in active group: 1840)
        assert summary.settled_loans_count == 3
        assert summary.settled_loans_profit == Decimal("9200.00")
        assert summary.settled_completed_groups_count == 2
        assert summary.settled_completed_groups_profit == Decimal("7360.00")
        assert summary.settled_active_groups_count == 1
        assert summary.settled_active_groups_profit == Decimal("1840.00")
        assert summary.active_partial_profit_count == 1
        assert summary.active_partial_profit == Decimal("2000.00")
        assert summary.active_principal_only_count == 1
        # Overpayment anomaly flagged separately, never inflates recovered profit
        assert summary.overpayment_anomaly_count == 1
        assert summary.total_overpayment_anomaly == Decimal("320.00")
        # Operating expense deducts ₹250; Lender Repayment ₹5,000 is separate; note cost ₹200 separate
        assert summary.operating_expenses_total == Decimal("250.00")
        assert summary.lender_repayments_total == Decimal("5000.00")
        assert summary.recovered_profit_after_operating_expenses == Decimal("10950.00")
        assert summary.total_note_cost == Decimal("200.00")

        # Audit endpoint check + reversal simulation
        audit = svc.get_profit_audit(status_filter="anomaly")
        assert audit.total_cycles == 1
        assert audit.items[0].loan_cycle_id == "c-1"
        assert audit.items[0].overpayment_amount == Decimal("320.00")

        # Reverse payment on c-3b from 12,000 -> 10,760
        collections[3]["amount_paid"] = "10760.00"
        summary_rev = svc.get_profit_summary()
        assert summary_rev.total_recovered_profit == Decimal("9960.00")
        assert summary_rev.remaining_potential_profit == Decimal("4760.00")
