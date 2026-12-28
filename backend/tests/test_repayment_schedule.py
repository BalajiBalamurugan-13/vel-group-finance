"""
VEL Finance — Fixed-Contract Repayment Schedule & Overpayment Regression Tests
==============================================================================
Strictly synthetic fixtures (zero production UUIDs, group codes, or PII).
"""
import concurrent.futures
import threading
import time
from datetime import date
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.core.finance_calc import (
    build_schedule_installments,
    calculate_repayment_schedule,
)
from app.schemas.collection import (
    CollectionCreate,
    CollectionUpdate,
    PaymentStatus,
    RecordWeekRequest,
)
from app.services.collection_service import CollectionService
from app.services.dashboard_service import DashboardService
from app.services.profit_service import ProfitService


SCHEME_10K = {
    "id": str(uuid4()),
    "scheme_name": "Synth 10k/18w",
    "loan_amount": "10000.00",
    "weekly_installment": "760.00",
    "total_weeks": 18,
    "note_cost": "100.00",
}

GROUP_ID = "11111111-1111-1111-1111-111111111111"
MEMBER_ID = "22222222-2222-2222-2222-222222222222"
CYCLE_ID = "33333333-3333-3333-3333-333333333333"
COLLECTOR_ID = "44444444-4444-4444-4444-444444444444"


class _InMemoryTable:
    def __init__(self, rows: list[dict], lock=None):
        self._rows = rows
        self._lock = lock or threading.RLock()

    def _query(self, op="select", payload=None):
        return _InMemoryQuery(self._rows, self._lock, op=op, payload=payload)

    def select(self, *_a, **_kw):
        return self._query("select")

    def insert(self, payload):
        return self._query("insert", payload)

    def update(self, payload):
        return self._query("update", payload)

    def delete(self):
        return self._query("delete")


class _InMemoryQuery:
    def __init__(self, rows: list[dict], lock, op="select", payload=None):
        self._rows = rows
        self._lock = lock
        self._op = op
        self._payload = payload
        self._eq = []
        self._in = []
        self._ilike = []
        self._range = None
        self._limit = None
        self._order = None

    def select(self, *_a, **_kw):
        return self

    def eq(self, col, val):
        self._eq.append((col, val))
        return self

    def in_(self, col, vals):
        self._in.append((col, set(vals)))
        return self

    def ilike(self, col, pat):
        self._ilike.append((col, pat.strip("%").lower()))
        return self

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def range(self, start, end):
        self._range = (start, end)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row):
        for col, val in self._eq:
            if str(row.get(col)) != str(val):
                return False
        for col, vals in self._in:
            if str(row.get(col)) not in {str(v) for v in vals}:
                return False
        for col, pat in self._ilike:
            # Simple wildcard match for '%early%closure%'
            text = str(row.get(col) or "").lower()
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
                inserted = []
                for it in items:
                    rec = dict(it)
                    rec.setdefault("id", str(uuid4()))
                    rec.setdefault("created_at", "2026-12-27T10:00:00+00:00")
                    self._rows.append(rec)
                    inserted.append(dict(rec))
                return MagicMock(data=inserted)

            if self._op == "update":
                updated = []
                for r in self._rows:
                    if self._matches(r):
                        r.update(self._payload)
                        updated.append(dict(r))
                return MagicMock(data=updated)

            if self._op == "delete":
                kept = []
                deleted = []
                for r in self._rows:
                    if self._matches(r):
                        deleted.append(dict(r))
                    else:
                        kept.append(r)
                self._rows[:] = kept
                return MagicMock(data=deleted)

            # SELECT
            data = [dict(r) for r in self._rows if self._matches(r)]
            if self._order:
                col, desc = self._order
                data.sort(key=lambda r: str(r.get(col, "")), reverse=desc)
            if self._range is not None:
                s, e = self._range
                data = data[s : min(e + 1, s + 1000)]
            else:
                data = data[:1000]
            if self._limit is not None:
                data = data[: self._limit]
            return MagicMock(data=data)


class _InMemoryDB:
    def __init__(self, tables: dict[str, list[dict]]):
        self._lock = threading.RLock()
        self.tables = {k: _InMemoryTable(v, self._lock) for k, v in tables.items()}

    def table(self, name: str):
        if name not in self.tables:
            self.tables[name] = _InMemoryTable([], self._lock)
        return self.tables[name]

    def rpc(self, *_a, **_kw):
        m = MagicMock()
        m.execute.side_effect = Exception("RPC unavailable in unit test")
        return m


def _seed_override_member(
    override_installment="1000.00",
    paid_entries: list[tuple[int, str, str]] | None = None,
    member_status="Active",
    cycle_status="Active",
    group_start="2026-09-20",
):
    group = {
        "id": GROUP_ID,
        "group_name": "Synth Override 1",
        "location": "SynthLoc",
        "status": "Active",
        "start_date": group_start,
        "weekly_installment": override_installment,
        "scheme_id": SCHEME_10K["id"],
        "scheme": dict(SCHEME_10K),
    }
    member = {
        "id": MEMBER_ID,
        "member_name": "Synth Member",
        "member_code": "M-S001",
        "phone_number": "9000000001",
        "group_id": GROUP_ID,
        "status": member_status,
        "joined_week": 1,
        "group": group,
    }
    cycle = {
        "id": CYCLE_ID,
        "member_id": MEMBER_ID,
        "group_id": GROUP_ID,
        "scheme_id": SCHEME_10K["id"],
        "cycle_number": 1,
        "status": cycle_status,
        "start_date": group_start,
        "group": dict(group),
        "scheme": dict(SCHEME_10K),
    }
    colls = []
    for wk, amt, pd in (paid_entries or []):
        colls.append({
            "id": str(uuid4()),
            "loan_cycle_id": CYCLE_ID,
            "member_id": MEMBER_ID,
            "group_id": GROUP_ID,
            "collector_id": COLLECTOR_ID,
            "week_number": wk,
            "payment_date": pd,
            "amount_paid": amt,
            "payment_status": "Paid",
            "remarks": None,
        })
    return _InMemoryDB({
        "schemes": [dict(SCHEME_10K)],
        "groups": [group],
        "members": [member],
        "loan_cycles": [cycle],
        "collections": colls,
        "collectors": [{"id": COLLECTOR_ID, "collector_name": "Synth Admin", "status": "Active"}],
        "settings": [],
        "investments": [],
        "loan_transactions": [],
    })


class TestRepaymentScheduleUnit:
    def test_zero_payments_override_1000_gives_13x1000_plus_680(self):
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "1000.00"},
            total_paid_amount=Decimal("0.00"),
            paid_installment_count=0,
        )
        assert s.contractual_repayment == Decimal("13680.00")
        assert s.contractual_profit == Decimal("3680.00")
        assert s.remaining_amount == Decimal("13680.00")
        assert s.remaining_full_installments == 13
        assert s.remaining_installments == 14
        assert s.final_installment_amount == Decimal("680.00")
        assert s.next_installment_amount == Decimal("1000.00")
        assert s.scheduled_total_weeks == 14
        assert build_schedule_installments(s.contractual_repayment, Decimal("1000.00")) == [Decimal("1000.00")] * 13 + [Decimal("680.00")]

    def test_mid_loan_increase_preserves_prior_760_payments(self):
        # 2 prior ₹760 payments (₹1,520) -> switched to ₹1,000
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "1000.00"},
            total_paid_amount=Decimal("1520.00"),
            paid_installment_count=2,
            existing_week_numbers=[1, 2],
        )
        assert s.paid_installment_count == 2  # NOT 1520 // 1000 = 1!
        assert s.next_week_number == 3
        assert s.remaining_amount == Decimal("12160.00")
        assert s.remaining_full_installments == 12
        assert s.final_installment_amount == Decimal("160.00")
        assert s.remaining_installments == 13
        assert s.scheduled_total_weeks == 15

    def test_mid_loan_decrease_extends_schedule_cleanly(self):
        # 2 prior ₹760 payments (₹1,520) -> decreased to ₹500
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "500.00"},
            total_paid_amount=Decimal("1520.00"),
            paid_installment_count=2,
            existing_week_numbers=[1, 2],
        )
        assert s.remaining_amount == Decimal("12160.00")
        assert s.remaining_full_installments == 24
        assert s.final_installment_amount == Decimal("160.00")
        assert s.remaining_installments == 25
        assert s.scheduled_total_weeks == 27
        assert s.is_fully_paid is False

    def test_historical_overpayment_detected_and_clamped(self):
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "1000.00"},
            total_paid_amount=Decimal("14000.00"),
            paid_installment_count=14,
            existing_week_numbers=list(range(1, 15)),
        )
        assert s.remaining_amount == Decimal("0.00")
        assert s.overpaid_amount == Decimal("320.00")
        assert s.is_fully_paid is True
        assert s.remaining_installments == 0
        assert s.next_installment_amount == Decimal("0.00")

    def test_partial_payments_do_not_complete_at_scheme_week_count(self):
        # 18 rows × ₹500 = ₹9,000 paid on ₹13,680 obligation -> STILL OWES ₹4,680!
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "760.00"},
            total_paid_amount=Decimal("9000.00"),
            paid_installment_count=18,
            existing_week_numbers=list(range(1, 19)),
        )
        assert s.paid_installment_count == 18
        assert s.remaining_amount == Decimal("4680.00")
        assert s.is_fully_paid is False
        assert s.next_week_number == 19
        assert s.remaining_installments == 7  # 6 × 760 + 120
        assert s.final_installment_amount == Decimal("120.00")

    def test_non_contiguous_week_numbers_prevent_conflicts(self):
        s = calculate_repayment_schedule(
            scheme=SCHEME_10K,
            group={"weekly_installment": "760.00"},
            total_paid_amount=Decimal("2280.00"),
            paid_installment_count=3,
            existing_week_numbers=[1, 2, 4],  # week 3 missed
        )
        assert s.next_week_number == 5  # never conflicts with week 4


class TestCollectionEntryPointsAndGuards:
    def test_final_680_installment_preview_record_and_overpay_block(self):
        entries = [(w, "1000.00", f"2026-09-{20 + (w - 1):02d}") for w in range(1, 14)]
        db = _seed_override_member("1000.00", paid_entries=entries)
        svc = CollectionService(db)

        preview = svc.preview_whole_week_collections(payment_date=date(2026, 12, 27))
        assert preview["eligible_members_count"] == 1
        em = preview["eligible_members"][0]
        assert em["next_installment_amount"] == Decimal("680.00")
        assert em["remaining_amount"] == Decimal("680.00")
        assert em["is_final_installment"] is True
        assert preview["total_pending_amount"] == Decimal("680.00")

        # Attempting ₹1,000 when only ₹680 remains MUST fail with 400
        with pytest.raises(HTTPException) as exc:
            svc.record_collection(CollectionCreate(
                member_id=MEMBER_ID,
                week_number=14,
                amount_paid=Decimal("1000.00"),
                payment_date=date(2026, 12, 27),
            ))
        assert exc.value.status_code == 400

        # Whole-week override > remaining MUST also fail with 400
        with pytest.raises(HTTPException) as exc2:
            svc.record_whole_week_collections(RecordWeekRequest(
                payment_date=date(2026, 12, 27),
                member_overrides={MEMBER_ID: Decimal("1000.00")},
            ))
        assert exc2.value.status_code == 400

        # Whole-week default records exact ₹680 and completes the loan
        res = svc.record_whole_week_collections(RecordWeekRequest(payment_date=date(2026, 12, 27)))
        assert res["total_recorded"] == 1
        assert res["total_amount"] == Decimal("680.00")
        assert db.tables["members"]._rows[0]["status"] == "Completed"
        assert db.tables["loan_cycles"]._rows[0]["status"] == "Completed"

    def test_bulk_collections_prevents_cumulative_overpayment(self):
        entries = [(w, "1000.00", "2026-10-01") for w in range(1, 14)]  # ₹13,000 paid, ₹680 left
        db = _seed_override_member("1000.00", paid_entries=entries)
        svc = CollectionService(db)

        with pytest.raises(HTTPException) as exc:
            svc.record_bulk_collections([
                CollectionCreate(member_id=MEMBER_ID, week_number=14, amount_paid=Decimal("400.00"), payment_date=date(2026, 12, 27)),
                CollectionCreate(member_id=MEMBER_ID, week_number=15, amount_paid=Decimal("400.00"), payment_date=date(2026, 12, 27)),
            ])
        assert exc.value.status_code == 400
        # Nothing inserted
        assert len(db.tables["collections"]._rows) == 13

    def test_decreased_installment_accepts_week_19_plus(self):
        # 18 prior ₹500 rows = ₹9,000 paid on ₹13,680 (₹4,680 remaining)
        entries = [(w, "500.00", "2026-10-01") for w in range(1, 19)]
        db = _seed_override_member("500.00", paid_entries=entries)
        svc = CollectionService(db)

        rec = svc.record_collection(CollectionCreate(
            member_id=MEMBER_ID,
            week_number=19,
            amount_paid=Decimal("500.00"),
            payment_date=date(2026, 12, 27),
        ))
        assert rec["amount_paid"] == 500.0
        assert db.tables["members"]._rows[0]["status"] == "Active"  # still owes ₹4,180

    def test_historical_overpayment_blocks_week_15_and_edit_allows_downward_fix(self):
        entries = [(w, "1000.00", "2026-12-20") for w in range(1, 15)]  # ₹14,000 recorded
        db = _seed_override_member("1000.00", paid_entries=entries)
        svc = CollectionService(db)

        with pytest.raises(HTTPException) as exc:
            svc.record_collection(CollectionCreate(
                member_id=MEMBER_ID,
                week_number=15,
                amount_paid=Decimal("1000.00"),
                payment_date=date(2026, 12, 27),
            ))
        assert exc.value.status_code == 400

        # Downward edit of week 14 (1000 -> 680) MUST succeed and complete cleanly
        wk14_id = db.tables["collections"]._rows[-1]["id"]
        svc.update_collection(wk14_id, CollectionUpdate(amount_paid=Decimal("680.00")))
        total_paid = sum(Decimal(str(r["amount_paid"])) for r in db.tables["collections"]._rows)
        assert total_paid == Decimal("13680.00")
        assert db.tables["members"]._rows[0]["status"] == "Completed"
        assert db.tables["loan_cycles"]._rows[0]["status"] == "Completed"

    def test_early_closure_uses_scheme_contract_not_override(self):
        # 5 × ₹1,000 = ₹5,000 paid; contractual = ₹13,680 (NOT ₹18,000!)
        entries = [(w, "1000.00", "2026-10-01") for w in range(1, 6)]
        db = _seed_override_member("1000.00", paid_entries=entries)
        svc = CollectionService(db)

        quote = svc.get_early_loan_closure_quote(MEMBER_ID)
        assert quote["contractual_repayment"] == Decimal("13680.00")
        assert quote["total_paid_so_far"] == Decimal("5000.00")
        assert quote["early_closure_amount"] == Decimal("8680.00")
        assert quote["weeks_paid"] == 5
        assert quote["remaining_weeks"] == 9  # ceil(8680 / 1000)

    def test_concurrent_final_payment_allows_only_one_success(self):
        entries = [(w, "1000.00", "2026-10-01") for w in range(1, 14)]  # ₹680 left
        db = _seed_override_member("1000.00", paid_entries=entries)
        svc = CollectionService(db)

        def attempt():
            try:
                svc.record_collection(CollectionCreate(
                    member_id=MEMBER_ID,
                    week_number=14,
                    amount_paid=Decimal("680.00"),
                    payment_date=date(2026, 12, 27),
                ))
                return "ok"
            except HTTPException as e:
                return f"err:{e.status_code}"

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))

        assert results.count("ok") == 1
        assert sum(1 for r in results if r.startswith("err:")) == 1
        assert len(db.tables["collections"]._rows) == 14


class TestProfitAndDashboardConsistency:
    def test_profit_ignores_override_inflation_and_schedules_14_weeks(self):
        db = _seed_override_member("1000.00", paid_entries=[], group_start="2026-08-09")
        svc = ProfitService(db)
        summary = svc.get_profit_summary()
        assert summary.total_contractual_repayment == Decimal("13680.00")
        assert summary.total_contractual_profit == Decimal("3680.00")
        assert summary.total_outstanding == Decimal("13680.00")

        breakdown = svc.get_weekly_breakdown(max_weeks=18)
        assert len(breakdown) == 18
        assert breakdown[0].expected_collection == Decimal("1000.00")   # wk 1
        assert breakdown[12].expected_collection == Decimal("1000.00")  # wk 13
        assert breakdown[13].expected_collection == Decimal("680.00")   # wk 14 final
        assert breakdown[14].expected_collection == Decimal("0.00")     # wk 15 done
        assert breakdown[17].expected_collection == Decimal("0.00")     # wk 18 done

    def test_dashboard_outstanding_paginates_over_1000_rows_and_expects_final_680(self):
        # 200 active cycles × 6 paid rows each = 1,200 Paid rows (> 1,000 PostgREST cap!)
        cycles = []
        colls = []
        members = []
        g_id = str(uuid4())
        group = {
            "id": g_id,
            "group_name": "Synth Paginated",
            "location": "SynthLoc",
            "status": "Active",
            "start_date": "2026-08-09",
            "weekly_installment": "1000.00",
            "scheme_id": SCHEME_10K["id"],
            "scheme": dict(SCHEME_10K),
        }
        for i in range(200):
            mid = f"m-{i:04d}"
            cid = f"c-{i:04d}"
            members.append({"id": mid, "group_id": g_id, "status": "Active"})
            cycles.append({
                "id": cid,
                "member_id": mid,
                "group_id": g_id,
                "scheme_id": SCHEME_10K["id"],
                "status": "Active",
                "group": dict(group),
                "scheme": dict(SCHEME_10K),
            })
            # Pay 13 × ₹1,000? Let's pay 6 × ₹1,000 = ₹6,000 (1,200 rows total) -> ₹7,680 left each
            for w in range(1, 7):
                colls.append({
                    "id": f"col-{i:04d}-{w:02d}",
                    "loan_cycle_id": cid,
                    "member_id": mid,
                    "group_id": g_id,
                    "week_number": w,
                    "amount_paid": "1000.00",
                    "payment_date": "2026-12-20",
                    "payment_status": "Paid",
                })
        # Make member 0 have only ₹680 remaining (13 × ₹1,000)
        for w in range(7, 14):
            colls.append({
                "id": f"col-0000-{w:02d}",
                "loan_cycle_id": "c-0000",
                "member_id": "m-0000",
                "group_id": g_id,
                "week_number": w,
                "amount_paid": "1000.00",
                "payment_date": "2026-12-20",
                "payment_status": "Paid",
            })

        db = _InMemoryDB({
            "schemes": [dict(SCHEME_10K)],
            "groups": [group],
            "members": members,
            "loan_cycles": cycles,
            "collections": colls,
            "settings": [],
            "investments": [],
            "loan_transactions": [],
        })
        summary = DashboardService(db).get_summary(force_refresh=True)
        # Member 0: ₹680 left; Members 1..199: 199 × ₹7,680 = ₹1,528,320 -> total ₹1,529,000
        assert summary.total_outstanding == Decimal("1529000.00")
        # Member 0 expects ₹680; Members 1..199 expect ₹1,000 each -> ₹199,680
        assert summary.weekly_expected == Decimal("199680.00")
