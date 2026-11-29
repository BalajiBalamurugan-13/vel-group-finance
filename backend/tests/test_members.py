"""
VEL Finance — Member Management Tests
======================================
Comprehensive tests for Member CRUD, single-active-group constraint,
loan cycle creation, loan transaction disbursement, late-joining calculations,
and group dynamic recalculations.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.endpoints.members import get_service
from app.main import create_application
from app.schemas.member import (
    MemberCreate,
    MemberStatus,
    MemberStatusUpdate,
    MemberUpdate,
)
from app.services.member_service import MemberService

# ── Mock Fixtures & Data ───────────────────────────────────────────────────────

MOCK_SCHEME_ID = str(uuid4())
MOCK_GROUP_ID = str(uuid4())
MOCK_MEMBER_ID = str(uuid4())
MOCK_CYCLE_ID = str(uuid4())
MOCK_TX_ID = str(uuid4())

MOCK_SCHEME = {
    "id": MOCK_SCHEME_ID,
    "scheme_name": "10K Standard",
    "description": "Standard 10K loan",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "note_cost": "100.00",
    "status": "Active",
    "created_at": "2026-08-15T12:00:00Z",
    "updated_at": "2026-08-15T12:00:00Z",
}

MOCK_ACTIVE_GROUP = {
    "id": MOCK_GROUP_ID,
    "scheme_id": MOCK_SCHEME_ID,
    "location": "PTM",
    "group_name": "PTM 1",
    "start_date": "2026-08-01",
    "status": "Active",
    "remarks": "Active group",
    "scheme": MOCK_SCHEME,
    "created_at": "2026-08-01T12:00:00Z",
    "updated_at": "2026-08-01T12:00:00Z",
}

MOCK_DRAFT_GROUP = {
    **MOCK_ACTIVE_GROUP,
    "id": str(uuid4()),
    "group_name": "PTM 2",
    "status": "Draft",
}

MOCK_CLOSED_GROUP = {
    **MOCK_ACTIVE_GROUP,
    "id": str(uuid4()),
    "group_name": "PTM 0",
    "status": "Closed",
}

MOCK_MEMBER = {
    "id": MOCK_MEMBER_ID,
    "group_id": MOCK_GROUP_ID,
    "member_name": "Murugan S",
    "phone_number": "9876543210",
    "address": "12, South Street, PTM",
    "photo_url": None,
    "nominee": "Lakshmi M",
    "id_proof": "AADHAAR-1234",
    "joined_week": 1,
    "joined_date": "2026-08-01",
    "status": "Active",
    "remarks": "Initial member",
    "group": MOCK_ACTIVE_GROUP,
    "created_at": "2026-08-01T12:00:00Z",
    "updated_at": "2026-08-01T12:00:00Z",
}


@pytest.fixture
def mock_service():
    return MagicMock(spec=MemberService)


@pytest.fixture
def client(mock_service):
    app = create_application()
    app.dependency_overrides[get_service] = lambda: mock_service
    return TestClient(app)


# ── API Router Tests ───────────────────────────────────────────────────────────

def test_list_members(client, mock_service):
    mock_service.get_members.return_value = [MOCK_MEMBER]
    response = client.get("/api/v1/members")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert len(response.json()["data"]) == 1
    assert response.json()["data"][0]["member_name"] == "Murugan S"


def test_list_members_with_filters(client, mock_service):
    mock_service.get_members.return_value = [MOCK_MEMBER]
    response = client.get(
        f"/api/v1/members?group_id={MOCK_GROUP_ID}&status=Active&search=Murugan"
    )
    assert response.status_code == 200
    mock_service.get_members.assert_called_once()


def test_get_member_by_id(client, mock_service):
    mock_service.get_member_by_id.return_value = MOCK_MEMBER
    response = client.get(f"/api/v1/members/{MOCK_MEMBER_ID}")
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["data"]["id"] == MOCK_MEMBER_ID


def test_create_member_endpoint(client, mock_service):
    mock_service.create_member.return_value = MOCK_MEMBER
    payload = {
        "group_id": MOCK_GROUP_ID,
        "member_name": "Murugan S",
        "phone_number": "9876543210",
        "address": "12, South Street, PTM",
        "nominee": "Lakshmi M",
    }
    response = client.post("/api/v1/members", json=payload)
    assert response.status_code == 201
    assert response.json()["success"] is True
    assert response.json()["data"]["member_name"] == "Murugan S"


def test_create_member_validation_errors(client, mock_service):
    # Missing required name
    payload = {
        "group_id": MOCK_GROUP_ID,
        "member_name": "   ",
        "phone_number": "9876543210",
        "address": "12, South Street",
    }
    response = client.post("/api/v1/members", json=payload)
    assert response.status_code == 422
    assert response.json()["success"] is False

    # Invalid phone (less than 5 digits)
    payload["member_name"] = "Murugan S"
    payload["phone_number"] = "12"
    response = client.post("/api/v1/members", json=payload)
    assert response.status_code == 422


def test_update_member_endpoint(client, mock_service):
    updated = {**MOCK_MEMBER, "address": "New Address"}
    mock_service.update_member.return_value = updated
    payload = {"address": "New Address"}
    response = client.put(f"/api/v1/members/{MOCK_MEMBER_ID}", json=payload)
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["data"]["address"] == "New Address"


def test_update_member_supports_group_id_reassignment(client, mock_service):
    new_group_id = str(uuid4())
    updated = {**MOCK_MEMBER, "group_id": new_group_id}
    mock_service.update_member.return_value = updated
    payload = {"group_id": new_group_id}
    response = client.put(f"/api/v1/members/{MOCK_MEMBER_ID}", json=payload)
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["data"]["group_id"] == new_group_id


def test_update_member_status_endpoint(client, mock_service):
    completed = {**MOCK_MEMBER, "status": "Completed"}
    mock_service.update_member_status.return_value = completed
    payload = {"status": "Completed"}
    response = client.patch(f"/api/v1/members/{MOCK_MEMBER_ID}/status", json=payload)
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert response.json()["data"]["status"] == "Completed"


# ── Service Layer Tests (Supabase Mock) ────────────────────────────────────────

@pytest.fixture
def mock_db():
    return MagicMock()


def test_service_calculate_joined_week():
    service = MemberService(MagicMock())

    # Group started on Business Start Date (Sunday, BW 1)
    bw1_start = date(2026, 8, 9)
    assert service.calculate_joined_week(bw1_start, date(2026, 8, 9), 18) == 1
    assert service.calculate_joined_week(bw1_start, date(2026, 8, 15), 18) == 1  # Sat of BW1 -> W1
    assert service.calculate_joined_week(bw1_start, date(2026, 8, 16), 18) == 2  # Sun of BW2 -> W2
    assert service.calculate_joined_week(bw1_start, date(2026, 9, 6), 18) == 5   # Sun of BW5 -> W5
    assert service.calculate_joined_week(bw1_start, bw1_start + timedelta(days=200), 18) == 18

    # Mid-week group start (Wednesday 2026-10-21, BW 11 -> group-relative W1)
    midweek_start = date(2026, 10, 21)
    assert service.calculate_joined_week(midweek_start, date(2026, 10, 20), 18) == 1  # Before start -> W1
    assert service.calculate_joined_week(midweek_start, date(2026, 10, 21), 18) == 1  # Start day -> W1
    assert service.calculate_joined_week(midweek_start, date(2026, 10, 24), 18) == 1  # Same Sun-Sat week -> W1
    assert service.calculate_joined_week(midweek_start, date(2026, 10, 25), 18) == 2  # Following Sun (BW12) -> W2
    assert service.calculate_joined_week(midweek_start, date(2026, 11, 4), 18) == 3   # Late joiner BW13 -> W3

    # Later global business week group (BW 13 start) still assigns W1 in its first week
    later_bw_start = date(2026, 11, 4)
    assert service.calculate_joined_week(later_bw_start, date(2026, 11, 4), 18) == 1
    assert service.calculate_joined_week(later_bw_start, date(2026, 11, 7), 18) == 1


def test_service_calculate_immediate_collection():
    service = MemberService(MagicMock())
    weekly = Decimal("760.00")

    # Week 1
    assert service.calculate_immediate_collection(1, weekly) == Decimal("760.00")

    # Week 5 (Per Formula 6: 5 × 760 = 3,800)
    assert service.calculate_immediate_collection(5, weekly) == Decimal("3800.00")


def test_service_create_member_in_draft_group(mock_db):
    """
    TC-MEM-001 / BR-025 / BR-026:
    Members CAN be added to a Draft group.  No loan cycle or loan transaction
    is created at this stage - disbursement happens when the group is activated.
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_DRAFT_GROUP]

    mock_member_exec = MagicMock()
    mock_member_exec.data = [{**MOCK_MEMBER, "group_id": MOCK_DRAFT_GROUP["id"], "joined_week": 1}]

    inserted_tables = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        else:
            def track_insert(*a, **kw):
                inserted_tables.append(table_name)
                return MagicMock(data=[])
            mock_tbl.insert.side_effect = track_insert
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_DRAFT_GROUP["id"],
        member_name="Murugan S",
        phone_number="9876543210",
        address="12, South Street, PTM",
    )
    result = service.create_member(data)

    assert result["member_name"] == "Murugan S"
    assert result.get("current_cycle") is None, "No loan cycle for Draft group member"
    assert "loan_cycles" not in inserted_tables, "loan_cycles must NOT be inserted for Draft"
    assert "loan_transactions" not in inserted_tables, "loan_transactions must NOT be inserted for Draft"


def test_service_create_member_in_draft_group_rejected(mock_db):
    """
    Closed and Completed groups must reject new member addition.
    Draft groups now ALLOW member addition (BR-025 / BR-026).
    This test verifies Closed group rejection (the terminal state).
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_CLOSED_GROUP]  # Closed, not Draft

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_CLOSED_GROUP["id"],
        member_name="Murugan S",
        phone_number="9876543210",
        address="12, South Street, PTM",
    )
    with pytest.raises(HTTPException) as exc:
        service.create_member(data)

    assert exc.value.status_code == 400
    assert "draft or active" in exc.value.detail.lower()


def test_service_create_member_in_active_group_creates_disbursement(mock_db):
    """
    Adding member to Active group (TC-MEM-002 / BR-009 / BR-012):
    Creates Member + Loan Cycle + Loan Transaction (cash_given = loan_amount - note_cost).
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_ACTIVE_GROUP]

    mock_member_exec = MagicMock()
    mock_member_exec.data = [MOCK_MEMBER]

    mock_cycle_exec = MagicMock()
    mock_cycle_exec.data = [{
        "id": MOCK_CYCLE_ID,
        "member_id": MOCK_MEMBER_ID,
        "group_id": MOCK_GROUP_ID,
        "scheme_id": MOCK_SCHEME_ID,
        "cycle_number": 1,
        "status": "Active",
    }]

    mock_tx_exec = MagicMock()
    mock_tx_exec.data = [{
        "id": MOCK_TX_ID,
        "loan_cycle_id": MOCK_CYCLE_ID,
        "member_id": MOCK_MEMBER_ID,
        "loan_amount": 10000.00,
        "note_cost": 100.00,
        "cash_given": 9900.00,
        "disbursement_date": "2026-08-01",
    }]

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        elif table_name == "loan_cycles":
            mock_tbl.insert.return_value.execute.return_value = mock_cycle_exec
        elif table_name == "loan_transactions":
            mock_tbl.insert.return_value.execute.return_value = mock_tx_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_GROUP_ID,
        member_name="Murugan S",
        phone_number="9876543210",
        address="12, South Street, PTM",
        joined_date=date(2026, 8, 1),
    )
    result = service.create_member(data)
    assert result["member_name"] == "Murugan S"
    assert result["cash_given"] == Decimal("9900.00")
    assert result["loan_amount"] == Decimal("10000.00")
    assert result["note_cost"] == Decimal("100.00")
    assert result["current_cycle"]["loan_transaction"]["cash_given"] == 9900.00


def test_service_create_member_late_joining_week_5(mock_db):
    """
    Late joining in Week 5 (BR-020, BR-022, BR-023, TC-MEM-003):
    Calculates joined_week=5 and immediate_collection = 5 × 760 = 3800.
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_ACTIVE_GROUP]  # start_date: 2026-08-01

    # Joined 28 days later (Week 5)
    week_5_date = date(2026, 8, 29)
    week_5_member = {
        **MOCK_MEMBER,
        "joined_week": 5,
        "joined_date": week_5_date.isoformat(),
    }

    mock_member_exec = MagicMock()
    mock_member_exec.data = [week_5_member]

    mock_cycle_exec = MagicMock()
    mock_cycle_exec.data = [{"id": MOCK_CYCLE_ID, "cycle_number": 1}]

    mock_tx_exec = MagicMock()
    mock_tx_exec.data = [{"id": MOCK_TX_ID, "cash_given": 9900.00}]

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        elif table_name == "loan_cycles":
            mock_tbl.insert.return_value.execute.return_value = mock_cycle_exec
        elif table_name == "loan_transactions":
            mock_tbl.insert.return_value.execute.return_value = mock_tx_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_GROUP_ID,
        member_name="Late Joiner",
        phone_number="9876543211",
        address="15, Market Road",
        joined_date=week_5_date,
    )
    result = service.create_member(data)
    assert result["joined_week"] == 5
    assert result["immediate_collection"] == Decimal("3800.00")  # 5 × 760


def test_service_create_member_same_phone_number_allowed(mock_db):
    """
    Requirement 7: Multiple members may share the same 10-digit phone number.
    Member A and Member B both with 9876543210 must be allowed.
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_ACTIVE_GROUP]

    mock_member_exec = MagicMock()
    mock_member_exec.data = [{
        **MOCK_MEMBER,
        "id": str(uuid4()),
        "member_name": "Member B",
        "phone_number": "9876543210",
    }]

    mock_cycle_exec = MagicMock()
    mock_cycle_exec.data = [{"id": str(uuid4()), "cycle_number": 1}]

    mock_tx_exec = MagicMock()
    mock_tx_exec.data = [{"id": str(uuid4()), "cash_given": 9900.00}]

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        elif table_name == "loan_cycles":
            mock_tbl.insert.return_value.execute.return_value = mock_cycle_exec
        elif table_name == "loan_transactions":
            mock_tbl.insert.return_value.execute.return_value = mock_tx_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_GROUP_ID,
        member_name="Member B",
        phone_number="9876543210",
        address="12, South Street, PTM",
    )
    result = service.create_member(data)
    assert result["phone_number"] == "9876543210"
    assert result["member_name"] == "Member B"


def test_service_create_member_closed_group_rejected(mock_db):
    """Cannot add member to a closed group."""
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_CLOSED_GROUP]
    mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value = mock_group_exec

    data = MemberCreate(
        group_id=MOCK_CLOSED_GROUP["id"],
        member_name="Murugan S",
        phone_number="9876543210",
        address="12, South Street, PTM",
    )
    with pytest.raises(HTTPException) as exc:
        service.create_member(data)

    assert exc.value.status_code == 400
    assert "draft or active" in exc.value.detail.lower() or "closed" in exc.value.detail.lower()


def test_service_update_member_status_lifecycle(mock_db):
    """Member status: Active -> Completed -> Closed."""
    service = MemberService(mock_db)

    mock_get_exec = MagicMock()
    mock_get_exec.data = [MOCK_MEMBER]

    mock_cycle_exec = MagicMock()
    mock_cycle_exec.data = []

    mock_update_exec = MagicMock()
    mock_update_exec.data = [{**MOCK_MEMBER, "status": "Completed"}]

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_get_exec
            mock_tbl.update.return_value.eq.return_value.execute.return_value = mock_update_exec
        elif table_name == "loan_cycles":
            mock_tbl.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value = mock_cycle_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    result = service.update_member_status(
        MOCK_MEMBER_ID, MemberStatusUpdate(status=MemberStatus.COMPLETED)
    )
    assert result["status"] == "Completed"


def test_service_update_member_status_invalid_transition(mock_db):
    """Transition from Closed is blocked (terminal state)."""
    service = MemberService(mock_db)

    closed_member = {**MOCK_MEMBER, "status": "Closed"}
    mock_db.table.return_value.select.return_value.eq.return_value.execute.return_value.data = [
        closed_member
    ]
    mock_db.table.return_value.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = []

    with pytest.raises(HTTPException) as exc:
        service.update_member_status(
            MOCK_MEMBER_ID, MemberStatusUpdate(status=MemberStatus.ACTIVE)
        )

    assert exc.value.status_code == 400
    assert "invalid member status transition" in exc.value.detail.lower()


def test_service_create_member_same_phone_in_closed_group_allowed(mock_db):
    """
    BR-007: If a member's previous group is 'Closed', they are allowed to
    enroll in a new active group with the same phone number.
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_ACTIVE_GROUP]

    # Existing member in a CLOSED group
    mock_dup_exec = MagicMock()
    mock_dup_exec.data = [
        {
            "id": str(uuid4()),
            "status": "Active",
            "group": {"id": str(uuid4()), "status": "Closed"},
        }
    ]

    mock_member_exec = MagicMock()
    mock_member_exec.data = [MOCK_MEMBER]

    mock_cycle_exec = MagicMock()
    mock_cycle_exec.data = [{"id": MOCK_CYCLE_ID, "cycle_number": 1}]

    mock_tx_exec = MagicMock()
    mock_tx_exec.data = [{"id": MOCK_TX_ID, "cash_given": 9900.00}]

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.select.return_value.eq.return_value.eq.return_value.execute.return_value = mock_dup_exec
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        elif table_name == "loan_cycles":
            mock_tbl.insert.return_value.execute.return_value = mock_cycle_exec
        elif table_name == "loan_transactions":
            mock_tbl.insert.return_value.execute.return_value = mock_tx_exec
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_GROUP_ID,
        member_name="Murugan S",
        phone_number="9876543210",
        address="12, South Street, PTM",
    )
    result = service.create_member(data)
    assert result["member_name"] == "Murugan S"
    assert result["cash_given"] == Decimal("9900.00")


def test_member_close_cascades_to_loan_cycle(mock_db):
    """
    Closing a member must also close their Active loan cycles so they are
    excluded from total_outstanding on the Dashboard.
    Financial records are preserved (not deleted); only status is updated.
    """
    service = MemberService(mock_db)

    mock_get_exec = MagicMock()
    mock_get_exec.data = [MOCK_MEMBER]

    mock_cycle_get_exec = MagicMock()
    mock_cycle_get_exec.data = [{"id": MOCK_CYCLE_ID, "cycle_number": 1, "loan_transactions": []}]

    mock_update_member_exec = MagicMock()
    mock_update_member_exec.data = [{**MOCK_MEMBER, "status": "Closed"}]

    mock_cycle_close_exec = MagicMock()
    mock_cycle_close_exec.data = [{"id": MOCK_CYCLE_ID, "status": "Closed"}]

    loan_cycle_close_called = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_get_exec
            mock_tbl.update.return_value.eq.return_value.execute.return_value = mock_update_member_exec
        elif table_name == "loan_cycles":
            mock_tbl.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value = mock_cycle_get_exec
            def close_cycle(*a, **kw):
                loan_cycle_close_called.append(True)
                return mock_cycle_close_exec
            mock_tbl.update.return_value.eq.return_value.eq.return_value.execute.side_effect = close_cycle
        return mock_tbl

    mock_db.table.side_effect = table_router

    result = service.update_member_status(
        MOCK_MEMBER_ID, MemberStatusUpdate(status=MemberStatus.CLOSED)
    )
    assert result["status"] == "Closed"
    assert loan_cycle_close_called, "Loan cycles must be closed when member is closed"


def test_service_create_member_draft_group_no_loan_records(mock_db):
    """
    Adding a member to a Draft group must NEVER insert loan_cycles or
    loan_transactions rows.  Financial records are only created on group activation.
    """
    service = MemberService(mock_db)

    mock_group_exec = MagicMock()
    mock_group_exec.data = [MOCK_DRAFT_GROUP]

    mock_member_exec = MagicMock()
    mock_member_exec.data = [{**MOCK_MEMBER, "group_id": MOCK_DRAFT_GROUP["id"], "joined_week": 1}]

    inserted_tables = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = mock_group_exec
        elif table_name == "members":
            mock_tbl.insert.return_value.execute.return_value = mock_member_exec
        else:
            def record_insert(*args, **kwargs):
                inserted_tables.append(table_name)
                return MagicMock(data=[])
            mock_tbl.insert.side_effect = record_insert
        return mock_tbl

    mock_db.table.side_effect = table_router

    data = MemberCreate(
        group_id=MOCK_DRAFT_GROUP["id"],
        member_name="Draft Member",
        phone_number="9876543215",
        address="5, Main Road",
    )
    result = service.create_member(data)

    assert result is not None
    assert "loan_cycles" not in inserted_tables, "No loan_cycles insert for Draft member"
    assert "loan_transactions" not in inserted_tables, "No loan_transactions insert for Draft member"


def test_service_update_member_joined_date_recalculates_joined_week(mock_db):
    """Correcting joined_date recalculates joined_week relative to current group start_date."""
    service = MemberService(mock_db)
    cur_member = {
        **MOCK_MEMBER,
        "group_id": MOCK_GROUP_ID,
        "joined_date": "2026-10-21",
        "joined_week": 11,
        "group": {
            "id": MOCK_GROUP_ID,
            "group_name": "GRP-0060",
            "location": "KVN",
            "status": "Active",
            "start_date": "2026-10-21",
            "scheme_id": MOCK_SCHEME_ID,
            "scheme": {"total_weeks": 18},
        },
    }

    captured_updates = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[cur_member])
            def capture_update(payload):
                captured_updates.append(payload)
                chain = MagicMock()
                chain.eq.return_value.execute.return_value = MagicMock(
                    data=[{**cur_member, **payload}]
                )
                return chain
            mock_tbl.update.side_effect = capture_update
        return mock_tbl

    mock_db.table.side_effect = table_router

    # Same group start 2026-10-21 (Wed, BW11), corrected joined_date 2026-11-01 (Sun, BW13) -> W3
    result = service.update_member(
        UUID(MOCK_MEMBER_ID),
        MemberUpdate(joined_date=date(2026, 11, 1)),
    )
    assert len(captured_updates) == 1
    assert captured_updates[0]["joined_date"] == "2026-11-01"
    assert captured_updates[0]["joined_week"] == 3
    assert result["joined_week"] == 3


def test_service_update_member_group_transfer_recalculates_joined_week(mock_db):
    """Transferring a member to another Active group recalculates joined_week vs target start_date."""
    service = MemberService(mock_db)
    target_gid = str(uuid4())
    cur_member = {
        **MOCK_MEMBER,
        "group_id": MOCK_GROUP_ID,
        "joined_date": "2026-10-25",  # Sun BW 12
        "joined_week": 1,
        "group": {
            "id": MOCK_GROUP_ID,
            "group_name": "Old Group",
            "location": "PTM",
            "status": "Active",
            "start_date": "2026-10-25",
            "scheme_id": MOCK_SCHEME_ID,
            "scheme": {"total_weeks": 18},
        },
    }
    target_group = {
        "id": target_gid,
        "group_name": "Target Group",
        "location": "KVN",
        "status": "Active",
        "start_date": "2026-10-12",  # Mon BW 10 -> 2026-10-25 (BW 12) is W3
        "scheme_id": MOCK_SCHEME_ID,
        "scheme": {"total_weeks": 18},
    }

    captured_updates = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[cur_member])
            def capture_update(payload):
                captured_updates.append(payload)
                chain = MagicMock()
                chain.eq.return_value.execute.return_value = MagicMock(
                    data=[{**cur_member, **payload}]
                )
                return chain
            mock_tbl.update.side_effect = capture_update
        elif table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[target_group])
        return mock_tbl

    mock_db.table.side_effect = table_router

    result = service.update_member(
        UUID(MOCK_MEMBER_ID),
        MemberUpdate(group_id=UUID(target_gid)),
    )
    assert captured_updates[0]["group_id"] == target_gid
    assert captured_updates[0]["joined_week"] == 3
    assert result["joined_week"] == 3


def test_service_update_member_transfer_and_joined_date_together(mock_db):
    """Changing both group_id and joined_date uses the new joined_date and new target group."""
    service = MemberService(mock_db)
    target_gid = str(uuid4())
    cur_member = {
        **MOCK_MEMBER,
        "group_id": MOCK_GROUP_ID,
        "joined_date": "2026-10-12",
        "joined_week": 3,
        "group": {
            "id": MOCK_GROUP_ID,
            "group_name": "Old Group",
            "location": "PTM",
            "status": "Active",
            "start_date": "2026-10-12",
            "scheme_id": MOCK_SCHEME_ID,
            "scheme": {"total_weeks": 18},
        },
    }
    target_group = {
        "id": target_gid,
        "group_name": "New Group",
        "location": "KVN",
        "status": "Active",
        "start_date": "2026-11-04",  # Wed BW 13
        "scheme_id": MOCK_SCHEME_ID,
        "scheme": {"total_weeks": 18},
    }

    captured_updates = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[cur_member])
            def capture_update(payload):
                captured_updates.append(payload)
                chain = MagicMock()
                chain.eq.return_value.execute.return_value = MagicMock(
                    data=[{**cur_member, **payload}]
                )
                return chain
            mock_tbl.update.side_effect = capture_update
        elif table_name == "groups":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[target_group])
        return mock_tbl

    mock_db.table.side_effect = table_router

    result = service.update_member(
        UUID(MOCK_MEMBER_ID),
        MemberUpdate(group_id=UUID(target_gid), joined_date=date(2026, 11, 7)),
    )
    assert captured_updates[0]["joined_date"] == "2026-11-07"
    assert captured_updates[0]["joined_week"] == 1
    assert result["joined_week"] == 1


def test_service_update_member_unrelated_fields_preserve_joined_week(mock_db):
    """Unrelated profile edits must never overwrite historical joined_week (e.g., M-0076)."""
    service = MemberService(mock_db)
    cur_member = {
        **MOCK_MEMBER,
        "member_code": "M-0076",
        "group_id": MOCK_GROUP_ID,
        "joined_date": "2026-09-30",
        "joined_week": 1,
        "group": {
            "id": MOCK_GROUP_ID,
            "group_name": "Historical Group",
            "location": "PTM",
            "status": "Active",
            "start_date": "2026-09-20",
            "scheme_id": MOCK_SCHEME_ID,
            "scheme": {"total_weeks": 18},
        },
    }

    captured_updates = []

    def table_router(table_name):
        mock_tbl = MagicMock()
        if table_name == "members":
            mock_tbl.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[cur_member])
            def capture_update(payload):
                captured_updates.append(payload)
                chain = MagicMock()
                chain.eq.return_value.execute.return_value = MagicMock(
                    data=[{**cur_member, **payload}]
                )
                return chain
            mock_tbl.update.side_effect = capture_update
        return mock_tbl

    mock_db.table.side_effect = table_router

    result = service.update_member(
        UUID(MOCK_MEMBER_ID),
        MemberUpdate(member_name="Kavitha Updated", remarks="Verified"),
    )
    assert captured_updates == [{"member_name": "Kavitha Updated", "remarks": "Verified"}]
    assert "joined_week" not in captured_updates[0]
    assert result["joined_week"] == 1
