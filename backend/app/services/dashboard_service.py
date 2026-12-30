"""
VEL Finance — Dashboard Service
=================================
Aggregates all financial metrics for the GET /api/v1/dashboard endpoint.

Per docs/07_API_SPECIFICATION.md — Module 7.
Per docs/05_BUSINESS_FORMULAS.md — Formulas 5, 11, 19.
Per docs/04_ACCOUNTING_RULES.md — Cash Summary, Outstanding Calculation.

ALL monetary arithmetic uses Python Decimal only.
No float arithmetic anywhere in this service.
"""
import concurrent.futures
import json
import logging
import time
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Callable, Optional
from uuid import uuid4

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_business_week, get_ist_today, get_week_date_range
from app.core.finance_calc import (
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    load_overrides,
)
from app.schemas.dashboard import (
    DashboardResponse,
    DisbursementAuditItem,
    DisbursementAuditResponse,
    GroupLocationSummary,
    RecentCollection,
)
from app.schemas.expense import is_lender_repayment_category
from app.services.expense_service import ExpenseService

logger = logging.getLogger(__name__)

RECENT_COLLECTIONS_LIMIT = 10
PAGE_SIZE = 1000

SETTINGS_KEY_MIGRATION_COMPLETED = "migration_completed"
SETTINGS_KEY_MIGRATION_OFFSET = "migration_offset_amount"
SETTINGS_KEY_OPENING_BALANCE = "opening_cash_balance"
SETTINGS_KEY_OPENING_DATE = "opening_cash_date"
SETTINGS_KEY_OPENING_EXCLUDED_LOANS = "opening_cash_excluded_loan_tx_ids"

# ── In-Memory TTL Cache (keyed by Asia/Kolkata business date) ──────────────────
_DASHBOARD_CACHE: Optional[DashboardResponse] = None
_DASHBOARD_CACHE_EXPIRY: float = 0.0
_DASHBOARD_CACHE_DATE: Optional[str] = None
DASHBOARD_CACHE_TTL: float = 60.0  # 60 seconds (also auto-invalidated at midnight IST)


def invalidate_dashboard_cache() -> None:
    """Invalidates the in-memory dashboard cache so the next request recomputes fresh data."""
    global _DASHBOARD_CACHE, _DASHBOARD_CACHE_EXPIRY, _DASHBOARD_CACHE_DATE
    _DASHBOARD_CACHE = None
    _DASHBOARD_CACHE_EXPIRY = 0.0
    _DASHBOARD_CACHE_DATE = None


def _parse_decimal_setting(raw_value: Optional[str], key: str) -> Decimal:
    """Parse a Decimal setting strictly, raising ValueError if malformed."""
    if raw_value is None or str(raw_value).strip() == "":
        raise ValueError(f"Setting '{key}' is empty.")
    try:
        return Decimal(str(raw_value).strip())
    except InvalidOperation as exc:
        raise ValueError(f"Setting '{key}' has invalid numeric value: {raw_value!r}") from exc


def _parse_excluded_loan_tx_ids(raw_value: Optional[str]) -> set[str]:
    """
    Parse settings['opening_cash_excluded_loan_tx_ids'] (JSON list of UUID strings).
    Returns an empty set if unset/blank; raises ValueError if malformed JSON or non-list.
    """
    if raw_value is None or str(raw_value).strip() == "":
        return set()
    parsed = json.loads(raw_value)
    if not isinstance(parsed, list):
        raise ValueError(
            f"Setting '{SETTINGS_KEY_OPENING_EXCLUDED_LOANS}' must be a JSON array of IDs."
        )
    excluded: set[str] = set()
    for item in parsed:
        if not isinstance(item, str) or not item.strip():
            raise ValueError(
                f"Setting '{SETTINGS_KEY_OPENING_EXCLUDED_LOANS}' contains an invalid ID: {item!r}"
            )
        excluded.add(item.strip())
    return excluded


class DashboardService:
    """
    Read-only aggregation service for the Dashboard.

    This service does NOT create, update, or delete any financial records.
    It reads from: collections, loan_transactions, loan_cycles,
    investments, expenses/settings, groups, members, schemes, collectors.
    """

    def __init__(self, db: Client) -> None:
        self.db = db

    # ── Query Helpers ─────────────────────────────────────────────────────────

    def _execute(self, query, max_retries: int = 2):
        """
        Executes a PostgREST query with retries on transient connection termination.
        """
        for attempt in range(max_retries + 1):
            try:
                return query.execute()
            except Exception as e:
                err_str = str(e)
                if attempt < max_retries and any(
                    term in err_str
                    for term in (
                        "ConnectionTerminated",
                        "RemoteProtocolError",
                        "connection closed",
                        "broken pipe",
                    )
                ):
                    logger.warning(
                        "Transient connection issue on Supabase query (attempt %d/%d): %s. Retrying...",
                        attempt + 1,
                        max_retries,
                        e,
                    )
                    time.sleep(0.2)
                    continue
                raise

    def _fetch_all(
        self,
        table_name: str,
        select: str,
        order_col: str = "id",
        apply_filters: Optional[Callable] = None,
    ) -> list[dict]:
        """
        Fetches ALL rows from a Supabase table using deterministic pagination
        to bypass the PostgREST 1,000-row default response cap.
        """
        rows: list[dict] = []
        offset = 0
        while True:
            query = self.db.table(table_name).select(select)
            if apply_filters is not None:
                query = apply_filters(query)
            query = query.order(order_col, desc=False).range(offset, offset + PAGE_SIZE - 1)
            res = self._execute(query)
            page = res.data or []
            if not isinstance(page, list):
                raise ValueError(f"Unexpected non-list response querying table '{table_name}'")
            rows.extend(page)
            if len(page) < PAGE_SIZE:
                break
            offset += PAGE_SIZE
        return rows

    # ── Public API ────────────────────────────────────────────────────────────

    def get_summary(self, force_refresh: bool = False) -> DashboardResponse:
        """
        Build and return the complete dashboard summary.
        All cash-related queries are paginated and fail loudly on DB errors so
        failed queries can never silently produce incorrect zero balances.
        """
        global _DASHBOARD_CACHE, _DASHBOARD_CACHE_EXPIRY, _DASHBOARD_CACHE_DATE

        is_mock = (
            self.db is None
            or "Mock" in type(self.db).__name__
            or hasattr(self.db, "_mock_name")
            or getattr(self.db, "_is_mock", False)
        )

        today = get_ist_today()
        today_str = today.isoformat()

        now = time.time()
        if (
            not force_refresh
            and not is_mock
            and _DASHBOARD_CACHE is not None
            and _DASHBOARD_CACHE_DATE == today_str
            and now < _DASHBOARD_CACHE_EXPIRY
        ):
            logger.debug("Returning cached dashboard summary from memory")
            return _DASHBOARD_CACHE

        # Load settings FIRST so checkpoint date & exclusions drive period aggregates consistently
        cash_settings = self._get_cash_settings()
        is_opening_active: bool = cash_settings["is_opening_cash_active"]
        opening_balance: Optional[Decimal] = cash_settings["opening_cash_balance"]
        opening_date_str: Optional[str] = cash_settings["opening_cash_date"]
        excluded_loan_tx_ids: set[str] = cash_settings["excluded_loan_tx_ids"]
        is_migration_completed: bool = cash_settings["is_migration_completed"]
        legacy_migration_offset: Decimal = cash_settings["migration_offset_amount"]

        # ── Consolidated Parallel Table Snapshot (cuts 26 DB queries -> ~11!) ─
        # Each table is fetched ONCE deterministically by unique `id` instead of
        # re-paginating `collections` 3 times and `groups`/`settings` twice.
        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as executor:
            f_coll = executor.submit(
                self._fetch_all,
                "collections",
                "id, loan_cycle_id, member_id, amount_paid, payment_date, payment_status",
                "id",
                lambda q: q.eq("payment_status", "Paid"),
            )
            f_loan = executor.submit(
                self._get_loan_transaction_totals,
                opening_date_str,
                excluded_loan_tx_ids,
            )
            f_inv = executor.submit(self._get_investment_totals, opening_date_str)
            f_exp = executor.submit(self._get_expense_aggregates, opening_date_str, today_str)
            f_grps = executor.submit(
                self._fetch_all,
                "groups",
                "*, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
                "id",
            )
            f_mems = executor.submit(
                self._fetch_all,
                "members",
                "id, group_id, status",
                "id",
            )
            f_cycs = executor.submit(
                self._fetch_all,
                "loan_cycles",
                "*, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
                "id",
                lambda q: q.eq("status", "Active"),
            )
            f_ov = executor.submit(load_overrides, self.db)
            f_rec = executor.submit(self._get_recent_collections)

            paid_rows = f_coll.result()
            (
                total_disbursement,
                total_loan_amount,
                total_note_cost,
                period_disbursements,
                period_loan_principal,
                period_note_cost,
                period_disbursement_count,
                excluded_loan_tx_count,
                excluded_loan_tx_amount,
            ) = f_loan.result()
            total_investments, period_investments, period_investments_count = f_inv.result()
            (
                total_expenses,
                operating_expenses_total,
                lender_repayments_total,
                expenses_count,
                period_operating_expenses,
                period_operating_expenses_count,
                period_lender_repayments,
                period_lender_repayments_count,
                period_expenses_total,
                todays_operating_expenses,
                todays_operating_expenses_count,
                todays_lender_repayments,
                todays_lender_repayments_count,
            ) = f_exp.result()
            all_groups = f_grps.result()
            all_members = f_mems.result()
            active_cycles = f_cycs.result()
            overrides = f_ov.result()
            recent_collections = f_rec.result()

        # Single-pass aggregation over Paid collections (exact Decimal)
        curr_b_week = get_business_week(today)
        week_start, week_end = get_week_date_range(curr_b_week)
        week_start_str = week_start.isoformat()
        week_end_str = week_end.isoformat()

        active_cycle_by_member: dict[str, str] = {}
        active_cycle_ids: set[str] = set()
        for cyc in active_cycles:
            if cyc.get("status") not in (None, "Active"):
                continue
            cid = str(cyc.get("id") or "")
            mid = str(cyc.get("member_id") or "")
            if cid:
                active_cycle_ids.add(cid)
                if mid:
                    active_cycle_by_member[mid] = cid

        total_collections = Decimal("0.00")
        todays_collection = Decimal("0.00")
        todays_collection_count = 0
        weekly_collected = Decimal("0.00")
        period_collections = Decimal("0.00")
        period_collections_count = 0
        paid_by_cycle: dict[str, tuple[Decimal, int]] = {}
        paid_by_member_fallback: dict[str, tuple[Decimal, int]] = {}

        for row in paid_rows:
            if row.get("payment_status") is not None and row.get("payment_status") != "Paid":
                continue
            amt_raw = row.get("amount_paid")
            if amt_raw is None:
                continue
            amt = Decimal(str(amt_raw))
            total_collections += amt
            p_date = str(row.get("payment_date") or today_str)[:10]
            if p_date == today_str:
                todays_collection += amt
                todays_collection_count += 1
            if week_start_str <= p_date <= week_end_str:
                weekly_collected += amt
            if opening_date_str is None or p_date >= opening_date_str:
                period_collections += amt
                period_collections_count += 1

            cid = str(row.get("loan_cycle_id") or "")
            if cid and cid in active_cycle_ids:
                prev_amt, prev_cnt = paid_by_cycle.get(cid, (Decimal("0.00"), 0))
                paid_by_cycle[cid] = (prev_amt + amt, prev_cnt + 1)
            mid = str(row.get("member_id") or "")
            if mid and not active_cycle_ids:
                prev_amt, prev_cnt = paid_by_member_fallback.get(mid, (Decimal("0.00"), 0))
                paid_by_member_fallback[mid] = (prev_amt + amt, prev_cnt + 1)

        # Total Outstanding across ALL active loan cycles (fixed-contract, Decimal)
        # Prefer cycle.weekly_installment (immutable round snapshot) over mutable group override.
        groups_by_id = {str(g["id"]): g for g in all_groups if g.get("id") is not None}
        active_cycle_obj_by_member: dict[str, dict] = {
            str(cyc.get("member_id")): cyc
            for cyc in active_cycles
            if cyc.get("member_id") and cyc.get("status") in (None, "Active")
        }
        total_outstanding = Decimal("0.00")
        for cycle in active_cycles:
            scheme = cycle.get("scheme")
            if not scheme:
                continue
            cid = str(cycle["id"])
            gid = str(cycle.get("group_id") or "")
            cyc_inst = (
                Decimal(str(cycle["weekly_installment"]))
                if cycle.get("weekly_installment") is not None
                else None
            )
            tot_paid, paid_cnt = paid_by_cycle.get(cid, (Decimal("0.00"), 0))
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=groups_by_id.get(gid) or ({"id": gid} if gid else None),
                total_paid_amount=tot_paid,
                paid_installment_count=paid_cnt,
                db=self.db,
                effective_weekly_installment=cyc_inst,
                overrides=overrides,
            )
            total_outstanding += sched.remaining_amount

        # Groups, members, locations & weekly expected (renewal-safe active loan_cycle_id)
        active_groups = 0
        group_map_eligible: dict[str, dict] = {}
        active_groups_list = []
        for g in all_groups:
            gid = str(g.get("id") or uuid4())
            status = g.get("status")
            if status == "Active" or status is None:
                active_groups += 1
                active_groups_list.append(g)
                start_date_raw = g.get("start_date")
                if start_date_raw and int(g.get("current_round_number") or 1) == 1:
                    try:
                        if date.fromisoformat(str(start_date_raw)[:10]) > week_end:
                            continue
                    except Exception:
                        pass
                if get_effective_weekly_installment(g, g.get("scheme"), self.db, overrides=overrides) > Decimal("0.00"):
                    group_map_eligible[gid] = g

        active_members = 0
        member_count_by_group: dict[str, int] = {}
        weekly_expected = Decimal("0.00")
        for m in all_members:
            status = m.get("status")
            if status == "Active" or status is None:
                active_members += 1
                gid = str(m.get("group_id") or "")
                member_count_by_group[gid] = member_count_by_group.get(gid, 0) + 1
                g = group_map_eligible.get(gid)
                if g is not None:
                    mid = str(m.get("id") or "")
                    active_cyc = active_cycle_obj_by_member.get(mid)
                    # Prefer active cycle's immutable scheme & round start_date/installment over mutable group fields
                    if active_cyc and active_cyc.get("start_date"):
                        try:
                            if date.fromisoformat(str(active_cyc["start_date"])[:10]) > week_end:
                                continue
                        except Exception:
                            pass
                    scheme = (active_cyc.get("scheme") if active_cyc and isinstance(active_cyc.get("scheme"), dict) else None) or g.get("scheme")
                    cyc_inst = (
                        Decimal(str(active_cyc["weekly_installment"]))
                        if active_cyc and active_cyc.get("weekly_installment") is not None
                        else None
                    )
                    if scheme and scheme.get("total_weeks"):
                        active_cid = active_cycle_by_member.get(mid)
                        if active_cid:
                            tot_paid, paid_cnt = paid_by_cycle.get(active_cid, (Decimal("0.00"), 0))
                        elif not active_cycle_ids:
                            tot_paid, paid_cnt = paid_by_member_fallback.get(mid, (Decimal("0.00"), 0))
                        else:
                            tot_paid, paid_cnt = (Decimal("0.00"), 0)
                        sched = calculate_repayment_schedule(
                            scheme=scheme,
                            group=g,
                            total_paid_amount=tot_paid,
                            paid_installment_count=paid_cnt,
                            db=self.db,
                            effective_weekly_installment=cyc_inst,
                            overrides=overrides,
                        )
                        weekly_expected += sched.next_installment_amount
                    else:
                        weekly_expected += cyc_inst or get_effective_weekly_installment(g, scheme, self.db, overrides=overrides)

        total_groups = len(all_groups)
        total_members = len(all_members)
        location_map: dict[str, dict] = {}
        for g in active_groups_list:
            loc = (g.get("location") or "Unknown").strip() or "Unknown"
            if loc not in location_map:
                location_map[loc] = {"active_groups": 0, "active_members": 0}
            location_map[loc]["active_groups"] += 1
            gid = str(g.get("id") or "")
            location_map[loc]["active_members"] += member_count_by_group.get(gid, 0)
        groups_by_location = [
            GroupLocationSummary(
                location=loc,
                active_groups=data["active_groups"],
                active_members=data["active_members"],
            )
            for loc, data in sorted(location_map.items())
        ]

        weekly_pending = max(Decimal("0.00"), weekly_expected - weekly_collected)
        weekly_progress = (
            round(float((weekly_collected / weekly_expected) * 100), 2)
            if weekly_expected > 0
            else 0.0
        )

        # Cumulative all-time cash flows (paginated, exact)
        total_cash_in = total_collections + total_investments
        total_cash_out = total_disbursement + total_expenses

        if is_opening_active and opening_balance is not None:
            # Dated opening cash checkpoint is authoritative.
            # Legacy migration_offset_amount is intentionally ignored to prevent double-counting.
            effective_migration_offset = Decimal("0.00")
            available_cash = (
                opening_balance
                + period_collections
                + period_investments
                - period_disbursements
                - period_operating_expenses
                - period_lender_repayments
            )
            weekly_opening_cash = opening_balance
            weekly_investment = period_investments
            weekly_disbursement = period_disbursements
            weekly_disbursement_count = period_disbursement_count
        else:
            # Legacy mode (no opening cash checkpoint configured)
            effective_migration_offset = legacy_migration_offset
            available_cash = (total_cash_in - total_cash_out) + effective_migration_offset
            weekly_opening_cash = weekly_collected
            weekly_investment = period_investments
            weekly_disbursement = period_disbursements
            weekly_disbursement_count = period_disbursement_count

        response = DashboardResponse(
            available_cash=available_cash,
            total_cash_in=total_cash_in,
            total_cash_out=total_cash_out,
            total_investment=total_investments,
            total_collection=total_collections,
            total_expenses=total_expenses,
            operating_expenses_total=operating_expenses_total,
            lender_repayments_total=lender_repayments_total,
            expenses_count=expenses_count,
            migration_offset=effective_migration_offset,
            is_migration_completed=is_migration_completed,
            is_opening_cash_active=is_opening_active,
            opening_cash_balance=opening_balance,
            opening_cash_date=opening_date_str,
            excluded_loan_tx_count=excluded_loan_tx_count,
            excluded_loan_tx_amount=excluded_loan_tx_amount,
            period_collections=period_collections,
            period_collections_count=period_collections_count,
            period_investments=period_investments,
            period_investments_count=period_investments_count,
            period_disbursements=period_disbursements,
            period_loan_principal=period_loan_principal,
            period_note_cost=period_note_cost,
            period_disbursement_count=period_disbursement_count,
            period_operating_expenses=period_operating_expenses,
            period_operating_expenses_count=period_operating_expenses_count,
            period_lender_repayments=period_lender_repayments,
            period_lender_repayments_count=period_lender_repayments_count,
            period_expenses_total=period_expenses_total,
            business_date=today_str,
            todays_collection=todays_collection,
            todays_collection_count=todays_collection_count,
            todays_operating_expenses=todays_operating_expenses,
            todays_operating_expenses_count=todays_operating_expenses_count,
            todays_lender_repayments=todays_lender_repayments,
            todays_lender_repayments_count=todays_lender_repayments_count,
            total_disbursement=total_disbursement,
            total_loan_amount=total_loan_amount,
            total_note_cost=total_note_cost,
            total_outstanding=total_outstanding,
            active_groups=active_groups,
            active_members=active_members,
            total_groups=total_groups,
            total_members=total_members,
            weekly_expected=weekly_expected,
            weekly_collected=weekly_collected,
            weekly_pending=weekly_pending,
            weekly_progress=weekly_progress,
            weekly_opening_cash=weekly_opening_cash,
            weekly_investment=weekly_investment,
            weekly_disbursement=weekly_disbursement,
            weekly_disbursement_count=weekly_disbursement_count,
            groups_by_location=groups_by_location,
            recent_collections=recent_collections,
        )

        if not is_mock:
            _DASHBOARD_CACHE = response
            _DASHBOARD_CACHE_EXPIRY = now + DASHBOARD_CACHE_TTL
            _DASHBOARD_CACHE_DATE = today_str
        return response

    # ── Private helpers ───────────────────────────────────────────────────────

    def _get_cash_settings(self) -> dict:
        """
        Loads opening cash checkpoint and legacy migration metadata from settings.
        Raises on database or configuration parse errors instead of silently defaulting.
        """
        res = self._execute(
            self.db.table("settings")
            .select("key, value")
            .in_(
                "key",
                [
                    SETTINGS_KEY_MIGRATION_COMPLETED,
                    SETTINGS_KEY_MIGRATION_OFFSET,
                    SETTINGS_KEY_OPENING_BALANCE,
                    SETTINGS_KEY_OPENING_DATE,
                    SETTINGS_KEY_OPENING_EXCLUDED_LOANS,
                ],
            )
        )
        rows = res.data or []
        data_map = {r["key"]: r.get("value") for r in rows if "key" in r}

        completed_at = data_map.get(SETTINGS_KEY_MIGRATION_COMPLETED)
        is_migration_completed = bool(completed_at)

        raw_offset = data_map.get(SETTINGS_KEY_MIGRATION_OFFSET)
        migration_offset = (
            _parse_decimal_setting(raw_offset, SETTINGS_KEY_MIGRATION_OFFSET)
            if raw_offset is not None and str(raw_offset).strip() != ""
            else Decimal("0.00")
        )

        raw_opening_balance = data_map.get(SETTINGS_KEY_OPENING_BALANCE)
        raw_opening_date = data_map.get(SETTINGS_KEY_OPENING_DATE)
        has_balance = raw_opening_balance is not None and str(raw_opening_balance).strip() != ""
        has_date = raw_opening_date is not None and str(raw_opening_date).strip() != ""

        if has_balance != has_date:
            raise ValueError(
                "Incomplete opening cash checkpoint configuration: both "
                f"'{SETTINGS_KEY_OPENING_BALANCE}' and '{SETTINGS_KEY_OPENING_DATE}' must be set together."
            )

        if has_balance and has_date:
            opening_balance = _parse_decimal_setting(raw_opening_balance, SETTINGS_KEY_OPENING_BALANCE)
            opening_date = date.fromisoformat(str(raw_opening_date).strip()[:10]).isoformat()
            excluded_ids = _parse_excluded_loan_tx_ids(data_map.get(SETTINGS_KEY_OPENING_EXCLUDED_LOANS))
            return {
                "is_opening_cash_active": True,
                "opening_cash_balance": opening_balance,
                "opening_cash_date": opening_date,
                "excluded_loan_tx_ids": excluded_ids,
                "is_migration_completed": is_migration_completed,
                "completed_at": completed_at,
                "migration_offset_amount": migration_offset,
            }

        return {
            "is_opening_cash_active": False,
            "opening_cash_balance": None,
            "opening_cash_date": None,
            "excluded_loan_tx_ids": set(),
            "is_migration_completed": is_migration_completed,
            "completed_at": completed_at,
            "migration_offset_amount": migration_offset,
        }

    def _get_collection_aggregates(
        self,
        today: date,
        opening_date_str: Optional[str] = None,
    ) -> tuple[Decimal, Decimal, int, Decimal, Decimal, int]:
        """
        Paginates ALL Paid collections and computes:
        (total_collections, todays_collection, todays_count, weekly_collected,
         period_collections, period_collections_count).
        Raises on database error (never returns silent zeros).
        """
        rows = self._fetch_all(
            "collections",
            "id, amount_paid, payment_date, payment_status",
            order_col="id",
            apply_filters=lambda q: q.eq("payment_status", "Paid"),
        )
        today_str = today.isoformat()

        curr_b_week = get_business_week(today)
        week_start, week_end = get_week_date_range(curr_b_week)
        week_start_str = week_start.isoformat()
        week_end_str = week_end.isoformat()

        total_collections = Decimal("0.00")
        todays_collection = Decimal("0.00")
        todays_count = 0
        weekly_collected = Decimal("0.00")
        period_collections = Decimal("0.00")
        period_collections_count = 0

        for row in rows:
            status = row.get("payment_status")
            if status is not None and status != "Paid":
                continue
            amt_raw = row.get("amount_paid")
            if amt_raw is None:
                continue
            amt = Decimal(str(amt_raw))
            total_collections += amt
            p_date = str(row.get("payment_date") or today_str)[:10]

            if p_date == today_str:
                todays_collection += amt
                todays_count += 1

            if week_start_str <= p_date <= week_end_str:
                weekly_collected += amt

            if opening_date_str is None or p_date >= opening_date_str:
                period_collections += amt
                period_collections_count += 1

        return (
            total_collections,
            todays_collection,
            todays_count,
            weekly_collected,
            period_collections,
            period_collections_count,
        )

    def _get_loan_transaction_totals(
        self,
        opening_date_str: Optional[str] = None,
        excluded_loan_tx_ids: Optional[set[str]] = None,
    ) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, int, int, Decimal]:
        """
        Paginates ALL loan_transactions and computes all-time and period totals.
        Excludes ONLY explicit transaction IDs in excluded_loan_tx_ids from the
        post-checkpoint period deduction.
        Raises on database error (never returns silent zeros).
        """
        rows = self._fetch_all(
            "loan_transactions",
            "id, cash_given, loan_amount, note_cost, disbursement_date",
            order_col="id",
        )
        excluded_ids = excluded_loan_tx_ids or set()

        total_cash_out = Decimal("0.00")
        total_loan_amount = Decimal("0.00")
        total_note_cost = Decimal("0.00")

        period_disbursements = Decimal("0.00")
        period_loan_principal = Decimal("0.00")
        period_note_cost = Decimal("0.00")
        period_disbursement_count = 0

        excluded_count = 0
        excluded_amount = Decimal("0.00")

        for row in rows:
            tx_id = str(row["id"]) if row.get("id") is not None else ""
            cg = Decimal(str(row["cash_given"])) if row.get("cash_given") is not None else Decimal("0.00")
            la = Decimal(str(row["loan_amount"])) if row.get("loan_amount") is not None else Decimal("0.00")
            nc = Decimal(str(row["note_cost"])) if row.get("note_cost") is not None else Decimal("0.00")

            total_cash_out += cg
            total_loan_amount += la
            total_note_cost += nc

            d_date = str(row.get("disbursement_date") or "")[:10]
            if opening_date_str is None:
                # Legacy mode (no checkpoint): include all loans in period metrics
                period_disbursements += cg
                period_loan_principal += la
                period_note_cost += nc
                period_disbursement_count += 1
            elif d_date >= opening_date_str:
                if tx_id and tx_id in excluded_ids:
                    excluded_count += 1
                    excluded_amount += cg
                else:
                    period_disbursements += cg
                    period_loan_principal += la
                    period_note_cost += nc
                    period_disbursement_count += 1

        if excluded_ids and excluded_count != len(excluded_ids):
            logger.warning(
                "Opening cash checkpoint excluded ID count mismatch: configured=%d, matched_on_or_after_%s=%d",
                len(excluded_ids),
                opening_date_str,
                excluded_count,
            )

        return (
            total_cash_out,
            total_loan_amount,
            total_note_cost,
            period_disbursements,
            period_loan_principal,
            period_note_cost,
            period_disbursement_count,
            excluded_count,
            excluded_amount,
        )

    def _get_investment_totals(
        self,
        opening_date_str: Optional[str] = None,
    ) -> tuple[Decimal, Decimal, int]:
        """
        Paginates ALL owner investments and computes all-time and post-checkpoint totals.
        Raises on database error (never returns silent zeros).
        """
        rows = self._fetch_all(
            "investments",
            "id, amount, investment_date",
            order_col="id",
        )
        total_inv = Decimal("0.00")
        period_inv = Decimal("0.00")
        period_count = 0

        for row in rows:
            amt_raw = row.get("amount")
            if amt_raw is None:
                continue
            amt = Decimal(str(amt_raw))
            total_inv += amt
            inv_date = str(row.get("investment_date") or "")[:10]
            if opening_date_str is None or inv_date >= opening_date_str:
                period_inv += amt
                period_count += 1

        return total_inv, period_inv, period_count

    def _fetch_by_ids_chunked(
        self,
        table_name: str,
        select: str,
        ids: list[str],
        chunk_size: int = 200,
    ) -> dict[str, dict]:
        """Fetches minimal rows by UUID list in safe chunks (avoids URL length & 1,000-row caps)."""
        out: dict[str, dict] = {}
        unique_ids = sorted({str(i) for i in ids if i})
        for idx in range(0, len(unique_ids), chunk_size):
            chunk = unique_ids[idx : idx + chunk_size]
            res = self._execute(
                self.db.table(table_name).select(select).in_("id", chunk)
            )
            rows = res.data or []
            if not isinstance(rows, list):
                raise ValueError(f"Unexpected non-list response querying '{table_name}'")
            for r in rows:
                if isinstance(r, dict) and r.get("id") is not None:
                    out[str(r["id"])] = r
        return out

    def get_disbursement_details(self) -> DisbursementAuditResponse:
        """
        Returns the exact itemized loan disbursements deducted from Available Cash
        using the identical R1 opening cash checkpoint rules and pagination as
        _get_loan_transaction_totals().

        - `items`: post-checkpoint disbursements NOT in excluded_loan_tx_ids
          (or all disbursements in legacy mode when checkpoint is inactive).
        - `excluded_items`: checkpoint-excluded pre-counted loans (informational
          only — NOT deducted from Available Cash).
        - Uses only minimal authorized audit fields (no phone, address, ID proof, photo).
        """
        cash_settings = self._get_cash_settings()
        is_opening_active: bool = cash_settings["is_opening_cash_active"]
        opening_date_str: Optional[str] = cash_settings["opening_cash_date"]
        excluded_ids: set[str] = cash_settings["excluded_loan_tx_ids"]

        all_rows = self._fetch_all(
            "loan_transactions",
            "id, transaction_code, loan_cycle_id, member_id, loan_amount, note_cost, cash_given, disbursement_date",
            order_col="id",
        )

        included_rows: list[dict] = []
        excluded_rows: list[dict] = []

        for row in all_rows:
            tx_id = str(row["id"]) if row.get("id") is not None else ""
            d_date = str(row.get("disbursement_date") or "")[:10]
            if not is_opening_active or opening_date_str is None:
                included_rows.append(row)
            elif d_date >= opening_date_str:
                if tx_id and tx_id in excluded_ids:
                    excluded_rows.append(row)
                else:
                    included_rows.append(row)

        relevant_rows = included_rows + excluded_rows
        member_ids = [str(r.get("member_id") or "") for r in relevant_rows if r.get("member_id")]
        cycle_ids = [str(r.get("loan_cycle_id") or "") for r in relevant_rows if r.get("loan_cycle_id")]
        members_map = (
            self._fetch_by_ids_chunked(
                "members",
                "id, member_code, member_name, group_id",
                member_ids,
            )
            if member_ids
            else {}
        )
        cycles_map = (
            self._fetch_by_ids_chunked(
                "loan_cycles",
                "*",
                cycle_ids,
            )
            if cycle_ids
            else {}
        )
        # Resolve group_id strictly from loan_cycles.group_id (falls back to members.group_id)
        group_ids = list({
            str(c.get("group_id") or "")
            for c in cycles_map.values()
            if c.get("group_id")
        } | {
            str(m.get("group_id") or "")
            for m in members_map.values()
            if m.get("group_id")
        })
        groups_map = (
            self._fetch_by_ids_chunked(
                "groups",
                "id, group_code, group_name",
                group_ids,
            )
            if group_ids
            else {}
        )

        # Resolve round numbers when round_id exists (post-012)
        round_ids = [str(c.get("round_id")) for c in cycles_map.values() if c.get("round_id")]
        rounds_map: dict[str, dict] = {}
        if round_ids:
            try:
                rounds_map = self._fetch_by_ids_chunked("group_rounds", "id, round_number", round_ids)
            except Exception:
                rounds_map = {}

        def _build_item(r: dict) -> DisbursementAuditItem:
            mid = str(r.get("member_id") or "")
            cid = str(r.get("loan_cycle_id") or "")
            mem = members_map.get(mid) or {}
            cyc = cycles_map.get(cid) or {}
            gid = str(cyc.get("group_id") or mem.get("group_id") or "") or None
            grp = groups_map.get(gid) if gid else {}
            rnd = rounds_map.get(str(cyc.get("round_id") or "")) if cyc.get("round_id") else {}
            d_raw = str(r.get("disbursement_date") or "")[:10]
            return DisbursementAuditItem(
                id=str(r["id"]),
                transaction_code=r.get("transaction_code"),
                member_id=mid,
                member_code=mem.get("member_code"),
                member_name=mem.get("member_name"),
                group_id=gid,
                group_code=grp.get("group_code") if grp else None,
                group_name=grp.get("group_name") if grp else None,
                loan_cycle_id=cid or None,
                cycle_number=int(cyc["cycle_number"]) if cyc.get("cycle_number") is not None else None,
                round_number=int(rnd["round_number"]) if rnd and rnd.get("round_number") is not None else None,
                disbursement_date=date.fromisoformat(d_raw),
                loan_amount=Decimal(str(r.get("loan_amount") or "0.00")).quantize(Decimal("0.01")),
                note_cost=Decimal(str(r.get("note_cost") or "0.00")).quantize(Decimal("0.01")),
                cash_given=Decimal(str(r.get("cash_given") or "0.00")).quantize(Decimal("0.01")),
            )

        def _sort_key(item: DisbursementAuditItem) -> tuple:
            return (
                item.disbursement_date.toordinal(),
                item.transaction_code or "",
                item.id,
            )

        items = sorted((_build_item(r) for r in included_rows), key=_sort_key, reverse=True)
        excl_items = sorted((_build_item(r) for r in excluded_rows), key=_sort_key, reverse=True)

        total_loan = sum((i.loan_amount for i in items), Decimal("0.00"))
        total_note = sum((i.note_cost for i in items), Decimal("0.00"))
        total_cash = sum((i.cash_given for i in items), Decimal("0.00"))

        excl_loan = sum((i.loan_amount for i in excl_items), Decimal("0.00"))
        excl_note = sum((i.note_cost for i in excl_items), Decimal("0.00"))
        excl_cash = sum((i.cash_given for i in excl_items), Decimal("0.00"))

        return DisbursementAuditResponse(
            is_opening_cash_active=is_opening_active,
            opening_cash_date=opening_date_str,
            count=len(items),
            total_loan_amount=total_loan,
            total_note_cost=total_note,
            total_cash_given=total_cash,
            items=items,
            excluded_count=len(excl_items),
            excluded_total_loan_amount=excl_loan,
            excluded_total_note_cost=excl_note,
            excluded_total_cash_given=excl_cash,
            excluded_items=excl_items,
        )

    def _get_expense_aggregates(
        self,
        opening_date_str: Optional[str] = None,
        today_str: Optional[str] = None,
    ) -> tuple[Decimal, Decimal, Decimal, int, Decimal, int, Decimal, int, Decimal, Decimal, int, Decimal, int]:
        """
        Aggregates ALL deduplicated expenses and lender repayments across public.expenses
        (if present) and settings['business_expenses'].
        Raises on non-missing-table database errors (never returns silent zeros).
        """
        all_expenses = ExpenseService(self.db).get_merged_expenses()
        ist_today_str = today_str or get_ist_today().isoformat()

        total_expenses = Decimal("0.00")
        operating_total = Decimal("0.00")
        lender_total = Decimal("0.00")

        period_operating = Decimal("0.00")
        period_operating_count = 0
        period_lender = Decimal("0.00")
        period_lender_count = 0

        todays_operating = Decimal("0.00")
        todays_operating_count = 0
        todays_lender = Decimal("0.00")
        todays_lender_count = 0

        for row in all_expenses:
            amt_raw = row.get("amount")
            if amt_raw is None:
                continue
            amt = Decimal(str(amt_raw))
            is_lender = is_lender_repayment_category(row.get("category"))
            exp_date = str(row.get("date") or "")[:10]

            total_expenses += amt
            if is_lender:
                lender_total += amt
            else:
                operating_total += amt

            if opening_date_str is None or exp_date >= opening_date_str:
                if is_lender:
                    period_lender += amt
                    period_lender_count += 1
                else:
                    period_operating += amt
                    period_operating_count += 1

            if exp_date == ist_today_str:
                if is_lender:
                    todays_lender += amt
                    todays_lender_count += 1
                else:
                    todays_operating += amt
                    todays_operating_count += 1

        period_total = period_operating + period_lender
        return (
            total_expenses,
            operating_total,
            lender_total,
            len(all_expenses),
            period_operating,
            period_operating_count,
            period_lender,
            period_lender_count,
            period_total,
            todays_operating,
            todays_operating_count,
            todays_lender,
            todays_lender_count,
        )

    def _save_setting(self, key: str, value: str, description: Optional[str] = None) -> None:
        """
        Upserts a key-value record in the settings table.
        """
        now_iso = datetime.now(timezone.utc).isoformat()
        existing = (
            self.db.table("settings")
            .select("id")
            .eq("key", key)
            .limit(1)
            .execute()
        )
        if existing.data:
            self.db.table("settings").update({
                "value": value,
                "updated_at": now_iso,
            }).eq("key", key).execute()
        else:
            self.db.table("settings").insert({
                "key": key,
                "value": value,
                "description": description or f"Setting {key}",
                "created_at": now_iso,
                "updated_at": now_iso,
            }).execute()

    def get_migration_status_data(self) -> dict:
        """
        Returns migration status and current Available Cash.
        """
        cash_settings = self._get_cash_settings()
        summary = self.get_summary(force_refresh=True)
        return {
            "completed": cash_settings["is_migration_completed"],
            "completed_at": cash_settings["completed_at"],
            "offset_amount": summary.migration_offset,
            "current_balance": summary.available_cash,
        }

    def complete_migration(self) -> dict:
        """
        Legacy calibration endpoint that zeroes Available Cash via migration_offset_amount.
        Blocked when an explicit dated opening cash checkpoint is active to prevent
        accidentally overwriting the confirmed opening balance.
        """
        cash_settings = self._get_cash_settings()
        if cash_settings["is_opening_cash_active"]:
            raise HTTPException(
                status_code=409,
                detail=(
                    "A confirmed opening cash checkpoint is active "
                    f"(opening_cash_date={cash_settings['opening_cash_date']}). "
                    "Legacy zero-calibration is disabled to protect the opening balance."
                ),
            )

        today = date.today()
        total_collections, _, _, _, _, _ = self._get_collection_aggregates(today, None)
        total_investments, _, _ = self._get_investment_totals(None)
        total_disbursement, _, _, _, _, _, _, _, _ = self._get_loan_transaction_totals(None, None)
        total_expenses = self._get_expense_aggregates(None)[0]

        raw_balance = (total_collections + total_investments) - (total_disbursement + total_expenses)
        offset_amount = -raw_balance

        now_iso = datetime.now(timezone.utc).isoformat()
        self._save_setting(
            SETTINGS_KEY_MIGRATION_OFFSET,
            str(offset_amount),
            "Calibration offset to bring pre-migration historical Available Cash to zero",
        )
        self._save_setting(
            SETTINGS_KEY_MIGRATION_COMPLETED,
            now_iso,
            "Timestamp when initial migration was finalized",
        )

        invalidate_dashboard_cache()
        logger.info(
            "Completed initial migration: raw_balance=%s, offset=%s",
            raw_balance,
            offset_amount,
        )

        return {
            "message": "Initial migration completed successfully. Available Cash is now ₹0.00.",
            "offset_amount": offset_amount,
            "completed_at": now_iso,
        }

    def _get_total_outstanding(self) -> Decimal:
        """
        Paginated, fixed-contract Total Outstanding across ALL active loan cycles.
        Uses calculate_repayment_schedule() so:
        - Never truncated by the PostgREST 1,000-row cap.
        - Contractual obligation always comes from scheme.weekly_installment × total_weeks.
        - Overpaid cycles contribute 0.00 (never negative).
        """
        cycles = self._fetch_all(
            "loan_cycles",
            "id, member_id, group_id, scheme_id, status, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
            order_col="id",
            apply_filters=lambda q: q.eq("status", "Active"),
        )
        if not cycles:
            return Decimal("0.00")

        # loan_cycles has a composite FK via members (no direct FK to groups in PostgREST),
        # so fetch group weekly_installment overrides separately and map by group_id.
        group_rows = self._fetch_all(
            "groups",
            "id, weekly_installment",
            order_col="id",
        )
        groups_by_id = {str(g["id"]): g for g in group_rows if g.get("id") is not None}

        # Load fresh per-request override snapshot (zero stale cross-worker cache)
        overrides = load_overrides(self.db)

        # Fetch ALL Paid collections (paginated) and index by loan_cycle_id
        active_cycle_ids = {str(c["id"]) for c in cycles}
        paid_rows = self._fetch_all(
            "collections",
            "id, loan_cycle_id, amount_paid, week_number, payment_status",
            order_col="id",
            apply_filters=lambda q: q.eq("payment_status", "Paid"),
        )
        paid_counts: dict[str, int] = {}
        paid_amounts: dict[str, Decimal] = {}
        for row in paid_rows:
            if row.get("payment_status") is not None and row.get("payment_status") != "Paid":
                continue
            cid = str(row.get("loan_cycle_id") or "")
            if cid not in active_cycle_ids:
                continue
            paid_counts[cid] = paid_counts.get(cid, 0) + 1
            amt = Decimal(str(row.get("amount_paid") or "0.00"))
            paid_amounts[cid] = paid_amounts.get(cid, Decimal("0.00")) + amt

        total_outstanding = Decimal("0.00")
        for cycle in cycles:
            scheme = cycle.get("scheme")
            if not scheme:
                continue
            cid = str(cycle["id"])
            gid = str(cycle.get("group_id") or "")
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=groups_by_id.get(gid) or ({"id": gid} if gid else None),
                total_paid_amount=paid_amounts.get(cid, Decimal("0.00")),
                paid_installment_count=paid_counts.get(cid, 0),
                db=self.db,
                overrides=overrides,
            )
            total_outstanding += sched.remaining_amount

        return total_outstanding

    def _get_group_and_member_aggregates(
        self,
    ) -> tuple[int, int, int, int, Decimal, list[GroupLocationSummary]]:
        """
        Consolidates groups, members, locations, and weekly expected using paginated queries,
        active loan_cycle_id scoping (renewal-safe!), and the authoritative fixed-contract
        repayment schedule (so final partial installments like ₹680 contribute ₹680, and
        fully-paid members contribute ₹0).
        Raises on database error (never returns silent zeros).
        """
        overrides = load_overrides(self.db)
        groups = self._fetch_all(
            "groups",
            "*, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
            order_col="id",
        )
        members = self._fetch_all(
            "members",
            "id, group_id, status",
            order_col="id",
        )
        active_cycles = self._fetch_all(
            "loan_cycles",
            "id, member_id, group_id, status",
            order_col="id",
            apply_filters=lambda q: q.eq("status", "Active"),
        )
        active_cycle_by_member: dict[str, str] = {}
        active_cycle_ids: set[str] = set()
        for cyc in active_cycles:
            if cyc.get("status") not in (None, "Active"):
                continue
            cid = str(cyc.get("id") or "")
            mid = str(cyc.get("member_id") or "")
            if cid and mid:
                active_cycle_by_member[mid] = cid
                active_cycle_ids.add(cid)

        paid_rows = self._fetch_all(
            "collections",
            "id, loan_cycle_id, member_id, amount_paid, payment_status",
            order_col="id",
            apply_filters=lambda q: q.eq("payment_status", "Paid"),
        )
        paid_by_cycle: dict[str, tuple[Decimal, int]] = {}
        paid_by_member_fallback: dict[str, tuple[Decimal, int]] = {}
        for row in paid_rows:
            if row.get("payment_status") is not None and row.get("payment_status") != "Paid":
                continue
            amt = Decimal(str(row.get("amount_paid") or "0.00"))
            cid = str(row.get("loan_cycle_id") or "")
            if cid and cid in active_cycle_ids:
                prev_amt, prev_cnt = paid_by_cycle.get(cid, (Decimal("0.00"), 0))
                paid_by_cycle[cid] = (prev_amt + amt, prev_cnt + 1)
            mid = str(row.get("member_id") or "")
            if mid and not active_cycle_ids:
                prev_amt, prev_cnt = paid_by_member_fallback.get(mid, (Decimal("0.00"), 0))
                paid_by_member_fallback[mid] = (prev_amt + amt, prev_cnt + 1)

        today = date.today()
        curr_b_week = get_business_week(today)
        _, curr_week_end = get_week_date_range(curr_b_week)

        active_groups = 0
        group_map_eligible: dict[str, dict] = {}
        active_groups_list = []
        for g in groups:
            gid = str(g.get("id") or uuid4())
            status = g.get("status")
            if status == "Active" or status is None:
                active_groups += 1
                active_groups_list.append(g)

                start_date_raw = g.get("start_date")
                if start_date_raw:
                    try:
                        g_start = date.fromisoformat(str(start_date_raw)[:10])
                        if g_start > curr_week_end:
                            continue
                    except Exception:
                        pass

                weekly_inst = get_effective_weekly_installment(g, g.get("scheme"), self.db, overrides=overrides)
                if weekly_inst > Decimal("0.00"):
                    group_map_eligible[gid] = g

        active_members = 0
        member_count_by_group: dict[str, int] = {}
        weekly_expected = Decimal("0.00")

        for m in members:
            status = m.get("status")
            if status == "Active" or status is None:
                active_members += 1
                gid = str(m.get("group_id") or "")
                member_count_by_group[gid] = member_count_by_group.get(gid, 0) + 1
                g = group_map_eligible.get(gid)
                if g is not None:
                    scheme = g.get("scheme")
                    if scheme and scheme.get("total_weeks"):
                        mid = str(m.get("id") or "")
                        active_cid = active_cycle_by_member.get(mid)
                        if active_cid:
                            tot_paid, paid_cnt = paid_by_cycle.get(active_cid, (Decimal("0.00"), 0))
                        elif not active_cycle_ids:
                            tot_paid, paid_cnt = paid_by_member_fallback.get(mid, (Decimal("0.00"), 0))
                        else:
                            tot_paid, paid_cnt = (Decimal("0.00"), 0)
                        sched = calculate_repayment_schedule(
                            scheme=scheme,
                            group=g,
                            total_paid_amount=tot_paid,
                            paid_installment_count=paid_cnt,
                            db=self.db,
                            overrides=overrides,
                        )
                        weekly_expected += sched.next_installment_amount
                    else:
                        weekly_expected += get_effective_weekly_installment(g, scheme, self.db, overrides=overrides)

        location_map: dict[str, dict] = {}
        for g in active_groups_list:
            loc = (g.get("location") or "Unknown").strip() or "Unknown"
            if loc not in location_map:
                location_map[loc] = {"active_groups": 0, "active_members": 0}
            location_map[loc]["active_groups"] += 1
            gid = str(g.get("id") or "")
            location_map[loc]["active_members"] += member_count_by_group.get(gid, 0)

        groups_by_location = [
            GroupLocationSummary(
                location=loc,
                active_groups=data["active_groups"],
                active_members=data["active_members"],
            )
            for loc, data in sorted(location_map.items())
        ]

        return (
            active_groups,
            len(groups),
            active_members,
            len(members),
            weekly_expected,
            groups_by_location,
        )

    def _get_recent_collections(self) -> list[RecentCollection]:
        """
        Returns the latest RECENT_COLLECTIONS_LIMIT paid collection records
        enriched with member name, group name, location, and collector name.
        """
        try:
            res = self._execute(
                self.db.table("collections")
                .select("id, receipt_code, member_id, group_id, loan_cycle_id, week_number, amount_paid, payment_date, payment_status, collector:collectors(collector_name)")
                .eq("payment_status", "Paid")
                .order("payment_date", desc=True)
                .order("created_at", desc=True)
                .limit(RECENT_COLLECTIONS_LIMIT)
            )
            rows = res.data or []
            if not rows:
                return []

            member_ids = list({str(r["member_id"]) for r in rows if r.get("member_id")})
            group_ids = list({str(r["group_id"]) for r in rows if r.get("group_id")})

            member_map: dict[str, dict] = {}
            if member_ids:
                m_res = self._execute(
                    self.db.table("members")
                    .select("id, member_name, member_code")
                    .in_("id", member_ids)
                )
                member_map = {str(m["id"]): m for m in (m_res.data or [])}

            group_map: dict[str, dict] = {}
            if group_ids:
                g_res = self._execute(
                    self.db.table("groups")
                    .select("id, group_name, location, group_code")
                    .in_("id", group_ids)
                )
                group_map = {str(g["id"]): g for g in (g_res.data or [])}

            recent: list[RecentCollection] = []
            for row in rows:
                mid = str(row.get("member_id", ""))
                gid = str(row.get("group_id", ""))
                member = member_map.get(mid, {})
                group = group_map.get(gid, {})

                collector = row.get("collector") or {}
                collector_name: Optional[str] = None
                if isinstance(collector, dict):
                    collector_name = collector.get("collector_name")

                recent.append(
                    RecentCollection(
                        id=str(row.get("id") or uuid4()),
                        receipt_code=row.get("receipt_code"),
                        member_id=mid,
                        member_code=member.get("member_code"),
                        member_name=member.get("member_name"),
                        group_id=gid,
                        group_code=group.get("group_code"),
                        group_name=group.get("group_name"),
                        location=group.get("location"),
                        collector_name=collector_name,
                        week_number=int(row.get("week_number", 0)),
                        amount_paid=Decimal(str(row.get("amount_paid", 0))),
                        payment_date=date.fromisoformat(str(row["payment_date"])) if row.get("payment_date") else date.today(),
                        payment_status=str(row.get("payment_status", "")),
                    )
                )
            return recent
        except Exception:
            logger.exception("Failed to get recent collections")
            return []


def get_dashboard_service(db: Client) -> DashboardService:
    """Dependency provider for DashboardService."""
    return DashboardService(db)
