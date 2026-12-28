"""
VEL Finance — Requirement 5 Automatic Group Completion Regression Tests
=======================================================================
Strictly synthetic fixtures (zero production UUIDs, group codes, or PII).
"""
import concurrent.futures
import threading
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.schemas.collection import (
    CollectionCreate,
    CollectionUpdate,
    RecordWeekRequest,
)
from app.schemas.member import MemberStatus, MemberStatusUpdate, MemberUpdate
from app.services.collection_service import CollectionService
from app.services.group_service import sync_group_completion_status
from app.services.member_service import MemberService


SCHEME_10K = {
    "id": "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
    "scheme_name": "Synth 10k/18w",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "note_cost": "100.00",
}
COLLECTOR_ID = "cccccccc-cccc-cccc-cccc-cccccccccccc"


class _MemTable:
    def __init__(self, rows: list[dict], lock):
        self._rows = rows
        self._lock = lock

    def _q(self, op="select", payload=None):
        return _MemQuery(self._rows, self._lock, op, payload)

    def select(self, *_a, **_kw):
        return self._q("select")

    def insert(self, payload):
        return self._q("insert", payload)

    def update(self, payload):
        return self._q("update", payload)

    def delete(self):
        return self._q("delete")


class _MemQuery:
    def __init__(self, rows: list[dict], lock, op="select", payload=None):
        self._rows = rows
        self._lock = lock
        self._op = op
        self._payload = payload
        self._eq = []
        self._in = []
        self._ilike = []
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

    def ilike(self, col, pat):
        self._ilike.append((col, pat.strip("%").lower()))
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

    def _matches(self, r):
        for c, v in self._eq:
            if str(r.get(c)) != str(v):
                return False
        for c, vals in self._in:
            if str(r.get(c)) not in vals:
                return False
        for c, pat in self._ilike:
            text = str(r.get(c) or "").lower()
            parts = [p for p in pat.split("%") if p]
            pos = 0
            for p in parts:
                idx = text.find(p, pos)
                if idx == -1:
                    return False
                pos = idx + len(p)
        return True

    def execute(self):
        with self._lock:
            if self._op == "insert":
                items = self._payload if isinstance(self._payload, list) else [self._payload]
                out = []
                for it in items:
                    rec = dict(it)
                    rec.setdefault("id", str(uuid4()))
                    rec.setdefault("created_at", "2026-12-27T10:00:00+00:00")
                    self._rows.append(rec)
                    out.append(dict(rec))
                return MagicMock(data=out)
            if self._op == "update":
                out = []
                for r in self._rows:
                    if self._matches(r):
                        r.update(self._payload)
                        out.append(dict(r))
                return MagicMock(data=out)
            if self._op == "delete":
                kept, deleted = [], []
                for r in self._rows:
                    if self._matches(r):
                        deleted.append(dict(r))
                    else:
                        kept.append(r)
                self._rows[:] = kept
                return MagicMock(data=deleted)
            data = [dict(r) for r in self._rows if self._matches(r)]
            if self._order:
                c, d = self._order
                data.sort(key=lambda r: str(r.get(c, "")), reverse=d)
            if self._range is not None:
                s, e = self._range
                data = data[s : min(e + 1, s + 1000)]
            if self._limit is not None:
                data = data[: self._limit]
            return MagicMock(data=data)


class _MemDB:
    def __init__(self, tables: dict[str, list[dict]]):
        self._lock = threading.RLock()
        self.tables = {k: _MemTable(v, self._lock) for k, v in tables.items()}

    def table(self, name: str):
        if name not in self.tables:
            self.tables[name] = _MemTable([], self._lock)
        return self.tables[name]

    def rpc(self, *_a, **_kw):
        m = MagicMock()
        m.execute.side_effect = Exception("RPC unavailable in unit test")
        return m


def _build_group_fixture(
    member_specs: list[dict],
    group_status: str = "Active",
    weekly_installment: str = "760.00",
    group_start: str = "2026-08-09",
    group_id: str = "10000000-0000-0000-0000-000000000001",
    group_code: str = "GRP-S001",
):
    group = {
        "id": group_id,
        "group_code": group_code,
        "group_name": f"Synth Group {group_code}",
        "location": "SynthLoc",
        "status": group_status,
        "start_date": group_start,
        "weekly_installment": weekly_installment,
        "scheme_id": SCHEME_10K["id"],
        "scheme": dict(SCHEME_10K),
    }
    members, cycles, colls = [], [], []
    for idx, spec in enumerate(member_specs, start=1):
        mid = spec.get("id", f"20000000-0000-0000-0000-{idx:012d}")
        m_status = spec.get("member_status", "Active")
        members.append({
            "id": mid,
            "member_name": f"Synth Member {idx}",
            "member_code": f"M-S{idx:03d}",
            "phone_number": f"90000000{idx:02d}",
            "group_id": group_id,
            "status": m_status,
            "joined_week": spec.get("joined_week", 1),
            "group": group,
        })
        for cyc in spec.get("cycles", []):
            cid = cyc.get("id", str(uuid4()))
            cycles.append({
                "id": cid,
                "member_id": mid,
                "group_id": group_id,
                "scheme_id": SCHEME_10K["id"],
                "cycle_number": cyc.get("cycle_number", 1),
                "status": cyc.get("status", "Active"),
                "start_date": group_start,
                "scheme": dict(SCHEME_10K),
            })
            for wk, amt, *rest in cyc.get("payments", []):
                p_date = rest[0] if rest else "2026-12-20"
                remarks = rest[1] if len(rest) > 1 else None
                colls.append({
                    "id": str(uuid4()),
                    "loan_cycle_id": cid,
                    "member_id": mid,
                    "group_id": group_id,
                    "collector_id": COLLECTOR_ID,
                    "week_number": wk,
                    "payment_date": p_date,
                    "amount_paid": str(amt),
                    "payment_status": "Paid",
                    "remarks": remarks,
                })
    return group, members, cycles, colls


def _make_db(group, members, cycles, colls):
    return _MemDB({
        "schemes": [dict(SCHEME_10K)],
        "groups": [group],
        "members": members,
        "loan_cycles": cycles,
        "collections": colls,
        "collectors": [{"id": COLLECTOR_ID, "collector_name": "Synth Admin", "status": "Active"}],
        "settings": [],
    })


class TestGroupCompletionRules:
    def test_partial_settlement_3_members_2_paid_1_owing_stays_active(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
        ], group_start="2026-08-01")  # > 18 weeks elapsed!
        db = _make_db(g, ms, cs, cols)

        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_final_680_override_installment_completes_group(self):
        p13 = [(w, "1000.00") for w in range(1, 14)]
        p14_full = p13 + [(14, "680.00")]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": p14_full}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": p13}]},
        ], weekly_installment="1000.00")
        db = _make_db(g, ms, cs, cols)

        svc = CollectionService(db)
        svc.record_collection(CollectionCreate(
            member_id=ms[1]["id"],
            week_number=14,
            amount_paid=Decimal("680.00"),
            payment_date=date(2026, 12, 27),
        ))
        assert db.tables["members"]._rows[1]["status"] == "Completed"
        assert db.tables["groups"]._rows[0]["status"] == "Completed"

    def test_all_early_closed_members_complete_group_preserving_closed_status(self):
        ec_payments = [(w, "760.00") for w in range(1, 16)] + [
            (16, "2280.00", "2026-11-23", "Early Loan Closure - Settled 3 remaining installments")
        ]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Closed", "cycles": [{"status": "Completed", "payments": ec_payments}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": ec_payments[:15]}]},
        ])
        db = _make_db(g, ms, cs, cols)

        svc = CollectionService(db)
        svc.record_early_loan_closure(ms[1]["id"], settlement_date=date(2026, 12, 27))
        assert db.tables["members"]._rows[0]["status"] == "Closed"  # preserved!
        assert db.tables["members"]._rows[1]["status"] == "Completed"
        assert db.tables["groups"]._rows[0]["status"] == "Completed"

    def test_closed_member_with_unpaid_balance_blocks_completion(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Closed", "cycles": [{"status": "Closed", "payments": full_18[:10]}]},
        ])
        db = _make_db(g, ms, cs, cols)

        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert db.tables["groups"]._rows[0]["status"] == "Active"
        assert any("closed_with_unpaid_balance" in f for f in res["flagged_issues"])

    def test_older_unpaid_historical_cycle_blocks_completion(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {
                "member_status": "Completed",
                "cycles": [
                    {"cycle_number": 1, "status": "Completed", "payments": full_18[:17]},  # ₹760 unpaid!
                    {"cycle_number": 2, "status": "Completed", "payments": full_18},
                ],
            }
        ])
        db = _make_db(g, ms, cs, cols)

        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_missing_cycle_and_ambiguous_status_block_completion(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Active", "cycles": []},  # missing loan cycle!
        ])
        db = _make_db(g, ms, cs, cols)
        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert any("missing_loan_cycle" in f for f in res["flagged_issues"])
        assert db.tables["groups"]._rows[0]["status"] == "Active"

        # Ambiguous member status
        g2, ms2, cs2, cols2 = _build_group_fixture([
            {"member_status": "UnknownStatus", "cycles": [{"status": "Completed", "payments": full_18}]},
        ])
        db2 = _make_db(g2, ms2, cs2, cols2)
        res2 = sync_group_completion_status(db2, g2["id"])
        assert res2["changed"] is False
        assert any("ambiguous_member_status" in f for f in res2["flagged_issues"])

    def test_active_member_or_cycle_with_zero_balance_blocks_completion(self):
        """Matches Migration 009: both member & cycle must be Completed/Closed, never Active."""
        full_18 = [(w, "760.00") for w in range(1, 19)]
        # Fully paid, cycle Completed, but member still Active
        g1, ms1, cs1, cols1 = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Completed", "payments": full_18}]},
        ])
        db1 = _make_db(g1, ms1, cs1, cols1)
        res1 = sync_group_completion_status(db1, g1["id"])
        assert res1["changed"] is False
        assert any("active_member_not_completed" in f for f in res1["flagged_issues"])
        assert db1.tables["groups"]._rows[0]["status"] == "Active"

        # Fully paid, member Completed, but cycle still Active
        g2, ms2, cs2, cols2 = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Active", "payments": full_18}]},
        ])
        db2 = _make_db(g2, ms2, cs2, cols2)
        res2 = sync_group_completion_status(db2, g2["id"])
        assert res2["changed"] is False
        assert any("active_cycle_not_completed" in f for f in res2["flagged_issues"])
        assert db2.tables["groups"]._rows[0]["status"] == "Active"

    @pytest.mark.parametrize("initial_status", ["Draft", "Closed", "Renewed"])
    def test_preserves_draft_closed_and_renewed_statuses(self, initial_status):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
        ], group_status=initial_status)
        db = _make_db(g, ms, cs, cols)
        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert db.tables["groups"]._rows[0]["status"] == initial_status

    def test_empty_group_never_auto_completes(self):
        g, ms, cs, cols = _build_group_fixture([])
        db = _make_db(g, ms, cs, cols)
        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert "empty_group" in res["flagged_issues"]
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_payment_reversal_delete_and_downward_update_reopen_group(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
        ], group_status="Completed")
        db = _make_db(g, ms, cs, cols)
        svc = CollectionService(db)

        # Downward edit reopens member, cycle, AND group
        last_col_id = cols[-1]["id"]
        svc.update_collection(last_col_id, CollectionUpdate(amount_paid=Decimal("500.00")))
        assert db.tables["members"]._rows[0]["status"] == "Active"
        assert db.tables["loan_cycles"]._rows[0]["status"] == "Active"
        assert db.tables["groups"]._rows[0]["status"] == "Active"

        # Restore to 760 -> completes all again
        svc.update_collection(last_col_id, CollectionUpdate(amount_paid=Decimal("760.00")))
        assert db.tables["groups"]._rows[0]["status"] == "Completed"

        # Delete final payment -> reopens all again
        svc.delete_collection(last_col_id)
        assert db.tables["members"]._rows[0]["status"] == "Active"
        assert db.tables["loan_cycles"]._rows[0]["status"] == "Active"
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_late_joiner_owing_keeps_group_active(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Active", "joined_week": 5, "cycles": [{"status": "Active", "payments": full_18[:10]}]},
        ])
        db = _make_db(g, ms, cs, cols)
        res = sync_group_completion_status(db, g["id"])
        assert res["changed"] is False
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_bulk_and_whole_week_complete_last_member_group(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
        ])
        db = _make_db(g, ms, cs, cols)
        svc = CollectionService(db)
        svc.record_bulk_collections([
            CollectionCreate(member_id=ms[0]["id"], week_number=18, amount_paid=Decimal("760.00"), payment_date=date(2026, 12, 27)),
            CollectionCreate(member_id=ms[1]["id"], week_number=18, amount_paid=Decimal("760.00"), payment_date=date(2026, 12, 27)),
        ])
        assert db.tables["groups"]._rows[0]["status"] == "Completed"

        # Same check via whole-week recording
        g2, ms2, cs2, cols2 = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
        ], group_id="10000000-0000-0000-0000-000000000002", group_code="GRP-S002")
        db2 = _make_db(g2, ms2, cs2, cols2)
        CollectionService(db2).record_whole_week_collections(RecordWeekRequest(payment_date=date(2026, 12, 27)))
        assert db2.tables["groups"]._rows[0]["status"] == "Completed"

    def test_member_reassignment_syncs_source_group(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g1, ms1, cs1, cols1 = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:5]}]},
        ], group_id="10000000-0000-0000-0000-000000000001", group_code="GRP-S001")
        g2 = {
            "id": "10000000-0000-0000-0000-000000000002",
            "group_code": "GRP-S002",
            "group_name": "Target Group",
            "location": "SynthLoc",
            "status": "Active",
            "start_date": "2026-08-09",
            "weekly_installment": "760.00",
            "scheme_id": SCHEME_10K["id"],
            "scheme": dict(SCHEME_10K),
        }
        db = _MemDB({
            "schemes": [dict(SCHEME_10K)],
            "groups": [g1, g2],
            "members": ms1,
            "loan_cycles": cs1,
            "collections": cols1,
            "collectors": [{"id": COLLECTOR_ID, "collector_name": "Synth Admin", "status": "Active"}],
            "settings": [],
        })
        MemberService(db).update_member(ms1[1]["id"], MemberUpdate(group_id=g2["id"]))
        assert db.tables["groups"]._rows[0]["status"] == "Completed"  # source now all settled
        assert db.tables["groups"]._rows[1]["status"] == "Active"     # target has owing member

    def test_concurrent_final_payments_complete_group_once(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
        ])
        db = _make_db(g, ms, cs, cols)
        svc = CollectionService(db)

        def pay():
            try:
                svc.record_collection(CollectionCreate(
                    member_id=ms[0]["id"],
                    week_number=18,
                    amount_paid=Decimal("760.00"),
                    payment_date=date(2026, 12, 27),
                ))
                return "ok"
            except HTTPException as e:
                return f"err:{e.status_code}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: pay(), range(2)))

        assert results.count("ok") == 1
        assert sum(1 for r in results if r.startswith("err:")) == 1
        assert db.tables["groups"]._rows[0]["status"] == "Completed"
        assert len(db.tables["collections"]._rows) == 18

    def test_closing_unpaid_member_via_status_update_does_not_complete_group(self):
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Completed", "cycles": [{"status": "Completed", "payments": full_18}]},
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:10]}]},
        ])
        db = _make_db(g, ms, cs, cols)
        MemberService(db).update_member_status(ms[1]["id"], MemberStatusUpdate(status=MemberStatus.CLOSED))
        assert db.tables["members"]._rows[1]["status"] == "Closed"
        assert db.tables["groups"]._rows[0]["status"] == "Active"

    def test_backend_rejects_new_individual_and_bulk_payments_on_completed_group(self):
        # Even if a stale UI or direct API sends a payment for an Active-looking member in a Completed group,
        # backend MUST independently reject with 400.
        full_18 = [(w, "760.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": full_18[:17]}]},
        ], group_status="Completed")
        db = _make_db(g, ms, cs, cols)
        svc = CollectionService(db)

        with pytest.raises(HTTPException) as exc:
            svc.record_collection(CollectionCreate(
                member_id=ms[0]["id"],
                week_number=18,
                amount_paid=Decimal("760.00"),
                payment_date=date(2026, 12, 27),
            ))
        assert exc.value.status_code == 400
        assert "completed" in exc.value.detail.lower()

        with pytest.raises(HTTPException) as exc_bulk:
            svc.record_bulk_collections([
                CollectionCreate(
                    member_id=ms[0]["id"],
                    week_number=18,
                    amount_paid=Decimal("760.00"),
                    payment_date=date(2026, 12, 27),
                )
            ])
        assert exc_bulk.value.status_code == 400

    def test_overdue_active_group_past_duration_accepts_exact_remaining_only(self):
        # 18 rows × ₹500 = ₹9,000 paid on ₹13,680 -> ₹4,680 still owed past week 18
        partial_18 = [(w, "500.00") for w in range(1, 19)]
        g, ms, cs, cols = _build_group_fixture([
            {"member_status": "Active", "cycles": [{"status": "Active", "payments": partial_18}]},
        ], group_status="Active", group_start="2026-08-01")
        db = _make_db(g, ms, cs, cols)
        svc = CollectionService(db)

        # Overpayment above remaining balance ₹4,680 rejected
        with pytest.raises(HTTPException) as exc:
            svc.record_collection(CollectionCreate(
                member_id=ms[0]["id"],
                week_number=19,
                amount_paid=Decimal("5000.00"),
                payment_date=date(2026, 12, 28),
            ))
        assert exc.value.status_code == 400

        # Valid overdue payment accepted; group stays Active until ₹0 remaining
        res = svc.record_collection(CollectionCreate(
            member_id=ms[0]["id"],
            week_number=19,
            amount_paid=Decimal("760.00"),
            payment_date=date(2026, 12, 28),
        ))
        assert res["amount_paid"] == 760.0
        assert db.tables["groups"]._rows[0]["status"] == "Active"
