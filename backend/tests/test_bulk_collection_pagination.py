"""
VEL Finance — Bulk Collection Pagination & Group Eligibility Regression Tests
==============================================================================
Tests covering:
  Scope A — PostgREST pagination in collection-related service functions
  Scope C — Group eligibility based on group.start_date vs target payment_date

All tests use mocks only. No network calls, no production database access.
"""
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.schemas.collection import RecordWeekRequest
from app.services.collection_service import CollectionService


# ── Shared fixtures and constants ──────────────────────────────────────────────

SCHEME_ID = str(uuid4())
STARTED_GROUP_ID = str(uuid4())       # group that started before any test date
FUTURE_GROUP_ID = str(uuid4())        # GRP-0040 equivalent: start_date = 2026-10-19

SCHEME = {
    "id": SCHEME_ID,
    "scheme_name": "10K Standard",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "note_cost": "100.00",
    "status": "Active",
}

STARTED_GROUP = {
    "id": STARTED_GROUP_ID,
    "group_name": "PTM 1",
    "location": "PTM",
    "status": "Active",
    "start_date": "2026-09-27",   # started well before Oct 11
    "scheme": SCHEME,
}

FUTURE_GROUP = {
    "id": FUTURE_GROUP_ID,
    "group_name": "Perunthotam 4",
    "location": "PTM",
    "status": "Active",
    "start_date": "2026-10-19",   # starts AFTER Oct 11 and Oct 18; before Oct 25
    "scheme": SCHEME,
}

OVERRIDE_GROUP_ID = str(uuid4())
OVERRIDE_GROUP = {
    "id": OVERRIDE_GROUP_ID,
    "group_name": "GRP-0022 Override",
    "location": "LOC",
    "status": "Active",
    "start_date": "2026-09-06",
    # group.weekly_installment overrides the scheme's default (priority 1 in finance_calc)
    "weekly_installment": "1000.00",
    "scheme": SCHEME,
}

COLLECTOR_ID = str(uuid4())


def _make_member(group_id: str) -> dict:
    return {
        "id": str(uuid4()),
        "member_name": "Test Member",
        "phone_number": "9999999999",
        "group_id": group_id,
        "status": "Active",
    }


def _make_cycle(member_id: str) -> dict:
    return {
        "id": str(uuid4()),
        "member_id": member_id,
        "cycle_number": 1,
        "status": "Active",
        "scheme": SCHEME,
    }


def _make_collection(member_id: str, cycle_id: str, week: int, pay_date: str) -> dict:
    return {
        "id": str(uuid4()),
        "member_id": member_id,
        "loan_cycle_id": cycle_id,
        "week_number": week,
        "payment_date": pay_date,
        "amount_paid": "760.00",
        "payment_status": "Paid",
    }


# ═══════════════════════════════════════════════════════════════════════════════
# SCOPE A — Pagination tests (get_collections)
# ═══════════════════════════════════════════════════════════════════════════════

class TestPaginatedFetch:
    """Scope A: get_collections() must fetch more than 1 000 rows via pagination."""

    def test_get_collections_paginates_beyond_1000_rows(self):
        """
        get_collections() must issue multiple range-based pages and return all rows
        without silently dropping any beyond the first 1 000.
        """
        # 1 100 total rows: first page = 1 000, second page = 100.
        page1 = [{"id": str(uuid4()), "member_id": str(uuid4()), "group_id": str(uuid4()),
                  "loan_cycle_id": str(uuid4()), "week_number": i % 18 + 1,
                  "payment_date": "2026-10-11", "amount_paid": "760.00",
                  "payment_status": "Paid", "collector_id": None,
                  "created_at": "2026-10-14T15:00:00Z"}
                 for i in range(1000)]
        page2 = [{"id": str(uuid4()), "member_id": str(uuid4()), "group_id": str(uuid4()),
                  "loan_cycle_id": str(uuid4()), "week_number": 1,
                  "payment_date": "2026-10-18", "amount_paid": "760.00",
                  "payment_status": "Paid", "collector_id": None,
                  "created_at": "2026-11-06T16:00:00Z"}
                 for _ in range(100)]

        db = MagicMock()

        # Collections chain: paginated
        coll_chain = MagicMock()
        coll_chain.execute.side_effect = [
            MagicMock(data=page1),
            MagicMock(data=page2),
            MagicMock(data=[]),
        ]
        coll_chain.select.return_value = coll_chain
        coll_chain.eq.return_value = coll_chain
        coll_chain.in_.return_value = coll_chain
        coll_chain.order.return_value = coll_chain
        coll_chain.range.return_value = coll_chain

        # All other tables: return empty to skip enrichment side-effects
        empty_chain = MagicMock()
        empty_chain.select.return_value = empty_chain
        empty_chain.eq.return_value = empty_chain
        empty_chain.in_.return_value = empty_chain
        empty_chain.order.return_value = empty_chain
        empty_chain.range.return_value = empty_chain
        empty_chain.execute.return_value = MagicMock(data=[])

        db.table.side_effect = lambda name: coll_chain if name == "collections" else empty_chain

        svc = CollectionService(db)
        result = svc.get_collections()

        assert len(result) == 1100, (
            f"Expected 1100 rows but got {len(result)}; "
            "pagination is not fetching beyond the first 1000-row page"
        )
        assert coll_chain.range.call_count >= 2, (
            f"Expected at least 2 range() calls but got {coll_chain.range.call_count}"
        )

    def test_paginated_fetch_handles_exact_page_boundary(self):
        """When total rows == PAGE_SIZE exactly, one final empty page terminates the loop."""
        page1 = [{"id": str(uuid4()), "member_id": str(uuid4()), "group_id": str(uuid4()),
                  "loan_cycle_id": str(uuid4()), "week_number": i % 18 + 1,
                  "payment_date": "2026-10-11", "amount_paid": "760.00",
                  "payment_status": "Paid", "collector_id": None,
                  "created_at": "2026-10-14T15:00:00Z"}
                 for i in range(1000)]

        db = MagicMock()
        coll_chain = MagicMock()
        coll_chain.execute.side_effect = [
            MagicMock(data=page1),
            MagicMock(data=[]),   # empty → loop ends
        ]
        coll_chain.select.return_value = coll_chain
        coll_chain.eq.return_value = coll_chain
        coll_chain.in_.return_value = coll_chain
        coll_chain.order.return_value = coll_chain
        coll_chain.range.return_value = coll_chain

        empty_chain = MagicMock()
        empty_chain.select.return_value = empty_chain
        empty_chain.eq.return_value = empty_chain
        empty_chain.in_.return_value = empty_chain
        empty_chain.order.return_value = empty_chain
        empty_chain.range.return_value = empty_chain
        empty_chain.execute.return_value = MagicMock(data=[])

        db.table.side_effect = lambda name: coll_chain if name == "collections" else empty_chain

        svc = CollectionService(db)
        result = svc.get_collections()
        assert len(result) == 1000


# ═══════════════════════════════════════════════════════════════════════════════
# SCOPE A — preview_whole_week_collections pagination
# ═══════════════════════════════════════════════════════════════════════════════

class TestPreviewPagination:
    """Scope A: preview must paginate the history fetch so week numbers are correct."""

    def _make_db(self, groups, members, cycles, history_pages):
        """
        Build a minimal DB mock.

        history_pages: list of page lists — each inner list is a page of collection rows.
        A final empty page is automatically appended.
        """
        db = MagicMock()

        def _make_chain(data=None, side_effect=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.lte.return_value = ch
            ch.limit.return_value = ch
            if side_effect is not None:
                ch.execute.side_effect = side_effect
            else:
                ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _make_chain(data=groups)
        m_chain = _make_chain(data=members)
        c_chain = _make_chain(data=cycles)

        # Build paginated collections mock with an auto-appended empty terminator
        pages = [MagicMock(data=p) for p in history_pages]
        pages.append(MagicMock(data=[]))
        coll_chain = _make_chain(side_effect=pages)
        coll_chain.insert = MagicMock()   # capture inserts separately

        collector_chain = _make_chain(data=[{"id": COLLECTOR_ID}])

        def _table(name):
            if name == "groups":
                return g_chain
            if name == "members":
                return m_chain
            if name == "loan_cycles":
                return c_chain
            if name == "collections":
                return coll_chain
            if name == "collectors":
                return collector_chain
            return _make_chain()

        db.table.side_effect = _table
        return db, coll_chain

    def test_preview_uses_paginated_history_to_avoid_duplicate_week_numbers(self):
        """
        When a member has 2 paid weeks and week1 is in page1 (1000 rows, all from
        other members except the first row which is week1) and week2 is in page2,
        the pagination loop must continue and pick up week2 so that the member
        is correctly shown as pending for week 3 (not for week 2 as a duplicate).
        """
        member = _make_member(STARTED_GROUP_ID)
        cycle = _make_cycle(member["id"])

        week1 = _make_collection(member["id"], cycle["id"], 1, "2026-10-11")
        week2 = _make_collection(member["id"], cycle["id"], 2, "2026-10-18")

        # 999 dummy rows to pad page 1 to exactly 1000 (triggers second page fetch)
        other_mid = str(uuid4())
        other_cid = str(uuid4())
        padding = [_make_collection(other_mid, other_cid, i % 18 + 1, "2026-10-11")
                   for i in range(999)]
        page1 = [week1] + padding   # 1000 rows → loop continues
        page2 = [week2]             # < 1000 rows → loop ends

        db, _ = self._make_db(
            groups=[STARTED_GROUP],
            members=[member],
            cycles=[cycle],
            history_pages=[page1, page2],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 25))

        # Member has 2 paid weeks; Oct 25 is week 3 → must be pending
        assert result["eligible_members_count"] == 1, (
            "Member with 2 paid weeks (across 2 history pages) must appear as pending "
            f"for week 3; got eligible_members_count={result['eligible_members_count']}"
        )
        assert result["already_paid_count"] == 0

    def test_preview_correctly_excludes_already_paid_members(self):
        """
        When a member's payment for the current business week is already in history,
        they must be counted as already_paid, not eligible.
        """
        member = _make_member(STARTED_GROUP_ID)
        cycle = _make_cycle(member["id"])
        this_week_coll = _make_collection(member["id"], cycle["id"], 3, "2026-10-25")

        db, _ = self._make_db(
            groups=[STARTED_GROUP],
            members=[member],
            cycles=[cycle],
            history_pages=[[this_week_coll]],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 25))
        assert result["already_paid_count"] == 1
        assert result["eligible_members_count"] == 0

    def test_record_week_uses_complete_history_to_assign_correct_week_number(self):
        """
        record_whole_week_collections() must fetch ALL pages of history so that
        next_week = paid_count + 1 is not duplicated.

        A member already has 2 paid weeks.  Week 1 arrives in page 1 of history
        (along with 999 dummy rows to trigger the second-page fetch), and week 2
        arrives in page 2.  After the fix, next_week must be 3.
        """
        member = _make_member(STARTED_GROUP_ID)
        cycle = _make_cycle(member["id"])

        week1 = _make_collection(member["id"], cycle["id"], 1, "2026-10-11")
        week2 = _make_collection(member["id"], cycle["id"], 2, "2026-10-18")

        # 999 dummy rows to fill page 1 to exactly 1000
        other_mid = str(uuid4())
        other_cid = str(uuid4())
        padding = [_make_collection(other_mid, other_cid, i % 18 + 1, "2026-10-11")
                   for i in range(999)]
        page1 = [week1] + padding   # 1000 rows → loop continues to page 2
        page2 = [week2]             # 1 row → loop ends

        db = MagicMock()

        def _make_chain(data=None, side_effect=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.limit.return_value = ch
            if side_effect is not None:
                ch.execute.side_effect = side_effect
            else:
                ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _make_chain(data=[STARTED_GROUP])
        m_chain = _make_chain(data=[member])
        c_chain = _make_chain(data=[cycle])

        inserted_rows = []

        def _insert(rows):
            inserted_rows.extend(rows)
            ir = MagicMock()
            ir.execute.return_value = MagicMock(data=rows)
            return ir

        coll_chain = _make_chain(side_effect=[
            MagicMock(data=page1),   # page 1 of history (1000 rows)
            MagicMock(data=page2),   # page 2 of history (week2)
            MagicMock(data=[]),      # termination
        ])
        coll_chain.insert.side_effect = _insert

        collector_chain = _make_chain(data=[{"id": COLLECTOR_ID}])

        def _table(name):
            if name == "groups":
                return g_chain
            if name == "members":
                return m_chain
            if name == "loan_cycles":
                return c_chain
            if name == "collections":
                return coll_chain
            if name == "collectors":
                return collector_chain
            return _make_chain()

        db.table.side_effect = _table

        svc = CollectionService(db)
        req = RecordWeekRequest(payment_date=date(2026, 10, 25))
        with patch("app.services.collection_service.invalidate_dashboard_cache"):
            result = svc.record_whole_week_collections(req)

        assert result["total_recorded"] == 1, (
            f"Expected 1 inserted record, got {result['total_recorded']}"
        )
        assert len(inserted_rows) == 1
        assert inserted_rows[0]["week_number"] == 3, (
            f"Expected week_number=3 (paid weeks 1 and 2 from two history pages) "
            f"but got week_number={inserted_rows[0]['week_number']}. "
            "This would be 2 if pagination is not fetching page 2."
        )


# ═══════════════════════════════════════════════════════════════════════════════
# SCOPE C — Group eligibility (start_date vs payment_date)
# ═══════════════════════════════════════════════════════════════════════════════

class TestGroupEligibilityByDate:
    """Scope C: groups are eligible only when start_date <= payment_date."""

    def _make_preview_db(self, groups: list, members: list, cycles: list):
        """Minimal DB mock for preview_whole_week_collections with no paid history."""
        db = MagicMock()

        def _ch(data=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.lte.return_value = ch
            ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _ch(data=groups)
        m_chain = _ch(data=members)
        c_chain = _ch(data=cycles)
        coll_chain = _ch(data=[])   # no history

        def _table(name):
            if name == "groups":
                return g_chain
            if name == "members":
                return m_chain
            if name == "loan_cycles":
                return c_chain
            return coll_chain

        db.table.side_effect = _table
        return db

    def test_future_group_excluded_for_earlier_payment_date(self):
        """
        GRP-0040 (start_date=2026-10-19) must be excluded when payment_date=2026-10-11.
        Oct-11 < Oct-19.

        Implementation: FUTURE_GROUP is filtered from active_gids.
        Its member is still returned by the members mock (mock doesn't know about
        the filter), but group_map.get(gid) returns None → member is skipped in
        the per-member loop → eligible_count stays 0.
        """
        future_member = _make_member(FUTURE_GROUP_ID)
        future_cycle = _make_cycle(future_member["id"])

        db = self._make_preview_db(
            groups=[STARTED_GROUP, FUTURE_GROUP],
            members=[future_member],
            cycles=[future_cycle],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 11))

        assert result["eligible_members_count"] == 0, (
            "GRP-0040 (start_date=2026-10-19) must be excluded for payment_date=2026-10-11; "
            f"got eligible_members_count={result['eligible_members_count']}"
        )
        assert result["already_paid_count"] == 0

    def test_future_group_excluded_for_oct_18_payment_date(self):
        """
        GRP-0040 (start_date=2026-10-19) must also be excluded when payment_date=2026-10-18.
        Oct-18 < Oct-19 → group still hasn't started.
        """
        future_member = _make_member(FUTURE_GROUP_ID)
        future_cycle = _make_cycle(future_member["id"])

        db = self._make_preview_db(
            groups=[STARTED_GROUP, FUTURE_GROUP],
            members=[future_member],
            cycles=[future_cycle],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 18))

        assert result["eligible_members_count"] == 0, (
            "GRP-0040 (start_date=2026-10-19) must be excluded for payment_date=2026-10-18"
        )

    def test_future_group_included_for_oct_25_payment_date(self):
        """
        GRP-0040 (start_date=2026-10-19) must be included when payment_date=2026-10-25.
        Oct-25 >= Oct-19 → group is eligible.
        """
        future_member = _make_member(FUTURE_GROUP_ID)
        future_cycle = _make_cycle(future_member["id"])

        db = self._make_preview_db(
            groups=[FUTURE_GROUP],
            members=[future_member],
            cycles=[future_cycle],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 25))

        assert result["eligible_members_count"] == 1, (
            "GRP-0040 (start_date=2026-10-19) must be included for payment_date=2026-10-25; "
            f"got eligible_members_count={result['eligible_members_count']}"
        )

    def test_group_without_start_date_always_included(self):
        """
        Groups with no start_date set are always included (legacy data safety).
        """
        no_date_group = dict(STARTED_GROUP)
        no_date_group["id"] = str(uuid4())
        no_date_group["start_date"] = None

        member = _make_member(no_date_group["id"])
        cycle = _make_cycle(member["id"])

        db = self._make_preview_db(
            groups=[no_date_group],
            members=[member],
            cycles=[cycle],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 11))

        assert result["eligible_members_count"] == 1, (
            "Groups with no start_date must always be included"
        )

    def test_group_starting_on_payment_date_is_included(self):
        """
        A group whose start_date equals the payment_date must be included
        (boundary: start_date <= payment_date is True when equal).
        """
        same_day_group = dict(STARTED_GROUP)
        same_day_group["id"] = str(uuid4())
        same_day_group["start_date"] = "2026-10-11"

        member = _make_member(same_day_group["id"])
        cycle = _make_cycle(member["id"])

        db = self._make_preview_db(
            groups=[same_day_group],
            members=[member],
            cycles=[cycle],
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 11))

        assert result["eligible_members_count"] == 1, (
            "A group starting exactly on the payment date must be included"
        )

    def test_record_week_excludes_future_group(self):
        """
        record_whole_week_collections() must also exclude groups not yet started.
        No insert rows must be produced for GRP-0040 when payment_date=2026-10-18.
        """
        db = MagicMock()

        def _ch(data=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.limit.return_value = ch
            ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _ch(data=[FUTURE_GROUP])
        empty = _ch(data=[])

        db.table.side_effect = lambda name: g_chain if name == "groups" else empty

        svc = CollectionService(db)
        req = RecordWeekRequest(payment_date=date(2026, 10, 18))
        with patch("app.services.collection_service.invalidate_dashboard_cache"):
            result = svc.record_whole_week_collections(req)

        assert result["total_recorded"] == 0, (
            "No records must be inserted for GRP-0040 when payment_date=2026-10-18 "
            f"(start_date=2026-10-19); got total_recorded={result['total_recorded']}"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# Idempotency
# ═══════════════════════════════════════════════════════════════════════════════

class TestRecordWeekIdempotency:
    """
    Re-running record_whole_week_collections() after a successful bulk recording
    must skip all members (they already have a payment for this week).
    """

    def test_retry_after_complete_success_skips_all(self):
        member = _make_member(STARTED_GROUP_ID)
        cycle = _make_cycle(member["id"])
        existing = _make_collection(member["id"], cycle["id"], 3, "2026-10-25")

        db = MagicMock()

        def _ch(data=None, side_effect=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.limit.return_value = ch
            if side_effect is not None:
                ch.execute.side_effect = side_effect
            else:
                ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _ch(data=[STARTED_GROUP])
        m_chain = _ch(data=[member])
        c_chain = _ch(data=[cycle])
        coll_chain = _ch(side_effect=[
            MagicMock(data=[existing]),   # history page 1 — existing payment in this week
            MagicMock(data=[]),           # termination
        ])
        collector_chain = _ch(data=[{"id": COLLECTOR_ID}])

        def _table(name):
            if name == "groups":
                return g_chain
            if name == "members":
                return m_chain
            if name == "loan_cycles":
                return c_chain
            if name == "collections":
                return coll_chain
            if name == "collectors":
                return collector_chain
            return _ch()

        db.table.side_effect = _table

        svc = CollectionService(db)
        req = RecordWeekRequest(payment_date=date(2026, 10, 25))
        with patch("app.services.collection_service.invalidate_dashboard_cache"):
            result = svc.record_whole_week_collections(req)

        assert result["total_recorded"] == 0
        assert result["skipped_count"] == 1


# ═══════════════════════════════════════════════════════════════════════════════
# SCOPE A — Group installment override preserved
# ═══════════════════════════════════════════════════════════════════════════════

class TestInstallmentOverride:
    """Group-level weekly_installment column (priority 1 in finance_calc) is preserved."""

    def test_group_installment_override_preserved_in_preview(self):
        """
        A group with group.weekly_installment = '1000.00' must show pending_amount=1000,
        not the scheme's default 760.
        """
        from app.core.finance_calc import get_effective_weekly_installment

        weekly = get_effective_weekly_installment(OVERRIDE_GROUP, SCHEME)
        assert weekly == Decimal("1000.00"), (
            f"get_effective_weekly_installment must return 1000 for override group, got {weekly}"
        )

        member = _make_member(OVERRIDE_GROUP_ID)
        cycle = _make_cycle(member["id"])

        db = MagicMock()

        def _ch(data=None):
            ch = MagicMock()
            ch.select.return_value = ch
            ch.eq.return_value = ch
            ch.in_.return_value = ch
            ch.order.return_value = ch
            ch.range.return_value = ch
            ch.execute.return_value = MagicMock(data=data or [])
            return ch

        g_chain = _ch(data=[OVERRIDE_GROUP])
        m_chain = _ch(data=[member])
        c_chain = _ch(data=[cycle])
        coll_chain = _ch(data=[])   # no history

        db.table.side_effect = lambda name: (
            g_chain if name == "groups" else
            m_chain if name == "members" else
            c_chain if name == "loan_cycles" else
            coll_chain
        )

        svc = CollectionService(db)
        result = svc.preview_whole_week_collections(payment_date=date(2026, 10, 25))

        assert result["eligible_members_count"] == 1
        total_pending = result["total_pending_amount"]
        assert total_pending == Decimal("1000.00"), (
            f"Expected pending_amount=1000.00 (override), got {total_pending}"
        )
