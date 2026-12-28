import concurrent.futures
from datetime import date, timedelta
from decimal import Decimal
import logging
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import BUSINESS_START_DATE, get_business_week
from app.core.finance_calc import (
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    load_overrides,
)
from app.schemas.member import (
    MemberCreate,
    MemberStatus,
    MemberStatusUpdate,
    MemberUpdate,
)
from app.services.dashboard_service import invalidate_dashboard_cache
from app.services.group_service import sync_group_completion_status

logger = logging.getLogger(__name__)

# Valid member status transitions
VALID_MEMBER_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "Active": {"Completed", "Closed"},
    "Completed": {"Closed"},
    "Closed": set(),  # Terminal state: historical data preserved
}


class MemberService:
    """
    Service layer for Member Management.
    Enforces business rules, loan disbursement, late joining calculations,
    and single-active-group constraints.
    """

    def __init__(self, db: Client):
        self.db = db

    def _parse_date(self, raw_date: object) -> Optional[date]:
        """Normalizes a date object or ISO string into a date."""
        if raw_date is None:
            return None
        if isinstance(raw_date, date):
            return raw_date
        return date.fromisoformat(str(raw_date)[:10])

    def _resolve_joined_week(self, group: dict, joined_date: Optional[date]) -> int:
        """
        Resolves the group-relative joined_week for a member given a group dict
        and effective joined_date. Draft groups always start at Week 1.
        """
        group_start = self._parse_date(group.get("start_date"))
        if group.get("status") == "Active" and group_start and joined_date:
            scheme = group.get("scheme") or {}
            total_weeks = int(scheme.get("total_weeks", 10))
            return self.calculate_joined_week(group_start, joined_date, total_weeks)
        return 1

    def calculate_joined_week(
        self,
        group_start_date: Optional[date],
        joined_date: date,
        total_weeks: int,
    ) -> int:
        """
        Calculates the group-relative week number (1..total_weeks) when a member
        joins an Active group using Sunday-to-Saturday business-week boundaries.
        Week 1 = business week containing group_start_date.
        """
        if not group_start_date or joined_date <= group_start_date:
            return 1

        if group_start_date >= BUSINESS_START_DATE:
            start_b_week = get_business_week(group_start_date)
            joined_b_week = get_business_week(joined_date)
            week_num = (joined_b_week - start_b_week) + 1
        else:
            start_sunday = group_start_date - timedelta(
                days=(group_start_date.weekday() + 1) % 7
            )
            joined_sunday = joined_date - timedelta(
                days=(joined_date.weekday() + 1) % 7
            )
            week_num = ((joined_sunday - start_sunday).days // 7) + 1

        return max(1, min(week_num, total_weeks))

    def calculate_immediate_collection(
        self,
        joined_week: int,
        weekly_installment: Decimal,
    ) -> Decimal:
        """
        Calculates the immediate amount DUE from a late-joining member.
        Per Formula 6: Immediate Collection = Current Week Number x Weekly Installment.

        ACCOUNTING NOTE (per 04_ACCOUNTING_RULES.md cash-based model):
        This returns the amount the collector must physically collect on the joining
        date.  The system does NOT auto-create Paid collection records for this amount.
        The collector must record each week payment through record_collection() once
        cash is actually received.  Auto-inserting Paid rows without physical receipt
        would invent cash-in data and violate the cash-based accounting model.
        """
        return Decimal(joined_week) * weekly_installment

    def _fetch_all_paginated(
        self,
        table_name: str,
        select: str,
        apply_filters=None,
        page_size: int = 1000,
    ) -> list[dict]:
        """Deterministic paginated query ordered by unique `id`."""
        rows: list[dict] = []
        offset = 0
        while True:
            query = self.db.table(table_name).select(select)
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

    def get_members(
        self,
        group_id: Optional[UUID] = None,
        status: Optional[MemberStatus] = None,
        search: Optional[str] = None,
    ) -> list[dict]:
        """
        Get all members matching optional filters (group_id, status, search).
        Paginates deterministically by unique `id` and scopes repayment progress
        strictly to each member's current/latest `loan_cycle_id` (renewal-safe!).
        """
        # Fast parallel fetch when unfiltered (cuts 3.6s -> ~1.1s);
        # keeps chunked filtered queries when group_id/status/search narrow the set.
        unfiltered = not group_id and not status and not search

        def _apply_member_filters(q):
            if group_id:
                q = q.eq("group_id", str(group_id))
            if status:
                q = q.eq("status", status.value)
            if search:
                q = q.ilike("member_name", f"%{search.strip()}%")
            return q

        if unfiltered:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                f_mems = executor.submit(
                    self._fetch_all_paginated,
                    "members",
                    "*, group:groups(*, scheme:schemes(*))",
                    None,
                )
                f_cycs = executor.submit(
                    self._fetch_all_paginated,
                    "loan_cycles",
                    "id, member_id, group_id, scheme_id, cycle_number, status, start_date, end_date, cycle_code, scheme:schemes(loan_amount, weekly_installment, total_weeks, note_cost, scheme_name)",
                    None,
                )
                f_cols = executor.submit(
                    self._fetch_all_paginated,
                    "collections",
                    "id, loan_cycle_id, member_id, amount_paid, week_number, payment_status",
                    lambda q: q.eq("payment_status", "Paid"),
                )
                f_ov = executor.submit(load_overrides, self.db)

                members = f_mems.result()
                cycle_rows = f_cycs.result()
                paid_rows = f_cols.result()
                overrides = f_ov.result()
        else:
            members = self._fetch_all_paginated(
                "members",
                "*, group:groups(*, scheme:schemes(*))",
                apply_filters=_apply_member_filters,
            )
            overrides = load_overrides(self.db)
            cycle_rows = []
            paid_rows = []

        if not members:
            return members
        members.sort(key=lambda m: (str(m.get("created_at") or ""), str(m.get("id") or "")))

        for m in members:
            self._enrich_member_calculations(m, overrides=overrides)

        member_ids = [str(m["id"]) for m in members]
        member_id_set = set(member_ids)

        if not unfiltered:
            try:
                for idx in range(0, len(member_ids), 200):
                    chunk = member_ids[idx : idx + 200]
                    cycle_rows.extend(
                        self._fetch_all_paginated(
                            "loan_cycles",
                            "id, member_id, group_id, scheme_id, cycle_number, status, start_date, end_date, cycle_code, scheme:schemes(loan_amount, weekly_installment, total_weeks, note_cost, scheme_name)",
                            apply_filters=lambda q, c=chunk: q.in_("member_id", c),
                        )
                    )
            except Exception as e:
                logger.error("Failed to query loan_cycles for member progress: %s", e)
                raise HTTPException(status_code=500, detail=f"Database error loading member loan cycles: {e}")

            try:
                for idx in range(0, len(member_ids), 200):
                    chunk = member_ids[idx : idx + 200]
                    paid_rows.extend(
                        self._fetch_all_paginated(
                            "collections",
                            "id, loan_cycle_id, member_id, amount_paid, week_number, payment_status",
                            apply_filters=lambda q, c=chunk: q.in_("member_id", c).eq("payment_status", "Paid"),
                        )
                    )
            except Exception as e:
                logger.error("Failed to query collections for member progress: %s", e)
                raise HTTPException(status_code=500, detail=f"Database error loading member progress: {e}")

        # Resolve latest/active loan cycle per member (prevents Cycle 1 receipts
        # from bleeding into a renewed Cycle 2!).
        latest_cycle_by_member: dict[str, dict] = {}
        for cyc in cycle_rows:
            mid = str(cyc.get("member_id") or "")
            if not mid or mid not in member_id_set:
                continue
            prev = latest_cycle_by_member.get(mid)
            if prev is None:
                latest_cycle_by_member[mid] = cyc
            else:
                prev_active = prev.get("status") == "Active"
                curr_active = cyc.get("status") == "Active"
                if (curr_active and not prev_active) or (
                    curr_active == prev_active
                    and int(cyc.get("cycle_number") or 0) >= int(prev.get("cycle_number") or 0)
                ):
                    latest_cycle_by_member[mid] = cyc

        # Aggregate strictly by loan_cycle_id when present; fall back to member_id only if
        # legacy unit tests/rows lack loan_cycle_id.
        progress_by_cycle: dict[str, dict] = {}
        progress_by_member_no_cycle: dict[str, dict] = {}
        for row in paid_rows:
            if row.get("payment_status") is not None and row.get("payment_status") != "Paid":
                continue
            amt = Decimal(str(row.get("amount_paid") or "0.00"))
            cid = str(row.get("loan_cycle_id") or "")
            mid = str(row.get("member_id") or "")
            if cid:
                bucket = progress_by_cycle.setdefault(
                    cid, {"weeks_paid": 0, "total_paid_amount": Decimal("0.00"), "week_numbers": []}
                )
            elif mid:
                bucket = progress_by_member_no_cycle.setdefault(
                    mid, {"weeks_paid": 0, "total_paid_amount": Decimal("0.00"), "week_numbers": []}
                )
            else:
                continue
            bucket["weeks_paid"] += 1
            bucket["total_paid_amount"] += amt
            if row.get("week_number") is not None:
                bucket["week_numbers"].append(int(row["week_number"]))

        for m in members:
            mid = str(m["id"])
            curr_cycle = latest_cycle_by_member.get(mid)
            if curr_cycle:
                cid = str(curr_cycle["id"])
                p = progress_by_cycle.get(cid, {})
                if not p and mid in progress_by_member_no_cycle:
                    p = progress_by_member_no_cycle[mid]
                if "current_cycle" not in m:
                    m["current_cycle"] = curr_cycle
            else:
                p = progress_by_member_no_cycle.get(mid, {})

            raw_weeks = p.get("weeks_paid", 0)
            total_paid = p.get("total_paid_amount", Decimal("0.00"))
            week_nums = p.get("week_numbers", [])
            m["total_paid_amount"] = float(total_paid)
            group = m.get("group") or {}
            scheme = (curr_cycle.get("scheme") if curr_cycle and isinstance(curr_cycle.get("scheme"), dict) else None) or group.get("scheme") or {}
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=total_paid,
                paid_installment_count=raw_weeks,
                existing_week_numbers=week_nums,
                db=self.db,
                overrides=overrides,
            )
            m["total_weeks"] = sched.scheme_total_weeks
            m["scheme_weekly_installment"] = sched.scheme_weekly_installment
            m["contractual_repayment"] = sched.contractual_repayment
            m["scheduled_total_weeks"] = sched.scheduled_total_weeks
            m["weeks_paid"] = sched.paid_installment_count
            m["next_week_number"] = sched.next_week_number
            m["overpaid_amount"] = float(sched.overpaid_amount)
            m["final_installment_amount"] = sched.final_installment_amount
            m["completion_percentage"] = sched.completion_percentage

            if m.get("status") == "Active":
                m["remaining_installments"] = sched.remaining_installments
                m["next_installment_amount"] = sched.next_installment_amount
                m["is_final_installment"] = sched.is_final_installment
                m["outstanding_amount"] = float(sched.remaining_amount)
            else:
                m["remaining_installments"] = 0
                m["next_installment_amount"] = Decimal("0.00")
                m["is_final_installment"] = False
                m["outstanding_amount"] = 0.0

            # Strip large embedded group/scheme dict (already flattened into group_name/location/scheme_name)
            m.pop("group", None)

        return members

    def get_member_by_id(self, member_id: UUID) -> dict:
        """
        Get single member details with active loan cycle and disbursement info.
        """
        response = (
            self.db.table("members")
            .select("*, group:groups(*, scheme:schemes(*))")
            .eq("id", str(member_id))
            .execute()
        )
        if not response.data:
            raise HTTPException(status_code=404, detail="Member not found")

        member = response.data[0]

        # Fetch active loan cycle with loan transaction if available
        cycle_res = (
            self.db.table("loan_cycles")
            .select("*, loan_transactions(*)")
            .eq("member_id", str(member_id))
            .order("cycle_number", desc=True)
            .limit(1)
            .execute()
        )
        if cycle_res.data:
            cycle = cycle_res.data[0]
            txs = cycle.pop("loan_transactions", [])
            cycle["loan_transaction"] = txs[0] if txs else None
            member["current_cycle"] = cycle

        # Fetch paid collections scoped strictly to current loan_cycle_id (renewal-safe!)
        current_cycle = member.get("current_cycle")
        if current_cycle and current_cycle.get("id"):
            paid_rows = self._fetch_all_paginated(
                "collections",
                "id, loan_cycle_id, amount_paid, week_number, payment_status",
                apply_filters=lambda q, cid=str(current_cycle["id"]): q.eq("loan_cycle_id", cid).eq("payment_status", "Paid"),
            )
        else:
            paid_rows = self._fetch_all_paginated(
                "collections",
                "id, loan_cycle_id, amount_paid, week_number, payment_status",
                apply_filters=lambda q: q.eq("member_id", str(member_id)).eq("payment_status", "Paid"),
            )
        paid_rows = [r for r in paid_rows if r.get("payment_status") in (None, "Paid")]
        raw_weeks = len(paid_rows)
        total_paid = sum(
            (Decimal(str(r.get("amount_paid") or "0.00")) for r in paid_rows),
            Decimal("0.00"),
        )
        week_nums = [int(r["week_number"]) for r in paid_rows if r.get("week_number") is not None]

        member["total_paid_amount"] = float(total_paid)

        overrides = load_overrides(self.db)
        group = member.get("group") or {}
        scheme = group.get("scheme") or {}
        sched = calculate_repayment_schedule(
            scheme=scheme,
            group=group,
            total_paid_amount=total_paid,
            paid_installment_count=raw_weeks,
            existing_week_numbers=week_nums,
            db=self.db,
            overrides=overrides,
        )
        member["total_weeks"] = sched.scheme_total_weeks
        member["scheme_weekly_installment"] = sched.scheme_weekly_installment
        member["contractual_repayment"] = sched.contractual_repayment
        member["scheduled_total_weeks"] = sched.scheduled_total_weeks
        member["weeks_paid"] = sched.paid_installment_count
        member["next_week_number"] = sched.next_week_number
        member["overpaid_amount"] = float(sched.overpaid_amount)
        member["final_installment_amount"] = sched.final_installment_amount
        member["completion_percentage"] = sched.completion_percentage

        if member.get("status") == "Active":
            member["remaining_installments"] = sched.remaining_installments
            member["next_installment_amount"] = sched.next_installment_amount
            member["is_final_installment"] = sched.is_final_installment
            member["outstanding_amount"] = float(sched.remaining_amount)
        else:
            member["remaining_installments"] = 0
            member["next_installment_amount"] = Decimal("0.00")
            member["is_final_installment"] = False
            member["outstanding_amount"] = 0.0

        self._enrich_member_calculations(member, overrides=overrides)
        return member

    def create_member(self, data: MemberCreate) -> dict:
        """
        Create a new member and add to target group.

        Lifecycle behaviour (per BR-025, BR-026, BR-009):
        - Draft group: member is added in preparation; NO loan cycle or loan
          transaction is created.  Loan disbursement happens when the group is
          activated (group_service.update_group_status Draft -> Active).
        - Active group: member receives the loan immediately (BR-009).  Loan
          Cycle + Loan Transaction (Cash Out) are created at once.
        - Closed / Completed groups: addition is rejected.

        Late-joining (BR-022, BR-023, Formula 6):
        - immediate_collection is computed and returned as an INFORMATIONAL field
          only.  It represents the amount DUE from the member on the joining date.
        - NO Paid collection records are auto-created.  The collector must manually
          record each week payment through record_collection() once cash is
          physically received.  Auto-inserting Paid rows without physical receipt
          would invent cash-in data and violate the cash-based accounting model
          (04_ACCOUNTING_RULES.md: "Recorded When: Collector receives payment").
        """
        # 1. Fetch Target Group and Scheme
        group_response = (
            self.db.table("groups")
            .select("*, scheme:schemes(*)")
            .eq("id", str(data.group_id))
            .execute()
        )
        if not group_response.data:
            raise HTTPException(status_code=404, detail="Group not found")

        group = group_response.data[0]
        group_status = group["status"]

        # Only Draft and Active groups accept new members.
        # Closed and Completed groups are terminal / read-only states.
        if group_status not in ("Draft", "Active"):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Members can only be added to a Draft or Active group. "
                    f"This group is currently '{group_status}'."
                ),
            )

        scheme = group.get("scheme")
        if not scheme:
            raise HTTPException(
                status_code=400,
                detail="Group does not have a valid scheme assigned.",
            )

        phone_cleaned = data.phone_number.strip()

        # 3. Calculate joined_date and joined_week
        joined_date = data.joined_date or date.today()

        # joined_week is only meaningful for Active groups (loan already running).
        # For Draft groups every member starts at Week 1 because the group has not
        # started yet and there are no missed weeks.
        joined_week = self._resolve_joined_week(group, joined_date)

        # 4. Insert Member Record
        member_insert = {
            "group_id": str(data.group_id),
            "member_name": data.member_name.strip(),
            "phone_number": phone_cleaned,
            "address": data.address.strip(),
            "photo_url": data.photo_url,
            "nominee": data.nominee,
            "id_proof": data.id_proof,
            "joined_week": joined_week,
            "joined_date": joined_date.isoformat(),
            "status": MemberStatus.ACTIVE.value,
            "remarks": data.remarks,
        }

        member_res = self.db.table("members").insert(member_insert).execute()
        if not member_res.data:
            raise HTTPException(status_code=500, detail="Failed to create member")

        new_member = member_res.data[0]
        new_member["group"] = group

        # 5. Active Group only: Create Loan Cycle and Loan Transaction (Cash Out).
        # Draft group members receive no financial records at creation time.
        # Their loans are disbursed when the group is activated via
        # group_service.update_group_status(Draft -> Active).
        if group_status == "Active":
            loan_amount = Decimal(str(scheme["loan_amount"]))
            note_cost = Decimal(str(scheme.get("note_cost", "0.00")))
            cash_given = loan_amount - note_cost

            # Create Loan Cycle
            cycle_insert = {
                "member_id": new_member["id"],
                "group_id": str(data.group_id),
                "scheme_id": scheme["id"],
                "cycle_number": 1,
                "start_date": joined_date.isoformat(),
                "status": "Active",
            }
            cycle_res = (
                self.db.table("loan_cycles").insert(cycle_insert).execute()
            )
            if not cycle_res.data:
                raise HTTPException(
                    status_code=500, detail="Failed to create loan cycle for new member."
                )
            cycle = cycle_res.data[0]

            # Create Loan Transaction (Immutable Disbursement Record)
            tx_insert = {
                "loan_cycle_id": cycle["id"],
                "member_id": new_member["id"],
                "loan_amount": float(loan_amount),
                "note_cost": float(note_cost),
                "cash_given": float(cash_given),
                "disbursement_date": joined_date.isoformat(),
                "remarks": f"Initial loan disbursement for {data.member_name.strip()}",
            }
            tx_res = (
                self.db.table("loan_transactions")
                .insert(tx_insert)
                .execute()
            )
            if not tx_res.data:
                raise HTTPException(
                    status_code=500, detail="Failed to record loan disbursement transaction."
                )
            cycle["loan_transaction"] = tx_res.data[0]
            new_member["current_cycle"] = cycle

        self._enrich_member_calculations(new_member)
        invalidate_dashboard_cache()
        return new_member

    def update_member(self, member_id: UUID, data: MemberUpdate) -> dict:
        """
        Update member profile, group assignment (group_id), or joined_date.
        Recalculates joined_week only when group_id or joined_date changes,
        preserving historical joined_week values on unrelated edits.
        """
        # Fast lookup of current member and group info (skips heavy loan_cycles/collections scans)
        cur_res = (
            self.db.table("members")
            .select(
                "id, phone_number, group_id, status, joined_date, joined_week, "
                "member_name, address, nominee, id_proof, remarks, "
                "group:groups(id, group_name, location, status, start_date, scheme_id, scheme:schemes(*))"
            )
            .eq("id", str(member_id))
            .execute()
        )
        if not cur_res.data:
            raise HTTPException(status_code=404, detail="Member not found")
        current_member = cur_res.data[0]

        update_dict = data.model_dump(exclude_unset=True)
        if update_dict.get("group_id") is None:
            update_dict.pop("group_id", None)

        current_joined_date = self._parse_date(current_member.get("joined_date"))
        joined_date_changed = False
        effective_joined_date = current_joined_date
        if "joined_date" in update_dict:
            if update_dict["joined_date"] is None:
                update_dict.pop("joined_date")
            else:
                new_joined_date = self._parse_date(update_dict["joined_date"])
                joined_date_changed = new_joined_date != current_joined_date
                effective_joined_date = new_joined_date
                update_dict["joined_date"] = new_joined_date.isoformat()

        if not update_dict:
            return current_member

        # Check phone uniqueness if phone is changing
        if (
            "phone_number" in update_dict
            and update_dict["phone_number"] != current_member.get("phone_number")
        ):
            new_phone = update_dict["phone_number"].strip()
            existing = (
                self.db.table("members")
                .select("id, status, group:groups(id, status)")
                .eq("phone_number", new_phone)
                .eq("status", "Active")
                .execute()
            )
            if existing.data:
                for em in existing.data:
                    if str(em["id"]) != str(member_id):
                        g = em.get("group")
                        if g and g.get("status") in ("Draft", "Active", "Renewed"):
                            raise HTTPException(
                                status_code=409,
                                detail=f"A member with phone number '{new_phone}' is already active in another group.",
                            )
            update_dict["phone_number"] = new_phone

        target_group = None
        active_cycles_to_move: list[dict] = []
        is_cross_scheme_transfer = False
        if "group_id" in update_dict:
            new_gid = str(update_dict["group_id"])
            if new_gid != str(current_member.get("group_id")):
                g_res = (
                    self.db.table("groups")
                    .select("id, group_name, location, status, start_date, scheme_id, scheme:schemes(*)")
                    .eq("id", new_gid)
                    .execute()
                )
                if not g_res.data:
                    raise HTTPException(status_code=404, detail="Target group not found.")
                target_group = g_res.data[0]
                if target_group.get("status") in ("Closed", "Completed"):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Cannot move member to a {target_group.get('status')} group.",
                    )

                # Inspect ONLY Active loan cycles so previous Completed/Closed renewal cycles
                # and their historical receipts are NEVER rewritten!
                cyc_res = (
                    self.db.table("loan_cycles")
                    .select("id, group_id, scheme_id, cycle_number, status")
                    .eq("member_id", str(member_id))
                    .eq("status", "Active")
                    .execute()
                )
                active_cycles_to_move = [
                    c for c in (cyc_res.data or [])
                    if isinstance(c, dict) and c.get("status") in (None, "Active")
                ]
                target_scheme_id = str(target_group.get("scheme_id") or "")
                for cyc in active_cycles_to_move:
                    curr_cyc_scheme_id = str(
                        cyc.get("scheme_id")
                        or (current_member.get("group") or {}).get("scheme_id")
                        or ""
                    )
                    if target_scheme_id and curr_cyc_scheme_id and target_scheme_id != curr_cyc_scheme_id:
                        is_cross_scheme_transfer = True
                        break

                if is_cross_scheme_transfer:
                    # Zero Paid collections does NOT mean a loan has not been physically disbursed.
                    # Routine member transfers must NEVER change loan_cycles.scheme_id or reprice
                    # loan_transactions. Any correction to actual disbursement must go through a
                    # separate, explicitly authorized financial correction workflow.
                    raise HTTPException(
                        status_code=400,
                        detail=(
                            "Cannot transfer an active loan to a group with a different scheme. "
                            "Disbursed loans cannot be repriced through member edits — even with zero "
                            "Paid collections. Use a dedicated, authorized disbursement correction "
                            "workflow with physical cash confirmation."
                        ),
                    )
            update_dict["group_id"] = new_gid

        if target_group is not None or joined_date_changed:
            effective_group = target_group or current_member.get("group") or {}
            update_dict["joined_week"] = self._resolve_joined_week(
                effective_group, effective_joined_date
            )

        old_gid = current_member.get("group_id")
        old_joined_week = current_member.get("joined_week")

        response = (
            self.db.table("members")
            .update(update_dict)
            .eq("id", str(member_id))
            .execute()
        )
        if not response.data:
            raise HTTPException(status_code=500, detail="Failed to update member")

        updated_member = response.data[0]

        if target_group:
            active_cids = [str(c["id"]) for c in active_cycles_to_move if c.get("id")]
            cycles_updated = False
            try:
                # Cascade group_id strictly to ACTIVE same-scheme loan cycles
                # (never touch Completed/Closed renewal cycles or loan_transactions!).
                if active_cids:
                    self.db.table("loan_cycles").update({"group_id": target_group["id"]}).in_("id", active_cids).eq("status", "Active").execute()
                    cycles_updated = True
                    # Cascade collections.group_id ONLY for those Active loan cycles
                    self.db.table("collections").update({"group_id": target_group["id"]}).in_("loan_cycle_id", active_cids).execute()
            except Exception as e:
                logger.error(
                    "Member transfer cascade failed for member %s (%s -> %s); rolling back: %s",
                    member_id,
                    old_gid,
                    target_group["id"],
                    e,
                )
                # Compensating rollback so members / loan_cycles / collections do not drift
                try:
                    if cycles_updated and active_cids:
                        self.db.table("loan_cycles").update({"group_id": old_gid}).in_("id", active_cids).eq("status", "Active").execute()
                except Exception as rb_c_err:
                    logger.critical("Failed to roll back loan_cycles for member %s: %s", member_id, rb_c_err)
                try:
                    self.db.table("members").update({
                        "group_id": old_gid,
                        "joined_week": old_joined_week,
                    }).eq("id", str(member_id)).execute()
                except Exception as rb_m_err:
                    logger.critical("Failed to roll back member %s group_id: %s", member_id, rb_m_err)
                raise HTTPException(
                    status_code=500,
                    detail="Member group transfer failed and was rolled back to preserve consistency.",
                )

            # Re-evaluate both source and destination group completion status
            sync_group_completion_status(self.db, old_gid)
            sync_group_completion_status(self.db, target_group["id"])

            updated_member["group"] = target_group
            invalidate_dashboard_cache()
        else:
            updated_member["group"] = current_member.get("group")

        return updated_member

    def update_member_status(
        self,
        member_id: UUID,
        data: MemberStatusUpdate,
    ) -> dict:
        """
        Update member lifecycle status (Active -> Completed -> Closed).
        Preserves all historical loan records (financial immutability).

        On Closed transition:
        - Also closes all Active loan cycles for this member so they are
          excluded from total_outstanding on the Dashboard.
        - Does NOT delete any records; only status fields are updated.
        """
        current_member = self.get_member_by_id(member_id)
        current_status = current_member["status"]
        new_status = data.status.value

        if current_status == new_status:
            return current_member

        allowed_transitions = VALID_MEMBER_STATUS_TRANSITIONS.get(
            current_status, set()
        )
        if new_status not in allowed_transitions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid member status transition from '{current_status}' to '{new_status}'.",
            )

        response = (
            self.db.table("members")
            .update({"status": new_status})
            .eq("id", str(member_id))
            .execute()
        )
        if not response.data:
            raise HTTPException(
                status_code=500, detail="Failed to update member status"
            )

        # Cascade: close any Active loan cycles so they no longer inflate
        # total_outstanding on the Dashboard.
        if new_status == "Closed":
            try:
                self.db.table("loan_cycles").update({"status": "Closed"}).eq(
                    "member_id", str(member_id)
                ).eq("status", "Active").execute()
            except Exception as e:
                # Log but do not abort; the member status was already updated.
                logger.error(
                    "Failed to close loan cycles for member %s: %s", member_id, e
                )

        updated = response.data[0]
        updated["group"] = current_member.get("group")
        updated["current_cycle"] = current_member.get("current_cycle")
        self._enrich_member_calculations(updated)
        sync_group_completion_status(self.db, current_member.get("group_id"))
        invalidate_dashboard_cache()
        return updated

    def _enrich_member_calculations(self, member: dict, overrides: Optional[dict[str, Decimal]] = None) -> None:
        """
        Calculates dynamic fields for member responses:
        - loan_amount, note_cost, cash_given, weekly_installment
        - immediate_collection for late joiners (INFORMATIONAL - amount due, not paid)
        - weeks_paid / total_paid_amount: defaults to 0 here; get_members() populates
          via a single bulk collection query after all members are fetched.
        """
        # Repayment progress — defaults; overridden by get_members() bulk query
        if "weeks_paid" not in member:
            member["weeks_paid"] = 0
        if "total_paid_amount" not in member:
            member["total_paid_amount"] = 0.0
        if "outstanding_amount" not in member:
            member["outstanding_amount"] = 0.0

        group = member.get("group")
        if group:
            member["group_name"] = group.get("group_name")
            member["location"] = group.get("location")

            scheme = group.get("scheme")
            if scheme:
                member["scheme_name"] = scheme.get("scheme_name")
                member["total_weeks"] = int(scheme.get("total_weeks") or 18)
                loan_amt = Decimal(str(scheme.get("loan_amount", "0.00")))
                note_cst = Decimal(str(scheme.get("note_cost", "0.00")))
                weekly_inst = get_effective_weekly_installment(group, scheme, db=self.db, overrides=overrides)

                member["loan_amount"] = loan_amt
                member["note_cost"] = note_cst
                member["cash_given"] = loan_amt - note_cst
                member["weekly_installment"] = weekly_inst

                joined_week = int(member.get("joined_week", 1))
                total_paid_dec = Decimal(str(member.get("total_paid_amount") or "0.00"))
                sched = calculate_repayment_schedule(
                    scheme=scheme,
                    group=group,
                    total_paid_amount=total_paid_dec,
                    paid_installment_count=int(member.get("weeks_paid") or 0),
                    db=self.db,
                    overrides=overrides,
                )
                member["scheme_weekly_installment"] = sched.scheme_weekly_installment
                member["contractual_repayment"] = sched.contractual_repayment
                member["scheduled_total_weeks"] = sched.scheduled_total_weeks
                member["final_installment_amount"] = sched.final_installment_amount
                if "remaining_installments" not in member:
                    member["remaining_installments"] = sched.remaining_installments
                if "next_installment_amount" not in member:
                    member["next_installment_amount"] = sched.next_installment_amount
                if joined_week > 1:
                    raw_backlog = self.calculate_immediate_collection(
                        joined_week, weekly_inst
                    )
                    # Cap late-joiner backlog at contractual unpaid balance
                    member["immediate_collection"] = min(raw_backlog, sched.remaining_amount)
                else:
                    member["immediate_collection"] = sched.next_installment_amount if member.get("status") == "Active" else Decimal("0.00")


def get_member_service(db: Client) -> MemberService:
    """Dependency provider for MemberService."""
    return MemberService(db)
