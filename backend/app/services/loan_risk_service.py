"""
VEL Finance — Loan Risk Service
===============================
Service layer for identifying Overdue and At-Risk customer loans.
Per 13_Accounting_Profit_Loan_Risk_Model_Specification.md (Sections 17-20).

Risk Flow:
  Current  (0 weeks overdue)
     ↓
  Overdue  (1-3 weeks overdue)
     ↓
  At Risk  (4+ weeks overdue)
     ↓
  Loan Loss (Not auto-assigned — awaiting future business decision per Section 18)
"""
import concurrent.futures
from datetime import date
from decimal import Decimal
import logging
from typing import List, Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_business_week, get_current_business_week
from app.core.finance_calc import (
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    load_overrides,
)
from app.schemas.profit import LoanRiskMember, LoanRiskSummary

logger = logging.getLogger(__name__)


class LoanRiskService:
    def __init__(self, db: Client):
        self.db = db

    def _fetch_all(
        self,
        table: str,
        select: str,
        apply_filters=None,
        page_size: int = 1000,
    ) -> list[dict]:
        """Deterministic paginated query ordered by unique `id`."""
        rows: list[dict] = []
        offset = 0
        while True:
            query = self.db.table(table).select(select)
            if apply_filters is not None:
                query = apply_filters(query)
            res = query.order("id", desc=False).range(offset, offset + page_size - 1).execute()
            page = res.data or []
            if not isinstance(page, list):
                break
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return rows

    def get_loan_risk_analysis(
        self,
        group_id: Optional[UUID] = None,
        risk_status: Optional[str] = None,
        search: Optional[str] = None,
        as_of_date: Optional[date] = None,
    ) -> LoanRiskSummary:
        """
        Calculates overdue weeks and risk classification for all members with active loans.
        All reads are paginated deterministically by unique `id` and fail loudly on DB errors.
        """
        today = as_of_date or date.today()
        current_b_week = get_business_week(today) if as_of_date else get_current_business_week()

        # 1. Parallel independent read-only snapshot when unfiltered (cuts 2.4s -> ~0.9s)
        if not group_id:
            try:
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                    f_mems = executor.submit(
                        self._fetch_all,
                        "members",
                        "id, member_code, member_name, phone_number, joined_week, status, group_id, "
                        "group:groups(id, group_code, group_name, location, start_date, weekly_installment, "
                        "scheme:schemes(scheme_name, loan_amount, weekly_installment, total_weeks))",
                        lambda q: q.eq("status", "Active"),
                    )
                    f_cycs = executor.submit(
                        self._fetch_all,
                        "loan_cycles",
                        "*, scheme:schemes(scheme_name, loan_amount, weekly_installment, total_weeks)",
                        lambda q: q.eq("status", "Active"),
                    )
                    f_cols = executor.submit(
                        self._fetch_all,
                        "collections",
                        "id, loan_cycle_id, amount_paid, payment_date, week_number, payment_status",
                        lambda q: q.eq("payment_status", "Paid"),
                    )
                    f_ov = executor.submit(load_overrides, self.db)

                    active_members = f_mems.result()
                    cycles = f_cycs.result()
                    all_paid_cols = f_cols.result()
                    overrides = f_ov.result()
            except Exception as e:
                logger.error("Failed to query data for risk analysis: %s", e)
                raise HTTPException(status_code=500, detail=f"Database error loading collections for risk analysis: {e}")

            if not active_members:
                return LoanRiskSummary()

            member_id_set = {str(m["id"]) for m in active_members}
            cycle_by_id: dict[str, dict] = {}
            member_cycle_map: dict[str, str] = {}
            for c in cycles:
                mid = str(c.get("member_id") or "")
                if mid in member_id_set:
                    cid = str(c["id"])
                    member_cycle_map[mid] = cid
                    cycle_by_id[cid] = c
            cycle_ids = [cid for cid in member_cycle_map.values() if cid]
            cycle_id_set = set(cycle_ids)
            cycle_collections: dict[str, list[dict]] = {}
            for col in all_paid_cols:
                if col.get("payment_status") not in (None, "Paid"):
                    continue
                c_id = str(col.get("loan_cycle_id") or "")
                if c_id in cycle_id_set:
                    cycle_collections.setdefault(c_id, []).append(col)
            for col_list in cycle_collections.values():
                col_list.sort(key=lambda c: str(c.get("payment_date") or ""), reverse=True)
        else:
            try:
                active_members = self._fetch_all(
                    "members",
                    "id, member_code, member_name, phone_number, joined_week, status, group_id, "
                    "group:groups(id, group_code, group_name, location, start_date, weekly_installment, "
                    "scheme:schemes(scheme_name, loan_amount, weekly_installment, total_weeks))",
                    apply_filters=lambda q: q.eq("status", "Active").eq("group_id", str(group_id)),
                )
            except Exception as e:
                logger.error("Failed to query active members for risk analysis: %s", e)
                raise HTTPException(status_code=500, detail=f"Database error loading members for risk analysis: {e}")

            if not active_members:
                return LoanRiskSummary()

            overrides = load_overrides(self.db)
            member_ids = [str(m["id"]) for m in active_members]

            try:
                cycles = []
                for idx in range(0, len(member_ids), 200):
                    chunk = member_ids[idx : idx + 200]
                    cycles.extend(
                        self._fetch_all(
                            "loan_cycles",
                            "*, scheme:schemes(scheme_name, loan_amount, weekly_installment, total_weeks)",
                            apply_filters=lambda q, c=chunk: q.in_("member_id", c).eq("status", "Active"),
                        )
                    )
            except Exception as e:
                logger.error("Failed to query active loan cycles: %s", e)
                raise HTTPException(status_code=500, detail=f"Database error loading loan cycles for risk analysis: {e}")

            cycle_by_id = {str(c["id"]): c for c in cycles}
            member_cycle_map = {str(c["member_id"]): str(c["id"]) for c in cycles}
            cycle_ids = [cid for cid in member_cycle_map.values() if cid]
            cycle_collections = {}
            if cycle_ids:
                try:
                    for idx in range(0, len(cycle_ids), 200):
                        chunk = cycle_ids[idx : idx + 200]
                        rows = self._fetch_all(
                            "collections",
                            "id, loan_cycle_id, amount_paid, payment_date, week_number, payment_status",
                            apply_filters=lambda q, c=chunk: q.in_("loan_cycle_id", c).eq("payment_status", "Paid"),
                        )
                        for col in rows:
                            if col.get("payment_status") not in (None, "Paid"):
                                continue
                            c_id = str(col.get("loan_cycle_id"))
                            cycle_collections.setdefault(c_id, []).append(col)
                    for col_list in cycle_collections.values():
                        col_list.sort(key=lambda c: str(c.get("payment_date") or ""), reverse=True)
                except Exception as e:
                    logger.error("Failed to query collections for risk analysis: %s", e)
                    raise HTTPException(status_code=500, detail=f"Database error loading collections for risk analysis: {e}")

        # 3. Analyze each member's loan
        members_risk: List[LoanRiskMember] = []
        current_count = 0
        overdue_count = 0
        at_risk_count = 0
        total_overdue_amount = Decimal("0.00")
        total_outstanding_amount = Decimal("0.00")

        for member in active_members:
            group = member.get("group")
            if not group:
                continue
            scheme = group.get("scheme")
            if not scheme:
                continue

            mid = str(member["id"])
            cid = member_cycle_map.get(mid)
            active_cyc = cycle_by_id.get(cid) if cid else None
            # Prefer immutable active cycle/round scheme, installment, start_date & joined_week
            if active_cyc and isinstance(active_cyc.get("scheme"), dict):
                scheme = active_cyc["scheme"]
            cyc_inst = (
                Decimal(str(active_cyc["weekly_installment"]))
                if active_cyc and active_cyc.get("weekly_installment") is not None
                else None
            )
            weekly_installment = cyc_inst or get_effective_weekly_installment(group, scheme, self.db, overrides=overrides)
            total_weeks = int(scheme.get("total_weeks") or 0)
            loan_amount = Decimal(str(scheme.get("loan_amount") or "0.00"))
            joined_week = int(
                (active_cyc.get("joined_week") if active_cyc and active_cyc.get("joined_week") is not None else None)
                or member.get("joined_week")
                or 1
            )

            # Expected weeks calculation based on active round/cycle start_date (falls back to group.start_date)
            group_start_raw = (active_cyc.get("start_date") if active_cyc and active_cyc.get("start_date") else None) or group.get("start_date")
            if group_start_raw:
                if isinstance(group_start_raw, str):
                    g_start = date.fromisoformat(group_start_raw[:10])
                else:
                    g_start = group_start_raw
                if today < g_start:
                    elapsed_weeks = 0
                else:
                    g_start_week = get_business_week(g_start)
                    elapsed_weeks = (current_b_week - g_start_week) + 1
                    # A week is not due yet if the group's scheduled weekday
                    # has not arrived within the Sun-Sat business week.
                    today_week_day = (today.weekday() + 1) % 7
                    sched_week_day = (g_start.weekday() + 1) % 7
                    if today_week_day < sched_week_day:
                        elapsed_weeks -= 1
            else:
                elapsed_weeks = 1

            if elapsed_weeks < 1:
                expected_weeks_paid = 0
            else:
                # Per BR-022 / Formula 6, a genuine late joiner owes Weeks 1..joined_week
                # backlog on join and continues weekly through elapsed_weeks.
                expected_weeks_paid = min(total_weeks, max(elapsed_weeks, joined_week))

            # Actual paid collections (distinct from contractual amount and calendar weeks)
            paid_list = cycle_collections.get(cid, [])
            raw_coll_count = len(paid_list)
            total_paid_amount = sum(
                (Decimal(str(p.get("amount_paid") or "0.00")) for p in paid_list),
                Decimal("0.00"),
            )
            week_nums = [int(p["week_number"]) for p in paid_list if p.get("week_number") is not None]
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=total_paid_amount,
                paid_installment_count=raw_coll_count,
                existing_week_numbers=week_nums,
                db=self.db,
                effective_weekly_installment=weekly_installment,
                overrides=overrides,
            )
            actual_weeks_paid = sched.paid_installment_count

            # Cap expected calendar weeks at the schedule's total weeks (e.g., 14 wks at ₹1,000)
            expected_schedule_weeks = min(sched.scheduled_total_weeks, expected_weeks_paid)

            # Last payment date
            last_payment_date: Optional[date] = None
            if paid_list and paid_list[0].get("payment_date"):
                p_date_raw = paid_list[0]["payment_date"]
                if isinstance(p_date_raw, str):
                    last_payment_date = date.fromisoformat(p_date_raw[:10])
                else:
                    last_payment_date = p_date_raw

            # Monetary overdue & remaining balance (never exceeds contractual obligation)
            expected_due_total = min(
                sched.contractual_repayment,
                Decimal(expected_schedule_weeks) * sched.effective_weekly_installment,
            )
            overdue_amt = max(Decimal("0.00"), expected_due_total - total_paid_amount)
            outstanding_amt = sched.remaining_amount
            if overdue_amt <= Decimal("0.00") or sched.is_fully_paid:
                weeks_overdue = 0
                overdue_amt = Decimal("0.00")
            else:
                weeks_overdue = max(
                    0,
                    int((overdue_amt + sched.effective_weekly_installment - Decimal("0.01")) // sched.effective_weekly_installment),
                )

            # Determine risk status per Section 18:
            # Current: 0 overdue
            # Overdue: 1 to 3 weeks overdue
            # At Risk: 4+ weeks overdue
            if weeks_overdue == 0:
                status_label = "Current"
                current_count += 1
            elif weeks_overdue <= 3:
                status_label = "Overdue"
                overdue_count += 1
            else:
                status_label = "At Risk"
                at_risk_count += 1

            total_overdue_amount += overdue_amt
            total_outstanding_amount += outstanding_amt

            # Filter matches
            if risk_status and risk_status.lower() != status_label.lower():
                continue

            if search:
                s_term = search.strip().lower()
                m_name = (member.get("member_name") or "").lower()
                m_code = (member.get("member_code") or "").lower()
                g_name = (group.get("group_name") or "").lower()
                if (
                    s_term not in m_name
                    and s_term not in m_code
                    and s_term not in g_name
                ):
                    continue

            members_risk.append(
                LoanRiskMember(
                    member_id=member["id"],
                    member_code=member.get("member_code"),
                    member_name=member["member_name"],
                    phone_number=member.get("phone_number") or "",
                    group_id=group["id"],
                    group_code=group.get("group_code"),
                    group_name=group["group_name"],
                    location=group.get("location") or "",
                    scheme_name=scheme.get("scheme_name") or "",
                    loan_amount=loan_amount,
                    weekly_installment=weekly_installment,
                    total_weeks=total_weeks,
                    joined_week=joined_week,
                    expected_weeks_paid=expected_schedule_weeks,
                    actual_weeks_paid=actual_weeks_paid,
                    weeks_overdue=weeks_overdue,
                    overdue_amount=overdue_amt,
                    outstanding_amount=outstanding_amt,
                    total_paid_amount=total_paid_amount,
                    last_payment_date=last_payment_date,
                    risk_status=status_label,
                )
            )

        # Sort: At Risk first, then Overdue (descending weeks overdue), then Current
        status_priority = {"At Risk": 0, "Overdue": 1, "Current": 2}
        members_risk.sort(
            key=lambda m: (status_priority.get(m.risk_status, 9), -m.weeks_overdue, m.member_name)
        )

        return LoanRiskSummary(
            total_members_analyzed=len(cycles),
            current_count=current_count,
            overdue_count=overdue_count,
            at_risk_count=at_risk_count,
            total_overdue_amount=total_overdue_amount,
            total_outstanding_amount=total_outstanding_amount,
            members=members_risk,
        )


def get_loan_risk_service(db: Client) -> LoanRiskService:
    return LoanRiskService(db)
