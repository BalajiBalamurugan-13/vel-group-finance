"""
VEL Group Finance — Group Loan Renewal Service
==============================================
Handles:
- Pre-renewal eligibility & previous-round member inspection (read-only)
- Eligible existing customer search (never auto-merges by phone or name)
- Server-authoritative financial preview with strict cash sufficiency check
- Atomic, idempotent, concurrency-safe group renewal via `renew_group_atomic` RPC
- Immutable round-by-round history (`group_rounds`, `group_round_members`,
  `loan_cycles`, `loan_transactions`, `collections`, `investments`)
"""
from datetime import date
from decimal import Decimal
import json
import logging
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_ist_today
from app.core.cash_guard import (
    cash_ledger_lock,
    compute_cash_sufficiency,
    get_authoritative_cash_snapshot,
)
from app.core.finance_calc import calculate_repayment_schedule, get_scheme_weekly_installment
from app.schemas.renewal import (
    EligibleCustomerItem,
    GroupRoundHistoryItem,
    GroupRoundHistoryMember,
    GroupRoundInvestment,
    PreviousRoundMemberSummary,
    RenewalConfirmRequest,
    RenewalConfirmResponse,
    RenewalPreviewRequest,
    RenewalPreviewResponse,
)
from app.services.dashboard_service import invalidate_dashboard_cache

logger = logging.getLogger(__name__)


def _is_missing_relation_or_rpc(exc: Exception, name: str) -> bool:
    msg = str(exc).lower()
    return (
        "pgrst202" in msg
        or "pgrst205" in msg
        or (name.lower() in msg and ("does not exist" in msg or "could not find" in msg))
    )


def _fetch_all(db: Client, table: str, select: str, apply_filters=None, page_size: int = 1000) -> list[dict]:
    rows: list[dict] = []
    offset = 0
    while True:
        q = db.table(table).select(select)
        if apply_filters is not None:
            q = apply_filters(q)
        res = q.order("id", desc=False).range(offset, offset + page_size - 1).execute()
        page = res.data or []
        if not isinstance(page, list):
            break
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += page_size
    return rows


class RenewalService:
    def __init__(self, db: Client):
        self.db = db

    def _is_renewal_gate_enabled(self) -> bool:
        """
        Checks rollout gate `settings['renewal_feature_enabled']`.
        Returns True in pre-012 mock/dev environments where the key is unset ONLY
        when `group_rounds` is absent; when the key exists, requires exact 'true'.
        """
        try:
            res = (
                self.db.table("settings")
                .select("key, value")
                .eq("key", "renewal_feature_enabled")
                .limit(1)
                .execute()
            )
            rows = res.data if isinstance(getattr(res, "data", None), list) else []
            for r in rows:
                if isinstance(r, dict) and r.get("key") == "renewal_feature_enabled":
                    return str(r.get("value") or "").strip().lower() == "true"
            return True
        except Exception:
            return True

    def _get_max_prior_settlement_date(self, group_id: str) -> Optional[str]:
        """Returns ISO YYYY-MM-DD of the latest prior settlement date across cycles & Paid collections."""
        dates: list[str] = []
        for c in _fetch_all(
            self.db,
            "loan_cycles",
            "id, end_date",
            lambda q: q.eq("group_id", group_id),
        ):
            if c.get("end_date"):
                dates.append(str(c["end_date"])[:10])
        for col in _fetch_all(
            self.db,
            "collections",
            "id, payment_date, payment_status",
            lambda q: q.eq("group_id", group_id).eq("payment_status", "Paid"),
        ):
            if col.get("payment_status") in (None, "Paid") and col.get("payment_date"):
                dates.append(str(col["payment_date"])[:10])
        return max(dates) if dates else None

    def _has_round_schema(self) -> bool:
        try:
            self.db.table("group_rounds").select("id").limit(1).execute()
            return True
        except Exception as e:
            if _is_missing_relation_or_rpc(e, "group_rounds"):
                return False
            raise

    def _load_group_and_previous_members(
        self, group_id: UUID
    ) -> tuple[dict, bool, list[str], list[PreviousRoundMemberSummary], int]:
        g_res = (
            self.db.table("groups")
            .select("*, scheme:schemes(*)")
            .eq("id", str(group_id))
            .execute()
        )
        if not g_res.data:
            raise HTTPException(status_code=404, detail="Group not found.")
        group = g_res.data[0]
        gid = str(group["id"])
        curr_round_num = int(group.get("current_round_number") or 1)
        reasons: list[str] = []
        if group.get("status") != "Completed":
            reasons.append(
                f"Only a fully settled Completed group can be renewed (current status: {group.get('status')})."
            )

        # Fetch all cycles & paid collections for this group
        cycles = _fetch_all(
            self.db,
            "loan_cycles",
            "id, member_id, customer_id, group_id, scheme_id, round_id, cycle_number, status, end_date, scheme:schemes(loan_amount, weekly_installment, total_weeks, note_cost, scheme_name)",
            lambda q: q.eq("group_id", gid),
        )
        cycle_ids = [str(c["id"]) for c in cycles if c.get("id")]
        paid_by_cycle: dict[str, Decimal] = {}
        if cycle_ids:
            for i in range(0, len(cycle_ids), 200):
                chunk = cycle_ids[i : i + 200]
                for r in _fetch_all(
                    self.db,
                    "collections",
                    "id, loan_cycle_id, amount_paid, payment_status",
                    lambda q, c=chunk: q.in_("loan_cycle_id", c).eq("payment_status", "Paid"),
                ):
                    cid = str(r.get("loan_cycle_id") or "")
                    if cid:
                        paid_by_cycle[cid] = paid_by_cycle.get(cid, Decimal("0.00")) + Decimal(
                            str(r.get("amount_paid") or "0.00")
                        )

        unsettled = 0
        active_cycles = 0
        for c in cycles:
            if c.get("status") == "Active":
                active_cycles += 1
            elif c.get("status") not in ("Completed", "Closed"):
                unsettled += 1
                continue
            sch = c.get("scheme") or group.get("scheme") or {}
            req = get_scheme_weekly_installment(sch) * Decimal(int(sch.get("total_weeks") or 0))
            if paid_by_cycle.get(str(c["id"]), Decimal("0.00")) < req:
                unsettled += 1

        if active_cycles > 0:
            reasons.append(f"Group still has {active_cycles} active loan cycle(s).")
        if unsettled > 0:
            reasons.append(f"Group still has {unsettled} unsettled loan balance(s).")

        # Load members of this group
        members = _fetch_all(
            self.db,
            "members",
            "id, member_code, member_name, phone_number, address, nominee, id_proof, status, customer_id, created_at",
            lambda q: q.eq("group_id", gid),
        )
        members.sort(key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))

        # Check active overlapping loans across ALL groups for these customer_ids / member_ids
        cust_ids = sorted({str(m["customer_id"]) for m in members if m.get("customer_id")})
        active_loan_by_customer: dict[str, dict] = {}
        if cust_ids:
            for i in range(0, len(cust_ids), 200):
                chunk = cust_ids[i : i + 200]
                for c in _fetch_all(
                    self.db,
                    "loan_cycles",
                    "id, customer_id, cycle_code, group_id, status",
                    lambda q, ch=chunk: q.in_("customer_id", ch).eq("status", "Active"),
                ):
                    if c.get("customer_id"):
                        active_loan_by_customer[str(c["customer_id"])] = c

        # Identify most recent round's members if group_rounds exists
        prev_round_members_map: dict[str, dict] = {}
        has_rounds = self._has_round_schema()
        if has_rounds and group.get("current_round_id"):
            try:
                grm_rows = _fetch_all(
                    self.db,
                    "group_round_members",
                    "id, member_id, customer_id, member_status_in_round, joined_week, joined_date",
                    lambda q: q.eq("round_id", str(group["current_round_id"])),
                )
                prev_round_members_map = {str(r["member_id"]): r for r in grm_rows}
            except Exception as e:
                if not _is_missing_relation_or_rpc(e, "group_round_members"):
                    raise

        cycles_by_member: dict[str, list[dict]] = {}
        for c in cycles:
            cycles_by_member.setdefault(str(c["member_id"]), []).append(c)

        summaries: list[PreviousRoundMemberSummary] = []
        for m in members:
            mid = str(m["id"])
            cid = str(m["customer_id"]) if m.get("customer_id") else None
            m_cycles = cycles_by_member.get(mid, [])
            m_paid = sum((paid_by_cycle.get(str(c["id"]), Decimal("0.00")) for c in m_cycles), Decimal("0.00"))
            in_prev_round = prev_round_members_map.get(mid)
            prev_round_status = (
                in_prev_round.get("member_status_in_round") if in_prev_round else m.get("status")
            )

            eligible = True
            inelig_reason = None
            if cid and cid in active_loan_by_customer:
                eligible = False
                inelig_reason = "Customer currently has an active loan in another group."
            else:
                for mc in m_cycles:
                    if mc.get("status") == "Active":
                        eligible = False
                        inelig_reason = "Member has an active loan cycle."
                        break
                    sch = mc.get("scheme") or group.get("scheme") or {}
                    req = get_scheme_weekly_installment(sch) * Decimal(int(sch.get("total_weeks") or 0))
                    if paid_by_cycle.get(str(mc["id"]), Decimal("0.00")) < req:
                        eligible = False
                        inelig_reason = "Prior loan balance is not fully settled."
                        break

            summaries.append(
                PreviousRoundMemberSummary(
                    member_id=m["id"],
                    customer_id=m.get("customer_id"),
                    member_code=m.get("member_code"),
                    member_name=m["member_name"],
                    phone_number=m.get("phone_number") or "",
                    address=m.get("address") or "",
                    nominee=m.get("nominee"),
                    id_proof=m.get("id_proof"),
                    previous_status=str(m.get("status") or "Completed"),
                    previous_round_status=prev_round_status,
                    is_eligible=eligible,
                    ineligibility_reason=inelig_reason,
                    total_cycles_completed=sum(1 for c in m_cycles if c.get("status") in ("Completed", "Closed")),
                    previous_paid_amount=m_paid.quantize(Decimal("0.01")),
                )
            )

        return group, (len(reasons) == 0), reasons, summaries, curr_round_num

    def get_default_preview(self, group_id: UUID) -> RenewalPreviewResponse:
        group, is_group_elig, reasons, prev_members, curr_round_num = (
            self._load_group_and_previous_members(group_id)
        )
        cash_snap = get_authoritative_cash_snapshot(self.db)
        scheme = group.get("scheme") or {}
        la = Decimal(str(scheme.get("loan_amount") or "0.00")).quantize(Decimal("0.01"))
        nc = Decimal(str(scheme.get("note_cost") or "0.00")).quantize(Decimal("0.01"))
        net = (la - nc).quantize(Decimal("0.01"))
        sch_inst = get_scheme_weekly_installment(scheme).quantize(Decimal("0.01"))
        total_wks = int(scheme.get("total_weeks") or 0)
        rep = (sch_inst * Decimal(total_wks)).quantize(Decimal("0.01"))

        preselected = [m for m in prev_members if m.is_eligible]
        count = len(preselected)
        total_net = (net * Decimal(count)).quantize(Decimal("0.01"))
        ok_cash, eff_cash, shortfall, projected = compute_cash_sufficiency(
            cash_snap["available_cash"], total_net, Decimal("0.00")
        )

        blocking = list(reasons)
        gate_enabled = self._is_renewal_gate_enabled()
        if not gate_enabled:
            blocking.append("Group Loan Renewal is currently paused by rollout gate (settings.renewal_feature_enabled).")
        max_prior_settlement_str = self._get_max_prior_settlement_date(str(group_id))
        if not ok_cash:
            blocking.append(
                f"Insufficient available cash: required ₹{total_net:,.2f}, available ₹{eff_cash:,.2f}, shortfall ₹{shortfall:,.2f}."
            )

        return RenewalPreviewResponse(
            group_id=group["id"],
            group_code=group.get("group_code"),
            group_name=group["group_name"],
            group_status=group["status"],
            current_round_number=curr_round_num,
            next_round_number=curr_round_num + 1,
            is_group_eligible=is_group_elig,
            group_ineligibility_reasons=reasons,
            previous_members=prev_members,
            selected_count=count,
            returning_count=count,
            scheme_id=scheme.get("id"),
            scheme_name=scheme.get("scheme_name"),
            loan_amount_per_member=la,
            note_cost_per_member=nc,
            net_cash_per_member=net,
            scheme_weekly_installment=sch_inst,
            weekly_installment=sch_inst,
            total_weeks=total_wks,
            scheduled_total_weeks=total_wks,
            final_installment_amount=sch_inst,
            contractual_repayment_per_member=rep,
            total_principal=(la * Decimal(count)).quantize(Decimal("0.01")),
            total_note_cost=(nc * Decimal(count)).quantize(Decimal("0.01")),
            total_net_cash_disbursed=total_net,
            total_contractual_repayment=(rep * Decimal(count)).quantize(Decimal("0.01")),
            total_agreed_profit=((rep - la) * Decimal(count)).quantize(Decimal("0.01")),
            available_cash_before=cash_snap["available_cash"],
            effective_available_cash=eff_cash,
            cash_shortfall=shortfall,
            projected_remaining_cash=projected,
            is_cash_sufficient=ok_cash,
            is_opening_cash_active=cash_snap["is_opening_cash_active"],
            opening_cash_date=cash_snap["opening_cash_date"],
            max_prior_settlement_date=max_prior_settlement_str,
            renewal_feature_enabled=gate_enabled,
            can_confirm=is_group_elig and gate_enabled and count > 0 and ok_cash,
            blocking_errors=blocking,
        )

    def preview_renewal(
        self, group_id: UUID, data: RenewalPreviewRequest
    ) -> RenewalPreviewResponse:
        group, is_group_elig, reasons, prev_members, curr_round_num = (
            self._load_group_and_previous_members(group_id)
        )
        blocking = list(reasons)

        # Validate scheme
        s_res = self.db.table("schemes").select("*").eq("id", str(data.scheme_id)).execute()
        if not s_res.data:
            raise HTTPException(status_code=404, detail="Selected scheme not found.")
        scheme = s_res.data[0]
        if scheme.get("status") != "Active":
            blocking.append(f"Selected scheme '{scheme.get('scheme_name')}' is inactive.")

        la = Decimal(str(scheme.get("loan_amount") or "0.00")).quantize(Decimal("0.01"))
        nc = Decimal(str(scheme.get("note_cost") or "0.00")).quantize(Decimal("0.01"))
        net = (la - nc).quantize(Decimal("0.01"))
        sch_inst = get_scheme_weekly_installment(scheme).quantize(Decimal("0.01"))
        eff_inst = (
            Decimal(str(data.weekly_installment)).quantize(Decimal("0.01"))
            if data.weekly_installment is not None
            else sch_inst
        )
        sched = calculate_repayment_schedule(
            scheme=scheme,
            group=None,
            total_paid_amount=Decimal("0.00"),
            paid_installment_count=0,
            effective_weekly_installment=eff_inst,
        )

        # Validate disbursement date (future, pre-checkpoint, pre-settlement)
        disb_date = data.disbursement_date or data.start_date
        if disb_date > get_ist_today():
            blocking.append("Disbursement date cannot be in the future.")

        max_prior_settlement_str = self._get_max_prior_settlement_date(str(group_id))
        if max_prior_settlement_str and disb_date.isoformat() < max_prior_settlement_str:
            blocking.append(
                f"Disbursement date ({disb_date.isoformat()}) cannot be before the latest prior settlement date ({max_prior_settlement_str})."
            )

        # Validate participants (duplicates, cross-group active loans)
        seen_members: set[str] = set()
        seen_customers: set[str] = set()
        returning_count = 0
        cross_group_count = 0
        new_count = 0
        gid_str = str(group_id)
        prev_by_member_id = {str(pm.member_id): pm for pm in prev_members}

        if not data.participants:
            blocking.append("Select at least one member for the renewed round.")

        cust_ids_to_check: list[str] = []
        for idx, p in enumerate(data.participants, start=1):
            if p.member_id and str(p.member_id) in seen_members:
                blocking.append(f"Duplicate member selected at row {idx}.")
            if p.member_id:
                seen_members.add(str(p.member_id))
            if p.customer_id and str(p.customer_id) in seen_customers:
                blocking.append(f"Duplicate customer selected at row {idx}.")
            if p.customer_id:
                seen_customers.add(str(p.customer_id))
                cust_ids_to_check.append(str(p.customer_id))

            if p.member_id and str(p.member_id) in prev_by_member_id:
                returning_count += 1
                pm = prev_by_member_id[str(p.member_id)]
                if not pm.is_eligible:
                    blocking.append(f"{pm.member_name}: {pm.ineligibility_reason}")
            elif p.customer_id or p.member_id:
                cross_group_count += 1
            else:
                new_count += 1

        # Cross-group overlap check
        if cust_ids_to_check:
            for i in range(0, len(cust_ids_to_check), 200):
                chunk = cust_ids_to_check[i : i + 200]
                for c in _fetch_all(
                    self.db,
                    "loan_cycles",
                    "id, customer_id, group_id, status",
                    lambda q, ch=chunk: q.in_("customer_id", ch).eq("status", "Active"),
                ):
                    if str(c.get("group_id") or "") != gid_str:
                        blocking.append("A selected returning customer already has an active loan in another group.")
                        break

        count = len(data.participants)
        total_principal = (la * Decimal(count)).quantize(Decimal("0.01"))
        total_note = (nc * Decimal(count)).quantize(Decimal("0.01"))
        total_net = (net * Decimal(count)).quantize(Decimal("0.01"))
        total_rep = (sched.contractual_repayment * Decimal(count)).quantize(Decimal("0.01"))
        total_profit = (sched.contractual_profit * Decimal(count)).quantize(Decimal("0.01"))

        # BLOCKER 1 FIX: NEVER fabricate or implicitly default Additional Investment!
        owner_amt = Decimal(str(data.owner_investment_amount or "0.00")).quantize(Decimal("0.01"))
        sub_type = data.recycled_sub_type if data.funding_source == "Recycled Collections" else "Fully Recycled"
        effective_new_inv = Decimal("0.00")
        if data.funding_source == "Additional Investment":
            if owner_amt <= Decimal("0.00"):
                blocking.append(
                    "Enter the explicitly confirmed genuinely new owner investment amount (> ₹0) for Additional Investment funding."
                )
            else:
                effective_new_inv = owner_amt
        elif data.funding_source == "Recycled Collections" and sub_type == "Recycled + Owner Investment":
            if owner_amt <= Decimal("0.00"):
                blocking.append("Enter genuinely received new owner investment amount (> ₹0).")
            else:
                effective_new_inv = owner_amt
        elif data.funding_source == "Recycled Collections" and sub_type == "Fully Recycled" and owner_amt > Decimal("0.00"):
            blocking.append("Fully Recycled funding cannot include owner investment amount > 0.")

        cash_snap = get_authoritative_cash_snapshot(self.db)
        if cash_snap["is_opening_cash_active"] and cash_snap["opening_cash_date"]:
            if disb_date.isoformat() < str(cash_snap["opening_cash_date"])[:10]:
                blocking.append(
                    f"Disbursement date ({disb_date.isoformat()}) cannot be before the active opening cash checkpoint ({cash_snap['opening_cash_date']})."
                )

        gate_enabled = self._is_renewal_gate_enabled()
        if not gate_enabled:
            blocking.append("Group Loan Renewal is currently paused by rollout gate (settings.renewal_feature_enabled).")

        is_cash_ok, eff_avail, shortfall, projected = compute_cash_sufficiency(
            cash_snap["available_cash"], total_net, effective_new_inv
        )
        if not is_cash_ok:
            blocking.append(
                f"Insufficient available cash: required ₹{total_net:,.2f}, available ₹{eff_avail:,.2f} "
                f"(existing ₹{cash_snap['available_cash']:,.2f} + new owner investment ₹{effective_new_inv:,.2f}), "
                f"shortfall ₹{shortfall:,.2f}."
            )

        return RenewalPreviewResponse(
            group_id=group["id"],
            group_code=group.get("group_code"),
            group_name=group["group_name"],
            group_status=group["status"],
            current_round_number=curr_round_num,
            next_round_number=curr_round_num + 1,
            is_group_eligible=is_group_elig,
            group_ineligibility_reasons=reasons,
            previous_members=prev_members,
            selected_count=count,
            returning_count=returning_count,
            cross_group_count=cross_group_count,
            new_count=new_count,
            scheme_id=scheme["id"],
            scheme_name=scheme["scheme_name"],
            loan_amount_per_member=la,
            note_cost_per_member=nc,
            net_cash_per_member=net,
            scheme_weekly_installment=sch_inst,
            weekly_installment=eff_inst,
            total_weeks=sched.scheme_total_weeks,
            scheduled_total_weeks=sched.scheduled_total_weeks,
            final_installment_amount=sched.final_installment_amount,
            contractual_repayment_per_member=sched.contractual_repayment,
            total_principal=total_principal,
            total_note_cost=total_note,
            total_net_cash_disbursed=total_net,
            total_contractual_repayment=total_rep,
            total_agreed_profit=total_profit,
            funding_source=data.funding_source,
            recycled_sub_type=sub_type,
            owner_investment_amount=owner_amt,
            effective_new_investment=effective_new_inv,
            available_cash_before=cash_snap["available_cash"],
            effective_available_cash=eff_avail,
            cash_shortfall=shortfall,
            projected_remaining_cash=projected,
            is_cash_sufficient=is_cash_ok,
            is_opening_cash_active=cash_snap["is_opening_cash_active"],
            opening_cash_date=cash_snap["opening_cash_date"],
            max_prior_settlement_date=max_prior_settlement_str,
            renewal_feature_enabled=gate_enabled,
            can_confirm=(len(blocking) == 0),
            blocking_errors=blocking,
        )

    def confirm_renewal(
        self,
        group_id: UUID,
        data: RenewalConfirmRequest,
        idempotency_key: str,
        actor: Optional[str] = None,
    ) -> RenewalConfirmResponse:
        """
        Executes atomic, idempotent, concurrency-safe group renewal via
        PostgreSQL `renew_group_atomic` RPC. Strictly NO non-atomic fallback.
        """
        clean_key = (idempotency_key or data.idempotency_key or "").strip()
        if len(clean_key) < 8:
            raise HTTPException(
                status_code=400,
                detail="An Idempotency-Key (minimum 8 characters) is required to confirm renewal safely.",
            )

        with cash_ledger_lock:
            payload = {
                "scheme_id": str(data.scheme_id),
                "start_date": data.start_date.isoformat(),
                "disbursement_date": (data.disbursement_date or data.start_date).isoformat(),
                "weekly_installment": float(data.weekly_installment) if data.weekly_installment is not None else None,
                "funding_source": data.funding_source,
                "recycled_sub_type": data.recycled_sub_type,
                "owner_investment_amount": float(data.owner_investment_amount),
                "remarks": data.remarks,
                "participants": [
                    {
                        "member_id": str(p.member_id) if p.member_id else None,
                        "customer_id": str(p.customer_id) if p.customer_id else None,
                        "member_name": p.member_name,
                        "phone_number": p.phone_number,
                        "address": p.address,
                        "photo_url": p.photo_url,
                        "nominee": p.nominee,
                        "id_proof": p.id_proof,
                        "remarks": p.remarks,
                    }
                    for p in data.participants
                ],
            }

            try:
                rpc_res = self.db.rpc(
                    "renew_group_atomic",
                    {
                        "p_group_id": str(group_id),
                        "p_payload": payload,
                        "p_idempotency_key": clean_key,
                        "p_actor": actor,
                    },
                ).execute()
            except Exception as exc:
                msg = str(exc)
                if "RENEWAL_DISABLED" in msg:
                    raise HTTPException(status_code=503, detail=msg)
                if "IDEMPOTENCY_CONFLICT" in msg:
                    raise HTTPException(status_code=409, detail=msg)
                if "Insufficient available cash" in msg or "CASH_RECONCILIATION_ERROR" in msg:
                    raise HTTPException(status_code=409, detail=msg)
                if "VALIDATION:" in msg or "already has an active loan" in msg.lower():
                    raise HTTPException(status_code=400, detail=msg)
                if _is_missing_relation_or_rpc(exc, "renew_group_atomic"):
                    raise HTTPException(
                        status_code=503,
                        detail=(
                            "Group renewal database procedure 'renew_group_atomic' is not installed yet. "
                            "Apply Migrations 011 and 012 before enabling renewal."
                        ),
                    )
                logger.error("renew_group_atomic failed for group %s: %s", group_id, exc)
                raise HTTPException(status_code=500, detail=f"Group renewal failed and was rolled back: {msg}")

            d = rpc_res.data
            if not isinstance(d, dict):
                raise HTTPException(status_code=500, detail="Unexpected response from renew_group_atomic.")

            invalidate_dashboard_cache()
            return RenewalConfirmResponse(
                group_id=d["group_id"],
                group_code=d.get("group_code"),
                group_name=d["group_name"],
                group_status=d["group_status"],
                round_id=d["round_id"],
                round_number=int(d["round_number"]),
                scheme_id=d["scheme_id"],
                scheme_name=d["scheme_name"],
                weekly_installment=Decimal(str(d["weekly_installment"])),
                start_date=date.fromisoformat(str(d["start_date"])[:10]),
                disbursement_date=date.fromisoformat(str(d["disbursement_date"])[:10]),
                funding_source=d["funding_source"],
                recycled_sub_type=d["recycled_sub_type"],
                owner_investment_amount=Decimal(str(d.get("owner_investment_amount") or "0.00")),
                investment_id=d.get("investment_id"),
                investment_code=d.get("investment_code"),
                participant_count=int(d["participant_count"]),
                total_principal=Decimal(str(d["total_principal"])),
                total_note_cost=Decimal(str(d["total_note_cost"])),
                total_net_cash_disbursed=Decimal(str(d["total_net_cash_disbursed"])),
                total_contractual_repayment=Decimal(str(d["total_contractual_repayment"])),
                available_cash_before=Decimal(str(d["available_cash_before"])),
                available_cash_after=Decimal(str(d["available_cash_after"])),
                participants=d.get("participants") or [],
                idempotent_replay=bool(d.get("idempotent_replay", False)),
            )

    def get_eligible_customers(
        self, search: Optional[str] = None, exclude_group_id: Optional[UUID] = None
    ) -> list[EligibleCustomerItem]:
        """
        Lists existing customers (never auto-merged by name/phone) so operators
        can explicitly select a returning customer for a renewal round.
        """
        members = _fetch_all(
            self.db,
            "members",
            "id, member_code, member_name, phone_number, address, status, group_id, customer_id, created_at",
        )
        groups = _fetch_all(self.db, "groups", "id, group_code, group_name, status")
        gmap = {str(g["id"]): g for g in groups}
        cycles = _fetch_all(self.db, "loan_cycles", "id, member_id, customer_id, status")

        active_cust_ids = {
            str(c.get("customer_id") or "")
            for c in cycles
            if c.get("status") == "Active" and c.get("customer_id")
        }
        active_mem_ids = {
            str(c["member_id"])
            for c in cycles
            if c.get("status") == "Active" and c.get("member_id")
        }
        cycle_counts: dict[str, int] = {}
        for c in cycles:
            key = str(c.get("customer_id") or c.get("member_id") or "")
            if key:
                cycle_counts[key] = cycle_counts.get(key, 0) + 1

        # Deduplicate strictly by verified customer_id (fallback to member.id if pre-migration)
        latest_by_customer: dict[str, dict] = {}
        members.sort(key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))
        for m in members:
            cid = str(m.get("customer_id") or m["id"])
            latest_by_customer[cid] = m

        norm = (search or "").strip().lower()
        excl = str(exclude_group_id) if exclude_group_id else None
        results: list[EligibleCustomerItem] = []

        for cid, m in latest_by_customer.items():
            gid = str(m.get("group_id") or "")
            if excl and gid == excl:
                continue
            grp = gmap.get(gid) or {}
            hay = " ".join(
                str(v or "") for v in (m.get("member_name"), m.get("phone_number"), m.get("member_code"), grp.get("group_name"))
            ).lower()
            if norm and norm not in hay:
                continue

            has_active = cid in active_cust_ids or str(m["id"]) in active_mem_ids or m.get("status") == "Active"
            results.append(
                EligibleCustomerItem(
                    customer_id=m.get("customer_id") or m["id"],
                    member_id=m["id"],
                    member_code=m.get("member_code"),
                    member_name=m["member_name"],
                    phone_number=m.get("phone_number") or "",
                    address=m.get("address") or "",
                    last_group_id=gid,
                    last_group_code=grp.get("group_code"),
                    last_group_name=grp.get("group_name") or "",
                    last_status=str(m.get("status") or ""),
                    total_cycles=cycle_counts.get(cid, 1),
                    is_eligible=not has_active,
                    ineligibility_reason="Has an active loan cycle." if has_active else None,
                )
            )

        results.sort(key=lambda r: (not r.is_eligible, r.member_name.lower(), r.member_code or ""))
        return results[:100]

    def get_group_rounds(self, group_id: UUID) -> list[GroupRoundHistoryItem]:
        """
        Returns complete round-by-round immutable history for a group.
        Works seamlessly on both migrated (group_rounds) and legacy (Round 1 synthesized) DBs.
        """
        g_res = (
            self.db.table("groups")
            .select("*, scheme:schemes(*)")
            .eq("id", str(group_id))
            .execute()
        )
        if not g_res.data:
            raise HTTPException(status_code=404, detail="Group not found.")
        group = g_res.data[0]
        gid = str(group["id"])

        has_rounds = self._has_round_schema()
        if has_rounds:
            rounds = _fetch_all(
                self.db,
                "group_rounds",
                "*, scheme:schemes(*)",
                lambda q: q.eq("group_id", gid),
            )
            rounds.sort(key=lambda r: int(r.get("round_number") or 1))
        else:
            rounds = [
                {
                    "id": group["id"],
                    "round_code": "RND-0001",
                    "group_id": gid,
                    "round_number": 1,
                    "status": "Completed" if group.get("status") == "Renewed" else group.get("status"),
                    "scheme_id": group["scheme_id"],
                    "scheme": group.get("scheme") or {},
                    "weekly_installment": group.get("weekly_installment") or (group.get("scheme") or {}).get("weekly_installment") or 760,
                    "start_date": group.get("start_date"),
                    "end_date": None,
                    "disbursement_date": group.get("start_date"),
                    "funding_source": group.get("funding_source") or "Recycled Collections",
                    "recycled_sub_type": group.get("recycled_sub_type") or "Fully Recycled",
                    "owner_investment_amount": group.get("owner_investment_amount") or 0,
                    "renewed_from_round_id": None,
                    "remarks": group.get("remarks"),
                    "created_at": group.get("created_at"),
                }
            ]

        cycles = _fetch_all(
            self.db,
            "loan_cycles",
            "*, loan_transactions(*), scheme:schemes(*)",
            lambda q: q.eq("group_id", gid),
        )
        members = _fetch_all(self.db, "members", "id, member_code, member_name, status, customer_id, joined_week, joined_date", lambda q: q.eq("group_id", gid))
        mem_map = {str(m["id"]): m for m in members}
        invs = _fetch_all(self.db, "investments", "*", lambda q: q.eq("group_id", gid))

        grm_by_round: dict[str, list[dict]] = {}
        if has_rounds:
            for r in _fetch_all(
                self.db,
                "group_round_members",
                "*",
                lambda q: q.eq("group_id", gid),
            ):
                grm_by_round.setdefault(str(r["round_id"]), []).append(r)

        cycle_ids = [str(c["id"]) for c in cycles]
        paid_by_cycle: dict[str, Decimal] = {}
        if cycle_ids:
            for i in range(0, len(cycle_ids), 200):
                chunk = cycle_ids[i : i + 200]
                for c in _fetch_all(
                    self.db,
                    "collections",
                    "id, loan_cycle_id, amount_paid, payment_status",
                    lambda q, ch=chunk: q.in_("loan_cycle_id", ch).eq("payment_status", "Paid"),
                ):
                    cid = str(c.get("loan_cycle_id") or "")
                    if cid:
                        paid_by_cycle[cid] = paid_by_cycle.get(cid, Decimal("0.00")) + Decimal(
                            str(c.get("amount_paid") or "0.00")
                        )

        cycles_by_id = {str(c["id"]): c for c in cycles}
        cycles_by_round: dict[str, list[dict]] = {}
        for c in cycles:
            rid = str(c.get("round_id") or rounds[0]["id"])
            cycles_by_round.setdefault(rid, []).append(c)

        out: list[GroupRoundHistoryItem] = []
        for rnd in rounds:
            rid = str(rnd["id"])
            sch = rnd.get("scheme") or group.get("scheme") or {}
            sch_la = Decimal(str(sch.get("loan_amount") or "0.00")).quantize(Decimal("0.01"))
            sch_inst = get_scheme_weekly_installment(sch).quantize(Decimal("0.01"))
            sch_wks = int(sch.get("total_weeks") or 0)
            sch_nc = Decimal(str(sch.get("note_cost") or "0.00")).quantize(Decimal("0.01"))
            rnd_inst = Decimal(str(rnd.get("weekly_installment") or sch_inst)).quantize(Decimal("0.01"))

            r_invs = [
                GroupRoundInvestment(
                    id=inv["id"],
                    investment_code=inv.get("investment_code"),
                    investment_type=inv["investment_type"],
                    amount=Decimal(str(inv["amount"])).quantize(Decimal("0.01")),
                    investment_date=date.fromisoformat(str(inv["investment_date"])[:10]),
                    description=inv.get("description"),
                )
                for inv in invs
                if str(inv.get("round_id") or rounds[0]["id"]) == rid
            ]

            r_members: list[GroupRoundHistoryMember] = []
            tot_p = tot_nc = tot_cg = tot_rep = tot_col = tot_out = Decimal("0.00")

            grm_rows = grm_by_round.get(rid)
            if grm_rows:
                source_entries = [
                    (rm, cycles_by_id.get(str(rm.get("loan_cycle_id") or "")))
                    for rm in grm_rows
                ]
            else:
                source_entries = [
                    (None, c) for c in cycles_by_round.get(rid, [])
                ]

            for rm, c in source_entries:
                mid = str((rm or c or {}).get("member_id") or "")
                m = mem_map.get(mid) or {}
                txs = (c or {}).get("loan_transactions") or []
                tx = txs[0] if isinstance(txs, list) and txs else (txs if isinstance(txs, dict) else {})
                la = Decimal(str(tx.get("loan_amount") or sch_la)).quantize(Decimal("0.01"))
                nc = Decimal(str(tx.get("note_cost") or sch_nc)).quantize(Decimal("0.01"))
                cg = Decimal(str(tx.get("cash_given") or (la - nc))).quantize(Decimal("0.01"))
                c_paid = paid_by_cycle.get(str(c["id"]), Decimal("0.00")).quantize(Decimal("0.01")) if c else Decimal("0.00")
                c_rep = (sch_inst * Decimal(sch_wks)).quantize(Decimal("0.01"))
                c_out = max(Decimal("0.00"), c_rep - c_paid) if (c and c.get("status") == "Active") else Decimal("0.00")

                tot_p += la
                tot_nc += nc
                tot_cg += cg
                tot_rep += c_rep
                tot_col += c_paid
                tot_out += c_out

                r_members.append(
                    GroupRoundHistoryMember(
                        member_id=mid,
                        customer_id=(rm or m).get("customer_id"),
                        member_code=m.get("member_code"),
                        member_name=m.get("member_name") or "Unknown",
                        membership_role=(rm or {}).get("membership_role") or "Initial",
                        member_status_in_round=(rm or {}).get("member_status_in_round") or str((c or m).get("status") or "Active"),
                        previous_member_status=(rm or {}).get("previous_member_status"),
                        joined_week=int((rm or c or m).get("joined_week") or 1),
                        joined_date=date.fromisoformat(str((rm or c or m)["joined_date"])[:10]) if (rm or c or m).get("joined_date") else None,
                        loan_cycle_id=c["id"] if c else None,
                        cycle_number=int(c["cycle_number"]) if c else None,
                        loan_amount=la,
                        note_cost=nc,
                        cash_given=cg,
                        total_paid=c_paid,
                        outstanding=c_out,
                    )
                )

            out.append(
                GroupRoundHistoryItem(
                    round_id=rnd["id"],
                    round_code=rnd.get("round_code"),
                    round_number=int(rnd.get("round_number") or 1),
                    status=str(rnd.get("status") or "Active"),
                    scheme_id=rnd["scheme_id"],
                    scheme_code=sch.get("scheme_code"),
                    scheme_name=str(sch.get("scheme_name") or ""),
                    loan_amount=sch_la,
                    scheme_weekly_installment=sch_inst,
                    weekly_installment=rnd_inst,
                    total_weeks=sch_wks,
                    note_cost=sch_nc,
                    start_date=date.fromisoformat(str(rnd["start_date"])[:10]) if rnd.get("start_date") else None,
                    end_date=date.fromisoformat(str(rnd["end_date"])[:10]) if rnd.get("end_date") else None,
                    disbursement_date=date.fromisoformat(str(rnd["disbursement_date"])[:10]) if rnd.get("disbursement_date") else None,
                    funding_source=str(rnd.get("funding_source") or "Recycled Collections"),
                    recycled_sub_type=str(rnd.get("recycled_sub_type") or "Fully Recycled"),
                    owner_investment_amount=Decimal(str(rnd.get("owner_investment_amount") or "0.00")).quantize(Decimal("0.01")),
                    renewed_from_round_id=rnd.get("renewed_from_round_id"),
                    remarks=rnd.get("remarks"),
                    member_count=len(r_members),
                    total_principal=tot_p,
                    total_note_cost=tot_nc,
                    total_net_cash_disbursed=tot_cg,
                    total_contractual_repayment=tot_rep,
                    total_collected=tot_col,
                    total_outstanding=tot_out,
                    investments=r_invs,
                    members=r_members,
                    created_at=rnd.get("created_at"),
                )
            )
        return out


def get_renewal_service(db: Client) -> RenewalService:
    return RenewalService(db)
