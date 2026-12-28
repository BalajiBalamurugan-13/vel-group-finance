"""
VEL Finance — Cross-Module Count Consistency Regression Tests
=============================================================
Strictly synthetic fixtures (zero production UUIDs, group codes, or PII).
Verifies separation & reconciliation across Dashboard, Groups, Members,
Collections Preview, Loan Risk, and Profit (including weekly breakdown
historical creation counts & pagination > 1,000 rows).
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from app.services.collection_service import CollectionService
from app.services.dashboard_service import DashboardService
from app.services.group_service import GroupService
from app.services.loan_risk_service import LoanRiskService
from app.services.member_service import MemberService
from app.services.profit_service import ProfitService


SCHEME_10K = {
    "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    "scheme_name": "Synth 10k/18w",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "note_cost": "100.00",
}


class _Table:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def select(self, *_a, **_kw):
        return _Query(self._rows)


class _Query:
    def __init__(self, rows: list[dict]):
        self._rows = rows
        self._eq = []
        self._in = []
        self._order = None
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

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def range(self, s, e):
        self._range = (s, e)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        data = [dict(r) for r in self._rows]
        for c, v in self._eq:
            data = [r for r in data if str(r.get(c)) == str(v)]
        for c, vals in self._in:
            data = [r for r in data if str(r.get(c)) in vals]
        if self._order:
            c, d = self._order
            data.sort(key=lambda r: str(r.get(c, "")), reverse=d)
        if self._range is not None:
            s, e = self._range
            data = data[s : min(e + 1, s + 1000)]
        else:
            data = data[:1000]
        if self._limit is not None:
            data = data[: self._limit]
        return MagicMock(data=data)


class _DB:
    def __init__(self, tables: dict[str, list[dict]]):
        self._tables = {k: _Table(v) for k, v in tables.items()}

    def table(self, name: str):
        return self._tables.setdefault(name, _Table([]))


def _seed_portfolio():
    # Group 1 (Completed): 2 Completed + 1 Closed (all 3 settled at 13,680)
    g1_id = "10000000-0000-0000-0000-000000000001"
    # Group 2 (Active, overdue past 18 wks): 1 Completed + 1 Active owing ₹760
    g2_id = "10000000-0000-0000-0000-000000000002"
    # Group 3 (Active, normal): 2 Active owing ₹6,080 each
    g3_id = "10000000-0000-0000-0000-000000000003"

    m_specs = [
        ("20000000-0000-0000-0000-000000000001", g1_id, "Completed", 18),
        ("20000000-0000-0000-0000-000000000002", g1_id, "Completed", 18),
        ("20000000-0000-0000-0000-000000000003", g1_id, "Closed", 18),
        ("20000000-0000-0000-0000-000000000004", g2_id, "Completed", 18),
        ("20000000-0000-0000-0000-000000000005", g2_id, "Active", 17),
        ("20000000-0000-0000-0000-000000000006", g3_id, "Active", 10),
        ("20000000-0000-0000-0000-000000000007", g3_id, "Active", 10),
    ]
    g_raw = [
        (g1_id, "GRP-S001", "LocA", "Completed", "2026-08-09"),
        (g2_id, "GRP-S002", "LocA", "Active", "2026-08-16"),
        (g3_id, "GRP-S003", "LocB", "Active", "2026-10-18"),
    ]
    members, cycles, colls = [], [], []
    members_by_g = {g1_id: [], g2_id: [], g3_id: []}
    for mid, gid, st, paid_wks in m_specs:
        cid = f"c-{mid}"
        g_info = next(x for x in g_raw if x[0] == gid)
        g_obj = {
            "id": gid,
            "group_code": g_info[1],
            "group_name": f"Synth {g_info[1]}",
            "location": g_info[2],
            "status": g_info[3],
            "start_date": g_info[4],
            "weekly_installment": "760.00",
            "scheme_id": SCHEME_10K["id"],
            "scheme": dict(SCHEME_10K),
        }
        mem = {
            "id": mid,
            "member_code": f"M-{mid}",
            "member_name": f"Member {mid}",
            "group_id": gid,
            "status": st,
            "joined_week": 1,
            "created_at": f"{g_info[4]}T00:00:00+00:00",
            "group": g_obj,
        }
        members.append(mem)
        members_by_g[gid].append({"id": mid, "status": st})
        cycles.append({
            "id": cid,
            "member_id": mid,
            "group_id": gid,
            "scheme_id": SCHEME_10K["id"],
            "cycle_number": 1,
            "status": "Active" if st == "Active" else "Completed",
            "start_date": g_info[4],
            "scheme": dict(SCHEME_10K),
        })
        for w in range(1, paid_wks + 1):
            colls.append({
                "id": f"col-{mid}-{w:02d}",
                "loan_cycle_id": cid,
                "member_id": mid,
                "group_id": gid,
                "week_number": w,
                "payment_date": "2026-12-20",
                "amount_paid": "760.00",
                "payment_status": "Paid",
            })

    groups = []
    for gid, code, loc, st, sd in g_raw:
        groups.append({
            "id": gid,
            "group_code": code,
            "group_name": f"Synth {code}",
            "location": loc,
            "status": st,
            "start_date": sd,
            "weekly_installment": "760.00",
            "scheme_id": SCHEME_10K["id"],
            "scheme": dict(SCHEME_10K),
            "members": members_by_g[gid],
        })

    return _DB({
        "schemes": [dict(SCHEME_10K)],
        "groups": groups,
        "members": members,
        "loan_cycles": cycles,
        "collections": colls,
        "investments": [],
        "loan_transactions": [],
        "settings": [],
    })


def test_counts_reconcile_across_all_services_and_overdue_group_stays_active():
    db = _seed_portfolio()

    dash = DashboardService(db).get_summary(force_refresh=True)
    assert dash.total_groups == 3
    assert dash.active_groups == 2          # excludes Completed g1; keeps overdue g2!
    assert dash.total_members == 7
    assert dash.active_members == 3         # m5, m6, m7 only!
    assert sum(l.active_groups for l in dash.groups_by_location) == 2
    assert sum(l.active_members for l in dash.groups_by_location) == 3

    grps = GroupService(db).get_groups()
    assert len(grps) == 3
    assert sum(1 for g in grps if g["status"] == "Active") == 2
    assert sum(g["member_count"] for g in grps if g["status"] == "Active") == 3
    g1 = next(g for g in grps if g["group_code"] == "GRP-S001")
    g2 = next(g for g in grps if g["group_code"] == "GRP-S002")
    assert g1["member_count"] == 0          # Completed group has 0 Active members
    assert g2["member_count"] == 1          # Overdue group keeps its 1 Active member

    mems = MemberService(db).get_members()
    assert len(mems) == 7
    assert sum(1 for m in mems if m["status"] == "Active") == 3
    assert sum(1 for m in mems if m["status"] == "Completed") == 3
    assert sum(1 for m in mems if m["status"] == "Closed") == 1

    preview = CollectionService(db).preview_whole_week_collections(payment_date=date(2026, 12, 27))
    assert len(preview["groups"]) == 2
    assert preview["total_active_members"] == 3
    assert preview["eligible_members_count"] == 3
    assert preview["total_pending_amount"] == Decimal("2280.00")  # 3 × 760

    risk = LoanRiskService(db).get_loan_risk_analysis(as_of_date=date(2026, 12, 27))
    assert risk.total_members_analyzed == 3
    assert {m.group_code for m in risk.members} == {"GRP-S002", "GRP-S003"}

    prof = ProfitService(db).get_profit_summary()
    assert prof.total_groups_count == 3
    assert prof.total_members_count == 7
    assert prof.active_loan_cycles_count == 3
    assert prof.total_outstanding == dash.total_outstanding

    # Weekly breakdown historical groups_created MUST preserve original member counts & capital
    # (NOT drop to 0 when historical groups/members complete or close!)
    wb = ProfitService(db).get_weekly_breakdown(max_weeks=21)
    gc = [g for w in wb for g in w.groups_created]
    assert len(gc) == 3
    gc_by_code = {g.group_code: g for g in gc}
    assert gc_by_code["GRP-S001"].member_count == 3
    assert gc_by_code["GRP-S001"].loan_capital == Decimal("30000.00")
    assert gc_by_code["GRP-S002"].member_count == 2
    assert gc_by_code["GRP-S002"].loan_capital == Decimal("20000.00")
    assert gc_by_code["GRP-S003"].member_count == 2
    assert gc_by_code["GRP-S003"].loan_capital == Decimal("20000.00")
    assert sum(g.member_count for g in gc) == 7
    assert sum(g.loan_capital for g in gc) == Decimal("70000.00")


def test_dashboard_and_profit_do_not_truncate_over_1000_collections():
    # 1,200 Paid collection rows across 100 active cycles (> PostgREST 1,000-row cap)
    members, cycles, colls = [], [], []
    gid = "10000000-0000-0000-0000-000000000099"
    group = {
        "id": gid,
        "group_code": "GRP-S099",
        "group_name": "Synth Big",
        "location": "LocZ",
        "status": "Active",
        "start_date": "2026-08-09",
        "weekly_installment": "760.00",
        "scheme_id": SCHEME_10K["id"],
        "scheme": dict(SCHEME_10K),
    }
    for i in range(100):
        mid = f"m-{i:03d}"
        cid = f"c-{i:03d}"
        members.append({"id": mid, "group_id": gid, "status": "Active"})
        cycles.append({
            "id": cid,
            "member_id": mid,
            "group_id": gid,
            "scheme_id": SCHEME_10K["id"],
            "status": "Active",
            "scheme": dict(SCHEME_10K),
        })
        for w in range(1, 13):  # 100 × 12 = 1,200 rows
            colls.append({
                "id": f"col-{i:03d}-{w:02d}",
                "loan_cycle_id": cid,
                "member_id": mid,
                "group_id": gid,
                "week_number": w,
                "payment_date": "2026-12-20",
                "amount_paid": "760.00",
                "payment_status": "Paid",
            })

    db = _DB({
        "schemes": [dict(SCHEME_10K)],
        "groups": [group],
        "members": members,
        "loan_cycles": cycles,
        "collections": colls,
        "investments": [],
        "loan_transactions": [],
        "settings": [],
    })
    dash = DashboardService(db).get_summary(force_refresh=True)
    prof = ProfitService(db).get_profit_summary()
    expected_paid = Decimal("1200") * Decimal("760.00")
    expected_out = Decimal("100") * Decimal("6") * Decimal("760.00")
    assert dash.total_collection == expected_paid
    assert prof.total_actual_collections == expected_paid
    assert dash.total_outstanding == expected_out
    assert prof.total_outstanding == expected_out
    assert dash.active_members == 100
    assert prof.active_loan_cycles_count == 100
