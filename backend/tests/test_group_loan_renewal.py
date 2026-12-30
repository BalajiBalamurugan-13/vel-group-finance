"""
VEL Group Finance — Comprehensive Group Loan Renewal Regression Tests
=====================================================================
Tests renewal service, strict cash sufficiency, idempotency conflict handling,
round-aware enrichment, investment protection, returning Closed members,
cross-group customer linking, and SQL migration invariants.
"""
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.cash_guard import compute_cash_sufficiency
from app.schemas.renewal import (
    RenewalConfirmRequest,
    RenewalParticipantInput,
    RenewalPreviewRequest,
)
from app.services.group_service import GroupService
from app.services.renewal_service import RenewalService


REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_query_mock(data):
    q = MagicMock()
    res = MagicMock()
    res.data = data
    q.execute.return_value = res
    for method in (
        "select",
        "eq",
        "neq",
        "in_",
        "order",
        "range",
        "limit",
        "insert",
        "update",
        "delete",
        "ilike",
    ):
        getattr(q, method).return_value = q
    return q


def _build_renewal_mock_db(
    *,
    group_status="Completed",
    members=None,
    cycles=None,
    collections=None,
    schemes=None,
    available_cash_collections=Decimal("46280.00"),
    available_cash_date="2026-12-27",
    rpc_result=None,
    rpc_error=None,
):
    gid = str(uuid4())
    sch10_id = str(uuid4())
    sch20_id = str(uuid4())

    sch10 = {
        "id": sch10_id,
        "scheme_code": "SCH-0001",
        "scheme_name": "10,000 scheme",
        "loan_amount": 10000.0,
        "weekly_installment": 760.0,
        "total_weeks": 18,
        "note_cost": 100.0,
        "status": "Active",
    }
    sch20 = {
        "id": sch20_id,
        "scheme_code": "SCH-0006",
        "scheme_name": "20000வாரம் 1500",
        "loan_amount": 20000.0,
        "weekly_installment": 1500.0,
        "total_weeks": 18,
        "note_cost": 200.0,
        "status": "Active",
    }
    scheme_map = {sch10_id: sch10, sch20_id: sch20}
    if schemes:
        scheme_map.update(schemes)

    group = {
        "id": gid,
        "group_code": "GRP-0015",
        "group_name": "Synthetic Group 1",
        "location": "PTM",
        "status": group_status,
        "scheme_id": sch10_id,
        "start_date": "2026-08-16",
        "weekly_installment": 760.0,
        "funding_source": "Recycled Collections",
        "recycled_sub_type": "Recycled + Owner Investment",
        "owner_investment_amount": 11520.0,
        "current_round_id": str(uuid4()),
        "current_round_number": 1,
        "scheme": sch10,
    }

    if members is None:
        members = []
        cycles = []
        collections = []
        for i in range(6):
            mid = str(uuid4())
            cid = str(uuid4())
            cyid = str(uuid4())
            members.append({
                "id": mid,
                "customer_id": cid,
                "member_code": f"M-{i+1:04d}",
                "member_name": f"Member {i+1}",
                "phone_number": "9876543210",  # Intentionally shared phone!
                "address": "Street 1",
                "status": "Closed" if i == 0 else "Completed",
                "group_id": gid,
                "created_at": f"2026-08-16T00:0{i}:00Z",
            })
            cycles.append({
                "id": cyid,
                "member_id": mid,
                "customer_id": cid,
                "group_id": gid,
                "scheme_id": sch10_id,
                "cycle_number": 1,
                "status": "Completed",
                "scheme": sch10,
            })
            collections.append({
                "id": str(uuid4()),
                "loan_cycle_id": cyid,
                "member_id": mid,
                "amount_paid": 13680.0,
                "payment_date": "2026-12-20",
                "payment_status": "Paid",
            })

    settings_rows = [
        {"key": "opening_cash_balance", "value": str(available_cash_collections)},
        {"key": "opening_cash_date", "value": available_cash_date},
        {"key": "opening_cash_excluded_loan_tx_ids", "value": "[]"},
    ]

    db = MagicMock()

    def table_router(name):
        if name == "groups":
            return _make_query_mock([group])
        if name == "schemes":
            return _make_query_mock([sch20])
        if name == "members":
            return _make_query_mock(members)
        if name == "loan_cycles":
            # Active overlapping loan query returns [] unless test explicitly adds one
            q = MagicMock()
            def _exec():
                r = MagicMock()
                # Check if filtered for Active status
                eq_calls = [c.args for c in q.eq.call_args_list]
                if ("status", "Active") in eq_calls:
                    r.data = [c for c in (cycles or []) if c.get("status") == "Active"]
                else:
                    r.data = list(cycles or [])
                return r
            q.execute.side_effect = _exec
            for m in ("select", "eq", "neq", "in_", "order", "range", "limit"):
                getattr(q, m).return_value = q
            return q
        if name == "collections":
            return _make_query_mock(collections or [])
        if name == "loan_transactions":
            return _make_query_mock([])
        if name == "investments":
            return _make_query_mock([])
        if name == "settings":
            return _make_query_mock(settings_rows)
        if name == "group_rounds":
            return _make_query_mock([])
        if name == "group_round_members":
            return _make_query_mock([])
        if name == "expenses":
            raise Exception("PGRST205 could not find the table expenses")
        return _make_query_mock([])

    db.table.side_effect = table_router
    if rpc_error is not None:
        db.rpc.return_value.execute.side_effect = rpc_error
    elif rpc_result is not None:
        res = MagicMock()
        res.data = rpc_result
        db.rpc.return_value.execute.return_value = res

    return db, group, sch10, sch20, members


def test_cash_sufficiency_exact_six_20k_example():
    # Live baseline scenario: ₹46,280 available, 6 × ₹19,800 = ₹1,18,800 required
    ok, eff, shortfall, proj = compute_cash_sufficiency(
        available_cash=Decimal("46280.00"),
        net_cash_required=Decimal("118800.00"),
        new_owner_investment=Decimal("0.00"),
    )
    assert not ok
    assert eff == Decimal("46280.00")
    assert shortfall == Decimal("72520.00")
    assert proj == Decimal("-72520.00")

    # Covered by exact ₹72,520 genuinely new owner investment
    ok2, eff2, shortfall2, proj2 = compute_cash_sufficiency(
        available_cash=Decimal("46280.00"),
        net_cash_required=Decimal("118800.00"),
        new_owner_investment=Decimal("72520.00"),
    )
    assert ok2
    assert eff2 == Decimal("118800.00")
    assert shortfall2 == Decimal("0.00")
    assert proj2 == Decimal("0.00")


def test_preview_blocks_insufficient_cash_and_shows_exact_shortfall():
    db, group, _, sch20, members = _build_renewal_mock_db()
    svc = RenewalService(db)
    req = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[
            RenewalParticipantInput(member_id=m["id"], customer_id=m["customer_id"])
            for m in members
        ],
    )
    prev = svc.preview_renewal(group["id"], req)
    assert prev.selected_count == 6
    assert prev.total_principal == Decimal("120000.00")
    assert prev.total_note_cost == Decimal("1200.00")
    assert prev.total_net_cash_disbursed == Decimal("118800.00")
    assert prev.total_contractual_repayment == Decimal("162000.00")
    assert prev.total_agreed_profit == Decimal("42000.00")
    assert prev.available_cash_before == Decimal("46280.00")
    assert prev.cash_shortfall == Decimal("72520.00")
    assert not prev.is_cash_sufficient
    assert not prev.can_confirm
    assert any("Insufficient available cash" in e for e in prev.blocking_errors)


def test_preview_allows_renewal_with_new_owner_investment_and_returning_closed_member():
    db, group, _, sch20, members = _build_renewal_mock_db()
    svc = RenewalService(db)
    req = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        funding_source="Recycled Collections",
        recycled_sub_type="Recycled + Owner Investment",
        owner_investment_amount=Decimal("72520.00"),
        participants=[
            RenewalParticipantInput(member_id=m["id"], customer_id=m["customer_id"])
            for m in members
        ],
    )
    prev = svc.preview_renewal(group["id"], req)
    # First member was previously Closed (early closure settled) — must still be eligible!
    assert prev.previous_members[0].previous_status == "Closed"
    assert prev.previous_members[0].is_eligible is True
    assert prev.is_cash_sufficient is True
    assert prev.projected_remaining_cash == Decimal("0.00")
    assert prev.can_confirm is True


def test_preview_blocks_duplicate_and_empty_and_unsettled_group():
    db, group, _, sch20, members = _build_renewal_mock_db(group_status="Active")
    svc = RenewalService(db)
    req = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        funding_source="Recycled Collections",
        recycled_sub_type="Recycled + Owner Investment",
        owner_investment_amount=Decimal("100000.00"),
        participants=[
            RenewalParticipantInput(member_id=members[0]["id"], customer_id=members[0]["customer_id"]),
            RenewalParticipantInput(member_id=members[0]["id"], customer_id=members[0]["customer_id"]),
        ],
    )
    prev = svc.preview_renewal(group["id"], req)
    assert not prev.is_group_eligible
    assert any("Duplicate" in e for e in prev.blocking_errors)
    assert not prev.can_confirm


def test_confirm_renewal_maps_idempotency_conflict_and_insufficient_cash_to_409():
    db, group, _, sch20, members = _build_renewal_mock_db(
        rpc_error=Exception("IDEMPOTENCY_CONFLICT: payload does not match")
    )
    svc = RenewalService(db)
    req = RenewalConfirmRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        participants=[RenewalParticipantInput(member_id=members[0]["id"])],
    )
    with pytest.raises(HTTPException) as exc:
        svc.confirm_renewal(group["id"], req, "key-12345678", actor="owner@example.com")
    assert exc.value.status_code == 409

    db2, group2, _, sch20_2, members2 = _build_renewal_mock_db(
        rpc_error=Exception("Insufficient available cash for group renewal: shortfall 72520.00")
    )
    svc2 = RenewalService(db2)
    with pytest.raises(HTTPException) as exc2:
        svc2.confirm_renewal(group2["id"], req, "key-87654321", actor="owner@example.com")
    assert exc2.value.status_code == 409


def test_sync_group_investment_never_touches_renewed_or_completed_groups():
    db = MagicMock()
    inv_table = MagicMock()
    grp_table = MagicMock()
    grp_table.select.return_value.eq.return_value.execute.return_value.data = [
        {"status": "Completed", "current_round_id": str(uuid4()), "current_round_number": 1}
    ]
    db.table.side_effect = lambda name: grp_table if name == "groups" else inv_table

    svc = GroupService(db)
    svc._sync_group_investment(
        group_id=str(uuid4()),
        group_name="GRP-0015",
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        start_date_val=date(2026, 8, 16),
    )
    # Must NEVER call update or delete on investments for a Completed group
    inv_table.update.assert_not_called()
    inv_table.delete.assert_not_called()


def test_sql_migrations_contain_required_safety_guards():
    m11 = (REPO_ROOT / "supabase/migrations/011_cash_guard_coordination.sql").read_text(encoding="utf-8")
    m12 = (REPO_ROOT / "supabase/migrations/012_group_loan_renewal.sql").read_text(encoding="utf-8")
    rb = (REPO_ROOT / "supabase/migrations/012_group_loan_renewal_rollback.sql").read_text(encoding="utf-8")

    # Prerequisite cash lock & strict grants
    assert "vel_group_finance_cash_ledger" in m11
    assert "get_authoritative_available_cash" in m11
    assert "REVOKE ALL ON FUNCTION acquire_cash_ledger_lock()" in m11

    # Renewal migration safety & zero hardcoded baseline numbers
    assert "2435020" not in m12
    assert "3227600" not in m12
    assert "961400" not in m12
    assert "groups_current_round_same_group_fkey" in m12
    assert "uq_loan_cycles_one_active_per_customer" in m12
    assert "loan_transactions_loan_cycle_unique" in m12
    assert "uq_collections_paid_cycle_week" in m12
    assert "trg_investments_protect_history" in m12
    assert "IDEMPOTENCY_CONFLICT" in m12
    assert "REVOKE ALL ON FUNCTION renew_group_atomic" in m12
    assert "GRANT EXECUTE ON FUNCTION renew_group_atomic" in m12

    # Rollback hard-aborts after real renewals and restores 009 + locked-down views
    assert "UNSAFE ROLLBACK BLOCKED" in rb
    assert "close_loan_early_atomic" in rb
    assert "add_member_to_renewed_round_atomic" in rb
    assert "set_renewal_feature_enabled" in rb
    assert "member_onboarding_idempotency_keys" in rb
    assert "REVOKE ALL ON TABLE v_collections_readable FROM PUBLIC, anon, authenticated" in rb

    # Migration 011 coordinates collections BEFORE overpayment row locks, atomic expenses & rollout gate
    assert "trg_a_collections_cash_lock" in m11
    assert "mutate_business_expense_atomic" in m11
    assert "'renewal_feature_enabled'" in m11
    assert "COALESCE(v_strict_flag, 'false')" in m11

    # Migration 012 rollout gate checked AFTER acquire_cash_ledger_lock() with plain MVCC SELECT (NO FOR SHARE deadlock!)
    renew_fn_body = m12[m12.index("CREATE OR REPLACE FUNCTION renew_group_atomic"):m12.index("SECTION H.2")]
    lock_idx = renew_fn_body.index("PERFORM acquire_cash_ledger_lock();")
    gate_idx = renew_fn_body.index("WHERE key = 'renewal_feature_enabled';")
    assert lock_idx < gate_idx, "Rollout gate MUST be checked AFTER acquiring the cash ledger lock!"
    assert "WHERE key = 'renewal_feature_enabled'\n    FOR SHARE" not in renew_fn_body
    assert "CREATE OR REPLACE FUNCTION set_renewal_feature_enabled" in m12
    assert "REVOKE ALL ON FUNCTION set_renewal_feature_enabled" in m12
    assert "GRANT EXECUTE ON FUNCTION set_renewal_feature_enabled" in m12
    assert "add_member_to_renewed_round_atomic" in m12
    assert "REVOKE ALL ON FUNCTION add_member_to_renewed_round_atomic" in m12
    assert "GRANT EXECUTE ON FUNCTION add_member_to_renewed_round_atomic" in m12
    assert "RENEWAL_DISABLED" in m12
    assert "CASH_RECONCILIATION_ERROR" in m12
    assert "trg_groups_sync_current_round" in m12
    assert "trg_collections_protect_prior_rounds" in m12
    assert "REVOKE ALL ON TABLE v_group_rounds_readable FROM PUBLIC, anon, authenticated" in m12


def test_v3_renewed_group_late_join_uses_atomic_rpc_without_redundant_insert():
    from app.schemas.member import MemberCreate
    from app.services.member_service import MemberService

    gid = uuid4()
    r2_id = str(uuid4())
    sch20 = {
        "id": str(uuid4()),
        "scheme_name": "20k",
        "loan_amount": 20000.0,
        "weekly_installment": 1500.0,
        "total_weeks": 18,
        "note_cost": 200.0,
        "status": "Active",
    }
    renewed_group = {
        "id": str(gid),
        "group_name": "Renewed G",
        "location": "PTM",
        "status": "Active",
        "scheme_id": sch20["id"],
        "start_date": "2026-12-20",
        "weekly_installment": 1500.0,
        "current_round_id": r2_id,
        "current_round_number": 2,
        "scheme": sch20,
    }
    round2 = {
        "id": r2_id,
        "round_number": 2,
        "status": "Active",
        "scheme_id": sch20["id"],
        "weekly_installment": 1500.0,
        "start_date": "2026-12-20",
        "scheme": sch20,
    }
    new_mid = str(uuid4())
    new_cid = str(uuid4())
    rpc_payload = {
        "member": {
            "id": new_mid,
            "group_id": str(gid),
            "member_name": "Late Joiner",
            "phone_number": "9876543210",
            "address": "Addr 99",
            "joined_week": 2,
            "joined_date": "2026-12-30",
            "status": "Active",
        },
        "cycle": {
            "id": new_cid,
            "member_id": new_mid,
            "group_id": str(gid),
            "scheme_id": sch20["id"],
            "round_id": r2_id,
            "cycle_number": 1,
            "weekly_installment": 1500.0,
            "start_date": "2026-12-30",
            "status": "Active",
        },
        "loan_transaction": {
            "id": str(uuid4()),
            "loan_cycle_id": new_cid,
            "member_id": new_mid,
            "loan_amount": 20000.0,
            "note_cost": 200.0,
            "cash_given": 19800.0,
            "disbursement_date": "2026-12-30",
        },
        "group_round_member": {
            "membership_role": "New",
            "member_status_in_round": "Active",
            "joined_week": 2,
            "joined_date": "2026-12-30",
        },
        "round_number": 2,
        "idempotent_replay": False,
    }

    grm_mock = MagicMock()
    db = MagicMock()
    db.table.side_effect = lambda name: (
        grm_mock if name == "group_round_members"
        else _make_query_mock({"groups": [renewed_group], "group_rounds": [round2]}.get(name, []))
    )
    rpc_res = MagicMock()
    rpc_res.data = rpc_payload
    db.rpc.return_value.execute.return_value = rpc_res

    req = MemberCreate(
        group_id=gid,
        member_name="Late Joiner",
        phone_number="9876543210",
        address="Addr 99",
        joined_date=date(2026, 12, 30),
    )
    created = MemberService(db).create_member(req, idempotency_key="late-join-key-123")
    assert created["id"] == new_mid
    assert created["current_cycle"]["id"] == new_cid
    assert db.rpc.call_args.args[0] == "add_member_to_renewed_round_atomic"
    assert db.rpc.call_args.args[1]["p_idempotency_key"] == "late-join-key-123"
    grm_mock.insert.assert_not_called()

    # Missing Idempotency-Key MUST be rejected with HTTP 400 BEFORE any RPC write!
    db.rpc.reset_mock()
    with pytest.raises(HTTPException) as exc_missing:
        MemberService(db).create_member(req, idempotency_key=None)
    assert exc_missing.value.status_code == 400
    db.rpc.assert_not_called()

    # Pre-round-start date MUST be rejected with HTTP 400 before RPC!
    req_early = MemberCreate(
        group_id=gid,
        member_name="Early Joiner",
        phone_number="9876543210",
        address="Addr 99",
        joined_date=date(2026, 12, 19),
    )
    with pytest.raises(HTTPException) as exc_early:
        MemberService(db).create_member(req_early, idempotency_key="valid-key-9999")
    assert exc_early.value.status_code == 400
    db.rpc.assert_not_called()

    # Future date MUST be rejected with HTTP 400 before RPC!
    req_future = MemberCreate(
        group_id=gid,
        member_name="Future Joiner",
        phone_number="9876543210",
        address="Addr 99",
        joined_date=date(2099, 1, 1),
    )
    with pytest.raises(HTTPException) as exc_future:
        MemberService(db).create_member(req_future, idempotency_key="valid-key-8888")
    assert exc_future.value.status_code == 400
    db.rpc.assert_not_called()

    # Conflicting idempotency key maps to HTTP 409
    db.rpc.return_value.execute.side_effect = Exception("IDEMPOTENCY_CONFLICT: payload mismatch")
    with pytest.raises(HTTPException) as exc:
        MemberService(db).create_member(req, idempotency_key="late-join-key-123")
    assert exc.value.status_code == 409

    # Missing RPC fails closed with HTTP 503 (never partial non-atomic fallback!)
    db.rpc.return_value.execute.side_effect = Exception("PGRST202 could not find add_member_to_renewed_round_atomic")
    with pytest.raises(HTTPException) as exc2:
        MemberService(db).create_member(req, idempotency_key="late-join-key-456")
    assert exc2.value.status_code == 503


def test_blocker1_additional_investment_zero_is_rejected():
    db, group, _, sch20, members = _build_renewal_mock_db()
    svc = RenewalService(db)
    req = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        funding_source="Additional Investment",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[
            RenewalParticipantInput(member_id=m["id"], customer_id=m["customer_id"])
            for m in members
        ],
    )
    prev = svc.preview_renewal(group["id"], req)
    assert prev.effective_new_investment == Decimal("0.00")
    assert not prev.can_confirm
    assert any("explicitly confirmed" in e.lower() for e in prev.blocking_errors)


def test_blocker2_pre_checkpoint_and_pre_settlement_dates_rejected():
    db, group, _, sch20, members = _build_renewal_mock_db(available_cash_date="2026-12-27")
    svc = RenewalService(db)
    # 26 Dec is before active checkpoint 27 Dec
    req_pre_cp = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 26),
        disbursement_date=date(2026, 12, 26),
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[RenewalParticipantInput(member_id=members[0]["id"], customer_id=members[0]["customer_id"])],
    )
    prev_cp = svc.preview_renewal(group["id"], req_pre_cp)
    assert not prev_cp.can_confirm
    assert any("opening cash checkpoint" in e.lower() for e in prev_cp.blocking_errors)

    # 19 Dec is before prior settlement date 20 Dec (even with earlier opening checkpoint)
    db2, group2, _, sch20_2, members2 = _build_renewal_mock_db(available_cash_date="2026-12-01")
    svc2 = RenewalService(db2)
    req_pre_settle = RenewalPreviewRequest(
        scheme_id=sch20_2["id"],
        start_date=date(2026, 12, 19),
        disbursement_date=date(2026, 12, 19),
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[RenewalParticipantInput(member_id=members2[0]["id"], customer_id=members2[0]["customer_id"])],
    )
    prev_s = svc2.preview_renewal(group2["id"], req_pre_settle)
    assert not prev_s.can_confirm
    assert any("prior settlement date" in e.lower() for e in prev_s.blocking_errors)

    # Same-day checkpoint (27 Dec) IS allowed
    req_same = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 27),
        disbursement_date=date(2026, 12, 27),
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[RenewalParticipantInput(member_id=members[0]["id"], customer_id=members[0]["customer_id"])],
    )
    prev_ok = svc.preview_renewal(group["id"], req_same)
    assert prev_ok.can_confirm is True
    assert prev_ok.projected_remaining_cash == Decimal("26480.00")


def test_blocker6_rollout_gate_blocks_preview_and_maps_confirm_to_503():
    db, group, _, sch20, members = _build_renewal_mock_db()
    orig_router = db.table.side_effect

    def gated_router(name):
        if name == "settings":
            return _make_query_mock([
                {"key": "opening_cash_balance", "value": "50000.00"},
                {"key": "opening_cash_date", "value": "2026-12-27"},
                {"key": "opening_cash_excluded_loan_tx_ids", "value": "[]"},
                {"key": "renewal_feature_enabled", "value": "false"},
            ])
        return orig_router(name)

    db.table.side_effect = gated_router
    svc = RenewalService(db)
    req = RenewalPreviewRequest(
        scheme_id=sch20["id"],
        start_date=date(2026, 12, 30),
        funding_source="Recycled Collections",
        recycled_sub_type="Fully Recycled",
        owner_investment_amount=Decimal("0.00"),
        participants=[RenewalParticipantInput(member_id=members[0]["id"], customer_id=members[0]["customer_id"])],
    )
    prev = svc.preview_renewal(group["id"], req)
    assert prev.renewal_feature_enabled is False
    assert prev.can_confirm is False
    assert any("rollout gate" in e.lower() for e in prev.blocking_errors)

    db_rpc, group_rpc, _, sch20_rpc, members_rpc = _build_renewal_mock_db(
        rpc_error=Exception("RENEWAL_DISABLED: Group Loan Renewal is paused")
    )
    svc_rpc = RenewalService(db_rpc)
    req_c = RenewalConfirmRequest(
        scheme_id=sch20_rpc["id"],
        start_date=date(2026, 12, 30),
        participants=[RenewalParticipantInput(member_id=members_rpc[0]["id"])],
    )
    with pytest.raises(HTTPException) as exc:
        svc_rpc.confirm_renewal(group_rpc["id"], req_c, "gate-test-key-1234", actor="owner")
    assert exc.value.status_code == 503


def test_blocker5_group_current_round_collected_and_fail_closed():
    gid = str(uuid4())
    r1_id = str(uuid4())
    r2_id = str(uuid4())
    c1_id = str(uuid4())
    c2_id = str(uuid4())
    sch10 = {"id": str(uuid4()), "scheme_name": "10k", "loan_amount": 10000.0, "weekly_installment": 760.0, "total_weeks": 18, "note_cost": 100.0, "status": "Active"}
    sch20 = {"id": str(uuid4()), "scheme_name": "20k", "loan_amount": 20000.0, "weekly_installment": 1500.0, "total_weeks": 18, "note_cost": 200.0, "status": "Active"}

    renewed_group = {
        "id": gid,
        "group_code": "GRP-0015",
        "group_name": "Renewed Group",
        "location": "PTM",
        "status": "Active",
        "scheme_id": sch10["id"],
        "start_date": "2026-08-16",
        "weekly_installment": 760.0,
        "current_round_id": r2_id,
        "current_round_number": 2,
        "scheme": sch10,
    }
    round2 = {
        "id": r2_id,
        "group_id": gid,
        "round_number": 2,
        "status": "Active",
        "scheme_id": sch20["id"],
        "weekly_installment": 1500.0,
        "start_date": "2026-12-30",
        "funding_source": "Recycled Collections",
        "recycled_sub_type": "Fully Recycled",
        "owner_investment_amount": 0.0,
        "scheme": sch20,
    }
    cols = [
        {"id": str(uuid4()), "group_id": gid, "loan_cycle_id": c1_id, "amount_paid": 13680.0, "payment_status": "Paid"},
        {"id": str(uuid4()), "group_id": gid, "loan_cycle_id": c2_id, "amount_paid": 1500.0, "payment_status": "Paid"},
    ]
    cycles = [
        {"id": c1_id, "group_id": gid, "round_id": r1_id},
        {"id": c2_id, "group_id": gid, "round_id": r2_id},
    ]

    def _table(name):
        if name == "loan_cycles":
            q = MagicMock()
            def _exec():
                r = MagicMock()
                eq_calls = dict(c.args for c in q.eq.call_args_list)
                rows = list(cycles)
                if "round_id" in eq_calls:
                    rows = [x for x in rows if x.get("round_id") == eq_calls["round_id"]]
                r.data = rows
                return r
            q.execute.side_effect = _exec
            for m in ("select", "eq", "neq", "in_", "order", "range", "limit"):
                getattr(q, m).return_value = q
            return q
        return _make_query_mock({
            "groups": [renewed_group],
            "group_rounds": [round2],
            "collections": cols,
            "members": [{"id": str(uuid4()), "group_id": gid, "status": "Active"}],
            "settings": [],
        }.get(name, []))

    db = MagicMock()
    db.table.side_effect = _table

    g = GroupService(db).get_group_by_id(gid)
    assert g["current_round_number"] == 2
    assert g["scheme"]["scheme_name"] == "20k"
    assert g["weekly_installment"] == Decimal("1500")
    assert g["current_round_collected"] == Decimal("1500.00")
    assert g["lifetime_collected"] == Decimal("15180.00")
    assert g["total_collected"] == Decimal("1500.00")

    # Fail closed if renewed group's current round row is missing
    db_missing = MagicMock()
    db_missing.table.side_effect = lambda name: _make_query_mock({
        "groups": [renewed_group],
        "group_rounds": [],
    }.get(name, []))
    with pytest.raises(HTTPException) as exc:
        GroupService(db_missing).get_group_by_id(gid)
    assert exc.value.status_code == 500
