"""
VEL Finance — Whole Week Collection Eligibility & Installment Calculation Regression Tests
==========================================================================================
Tests covering:
  1. Group eligibility based on group.start_date vs target payment_date.
  2. Member eligibility based on member.joined_date vs target payment_date.
  3. Loan cycle eligibility based on loan_cycle.start_date vs target payment_date.
  4. Group-level weekly installment override resolution (e.g. GRP-0022 @ Rs.1,000).
  5. Scheme-level weekly installment override resolution (e.g. GRP-0040 @ Rs.3,800).
  6. Day-based group filtering (Sunday vs Monday vs All groups).
  7. Exact match between preview_whole_week_collections and record_whole_week_collections.
  8. Already-paid detection across business week (Sunday to Saturday range).

All tests use mocks only. No network calls, no production database access.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.schemas.collection import RecordWeekRequest
from app.services.collection_service import CollectionService


# ── Fixtures and Test Data ─────────────────────────────────────────────────────

SCHEME_STANDARD_ID = str(uuid4())
SCHEME_STANDARD = {
    "id": SCHEME_STANDARD_ID,
    "scheme_name": "10K Standard",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 20,
    "status": "Active",
}

SCHEME_SPECIAL_ID = str(uuid4())
SCHEME_SPECIAL = {
    "id": SCHEME_SPECIAL_ID,
    "scheme_name": "50K Special",
    "loan_amount": "50000.00",
    "weekly_installment": "3800.00",
    "total_weeks": 18,
    "status": "Active",
}

# Group 1: Started on Sunday 2026-08-09 (Standard scheme, Rs.760/wk)
GROUP_SUN_STD_ID = str(uuid4())
GROUP_SUN_STD = {
    "id": GROUP_SUN_STD_ID,
    "group_code": "GRP-0001",
    "group_name": "Sunday Standard Group",
    "location": "LOC A",
    "status": "Active",
    "start_date": "2026-08-09",
    "weekly_installment": "760.00",
    "scheme": SCHEME_STANDARD,
}

# Group 2: Started on Sunday 2026-09-20 (Group override Rs.1,000/wk, scheme Rs.760/wk)
GROUP_SUN_OVERRIDE_ID = str(uuid4())
GROUP_SUN_OVERRIDE = {
    "id": GROUP_SUN_OVERRIDE_ID,
    "group_code": "GRP-0022",
    "group_name": "Sunday Override Group",
    "location": "LOC B",
    "status": "Active",
    "start_date": "2026-09-20",
    "weekly_installment": "1000.00",
    "scheme": SCHEME_STANDARD,
}

# Group 3: Started on Monday 2026-10-12 (Standard scheme Rs.760/wk)
GROUP_MON_STD_ID = str(uuid4())
GROUP_MON_STD = {
    "id": GROUP_MON_STD_ID,
    "group_code": "GRP-0036",
    "group_name": "Monday Standard Group",
    "location": "LOC C",
    "status": "Active",
    "start_date": "2026-10-12",
    "weekly_installment": "760.00",
    "scheme": SCHEME_STANDARD,
}

# Group 4: Started on Monday 2026-10-19 (Special scheme Rs.3,800/wk, e.g. GRP-0040)
GROUP_MON_SPECIAL_ID = str(uuid4())
GROUP_MON_SPECIAL = {
    "id": GROUP_MON_SPECIAL_ID,
    "group_code": "GRP-0040",
    "group_name": "Monday Special Group",
    "location": "LOC D",
    "status": "Active",
    "start_date": "2026-10-19",
    "weekly_installment": "3800.00",
    "scheme": SCHEME_SPECIAL,
}


def _build_mock_db(groups, members, cycles, collections):
    """
    Builds a flexible Supabase Client mock that dispatches queries based on table name and filters.
    """
    mock_db = MagicMock()

    def mock_table(table_name: str):
        builder = MagicMock()

        # State stored for this query chain
        state = {
            "table": table_name,
            "status": None,
            "group_ids": None,
            "member_ids": None,
            "cycle_ids": None,
            "range": None,
        }

        def mock_select(cols="*"):
            return builder

        def mock_eq(col, val):
            if col == "status":
                state["status"] = val
            elif col == "payment_status":
                state["payment_status"] = val
            elif col == "group_id":
                state["group_ids"] = [val]
            elif col == "member_id":
                state["member_ids"] = [val]
            elif col == "loan_cycle_id":
                state["cycle_ids"] = [val]
            return builder

        def mock_in(col, vals):
            if col == "id":
                if table_name == "groups":
                    state["group_ids"] = vals
            elif col == "group_id":
                state["group_ids"] = vals
            elif col == "member_id":
                state["member_ids"] = vals
            elif col == "loan_cycle_id":
                state["cycle_ids"] = vals
            return builder

        def mock_order(col, desc=False):
            return builder

        def mock_range(start, end):
            state["range"] = (start, end)
            return builder

        def mock_execute():
            resp = MagicMock()
            t = state["table"]

            if t == "groups":
                res = list(groups)
                if state["status"]:
                    res = [g for g in res if g.get("status") == state["status"]]
                if state["group_ids"] is not None:
                    res = [g for g in res if str(g["id"]) in [str(x) for x in state["group_ids"]]]
                resp.data = res

            elif t == "members":
                res = list(members)
                if state["status"]:
                    res = [m for m in res if m.get("status") == state["status"]]
                if state["group_ids"] is not None:
                    res = [m for m in res if str(m["group_id"]) in [str(x) for x in state["group_ids"]]]
                resp.data = res

            elif t == "loan_cycles":
                res = list(cycles)
                if state["status"]:
                    res = [c for c in res if c.get("status") == state["status"]]
                if state["member_ids"] is not None:
                    res = [c for c in res if str(c["member_id"]) in [str(x) for x in state["member_ids"]]]
                resp.data = res

            elif t == "collections":
                res = list(collections)
                if state.get("payment_status"):
                    res = [c for c in res if c.get("payment_status") == state["payment_status"]]
                if state.get("cycle_ids") is not None:
                    res = [c for c in res if str(c["loan_cycle_id"]) in [str(x) for x in state["cycle_ids"]]]
                if state["range"] is not None:
                    s, e = state["range"]
                    res = res[s : e + 1]
                resp.data = res

            elif t == "settings":
                resp.data = []

            elif t == "collectors":
                resp.data = [{"id": str(uuid4()), "status": "Active"}]

            else:
                resp.data = []

            return resp

        builder.select.side_effect = mock_select
        builder.eq.side_effect = mock_eq
        builder.in_.side_effect = mock_in
        builder.order.side_effect = mock_order
        builder.range.side_effect = mock_range
        builder.execute.side_effect = mock_execute
        builder.insert.side_effect = lambda rows: MagicMock(execute=lambda: MagicMock(data=rows))
        return builder

    mock_db.table.side_effect = mock_table
    return mock_db


# ── Tests ─────────────────────────────────────────────────────────────────────

class TestWholeWeekCollectionEligibility:

    def test_group_eligibility_by_start_date(self):
        """
        Groups must be included only if their start_date <= target_date.
        On 2026-10-11, GRP-0040 (starts 2026-10-19) must NOT appear in the preview.
        On 2026-10-25, GRP-0040 must appear.
        """
        all_groups = [GROUP_SUN_STD, GROUP_MON_SPECIAL]
        m1 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Sun Member", "status": "Active", "joined_date": "2026-08-09"}
        m2 = {"id": str(uuid4()), "group_id": GROUP_MON_SPECIAL_ID, "member_name": "Mon Member", "status": "Active", "joined_date": "2026-10-19"}
        c1 = {"id": str(uuid4()), "member_id": m1["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c2 = {"id": str(uuid4()), "member_id": m2["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-10-19", "scheme": SCHEME_SPECIAL}

        db = _build_mock_db(all_groups, [m1, m2], [c1, c2], [])
        service = CollectionService(db)

        # 1. Preview for Oct 11 (Sunday)
        p_oct11 = service.preview_whole_week_collections(payment_date=date(2026, 10, 11))
        group_ids_oct11 = [g["group_id"] for g in p_oct11["groups"]]
        assert GROUP_SUN_STD_ID in group_ids_oct11
        assert GROUP_MON_SPECIAL_ID not in group_ids_oct11
        assert p_oct11["total_active_members"] == 1
        assert p_oct11["total_expected_amount"] == Decimal("760.00")

        # 2. Preview for Oct 25 (Sunday)
        p_oct25 = service.preview_whole_week_collections(payment_date=date(2026, 10, 25))
        group_ids_oct25 = [g["group_id"] for g in p_oct25["groups"]]
        assert GROUP_SUN_STD_ID in group_ids_oct25
        assert GROUP_MON_SPECIAL_ID in group_ids_oct25
        assert p_oct25["total_active_members"] == 2
        # Expected: 760 (Group 1) + 3800 (Group 4) = 4560
        assert p_oct25["total_expected_amount"] == Decimal("4560.00")

    def test_member_eligibility_by_joined_date(self):
        """
        Members joining a group AFTER target_date must not be included.
        """
        group = GROUP_SUN_STD
        m_early = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Early", "status": "Active", "joined_date": "2026-08-09"}
        m_late = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Late", "status": "Active", "joined_date": "2026-10-19"}
        c_early = {"id": str(uuid4()), "member_id": m_early["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c_late = {"id": str(uuid4()), "member_id": m_late["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-10-19", "scheme": SCHEME_STANDARD}

        db = _build_mock_db([group], [m_early, m_late], [c_early, c_late], [])
        service = CollectionService(db)

        # On Oct 11, only m_early should be eligible
        p = service.preview_whole_week_collections(payment_date=date(2026, 10, 11))
        assert p["total_active_members"] == 1
        assert p["eligible_members_count"] == 1
        assert p["total_expected_amount"] == Decimal("760.00")

        # On Oct 25, both should be eligible
        p25 = service.preview_whole_week_collections(payment_date=date(2026, 10, 25))
        assert p25["total_active_members"] == 2
        assert p25["eligible_members_count"] == 2
        assert p25["total_expected_amount"] == Decimal("1520.00")

    def test_loan_cycle_eligibility_by_start_date(self):
        """
        An active loan cycle that starts in the future must not be included on an earlier date.
        """
        group = GROUP_SUN_STD
        member = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Member", "status": "Active", "joined_date": "2026-08-09"}
        future_cycle = {"id": str(uuid4()), "member_id": member["id"], "cycle_number": 2, "status": "Active", "start_date": "2026-10-25", "scheme": SCHEME_STANDARD}

        db = _build_mock_db([group], [member], [future_cycle], [])
        service = CollectionService(db)

        # On Oct 11, future cycle is not started yet
        p = service.preview_whole_week_collections(payment_date=date(2026, 10, 11))
        # Member has no active cycle on Oct 11 -> eligible count 0
        assert p["eligible_members_count"] == 0

    def test_group_installment_override_priority(self):
        """
        Verify GRP-0022 style group-level override (Rs.1,000/wk) overrides scheme Rs.760/wk.
        """
        group = GROUP_SUN_OVERRIDE
        m = {"id": str(uuid4()), "group_id": GROUP_SUN_OVERRIDE_ID, "member_name": "Override Member", "status": "Active", "joined_date": "2026-09-20"}
        c = {"id": str(uuid4()), "member_id": m["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-09-20", "scheme": SCHEME_STANDARD}

        db = _build_mock_db([group], [m], [c], [])
        service = CollectionService(db)

        p = service.preview_whole_week_collections(payment_date=date(2026, 10, 25))
        assert p["groups"][0]["weekly_installment"] == Decimal("1000.00")
        assert p["total_expected_amount"] == Decimal("1000.00")
        assert p["total_pending_amount"] == Decimal("1000.00")

    def test_scheme_installment_override_priority(self):
        """
        Verify GRP-0040 style scheme-level installment (Rs.3,800/wk).
        """
        group = GROUP_MON_SPECIAL
        m = {"id": str(uuid4()), "group_id": GROUP_MON_SPECIAL_ID, "member_name": "Special Member", "status": "Active", "joined_date": "2026-10-19"}
        c = {"id": str(uuid4()), "member_id": m["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-10-19", "scheme": SCHEME_SPECIAL}

        db = _build_mock_db([group], [m], [c], [])
        service = CollectionService(db)

        p = service.preview_whole_week_collections(payment_date=date(2026, 10, 25))
        assert p["groups"][0]["weekly_installment"] == Decimal("3800.00")
        assert p["total_expected_amount"] == Decimal("3800.00")
        assert p["total_pending_amount"] == Decimal("3800.00")

    def test_day_filtering_group_ids(self):
        """
        Passing Sunday group IDs returns only Sunday groups;
        Passing Monday group IDs returns only Monday groups.
        """
        groups = [GROUP_SUN_STD, GROUP_MON_STD]
        m1 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Sun M", "status": "Active", "joined_date": "2026-08-09"}
        m2 = {"id": str(uuid4()), "group_id": GROUP_MON_STD_ID, "member_name": "Mon M", "status": "Active", "joined_date": "2026-10-12"}
        c1 = {"id": str(uuid4()), "member_id": m1["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c2 = {"id": str(uuid4()), "member_id": m2["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-10-12", "scheme": SCHEME_STANDARD}

        db = _build_mock_db(groups, [m1, m2], [c1, c2], [])
        service = CollectionService(db)

        # Filter Sunday only
        p_sun = service.preview_whole_week_collections(payment_date=date(2026, 10, 25), group_ids=[GROUP_SUN_STD_ID])
        assert len(p_sun["groups"]) == 1
        assert p_sun["groups"][0]["group_id"] == GROUP_SUN_STD_ID
        assert p_sun["total_expected_amount"] == Decimal("760.00")

        # Filter Monday only
        p_mon = service.preview_whole_week_collections(payment_date=date(2026, 10, 25), group_ids=[GROUP_MON_STD_ID])
        assert len(p_mon["groups"]) == 1
        assert p_mon["groups"][0]["group_id"] == GROUP_MON_STD_ID
        assert p_mon["total_expected_amount"] == Decimal("760.00")

    def test_already_paid_detection_in_same_business_week(self):
        """
        If a member already paid on Sunday (e.g. 2026-10-11), preview on Monday (2026-10-12)
        must recognize the payment in the same business week (BW 10: Oct 11 to Oct 17)
        and mark them as already_paid.
        """
        group = GROUP_SUN_STD
        m = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Member", "status": "Active", "joined_date": "2026-08-09"}
        c = {"id": str(uuid4()), "member_id": m["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        # Sunday payment
        coll = {
            "id": str(uuid4()),
            "member_id": m["id"],
            "loan_cycle_id": c["id"],
            "week_number": 10,
            "payment_date": "2026-10-11",
            "amount_paid": "760.00",
            "payment_status": "Paid",
        }

        db = _build_mock_db([group], [m], [c], [coll])
        service = CollectionService(db)

        # Check preview on Monday Oct 12 (same business week 10)
        p = service.preview_whole_week_collections(payment_date=date(2026, 10, 12))
        assert p["business_week"] == 10
        assert p["eligible_members_count"] == 0
        assert p["already_paid_count"] == 1
        assert p["total_pending_amount"] == Decimal("0.00")
        assert p["total_already_paid_amount"] == Decimal("760.00")

    def test_recording_matches_preview_exact(self):
        """
        record_whole_week_collections must record exactly the eligible members and total amount
        calculated by preview_whole_week_collections.
        """
        groups = [GROUP_SUN_STD, GROUP_SUN_OVERRIDE, GROUP_MON_SPECIAL]
        m1 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "M1", "status": "Active", "joined_date": "2026-08-09"}
        m2 = {"id": str(uuid4()), "group_id": GROUP_SUN_OVERRIDE_ID, "member_name": "M2", "status": "Active", "joined_date": "2026-09-20"}
        m3 = {"id": str(uuid4()), "group_id": GROUP_MON_SPECIAL_ID, "member_name": "M3", "status": "Active", "joined_date": "2026-10-19"}
        c1 = {"id": str(uuid4()), "member_id": m1["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c2 = {"id": str(uuid4()), "member_id": m2["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-09-20", "scheme": SCHEME_STANDARD}
        c3 = {"id": str(uuid4()), "member_id": m3["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-10-19", "scheme": SCHEME_SPECIAL}

        # Suppose M1 already has 1 payment in week 1
        coll1 = {
            "id": str(uuid4()),
            "member_id": m1["id"],
            "loan_cycle_id": c1["id"],
            "week_number": 1,
            "payment_date": "2026-08-09",
            "amount_paid": "760.00",
            "payment_status": "Paid",
        }

        db = _build_mock_db(groups, [m1, m2, m3], [c1, c2, c3], [coll1])
        service = CollectionService(db)

        target_date = date(2026, 10, 25)

        # 1. Preview
        preview = service.preview_whole_week_collections(payment_date=target_date)
        assert preview["eligible_members_count"] == 3
        # Expected total: 760 (M1) + 1000 (M2) + 3800 (M3) = 5560.00
        assert preview["total_pending_amount"] == Decimal("5560.00")

        # 2. Record
        req = RecordWeekRequest(
            payment_date=target_date,
            business_week=preview["business_week"],
            remarks="Test bulk recording",
        )
        record_res = service.record_whole_week_collections(req)

        assert record_res["total_recorded"] == preview["eligible_members_count"]
        assert record_res["total_amount"] == preview["total_pending_amount"]
        assert record_res["skipped_count"] == 0



class TestZeroPaymentHandling:
    """
    Tests for the zero-payment feature:
    - ₹0 means the member did not pay this week — no collection record created.
    - Positive amounts (including partial) are recorded normally.
    - Week number must NOT increment for ₹0 submissions.
    """

    def _make_base_data(self):
        """Helper: 3 members in one Sunday standard group."""
        m1 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Alpha", "status": "Active", "joined_date": "2026-08-09"}
        m2 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Beta",  "status": "Active", "joined_date": "2026-08-09"}
        m3 = {"id": str(uuid4()), "group_id": GROUP_SUN_STD_ID, "member_name": "Gamma", "status": "Active", "joined_date": "2026-08-09"}
        c1 = {"id": str(uuid4()), "member_id": m1["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c2 = {"id": str(uuid4()), "member_id": m2["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        c3 = {"id": str(uuid4()), "member_id": m3["id"], "cycle_number": 1, "status": "Active", "start_date": "2026-08-09", "scheme": SCHEME_STANDARD}
        return [m1, m2, m3], [c1, c2, c3]

    def test_all_members_pay_full_no_overrides(self):
        """Scenario 1: All 3 members pay. No member_overrides. 3 records created."""
        members, cycles = self._make_base_data()
        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        req = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            remarks="Week test",
        )
        result = service.record_whole_week_collections(req)
        assert result["total_recorded"] == 3
        assert result["total_amount"] == Decimal("2280.00")  # 3 × 760
        assert result["skipped_count"] == 0
        assert result["zero_payment_count"] == 0

    def test_mix_positive_and_zero_overrides(self):
        """Scenario 2: 2 pay (₹760 each), 1 set to ₹0. Only 2 records created."""
        members, cycles = self._make_base_data()
        m1, m2, m3 = members

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        req = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            remarks="Mix test",
            member_overrides={
                m3["id"]: Decimal("0"),   # m3 did not pay
            },
        )
        result = service.record_whole_week_collections(req)
        assert result["total_recorded"] == 2
        assert result["total_amount"] == Decimal("1520.00")  # 2 × 760
        assert result["zero_payment_count"] == 1
        assert result["skipped_count"] == 0

    def test_all_members_set_to_zero(self):
        """Scenario 3: All 3 members set to ₹0. 0 records created."""
        members, cycles = self._make_base_data()
        m1, m2, m3 = members

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        req = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            member_overrides={
                m1["id"]: Decimal("0"),
                m2["id"]: Decimal("0"),
                m3["id"]: Decimal("0"),
            },
        )
        result = service.record_whole_week_collections(req)
        assert result["total_recorded"] == 0
        assert result["total_amount"] == Decimal("0.00")
        assert result["zero_payment_count"] == 3
        assert result["skipped_count"] == 0

    def test_partial_payment_recorded_normally(self):
        """
        Scenario 4: Positive amount below installment → recorded normally.
        Week number increments; amount recorded as-is.
        """
        members, cycles = self._make_base_data()
        m1 = members[0]

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        req = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            member_overrides={
                m1["id"]: Decimal("500"),   # partial — positive, below 760
            },
        )
        result = service.record_whole_week_collections(req)
        # All 3 get recorded, but m1 uses 500 instead of 760
        assert result["total_recorded"] == 3
        assert result["total_amount"] == Decimal("2020.00")  # 500 + 760 + 760
        assert result["zero_payment_count"] == 0

    def test_zero_override_does_not_advance_week(self):
        """
        After a ₹0 skip in Week 1, the member is not included in the insert batch.
        Verified by:
        1. Record with m2 set to ₹0 — only m1 and m3 get records.
        2. Build a NEW mock DB where m1 and m3 have paid collections but m2 has none.
        3. Preview — m2 should still appear as eligible (pending Week 1).
        """
        members, cycles = self._make_base_data()
        m1, m2, m3 = members
        c1, c2, c3 = cycles

        # Step 1: Record with m2 at ₹0
        db1 = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service1 = CollectionService(db1)
        req1 = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            member_overrides={m2["id"]: Decimal("0")},
        )
        result1 = service1.record_whole_week_collections(req1)
        assert result1["total_recorded"] == 2  # m1 and m3 paid
        assert result1["zero_payment_count"] == 1

        # Step 2: Build a new mock DB reflecting what was actually saved:
        # m1 and m3 paid Week 1 on 2026-10-11; m2 has no collection.
        paid_m1 = {
            "id": str(uuid4()), "member_id": m1["id"], "loan_cycle_id": c1["id"],
            "week_number": 1, "payment_date": "2026-10-11",
            "amount_paid": "760.00", "payment_status": "Paid",
        }
        paid_m3 = {
            "id": str(uuid4()), "member_id": m3["id"], "loan_cycle_id": c3["id"],
            "week_number": 1, "payment_date": "2026-10-11",
            "amount_paid": "760.00", "payment_status": "Paid",
        }

        db2 = _build_mock_db([GROUP_SUN_STD], members, cycles, [paid_m1, paid_m3])
        service2 = CollectionService(db2)

        # Step 3: Preview the same week — m2 must still be pending at Week 1
        preview = service2.preview_whole_week_collections(payment_date=date(2026, 10, 11))
        assert preview["already_paid_count"] == 2  # m1 and m3 paid
        assert preview["eligible_members_count"] == 1  # m2 still pending
        assert len(preview["eligible_members"]) == 1
        assert preview["eligible_members"][0]["member_id"] == m2["id"]
        assert preview["eligible_members"][0]["member_name"] == "Beta"

    def test_duplicate_submission_already_paid_still_skipped(self):
        """
        Scenario 5: If we try to record Week 1 again for a member who already paid,
        they must be skipped (skipped_count), not zero_payment_count.
        """
        members, cycles = self._make_base_data()
        m1, m2, _ = members
        c1 = cycles[0]

        # m1 already paid Week 1
        existing_coll = {
            "id": str(uuid4()),
            "member_id": m1["id"],
            "loan_cycle_id": c1["id"],
            "week_number": 1,
            "payment_date": "2026-10-11",
            "amount_paid": "760.00",
            "payment_status": "Paid",
        }

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [existing_coll])
        service = CollectionService(db)

        req = RecordWeekRequest(payment_date=date(2026, 10, 11))
        result = service.record_whole_week_collections(req)

        # m1 is already paid → skipped. m2 and m3 are recorded.
        assert result["total_recorded"] == 2
        assert result["skipped_count"] == 1
        assert result["zero_payment_count"] == 0

    def test_preview_returns_eligible_members_list(self):
        """
        preview_whole_week_collections must return an 'eligible_members' list with
        per-member details (member_id, member_name, weekly_installment) for each
        pending member.
        """
        members, cycles = self._make_base_data()

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        preview = service.preview_whole_week_collections(payment_date=date(2026, 10, 11))
        assert "eligible_members" in preview
        eligible = preview["eligible_members"]
        assert len(eligible) == 3  # All 3 members are pending

        member_ids = {m["id"] for m in members}
        preview_ids = {m["member_id"] for m in eligible}
        assert preview_ids == member_ids

        # Each entry must have weekly_installment
        for entry in eligible:
            assert entry["weekly_installment"] == Decimal("760.00")
            assert entry["group_name"] == "Sunday Standard Group"

    def test_override_amount_above_standard_recorded_as_given(self):
        """
        An override above the standard installment should be recorded as-is.
        (Business may sometimes collect catch-up amounts.)
        """
        members, cycles = self._make_base_data()
        m1 = members[0]

        db = _build_mock_db([GROUP_SUN_STD], members, cycles, [])
        service = CollectionService(db)

        req = RecordWeekRequest(
            payment_date=date(2026, 10, 11),
            member_overrides={m1["id"]: Decimal("1500")},
        )
        result = service.record_whole_week_collections(req)
        assert result["total_recorded"] == 3
        # m1=1500, m2=760, m3=760
        assert result["total_amount"] == Decimal("3020.00")
        assert result["zero_payment_count"] == 0
