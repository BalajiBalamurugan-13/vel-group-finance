"""
VEL Finance — CashDrawer Loan Disbursement Audit Regression Tests
=================================================================
Strictly synthetic fixtures (zero production UUIDs, IDs, amounts, or PII).
Covers:
  - Multiple customers across groups, note costs, exact gross - note = net cash
  - Opening cash checkpoint filtering & excluded pre-counted loans (never deducted)
  - Exact reconciliation between get_disbursement_details() and get_summary()
  - Empty post-checkpoint state (0 deducted, pre-counted listed separately)
  - Pagination beyond 1,000 loan_transactions rows (zero truncation)
  - Minimal authorized audit fields only (no phone/address/id_proof/photo)
"""
from decimal import Decimal
import json
from unittest.mock import MagicMock

from app.services.dashboard_service import (
    DashboardService,
    SETTINGS_KEY_OPENING_BALANCE,
    SETTINGS_KEY_OPENING_DATE,
    SETTINGS_KEY_OPENING_EXCLUDED_LOANS,
)


class _Table:
    def __init__(self, rows: list[dict]):
        self._rows = rows

    def select(self, *_a, **_kw):
        return _Query(self._rows)


class _Query:
    def __init__(self, rows: list[dict]):
        self._rows = rows
        self._eq = []
        self._in = []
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

    def order(self, col, desc=False):
        self._order = (col, desc)
        return self

    def range(self, s, e):
        self._range = (s, e)
        return self

    def limit(self, n):
        self._limit = n
        return self

    def execute(self):
        data = [dict(r) for r in self._rows]
        for c, v in self._eq:
            data = [r for r in data if str(r.get(c)) == str(v)]
        for c, vals in self._in:
            data = [r for r in data if str(r.get(c)) in vals]
        if self._order:
            c, d = self._order
            data.sort(key=lambda r: str(r.get(c, "")), reverse=d)
        if self._range is not None:
            s, e = self._range
            data = data[s : min(e + 1, s + 1000)]
        else:
            data = data[:1000]
        if self._limit is not None:
            data = data[: self._limit]
        return MagicMock(data=data)


class _DB:
    def __init__(self, tables: dict[str, list[dict]]):
        self._tables = {k: _Table(v) for k, v in tables.items()}

    def table(self, name: str):
        return self._tables.setdefault(name, _Table([]))


def test_disbursement_audit_multiple_customers_note_cost_and_excluded_loans():
    excl_id = "00000000-0000-0000-0000-000000000e01"
    db = _DB({
        "settings": [
            {"key": SETTINGS_KEY_OPENING_BALANCE, "value": "50000.00"},
            {"key": SETTINGS_KEY_OPENING_DATE, "value": "2026-12-27"},
            {"key": SETTINGS_KEY_OPENING_EXCLUDED_LOANS, "value": json.dumps([excl_id])},
        ],
        "groups": [
            {"id": "g-1", "group_code": "GRP-S001", "group_name": "Synth A", "status": "Active", "location": "LocA"},
            {"id": "g-2", "group_code": "GRP-S002", "group_name": "Synth B", "status": "Active", "location": "LocB"},
        ],
        "members": [
            {"id": "m-1", "member_code": "M-S001", "member_name": "Cust One", "group_id": "g-1", "phone_number": "9000000001", "address": "Secret Addr 1", "status": "Active"},
            {"id": "m-2", "member_code": "M-S002", "member_name": "Cust Two", "group_id": "g-2", "phone_number": "9000000002", "address": "Secret Addr 2", "status": "Active"},
            {"id": "m-3", "member_code": "M-S003", "member_name": "Cust Excluded", "group_id": "g-1", "phone_number": "9000000003", "address": "Secret Addr 3", "status": "Active"},
        ],
        "loan_transactions": [
            # Historical (before checkpoint) — ignored completely
            {"id": "tx-old", "transaction_code": "TXN-S001", "member_id": "m-1", "loan_amount": "10000.00", "note_cost": "100.00", "cash_given": "9900.00", "disbursement_date": "2026-12-20"},
            # Pre-counted checkpoint exclusion (on checkpoint date) — NOT deducted
            {"id": excl_id, "transaction_code": "TXN-S002", "member_id": "m-3", "loan_amount": "10000.00", "note_cost": "100.00", "cash_given": "9900.00", "disbursement_date": "2026-12-27"},
            # Real post-checkpoint loans (different note costs!) — MUST be deducted
            {"id": "tx-new-1", "transaction_code": "TXN-S003", "member_id": "m-1", "loan_amount": "10000.00", "note_cost": "100.00", "cash_given": "9900.00", "disbursement_date": "2026-12-27"},
            {"id": "tx-new-2", "transaction_code": "TXN-S004", "member_id": "m-2", "loan_amount": "20000.00", "note_cost": "250.00", "cash_given": "19750.00", "disbursement_date": "2026-12-28"},
        ],
        "collections": [],
        "investments": [],
        "loan_cycles": [],
    })

    svc = DashboardService(db)
    summary = svc.get_summary(force_refresh=True)
    audit = svc.get_disbursement_details()

    assert audit.is_opening_cash_active is True
    assert audit.opening_cash_date == "2026-12-27"
    assert audit.count == 2
    assert audit.total_loan_amount == Decimal("30000.00")
    assert audit.total_note_cost == Decimal("350.00")
    assert audit.total_cash_given == Decimal("29650.00")
    assert audit.total_cash_given == summary.period_disbursements
    assert summary.available_cash == Decimal("50000.00") - Decimal("29650.00")

    # Sorted newest date first
    assert audit.items[0].member_code == "M-S002"
    assert audit.items[0].group_code == "GRP-S002"
    assert audit.items[0].cash_given == Decimal("19750.00")
    assert audit.items[1].member_code == "M-S001"
    assert audit.items[1].cash_given == Decimal("9900.00")

    # Excluded pre-counted loan returned separately and NOT deducted
    assert audit.excluded_count == 1
    assert audit.excluded_total_cash_given == Decimal("9900.00")
    assert audit.excluded_items[0].member_code == "M-S003"

    # Minimal audit fields only — no phone_number or address leaked
    dumped = audit.items[0].model_dump()
    assert "phone_number" not in dumped
    assert "address" not in dumped


def test_disbursement_audit_empty_state_with_excluded_loans():
    excl_id = "00000000-0000-0000-0000-000000000e02"
    db = _DB({
        "settings": [
            {"key": SETTINGS_KEY_OPENING_BALANCE, "value": "12345.00"},
            {"key": SETTINGS_KEY_OPENING_DATE, "value": "2026-12-27"},
            {"key": SETTINGS_KEY_OPENING_EXCLUDED_LOANS, "value": json.dumps([excl_id])},
        ],
        "groups": [{"id": "g-1", "group_code": "GRP-S001", "group_name": "Synth A", "status": "Active", "location": "LocA"}],
        "members": [{"id": "m-1", "member_code": "M-S001", "member_name": "Cust Pre", "group_id": "g-1", "status": "Active"}],
        "loan_transactions": [
            {"id": excl_id, "transaction_code": "TXN-S010", "member_id": "m-1", "loan_amount": "10000.00", "note_cost": "100.00", "cash_given": "9900.00", "disbursement_date": "2026-12-27"},
        ],
        "collections": [],
        "investments": [],
        "loan_cycles": [],
    })
    svc = DashboardService(db)
    summary = svc.get_summary(force_refresh=True)
    audit = svc.get_disbursement_details()

    assert audit.count == 0
    assert audit.items == []
    assert audit.total_cash_given == Decimal("0.00")
    assert summary.period_disbursements == Decimal("0.00")
    assert summary.available_cash == Decimal("12345.00")
    assert audit.excluded_count == 1
    assert audit.excluded_total_cash_given == Decimal("9900.00")


def test_disbursement_audit_paginates_over_1000_transactions():
    txs = []
    members = []
    for i in range(1105):
        mid = f"m-{i:04d}"
        members.append({"id": mid, "member_code": f"M-{i:04d}", "member_name": f"Cust {i}", "group_id": "g-1", "status": "Active"})
        txs.append({
            "id": f"tx-{i:04d}",
            "transaction_code": f"TXN-{i:04d}",
            "member_id": mid,
            "loan_amount": "1000.00",
            "note_cost": "10.00",
            "cash_given": "990.00",
            "disbursement_date": "2026-12-28",
        })

    db = _DB({
        "settings": [
            {"key": SETTINGS_KEY_OPENING_BALANCE, "value": "2000000.00"},
            {"key": SETTINGS_KEY_OPENING_DATE, "value": "2026-12-27"},
            {"key": SETTINGS_KEY_OPENING_EXCLUDED_LOANS, "value": "[]"},
        ],
        "groups": [{"id": "g-1", "group_code": "GRP-S099", "group_name": "Synth Big", "status": "Active", "location": "LocZ"}],
        "members": members,
        "loan_transactions": txs,
        "collections": [],
        "investments": [],
        "loan_cycles": [],
    })
    svc = DashboardService(db)
    summary = svc.get_summary(force_refresh=True)
    audit = svc.get_disbursement_details()

    assert audit.count == 1105
    assert len(audit.items) == 1105
    assert audit.total_cash_given == Decimal("1105") * Decimal("990.00")
    assert audit.total_cash_given == summary.period_disbursements
