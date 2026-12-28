"""
VEL Finance — Requirement 8 Financial Accuracy Regression Tests
================================================================
Strictly synthetic fixtures (zero production UUIDs, IDs, amounts, or PII).
Covers:
  1. Non-unique repeated-timestamp pagination (>1,000 rows sharing identical created_at)
  2. Mixed Completed + Active + unpaid-new-Active groups in CollectionService.get_weekly_summary()
  3. Renewal scenario (Cycle 1 Completed + Cycle 2 Active for same member)
  4. Cross-worker override freshness (no stale process-local cache)
  5. Strictly read-only InvestmentService.get_investments() (zero writes / no hardcoded fallbacks)
  6. Fail loudly on DB errors (LoanRiskService, ProfitService, GroupService)
  7. Group total_collected & Member completion_percentage detail fields
  8. ProfitService no Week 1 initial-investment double-count
  9. Draft Migration 009 cross-cycle & status-change overpayment guard check
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.core.finance_calc import get_effective_weekly_installment, load_overrides
from app.services.collection_service import CollectionService
from app.services.dashboard_service import DashboardService
from app.services.group_service import GroupService
from app.services.investment_service import InvestmentService
from app.services.loan_risk_service import LoanRiskService
from app.services.member_service import MemberService
from app.services.profit_service import ProfitService


class _Query:
    def __init__(self, table_name: str, rows: list[dict], db: "_DB", fail_tables: set[str]):
        self._table = table_name
        self._rows = rows
        self._db = db
        self._fail_tables = fail_tables
        self._eq = []
        self._in = []
        self._like = []
        self._order = []
        self._range = None
        self._limit = None

    def select(self, *_a, **_kw):
        return self

    def eq(self, col, val):
        self._eq.append((col, val))
        return self

    def in_(self, col, vals):
        self._in.append((col, {str(v) for v in vals}))
        return self

    def like(self, col, pattern):
        self._like.append((col, pattern))
        return self

    def ilike(self, col, pattern):
        self._like.append((col, pattern.lower()))
        return self

    def order(self, col, desc=False):
        self._order.append((col, desc))
        return self

    def range(self, s, e):
        self._range = (s, e)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def insert(self, payload):
        self._db.writes.append(("insert", self._table, payload))
        return self

    def update(self, payload):
        self._db.writes.append(("update", self._table, payload))
        return self

    def upsert(self, payload):
        self._db.writes.append(("upsert", self._table, payload))
        return self

    def delete(self):
        self._db.writes.append(("delete", self._table, None))
        return self

    def execute(self):
        if self._table in self._fail_tables:
            raise RuntimeError(f"Simulated DB failure on {self._table}")
        data = [dict(r) for r in self._rows]
        for c, v in self._eq:
            data = [r for r in data if str(r.get(c)) == str(v)]
        for c, vals in self._in:
            data = [r for r in data if str(r.get(c)) in vals]
        for c, pat in self._like:
            needle = pat.replace("%", "")
            if pat.endswith("%") and not pat.startswith("%"):
                data = [r for r in data if str(r.get(c) or "").startswith(needle)]
            else:
                data = [r for r in data if needle.lower() in str(r.get(c) or "").lower()]
        for col, desc in reversed(self._order):
            if col == "created_at":
                # Simulate PostgREST unstable tie ordering if a caller forgets unique `id`
                data.sort(key=lambda r: (str(r.get(col) or ""), hash(str(r.get("id") or "")) if not desc else 0), reverse=desc)
            else:
                data.sort(key=lambda r: str(r.get(col) or ""), reverse=desc)
        if self._range is not None:
            s, e = self._range
            data = data[s : min(e + 1, s + 1000)]
        else:
            data = data[:1000]
        if self._limit is not None:
            data = data[: self._limit]
        return MagicMock(data=data)


class _DB:
    def __init__(self, tables: dict[str, list[dict]], fail_tables: set[str] | None = None):
        self.tables = tables
        self.fail_tables = fail_tables or set()
        self.writes: list[tuple] = []

    def table(self, name: str):
        return _Query(name, self.tables.get(name, []), self, self.fail_tables)


SCHEME = {
    "id": "sc-1",
    "scheme_name": "Synth 10k",
    "loan_amount": "10000.00",
    "note_cost": "100.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "status": "Active",
}


def test_pagination_with_identical_created_at_timestamps_exact_totals():
    same_ts = "2026-11-01T10:00:00+00:00"
    gid = "00000000-0000-0000-0000-00000000a001"
    group = {"id": gid, "group_code": "GRP-S1", "group_name": "Synth Group", "location": "Loc", "start_date": "2026-08-09", "status": "Active", "scheme_id": "sc-1", "scheme": SCHEME, "weekly_installment": "760.00"}
    members = []
    cycles = []
    colls = []
    for i in range(105):
        mid = f"00000000-0000-0000-0001-{i:012d}"
        cid = f"00000000-0000-0000-0002-{i:012d}"
        members.append({"id": mid, "member_code": f"M-{i:04d}", "member_name": f"Mem {i}", "group_id": gid, "phone_number": "9000000000", "address": "Addr", "status": "Active", "joined_week": 1, "created_at": same_ts, "updated_at": same_ts, "group": group})
        cycles.append({"id": cid, "member_id": mid, "group_id": gid, "scheme_id": "sc-1", "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "created_at": same_ts, "scheme": SCHEME})
        # 10 receipts each = 1,050 rows ALL sharing identical created_at!
        for wk in range(1, 11):
            colls.append({
                "id": f"col-{i:04d}-{wk:02d}",
                "loan_cycle_id": cid,
                "member_id": mid,
                "group_id": gid,
                "week_number": wk,
                "amount_paid": "760.00",
                "payment_date": "2026-10-04",
                "payment_status": "Paid",
                "created_at": same_ts,
            })

    db = _DB({
        "settings": [],
        "groups": [group],
        "members": members,
        "loan_cycles": cycles,
        "collections": colls,
        "investments": [],
        "loan_transactions": [],
    })

    expected_paid = Decimal("1050") * Decimal("760.00")
    expected_outstanding = Decimal("105") * Decimal("13680.00") - expected_paid

    mems = MemberService(db).get_members()
    assert sum((Decimal(str(m["total_paid_amount"])) for m in mems), Decimal("0.00")) == expected_paid
    assert sum((Decimal(str(m["outstanding_amount"])) for m in mems), Decimal("0.00")) == expected_outstanding

    prof = ProfitService(db).get_profit_summary()
    assert prof.total_actual_collections == expected_paid
    assert prof.total_outstanding == expected_outstanding

    wk_s = CollectionService(db).get_weekly_summary()
    assert wk_s["full_cycle_collected"] == expected_paid
    assert wk_s["full_cycle_pending"] == expected_outstanding

    lr = LoanRiskService(db).get_loan_risk_analysis(as_of_date=date(2026, 12, 28))
    assert lr.total_outstanding_amount == expected_outstanding

    grps = GroupService(db).get_groups()
    assert grps[0]["total_collected"] == expected_paid


def test_mixed_group_excludes_completed_members_and_does_not_mask_unpaid_new_member():
    group = {"id": "g-mix", "group_code": "GRP-M1", "group_name": "Mixed", "location": "Loc", "start_date": "2026-08-09", "status": "Active", "scheme_id": "sc-1", "scheme": SCHEME, "weekly_installment": "760.00"}
    members = [
        {"id": "m-act-paid", "group_id": "g-mix", "status": "Active"},
        {"id": "m-act-new", "group_id": "g-mix", "status": "Active"},   # 0 payments yet!
        {"id": "m-comp", "group_id": "g-mix", "status": "Completed"},   # Fully paid 13,680!
    ]
    cycles = [
        {"id": "c-act-paid", "member_id": "m-act-paid", "group_id": "g-mix", "status": "Active", "scheme": SCHEME},
        {"id": "c-act-new", "member_id": "m-act-new", "group_id": "g-mix", "status": "Active", "scheme": SCHEME},
        {"id": "c-comp", "member_id": "m-comp", "group_id": "g-mix", "status": "Completed", "scheme": SCHEME},
    ]
    colls = [
        {"id": "p-1", "group_id": "g-mix", "member_id": "m-act-paid", "loan_cycle_id": "c-act-paid", "amount_paid": "760.00", "week_number": 1, "payment_date": "2026-08-09", "payment_status": "Paid"},
        {"id": "p-2", "group_id": "g-mix", "member_id": "m-comp", "loan_cycle_id": "c-comp", "amount_paid": "13680.00", "week_number": 1, "payment_date": "2026-08-09", "payment_status": "Paid"},
    ]
    db = _DB({"settings": [], "groups": [group], "members": members, "loan_cycles": cycles, "collections": colls})
    wk = CollectionService(db).get_weekly_summary()

    # Strictly Active members only (2 * 13680 = 27360; paid = 760; pending = 26600)
    assert wk["full_cycle_expected"] == Decimal("27360.00")
    assert wk["full_cycle_collected"] == Decimal("760.00")
    assert wk["full_cycle_pending"] == Decimal("26600.00")
    # Weekly expected MUST include BOTH active members (760 + 760 = 1520); completed member must NOT mask m-act-new!
    assert wk["total_expected"] == Decimal("1520.00")


def test_renewal_cycle_scoping_prevents_cycle1_bleeding_into_cycle2():
    mid = "00000000-0000-0000-0000-000000000111"
    group = {"id": "g-ren", "group_code": "GRP-R1", "group_name": "Renewal", "location": "Loc", "start_date": "2026-08-09", "status": "Active", "scheme_id": "sc-1", "scheme": SCHEME, "weekly_installment": "760.00"}
    member = {"id": mid, "member_code": "M-R1", "member_name": "Renewed Cust", "group_id": "g-ren", "phone_number": "9000000000", "address": "Addr", "status": "Active", "joined_week": 1, "created_at": "2026-08-09", "updated_at": "2026-12-01", "group": group}
    cycles = [
        {"id": "c-1", "member_id": mid, "group_id": "g-ren", "scheme_id": "sc-1", "cycle_number": 1, "status": "Completed", "start_date": "2026-08-09", "scheme": SCHEME},
        {"id": "c-2", "member_id": mid, "group_id": "g-ren", "scheme_id": "sc-1", "cycle_number": 2, "status": "Active", "start_date": "2026-12-20", "scheme": SCHEME},
    ]
    colls = [
        # Cycle 1 fully paid (13,680)
        {"id": "col-c1", "loan_cycle_id": "c-1", "member_id": mid, "group_id": "g-ren", "amount_paid": "13680.00", "week_number": 1, "payment_date": "2026-10-01", "payment_status": "Paid"},
        # Cycle 2 has only 1 payment (760)
        {"id": "col-c2", "loan_cycle_id": "c-2", "member_id": mid, "group_id": "g-ren", "amount_paid": "760.00", "week_number": 1, "payment_date": "2026-12-20", "payment_status": "Paid"},
    ]
    db = _DB({
        "settings": [], "groups": [group], "members": [member], "loan_cycles": cycles,
        "collections": colls, "investments": [], "loan_transactions": [],
    })

    ms = MemberService(db)
    listed = ms.get_members()
    assert listed[0]["total_paid_amount"] == 760.0
    assert listed[0]["outstanding_amount"] == 12920.0
    assert listed[0]["completion_percentage"] == round(760.0 / 13680.0 * 100, 2)

    single = ms.get_member_by_id(UUID(mid))
    assert single["total_paid_amount"] == 760.0
    assert single["outstanding_amount"] == 12920.0
    assert single["completion_percentage"] == round(760.0 / 13680.0 * 100, 2)

    dash = DashboardService(db).get_summary(force_refresh=True)
    assert dash.total_outstanding == Decimal("12920.00")
    assert dash.weekly_expected == Decimal("760.00")

    wk = CollectionService(db).get_weekly_summary()
    assert wk["full_cycle_collected"] == Decimal("760.00")
    assert wk["full_cycle_pending"] == Decimal("12920.00")


def test_cross_worker_override_reads_fresh_without_stale_cache():
    db = _DB({"settings": [{"key": "group_weekly_installment:g-ov", "value": "760.00"}]})
    assert load_overrides(db)["g-ov"] == Decimal("760.00")
    # Simulate another worker updating the override directly in Supabase
    db.tables["settings"][0]["value"] = "1000.00"
    assert get_effective_weekly_installment({"id": "g-ov"}, SCHEME, db=db) == Decimal("1000.00")


def test_investment_service_get_is_strictly_read_only():
    group_addl = {"id": "g-addl", "group_code": "GRP-A1", "group_name": "Addl", "start_date": "2026-09-20", "funding_source": "Additional Investment", "scheme": SCHEME}
    db = _DB({
        "investments": [{"id": "inv-1", "investment_type": "Initial", "amount": "630000.00", "investment_date": "2026-08-09", "created_at": "2026-08-09"}],
        "groups": [group_addl],
        "members": [{"id": "m-1", "group_id": "g-addl", "status": "Active"}],
    })
    rows = InvestmentService(db).get_investments()
    assert len(rows) == 1
    assert rows[0]["amount"] == Decimal("630000.00")
    assert db.writes == []


def test_profit_weekly_does_not_double_count_initial_investment():
    db = _DB({
        "settings": [],
        "investments": [{"id": "inv-init", "investment_type": "Initial", "amount": "50000.00", "investment_date": "2026-08-16", "created_at": "2026-08-16"}],  # BW 2!
        "groups": [],
        "members": [],
        "loan_cycles": [],
        "collections": [],
    })
    weeks = ProfitService(db).get_weekly_breakdown(max_weeks=2)
    assert weeks[0].initial_investment == Decimal("0.00")      # BW 1 must NOT copy BW 2
    assert weeks[1].initial_investment == Decimal("50000.00")  # BW 2 only


def test_failed_reads_raise_instead_of_silent_zeros():
    m = {"id": "m-1", "member_name": "Test", "group_id": "g-1", "status": "Active", "group": {"id": "g-1", "group_name": "G", "location": "L", "start_date": "2026-08-09", "scheme": SCHEME}}
    db_lr = _DB({"settings": [], "members": [m], "loan_cycles": [{"id": "c-1", "member_id": "m-1", "group_id": "g-1", "status": "Active"}], "collections": []}, fail_tables={"collections"})
    with pytest.raises(HTTPException) as exc:
        LoanRiskService(db_lr).get_loan_risk_analysis()
    assert exc.value.status_code == 500

    db_pr = _DB({"settings": [], "investments": [], "groups": []}, fail_tables={"groups"})
    with pytest.raises(HTTPException) as exc2:
        ProfitService(db_pr).get_profit_summary()
    assert exc2.value.status_code == 500


def test_migration_009_prevents_cross_cycle_overpayment_bypass():
    sql = Path("backend/../supabase/migrations/009_fix_early_closure_contractual_repayment.sql").read_text(encoding="utf-8")
    assert "NEW.loan_cycle_id = OLD.loan_cycle_id" in sql
    assert "OLD.payment_status = 'Paid'" in sql
    assert "NEW.amount_paid <= OLD.amount_paid" in sql
