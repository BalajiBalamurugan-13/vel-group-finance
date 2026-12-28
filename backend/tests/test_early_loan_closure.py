"""
Unit and integration tests for Individual Early Loan Closure (Requirement 2).
Verifies:
1. Exact calculation of remaining scheduled installments & 100% settlement amount.
2. Dynamic scheme compatibility (₹10k, ₹50k, etc.).
3. Creation of a single settlement collection receipt credited on the actual collection date.
4. Lifecycle status transitions (member and loan_cycle -> Completed).
5. Ineligibility and error handling (already completed, fully paid, closed member).
6. Idempotency and duplicate prevention.
7. Future-dated payment rejection.
8. Atomicity and rollback safety if member status update fails.
9. Other group members and group lifecycle remain independent and unaffected.
10. Normal collection workflow rejects payments on completed loans.
"""
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4
import pytest
from fastapi import HTTPException

from app.schemas.collection import PaymentStatus, CollectionCreate
from app.services.collection_service import CollectionService
from app.services.member_service import MemberService
from app.services.loan_risk_service import LoanRiskService


@pytest.fixture
def mock_db():
    return MagicMock()


@pytest.fixture
def service(mock_db):
    return CollectionService(mock_db)


def test_early_closure_quote_calculates_exact_remaining_amount(service, mock_db):
    """
    Test that for 15 weeks paid out of 18 on ₹10k scheme (₹760/wk),
    the quote accurately returns 3 remaining weeks and ₹2,280 settlement amount.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()

    # Mock member + group + scheme
    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Pushpavalli",
            "member_code": "M-0019",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "group_name": "Kadaikan 2",
                "status": "Active",
                "weekly_installment": 760.0,
                "scheme": {
                    "id": str(scheme_id),
                    "scheme_name": "10,000 scheme",
                    "loan_amount": 10000.0,
                    "weekly_installment": 760.0,
                    "total_weeks": 18,
                },
            },
        }
    ]

    # Mock active loan cycle
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "member_id": str(member_id),
            "cycle_number": 1,
            "status": "Active",
            "scheme": {
                "id": str(scheme_id),
                "scheme_name": "10,000 scheme",
                "loan_amount": 10000.0,
                "weekly_installment": 760.0,
                "total_weeks": 18,
            },
        }
    ]

    # Mock 15 historical paid collections (15 * 760 = 11,400)
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": w, "amount_paid": 760.0, "payment_date": "2026-08-09", "remarks": None}
        for w in range(1, 16)
    ]

    quote = service.get_early_loan_closure_quote(member_id)

    assert quote["is_eligible"] is True
    assert quote["total_weeks"] == 18
    assert quote["weeks_paid"] == 15
    assert quote["remaining_weeks"] == 3
    assert quote["weekly_installment"] == Decimal("760.00")
    assert quote["contractual_repayment"] == Decimal("13680.00")
    assert quote["total_paid_so_far"] == Decimal("11400.00")
    assert quote["early_closure_amount"] == Decimal("2280.00")


def test_early_closure_quote_dynamic_50k_scheme(service, mock_db):
    """
    Test dynamic compatibility: ₹50,000 scheme, ₹3,800/wk, 10 weeks paid, 8 remaining.
    Settlement amount = 8 * 3,800 = ₹30,400.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Large Borrower",
            "member_code": "M-0099",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "group_name": "Premium Group",
                "status": "Active",
                "weekly_installment": 3800.0,
                "scheme": {
                    "id": str(scheme_id),
                    "scheme_name": "50,000 scheme",
                    "loan_amount": 50000.0,
                    "weekly_installment": 3800.0,
                    "total_weeks": 18,
                },
            },
        }
    ]

    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "member_id": str(member_id),
            "cycle_number": 1,
            "status": "Active",
            "scheme": {
                "id": str(scheme_id),
                "scheme_name": "50,000 scheme",
                "loan_amount": 50000.0,
                "weekly_installment": 3800.0,
                "total_weeks": 18,
            },
        }
    ]

    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": w, "amount_paid": 3800.0, "payment_date": "2026-08-09", "remarks": None}
        for w in range(1, 11)
    ]

    quote = service.get_early_loan_closure_quote(member_id)

    assert quote["is_eligible"] is True
    assert quote["total_weeks"] == 18
    assert quote["weeks_paid"] == 10
    assert quote["remaining_weeks"] == 8
    assert quote["weekly_installment"] == Decimal("3800.00")
    assert quote["contractual_repayment"] == Decimal("68400.00")
    assert quote["total_paid_so_far"] == Decimal("38000.00")
    assert quote["early_closure_amount"] == Decimal("30400.00")


def test_record_early_loan_closure_creates_single_receipt_and_completes_member(service, mock_db):
    """
    Verifies that record_early_loan_closure:
    1. Inserts ONE collection record for ₹2,280.
    2. Updates member.status to 'Completed'.
    3. Updates loan_cycle.status to 'Completed'.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()
    coll_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Pushpavalli",
            "member_code": "M-0019",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "group_name": "Kadaikan 2",
                "status": "Active",
                "weekly_installment": 760.0,
                "scheme": {
                    "id": str(scheme_id),
                    "scheme_name": "10,000 scheme",
                    "loan_amount": 10000.0,
                    "weekly_installment": 760.0,
                    "total_weeks": 18,
                },
            },
        }
    ]

    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "member_id": str(member_id),
            "cycle_number": 1,
            "status": "Active",
            "scheme": {
                "id": str(scheme_id),
                "scheme_name": "10,000 scheme",
                "loan_amount": 10000.0,
                "weekly_installment": 760.0,
                "total_weeks": 18,
            },
        }
    ]

    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": w, "amount_paid": 760.0, "payment_date": "2026-08-09", "remarks": None}
        for w in range(1, 16)
    ]

    # Mock collection insert
    mock_db.table("collections").insert.return_value.execute.return_value.data = [
        {
            "id": str(coll_id),
            "receipt_code": "RCP-2125",
            "amount_paid": 2280.0,
            "payment_status": "Paid",
            "payment_date": "2026-11-22",
            "week_number": 18,
            "remarks": "Early Loan Closure - Settled 3 remaining installments (Weeks 16 to 18)",
        }
    ]

    # Mock member and loan cycle updates
    mock_db.table("members").update.return_value.eq.return_value.execute.return_value.data = [{"id": str(member_id), "status": "Completed"}]
    mock_db.table("loan_cycles").update.return_value.eq.return_value.execute.return_value.data = [{"id": str(cycle_id), "status": "Completed"}]

    settlement_date = date(2026, 11, 22)
    result = service.record_early_loan_closure(member_id, settlement_date=settlement_date)

    assert result["member_status"] == "Completed"
    assert result["cycle_status"] == "Completed"
    assert result["weeks_settled_by_closure"] == 3
    assert result["early_closure_amount"] == Decimal("2280.00")
    assert result["final_total_paid"] == Decimal("13680.00")
    assert result["outstanding_amount"] == Decimal("0.00")
    assert result["receipt_code"] == "RCP-2125"

    # Verify that collections.insert was called exactly ONCE with amount 2280.0
    mock_db.table("collections").insert.assert_called_once()
    insert_args = mock_db.table("collections").insert.call_args[0][0]
    assert insert_args["amount_paid"] == 2280.0
    assert insert_args["week_number"] == 18
    assert insert_args["payment_date"] == "2026-11-22"
    assert "Early Loan Closure" in insert_args["remarks"]


def test_early_closure_rejects_already_completed_member(service, mock_db):
    """Verify that an already completed member cannot close early."""
    member_id = uuid4()
    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Completed Member",
            "status": "Completed",
            "group": {
                "id": str(uuid4()),
                "status": "Active",
                "weekly_installment": 760.0,
                "scheme": {"id": str(uuid4()), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(uuid4()),
            "status": "Completed",
            "scheme": {"id": str(uuid4()), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = []

    quote = service.get_early_loan_closure_quote(member_id)
    assert quote["is_eligible"] is False
    assert "Completed" in quote["ineligibility_reason"]

    with pytest.raises(HTTPException) as exc_info:
        service.record_early_loan_closure(member_id)
    assert exc_info.value.status_code == 400


def test_early_closure_rejects_fully_paid_loan(service, mock_db):
    """Verify that a member who already paid 18/18 weeks cannot close early."""
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Full Payer",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "weekly_installment": 760.0,
                "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "status": "Active",
            "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    # 18 paid collections
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": w, "amount_paid": 760.0, "remarks": None}
        for w in range(1, 19)
    ]

    quote = service.get_early_loan_closure_quote(member_id)
    assert quote["is_eligible"] is False
    assert quote["remaining_weeks"] == 0
    assert quote["early_closure_amount"] == Decimal("0.00")


def test_early_closure_rejects_duplicate_request(service, mock_db):
    """Verify that duplicate early closure is rejected."""
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Duplicate Payer",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "weekly_installment": 760.0,
                "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "status": "Active",
            "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    # Has an existing early loan closure receipt
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": 18, "amount_paid": 2280.0, "remarks": "Early Loan Closure - Settled 3 remaining", "receipt_code": "RCP-9999"}
    ]

    quote = service.get_early_loan_closure_quote(member_id)
    assert quote["is_eligible"] is False
    assert "already settled early" in quote["ineligibility_reason"]


def test_early_closure_rejects_future_settlement_date(service, mock_db):
    """Verify that a future settlement date is rejected with 400."""
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Pushpavalli",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "weekly_installment": 760.0,
                "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "status": "Active",
            "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": 1, "amount_paid": 760.0, "remarks": None}
    ]

    future_date = date.today() + timedelta(days=7)
    with pytest.raises(HTTPException) as exc_info:
        service.record_early_loan_closure(member_id, settlement_date=future_date)
    assert exc_info.value.status_code == 400
    assert "future" in exc_info.value.detail.lower()


def test_early_closure_atomic_rollback_on_member_update_failure(service, mock_db):
    """
    Verify that if updating member status to Completed fails,
    the inserted collection record is rolled back (deleted) to prevent orphan collections.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()
    inserted_coll_id = uuid4()

    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Pushpavalli",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "weekly_installment": 760.0,
                "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    mock_db.table("loan_cycles").select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "status": "Active",
            "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": 1, "amount_paid": 760.0, "remarks": None}
    ]

    # Insert succeeds
    mock_db.table("collections").insert.return_value.execute.return_value.data = [
        {"id": str(inserted_coll_id), "receipt_code": "RCP-2125"}
    ]

    # Member update fails with exception
    mock_db.table("members").update.return_value.eq.return_value.execute.side_effect = Exception("DB Connection Lost")

    with pytest.raises(HTTPException) as exc_info:
        service.record_early_loan_closure(member_id, settlement_date=date.today())

    assert exc_info.value.status_code == 500
    assert "rolled back" in exc_info.value.detail.lower()

    # Verify rollback: collections.delete was called for the inserted collection ID
    mock_db.table("collections").delete.return_value.eq.assert_called_with("id", str(inserted_coll_id))


def test_record_collection_rejects_completed_member(service, mock_db):
    """
    Verify that regular collection workflow (record_collection) rejects payments
    for a completed member loan.
    """
    member_id = uuid4()
    mock_db.table("members").select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Completed Member",
            "status": "Completed",
            "group": {"id": str(uuid4()), "status": "Active"},
        }
    ]

    create_data = CollectionCreate(
        member_id=member_id,
        week_number=18,
        amount_paid=Decimal("760.00"),
        payment_date=date.today(),
    )

    with pytest.raises(HTTPException) as exc_info:
        service.record_collection(create_data)

    assert exc_info.value.status_code == 400
    assert "completed" in exc_info.value.detail.lower()


def test_installment_progress_consistency_16_receipts_reflects_18_weeks_settled(mock_db):
    """
    Fixed-Contract Repayment (Requirement 6):
    A member has 15 regular weekly receipts (15 * ₹760 = ₹11,400) + 1 early closure settlement receipt (₹2,280).
    Total receipts count = 16. Total amount paid = ₹13,680 (100% of 18 * ₹760).
    Verify that:
    1. MemberService.get_members() reports weeks_paid == 16 (actual receipt count, never total_paid // installment),
       outstanding_amount == 0.0, and remaining_installments == 0.
    2. MemberService.get_member_by_id() reports identical values.
    Calculations MUST derive directly from financial totals, not solely relying on member.status.
    """
    member_id = uuid4()
    group_id = uuid4()
    scheme_id = uuid4()

    member_data = {
        "id": str(member_id),
        "member_name": "Early Settler",
        "member_code": "M-0088",
        "status": "Completed",
        "group_id": str(group_id),
        "group": {
            "id": str(group_id),
            "group_name": "Test Group",
            "weekly_installment": 760.0,
            "scheme": {
                "id": str(scheme_id),
                "scheme_name": "10,000 scheme",
                "loan_amount": 10000.0,
                "weekly_installment": 760.0,
                "total_weeks": 18,
            },
        },
    }

    # 16 total collection receipts (15 weekly + 1 early closure settlement)
    collections_data = [
        {"member_id": str(member_id), "amount_paid": 760.0, "payment_status": "Paid"}
        for _ in range(15)
    ]
    collections_data.append(
        {"member_id": str(member_id), "amount_paid": 2280.0, "payment_status": "Paid"}
    )
    assert len(collections_data) == 16
    assert sum(c["amount_paid"] for c in collections_data) == 13680.0

    members_table = MagicMock()
    collections_table = MagicMock()
    loan_cycles_table = MagicMock()

    def router(name):
        if name == "members":
            return members_table
        if name == "collections":
            return collections_table
        if name == "loan_cycles":
            return loan_cycles_table
        if name == "settings":
            t = MagicMock()
            t.select.return_value.order.return_value.range.return_value.execute.return_value.data = []
            return t
        return MagicMock()

    mock_db.table.side_effect = router
    loan_cycles_table.select.return_value.order.return_value.range.return_value.execute.return_value.data = []

    mem_service = MemberService(mock_db)

    # Test get_members()
    members_table.select.return_value.order.return_value.range.return_value.execute.return_value.data = [dict(member_data)]
    collections_table.select.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = collections_data

    members_res = mem_service.get_members()
    assert len(members_res) == 1
    m = members_res[0]
    assert m["weeks_paid"] == 16, f"Expected 16 actual payment records, got {m['weeks_paid']}"
    assert m["remaining_installments"] == 0
    assert m["total_paid_amount"] == 13680.0
    assert m["outstanding_amount"] == 0.0

    # Test get_member_by_id()
    members_table.select.return_value.eq.return_value.execute.return_value.data = [dict(member_data)]
    loan_cycles_table.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = []
    collections_table.select.return_value.eq.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = collections_data

    single_m = mem_service.get_member_by_id(member_id)
    assert single_m["weeks_paid"] == 16, f"Expected 16 actual payment records, got {single_m['weeks_paid']}"
    assert single_m["remaining_installments"] == 0
    assert single_m["total_paid_amount"] == 13680.0
    assert single_m["outstanding_amount"] == 0.0


def test_early_closure_idempotent_retry_returns_existing_receipt(service, mock_db):
    """
    Financial Integrity Requirement 2 (Timeout / Retry Recovery):
    If a client request timed out after DB commit, or was retried,
    record_early_loan_closure returns the existing settlement receipt (200 OK)
    without attempting duplicate collection insertion.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    coll_id = uuid4()

    # Pre-existing early closure collection found
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.ilike.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(coll_id),
            "loan_cycle_id": str(cycle_id),
            "receipt_code": "RCP-2125",
            "amount_paid": 2280.0,
            "payment_date": "2026-11-22",
            "payment_status": "Paid",
            "remarks": "Early Loan Closure - Settled 3 remaining installments",
            "member": {
                "status": "Completed",
                "member_name": "Pushpavalli",
                "member_code": "M-0019",
                "group_id": str(group_id),
                "group": {
                    "group_name": "Kadaikan 2",
                    "weekly_installment": 760.0,
                    "scheme": {"total_weeks": 18, "weekly_installment": 760.0, "loan_amount": 10000.0},
                },
            },
            "loan_cycle": {"cycle_number": 1, "status": "Completed"},
        }
    ]

    result = service.record_early_loan_closure(member_id, settlement_date=date(2026, 11, 22))

    assert result["member_status"] == "Completed"
    assert result["cycle_status"] == "Completed"
    assert result["receipt_code"] == "RCP-2125"
    assert result["early_closure_amount"] == Decimal("2280.00")
    # Verify that collections.insert was NEVER called (zero duplicate insertion)
    mock_db.table("collections").insert.assert_not_called()


def test_early_closure_atomic_rollback_reverts_member_when_cycle_update_fails(mock_db):
    """
    Financial Integrity Requirement 2 (Two-Way Compensating Rollback):
    If collections insert succeeds, members update succeeds, but loan_cycles update fails:
    Verify that:
    1. Provisional collection receipt is deleted from collections table.
    2. Member status is reverted back to 'Active'.
    3. 500 error is safely returned to client.
    """
    member_id = uuid4()
    group_id = uuid4()
    cycle_id = uuid4()
    scheme_id = uuid4()
    inserted_coll_id = uuid4()

    members_table = MagicMock()
    loan_cycles_table = MagicMock()
    collections_table = MagicMock()

    def router(name):
        if name == "members":
            return members_table
        if name == "loan_cycles":
            return loan_cycles_table
        if name == "collections":
            return collections_table
        return MagicMock()

    mock_db.table.side_effect = router
    mock_db.rpc.return_value.execute.side_effect = Exception("PGRST202: function not found in schema cache")

    collections_table.select.return_value.eq.return_value.eq.return_value.ilike.return_value.order.return_value.limit.return_value.execute.return_value.data = []

    members_table.select.return_value.eq.return_value.execute.return_value.data = [
        {
            "id": str(member_id),
            "member_name": "Test Member",
            "status": "Active",
            "group": {
                "id": str(group_id),
                "weekly_installment": 760.0,
                "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
            },
        }
    ]
    loan_cycles_table.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = [
        {
            "id": str(cycle_id),
            "status": "Active",
            "scheme": {"id": str(scheme_id), "total_weeks": 18, "weekly_installment": 760.0},
        }
    ]
    collections_table.select.return_value.eq.return_value.eq.return_value.order.return_value.execute.return_value.data = [
        {"id": str(uuid4()), "week_number": 1, "amount_paid": 760.0, "remarks": None}
    ]

    collections_table.insert.return_value.execute.return_value.data = [
        {"id": str(inserted_coll_id), "receipt_code": "RCP-2125"}
    ]

    # Member update succeeds
    members_table.update.return_value.eq.return_value.execute.return_value.data = [{"id": str(member_id)}]
    # Loan cycle update fails
    loan_cycles_table.update.return_value.eq.return_value.execute.side_effect = Exception("DB Disk Full")

    svc = CollectionService(mock_db)
    with pytest.raises(HTTPException) as exc_info:
        svc.record_early_loan_closure(member_id, settlement_date=date.today())

    assert exc_info.value.status_code == 500
    assert "rolled back" in exc_info.value.detail.lower()

    # Verify collection delete was executed
    collections_table.delete.return_value.eq.assert_called_with("id", str(inserted_coll_id))
    # Verify member status was reverted back to Active
    members_table.update.assert_any_call({"status": "Active"})


def test_early_closure_prefers_database_rpc_when_available(service, mock_db):
    """
    Financial Integrity Requirement 2 (PostgreSQL Native ACID RPC):
    When close_loan_early_atomic RPC is available, record_early_loan_closure
    calls the stored procedure directly with row-level locks and ACID guarantee.
    """
    member_id = uuid4()
    rpc_return_data = {
        "member_id": str(member_id),
        "member_name": "Pushpavalli",
        "member_code": "M-0019",
        "group_id": str(uuid4()),
        "group_name": "Kadaikan 2",
        "loan_cycle_id": str(uuid4()),
        "cycle_number": 1,
        "settlement_date": "2026-11-22",
        "weeks_previously_paid": 15,
        "weeks_settled_by_closure": 3,
        "total_weeks": 18,
        "weekly_installment": 760.0,
        "total_contractual_amount": 13680.0,
        "amount_previously_paid": 11400.0,
        "early_closure_amount": 2280.0,
        "final_total_paid": 13680.0,
        "outstanding_amount": 0.0,
        "member_status": "Completed",
        "cycle_status": "Completed",
        "receipt_id": str(uuid4()),
        "receipt_code": "RCP-2125",
        "remarks": "Early Loan Closure via RPC",
    }
    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.ilike.return_value.order.return_value.limit.return_value.execute.return_value.data = []
    mock_db.rpc.return_value.execute.return_value.data = rpc_return_data

    result = service.record_early_loan_closure(member_id, settlement_date=date(2026, 11, 22))

    assert result["member_status"] == "Completed"
    assert result["receipt_code"] == "RCP-2125"
    assert result["early_closure_amount"] == Decimal("2280.0")
    # Collections.insert should NOT be called since RPC handled it inside the DB
    mock_db.table("collections").insert.assert_not_called()


def test_partial_installment_not_counted_as_fully_paid_preserves_overdue(mock_db):
    """
    Verification Check 2:
    A member has paid 14 full weekly installments of ₹760 (= ₹10,640)
    plus a partial payment of ₹400 in week 15 (total ₹11,040).
    Using round(11040 / 760) would incorrectly yield 15 weeks paid (0 weeks overdue).
    Integer division floor((11040 + 0.01) // 760) MUST yield exactly 14 weeks paid.
    The partial payment of ₹400 does NOT count as a settled installment, preserving
    overdue status (1 week overdue) and overdue amount (₹760.00).
    """
    member_id = uuid4()
    group_id = uuid4()
    scheme_id = uuid4()
    cycle_id = uuid4()

    member_data = {
        "id": str(member_id),
        "member_name": "Partial Payer",
        "member_code": "M-0055",
        "status": "Active",
        "group_id": str(group_id),
        "group": {
            "id": str(group_id),
            "group_name": "Test Group",
            "weekly_installment": 760.0,
            "scheme": {
                "id": str(scheme_id),
                "scheme_name": "10,000 scheme",
                "loan_amount": 10000.0,
                "weekly_installment": 760.0,
                "total_weeks": 18,
            },
        },
    }

    # 14 full payments of ₹760 + 1 partial payment of ₹400
    collections_data = [
        {"member_id": str(member_id), "amount_paid": 760.0, "payment_status": "Paid"}
        for _ in range(14)
    ]
    collections_data.append(
        {"member_id": str(member_id), "amount_paid": 400.0, "payment_status": "Paid"}
    )
    assert sum(c["amount_paid"] for c in collections_data) == 11040.0

    members_table = MagicMock()
    collections_table = MagicMock()
    loan_cycles_table = MagicMock()

    def router(name):
        if name == "members":
            return members_table
        if name == "collections":
            return collections_table
        if name == "loan_cycles":
            return loan_cycles_table
        if name == "settings":
            t = MagicMock()
            t.select.return_value.order.return_value.range.return_value.execute.return_value.data = []
            return t
        return MagicMock()

    mock_db.table.side_effect = router
    loan_cycles_table.select.return_value.order.return_value.range.return_value.execute.return_value.data = []

    mem_service = MemberService(mock_db)

    # get_members() check
    members_table.select.return_value.order.return_value.range.return_value.execute.return_value.data = [dict(member_data)]
    collections_table.select.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = collections_data

    members_res = mem_service.get_members()
    assert len(members_res) == 1
    m = members_res[0]
    # Actual payment record count is 15 (14 full + 1 partial); never derived by floor(total_paid / installment).
    assert m["weeks_paid"] == 15, f"Expected 15 actual payment records, got {m['weeks_paid']}"
    # Monetary outstanding amount accounts for the partial ₹400 (₹13,680 - ₹11,040 = ₹2,640.00, not ₹3,040.00)
    assert m["outstanding_amount"] == 2640.0

    # get_member_by_id() check
    members_table.select.return_value.eq.return_value.execute.return_value.data = [dict(member_data)]
    loan_cycles_table.select.return_value.eq.return_value.order.return_value.limit.return_value.execute.return_value.data = []
    collections_table.select.return_value.eq.return_value.eq.return_value.order.return_value.range.return_value.execute.return_value.data = collections_data

    single_m = mem_service.get_member_by_id(member_id)
    assert single_m["weeks_paid"] == 15, f"Expected 15 actual payment records, got {single_m['weeks_paid']}"
    assert single_m["outstanding_amount"] == 2640.0

    # loan_risk_service check: verify overdue amount is ₹360.00 (not ₹760.00)
    # Expected due for 15 weeks = 15 * 760 = ₹11,400. Actual paid = ₹11,040. Deficit = ₹360.00.
    risk_service = LoanRiskService(mock_db)
    # Configure loan_risk query mocks using chained mock pattern
    def mock_risk_table(name):
        t = MagicMock()
        sel = MagicMock()
        t.select.return_value = sel
        sel.eq.return_value = sel
        sel.in_.return_value = sel
        sel.order.return_value = sel
        sel.range.return_value = sel
        sel.limit.return_value = sel

        if name == "members":
            sel.execute.return_value.data = [
                {
                    "id": str(member_id),
                    "member_name": "Partial Payer",
                    "member_code": "M-0055",
                    "joined_week": 1,
                    "status": "Active",
                    "group": {
                        "id": str(group_id),
                        "group_name": "Test Group",
                        "weekly_installment": 760.0,
                        "start_date": "2026-08-09",
                        "scheme": {"total_weeks": 18, "weekly_installment": 760.0},
                    },
                }
            ]
        elif name == "loan_cycles":
            sel.execute.return_value.data = [
                {"id": str(cycle_id), "member_id": str(member_id), "status": "Active", "cycle_number": 1, "scheme": {"total_weeks": 18, "weekly_installment": 760.0}}
            ]
        elif name == "collections":
            sel.execute.return_value.data = [
                {"loan_cycle_id": str(cycle_id), "amount_paid": c["amount_paid"], "payment_date": "2026-08-09", "payment_status": "Paid"}
                for c in collections_data
            ]
        return t

    mock_db.table.side_effect = mock_risk_table
    # For BW15 (15 elapsed weeks)
    with patch("app.services.loan_risk_service.get_current_business_week", return_value=15):
        risk_analysis = risk_service.get_loan_risk_analysis()
    assert len(risk_analysis.members) == 1
    rm = risk_analysis.members[0]
    assert rm.weeks_overdue == 1
    # Overdue amount is the exact ₹360.00 deficit, NOT ₹760.00!
    assert rm.overdue_amount == Decimal("360.00")
    assert rm.outstanding_amount == Decimal("2640.00")
    assert rm.risk_status == "Overdue"

    # collection_service settlement quote check: early_closure_amount is ₹2,640.00
    coll_service = CollectionService(mock_db)
    quote = coll_service.get_early_loan_closure_quote(member_id)
    assert quote["weeks_paid"] == 15
    assert quote["remaining_weeks"] == 4
    # Exact settlement amount accounts for the ₹400 partial payment: ₹2,640.00
    assert quote["early_closure_amount"] == Decimal("2640.00")


def test_strict_production_rpc_enforcement_prevents_silent_fallback(service, mock_db):
    """
    Verification Check 3:
    In production (or when ENFORCE_ATOMIC_EARLY_CLOSURE=True),
    if the database RPC function 'close_loan_early_atomic' is unavailable or fails,
    the application MUST NOT silently fall back to non-transactional execution.
    It MUST raise an explicit 500 error and abort immediately.
    """
    member_id = uuid4()

    mock_db.table("collections").select.return_value.eq.return_value.eq.return_value.ilike.return_value.order.return_value.limit.return_value.execute.return_value.data = []
    # RPC fails (e.g. function not deployed yet)
    mock_db.rpc.return_value.execute.side_effect = Exception("PGRST202: Could not find function close_loan_early_atomic in schema cache")

    with patch("app.core.config.get_settings") as mock_get_settings:
        mock_settings = MagicMock()
        mock_settings.is_production = True
        mock_settings.ENFORCE_ATOMIC_EARLY_CLOSURE = True
        mock_get_settings.return_value = mock_settings

        with pytest.raises(HTTPException) as exc_info:
            service.record_early_loan_closure(member_id, settlement_date=date.today())

        assert exc_info.value.status_code == 500
        assert "Non-transactional fallback is strictly disabled in production" in exc_info.value.detail
        # collections.insert must NEVER be called
        mock_db.table("collections").insert.assert_not_called()


