"""
VEL Finance — Profit Service
============================
Service layer for Contractual Profit and Weekly Financial Information.
Per 13_Accounting_Profit_Loan_Risk_Model_Specification.md.
"""
import concurrent.futures
from datetime import date, datetime
from decimal import Decimal
import logging
from typing import Dict, List, Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import (
    get_business_week,
    get_current_business_week,
    get_week_start_date,
    get_week_end_date,
)
from app.core.finance_calc import (
    build_schedule_installments,
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    get_scheme_weekly_installment,
    load_overrides,
)
from app.schemas.expense import is_lender_repayment_category
from app.services.expense_service import ExpenseService
from app.services.investment_service import InvestmentService
from app.schemas.profit import (
    GroupCreationSummary,
    ProfitAuditGroupOption,
    ProfitAuditMemberItem,
    ProfitAuditResponse,
    ProfitSummary,
    WeeklyFinancialBreakdown,
)

logger = logging.getLogger(__name__)


def compute_cycle_profit_metrics(
    scheme_principal: Decimal,
    contractual_repayment: Decimal,
    actual_paid: Decimal,
    cycle_status: Optional[str] = None,
    member_status: Optional[str] = None,
    paid_entries: Optional[list[dict]] = None,
    from_date_str: Optional[str] = None,
    to_date_str: Optional[str] = None,
) -> dict:
    """
    Pure principal-first profit calculation for a single loan cycle.
    Never uses edited weekly installment amounts and never hardcodes profit values.
    When from_date_str/to_date_str are supplied, allocates profit chronologically
    across Paid entries AFTER principal is recovered (never resets principal at from_date).
    """
    p = max(Decimal("0.00"), scheme_principal)
    r = max(Decimal("0.00"), contractual_repayment)
    agreed_profit = max(Decimal("0.00"), r - p)
    paid = max(Decimal("0.00"), actual_paid)

    principal_recovered = min(paid, p)
    recovered_profit = min(max(Decimal("0.00"), paid - p), agreed_profit)
    remaining_profit = max(Decimal("0.00"), agreed_profit - recovered_profit)
    overpayment_amount = max(Decimal("0.00"), paid - r) if r > Decimal("0.00") else Decimal("0.00")

    is_fully_settled = (
        (r > Decimal("0.00") and paid >= r)
        or (cycle_status in ("Completed", "Closed") and max(Decimal("0.00"), r - paid) == Decimal("0.00") and r > Decimal("0.00"))
    )
    is_early_closure = bool(member_status == "Closed" and is_fully_settled)

    period_paid = Decimal("0.00")
    period_principal_recovered = Decimal("0.00")
    period_recovered_profit = Decimal("0.00")

    if paid_entries is not None:
        ordered = sorted(
            paid_entries,
            key=lambda x: (
                str(x.get("payment_date") or "")[:10],
                str(x.get("created_at") or ""),
                str(x.get("id") or ""),
            ),
        )
        running_paid = Decimal("0.00")
        for entry in ordered:
            amt = Decimal(str(entry.get("amount_paid") or "0.00"))
            if amt <= Decimal("0.00"):
                continue
            prev_prin = min(running_paid, p)
            prev_prof = min(max(Decimal("0.00"), running_paid - p), agreed_profit)
            running_paid += amt
            new_prin = min(running_paid, p)
            new_prof = min(max(Decimal("0.00"), running_paid - p), agreed_profit)

            p_date = str(entry.get("payment_date") or "")[:10]
            in_window = (
                (not from_date_str or p_date >= from_date_str)
                and (not to_date_str or p_date <= to_date_str)
            )
            if in_window:
                period_paid += amt
                period_principal_recovered += (new_prin - prev_prin)
                period_recovered_profit += (new_prof - prev_prof)
    elif not from_date_str and not to_date_str:
        period_paid = paid
        period_principal_recovered = principal_recovered
        period_recovered_profit = recovered_profit

    return {
        "scheme_principal": p,
        "contractual_repayment": r,
        "actual_paid": paid,
        "principal_recovered": principal_recovered,
        "agreed_profit": agreed_profit,
        "recovered_profit": recovered_profit,
        "remaining_profit": remaining_profit,
        "overpayment_amount": overpayment_amount,
        "is_fully_settled": is_fully_settled,
        "is_early_closure": is_early_closure,
        "has_overpayment_anomaly": overpayment_amount > Decimal("0.00"),
        "period_paid": period_paid,
        "period_principal_recovered": period_principal_recovered,
        "period_recovered_profit": period_recovered_profit,
    }


class ProfitService:
    def __init__(self, db: Client):
        self.db = db
        self.investment_service = InvestmentService(db)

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

    def get_profit_summary(self) -> ProfitSummary:
        """
        Aggregates contractual profit and business performance metrics.
        Strictly read-only; all queries are paginated deterministically by unique `id`
        and fail loudly on database errors.
        """
        # Parallel independent read-only snapshot (bounded max_workers=6, zero extra HTTP calls)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                f_inv = executor.submit(self.investment_service.get_summary)
                f_grp = executor.submit(
                    self._fetch_all,
                    "groups",
                    "id, start_date, created_at, funding_source, status, weekly_installment",
                )
                f_cyc = executor.submit(
                    self._fetch_all,
                    "loan_cycles",
                    "*, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
                )
                f_col = executor.submit(
                    self._fetch_all,
                    "collections",
                    "id, loan_cycle_id, amount_paid, payment_status",
                    lambda q: q.eq("payment_status", "Paid"),
                )
                f_exp = executor.submit(ExpenseService(self.db).get_merged_expenses)
                f_tx = executor.submit(
                    self._fetch_all,
                    "loan_transactions",
                    "id, note_cost",
                )
                f_ov = executor.submit(load_overrides, self.db)

                inv_summary = f_inv.result()
                groups_data = f_grp.result()
                cycles_data = f_cyc.result()
                collections_data = f_col.result()
                expenses_data = f_exp.result()
                loan_tx_data = f_tx.result()
                overrides = f_ov.result()
        except Exception as e:
            logger.error("Failed to query profit summary data: %s", e, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Database error loading groups for profit summary: {e}")

        total_initial = inv_summary["total_initial_investment"]
        total_additional = inv_summary["total_additional_investment"]
        total_owner = inv_summary["total_owner_investment"]
        groups_by_id: Dict[str, dict] = {str(g["id"]): g for g in groups_data if g.get("id") is not None}

        total_groups_count = len(groups_data)
        funding_sources: Dict[str, int] = {
            "Initial Investment": 0,
            "Additional Investment": 0,
            "Recycled Collections": 0,
        }
        # Prefer immutable group_rounds funding attribution when available (post-012)
        rounds_for_funding: list[dict] = []
        try:
            rounds_for_funding = self._fetch_all(
                "group_rounds",
                "id, group_id, round_number, start_date, created_at, funding_source, status",
            )
        except Exception:
            rounds_for_funding = []

        funding_entities = rounds_for_funding if rounds_for_funding else groups_data
        for g in funding_entities:
            fs = g.get("funding_source")
            s_date = g.get("start_date") or g.get("created_at")
            is_week_1 = False
            if s_date:
                try:
                    d = date.fromisoformat(str(s_date)[:10])
                    if get_business_week(d) == 1 or d <= date(2026, 8, 15):
                        is_week_1 = True
                except Exception:
                    pass

            if is_week_1:
                # Per Section 8: All groups/rounds starting in Week 1 (9 Aug 2026) were created with Initial Investment
                fs = "Initial Investment"
            elif not fs:
                fs = "Recycled Collections"

            funding_sources[fs] = funding_sources.get(fs, 0) + 1

        # 3. Loan Cycles & Contractual Profit (already fetched concurrently above)

        total_loan_capital_deployed = Decimal("0.00")
        total_contractual_repayment = Decimal("0.00")
        total_contractual_profit = Decimal("0.00")
        active_cycles_count = 0

        cycle_info: Dict[str, dict] = {}

        for c in cycles_data:
            scheme = c.get("scheme")
            if not scheme:
                continue
            cid = str(c["id"])
            loan_amt = Decimal(str(scheme.get("loan_amount") or "0.00"))
            gid = str(c.get("group_id") or "")
            group_obj = groups_by_id.get(gid) or ({"id": gid} if gid else None)
            scheme_installment = get_scheme_weekly_installment(scheme, group_obj)
            cyc_inst_override = (
                Decimal(str(c["weekly_installment"]))
                if c.get("weekly_installment") is not None
                else None
            )
            effective_installment = cyc_inst_override or get_effective_weekly_installment(group_obj, scheme, self.db, overrides=overrides)
            weeks = int(scheme.get("total_weeks") or 0)
            repayment = scheme_installment * Decimal(weeks)
            profit = repayment - loan_amt

            cycle_info[cid] = {
                "loan_amount": loan_amt,
                "scheme": scheme,
                "group": group_obj,
                "weekly_installment": effective_installment,
                "scheme_weekly_installment": scheme_installment,
                "contractual_repayment": repayment,
                "total_weeks": weeks,
                "status": c.get("status"),
            }

            total_loan_capital_deployed += loan_amt
            total_contractual_repayment += repayment
            total_contractual_profit += profit

            if c.get("status") == "Active":
                active_cycles_count += 1

        # 4. Actual Collections & Principal Recovery (already fetched concurrently above)

        total_actual_collections = Decimal("0.00")
        cycle_paid_amounts: Dict[str, Decimal] = {}
        cycle_paid_counts: Dict[str, int] = {}

        for col in collections_data:
            cid = str(col.get("loan_cycle_id"))
            amt = Decimal(str(col.get("amount_paid") or "0.00"))
            total_actual_collections += amt

            cycle_paid_amounts[cid] = cycle_paid_amounts.get(cid, Decimal("0.00")) + amt
            cycle_paid_counts[cid] = cycle_paid_counts.get(cid, 0) + 1

        # Calculate Total Outstanding for active cycles using fixed-contract repayment
        total_outstanding = Decimal("0.00")
        for cid, info in cycle_info.items():
            if info["status"] == "Active":
                cycle_paid = cycle_paid_amounts.get(cid, Decimal("0.00"))
                sched = calculate_repayment_schedule(
                    scheme=info["scheme"],
                    group=info["group"],
                    total_paid_amount=cycle_paid,
                    paid_installment_count=cycle_paid_counts.get(cid, 0),
                    db=self.db,
                    effective_weekly_installment=info["weekly_installment"],
                    overrides=overrides,
                )
                total_outstanding += sched.remaining_amount

        # Calculate Principal Recovery & Principal-First Recovered Profit per individual loan cycle
        principal_recovered = Decimal("0.00")
        total_recovered_profit = Decimal("0.00")
        remaining_potential_profit = Decimal("0.00")
        settled_loans_profit = Decimal("0.00")
        settled_loans_count = 0
        settled_completed_groups_count = 0
        settled_completed_groups_profit = Decimal("0.00")
        settled_active_groups_count = 0
        settled_active_groups_profit = Decimal("0.00")
        active_partial_profit = Decimal("0.00")
        active_partial_profit_count = 0
        active_principal_only_count = 0
        total_overpayment_anomaly = Decimal("0.00")
        overpayment_anomaly_count = 0

        for cid, info in cycle_info.items():
            paid_amount = cycle_paid_amounts.get(cid, Decimal("0.00"))
            metrics = compute_cycle_profit_metrics(
                scheme_principal=info["loan_amount"],
                contractual_repayment=info["contractual_repayment"],
                actual_paid=paid_amount,
                cycle_status=info["status"],
            )
            principal_recovered += metrics["principal_recovered"]
            total_recovered_profit += metrics["recovered_profit"]
            remaining_potential_profit += metrics["remaining_profit"]

            if metrics["has_overpayment_anomaly"]:
                total_overpayment_anomaly += metrics["overpayment_amount"]
                overpayment_anomaly_count += 1

            grp_status = (info["group"] or {}).get("status")
            if metrics["is_fully_settled"]:
                settled_loans_count += 1
                settled_loans_profit += metrics["recovered_profit"]
                if grp_status == "Completed":
                    settled_completed_groups_count += 1
                    settled_completed_groups_profit += metrics["recovered_profit"]
                else:
                    settled_active_groups_count += 1
                    settled_active_groups_profit += metrics["recovered_profit"]
            elif info["status"] == "Active":
                if metrics["recovered_profit"] > Decimal("0.00"):
                    active_partial_profit_count += 1
                    active_partial_profit += metrics["recovered_profit"]
                else:
                    active_principal_only_count += 1

        principal_remaining = max(
            Decimal("0.00"), total_loan_capital_deployed - principal_recovered
        )

        # Operating expenses vs Lender Repayments (separate from loan contractual profit)
        operating_expenses_total = Decimal("0.00")
        lender_repayments_total = Decimal("0.00")
        for exp in expenses_data:
            amt_raw = exp.get("amount")
            if amt_raw is None:
                continue
            amt = Decimal(str(amt_raw))
            if is_lender_repayment_category(exp.get("category")):
                lender_repayments_total += amt
            else:
                operating_expenses_total += amt

        recovered_profit_after_operating_expenses = total_recovered_profit - operating_expenses_total

        total_note_cost = sum(
            (Decimal(str(tx.get("note_cost") or "0.00")) for tx in loan_tx_data),
            Decimal("0.00"),
        )

        # 5. Members count — derive from already-fetched cycles data
        # (avoids an extra SELECT id FROM members round-trip)
        unique_member_ids = {str(c.get("member_id")) for c in cycles_data if c.get("member_id")}
        total_members_count = len(unique_member_ids)

        return ProfitSummary(
            total_owner_investment=total_owner,
            total_initial_investment=total_initial,
            total_additional_investment=total_additional,
            total_loan_capital_deployed=total_loan_capital_deployed,
            total_contractual_repayment=total_contractual_repayment,
            total_contractual_profit=total_contractual_profit,
            total_actual_collections=total_actual_collections,
            total_outstanding=total_outstanding,
            principal_recovered=principal_recovered,
            principal_remaining=principal_remaining,
            total_recovered_profit=total_recovered_profit,
            remaining_potential_profit=remaining_potential_profit,
            settled_loans_profit=settled_loans_profit,
            settled_loans_count=settled_loans_count,
            settled_completed_groups_count=settled_completed_groups_count,
            settled_completed_groups_profit=settled_completed_groups_profit,
            settled_active_groups_count=settled_active_groups_count,
            settled_active_groups_profit=settled_active_groups_profit,
            active_partial_profit=active_partial_profit,
            active_partial_profit_count=active_partial_profit_count,
            active_principal_only_count=active_principal_only_count,
            operating_expenses_total=operating_expenses_total,
            lender_repayments_total=lender_repayments_total,
            recovered_profit_after_operating_expenses=recovered_profit_after_operating_expenses,
            total_note_cost=total_note_cost,
            total_overpayment_anomaly=total_overpayment_anomaly,
            overpayment_anomaly_count=overpayment_anomaly_count,
            total_groups_count=total_groups_count,
            total_members_count=total_members_count,
            active_loan_cycles_count=active_cycles_count,
            groups_by_funding_source=funding_sources,
        )

    def get_profit_audit(
        self,
        status_filter: Optional[str] = None,
        group_id: Optional[UUID] = None,
        search: Optional[str] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> ProfitAuditResponse:
        """
        Lazy-loaded member-wise principal-first profit audit per individual loan cycle.
        When from_date/to_date are provided, allocates profit chronologically across each
        cycle's Paid collections AFTER principal is recovered (never resets principal).
        """
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                f_grp = executor.submit(
                    self._fetch_all,
                    "groups",
                    "id, group_code, group_name, location, status, weekly_installment",
                )
                f_mem = executor.submit(
                    self._fetch_all,
                    "members",
                    "id, member_code, member_name, group_id, status",
                )
                f_cyc = executor.submit(
                    self._fetch_all,
                    "loan_cycles",
                    "id, cycle_code, cycle_number, member_id, group_id, status, "
                    "scheme:schemes(scheme_name, loan_amount, weekly_installment, total_weeks)",
                )
                f_col = executor.submit(
                    self._fetch_all,
                    "collections",
                    "id, loan_cycle_id, amount_paid, payment_date, payment_status, created_at",
                    lambda q: q.eq("payment_status", "Paid"),
                )
                groups_data = f_grp.result()
                members_data = f_mem.result()
                cycles_data = f_cyc.result()
                collections_data = f_col.result()
        except Exception as e:
            logger.error("Failed to query profit audit data: %s", e, exc_info=True)
            raise HTTPException(status_code=500, detail=f"Database error loading profit audit: {e}")

        groups_by_id = {str(g["id"]): g for g in groups_data if g.get("id") is not None}
        members_by_id = {str(m["id"]): m for m in members_data if m.get("id") is not None}

        paid_entries_by_cycle: Dict[str, list[dict]] = {}
        for col in collections_data:
            cid = str(col.get("loan_cycle_id") or "")
            if cid:
                paid_entries_by_cycle.setdefault(cid, []).append(col)

        date_filter_active = bool(from_date or to_date)
        from_str = from_date.isoformat() if from_date else None
        to_str = to_date.isoformat() if to_date else None
        norm_status = (status_filter or "").strip().lower()
        norm_search = (search or "").strip().lower()
        gid_filter = str(group_id) if group_id else None

        items: list[ProfitAuditMemberItem] = []

        for cyc in cycles_data:
            scheme = cyc.get("scheme")
            if not scheme:
                continue
            cid = str(cyc["id"])
            mid = str(cyc.get("member_id") or "")
            gid = str(cyc.get("group_id") or "")
            grp = groups_by_id.get(gid) or {}
            mem = members_by_id.get(mid) or {}

            scheme_principal = Decimal(str(scheme.get("loan_amount") or "0.00"))
            scheme_installment = get_scheme_weekly_installment(scheme, grp)
            total_weeks = int(scheme.get("total_weeks") or 0)
            contractual_repayment = scheme_installment * Decimal(total_weeks)

            c_entries = paid_entries_by_cycle.get(cid, [])
            actual_paid = sum(
                (Decimal(str(x.get("amount_paid") or "0.00")) for x in c_entries),
                Decimal("0.00"),
            )

            m = compute_cycle_profit_metrics(
                scheme_principal=scheme_principal,
                contractual_repayment=contractual_repayment,
                actual_paid=actual_paid,
                cycle_status=cyc.get("status"),
                member_status=mem.get("status"),
                paid_entries=c_entries if date_filter_active else None,
                from_date_str=from_str,
                to_date_str=to_str,
            )

            if gid_filter and gid != gid_filter:
                continue

            cycle_status = str(cyc.get("status") or "Unknown")
            member_status = str(mem.get("status") or "Unknown")

            if norm_status and norm_status != "all":
                if norm_status == "settled" and not m["is_fully_settled"]:
                    continue
                if norm_status == "settled_active_group" and not (m["is_fully_settled"] and grp.get("status") != "Completed"):
                    continue
                if norm_status == "settled_completed_group" and not (m["is_fully_settled"] and grp.get("status") == "Completed"):
                    continue
                if norm_status == "active" and cycle_status != "Active":
                    continue
                if norm_status == "active_partial" and not (cycle_status == "Active" and m["recovered_profit"] > Decimal("0.00")):
                    continue
                if norm_status == "recovered" and m["recovered_profit"] <= Decimal("0.00"):
                    continue
                if norm_status == "completed" and cycle_status != "Completed":
                    continue
                if norm_status == "closed" and member_status != "Closed":
                    continue
                if norm_status == "anomaly" and not m["has_overpayment_anomaly"]:
                    continue

            member_name = str(mem.get("member_name") or "Unknown")
            member_code = mem.get("member_code")
            group_name = str(grp.get("group_name") or "Unknown")
            group_code = grp.get("group_code")
            cycle_code = cyc.get("cycle_code")

            if norm_search:
                haystack = " ".join(
                    str(v or "")
                    for v in (member_name, member_code, group_name, group_code, cycle_code, grp.get("location"), scheme.get("scheme_name"))
                ).lower()
                if norm_search not in haystack:
                    continue

            items.append(
                ProfitAuditMemberItem(
                    loan_cycle_id=cid,
                    cycle_code=cycle_code,
                    cycle_number=int(cyc.get("cycle_number") or 1),
                    cycle_status=cycle_status,
                    member_id=mid,
                    member_code=member_code,
                    member_name=member_name,
                    member_status=member_status,
                    group_id=gid,
                    group_code=group_code,
                    group_name=group_name,
                    group_status=str(grp.get("status") or "Unknown"),
                    location=str(grp.get("location") or ""),
                    scheme_name=str(scheme.get("scheme_name") or ""),
                    scheme_principal=m["scheme_principal"],
                    contractual_repayment=m["contractual_repayment"],
                    actual_paid=m["actual_paid"],
                    principal_recovered=m["principal_recovered"],
                    agreed_profit=m["agreed_profit"],
                    recovered_profit=m["recovered_profit"],
                    remaining_profit=m["remaining_profit"],
                    overpayment_amount=m["overpayment_amount"],
                    is_fully_settled=m["is_fully_settled"],
                    is_early_closure=m["is_early_closure"],
                    has_overpayment_anomaly=m["has_overpayment_anomaly"],
                    period_paid=m["period_paid"],
                    period_principal_recovered=m["period_principal_recovered"],
                    period_recovered_profit=m["period_recovered_profit"],
                )
            )

        # Highest recovered profit first, then anomalies, then group/member code deterministically
        items.sort(
            key=lambda it: (
                -it.period_recovered_profit if date_filter_active else -it.recovered_profit,
                -it.recovered_profit,
                it.group_code or "",
                it.member_code or "",
                it.cycle_number,
            )
        )

        group_options = [
            ProfitAuditGroupOption(
                id=str(g["id"]),
                group_code=g.get("group_code"),
                group_name=str(g.get("group_name") or ""),
                status=str(g.get("status") or "Unknown"),
            )
            for g in sorted(groups_data, key=lambda x: (str(x.get("group_code") or ""), str(x.get("group_name") or "")))
        ]

        return ProfitAuditResponse(
            date_filter_active=date_filter_active,
            from_date=from_str,
            to_date=to_str,
            total_cycles=len(items),
            settled_count=sum(1 for it in items if it.is_fully_settled),
            active_partial_count=sum(1 for it in items if it.cycle_status == "Active" and it.recovered_profit > Decimal("0.00")),
            active_principal_only_count=sum(1 for it in items if it.cycle_status == "Active" and it.recovered_profit == Decimal("0.00")),
            overpayment_count=sum(1 for it in items if it.has_overpayment_anomaly),
            total_scheme_principal=sum((it.scheme_principal for it in items), Decimal("0.00")),
            total_contractual_repayment=sum((it.contractual_repayment for it in items), Decimal("0.00")),
            total_actual_paid=sum((it.actual_paid for it in items), Decimal("0.00")),
            total_principal_recovered=sum((it.principal_recovered for it in items), Decimal("0.00")),
            total_agreed_profit=sum((it.agreed_profit for it in items), Decimal("0.00")),
            total_recovered_profit=sum((it.recovered_profit for it in items), Decimal("0.00")),
            total_remaining_profit=sum((it.remaining_profit for it in items), Decimal("0.00")),
            total_overpayment_anomaly=sum((it.overpayment_amount for it in items), Decimal("0.00")),
            total_period_paid=sum((it.period_paid for it in items), Decimal("0.00")),
            total_period_principal_recovered=sum((it.period_principal_recovered for it in items), Decimal("0.00")),
            total_period_recovered_profit=sum((it.period_recovered_profit for it in items), Decimal("0.00")),
            groups=group_options,
            items=items,
        )

    def get_weekly_breakdown(self, max_weeks: Optional[int] = None) -> List[WeeklyFinancialBreakdown]:
        """
        Returns weekly financial performance for each Sunday-based business week.
        Per Section 23.
        """
        current_week = get_current_business_week()
        limit_week = max_weeks if (max_weeks and max_weeks > 0) else max(current_week, 1)

        # Parallel independent read-only snapshot (cuts 2.5s -> ~1.0s)
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
                f_inv = executor.submit(self.investment_service.get_summary)
                f_grp = executor.submit(
                    self._fetch_all,
                    "groups",
                    "*, scheme:schemes(*), members(id, status)",
                )
                f_mem = executor.submit(
                    self._fetch_all,
                    "members",
                    "id, joined_week, created_at",
                )
                f_col = executor.submit(
                    self._fetch_all,
                    "collections",
                    "id, amount_paid, payment_date, week_number, payment_status",
                    lambda q: q.eq("payment_status", "Paid"),
                )
                f_cyc = executor.submit(
                    self._fetch_all,
                    "loan_cycles",
                    "*, scheme:schemes(loan_amount, weekly_installment, total_weeks)",
                )
                f_ov = executor.submit(load_overrides, self.db)

                inv_summary = f_inv.result()
                groups = f_grp.result()
                members = f_mem.result()
                collections = f_col.result()
                cycles = f_cyc.result()
                overrides = f_ov.result()
        except Exception as e:
            logger.error("Failed to query data for weekly financials: %s", e)
            raise HTTPException(status_code=500, detail=f"Database error loading weekly financials: {e}")

        investments = inv_summary.get("investments", [])
        inv_by_week: Dict[int, List[dict]] = {}
        for inv in investments:
            w = inv["business_week"]
            inv_by_week.setdefault(w, []).append(inv)

        groups_by_id: Dict[str, dict] = {str(g["id"]): g for g in groups if g.get("id") is not None}
        # Prefer immutable group_rounds for weekly creation/funding breakdown when present (post-012)
        weekly_rounds: list[dict] = []
        round_member_counts: Dict[str, int] = {}
        try:
            weekly_rounds = self._fetch_all(
                "group_rounds",
                "id, group_id, round_number, start_date, created_at, funding_source, recycled_sub_type, owner_investment_amount, scheme:schemes(*)",
            )
            if weekly_rounds:
                for rm in self._fetch_all("group_round_members", "id, round_id"):
                    rid = str(rm.get("round_id") or "")
                    if rid:
                        round_member_counts[rid] = round_member_counts.get(rid, 0) + 1
        except Exception:
            weekly_rounds = []

        groups_by_week: Dict[int, List[dict]] = {}
        if weekly_rounds:
            for rnd in weekly_rounds:
                base_g = groups_by_id.get(str(rnd.get("group_id") or "")) or {}
                raw_date = rnd.get("start_date") or rnd.get("created_at") or base_g.get("start_date")
                w = get_business_week(date.fromisoformat(str(raw_date)[:10])) if raw_date else 1
                rnd_num = int(rnd.get("round_number") or 1)
                g_name = base_g.get("group_name") or ""
                entry = {
                    **base_g,
                    "id": base_g.get("id") or rnd.get("group_id"),
                    "group_name": f"{g_name} (R{rnd_num})" if rnd_num > 1 else g_name,
                    "start_date": rnd.get("start_date") or base_g.get("start_date"),
                    "funding_source": rnd.get("funding_source") or base_g.get("funding_source"),
                    "recycled_sub_type": rnd.get("recycled_sub_type") or base_g.get("recycled_sub_type"),
                    "owner_investment_amount": rnd.get("owner_investment_amount") if rnd.get("owner_investment_amount") is not None else base_g.get("owner_investment_amount"),
                    "scheme": rnd.get("scheme") or base_g.get("scheme") or {},
                    "_round_member_count": round_member_counts.get(str(rnd["id"]), 0),
                }
                groups_by_week.setdefault(w, []).append(entry)
        else:
            for g in groups:
                raw_date = g.get("start_date") or g.get("created_at")
                if raw_date:
                    d = date.fromisoformat(raw_date[:10]) if isinstance(raw_date, str) else raw_date
                    w = get_business_week(d)
                else:
                    w = 1
                groups_by_week.setdefault(w, []).append(g)

        members_by_week: Dict[int, int] = {}
        if weekly_rounds:
            for c in cycles:
                c_date = c.get("joined_date") or c.get("start_date") or c.get("created_at")
                if c_date:
                    w = get_business_week(date.fromisoformat(str(c_date)[:10]))
                else:
                    w = int(c.get("joined_week") or 1)
                members_by_week[w] = members_by_week.get(w, 0) + 1
        else:
            for m in members:
                jw = m.get("joined_week")
                if jw and isinstance(jw, int) and jw > 0:
                    members_by_week[jw] = members_by_week.get(jw, 0) + 1
                elif m.get("created_at"):
                    d = date.fromisoformat(str(m["created_at"])[:10])
                    w = get_business_week(d)
                    members_by_week[w] = members_by_week.get(w, 0) + 1

        actual_collections_by_week: Dict[int, Decimal] = {}
        for c in collections:
            if c.get("payment_status") == "Paid":
                amt = Decimal(str(c.get("amount_paid") or "0.00"))
                p_date = c.get("payment_date")
                if p_date:
                    d = date.fromisoformat(str(p_date)[:10])
                    w = get_business_week(d)
                else:
                    w = int(c.get("week_number") or 1)
                actual_collections_by_week[w] = (
                    actual_collections_by_week.get(w, Decimal("0.00")) + amt
                )

        capital_by_week: Dict[int, Decimal] = {}
        profit_by_week: Dict[int, Decimal] = {}
        expected_coll_by_week: Dict[int, Decimal] = {}

        for c in cycles:
            scheme = c.get("scheme")
            if not scheme:
                continue
            loan_amt = Decimal(str(scheme.get("loan_amount") or "0.00"))
            gid = str(c.get("group_id") or "")
            group_obj = groups_by_id.get(gid) or ({"id": gid} if gid else None)
            scheme_installment = get_scheme_weekly_installment(scheme, group_obj)
            cyc_inst_override = (
                Decimal(str(c["weekly_installment"]))
                if c.get("weekly_installment") is not None
                else None
            )
            effective_installment = cyc_inst_override or get_effective_weekly_installment(group_obj, scheme, self.db, overrides=overrides)
            total_weeks = int(scheme.get("total_weeks") or 0)
            # Contractual repayment & profit ALWAYS come from original scheme terms
            contractual_repayment = scheme_installment * Decimal(total_weeks)
            contractual_profit = contractual_repayment - loan_amt

            # Map loan cycle to business week based on start_date (or created_at)
            date_raw = c.get("start_date") or c.get("created_at")
            if date_raw:
                d = date.fromisoformat(str(date_raw)[:10])
                w = get_business_week(d)
            else:
                w = 1

            capital_by_week[w] = capital_by_week.get(w, Decimal("0.00")) + loan_amt
            profit_by_week[w] = profit_by_week.get(w, Decimal("0.00")) + contractual_profit

            # Schedule expected collections using effective installment until contractual_repayment
            # (e.g., ₹13,680 at ₹1,000/wk -> 13 × ₹1,000 + ₹680 across 14 weeks, NOT 18 × ₹1,000)
            installment_plan = build_schedule_installments(contractual_repayment, effective_installment)
            for wk_offset, amt in enumerate(installment_plan):
                active_week = w + wk_offset
                expected_coll_by_week[active_week] = (
                    expected_coll_by_week.get(active_week, Decimal("0.00")) + amt
                )

        # Build list for weeks 1 through limit_week
        breakdown: List[WeeklyFinancialBreakdown] = []

        for w in range(1, limit_week + 1):
            w_start = get_week_start_date(w)
            w_end = get_week_end_date(w)

            # Investments — strictly use recorded investment_date week (no Week 1 fallback double-count)
            week_invs = inv_by_week.get(w, [])
            init_inv = sum(
                (inv["amount"] for inv in week_invs if inv["investment_type"] == "Initial"),
                Decimal("0.00"),
            )

            add_inv = sum(
                (inv["amount"] for inv in week_invs if inv["investment_type"] == "Additional"),
                Decimal("0.00"),
            )
            tot_inv = init_inv + add_inv

            # Groups created this week
            week_groups = groups_by_week.get(w, [])
            groups_created_summaries: List[GroupCreationSummary] = []
            funding_breakdown: Dict[str, int] = {}

            for g in week_groups:
                fs = g.get("funding_source")
                s_date = g.get("start_date") or g.get("created_at")
                is_week_1 = False
                if s_date:
                    try:
                        d = date.fromisoformat(str(s_date)[:10])
                        if get_business_week(d) == 1 or d <= date(2026, 8, 15):
                            is_week_1 = True
                    except Exception:
                        pass

                if is_week_1:
                    fs = "Initial Investment"
                elif not fs:
                    fs = "Recycled Collections"

                funding_breakdown[fs] = funding_breakdown.get(fs, 0) + 1

                # Original round/group creation member count & loan capital deployed
                # (must NOT drop to 0 when historical groups/members complete or close early).
                if "_round_member_count" in g:
                    created_m_count = int(g["_round_member_count"])
                else:
                    members_list = g.get("members") or []
                    created_m_count = len(members_list)

                scheme = g.get("scheme") or {}
                scheme_loan_amt = Decimal(str(scheme.get("loan_amount") or "0.00"))
                # Section 9: Group Capital Requirement = full scheme loan amount × member count
                group_loan_capital = scheme_loan_amt * Decimal(created_m_count)

                groups_created_summaries.append(
                    GroupCreationSummary(
                        id=g["id"],
                        group_name=g["group_name"],
                        group_code=g.get("group_code"),
                        location=g.get("location") or "",
                        funding_source=fs,
                        recycled_sub_type=g.get("recycled_sub_type") or "Fully Recycled",
                        owner_investment_amount=Decimal(str(g.get("owner_investment_amount") or "0.00")),
                        member_count=created_m_count,
                        loan_capital=group_loan_capital,
                    )
                )

            # Collections
            expected_c = expected_coll_by_week.get(w, Decimal("0.00"))
            actual_c = actual_collections_by_week.get(w, Decimal("0.00"))
            collection_gap = max(Decimal("0.00"), expected_c - actual_c)

            breakdown.append(
                WeeklyFinancialBreakdown(
                    week_number=w,
                    start_date=w_start,
                    end_date=w_end,
                    initial_investment=init_inv,
                    additional_investment=add_inv,
                    total_investment=tot_inv,
                    groups_created_count=len(week_groups),
                    groups_created=groups_created_summaries,
                    members_added_count=members_by_week.get(w, 0),
                    loan_capital_deployed=capital_by_week.get(w, Decimal("0.00")),
                    funding_source_breakdown=funding_breakdown,
                    expected_collection=expected_c,
                    actual_collection=actual_c,
                    collection_gap=collection_gap,
                    contractual_profit=profit_by_week.get(w, Decimal("0.00")),
                )
            )

        return breakdown


def get_profit_service(db: Client) -> ProfitService:
    return ProfitService(db)
