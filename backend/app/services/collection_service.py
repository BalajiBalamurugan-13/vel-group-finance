import concurrent.futures
import logging
import threading
from datetime import date, datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_business_week, get_week_date_range
from app.core.finance_calc import (
    assign_chronological_week_number,
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    get_scheme_weekly_installment,
    load_overrides,
)
from app.schemas.collection import (
    CollectionCreate,
    CollectionUpdate,
    CollectionResponse,
    GroupWeeklySummary,
    PaymentStatus,
    TodayCollectionSummary,
    WeeklyCollectionSummary,
    RecordWeekRequest,
    RecordWeekResponse,
    RecordWeekPreviewResponse,
    RecordWeekGroupBreakdown,
)
from app.services.dashboard_service import invalidate_dashboard_cache
from app.services.group_service import sync_group_completion_status

logger = logging.getLogger(__name__)

# Re-entrant concurrency mutex: serializes individual, edit, bulk, whole-week,
# and early-closure collection writes on this worker process to prevent race conditions.
# Multi-worker/process guarantees are enforced by the DB trigger in Migration 009.
_bulk_recording_lock = threading.RLock()


def _fetch_all_paginated(
    db: Client,
    table: str,
    select_cols: str,
    filters: Optional[dict] = None,
    order_col: str = "id",
    order_desc: bool = False,
    page_size: int = 1000,
) -> list[dict]:
    """
    Fetches all matching rows from a PostgREST table, bypassing the default
    1,000-row response limit by issuing deterministic range-based pages.

    Args:
        db:          Supabase client.
        table:       Table name.
        select_cols: Columns to select (PostgREST SELECT string).
        filters:     Dict of {method_name: (args...)} or simple eq-style filters.
                     Supported keys: "eq", "in_", "gte", "lte" — each maps to a
                     list of (column, value) tuples so multiple filters of the
                     same type are allowed.
        order_col:   Column used for deterministic ordering (must be indexed).
        order_desc:  Whether to order descending.
        page_size:   Rows per page (must match the PostgREST ``max_rows`` limit
                     or be smaller; defaults to 1 000 which is the Supabase default).

    Returns:
        A flat list of all matching row dicts.
    """
    all_rows: list[dict] = []
    offset = 0
    while True:
        query = db.table(table).select(select_cols)
        # Apply filters
        if filters:
            for col, value in filters.get("eq", []):
                query = query.eq(col, value)
            for col, values in filters.get("in_", []):
                query = query.in_(col, values)
            for col, value in filters.get("gte", []):
                query = query.gte(col, value)
            for col, value in filters.get("lte", []):
                query = query.lte(col, value)
        query = query.order(order_col, desc=order_desc)
        query = query.range(offset, offset + page_size - 1)
        page_data = query.execute().data or []
        all_rows.extend(page_data)
        if len(page_data) < page_size:
            break
        offset += page_size
    return all_rows


class CollectionService:
    """
    Service layer for Collections Management.
    Enforces financial rules, cash-flow integrity, immutable transaction records,
    and dynamic calculations (outstanding, remaining weeks, completion percentage).
    """

    def __init__(self, db: Client):
        self.db = db

    def _get_or_create_default_collector_id(
        self, requested_id: Optional[UUID] = None
    ) -> str:
        """
        Resolves a valid collector ID.
        If requested_id is provided, verifies existence.
        If omitted, gets or creates default active collector.
        """
        if requested_id:
            res = (
                self.db.table("collectors")
                .select("id")
                .eq("id", str(requested_id))
                .execute()
            )
            if not res.data:
                raise HTTPException(status_code=404, detail="Collector not found.")
            return str(requested_id)

        # Look for an existing active collector
        res = (
            self.db.table("collectors")
            .select("id")
            .eq("status", "Active")
            .limit(1)
            .execute()
        )
        if res.data:
            return str(res.data[0]["id"])

        # Create default collector for Version 1
        create_res = (
            self.db.table("collectors")
            .insert({
                "collector_name": "Vel Finance Admin",
                "phone_number": "9876543210",
                "status": "Active",
            })
            .execute()
        )
        if not create_res.data:
            raise HTTPException(status_code=500, detail="Failed to initialize collector.")
        return str(create_res.data[0]["id"])

    def record_collection(self, data: CollectionCreate) -> dict:
        """
        Records a weekly installment payment (Cash In) with fixed-contract
        overpayment protection and money-based completion.
        """
        with _bulk_recording_lock:
            return self._record_collection_locked(data)

    def _record_collection_locked(self, data: CollectionCreate) -> dict:
        # 1. Fetch Member
        member_res = (
            self.db.table("members")
            .select("*, group:groups(*, scheme:schemes(*))")
            .eq("id", str(data.member_id))
            .execute()
        )
        if not member_res.data:
            raise HTTPException(status_code=404, detail="Member not found.")

        member = member_res.data[0]
        if member["status"] == "Closed":
            raise HTTPException(
                status_code=400,
                detail="Cannot collect payments for a closed member account.",
            )
        if member["status"] == "Completed":
            raise HTTPException(
                status_code=400,
                detail="Cannot collect payments for a completed member loan.",
            )

        group = member.get("group")
        if not group:
            raise HTTPException(status_code=404, detail="Member group not found.")

        if group["status"] in ("Draft", "Closed", "Completed"):
            raise HTTPException(
                status_code=400,
                detail=f"Cannot collect payment for group in '{group['status']}' status.",
            )

        # 2. Fetch Active Loan Cycle
        cycle_res = (
            self.db.table("loan_cycles")
            .select("*, scheme:schemes(*)")
            .eq("member_id", str(data.member_id))
            .order("cycle_number", desc=True)
            .limit(1)
            .execute()
        )
        if not cycle_res.data:
            raise HTTPException(
                status_code=400,
                detail="No active loan cycle found for this member.",
            )

        loan_cycle = cycle_res.data[0]
        if loan_cycle.get("status") == "Completed":
            raise HTTPException(
                status_code=400,
                detail="Loan cycle for this member is already completed.",
            )
        scheme = loan_cycle.get("scheme") or group.get("scheme")
        if not scheme:
            raise HTTPException(status_code=404, detail="Loan scheme not found.")

        total_weeks = int(scheme["total_weeks"])
        weekly_installment = get_effective_weekly_installment(group, scheme)

        # 3. Fetch Paid history for this cycle & compute authoritative fixed-contract schedule
        all_paid_res = (
            self.db.table("collections")
            .select("id, week_number, amount_paid")
            .eq("loan_cycle_id", str(loan_cycle["id"]))
            .eq("payment_status", "Paid")
            .execute()
        )
        paid_rows = all_paid_res.data or []
        paid_week_numbers = {int(r["week_number"]) for r in paid_rows if r.get("week_number") is not None}
        total_paid_so_far = sum(
            (Decimal(str(r.get("amount_paid") or "0.00")) for r in paid_rows),
            Decimal("0.00"),
        )
        cyc_inst = (
            Decimal(str(loan_cycle["weekly_installment"]))
            if loan_cycle.get("weekly_installment") is not None
            else None
        )
        sched = calculate_repayment_schedule(
            scheme=scheme,
            group=group,
            total_paid_amount=total_paid_so_far,
            paid_installment_count=len(paid_rows),
            existing_week_numbers=paid_week_numbers,
            db=self.db,
            effective_weekly_installment=cyc_inst,
        )

        # Prevent overpayment when loan is already fully paid or exceeds remaining balance
        if data.payment_status == PaymentStatus.PAID:
            if sched.is_fully_paid:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Loan is already fully repaid "
                        f"(paid ₹{sched.total_paid_amount:,.2f} of contractual ₹{sched.contractual_repayment:,.2f})."
                    ),
                )
            amt_to_pay = Decimal(str(data.amount_paid))
            if amt_to_pay > sched.remaining_amount:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Payment ₹{amt_to_pay:,.2f} exceeds remaining contractual balance "
                        f"of ₹{sched.remaining_amount:,.2f} (contractual ₹{sched.contractual_repayment:,.2f})."
                    ),
                )

        # 4. Validate Week Number (allow beyond scheme.total_weeks when installment is decreased)
        max_allowed_week = max(total_weeks, sched.scheduled_total_weeks, sched.next_week_number)
        if data.week_number < 1 or data.week_number > max_allowed_week:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid week number {data.week_number}. Maximum scheduled week is {max_allowed_week}.",
            )

        # Duplicate Check (Idempotency per TC-COL-004)
        if data.week_number in paid_week_numbers:
            raise HTTPException(
                status_code=409,
                detail=f"Payment for Week {data.week_number} has already been recorded for this member.",
            )

        # Enforce sequential payment: Week N requires Week 1..N-1 to be Paid
        if data.week_number > 1 and (data.week_number - 1) not in paid_week_numbers:
            raise HTTPException(
                status_code=400,
                detail=f"Cannot record payment for Week {data.week_number}. Week {data.week_number - 1} must be paid first.",
            )

        # 5. Resolve Collector
        collector_id = self._get_or_create_default_collector_id(data.collector_id)

        # 6. Insert Collection Record (Immutable Cash In)
        payment_date = data.payment_date or date.today()
        insert_data = {
            "loan_cycle_id": str(loan_cycle["id"]),
            "member_id": str(member["id"]),
            "group_id": str(group["id"]),
            "collector_id": collector_id,
            "week_number": data.week_number,
            "payment_date": payment_date.isoformat(),
            "amount_paid": float(data.amount_paid),
            "payment_status": data.payment_status.value,
            "remarks": data.remarks,
        }

        res = self.db.table("collections").insert(insert_data).execute()
        if not res.data:
            raise HTTPException(status_code=500, detail="Failed to record collection.")

        new_collection = res.data[0]

        # 7. Complete member & loan cycle ONLY when contractual balance is fully paid
        if data.payment_status == PaymentStatus.PAID and member["status"] == "Active":
            new_total_paid = total_paid_so_far + Decimal(str(data.amount_paid))
            if new_total_paid >= sched.contractual_repayment:
                self.db.table("members").update({"status": "Completed"}).eq(
                    "id", str(member["id"])
                ).execute()
                self.db.table("loan_cycles").update({
                    "status": "Completed",
                    "end_date": payment_date.isoformat(),
                }).eq(
                    "id", str(loan_cycle["id"])
                ).execute()
                sync_group_completion_status(self.db, str(group["id"]), completion_date=payment_date)

        invalidate_dashboard_cache()
        return self._enrich_collection(
            new_collection, member=member, group=group, scheme=scheme
        )

    def record_bulk_collections(self, items: list[CollectionCreate]) -> dict:
        """
        Records a batch of collection payments rapidly using pre-fetching and batch inserts.
        Protected by _bulk_recording_lock to prevent concurrent race conditions.
        """
        with _bulk_recording_lock:
            return self._record_bulk_collections_internal(items)

    def _record_bulk_collections_internal(self, items: list[CollectionCreate]) -> dict:
        """Internal implementation of record_bulk_collections."""
        if not items:
            return {"total_recorded": 0, "total_amount": 0.0, "collections": [], "errors": []}

        # If only 1 item, record directly
        if len(items) == 1:
            try:
                col = self.record_collection(items[0])
                invalidate_dashboard_cache()
                return {
                    "total_recorded": 1,
                    "total_amount": float(col.get("amount_paid", items[0].amount_paid)),
                    "collections": [col],
                    "errors": [],
                }
            except HTTPException as e:
                raise e
            except Exception as e:
                raise HTTPException(status_code=500, detail=str(e))

        member_ids = [str(item.member_id) for item in items]

        try:
            # 1. Bulk-fetch members with groups & schemes
            members_res = (
                self.db.table("members")
                .select("*, group:groups(*, scheme:schemes(*))")
                .in_("id", member_ids)
                .execute()
            )
            member_map = {str(m["id"]): m for m in (members_res.data or [])}

            # 2. Bulk-fetch active loan cycles
            cycles_res = (
                self.db.table("loan_cycles")
                .select("*, scheme:schemes(*)")
                .in_("member_id", member_ids)
                .order("cycle_number", desc=True)
                .execute()
            )
            # Pick latest active cycle per member
            cycle_map = {}
            for c in (cycles_res.data or []):
                mid = str(c["member_id"])
                if mid not in cycle_map:
                    cycle_map[mid] = c

            cycle_ids = [str(c["id"]) for c in cycle_map.values()]

            # 3. Bulk-fetch existing payments (amount_paid + week_number) for these cycles
            paid_collections_map: dict[str, set[int]] = {}
            paid_amounts_map: dict[str, Decimal] = {}
            paid_counts_map: dict[str, int] = {}
            if cycle_ids:
                colls_res = (
                    self.db.table("collections")
                    .select("loan_cycle_id, week_number, amount_paid")
                    .in_("loan_cycle_id", cycle_ids)
                    .eq("payment_status", "Paid")
                    .execute()
                )
                for r in (colls_res.data or []):
                    cid = str(r["loan_cycle_id"])
                    paid_collections_map.setdefault(cid, set()).add(int(r["week_number"]))
                    paid_counts_map[cid] = paid_counts_map.get(cid, 0) + 1
                    paid_amounts_map[cid] = paid_amounts_map.get(cid, Decimal("0.00")) + Decimal(
                        str(r.get("amount_paid") or "0.00")
                    )

            # 4. Resolve default collector once
            collector_id = self._get_or_create_default_collector_id(items[0].collector_id)

            # 5. In-memory validation & insert row preparation (tracks running totals per cycle)
            insert_rows = []
            valid_items = []
            errors = []

            for item in items:
                mid = str(item.member_id)
                member = member_map.get(mid)
                if not member:
                    errors.append(f"Member {mid}: Member not found")
                    continue
                if member.get("status") == "Closed":
                    errors.append(f"Member {member.get('member_name', mid)}: Account is closed")
                    continue
                if member.get("status") == "Completed":
                    errors.append(f"Member {member.get('member_name', mid)}: Loan is already completed")
                    continue

                group = member.get("group")
                if not group or group.get("status") in ("Draft", "Closed", "Completed"):
                    errors.append(f"Member {member.get('member_name', mid)}: Group not in active status")
                    continue

                loan_cycle = cycle_map.get(mid)
                if not loan_cycle:
                    errors.append(f"Member {member.get('member_name', mid)}: No active loan cycle found")
                    continue

                scheme = loan_cycle.get("scheme") or group.get("scheme")
                if not scheme:
                    errors.append(f"Member {member.get('member_name', mid)}: Scheme not found")
                    continue

                cid = str(loan_cycle["id"])
                paid_weeks = paid_collections_map.setdefault(cid, set())
                paid_total = paid_amounts_map.get(cid, Decimal("0.00"))
                paid_cnt = paid_counts_map.get(cid, 0)

                sched = calculate_repayment_schedule(
                    scheme=scheme,
                    group=group,
                    total_paid_amount=paid_total,
                    paid_installment_count=paid_cnt,
                    existing_week_numbers=paid_weeks,
                    db=self.db,
                )

                total_weeks = int(scheme["total_weeks"])
                max_allowed_week = max(total_weeks, sched.scheduled_total_weeks, sched.next_week_number)
                if item.week_number < 1 or item.week_number > max_allowed_week:
                    errors.append(
                        f"Member {member.get('member_name', mid)}: Invalid week {item.week_number} (max {max_allowed_week})"
                    )
                    continue

                if item.payment_status == PaymentStatus.PAID:
                    if sched.is_fully_paid:
                        errors.append(
                            f"Member {member.get('member_name', mid)}: Loan already fully repaid "
                            f"(₹{sched.total_paid_amount:,.2f} / ₹{sched.contractual_repayment:,.2f})"
                        )
                        continue
                    item_amt = Decimal(str(item.amount_paid))
                    if item_amt > sched.remaining_amount:
                        errors.append(
                            f"Member {member.get('member_name', mid)}: Payment ₹{item_amt:,.2f} exceeds "
                            f"remaining balance ₹{sched.remaining_amount:,.2f}"
                        )
                        continue

                # Sequential enforcement
                if item.week_number > 1 and (item.week_number - 1) not in paid_weeks:
                    errors.append(f"Member {member.get('member_name', mid)}: Week {item.week_number - 1} must be paid first")
                    continue

                # Duplicate check
                if item.week_number in paid_weeks:
                    errors.append(f"Member {member.get('member_name', mid)}: Week {item.week_number} already paid")
                    continue

                payment_date = item.payment_date or date.today()
                insert_rows.append({
                    "loan_cycle_id": cid,
                    "member_id": mid,
                    "group_id": str(group["id"]),
                    "collector_id": collector_id,
                    "week_number": item.week_number,
                    "payment_date": payment_date.isoformat(),
                    "amount_paid": float(item.amount_paid),
                    "payment_status": item.payment_status.value,
                    "remarks": item.remarks,
                })
                # Update running state so duplicate member entries in the same batch cannot overpay
                if item.payment_status == PaymentStatus.PAID:
                    paid_weeks.add(item.week_number)
                    paid_counts_map[cid] = paid_cnt + 1
                    paid_amounts_map[cid] = paid_total + Decimal(str(item.amount_paid))
                valid_items.append((item, member, loan_cycle, sched.contractual_repayment))

            if errors:
                raise HTTPException(
                    status_code=400,
                    detail=f"Validation failed for batch recording: {'; '.join(errors[:3])}. No payments were saved.",
                )

            if not insert_rows:
                return {"total_recorded": 0, "total_amount": 0.0, "collections": [], "errors": []}

            # 6. Single Bulk Insert into collections
            ins_res = self.db.table("collections").insert(insert_rows).execute()
            inserted_collections = ins_res.data or []

            # 7. Mark Completed ONLY when contractual balance is fully paid (NO swallowed errors!)
            completed_cids: set[str] = set()
            completed_gids: set[str] = set()
            comp_dates_by_gid: dict[str, date] = {}
            for item, member, loan_cycle, contractual_repayment in valid_items:
                cid = str(loan_cycle["id"])
                if cid in completed_cids:
                    continue
                if paid_amounts_map.get(cid, Decimal("0.00")) >= contractual_repayment and member.get("status") == "Active":
                    completed_cids.add(cid)
                    gid_comp = str((member.get("group") or {}).get("id") or member.get("group_id") or "")
                    completed_gids.add(gid_comp)
                    p_dt = item.payment_date or date.today()
                    comp_dates_by_gid[gid_comp] = max(comp_dates_by_gid.get(gid_comp, p_dt), p_dt)
                    try:
                        self.db.table("members").update({"status": "Completed"}).eq("id", str(member["id"])).execute()
                        self.db.table("loan_cycles").update({
                            "status": "Completed",
                            "end_date": p_dt.isoformat(),
                        }).eq("id", cid).execute()
                    except Exception as comp_err:
                        logger.error(
                            "Failed to mark member %s / cycle %s Completed after bulk collection: %s",
                            member.get("id"), cid, comp_err,
                        )
                        raise HTTPException(
                            status_code=500,
                            detail=f"Collection recorded, but updating loan completion status failed for member {member.get('member_code') or member.get('id')}: {comp_err}",
                        )

            for gid in sorted(g for g in completed_gids if g):
                sync_group_completion_status(self.db, gid, completion_date=comp_dates_by_gid.get(gid))

            total_amount = sum((Decimal(str(r["amount_paid"])) for r in inserted_collections), Decimal("0.00"))
            enriched = self._enrich_collections_batch(inserted_collections)

            invalidate_dashboard_cache()

            return {
                "total_recorded": len(inserted_collections),
                "total_amount": float(total_amount),
                "collections": enriched,
                "errors": errors,
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.warning("Batch insert optimization hit error: %s. Falling back to sequential recording...", e)
            return self._record_bulk_collections_sequential(items)

    def _record_bulk_collections_sequential(self, items: list[CollectionCreate]) -> dict:
        """Sequential recording fallback with per-member retry."""
        import time

        recorded = []
        total_amount = Decimal("0.00")
        errors = []

        for item in items:
            max_member_retries = 2
            success = False
            last_err = None
            for attempt in range(max_member_retries + 1):
                try:
                    col = self.record_collection(item)
                    recorded.append(col)
                    total_amount += Decimal(str(col.get("amount_paid") or item.amount_paid))
                    success = True
                    break
                except HTTPException as e:
                    last_err = e.detail
                    break
                except Exception as e:
                    err_str = str(e)
                    last_err = getattr(e, "detail", err_str)
                    if attempt < max_member_retries and any(
                        term in err_str
                        for term in (
                            "ConnectionTerminated",
                            "RemoteProtocolError",
                            "connection closed",
                            "broken pipe",
                        )
                    ):
                        time.sleep(0.3)
                        continue
                    break

            if not success:
                logger.error("Failed recording collection for member %s: %s", item.member_id, last_err)
                errors.append(f"Member {item.member_id}: {last_err}")

            if len(items) > 1:
                time.sleep(0.15)

        if errors and recorded:
            # Atomic rollback: Do not leave partial collections
            rec_ids = [r["id"] for r in recorded if r.get("id")]
            if rec_ids:
                try:
                    self.db.table("collections").delete().in_("id", rec_ids).execute()
                except Exception as rollback_err:
                    logger.critical("Failed to rollback partial collections: %s", rollback_err)
            raise HTTPException(
                status_code=500,
                detail=f"Batch recording failed: {'; '.join(errors[:3])}. All {len(rec_ids)} partial records were safely rolled back. No payments were saved.",
            )

        if not recorded and errors:
            raise HTTPException(
                status_code=400,
                detail=f"Failed to record collections: {'; '.join(errors[:3])}",
            )

        if recorded:
            invalidate_dashboard_cache()

        return {
            "total_recorded": len(recorded),
            "total_amount": float(total_amount),
            "collections": recorded,
            "errors": errors,
        }

    def get_collections(
        self,
        group_id: Optional[UUID] = None,
        member_id: Optional[UUID] = None,
        collector_id: Optional[UUID] = None,
        payment_date: Optional[date] = None,
        from_date: Optional[date] = None,
        to_date: Optional[date] = None,
    ) -> list[dict]:
        """
        Retrieves collection history with optional filters (Date, Group, Member).
        Builds a fresh query builder per page ordered by unique `id` (fixes the
        in-place mutation bug and non-unique `created_at` pagination).
        """
        filters: dict = {"eq": [], "gte": [], "lte": []}
        if group_id:
            filters["eq"].append(("group_id", str(group_id)))
        if member_id:
            filters["eq"].append(("member_id", str(member_id)))
        if collector_id:
            filters["eq"].append(("collector_id", str(collector_id)))
        if payment_date:
            filters["eq"].append(("payment_date", payment_date.isoformat()))
        if from_date:
            filters["gte"].append(("payment_date", from_date.isoformat()))
        if to_date:
            filters["lte"].append(("payment_date", to_date.isoformat()))

        all_results = _fetch_all_paginated(
            self.db,
            "collections",
            "*, collector:collectors(collector_name)",
            filters=filters,
            order_col="id",
            order_desc=False,
        )

        # Re-sort: payment_date desc, then created_at desc, then id desc
        all_results.sort(
            key=lambda c: (
                str(c.get("payment_date") or ""),
                str(c.get("created_at") or ""),
                str(c.get("id") or ""),
            ),
            reverse=True,
        )
        unfiltered = not any((group_id, member_id, collector_id, payment_date, from_date, to_date))
        return self._enrich_collections_batch(all_results, all_collections_loaded=unfiltered)

    def get_collection_by_id(self, collection_id: UUID) -> dict:
        """
        Retrieves a single collection record with full context and outstanding info.
        """
        response = (
            self.db.table("collections")
            .select("*, collector:collectors(collector_name)")
            .eq("id", str(collection_id))
            .execute()
        )
        if not response.data:
            raise HTTPException(status_code=404, detail="Collection record not found.")

        collection = response.data[0]
        enriched = self._enrich_collections_batch([collection])
        return enriched[0]

    def update_collection(self, collection_id: UUID, data: CollectionUpdate) -> dict:
        """
        Updates an existing collection record (amount_paid, payment_date, week_number, payment_status, remarks).
        Enforces fixed-contract overpayment prevention under _bulk_recording_lock and keeps
        member/loan_cycle completion consistent with actual paid totals.
        """
        with _bulk_recording_lock:
            existing = (
                self.db.table("collections")
                .select("*")
                .eq("id", str(collection_id))
                .execute()
            )
            if not existing.data:
                raise HTTPException(status_code=404, detail="Collection record not found.")

            curr = existing.data[0]
            update_dict = data.model_dump(exclude_unset=True)
            if not update_dict:
                return self.get_collection_by_id(collection_id)

            new_status = curr.get("payment_status")
            if "payment_status" in update_dict and update_dict["payment_status"] is not None:
                val = update_dict["payment_status"]
                new_status = val.value if hasattr(val, "value") else str(val)
                update_dict["payment_status"] = new_status

            new_amount = Decimal(str(curr.get("amount_paid") or "0.00"))
            if "amount_paid" in update_dict and update_dict["amount_paid"] is not None:
                new_amount = Decimal(str(update_dict["amount_paid"]))
                update_dict["amount_paid"] = float(new_amount)

            if "payment_date" in update_dict and update_dict["payment_date"] is not None:
                val = update_dict["payment_date"]
                update_dict["payment_date"] = val.isoformat() if hasattr(val, "isoformat") else str(val)

            cycle_id = curr.get("loan_cycle_id")
            member_id = curr.get("member_id")

            # BLOCKER 5 FIX: Block app-level edits to receipts from previous historical rounds
            if cycle_id and curr.get("group_id"):
                try:
                    c_rnd_res = self.db.table("loan_cycles").select("round_id").eq("id", str(cycle_id)).limit(1).execute()
                    g_rnd_res = self.db.table("groups").select("current_round_id").eq("id", str(curr["group_id"])).limit(1).execute()
                    c_rnd_rows = c_rnd_res.data if isinstance(getattr(c_rnd_res, "data", None), list) else []
                    g_rnd_rows = g_rnd_res.data if isinstance(getattr(g_rnd_res, "data", None), list) else []
                    c_rid = c_rnd_rows[0].get("round_id") if c_rnd_rows and isinstance(c_rnd_rows[0], dict) else None
                    g_rid = g_rnd_rows[0].get("current_round_id") if g_rnd_rows and isinstance(g_rnd_rows[0], dict) else None
                    if c_rid and g_rid and str(c_rid) != str(g_rid):
                        raise HTTPException(
                            status_code=409,
                            detail="Cannot edit a receipt belonging to a previous completed round. Historical rounds are immutable.",
                        )
                except HTTPException:
                    raise
                except Exception as rnd_chk_err:
                    logger.debug("Prior-round check skipped on pre-012 schema: %s", rnd_chk_err)

            # Prevent duplicate week_number within the same loan_cycle on edits
            if "week_number" in update_dict and update_dict["week_number"] is not None:
                new_wk = int(update_dict["week_number"])
                if new_wk < 1:
                    raise HTTPException(
                        status_code=400,
                        detail=f"Invalid week number {new_wk}. Week number must be at least 1.",
                    )
                if cycle_id and new_wk != int(curr.get("week_number") or 0):
                    dup_res = (
                        self.db.table("collections")
                        .select("id, receipt_code")
                        .eq("loan_cycle_id", str(cycle_id))
                        .eq("week_number", new_wk)
                        .execute()
                    )
                    conflicts = [
                        r for r in (dup_res.data or [])
                        if isinstance(r, dict) and str(r.get("id")) != str(collection_id)
                    ]
                    if conflicts:
                        rcp = conflicts[0].get("receipt_code") or conflicts[0].get("id")
                        raise HTTPException(
                            status_code=409,
                            detail=(
                                f"Week {new_wk} is already assigned to receipt {rcp} on this loan cycle. "
                                "Duplicate week numbers are not permitted."
                            ),
                        )

            # Enforce overpayment guard when editing a Paid row or marking a row as Paid
            if new_status == "Paid" and cycle_id:
                cycle_res = (
                    self.db.table("loan_cycles")
                    .select("status, group_id, scheme:schemes(loan_amount, weekly_installment, total_weeks)")
                    .eq("id", str(cycle_id))
                    .execute()
                )
                if cycle_res.data and cycle_res.data[0].get("scheme"):
                    scheme = cycle_res.data[0]["scheme"]
                    other_paid_res = (
                        self.db.table("collections")
                        .select("id, amount_paid")
                        .eq("loan_cycle_id", str(cycle_id))
                        .eq("payment_status", "Paid")
                        .execute()
                    )
                    other_paid = sum(
                        (
                            Decimal(str(r.get("amount_paid") or "0.00"))
                            for r in (other_paid_res.data or [])
                            if str(r.get("id")) != str(collection_id)
                        ),
                        Decimal("0.00"),
                    )
                    contractual = get_scheme_weekly_installment(scheme) * Decimal(int(scheme.get("total_weeks") or 0))
                    max_allowed_for_row = max(Decimal("0.00"), contractual - other_paid)
                    if new_amount > max_allowed_for_row:
                        raise HTTPException(
                            status_code=400,
                            detail=(
                                f"Updated amount ₹{new_amount:,.2f} would exceed contractual repayment "
                                f"₹{contractual:,.2f} (other paid: ₹{other_paid:,.2f}, max allowed: ₹{max_allowed_for_row:,.2f})."
                            ),
                        )

            res = (
                self.db.table("collections")
                .update(update_dict)
                .eq("id", str(collection_id))
                .execute()
            )
            if not res.data:
                raise HTTPException(status_code=500, detail="Failed to update collection record.")

            # Keep completion state aligned with monetary balance (if cycle found)
            if cycle_id and member_id:
                try:
                    cycle_res = (
                        self.db.table("loan_cycles")
                        .select("status, group_id, scheme:schemes(weekly_installment, total_weeks)")
                        .eq("id", str(cycle_id))
                        .execute()
                    )
                    if cycle_res.data and cycle_res.data[0].get("scheme"):
                        scheme = cycle_res.data[0]["scheme"]
                        paid_res = (
                            self.db.table("collections")
                            .select("amount_paid")
                            .eq("loan_cycle_id", str(cycle_id))
                            .eq("payment_status", "Paid")
                            .execute()
                        )
                        tot_paid = sum(
                            (Decimal(str(r.get("amount_paid") or "0.00")) for r in (paid_res.data or [])),
                            Decimal("0.00"),
                        )
                        contractual = get_scheme_weekly_installment(scheme) * Decimal(int(scheme.get("total_weeks") or 0))
                        curr_cycle_status = cycle_res.data[0].get("status")
                        if tot_paid >= contractual and curr_cycle_status == "Active":
                            self.db.table("members").update({"status": "Completed"}).eq("id", str(member_id)).execute()
                            self.db.table("loan_cycles").update({"status": "Completed"}).eq("id", str(cycle_id)).execute()
                        elif tot_paid < contractual and curr_cycle_status == "Completed":
                            self.db.table("members").update({"status": "Active"}).eq("id", str(member_id)).eq("status", "Completed").execute()
                            self.db.table("loan_cycles").update({"status": "Active"}).eq("id", str(cycle_id)).execute()
                    target_gid = curr.get("group_id") or (cycle_res.data[0].get("group_id") if cycle_res.data else None)
                    sync_group_completion_status(self.db, target_gid)
                except Exception as e:
                    logger.warning("Failed to sync completion status on collection update: %s", e)

            invalidate_dashboard_cache()
            enriched = self._enrich_collections_batch(res.data)
            return enriched[0]

    def delete_collection(self, collection_id: UUID) -> bool:
        """
        Deletes an erroneous collection record by ID and updates dashboard available cash.
        If deleting this collection causes a Completed member/loan_cycle to drop below
        contractual repayment, reverts member (only if Completed, preserving Closed),
        loan_cycle, and Completed group status back to Active.
        Protected by _bulk_recording_lock for in-process concurrency safety.
        """
        with _bulk_recording_lock:
            existing = (
                self.db.table("collections")
                .select("id, member_id, loan_cycle_id, group_id, payment_status")
                .eq("id", str(collection_id))
                .execute()
            )
            if not existing.data:
                raise HTTPException(status_code=404, detail="Collection record not found.")

            row = existing.data[0]
            member_id = row.get("member_id")
            cycle_id = row.get("loan_cycle_id")
            group_id = row.get("group_id")

            # BLOCKER 5 FIX: Block app-level deletion of receipts from previous historical rounds
            if cycle_id and group_id:
                try:
                    c_rnd_res = self.db.table("loan_cycles").select("round_id").eq("id", str(cycle_id)).limit(1).execute()
                    g_rnd_res = self.db.table("groups").select("current_round_id").eq("id", str(group_id)).limit(1).execute()
                    c_rnd_rows = c_rnd_res.data if isinstance(getattr(c_rnd_res, "data", None), list) else []
                    g_rnd_rows = g_rnd_res.data if isinstance(getattr(g_rnd_res, "data", None), list) else []
                    c_rid = c_rnd_rows[0].get("round_id") if c_rnd_rows and isinstance(c_rnd_rows[0], dict) else None
                    g_rid = g_rnd_rows[0].get("current_round_id") if g_rnd_rows and isinstance(g_rnd_rows[0], dict) else None
                    if c_rid and g_rid and str(c_rid) != str(g_rid):
                        raise HTTPException(
                            status_code=409,
                            detail="Cannot delete a receipt belonging to a previous completed round. Historical rounds are immutable.",
                        )
                except HTTPException:
                    raise
                except Exception as rnd_chk_err:
                    logger.debug("Prior-round check skipped on pre-012 schema: %s", rnd_chk_err)

            self.db.table("collections").delete().eq("id", str(collection_id)).execute()

            # If a Paid collection was deleted, check if cycle dropped below contractual repayment
            if row.get("payment_status") == "Paid" and member_id and cycle_id:
                try:
                    cycle_res = (
                        self.db.table("loan_cycles")
                        .select("status, group_id, scheme:schemes(weekly_installment, total_weeks)")
                        .eq("id", str(cycle_id))
                        .execute()
                    )
                    if cycle_res.data and cycle_res.data[0].get("status") == "Completed":
                        group_id = group_id or cycle_res.data[0].get("group_id")
                        scheme = cycle_res.data[0].get("scheme") or {}
                        contractual = get_scheme_weekly_installment(scheme) * Decimal(int(scheme.get("total_weeks") or 0))
                        remaining_res = (
                            self.db.table("collections")
                            .select("amount_paid")
                            .eq("loan_cycle_id", str(cycle_id))
                            .eq("payment_status", "Paid")
                            .execute()
                        )
                        remaining_paid = sum(
                            (Decimal(str(r.get("amount_paid") or "0.00")) for r in (remaining_res.data or [])),
                            Decimal("0.00"),
                        )
                        if remaining_paid < contractual:
                            self.db.table("members").update({"status": "Active"}).eq("id", str(member_id)).eq("status", "Completed").execute()
                            self.db.table("loan_cycles").update({"status": "Active"}).eq("id", str(cycle_id)).execute()
                            sync_group_completion_status(self.db, group_id)
                except Exception as e:
                    logger.warning("Failed to check/revert member completion status on collection delete: %s", e)

            invalidate_dashboard_cache()
            return True

    def get_today_collections(self, target_date: Optional[date] = None) -> dict:
        """
        Returns summary and list of all collections for today (or specified date).
        Only sums collections matching the specified date.
        """
        today_date = target_date or date.today()
        collections = self.get_collections(payment_date=today_date)

        paid_collections = [
            c for c in collections if c.get("payment_status") == "Paid"
        ]
        total_collected = sum(
            (Decimal(str(c.get("amount_paid", 0))) for c in paid_collections),
            Decimal("0.00"),
        )

        return {
            "date": today_date,
            "total_collected": total_collected,
            "collection_count": len(paid_collections),
            "collections": collections,
        }

    def get_weekly_summary(
        self, group_id: Optional[UUID] = None
    ) -> dict:
        """
        Calculates weekly collection summary across Active groups.

        CURRENT WEEK:
        - total_expected = sum of next_installment_amount across eligible Active members/cycles
        - total_collected = actual Paid collections dated inside the current Sun-Sat business week
        - total_pending = max(0, total_expected - total_collected)

        FULL CYCLE (strictly scoped to eligible Active members / Active loan cycles):
        - full_cycle_expected = sum of contractual repayment across Active members in Active groups
        - full_cycle_collected = sum of Paid collections for ONLY those Active members/cycles
          (Completed/Closed members in mixed groups are excluded so full_cycle_pending equals
          exact Active Total Outstanding!)
        - full_cycle_pending = max(0, full_cycle_expected - full_cycle_collected)
        """
        if not group_id:
            # Fast parallel snapshot when unfiltered (cuts 2.2s -> ~0.9s)
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
                f_grp = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "groups",
                    "*, scheme:schemes(*)",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_mem = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "members",
                    "id, group_id, status",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_cyc = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "loan_cycles",
                    "*, scheme:schemes(*)",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_col = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "collections",
                    "id, group_id, member_id, loan_cycle_id, amount_paid, week_number, payment_date, payment_status",
                    {"eq": [("payment_status", "Paid")]},
                    "id",
                )
                f_ov = executor.submit(load_overrides, self.db)

                groups = f_grp.result()
                members = f_mem.result()
                all_cycle_rows = f_cyc.result()
                all_paid_raw = f_col.result()
                overrides = f_ov.result()

            if not groups:
                return {
                    "total_expected": Decimal("0.00"),
                    "total_collected": Decimal("0.00"),
                    "total_pending": Decimal("0.00"),
                    "collection_count": 0,
                    "full_cycle_expected": Decimal("0.00"),
                    "full_cycle_collected": Decimal("0.00"),
                    "full_cycle_pending": Decimal("0.00"),
                    "groups_summary": [],
                }
            group_ids = [str(g["id"]) for g in groups]
            gid_set = set(group_ids)
            members = [m for m in members if str(m.get("group_id") or "") in gid_set]
            active_members_by_group: dict[str, int] = {}
            active_member_ids: set[str] = set()
            for m in members:
                if m.get("status") not in (None, "Active"):
                    continue
                mid = str(m.get("id") or "")
                gid = str(m.get("group_id") or (group_ids[0] if len(group_ids) == 1 else ""))
                if mid:
                    active_member_ids.add(mid)
                if gid:
                    active_members_by_group[gid] = active_members_by_group.get(gid, 0) + 1
            active_cycle_ids: set[str] = set()
            active_cycle_by_member: dict[str, str] = {}
            for cyc in all_cycle_rows:
                if cyc.get("status") not in (None, "Active"):
                    continue
                if str(cyc.get("group_id") or "") not in gid_set:
                    continue
                cid = str(cyc.get("id") or "")
                mid = str(cyc.get("member_id") or "")
                if cid:
                    active_cycle_ids.add(cid)
                    if mid:
                        active_cycle_by_member[mid] = cid
            all_paid_rows = [
                c for c in all_paid_raw
                if str(c.get("group_id") or "") in gid_set
            ]
        else:
            # Filtered single-group path
            groups = _fetch_all_paginated(
                self.db,
                "groups",
                "*, scheme:schemes(*)",
                filters={"eq": [("status", "Active"), ("id", str(group_id))]},
                order_col="id",
            )
            if not groups:
                return {
                    "total_expected": Decimal("0.00"),
                    "total_collected": Decimal("0.00"),
                    "total_pending": Decimal("0.00"),
                    "collection_count": 0,
                    "full_cycle_expected": Decimal("0.00"),
                    "full_cycle_collected": Decimal("0.00"),
                    "full_cycle_pending": Decimal("0.00"),
                    "groups_summary": [],
                }
            overrides = load_overrides(self.db)
            group_ids = [str(g["id"]) for g in groups]

            members = []
            for idx in range(0, len(group_ids), 200):
                chunk = group_ids[idx : idx + 200]
                members.extend(
                    _fetch_all_paginated(
                        self.db,
                        "members",
                        "id, group_id, status",
                        filters={"in_": [("group_id", chunk)], "eq": [("status", "Active")]},
                        order_col="id",
                    )
                )
            active_members_by_group = {}
            active_member_ids = set()
            for m in members:
                if m.get("status") not in (None, "Active"):
                    continue
                mid = str(m.get("id") or "")
                gid = str(m.get("group_id") or (group_ids[0] if len(group_ids) == 1 else ""))
                if mid:
                    active_member_ids.add(mid)
                if gid:
                    active_members_by_group[gid] = active_members_by_group.get(gid, 0) + 1

            active_cycle_ids = set()
            active_cycle_by_member = {}
            for idx in range(0, len(group_ids), 200):
                chunk = group_ids[idx : idx + 200]
                cycle_rows = _fetch_all_paginated(
                    self.db,
                    "loan_cycles",
                    "id, member_id, group_id, status",
                    filters={"in_": [("group_id", chunk)], "eq": [("status", "Active")]},
                    order_col="id",
                )
                for cyc in cycle_rows:
                    if cyc.get("status") not in (None, "Active"):
                        continue
                    cid = str(cyc.get("id") or "")
                    mid = str(cyc.get("member_id") or "")
                    if cid:
                        active_cycle_ids.add(cid)
                        if mid:
                            active_cycle_by_member[mid] = cid

            all_paid_rows = []
            for idx in range(0, len(group_ids), 200):
                chunk = group_ids[idx : idx + 200]
                all_paid_rows.extend(
                    _fetch_all_paginated(
                        self.db,
                        "collections",
                        "id, group_id, member_id, loan_cycle_id, amount_paid, week_number, payment_date, payment_status",
                        filters={"in_": [("group_id", chunk)], "eq": [("payment_status", "Paid")]},
                        order_col="id",
                    )
                )

        paid_by_group: dict[str, list] = {}
        for c in all_paid_rows:
            if c.get("payment_status") not in (None, "Paid"):
                continue
            gid = str(c.get("group_id") or (group_ids[0] if len(group_ids) == 1 else ""))
            paid_by_group.setdefault(gid, []).append(c)

        groups_summary = []
        overall_weekly_expected = Decimal("0.00")
        overall_weekly_collected = Decimal("0.00")
        overall_full_cycle_expected = Decimal("0.00")
        overall_full_cycle_collected = Decimal("0.00")
        total_collections_count = 0
        today = date.today()
        curr_b_week = get_business_week(today)
        week_start, week_end = get_week_date_range(curr_b_week)

        def _is_eligible_active_row(coll: dict) -> bool:
            cid = str(coll.get("loan_cycle_id") or "")
            mid = str(coll.get("member_id") or "")
            if active_cycle_ids and cid:
                return cid in active_cycle_ids and (not mid or mid in active_member_ids)
            if mid:
                return mid in active_member_ids
            # Legacy mock fixtures lacking both loan_cycle_id and member_id
            return True

        for g in groups:
            scheme = g.get("scheme")
            if not scheme:
                continue

            gid = str(g["id"])
            active_count = active_members_by_group.get(gid, 0)

            weekly_inst = get_effective_weekly_installment(g, scheme, self.db, overrides=overrides)
            total_weeks = int(scheme["total_weeks"])

            all_paid = paid_by_group.get(gid, [])
            active_paid = [c for c in all_paid if _is_eligible_active_row(c)]
            total_collections_count += len(all_paid)

            # Full Cycle Expected & Collected: strictly aligned to eligible Active obligations
            scheme_inst = get_scheme_weekly_installment(scheme, g)
            contractual_per_member = scheme_inst * Decimal(total_weeks)
            full_cycle_expected = contractual_per_member * Decimal(active_count)
            full_cycle_collected = sum(
                (Decimal(str(c["amount_paid"])) for c in active_paid),
                Decimal("0.00"),
            )
            full_cycle_pending = max(Decimal("0.00"), full_cycle_expected - full_cycle_collected)
            full_cycle_progress = (
                float((full_cycle_collected / full_cycle_expected) * 100)
                if full_cycle_expected > 0
                else 0.0
            )

            group_start = None
            if g.get("start_date"):
                raw_start = g["start_date"]
                group_start = (
                    date.fromisoformat(raw_start)
                    if isinstance(raw_start, str)
                    else raw_start
                )

            is_future_group = bool(group_start and group_start > week_end)

            if is_future_group:
                weekly_expected = Decimal("0.00")
                weekly_collected = Decimal("0.00")
                weekly_pending = Decimal("0.00")
                weekly_progress = 0.0
            else:
                # Current Week Expected: strictly aggregate ACTIVE members' active loan cycles
                # so Completed members in mixed groups can NEVER mask an unpaid new Active member.
                paid_by_active_key: dict[str, tuple[Decimal, int]] = {}
                for c in active_paid:
                    key = str(c.get("loan_cycle_id") or c.get("member_id") or "")
                    if not key:
                        continue
                    prev_amt, prev_cnt = paid_by_active_key.get(key, (Decimal("0.00"), 0))
                    paid_by_active_key[key] = (
                        prev_amt + Decimal(str(c.get("amount_paid") or "0.00")),
                        prev_cnt + 1,
                    )
                if paid_by_active_key:
                    weekly_expected = Decimal("0.00")
                    covered_members = 0
                    for _key, (m_paid, m_cnt) in paid_by_active_key.items():
                        covered_members += 1
                        sched = calculate_repayment_schedule(
                            scheme=scheme,
                            group=g,
                            total_paid_amount=m_paid,
                            paid_installment_count=m_cnt,
                            db=self.db,
                            overrides=overrides,
                        )
                        weekly_expected += sched.next_installment_amount
                    unpaid_new_members = max(0, active_count - covered_members)
                    weekly_expected += min(weekly_inst, contractual_per_member) * Decimal(unpaid_new_members)
                else:
                    weekly_expected = min(weekly_inst, contractual_per_member) * Decimal(active_count)

                # Current week cash received (filtered by payment_date inside Sun-Sat business week)
                this_week_paid = [
                    c for c in all_paid
                    if c.get("payment_date") and week_start <= date.fromisoformat(str(c["payment_date"])[:10]) <= week_end
                ]
                weekly_collected = sum(
                    (Decimal(str(c["amount_paid"])) for c in this_week_paid),
                    Decimal("0.00"),
                )
                weekly_pending = max(Decimal("0.00"), weekly_expected - weekly_collected)
                weekly_progress = (
                    float((weekly_collected / weekly_expected) * 100)
                    if weekly_expected > 0
                    else 0.0
                )

            overall_weekly_expected += weekly_expected
            overall_weekly_collected += weekly_collected
            overall_full_cycle_expected += full_cycle_expected
            overall_full_cycle_collected += full_cycle_collected

            groups_summary.append({
                "group_id": g["id"],
                "group_name": g["group_name"],
                "location": g["location"],
                "active_members": active_count,
                "weekly_installment": weekly_inst,
                "total_expected": weekly_expected,
                "total_collected": weekly_collected,
                "total_pending": weekly_pending,
                "completion_percentage": round(weekly_progress, 2),
                "full_cycle_expected": full_cycle_expected,
                "full_cycle_collected": full_cycle_collected,
                "full_cycle_pending": full_cycle_pending,
                "full_cycle_progress": round(full_cycle_progress, 2),
            })

        overall_weekly_pending = max(Decimal("0.00"), overall_weekly_expected - overall_weekly_collected)
        overall_full_cycle_pending = max(Decimal("0.00"), overall_full_cycle_expected - overall_full_cycle_collected)

        return {
            "total_expected": overall_weekly_expected,
            "total_collected": overall_weekly_collected,
            "total_pending": overall_weekly_pending,
            "collection_count": total_collections_count,
            "full_cycle_expected": overall_full_cycle_expected,
            "full_cycle_collected": overall_full_cycle_collected,
            "full_cycle_pending": overall_full_cycle_pending,
            "groups_summary": groups_summary,
        }

    def _enrich_collections_batch(
        self,
        collections: list[dict],
        all_collections_loaded: bool = False,
    ) -> list[dict]:
        """
        Enriches collection records in batch with chunked ID lookups (prevents HTTP 414),
        deterministic pagination by unique `id`, a single fresh `overrides` snapshot
        (eliminates per-row DB calls!), and per-cycle schedule memoization.
        When `all_collections_loaded=True` (unfiltered get_collections), computes
        paid_counts/paid_amounts directly from `collections` with ZERO extra DB queries!
        """
        if not collections:
            return []

        member_ids = sorted({str(c["member_id"]) for c in collections if c.get("member_id")})
        group_ids = sorted({str(c["group_id"]) for c in collections if c.get("group_id")})
        cycle_ids = sorted({str(c["loan_cycle_id"]) for c in collections if c.get("loan_cycle_id")})

        def _fetch_chunked(table: str, select: str, col: str, ids: list[str], extra_eq=None) -> list[dict]:
            if not ids:
                return []
            if len(ids) > 200 and table in ("members", "groups"):
                return _fetch_all_paginated(self.db, table, select, order_col="id")
            out: list[dict] = []
            for idx in range(0, len(ids), 200):
                chunk = ids[idx : idx + 200]
                flt: dict = {"in_": [(col, chunk)]}
                if extra_eq:
                    flt["eq"] = extra_eq
                out.extend(_fetch_all_paginated(self.db, table, select, filters=flt, order_col="id"))
            return out

        def _fetch_paid_for_cycles() -> list[dict]:
            if not cycle_ids:
                return []
            if all_collections_loaded:
                return [c for c in collections if c.get("payment_status") in (None, "Paid")]
            if len(cycle_ids) > 200:
                return _fetch_all_paginated(
                    self.db,
                    "collections",
                    "id, loan_cycle_id, amount_paid, payment_status",
                    filters={"eq": [("payment_status", "Paid")]},
                    order_col="id",
                )
            return _fetch_chunked(
                "collections",
                "id, loan_cycle_id, amount_paid, payment_status",
                "loan_cycle_id",
                cycle_ids,
                extra_eq=[("payment_status", "Paid")],
            )

        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
            f_ov = executor.submit(load_overrides, self.db)
            f_mem = executor.submit(_fetch_chunked, "members", "id, member_name, phone_number", "id", member_ids)
            f_grp = executor.submit(_fetch_chunked, "groups", "id, group_name, location, weekly_installment, scheme:schemes(*)", "id", group_ids)
            f_cyc = executor.submit(_fetch_chunked, "loan_cycles", "*, scheme:schemes(*)", "id", cycle_ids)
            f_paid = executor.submit(_fetch_paid_for_cycles)

            overrides = f_ov.result()
            member_rows = f_mem.result()
            group_rows = f_grp.result()
            cycle_rows = f_cyc.result()
            paid_rows = f_paid.result()

        member_map = {str(m["id"]): m for m in member_rows if isinstance(m, dict) and m.get("id") is not None}
        group_map = {str(g["id"]): g for g in group_rows if isinstance(g, dict) and g.get("id") is not None}
        cycle_map = {str(cy["id"]): cy for cy in cycle_rows if isinstance(cy, dict) and cy.get("id") is not None}
        cycle_id_set = set(cycle_ids)
        paid_counts: dict[str, int] = {}
        paid_amounts: dict[str, Decimal] = {}
        for r in paid_rows:
            if r.get("payment_status") not in (None, "Paid"):
                continue
            cid = str(r.get("loan_cycle_id") or "")
            if cid and cid in cycle_id_set:
                paid_counts[cid] = paid_counts.get(cid, 0) + 1
                paid_amounts[cid] = paid_amounts.get(cid, Decimal("0.00")) + Decimal(str(r.get("amount_paid") or "0.00"))

        # Memoize schedule per loan_cycle_id (333 calcs instead of 3,364!)
        sched_cache: dict[str, object] = {}

        enriched = []
        for raw in collections:
            item = dict(raw)
            collector = item.pop("collector", None)
            if collector and isinstance(collector, dict):
                item["collector_name"] = collector.get("collector_name")
            elif "collector_name" not in item:
                item["collector_name"] = None

            member = item.pop("member", None) or member_map.get(str(item.get("member_id")))
            if member:
                item["member_name"] = member.get("member_name")
                item["phone_number"] = member.get("phone_number")

            group = item.pop("group", None) or group_map.get(str(item.get("group_id")))
            loan_cycle = item.pop("loan_cycle", None) or cycle_map.get(str(item.get("loan_cycle_id")))
            scheme = None
            cyc_inst = None
            if group:
                item["group_name"] = group.get("group_name")
                item["location"] = group.get("location")
            # CRITICAL (Group Loan Renewal): ALWAYS prefer loan_cycle's immutable scheme
            # and weekly_installment snapshot over mutable current group metadata!
            if loan_cycle and isinstance(loan_cycle, dict):
                if isinstance(loan_cycle.get("scheme"), dict):
                    scheme = loan_cycle["scheme"]
                if loan_cycle.get("weekly_installment") is not None:
                    cyc_inst = Decimal(str(loan_cycle["weekly_installment"]))
                if loan_cycle.get("cycle_number") is not None:
                    item["cycle_number"] = int(loan_cycle["cycle_number"])
            if not scheme and group:
                scheme = group.get("scheme")

            if scheme:
                cid = str(item.get("loan_cycle_id", ""))
                cache_key = f"{cid}:{group.get('id') if group else ''}:{scheme.get('id') if isinstance(scheme, dict) else ''}:{cyc_inst}"
                sched = sched_cache.get(cache_key)
                if sched is None:
                    sched = calculate_repayment_schedule(
                        scheme=scheme,
                        group=group,
                        total_paid_amount=paid_amounts.get(cid, Decimal("0.00")),
                        paid_installment_count=paid_counts.get(cid, 0),
                        db=self.db,
                        effective_weekly_installment=cyc_inst,
                        overrides=overrides,
                    )
                    sched_cache[cache_key] = sched
                item["weekly_installment"] = sched.effective_weekly_installment
                item["total_weeks"] = sched.scheme_total_weeks
                item["weeks_paid"] = sched.paid_installment_count
                item["remaining_installments"] = sched.remaining_installments
                item["outstanding_amount"] = sched.remaining_amount
                item["completion_percentage"] = sched.completion_percentage

            enriched.append(item)

        return enriched

    def _enrich_collection(
        self,
        collection: dict,
        member: Optional[dict] = None,
        group: Optional[dict] = None,
        scheme: Optional[dict] = None,
    ) -> dict:
        """Enriches raw collection dict with member, group, and calculated financial values."""
        item = dict(collection)
        if member:
            item["member_name"] = member.get("member_name")
            item["phone_number"] = member.get("phone_number")
        if group:
            item["group_name"] = group.get("group_name")
            item["location"] = group.get("location")
        if scheme:
            # Query paid weeks and amounts for outstanding calculation
            loan_cycle_id = item.get("loan_cycle_id")
            raw_count = 0
            tot_paid = Decimal("0.00")
            if loan_cycle_id:
                try:
                    paid_res = (
                        self.db.table("collections")
                        .select("id, amount_paid, week_number")
                        .eq("loan_cycle_id", str(loan_cycle_id))
                        .eq("payment_status", "Paid")
                        .execute()
                    )
                    rows = paid_res.data or []
                    raw_count = len(rows)
                    tot_paid = sum(
                        (Decimal(str(r.get("amount_paid") or "0.00")) for r in rows),
                        Decimal("0.00"),
                    )
                except Exception:
                    raw_count = 1
                    tot_paid = Decimal(str(item.get("amount_paid") or "0.00"))
            else:
                raw_count = 1
                tot_paid = Decimal(str(item.get("amount_paid") or "0.00"))

            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=tot_paid,
                paid_installment_count=raw_count,
                db=self.db,
            )
            item["weekly_installment"] = sched.effective_weekly_installment
            item["total_weeks"] = sched.scheme_total_weeks
            item["weeks_paid"] = sched.paid_installment_count
            item["remaining_installments"] = sched.remaining_installments
            item["outstanding_amount"] = sched.remaining_amount
            item["completion_percentage"] = sched.completion_percentage

        return item

    def _enrich_collection_joined(self, collection: dict) -> dict:
        """Legacy helper delegating to _enrich_collections_batch."""
        return self._enrich_collections_batch([collection])[0]

    def preview_whole_week_collections(
        self,
        payment_date: Optional[date] = None,
        business_week: Optional[int] = None,
        group_ids: Optional[list[UUID]] = None,
    ) -> dict:
        """
        Pre-computes weekly collections breakdown and pending amounts for a selected target date / week.
        Identifies active members who have not yet paid for this business week.
        """
        target_date = payment_date or date.today()
        bw = business_week if business_week is not None else get_business_week(target_date)
        w_start, w_end = get_week_date_range(bw)

        # 1. Fetch active groups
        group_query = (
            self.db.table("groups")
            .select("id, group_code, group_name, location, status, start_date, weekly_installment, scheme:schemes(*)")
            .eq("status", "Active")
        )
        if group_ids is not None:
            if not group_ids:
                return {
                    "business_week": bw,
                    "target_date": target_date,
                    "week_start_date": w_start,
                    "week_end_date": w_end,
                    "total_active_members": 0,
                    "eligible_members_count": 0,
                    "already_paid_count": 0,
                    "total_expected_amount": Decimal("0.00"),
                    "total_pending_amount": Decimal("0.00"),
                    "total_already_paid_amount": Decimal("0.00"),
                    "groups": [],
                }
            group_query = group_query.in_("id", [str(gid) for gid in group_ids])
            groups_res = group_query.order("group_name").execute()
            active_groups = groups_res.data or []
            active_groups = [
                g for g in active_groups
                if not g.get("start_date") or g["start_date"] <= target_date.isoformat()
            ]
            group_map = {str(g["id"]): g for g in active_groups}
            active_gids = list(group_map.keys())
            if not active_gids:
                return {
                    "business_week": bw,
                    "target_date": target_date,
                    "week_start_date": w_start,
                    "week_end_date": w_end,
                    "total_active_members": 0,
                    "eligible_members_count": 0,
                    "already_paid_count": 0,
                    "total_expected_amount": Decimal("0.00"),
                    "total_pending_amount": Decimal("0.00"),
                    "total_already_paid_amount": Decimal("0.00"),
                    "groups": [],
                }
            overrides = load_overrides(self.db)
            all_members_raw = _fetch_all_paginated(
                self.db,
                "members",
                "id, member_code, member_name, phone_number, group_id, status, joined_date",
                filters={"eq": [("status", "Active")], "in_": [("group_id", active_gids)]},
                order_col="id",
            )
            active_members = [
                m for m in all_members_raw
                if not m.get("joined_date") or m["joined_date"] <= target_date.isoformat()
            ]
            active_mids = [str(m["id"]) for m in active_members]
            all_cycles_raw = (
                _fetch_all_paginated(
                    self.db,
                    "loan_cycles",
                    "*, scheme:schemes(*)",
                    filters={"in_": [("member_id", active_mids)], "eq": [("status", "Active")]},
                    order_col="id",
                    order_desc=False,
                )
                if active_mids
                else []
            )
            all_cycles_raw.sort(key=lambda c: int(c.get("cycle_number") or 0), reverse=True)
            cycle_map = {}
            for c in all_cycles_raw:
                mid = str(c["member_id"])
                if mid not in cycle_map:
                    c_start = c.get("start_date")
                    if not c_start or c_start <= target_date.isoformat():
                        cycle_map[mid] = c
            active_cids = [str(c["id"]) for c in cycle_map.values()]
            colls_map: dict[str, list[dict]] = {}
            if active_cids:
                for idx in range(0, len(active_cids), 200):
                    chunk = active_cids[idx : idx + 200]
                    for cl in _fetch_all_paginated(
                        self.db,
                        "collections",
                        "id, member_id, loan_cycle_id, week_number, payment_date, amount_paid, payment_status",
                        filters={"in_": [("loan_cycle_id", chunk)], "eq": [("payment_status", "Paid")]},
                        order_col="id",
                    ):
                        colls_map.setdefault(str(cl["member_id"]), []).append(cl)
        else:
            # Unfiltered whole-week preview: parallel single-pass snapshot (cuts 2.4s -> ~0.9s & avoids 257-UUID URLs)
            with concurrent.futures.ThreadPoolExecutor(max_workers=5) as executor:
                f_grp = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "groups",
                    "*, scheme:schemes(*)",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_mem = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "members",
                    "id, member_code, member_name, phone_number, group_id, status, joined_date",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_cyc = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "loan_cycles",
                    "*, scheme:schemes(*)",
                    {"eq": [("status", "Active")]},
                    "id",
                )
                f_col = executor.submit(
                    _fetch_all_paginated,
                    self.db,
                    "collections",
                    "id, member_id, loan_cycle_id, week_number, payment_date, amount_paid, payment_status",
                    {"eq": [("payment_status", "Paid")]},
                    "id",
                )
                f_ov = executor.submit(load_overrides, self.db)

                active_groups_all = f_grp.result()
                all_members_all = f_mem.result()
                all_cycles_raw = f_cyc.result()
                all_paid_cols = f_col.result()
                overrides = f_ov.result()

            active_groups = [
                g for g in active_groups_all
                if not g.get("start_date") or g["start_date"] <= target_date.isoformat()
            ]
            active_groups.sort(key=lambda g: str(g.get("group_name") or ""))
            group_map = {str(g["id"]): g for g in active_groups}
            active_gids = list(group_map.keys())
            if not active_gids:
                return {
                    "business_week": bw,
                    "target_date": target_date,
                    "week_start_date": w_start,
                    "week_end_date": w_end,
                    "total_active_members": 0,
                    "eligible_members_count": 0,
                    "already_paid_count": 0,
                    "total_expected_amount": Decimal("0.00"),
                    "total_pending_amount": Decimal("0.00"),
                    "total_already_paid_amount": Decimal("0.00"),
                    "groups": [],
                }
            gid_set = set(active_gids)
            active_members = [
                m for m in all_members_all
                if str(m.get("group_id") or "") in gid_set
                and (not m.get("joined_date") or m["joined_date"] <= target_date.isoformat())
            ]
            active_mid_set = {str(m["id"]) for m in active_members}
            all_cycles_raw.sort(key=lambda c: int(c.get("cycle_number") or 0), reverse=True)
            cycle_map = {}
            for c in all_cycles_raw:
                mid = str(c["member_id"])
                if mid in active_mid_set and mid not in cycle_map:
                    c_start = c.get("start_date")
                    if not c_start or c_start <= target_date.isoformat():
                        cycle_map[mid] = c
            active_cid_set = {str(c["id"]) for c in cycle_map.values()}
            colls_map = {}
            for cl in all_paid_cols:
                if str(cl.get("loan_cycle_id") or "") in active_cid_set:
                    colls_map.setdefault(str(cl["member_id"]), []).append(cl)

        # 5. Evaluate eligibility & group breakdown
        group_stats = {
            gid: {
                "group_id": gid,
                "group_name": group_map[gid]["group_name"],
                "location": group_map[gid].get("location"),
                "active_members": 0,
                "pending_members": 0,
                "already_paid_members": 0,
                "weekly_installment": get_effective_weekly_installment(group_map[gid], group_map[gid].get("scheme") or {}, self.db, overrides=overrides),
                "pending_amount": Decimal("0.00"),
                "paid_amount": Decimal("0.00"),
            }
            for gid in active_gids
        }

        total_expected_amount = Decimal("0.00")
        total_pending_amount = Decimal("0.00")
        total_already_paid_amount = Decimal("0.00")
        eligible_count = 0
        already_paid_count = 0

        eligible_members_list: list[dict] = []

        for m in active_members:
            mid = str(m["id"])
            gid = str(m["group_id"])
            group = group_map.get(gid)
            if not group:
                continue

            m_cycle = cycle_map.get(mid)
            if not m_cycle:
                continue
            scheme = (
                m_cycle.get("scheme")
                if isinstance(m_cycle.get("scheme"), dict)
                else None
            ) or group.get("scheme") or {}
            cyc_inst = (
                Decimal(str(m_cycle["weekly_installment"]))
                if m_cycle.get("weekly_installment") is not None
                else None
            )

            c_list = colls_map.get(mid, [])
            tot_c_paid = sum(
                (Decimal(str(c.get("amount_paid") or "0.00")) for c in c_list),
                Decimal("0.00"),
            )
            week_nums = [int(c["week_number"]) for c in c_list if c.get("week_number") is not None]
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=tot_c_paid,
                paid_installment_count=len(c_list),
                existing_week_numbers=week_nums,
                db=self.db,
                effective_weekly_installment=cyc_inst,
                overrides=overrides,
            )

            # Check if member already has a collection recorded in this business week
            paid_this_week = any(
                w_start.isoformat() <= str(c.get("payment_date")) <= w_end.isoformat()
                for c in c_list
            )

            group_stats[gid]["active_members"] += 1
            expected_amt = sched.next_installment_amount
            total_expected_amount += expected_amt

            next_week_num, _wk_warn = assign_chronological_week_number(c_list, target_date.isoformat())

            if paid_this_week or sched.is_fully_paid:
                already_paid_count += 1
                group_stats[gid]["already_paid_members"] += 1
                group_stats[gid]["paid_amount"] += expected_amt
                total_already_paid_amount += expected_amt
            else:
                eligible_count += 1
                group_stats[gid]["pending_members"] += 1
                group_stats[gid]["pending_amount"] += sched.next_installment_amount
                total_pending_amount += sched.next_installment_amount
                eligible_members_list.append({
                    "member_id": str(m["id"]),
                    "member_name": m.get("member_name", ""),
                    "member_code": m.get("member_code"),
                    "group_id": gid,
                    "group_name": group.get("group_name", ""),
                    "location": group.get("location"),
                    "weekly_installment": sched.effective_weekly_installment,
                    "next_installment_amount": sched.next_installment_amount,
                    "remaining_amount": sched.remaining_amount,
                    "is_final_installment": sched.is_final_installment,
                    "next_week_number": next_week_num,
                })

        return {
            "business_week": bw,
            "target_date": target_date,
            "week_start_date": w_start,
            "week_end_date": w_end,
            "total_active_members": len(active_members),
            "eligible_members_count": eligible_count,
            "already_paid_count": already_paid_count,
            "total_expected_amount": total_expected_amount,
            "total_pending_amount": total_pending_amount,
            "total_already_paid_amount": total_already_paid_amount,
            "groups": list(group_stats.values()),
            "eligible_members": eligible_members_list,
        }

    def record_whole_week_collections(self, data: RecordWeekRequest) -> dict:
        """
        One-click atomic recording of collections for the whole business week.
        Protected by _bulk_recording_lock to prevent concurrent race conditions.
        """
        with _bulk_recording_lock:
            return self._record_whole_week_collections_internal(data)

    def _record_whole_week_collections_internal(self, data: RecordWeekRequest) -> dict:
        """Internal implementation of record_whole_week_collections."""
        target_date = data.payment_date or date.today()
        bw = data.business_week if data.business_week is not None else get_business_week(target_date)
        w_start, w_end = get_week_date_range(bw)

        # 1. Fetch active groups
        group_query = (
            self.db.table("groups")
            .select("id, group_code, group_name, location, status, start_date, weekly_installment, scheme:schemes(*)")
            .eq("status", "Active")
        )
        if data.group_ids is not None:
            if not data.group_ids:
                return {
                    "business_week": bw,
                    "payment_date": target_date,
                    "total_recorded": 0,
                    "total_amount": Decimal("0.00"),
                    "skipped_count": 0,
                    "zero_payment_count": 0,
                    "errors": ["No active groups found for the selected filter."],
                }
            group_query = group_query.in_("id", [str(gid) for gid in data.group_ids])
        groups_res = group_query.order("group_name").execute()
        active_groups = groups_res.data or []
        # Scope C: Exclude groups that haven't started yet as of target_date.
        # A group with start_date > target_date is not yet eligible for collection.
        active_groups = [
            g for g in active_groups
            if not g.get("start_date") or g["start_date"] <= target_date.isoformat()
        ]
        group_map = {str(g["id"]): g for g in active_groups}
        active_gids = list(group_map.keys())

        if not active_gids:
            return {
                "business_week": bw,
                "payment_date": target_date,
                "total_recorded": 0,
                "total_amount": Decimal("0.00"),
                "skipped_count": 0,
                "zero_payment_count": 0,
                "errors": ["No active groups found."],
            }

        # 2. Fetch active members (paginated — bypasses PostgREST 1 000-row limit)
        all_members_raw = _fetch_all_paginated(
            self.db,
            "members",
            "id, member_code, member_name, phone_number, group_id, status, joined_date",
            filters={"eq": [("status", "Active")], "in_": [("group_id", active_gids)]},
            order_col="id",
        )
        active_members = [
            m for m in all_members_raw
            if not m.get("joined_date") or m["joined_date"] <= target_date.isoformat()
        ]
        active_mids = [str(m["id"]) for m in active_members]

        # 3. Fetch active loan cycles (paginated by unique `id`)
        all_cycles_raw = (
            _fetch_all_paginated(
                self.db,
                "loan_cycles",
                "*, scheme:schemes(*)",
                filters={"in_": [("member_id", active_mids)], "eq": [("status", "Active")]},
                order_col="id",
                order_desc=False,
            )
            if active_mids
            else []
        )
        all_cycles_raw.sort(key=lambda c: int(c.get("cycle_number") or 0), reverse=True)
        cycle_map = {}
        for c in all_cycles_raw:
            mid = str(c["member_id"])
            if mid not in cycle_map:
                c_start = c.get("start_date")
                if not c_start or c_start <= target_date.isoformat():
                    cycle_map[mid] = c

        active_cids = [str(c["id"]) for c in cycle_map.values()]

        # 4. Fetch paid collections (paginated deterministically by unique `id`)
        colls_map: dict[str, list[dict]] = {}
        if active_cids:
            PAGE_SIZE = 1000
            offset = 0
            while True:
                colls_res = (
                    self.db.table("collections")
                    .select("id, member_id, loan_cycle_id, week_number, payment_date, amount_paid, payment_status")
                    .in_("loan_cycle_id", active_cids)
                    .eq("payment_status", "Paid")
                    .order("id", desc=False)
                    .range(offset, offset + PAGE_SIZE - 1)
                    .execute()
                )
                page = colls_res.data or []
                for cl in page:
                    mid = str(cl["member_id"])
                    colls_map.setdefault(mid, []).append(cl)
                if len(page) < PAGE_SIZE:
                    break
                offset += PAGE_SIZE

        # 5. Resolve default collector & load fresh group installment overrides snapshot once
        collector_id = self._get_or_create_default_collector_id(data.collector_id)
        overrides = load_overrides(self.db)

        # 6. Prepare insert rows
        insert_rows = []
        members_to_complete = []
        skipped_count = 0
        zero_payment_count = 0
        total_amount = Decimal("0.00")
        errors = []

        default_remarks = data.remarks or f"Business Week {bw} bulk collection"

        # Build a normalised member_overrides map: member_id (str) -> Decimal amount.
        # An override of 0 means the member did not pay this week — skip entirely.
        member_overrides: dict[str, Decimal] = {}
        if data.member_overrides:
            for k, v in data.member_overrides.items():
                member_overrides[str(k)] = Decimal(str(v))

        for m in active_members:
            mid = str(m["id"])
            gid = str(m["group_id"])
            group = group_map.get(gid)
            if not group:
                continue

            m_cycle = cycle_map.get(mid)
            if not m_cycle:
                errors.append(f"Member {m.get('member_name', mid)}: No active loan cycle eligible on {target_date.isoformat()}")
                continue
            scheme = (
                m_cycle.get("scheme")
                if isinstance(m_cycle.get("scheme"), dict)
                else None
            ) or group.get("scheme") or {}
            cyc_inst = (
                Decimal(str(m_cycle["weekly_installment"]))
                if m_cycle.get("weekly_installment") is not None
                else None
            )

            cid = str(m_cycle["id"])
            c_list = colls_map.get(mid, [])
            tot_c_paid = sum(
                (Decimal(str(c.get("amount_paid") or "0.00")) for c in c_list),
                Decimal("0.00"),
            )
            week_nums = [int(c["week_number"]) for c in c_list if c.get("week_number") is not None]
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=tot_c_paid,
                paid_installment_count=len(c_list),
                existing_week_numbers=week_nums,
                db=self.db,
                effective_weekly_installment=cyc_inst,
                overrides=overrides,
            )

            # Check duplicate in this business week
            paid_this_week = any(
                w_start.isoformat() <= str(c.get("payment_date")) <= w_end.isoformat()
                for c in c_list
            )
            if paid_this_week or sched.is_fully_paid:
                skipped_count += 1
                continue

            next_week, backdated_no_gap = assign_chronological_week_number(c_list, target_date.isoformat())
            row_remarks = (
                f"{default_remarks} [Backdated entry — no unused chronological week slot available; review week number]"
                if backdated_no_gap
                else default_remarks
            )

            # Default to exact next_installment_amount (e.g. ₹680 on final week, not ₹1,000)
            if mid in member_overrides:
                amount_to_record = member_overrides[mid]
            else:
                amount_to_record = sched.next_installment_amount

            # Zero payment means the member did not pay this week — skip without creating a record.
            if amount_to_record <= Decimal("0.00"):
                zero_payment_count += 1
                continue

            # Strictly prevent overpayment beyond remaining contractual balance
            if amount_to_record > sched.remaining_amount:
                raise HTTPException(
                    status_code=400,
                    detail=(
                        f"Member {m.get('member_name', mid)}: Payment ₹{amount_to_record:,.2f} exceeds "
                        f"remaining contractual balance ₹{sched.remaining_amount:,.2f}."
                    ),
                )

            insert_rows.append({
                "loan_cycle_id": cid,
                "member_id": mid,
                "group_id": gid,
                "collector_id": collector_id,
                "week_number": next_week,
                "payment_date": target_date.isoformat(),
                "amount_paid": float(amount_to_record),
                "payment_status": PaymentStatus.PAID.value,
                "remarks": row_remarks,
            })
            total_amount += amount_to_record

            # Complete ONLY when actual money paid reaches contractual repayment
            if tot_c_paid + amount_to_record >= sched.contractual_repayment:
                members_to_complete.append((mid, cid))

        if not insert_rows:
            # All members were either already paid, completed, or explicitly set to ₹0.
            all_msg = "All active members have already paid for this week."
            if zero_payment_count > 0 and skipped_count == 0:
                all_msg = f"All {zero_payment_count} eligible members had a ₹0 override — no payments recorded."
            return {
                "business_week": bw,
                "payment_date": target_date,
                "total_recorded": 0,
                "total_amount": Decimal("0.00"),
                "skipped_count": skipped_count,
                "zero_payment_count": zero_payment_count,
                "errors": errors or [all_msg],
            }

        # 7. Execute batch inserts with all-or-nothing atomic integrity
        inserted_rows = []
        inserted_ids = []
        try:
            # If total insert rows is within single transaction limit (<= 500 rows), execute as ONE native multi-row insert.
            # In PostgreSQL, a single multi-row INSERT statement is strictly and natively ACID atomic.
            if len(insert_rows) <= 500:
                res = self.db.table("collections").insert(insert_rows).execute()
                if res.data:
                    inserted_rows = res.data
                    inserted_ids = [r["id"] for r in res.data if isinstance(r, dict) and r.get("id")]
                else:
                    raise RuntimeError("Database returned empty response during bulk collections insert.")
            else:
                chunk_size = 100
                for i in range(0, len(insert_rows), chunk_size):
                    chunk = insert_rows[i : i + chunk_size]
                    res = self.db.table("collections").insert(chunk).execute()
                    if res.data:
                        inserted_rows.extend(res.data)
                        inserted_ids.extend([r["id"] for r in res.data if isinstance(r, dict) and r.get("id")])
                    else:
                        raise RuntimeError(f"Database returned empty response for chunk {i // chunk_size + 1}")
        except Exception as e:
            # ATOMIC ROLLBACK: Remove all partially inserted collections if multi-chunk failed
            if inserted_ids:
                logger.error("Rolling back %d partially inserted collections due to error: %s", len(inserted_ids), e)
                try:
                    self.db.table("collections").delete().in_("id", inserted_ids).execute()
                except Exception as rollback_err:
                    logger.critical("Failed to rollback partial collections: %s", rollback_err)
                    raise HTTPException(
                        status_code=500,
                        detail=(
                            f"CRITICAL: Bulk recording failed ({e}), and automatic rollback also failed ({rollback_err}). "
                            f"{len(inserted_ids)} partial records may exist in the database with IDs: {inserted_ids[:5]}. "
                            f"Please contact your administrator immediately."
                        ),
                    )
            raise HTTPException(
                status_code=500,
                detail=f"Bulk recording failed during batch insert: {e}. All {len(inserted_ids)} partial records have been safely rolled back. No payments were saved. Please retry.",
            )

        # 8. Mark completed members & sync affected groups (only for confirmed inserted rows)
        inserted_member_ids = {r.get("member_id") for r in inserted_rows if isinstance(r, dict)}
        completed_gids: set[str] = {
            str(r.get("group_id"))
            for r in inserted_rows
            if isinstance(r, dict) and r.get("member_id") in {m for m, _ in members_to_complete} and r.get("group_id")
        }
        for comp_mid, comp_cid in members_to_complete:
            if comp_mid in inserted_member_ids:
                try:
                    self.db.table("members").update({"status": "Completed"}).eq("id", comp_mid).execute()
                    self.db.table("loan_cycles").update({
                        "status": "Completed",
                        "end_date": target_date.isoformat(),
                    }).eq("id", comp_cid).execute()
                except Exception as comp_err:
                    logger.error(
                        "Failed to mark member %s / cycle %s Completed after whole-week collection: %s",
                        comp_mid, comp_cid, comp_err,
                    )
                    raise HTTPException(
                        status_code=500,
                        detail=f"Whole-week collection recorded, but completion update failed for cycle {comp_cid}: {comp_err}",
                    )

        for gid in sorted(completed_gids):
            sync_group_completion_status(self.db, gid, completion_date=target_date)

        actual_total_amount = sum(
            (Decimal(str(r["amount_paid"])) for r in inserted_rows), Decimal("0.00")
        )

        invalidate_dashboard_cache()

        return {
            "business_week": bw,
            "payment_date": target_date,
            "total_recorded": len(inserted_rows),
            "total_amount": actual_total_amount,
            "skipped_count": skipped_count,
            "zero_payment_count": zero_payment_count,
            "errors": errors,
        }

    def get_early_loan_closure_quote(self, member_id: UUID) -> dict:
        """
        Calculates authoritative early loan closure quote for an active member.
        Determines:
        - Remaining installments (weeks)
        - Exact early closure settlement amount (100% remaining installments, no waiver/discount)
        - Full contextual details for confirmation modal
        """
        # 1. Fetch Member with Group and Scheme
        m_res = (
            self.db.table("members")
            .select("*, group:groups(*, scheme:schemes(*))")
            .eq("id", str(member_id))
            .execute()
        )
        if not m_res.data:
            raise HTTPException(status_code=404, detail="Member not found.")

        member = m_res.data[0]
        group = member.get("group") or {}
        if not group:
            raise HTTPException(status_code=400, detail="Member has no associated group.")

        # 2. Fetch Latest Loan Cycle
        cycle_res = (
            self.db.table("loan_cycles")
            .select("*, scheme:schemes(*)")
            .eq("member_id", str(member_id))
            .order("cycle_number", desc=True)
            .limit(1)
            .execute()
        )
        if not cycle_res.data:
            raise HTTPException(status_code=400, detail="No loan cycle found for this member.")

        loan_cycle = cycle_res.data[0]
        scheme = loan_cycle.get("scheme") or group.get("scheme") or {}
        if not scheme:
            raise HTTPException(status_code=400, detail="Loan scheme configuration not found.")

        total_weeks = int(scheme.get("total_weeks") or 18)
        weekly_installment = get_effective_weekly_installment(group, scheme, self.db)
        # Contractual repayment MUST come from original scheme terms, NEVER group override
        contractual_repayment = get_scheme_weekly_installment(scheme, group) * Decimal(total_weeks)

        # 3. Check Eligibility
        is_eligible = True
        ineligibility_reason = None

        if member.get("status") != "Active":
            is_eligible = False
            ineligibility_reason = f"Member is in '{member.get('status')}' status (must be Active)."
        elif loan_cycle.get("status") != "Active":
            is_eligible = False
            ineligibility_reason = f"Loan cycle is already in '{loan_cycle.get('status')}' status."

        # 4. Fetch all Paid collections for this cycle
        colls_res = (
            self.db.table("collections")
            .select("id, week_number, amount_paid, payment_date, remarks, receipt_code")
            .eq("loan_cycle_id", str(loan_cycle["id"]))
            .eq("payment_status", "Paid")
            .order("week_number", desc=False)
            .execute()
        )
        paid_colls = colls_res.data or []

        # Check if early closure was already recorded
        for c in paid_colls:
            rem = (c.get("remarks") or "").lower()
            if "early loan closure" in rem or "early closure" in rem:
                is_eligible = False
                ineligibility_reason = f"Loan already settled early via Receipt {c.get('receipt_code', '')}."
                break

        total_paid_so_far = sum(
            (Decimal(str(c.get("amount_paid") or "0.00")) for c in paid_colls),
            Decimal("0.00"),
        )
        week_nums = [int(c["week_number"]) for c in paid_colls if c.get("week_number") is not None]
        sched = calculate_repayment_schedule(
            scheme=scheme,
            group=group,
            total_paid_amount=total_paid_so_far,
            paid_installment_count=len(paid_colls),
            existing_week_numbers=week_nums,
            db=self.db,
            effective_weekly_installment=weekly_installment,
        )
        weeks_paid = sched.paid_installment_count
        remaining_weeks = sched.remaining_installments
        remaining_amount = sched.remaining_amount

        if is_eligible and remaining_amount <= Decimal("0.00"):
            is_eligible = False
            ineligibility_reason = "Loan is already 100% repaid."

        return {
            "member_id": member["id"],
            "member_name": member["member_name"],
            "member_code": member.get("member_code"),
            "group_id": group.get("id"),
            "group_name": group.get("group_name", ""),
            "loan_cycle_id": loan_cycle["id"],
            "cycle_number": loan_cycle.get("cycle_number", 1),
            "scheme_id": scheme.get("id"),
            "scheme_name": scheme.get("scheme_name", ""),
            "loan_amount": Decimal(str(scheme.get("loan_amount") or "0.00")),
            "weekly_installment": weekly_installment,
            "total_weeks": total_weeks,
            "weeks_paid": weeks_paid,
            "remaining_weeks": remaining_weeks,
            "contractual_repayment": contractual_repayment,
            "total_paid_so_far": total_paid_so_far,
            "early_closure_amount": remaining_amount,
            "suggested_date": date.today(),
            "is_eligible": is_eligible,
            "ineligibility_reason": ineligibility_reason,
        }

    def record_early_loan_closure(
        self,
        member_id: UUID,
        settlement_date: Optional[date] = None,
        collector_id: Optional[UUID] = None,
        remarks: Optional[str] = None,
    ) -> dict:
        """
        Records an atomic early loan closure for an active member.
        - Calculates remaining scheduled installments (100% balance, no discount/waiver)
        - Creates a single settlement receipt in collections table credited on actual payment date
        - Updates member status to 'Completed' and loan_cycle status to 'Completed'
        - Thread-safe via _bulk_recording_lock and database-level row locks
        - Idempotent: safe against network timeouts and retry requests
        - Attempts native PostgreSQL RPC transaction (Migration 009) first;
          falls back to hardened service-layer rollback with two-way compensation
        """
        target_date = settlement_date or date.today()
        if target_date > date.today():
            raise HTTPException(
                status_code=400,
                detail="Settlement payment date cannot be in the future.",
            )

        with _bulk_recording_lock:
            # 1. Idempotency Guard (Network Timeout / Retry Handling)
            # If the client timed out while waiting for a previous request that succeeded,
            # return the existing settlement receipt instead of failing or creating duplicates.
            try:
                existing_res = (
                    self.db.table("collections")
                    .select("*, member:members(status, member_name, member_code, group_id, group:groups(group_name, weekly_installment, scheme:schemes(total_weeks, weekly_installment, loan_amount))), loan_cycle:loan_cycles(cycle_number, status)")
                    .eq("member_id", str(member_id))
                    .eq("payment_status", "Paid")
                    .ilike("remarks", "%early%closure%")
                    .order("created_at", desc=True)
                    .limit(1)
                    .execute()
                )
                if existing_res.data:
                    existing_coll = existing_res.data[0]
                    mem_info = existing_coll.get("member") or {}
                    cycle_info = existing_coll.get("loan_cycle") or {}
                    if mem_info.get("status") == "Completed" or cycle_info.get("status") == "Completed":
                        grp_info = mem_info.get("group") or {}
                        sch_info = grp_info.get("scheme") or {}
                        tot_wks = int(sch_info.get("total_weeks") or 18)
                        wk_inst = Decimal(str(grp_info.get("weekly_installment") or sch_info.get("weekly_installment") or "760.00"))
                        contractual_rep = get_scheme_weekly_installment(sch_info, grp_info) * tot_wks
                        return {
                            "member_id": member_id,
                            "member_name": mem_info.get("member_name", ""),
                            "member_code": mem_info.get("member_code"),
                            "group_id": mem_info.get("group_id"),
                            "group_name": grp_info.get("group_name", ""),
                            "loan_cycle_id": existing_coll.get("loan_cycle_id"),
                            "cycle_number": cycle_info.get("cycle_number", 1),
                            "settlement_date": date.fromisoformat(existing_coll["payment_date"]) if existing_coll.get("payment_date") else target_date,
                            "weeks_previously_paid": tot_wks,
                            "weeks_settled_by_closure": 0,
                            "total_weeks": tot_wks,
                            "weekly_installment": wk_inst,
                            "total_contractual_amount": contractual_rep,
                            "amount_previously_paid": contractual_rep,
                            "early_closure_amount": Decimal(str(existing_coll.get("amount_paid") or "0")),
                            "final_total_paid": contractual_rep,
                            "outstanding_amount": Decimal("0.00"),
                            "member_status": "Completed",
                            "cycle_status": "Completed",
                            "receipt_id": existing_coll.get("id"),
                            "receipt_code": existing_coll.get("receipt_code"),
                            "remarks": existing_coll.get("remarks"),
                        }
            except Exception as idemp_err:
                logger.debug("Idempotency pre-check skipped: %s", idemp_err)

            # 2. Attempt Native PostgreSQL RPC Transaction (Migration 009)
            try:
                rpc_res = self.db.rpc(
                    "close_loan_early_atomic",
                    {
                        "p_member_id": str(member_id),
                        "p_settlement_date": target_date.isoformat(),
                        "p_collector_id": str(collector_id) if collector_id else None,
                        "p_remarks": remarks.strip() if remarks and remarks.strip() else None,
                    },
                ).execute()
                if rpc_res.data:
                    d = rpc_res.data
                    if d.get("group_id") and d.get("group_status") is None:
                        # Backwards-compat if pre-R5 SQL RPC is still deployed
                        sync_group_completion_status(self.db, d.get("group_id"))
                    invalidate_dashboard_cache()
                    return {
                        "member_id": d.get("member_id"),
                        "member_name": d.get("member_name"),
                        "member_code": d.get("member_code"),
                        "group_id": d.get("group_id"),
                        "group_name": d.get("group_name"),
                        "loan_cycle_id": d.get("loan_cycle_id"),
                        "cycle_number": d.get("cycle_number"),
                        "settlement_date": target_date,
                        "weeks_previously_paid": d.get("weeks_previously_paid"),
                        "weeks_settled_by_closure": d.get("weeks_settled_by_closure"),
                        "total_weeks": d.get("total_weeks"),
                        "weekly_installment": Decimal(str(d.get("weekly_installment") or "0")),
                        "total_contractual_amount": Decimal(str(d.get("total_contractual_amount") or "0")),
                        "amount_previously_paid": Decimal(str(d.get("amount_previously_paid") or "0")),
                        "early_closure_amount": Decimal(str(d.get("early_closure_amount") or "0")),
                        "final_total_paid": Decimal(str(d.get("final_total_paid") or "0")),
                        "outstanding_amount": Decimal("0.00"),
                        "member_status": "Completed",
                        "cycle_status": "Completed",
                        "receipt_id": d.get("receipt_id"),
                        "receipt_code": d.get("receipt_code"),
                        "remarks": d.get("remarks"),
                    }
            except Exception as rpc_err:
                err_msg = str(rpc_err)
                for known_val in ["already 100%", "Member is in", "No active loan cycle", "already settled early", "Settlement payment date cannot be in the future"]:
                    if known_val.lower() in err_msg.lower():
                        raise HTTPException(status_code=400, detail=f"Cannot close loan early: {err_msg}")
                logger.warning("RPC close_loan_early_atomic unavailable; reason: %s", err_msg)

                # Strict check: Never silently fall back in production or if atomic enforcement is enabled
                from app.core.config import get_settings
                settings = get_settings()
                if settings.is_production or getattr(settings, "ENFORCE_ATOMIC_EARLY_CLOSURE", False):
                    raise HTTPException(
                        status_code=500,
                        detail=(
                            f"Early loan closure failed: Database atomic procedure 'close_loan_early_atomic' "
                            f"is unavailable ({err_msg}). Non-transactional fallback is strictly disabled in production. "
                            f"Please verify that Migration 009 has been executed in the Supabase SQL Editor and permissions are granted."
                        ),
                    )

            # 3. Application-Level Fallback Handler
            quote = self.get_early_loan_closure_quote(member_id)
            if not quote["is_eligible"]:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot close loan early: {quote['ineligibility_reason']}",
                )

            resolved_collector_id = self._get_or_create_default_collector_id(collector_id)

            total_weeks = quote["total_weeks"]
            weeks_paid = quote["weeks_paid"]
            remaining_weeks = quote["remaining_weeks"]
            closure_amount = quote["early_closure_amount"]
            starting_week = weeks_paid + 1 if weeks_paid < total_weeks else total_weeks

            default_remarks = (
                f"Early Loan Closure - Settled {remaining_weeks} remaining installments "
                f"(Weeks {starting_week} to {total_weeks}) for Rs. {closure_amount:,.2f} on {target_date.isoformat()}"
            )
            final_remarks = remarks.strip() if remarks and remarks.strip() else default_remarks

            # Insert single settlement collection record
            insert_data = {
                "loan_cycle_id": str(quote["loan_cycle_id"]),
                "member_id": str(member_id),
                "group_id": str(quote["group_id"]),
                "collector_id": resolved_collector_id,
                "week_number": total_weeks,
                "payment_date": target_date.isoformat(),
                "amount_paid": float(closure_amount),
                "payment_status": PaymentStatus.PAID.value,
                "remarks": final_remarks,
            }

            try:
                res = self.db.table("collections").insert(insert_data).execute()
                if not res.data:
                    raise HTTPException(
                        status_code=500,
                        detail="Failed to record settlement collection in database.",
                    )
                new_coll = res.data[0]
            except HTTPException:
                raise
            except Exception as e:
                logger.error("Database insert error during early loan closure: %s", e)
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to record early loan closure collection: {e}",
                )

            # Two-way compensating transaction for member and loan_cycle updates
            member_updated = False
            try:
                self.db.table("members").update({
                    "status": "Completed",
                }).eq("id", str(member_id)).execute()
                member_updated = True

                self.db.table("loan_cycles").update({
                    "status": "Completed",
                    "end_date": target_date.isoformat(),
                }).eq("id", str(quote["loan_cycle_id"])).execute()
            except Exception as e:
                logger.critical(
                    "CRITICAL: Failed to mark member %s or loan cycle %s as Completed. "
                    "Rolling back provisional collection %s. Error: %s",
                    member_id, quote["loan_cycle_id"], new_coll.get("id"), e
                )
                rollback_errors = []
                try:
                    self.db.table("collections").delete().eq("id", str(new_coll["id"])).execute()
                except Exception as rollback_err:
                    rollback_errors.append(f"Failed to delete collection receipt {new_coll.get('id')}: {rollback_err}")

                if member_updated:
                    try:
                        self.db.table("members").update({"status": "Active"}).eq("id", str(member_id)).execute()
                    except Exception as revert_err:
                        rollback_errors.append(f"Failed to revert member {member_id} status to Active: {revert_err}")

                if rollback_errors:
                    logger.critical(
                        "CRITICAL INCONSISTENCY: Rollback failed after early closure error: %s",
                        "; ".join(rollback_errors),
                    )
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to complete member loan lifecycle. Settlement was rolled back: {e}",
                )

            sync_group_completion_status(self.db, quote.get("group_id"))
            invalidate_dashboard_cache()

            return {
                "member_id": quote["member_id"],
                "member_name": quote["member_name"],
                "member_code": quote["member_code"],
                "group_id": quote["group_id"],
                "group_name": quote["group_name"],
                "loan_cycle_id": quote["loan_cycle_id"],
                "cycle_number": quote["cycle_number"],
                "settlement_date": target_date,
                "weeks_previously_paid": weeks_paid,
                "weeks_settled_by_closure": remaining_weeks,
                "total_weeks": total_weeks,
                "weekly_installment": quote["weekly_installment"],
                "total_contractual_amount": quote["contractual_repayment"],
                "amount_previously_paid": quote["total_paid_so_far"],
                "early_closure_amount": closure_amount,
                "final_total_paid": quote["contractual_repayment"],
                "outstanding_amount": Decimal("0.00"),
                "member_status": "Completed",
                "cycle_status": "Completed",
                "receipt_id": new_coll.get("id"),
                "receipt_code": new_coll.get("receipt_code"),
                "remarks": final_remarks,
            }


def get_collection_service(db: Client) -> CollectionService:
    """Dependency provider for CollectionService."""
    return CollectionService(db)
