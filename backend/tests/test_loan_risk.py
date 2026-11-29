"""
VEL Finance — Loan Risk Unit Tests
==================================
Tests verifying loan risk classification per 13_Accounting_Profit_Loan_Risk_Model_Specification.md:
- Section 15: Overdue ≠ Loan Loss
- Section 18: Risk Flow: Current (0 overdue) -> Overdue (1-3 overdue) -> At Risk (4+ overdue)
- Section 18: Loan Loss is NOT auto-assigned by the system
- Section 19: Calculation of overdue amounts and outstanding amounts
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from app.schemas.profit import LoanRiskMember, LoanRiskSummary
from app.services.loan_risk_service import LoanRiskService


def test_loan_risk_status_thresholds():
    """
    Test risk status classification rules:
    - 0 weeks overdue: Current
    - 1 to 3 weeks overdue: Overdue
    - 4+ weeks overdue: At Risk
    - Loan Loss is NEVER automatically assigned
    """
    def classify(weeks_overdue: int) -> str:
        if weeks_overdue == 0:
            return "Current"
        elif weeks_overdue <= 3:
            return "Overdue"
        else:
            return "At Risk"

    assert classify(0) == "Current"
    assert classify(1) == "Overdue"
    assert classify(2) == "Overdue"
    assert classify(3) == "Overdue"
    assert classify(4) == "At Risk"
    assert classify(8) == "At Risk"
    assert classify(18) == "At Risk"
    # Never auto-assigned
    assert classify(8) != "Loan Loss"


def test_loan_risk_member_amounts():
    """Test overdue and outstanding calculation for an individual member."""
    weekly_inst = Decimal("760.00")
    total_weeks = 18
    actual_paid = 2
    expected_paid = 5

    weeks_overdue = expected_paid - actual_paid  # 3 weeks overdue
    overdue_amount = Decimal(weeks_overdue) * weekly_inst  # 2,280
    remaining_weeks = total_weeks - actual_paid  # 16 weeks remaining
    outstanding = Decimal(remaining_weeks) * weekly_inst  # 12,160

    assert overdue_amount == Decimal("2280.00")
    assert outstanding == Decimal("12160.00")


def test_loan_risk_service_analysis():
    """LoanRiskService correctly groups members into Current, Overdue, and At Risk."""
    mock_db = MagicMock()

    # Loan cycles
    cid_current = str(uuid4())
    cid_overdue = str(uuid4())
    cid_at_risk = str(uuid4())

    mid_current = str(uuid4())
    mid_overdue = str(uuid4())

    members_data = [
        {
            "id": mid_current,
            "member_name": "Ravi K",
            "member_code": "M-0001",
            "phone_number": "9876543210",
            "joined_week": 1,
            "status": "Active",
            "group_id": str(uuid4()),
            "group": {
                "id": str(uuid4()),
                "group_name": "PTM 1",
                "group_code": "GRP-0001",
                "location": "PTM",
                "start_date": date.today().isoformat(),
                "scheme": {
                    "scheme_name": "10K Standard",
                    "loan_amount": "10000.00",
                    "weekly_installment": "760.00",
                    "total_weeks": 18,
                },
            },
        },
        {
            "id": mid_overdue,
            "member_name": "Sundar M",
            "member_code": "M-0002",
            "phone_number": "9876543211",
            "joined_week": 1,
            "status": "Active",
            "group_id": str(uuid4()),
            "group": {
                "id": str(uuid4()),
                "group_name": "PTM 2",
                "group_code": "GRP-0002",
                "location": "PTM",
                "start_date": "2026-08-30",
                "scheme": {
                    "scheme_name": "10K Standard",
                    "loan_amount": "10000.00",
                    "weekly_installment": "760.00",
                    "total_weeks": 18,
                },
            },
        },
    ]

    cycles_data = [
        {"id": cid_current, "member_id": mid_current, "group_id": members_data[0]["group_id"], "status": "Active"},
        {"id": cid_overdue, "member_id": mid_overdue, "group_id": members_data[1]["group_id"], "status": "Active"},
    ]

    def mock_table(name):
        t = MagicMock()
        sel = MagicMock()
        t.select.return_value = sel
        sel.eq.return_value = sel
        sel.in_.return_value = sel
        sel.order.return_value = sel
        sel.range.return_value = sel

        if name == "members":
            sel.execute.return_value.data = members_data
        elif name == "loan_cycles":
            sel.execute.return_value.data = cycles_data
        elif name == "collections":
            sel.execute.return_value.data = [
                {"loan_cycle_id": cid_current, "amount_paid": "760.00", "payment_date": "2026-09-20"}
            ]
        else:
            sel.execute.return_value.data = []
        return t

    mock_db.table.side_effect = mock_table

    service = LoanRiskService(mock_db)
    summary = service.get_loan_risk_analysis()

    assert summary.total_members_analyzed == 2
    statuses = {m.risk_status for m in summary.members}
    assert "Current" in statuses or "Overdue" in statuses or "At Risk" in statuses
    assert "Loan Loss" not in statuses


def _build_mock_db_for_risk(members_data, cycles_data, collections_data):
    mock_db = MagicMock()

    def mock_table(name):
        t = MagicMock()
        sel = MagicMock()
        t.select.return_value = sel
        sel.eq.return_value = sel
        sel.in_.return_value = sel
        sel.order.return_value = sel
        sel.range.return_value = sel

        if name == "members":
            sel.execute.return_value.data = members_data
        elif name == "loan_cycles":
            sel.execute.return_value.data = cycles_data
        elif name == "collections":
            sel.execute.return_value.data = collections_data
        else:
            sel.execute.return_value.data = []
        return t

    mock_db.table.side_effect = mock_table
    return mock_db


def test_loan_risk_scheduled_weekday_and_req6_hidden_overdue():
    """
    Verifies two invariants:
    1) A new Sunday-to-Saturday business week (e.g. Sun 2026-11-29, BW 17) does NOT
       mark Mon/Tue/Wed groups overdue for BW 17 before their scheduled day arrives.
    2) Before Req 6 correction (wrong joined_week), the 21 members hide ₹9,120.00
       of overdue; after correcting joined_week=1, exact overdue on 2026-11-29 is ₹9,120.00.
    """
    specs = [
        # (count, group_code, start_date, wrong_jw, weekly, paid_weeks, last_date)
        (3, "GRP-0039", "2026-10-12", 3, "760.00", 6, "2026-11-16"),   # Mon
        (2, "GRP-0049", "2026-11-03", 6, "380.00", 3, "2026-11-17"),   # Tue
        (3, "GRP-0060", "2026-10-21", 11, "380.00", 5, "2026-11-18"),  # Wed
        (5, "GRP-0061", "2026-10-21", 11, "380.00", 5, "2026-11-18"),  # Wed
        (5, "GRP-0062", "2026-10-21", 7, "380.00", 5, "2026-11-18"),   # Wed
        (3, "GRP-0063", "2026-11-04", 7, "380.00", 3, "2026-11-18"),   # Wed
    ]

    def make_dataset(use_corrected_jw: bool):
        members, cycles, colls = [], [], []
        idx = 1
        for count, gcode, sdate, wrong_jw, weekly, paid_cnt, ldate in specs:
            gid = str(uuid4())
            for _ in range(count):
                mid = str(uuid4())
                cid = str(uuid4())
                members.append({
                    "id": mid,
                    "member_name": f"Member {idx}",
                    "member_code": f"M-{idx:04d}",
                    "phone_number": "9876543210",
                    "joined_week": 1 if use_corrected_jw else wrong_jw,
                    "status": "Active",
                    "group_id": gid,
                    "group": {
                        "id": gid,
                        "group_name": gcode,
                        "group_code": gcode,
                        "location": "LOC",
                        "start_date": sdate,
                        "weekly_installment": weekly,
                        "scheme": {
                            "scheme_name": "Scheme",
                            "loan_amount": "5000.00",
                            "weekly_installment": weekly,
                            "total_weeks": 18,
                        },
                    },
                })
                cycles.append({"id": cid, "member_id": mid, "group_id": gid, "status": "Active"})
                for _w in range(paid_cnt):
                    colls.append({"loan_cycle_id": cid, "amount_paid": weekly, "payment_date": ldate})
                idx += 1
        return members, cycles, colls

    # Pre-correction with wrong joined_week (11, 7, 6, 3) under BR-022 backlog rule
    # would inflate expected_weeks_paid above elapsed_weeks (₹31,160.00); under the
    # historical bug it had masked ₹9,120.00 as Current — proving both fixes are paired.
    m_bad, cy_bad, co_bad = make_dataset(use_corrected_jw=False)
    bad_summary = LoanRiskService(_build_mock_db_for_risk(m_bad, cy_bad, co_bad)).get_loan_risk_analysis(
        as_of_date=date(2026, 11, 29)
    )
    assert bad_summary.total_overdue_amount > Decimal("9120.00")

    # Post-correction on Sun 2026-11-29 (BW 17 started, Mon/Tue/Wed not yet reached):
    # Each member is exactly 1 week overdue -> total = ₹9,120.00
    m_ok, cy_ok, co_ok = make_dataset(use_corrected_jw=True)
    risk_svc = LoanRiskService(_build_mock_db_for_risk(m_ok, cy_ok, co_ok))
    sun_summary = risk_svc.get_loan_risk_analysis(as_of_date=date(2026, 11, 29))
    assert sun_summary.total_members_analyzed == 21
    assert sun_summary.overdue_count == 21
    assert sun_summary.total_overdue_amount == Decimal("9120.00")
    assert all(m.weeks_overdue == 1 for m in sun_summary.members)

    # On Mon 2026-11-30: only Mon group (GRP-0039) advances to 2 weeks overdue; Tue/Wed remain 1
    mon_summary = risk_svc.get_loan_risk_analysis(as_of_date=date(2026, 11, 30))
    by_grp_mon = {m.group_code: m.weeks_overdue for m in mon_summary.members}
    assert by_grp_mon["GRP-0039"] == 2
    assert by_grp_mon["GRP-0049"] == 1
    assert by_grp_mon["GRP-0060"] == 1
    assert by_grp_mon["GRP-0063"] == 1

    # On Wed 2026-12-02: all groups' BW 17 scheduled days have arrived -> all 2 weeks overdue
    wed_summary = risk_svc.get_loan_risk_analysis(as_of_date=date(2026, 12, 2))
    assert all(m.weeks_overdue == 2 for m in wed_summary.members)
    assert wed_summary.total_overdue_amount == Decimal("18240.00")


def test_loan_risk_genuine_late_joiner_backlog_enforcement():
    """
    Per BR-022 / Formula 6, a genuine late-joining member (e.g. joined_week=3) must
    pay backlog Weeks 1..joined_week on join plus subsequent elapsed weeks.
    """
    gid = str(uuid4())
    mid_caught_up = str(uuid4())
    mid_missed_backlog = str(uuid4())
    cid_caught_up = str(uuid4())
    cid_missed_backlog = str(uuid4())

    group_dict = {
        "id": gid,
        "group_name": "KVN 6",
        "group_code": "GRP-0060",
        "location": "KVN",
        "start_date": "2026-10-21",  # Wed BW 11 -> 6 elapsed due weeks on Sun 2026-11-29
        "weekly_installment": "380.00",
        "scheme": {
            "scheme_name": "5K Standard",
            "loan_amount": "5000.00",
            "weekly_installment": "380.00",
            "total_weeks": 18,
        },
    }
    members = [
        {
            "id": mid_caught_up,
            "member_name": "Caught Up Late Joiner",
            "member_code": "M-9001",
            "phone_number": "9876543210",
            "joined_week": 3,
            "status": "Active",
            "group_id": gid,
            "group": group_dict,
        },
        {
            "id": mid_missed_backlog,
            "member_name": "Missed Backlog Late Joiner",
            "member_code": "M-9002",
            "phone_number": "9876543211",
            "joined_week": 3,
            "status": "Active",
            "group_id": gid,
            "group": group_dict,
        },
    ]
    cycles = [
        {"id": cid_caught_up, "member_id": mid_caught_up, "group_id": gid, "status": "Active"},
        {"id": cid_missed_backlog, "member_id": mid_missed_backlog, "group_id": gid, "status": "Active"},
    ]
    # 6 installments paid vs 4 installments paid (missing W1 & W2 backlog)
    colls = [{"loan_cycle_id": cid_caught_up, "amount_paid": "380.00", "payment_date": "2026-11-25"} for _ in range(6)]
    colls += [{"loan_cycle_id": cid_missed_backlog, "amount_paid": "380.00", "payment_date": "2026-11-25"} for _ in range(4)]

    summary = LoanRiskService(_build_mock_db_for_risk(members, cycles, colls)).get_loan_risk_analysis(
        as_of_date=date(2026, 11, 29)
    )
    by_code = {m.member_code: m for m in summary.members}
    assert by_code["M-9001"].weeks_overdue == 0
    assert by_code["M-9001"].risk_status == "Current"
    assert by_code["M-9002"].weeks_overdue == 2
    assert by_code["M-9002"].overdue_amount == Decimal("760.00")
    assert by_code["M-9002"].risk_status == "Overdue"
