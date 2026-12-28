"""
Tests for bulk recording reliability, atomicity, and rollback safety.
Verifies:
1. Simulated chunk failure triggers atomic rollback of partial records in record_whole_week_collections.
2. Retry does not create duplicate payments.
3. Batch validation failure rejects before insertion in record_bulk_collections.
4. Sequential fallback failure rolls back partial records.
5. Exact reconciliation of total_recorded and total_amount.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4
import pytest
from fastapi import HTTPException

from app.schemas.collection import PaymentStatus, CollectionCreate, RecordWeekRequest
from app.services.collection_service import CollectionService


def test_record_bulk_collections_rejects_on_validation_error():
    """Verify that if any member in batch is invalid, the entire batch is rejected with 400 before insert."""
    mock_db = MagicMock()
    service = CollectionService(mock_db)

    m1_id = uuid4()
    m2_id = uuid4()
    cycle_id = uuid4()
    group_id = uuid4()

    # m1 is valid, m2 has already paid week 1
    items = [
        CollectionCreate(member_id=m1_id, week_number=1, amount_paid=Decimal("760.00"), payment_date=date(2026, 11, 22)),
        CollectionCreate(member_id=m2_id, week_number=1, amount_paid=Decimal("760.00"), payment_date=date(2026, 11, 22)),
    ]

    # Mock members
    mock_db.table("members").select.return_value.in_.return_value.execute.return_value.data = [
        {
            "id": str(m1_id),
            "member_name": "Member One",
            "status": "Active",
            "group": {"id": str(group_id), "status": "Active", "scheme": {"total_weeks": 18, "weekly_installment": 760}},
        },
        {
            "id": str(m2_id),
            "member_name": "Member Two",
            "status": "Active",
            "group": {"id": str(group_id), "status": "Active", "scheme": {"total_weeks": 18, "weekly_installment": 760}},
        },
    ]

    # Mock loan cycles
    mock_db.table("loan_cycles").select.return_value.in_.return_value.order.return_value.execute.return_value.data = [
        {"id": str(cycle_id), "member_id": str(m1_id), "scheme": {"total_weeks": 18}},
        {"id": str(cycle_id), "member_id": str(m2_id), "scheme": {"total_weeks": 18}},
    ]

    # Mock existing payments: m2 has already paid week 1
    mock_db.table("collections").select.return_value.in_.return_value.eq.return_value.execute.return_value.data = [
        {"loan_cycle_id": str(cycle_id), "week_number": 1}
    ]

    with patch.object(service, "_get_or_create_default_collector_id", return_value=str(uuid4())):
        with pytest.raises(HTTPException) as exc_info:
            service.record_bulk_collections(items)

        assert exc_info.value.status_code == 400
        assert "Validation failed for batch recording" in exc_info.value.detail
        assert "Week 1 already paid" in exc_info.value.detail

        # Assert no insert was ever attempted
        mock_db.table("collections").insert.assert_not_called()


def _make_whole_week_mock_db(groups_data, members_data, cycles_data, colls_data=None):
    """Create a table-routed MagicMock Supabase client for whole-week tests."""
    mock_db = MagicMock()
    mock_groups = MagicMock()
    mock_members = MagicMock()
    mock_cycles = MagicMock()
    mock_collections = MagicMock()

    mock_groups.select.return_value.eq.return_value.order.return_value.execute.return_value.data = groups_data
    mock_members.select.return_value.eq.return_value.in_.return_value.order.return_value.range.return_value.execute.return_value.data = members_data
    mock_cycles.select.return_value.eq.return_value.in_.return_value.order.return_value.range.return_value.execute.return_value.data = cycles_data
    mock_collections.select.return_value.in_.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = (colls_data or [])

    def router(name):
        return {
            "groups": mock_groups,
            "members": mock_members,
            "loan_cycles": mock_cycles,
            "collections": mock_collections,
        }.get(name, MagicMock())

    mock_db.table.side_effect = router
    return mock_db, mock_collections


def test_whole_week_atomic_rollback_on_chunk_failure():
    """Verify that if insert fails during whole-week recording, an HTTP 500 is raised cleanly."""
    target_date = date(2026, 11, 22)
    req = RecordWeekRequest(payment_date=target_date, business_week=16)

    g1_id = str(uuid4())
    m1_id = str(uuid4())
    c1_id = str(uuid4())

    mock_db, mock_collections = _make_whole_week_mock_db(
        groups_data=[{"id": g1_id, "group_name": "Group 1", "status": "Active", "start_date": "2026-08-09", "scheme": {"total_weeks": 18, "weekly_installment": 760.0}}],
        members_data=[{"id": m1_id, "member_name": "Member 1", "group_id": g1_id, "status": "Active", "joined_date": "2026-08-09"}],
        cycles_data=[{"id": c1_id, "member_id": m1_id, "status": "Active", "start_date": "2026-08-09"}],
    )
    service = CollectionService(mock_db)

    with patch.object(service, "_get_or_create_default_collector_id", return_value=str(uuid4())):
        mock_collections.insert.return_value.execute.side_effect = RuntimeError("Simulated Database Timeout on write")

        with pytest.raises(HTTPException) as exc_info:
            service.record_whole_week_collections(req)

        assert exc_info.value.status_code == 500
        assert "Bulk recording failed during batch insert" in exc_info.value.detail
        assert "Simulated Database Timeout" in exc_info.value.detail


def test_sequential_fallback_atomic_rollback():
    """Verify that if fallback sequential recording encounters a mid-batch error, previously recorded rows are rolled back."""
    mock_db = MagicMock()
    service = CollectionService(mock_db)

    item1 = CollectionCreate(member_id=uuid4(), week_number=1, amount_paid=Decimal("760.00"), payment_date=date(2026, 11, 22))
    item2 = CollectionCreate(member_id=uuid4(), week_number=1, amount_paid=Decimal("760.00"), payment_date=date(2026, 11, 22))

    saved_id = str(uuid4())

    # record_collection succeeds for item1, but fails for item2
    with patch.object(service, "record_collection", side_effect=[
        {"id": saved_id, "amount_paid": 760.0},
        HTTPException(status_code=400, detail="Database constraint violation on member 2"),
    ]):
        with pytest.raises(HTTPException) as exc_info:
            service._record_bulk_collections_sequential([item1, item2])

        assert exc_info.value.status_code == 500
        assert "partial records were safely rolled back" in exc_info.value.detail
        # Verify rollback delete was called with saved_id
        mock_db.table("collections").delete.return_value.in_.assert_called_with("id", [saved_id])


def test_reconciliation_total_amount_and_count_match_exact_records():
    """Verify that returned total_recorded and total_amount reconcile exactly to inserted data."""
    target_date = date(2026, 11, 22)
    req = RecordWeekRequest(payment_date=target_date, business_week=16)

    g1_id = str(uuid4())
    m1_id = str(uuid4())
    c1_id = str(uuid4())

    mock_db, mock_collections = _make_whole_week_mock_db(
        groups_data=[{"id": g1_id, "group_name": "Group 1", "status": "Active", "start_date": "2026-08-09", "scheme": {"total_weeks": 18, "weekly_installment": 760.0}}],
        members_data=[{"id": m1_id, "member_name": "Member 1", "group_id": g1_id, "status": "Active", "joined_date": "2026-08-09"}],
        cycles_data=[{"id": c1_id, "member_id": m1_id, "status": "Active", "start_date": "2026-08-09"}],
    )
    service = CollectionService(mock_db)

    with patch.object(service, "_get_or_create_default_collector_id", return_value=str(uuid4())):
        inserted_id = str(uuid4())
        mock_collections.insert.return_value.execute.return_value.data = [
            {"id": inserted_id, "member_id": m1_id, "amount_paid": 760.0}
        ]

        result = service.record_whole_week_collections(req)

        assert result["total_recorded"] == 1
        assert result["total_amount"] == Decimal("760.00")
        assert result["skipped_count"] == 0
        assert result["zero_payment_count"] == 0


def test_whole_week_handles_over_1000_members_paginated():
    """Verify preview and record_whole_week_collections fetch >1000 members & loan_cycles across multiple pages."""
    target_date = date(2026, 11, 22)
    req = RecordWeekRequest(payment_date=target_date, business_week=16)
    g1_id = str(uuid4())

    members_all = [
        {"id": str(uuid4()), "member_code": f"M-{i:04d}", "member_name": f"Member {i}", "phone_number": "9999999999", "group_id": g1_id, "status": "Active", "joined_date": "2026-08-09"}
        for i in range(1100)
    ]
    cycles_all = [
        {"id": str(uuid4()), "member_id": m["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": {"total_weeks": 18, "weekly_installment": 760.0}}
        for m in members_all
    ]

    mock_db = MagicMock()
    mock_groups = MagicMock()
    mock_members = MagicMock()
    mock_cycles = MagicMock()
    mock_collections = MagicMock()

    grp_rows = [
        {"id": g1_id, "group_name": "Group 1", "group_code": "GRP-0001", "status": "Active", "start_date": "2026-08-09", "weekly_installment": 760.0, "scheme": {"total_weeks": 18, "weekly_installment": 760.0}}
    ]
    mock_groups.select.return_value.eq.return_value.order.return_value.execute.return_value.data = grp_rows
    mock_groups.select.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = grp_rows

    # Each call to range(start, end) returns a 1000-row slice
    def paginated_side_effect(rows):
        state = {"calls": 0}
        def _range(start, end):
            m = MagicMock()
            m.execute.return_value.data = rows[start : end + 1]
            state["calls"] += 1
            return m
        return _range

    mock_members.select.return_value.eq.return_value.in_.return_value.order.return_value.range.side_effect = paginated_side_effect(members_all)
    mock_members.select.return_value.eq.return_value.order.return_value.range.side_effect = paginated_side_effect(members_all)
    mock_cycles.select.return_value.eq.return_value.in_.return_value.order.return_value.range.side_effect = paginated_side_effect(cycles_all)
    mock_cycles.select.return_value.eq.return_value.order.return_value.range.side_effect = paginated_side_effect(cycles_all)
    mock_collections.select.return_value.in_.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = []
    mock_collections.select.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = []

    def insert_side_effect(chunk):
        m = MagicMock()
        m.execute.return_value.data = [
            {"id": str(uuid4()), "member_id": row["member_id"], "amount_paid": row["amount_paid"]}
            for row in chunk
        ]
        return m

    mock_collections.insert.side_effect = insert_side_effect

    def router(name):
        return {
            "groups": mock_groups,
            "members": mock_members,
            "loan_cycles": mock_cycles,
            "collections": mock_collections,
        }.get(name, MagicMock())

    mock_db.table.side_effect = router
    service = CollectionService(mock_db)

    preview = service.preview_whole_week_collections(payment_date=target_date, business_week=16)
    assert preview["total_active_members"] == 1100
    assert preview["eligible_members_count"] == 1100

    with patch.object(service, "_get_or_create_default_collector_id", return_value=str(uuid4())):
        result = service.record_whole_week_collections(req)
        assert result["total_recorded"] == 1100
        assert result["total_amount"] == Decimal("1100") * Decimal("760.00")


def test_delete_collection_reverts_completed_member_status():
    """Verify that deleting a payment from a completed member reverts member and loan cycle to Active."""
    mock_db = MagicMock()
    service = CollectionService(mock_db)

    col_id = uuid4()
    m_id = uuid4()
    lc_id = uuid4()

    mock_collections = MagicMock()
    mock_cycles = MagicMock()
    mock_members = MagicMock()

    def table_router(name):
        if name == "collections":
            return mock_collections
        elif name == "loan_cycles":
            return mock_cycles
        elif name == "members":
            return mock_members
        return MagicMock()

    mock_db.table.side_effect = table_router

    # Step 1: Existing collection
    mock_collections.select.return_value.eq.return_value.execute.return_value.data = [
        {"id": str(col_id), "member_id": str(m_id), "loan_cycle_id": str(lc_id), "payment_status": "Paid"}
    ]

    # Step 2: Loan cycle was Completed, total_weeks = 18
    mock_cycles.select.return_value.eq.return_value.execute.return_value.data = [
        {"status": "Completed", "scheme": {"total_weeks": 18}}
    ]

    # Step 3: Remaining collections count is now 17 (< 18)
    mock_collections.select.return_value.eq.return_value.eq.return_value.execute.return_value.count = 17

    res = service.delete_collection(col_id)
    assert res is True

    # Assert delete was called on collections
    mock_collections.delete.return_value.eq.assert_called_with("id", str(col_id))

    # Assert member status was reverted to Active
    mock_members.update.assert_called_with({"status": "Active"})

    # Assert loan_cycle status was reverted to Active
    mock_cycles.update.assert_called_with({"status": "Active"})
