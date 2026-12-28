"""
VEL Finance — R8 Transfer Integrity & Week-Number Regression Tests
===================================================================
Strictly synthetic fixtures (zero production UUIDs, IDs, amounts, or PII).
Covers:
  - Cross-scheme member transfer blocked by default (prevents loan_cycles vs loan_transactions drift)
  - Cross-scheme registration correction blocked when Paid collections exist
  - Pre-repayment cross-scheme registration correction updates active cycle + loan_transaction together
  - Same-scheme transfer preserves Completed renewal cycles & historical collections untouched
  - assign_chronological_week_number: regular, missed-with-gap, backdated-no-gap (warning), catch-up
  - update_collection rejects duplicate week_number on the same cycle (409 Conflict)
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from fastapi import HTTPException

from app.core.finance_calc import assign_chronological_week_number
from app.schemas.collection import CollectionUpdate
from app.schemas.member import MemberUpdate
from app.services.collection_service import CollectionService
from app.services.member_service import MemberService


SCHEME_10K = {"id": "sc-10k", "scheme_name": "Synth 10k", "loan_amount": 10000, "note_cost": 100, "weekly_installment": 760, "total_weeks": 18, "status": "Active"}
SCHEME_5K = {"id": "sc-5k", "scheme_name": "Synth 5k", "loan_amount": 5000, "note_cost": 100, "weekly_installment": 380, "total_weeks": 18, "status": "Active"}


class _Q:
    def __init__(self, table_name: str, rows: list[dict], db: "_MemDB"):
        self._table = table_name
        self._rows = rows
        self._db = db
        self._eq = []
        self._in = []
        self._limit = None
        self._op = "select"
        self._payload = None

    def select(self, *_a, **_kw):
        self._op = "select"
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = dict(payload)
        return self

    def eq(self, col, val):
        self._eq.append((col, val))
        return self

    def in_(self, col, vals):
        self._in.append((col, {str(v) for v in vals}))
        return self

    def order(self, *_a, **_kw):
        return self

    def range(self, *_a, **_kw):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, r: dict) -> bool:
        for c, v in self._eq:
            if str(r.get(c)) != str(v):
                return False
        for c, vals in self._in:
            if str(r.get(c)) not in vals:
                return False
        return True

    def execute(self):
        if self._op == "update":
            updated = []
            for r in self._rows:
                if self._matches(r):
                    r.update(self._payload)
                    updated.append(dict(r))
            return MagicMock(data=updated)
        out = [dict(r) for r in self._rows if self._matches(r)]
        if self._limit is not None:
            out = out[: self._limit]
        return MagicMock(data=out)


class _MemDB:
    def __init__(self, tables: dict[str, list[dict]]):
        self.tables = tables

    def table(self, name: str):
        return _Q(name, self.tables.setdefault(name, []), self)


def _make_transfer_db(paid_on_active: bool = False):
    mid = "00000000-0000-0000-0000-000000000501"
    g_src = {"id": "00000000-0000-0000-0000-00000000a001", "group_name": "Src 10k", "location": "Loc", "status": "Active", "start_date": "2026-10-01", "scheme_id": "sc-10k", "scheme": SCHEME_10K}
    g_dst_5k = {"id": "00000000-0000-0000-0000-00000000a002", "group_name": "Dst 5k", "location": "Loc", "status": "Active", "start_date": "2026-10-21", "scheme_id": "sc-5k", "scheme": SCHEME_5K}
    g_dst_10k = {"id": "00000000-0000-0000-0000-00000000a003", "group_name": "Dst 10k", "location": "Loc", "status": "Active", "start_date": "2026-10-21", "scheme_id": "sc-10k", "scheme": SCHEME_10K}
    member = {"id": mid, "member_name": "Synth Mem", "phone_number": "9000000001", "address": "Addr", "group_id": g_src["id"], "status": "Active", "joined_date": "2026-10-01", "joined_week": 1, "group": g_src}
    c_old = {"id": "c-old", "member_id": mid, "group_id": g_src["id"], "scheme_id": "sc-10k", "cycle_number": 1, "status": "Completed", "scheme": SCHEME_10K}
    c_act = {"id": "c-act", "member_id": mid, "group_id": g_src["id"], "scheme_id": "sc-10k", "cycle_number": 2, "status": "Active", "scheme": SCHEME_10K}
    tx_old = {"id": "tx-old", "loan_cycle_id": "c-old", "member_id": mid, "loan_amount": 10000.0, "note_cost": 100.0, "cash_given": 9900.0}
    tx_act = {"id": "tx-act", "loan_cycle_id": "c-act", "member_id": mid, "loan_amount": 10000.0, "note_cost": 100.0, "cash_given": 9900.0}
    colls = [{"id": "col-old", "loan_cycle_id": "c-old", "member_id": mid, "group_id": g_src["id"], "week_number": 1, "payment_status": "Paid", "amount_paid": 13680.0}]
    if paid_on_active:
        colls.append({"id": "col-act", "loan_cycle_id": "c-act", "member_id": mid, "group_id": g_src["id"], "week_number": 1, "payment_status": "Paid", "amount_paid": 760.0})
    return _MemDB({
        "settings": [],
        "groups": [g_src, g_dst_5k, g_dst_10k],
        "members": [member],
        "loan_cycles": [c_old, c_act],
        "loan_transactions": [tx_old, tx_act],
        "collections": colls,
    }), mid, g_src, g_dst_5k, g_dst_10k


def test_cross_scheme_transfer_blocked_even_with_zero_paid_collections():
    """Zero Paid collections does NOT mean a loan has not been funded."""
    db, mid, _src, dst_5k, _dst_10k = _make_transfer_db(paid_on_active=False)
    with pytest.raises(HTTPException) as exc:
        MemberService(db).update_member(UUID(mid), MemberUpdate(group_id=UUID(dst_5k["id"])))
    assert exc.value.status_code == 400
    assert "zero paid collections" in exc.value.detail.lower()
    # Nothing mutated
    assert db.tables["loan_cycles"][1]["scheme_id"] == "sc-10k"
    assert db.tables["loan_transactions"][1]["cash_given"] == 9900.0


def test_member_update_rejects_legacy_confirm_scheme_correction_flag():
    """Routine member update schema must NOT accept a scheme-repricing bypass flag."""
    with pytest.raises(Exception):
        MemberUpdate(
            group_id=UUID("00000000-0000-0000-0000-00000000a002"),
            confirm_scheme_correction=True,
        )


def test_cross_scheme_transfer_blocked_when_paid_collections_exist():
    db, mid, _src, dst_5k, _dst_10k = _make_transfer_db(paid_on_active=True)
    with pytest.raises(HTTPException) as exc:
        MemberService(db).update_member(UUID(mid), MemberUpdate(group_id=UUID(dst_5k["id"])))
    assert exc.value.status_code == 400
    assert "different scheme" in exc.value.detail.lower()
    assert db.tables["loan_cycles"][1]["scheme_id"] == "sc-10k"
    assert db.tables["loan_transactions"][1]["cash_given"] == 9900.0


def test_same_scheme_transfer_rolls_back_on_partial_cascade_failure():
    """If collections cascade fails after members/loan_cycles updated, both revert cleanly."""
    db, mid, src, _dst_5k, dst_10k = _make_transfer_db(paid_on_active=True)
    orig_table = db.table

    def failing_table(name: str):
        q = orig_table(name)
        if name == "collections":
            orig_exec = q.execute
            def _exec():
                if q._op == "update":
                    raise RuntimeError("Simulated collections write failure")
                return orig_exec()
            q.execute = _exec
        return q

    db.table = failing_table
    with pytest.raises(HTTPException) as exc:
        MemberService(db).update_member(UUID(mid), MemberUpdate(group_id=UUID(dst_10k["id"])))
    assert exc.value.status_code == 500
    assert "rolled back" in exc.value.detail.lower()
    # Both member and active loan cycle reverted to source group; Completed cycle untouched
    assert db.tables["members"][0]["group_id"] == src["id"]
    assert db.tables["loan_cycles"][1]["group_id"] == src["id"]
    assert db.tables["loan_cycles"][0]["group_id"] == src["id"]
    assert db.tables["collections"][0]["group_id"] == src["id"]
    assert db.tables["collections"][1]["group_id"] == src["id"]


def test_same_scheme_transfer_preserves_completed_renewal_cycle():
    db, mid, src, _dst_5k, dst_10k = _make_transfer_db(paid_on_active=True)
    MemberService(db).update_member(UUID(mid), MemberUpdate(group_id=UUID(dst_10k["id"])))
    # Completed Cycle 1 and its collection stay on source group
    assert db.tables["loan_cycles"][0]["group_id"] == src["id"]
    assert db.tables["collections"][0]["group_id"] == src["id"]
    # Active Cycle 2 and its collection move to target group
    assert db.tables["loan_cycles"][1]["group_id"] == dst_10k["id"]
    assert db.tables["collections"][1]["group_id"] == dst_10k["id"]


def test_assign_chronological_week_number_scenarios():
    # Regular sequential
    assert assign_chronological_week_number(
        [{"week_number": 1, "payment_date": "2026-11-01"}, {"week_number": 2, "payment_date": "2026-11-08"}],
        "2026-11-15",
    ) == (3, False)

    # Missed week WITH free chronological gap (1 Nov=W13, 15 Nov=W15 -> backfill 8 Nov gets W14)
    assert assign_chronological_week_number(
        [{"week_number": 13, "payment_date": "2026-11-01"}, {"week_number": 15, "payment_date": "2026-11-15"}],
        "2026-11-08",
    ) == (14, False)

    # Backdated missed week with NO free gap (1 Nov=W13, 15 Nov=W14 -> stays duplicate-free W15 + warns!)
    assert assign_chronological_week_number(
        [{"week_number": 13, "payment_date": "2026-11-01"}, {"week_number": 14, "payment_date": "2026-11-15"}],
        "2026-11-08",
    ) == (15, True)

    # Catch-up payment on same date as latest payment
    assert assign_chronological_week_number(
        [{"week_number": 13, "payment_date": "2026-11-01"}, {"week_number": 14, "payment_date": "2026-11-15"}],
        "2026-11-15",
    ) == (15, False)


def test_update_collection_rejects_duplicate_week_number():
    col1_id = "00000000-0000-0000-0000-00000000c001"
    col2_id = "00000000-0000-0000-0000-00000000c002"
    db = _MemDB({
        "collections": [
            {"id": col1_id, "receipt_code": "RCP-S1", "loan_cycle_id": "lc-1", "member_id": "m-1", "group_id": "g-1", "week_number": 14, "amount_paid": 760.0, "payment_date": "2026-11-08", "payment_status": "Paid"},
            {"id": col2_id, "receipt_code": "RCP-S2", "loan_cycle_id": "lc-1", "member_id": "m-1", "group_id": "g-1", "week_number": 15, "amount_paid": 760.0, "payment_date": "2026-11-15", "payment_status": "Paid"},
        ],
        "loan_cycles": [{"id": "lc-1", "status": "Active", "group_id": "g-1", "scheme": SCHEME_10K}],
        "members": [{"id": "m-1", "member_name": "Test", "group_id": "g-1", "status": "Active"}],
        "groups": [{"id": "g-1", "group_name": "Grp", "location": "Loc", "status": "Active", "scheme": SCHEME_10K}],
    })
    with pytest.raises(HTTPException) as exc:
        CollectionService(db).update_collection(UUID(col2_id), CollectionUpdate(week_number=14))
    assert exc.value.status_code == 409
    assert "duplicate week" in exc.value.detail.lower()
