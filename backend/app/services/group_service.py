import concurrent.futures
import logging
import re
from datetime import date
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_business_week
from app.core.cash_guard import cash_ledger_lock
from app.core.finance_calc import (
    calculate_repayment_schedule,
    get_effective_weekly_installment,
    get_scheme_weekly_installment,
    load_overrides,
    set_group_override,
)
from app.schemas.group import (
    GroupCreate,
    GroupStatus,
    GroupStatusUpdate,
    GroupUpdate,
)
from app.services.dashboard_service import invalidate_dashboard_cache

logger = logging.getLogger(__name__)

# Valid business status transitions per docs/02_BUSINESS_RULES.md (BR-025 to BR-029)
VALID_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "Draft": {"Active", "Closed"},
    "Active": {"Completed", "Closed"},
    "Completed": {"Renewed", "Closed"},
    "Renewed": {"Completed", "Closed"},
    "Closed": set(),  # Terminal state: historical data preserved
}


class GroupService:
    """
    Service layer for Group Management.
    Enforces business logic and interacts with Supabase client.
    """

    def __init__(self, db: Client):
        self.db = db

    def suggest_next_group_name(self, location: str) -> dict:
        """
        Suggests the next running group name for a given location.
        Per BR-002: Group Name = Location + Running Number (e.g. PTM 1, PTM 2).
        Calculates max existing integer N and returns N + 1.
        """
        trimmed_location = location.strip()
        if not trimmed_location:
            raise HTTPException(
                status_code=422,
                detail="Location is required to generate a group name.",
            )

        # Query all existing groups
        response = self.db.table("groups").select("group_name").execute()
        existing_groups = response.data or []

        # Match pattern: ^<location>\s+(\d+)$ (case-insensitive for location matching)
        pattern = re.compile(
            rf"^{re.escape(trimmed_location)}\s+(\d+)$", re.IGNORECASE
        )

        numbers: list[int] = []
        for g in existing_groups:
            name = g.get("group_name", "")
            match = pattern.match(name)
            if match:
                try:
                    numbers.append(int(match.group(1)))
                except ValueError:
                    continue

        next_number = max(numbers) + 1 if numbers else 1
        suggested_name = f"{trimmed_location} {next_number}"

        return {
            "suggested_name": suggested_name,
            "next_number": next_number,
        }

    def get_distinct_locations(self) -> list[str]:
        """
        Returns a sorted list of unique locations currently present in the groups table.
        Used to provide autocomplete suggestions when creating or updating groups.
        """
        try:
            response = self.db.table("groups").select("location").execute()
            rows = response.data or []
        except Exception as e:
            logger.error("Failed to query locations for autocomplete: %s", e)
            return []

        seen: set[str] = set()
        locations: list[str] = []
        for r in rows:
            loc = (r.get("location") or "").strip()
            if loc and loc.lower() not in seen:
                seen.add(loc.lower())
                locations.append(loc)
        return sorted(locations, key=lambda s: s.lower())

    def get_groups(
        self,
        status: Optional[GroupStatus] = None,
        location: Optional[str] = None,
        search: Optional[str] = None,
    ) -> list[dict]:
        """
        Get all groups with joined Scheme data and dynamic calculations
        (paginated by unique `id`, including cumulative `total_collected`).
        Supports filtering by status, location, and name search.
        """
        unfiltered = not status and not location and not search
        counts_map: dict[str, int] = {}
        collected_map: dict[str, Decimal] = {}

        if unfiltered:
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                f_grps = executor.submit(
                    _fetch_all_group_rows,
                    self.db,
                    "groups",
                    "*, scheme:schemes(*)",
                    lambda q: q,
                )
                f_mems = executor.submit(
                    _fetch_all_group_rows,
                    self.db,
                    "members",
                    "id, group_id, status",
                    lambda q: q.eq("status", "Active"),
                )
                f_cols = executor.submit(
                    _fetch_all_group_rows,
                    self.db,
                    "collections",
                    "id, group_id, loan_cycle_id, amount_paid, payment_status",
                    lambda q: q.eq("payment_status", "Paid"),
                )
                f_ov = executor.submit(load_overrides, self.db)

                groups = f_grps.result()
                m_rows = f_mems.result()
                c_rows = f_cols.result()
                overrides = f_ov.result()

            if not groups:
                return groups
            group_ids = [str(g["id"]) for g in groups if g.get("id")]
            for row in m_rows:
                if row.get("status") not in (None, "Active"):
                    continue
                gid = str(row.get("group_id") or "")
                if gid:
                    counts_map[gid] = counts_map.get(gid, 0) + 1
            for row in c_rows:
                if row.get("payment_status") not in (None, "Paid"):
                    continue
                gid = str(row.get("group_id") or "")
                if gid:
                    collected_map[gid] = collected_map.get(gid, Decimal("0.00")) + Decimal(str(row.get("amount_paid") or "0.00"))
        else:
            def _apply_group_filters(q):
                if status:
                    q = q.eq("status", status.value)
                if location:
                    q = q.ilike("location", f"%{location.strip()}%")
                if search:
                    q = q.ilike("group_name", f"%{search.strip()}%")
                return q

            groups = _fetch_all_group_rows(
                self.db,
                "groups",
                "*, scheme:schemes(*)",
                _apply_group_filters,
            )
            if not groups:
                return groups
            overrides = load_overrides(self.db)
            group_ids = [str(g["id"]) for g in groups if g.get("id")]
            c_rows = []
            if group_ids:
                for idx in range(0, len(group_ids), 200):
                    chunk = group_ids[idx : idx + 200]
                    m_rows = _fetch_all_group_rows(
                        self.db,
                        "members",
                        "id, group_id",
                        lambda q, c=chunk: q.in_("group_id", c).eq("status", "Active"),
                    )
                    for row in m_rows:
                        gid = str(row.get("group_id") or "")
                        if gid:
                            counts_map[gid] = counts_map.get(gid, 0) + 1

                    c_chunk = _fetch_all_group_rows(
                        self.db,
                        "collections",
                        "id, group_id, loan_cycle_id, amount_paid, payment_status",
                        lambda q, c=chunk: q.in_("group_id", c).eq("payment_status", "Paid"),
                    )
                    c_rows.extend(c_chunk)
                    for row in c_chunk:
                        if row.get("payment_status") not in (None, "Paid"):
                            continue
                        gid = str(row.get("group_id") or "")
                        if gid:
                            amt = Decimal(str(row.get("amount_paid") or "0.00"))
                            collected_map[gid] = collected_map.get(gid, Decimal("0.00")) + amt

        groups.sort(key=lambda g: (str(g.get("created_at") or ""), str(g.get("id") or "")))

        # Overlay active/current round metadata when group_rounds exists (keeps Round 1 immutable)
        # FAIL CLOSED if a renewed group (current_round_number > 1) cannot load its current round!
        rounds_by_id: dict[str, dict] = {}
        current_round_ids = sorted({str(g["current_round_id"]) for g in groups if g.get("current_round_id")})
        has_renewed = any(int(g.get("current_round_number") or 1) > 1 for g in groups)
        if current_round_ids:
            try:
                for idx in range(0, len(current_round_ids), 200):
                    chunk = current_round_ids[idx : idx + 200]
                    r_rows = _fetch_all_group_rows(
                        self.db,
                        "group_rounds",
                        "id, group_id, round_number, status, scheme_id, weekly_installment, start_date, funding_source, recycled_sub_type, owner_investment_amount, scheme:schemes(*)",
                        lambda q, c=chunk: q.in_("id", c),
                    )
                    for rr in r_rows:
                        if isinstance(rr, dict) and rr.get("id"):
                            rounds_by_id[str(rr["id"])] = rr
            except Exception as e:
                if has_renewed:
                    logger.error("Failed to load current group_rounds metadata for renewed group(s): %s", e)
                    raise HTTPException(
                        status_code=500,
                        detail="Cannot load current round metadata for renewed group(s). Refusing to fall back to Round 1 terms.",
                    )
                logger.debug("group_rounds overlay skipped: %s", e)

        # Compute current_round_collected strictly from collections whose loan_cycle.round_id == group.current_round_id
        current_round_collected_map: dict[str, Decimal] = {}
        if has_renewed and current_round_ids:
            try:
                renewed_gids = [str(g["id"]) for g in groups if int(g.get("current_round_number") or 1) > 1]
                renewed_curr_round_by_gid = {
                    str(g["id"]): str(g.get("current_round_id") or "")
                    for g in groups
                    if int(g.get("current_round_number") or 1) > 1
                }
                curr_cycle_ids_by_gid: dict[str, set[str]] = {}
                for idx in range(0, len(renewed_gids), 200):
                    chunk = renewed_gids[idx : idx + 200]
                    lc_rows = _fetch_all_group_rows(
                        self.db,
                        "loan_cycles",
                        "id, group_id, round_id",
                        lambda q, c=chunk: q.in_("group_id", c),
                    )
                    for lc in lc_rows:
                        gid = str(lc.get("group_id") or "")
                        if gid and str(lc.get("round_id") or "") == renewed_curr_round_by_gid.get(gid):
                            curr_cycle_ids_by_gid.setdefault(gid, set()).add(str(lc["id"]))
                for row in c_rows:
                    if row.get("payment_status") not in (None, "Paid"):
                        continue
                    gid = str(row.get("group_id") or "")
                    if gid in curr_cycle_ids_by_gid:
                        cid = str(row.get("loan_cycle_id") or "")
                        if cid in curr_cycle_ids_by_gid[gid]:
                            current_round_collected_map[gid] = (
                                current_round_collected_map.get(gid, Decimal("0.00"))
                                + Decimal(str(row.get("amount_paid") or "0.00"))
                            )
            except Exception as e:
                logger.error("Failed to compute current_round_collected for renewed group(s): %s", e)
                raise HTTPException(
                    status_code=500,
                    detail="Cannot compute current round collections for renewed group(s).",
                )

        for g in groups:
            gid = str(g.get("id") or "")
            cr_id = str(g.get("current_round_id") or "")
            is_renewed = int(g.get("current_round_number") or 1) > 1
            if cr_id and cr_id in rounds_by_id:
                rnd = rounds_by_id[cr_id]
                g["current_round_number"] = int(rnd.get("round_number") or g.get("current_round_number") or 1)
                if rnd.get("scheme"):
                    g["scheme"] = rnd["scheme"]
                if rnd.get("scheme_id"):
                    g["scheme_id"] = rnd["scheme_id"]
                if rnd.get("start_date"):
                    g["start_date"] = rnd["start_date"]
                if rnd.get("weekly_installment") is not None:
                    g["weekly_installment"] = rnd["weekly_installment"]
                if rnd.get("funding_source"):
                    g["funding_source"] = rnd["funding_source"]
                if rnd.get("recycled_sub_type"):
                    g["recycled_sub_type"] = rnd["recycled_sub_type"]
                if rnd.get("owner_investment_amount") is not None:
                    g["owner_investment_amount"] = rnd["owner_investment_amount"]
            elif is_renewed:
                raise HTTPException(
                    status_code=500,
                    detail=f"Renewed group '{g.get('group_code') or gid}' is missing current round metadata.",
                )
            lifetime = collected_map.get(gid, Decimal("0.00")) if group_ids else Decimal("0.00")
            curr_col = current_round_collected_map.get(gid, Decimal("0.00")) if is_renewed else lifetime
            g["lifetime_collected"] = lifetime
            g["current_round_collected"] = curr_col
            self._enrich_dynamic_fields(
                g,
                member_count=counts_map.get(gid, 0) if group_ids else None,
                total_collected=curr_col,
                overrides=overrides,
            )

        return groups

    def get_group_by_id(self, group_id: UUID) -> dict:
        """
        Get a single group by ID with current-round overlay and separate
        `current_round_collected` vs `lifetime_collected`. Fails closed if a
        renewed group's current round metadata cannot be loaded.
        """
        response = (
            self.db.table("groups")
            .select("*, scheme:schemes(*)")
            .eq("id", str(group_id))
            .execute()
        )
        if not response.data:
            raise HTTPException(status_code=404, detail="Group not found")

        group = response.data[0]
        gid = str(group["id"])
        is_renewed = int(group.get("current_round_number") or 1) > 1
        cr_id = str(group.get("current_round_id") or "")

        if cr_id:
            try:
                r_res = (
                    self.db.table("group_rounds")
                    .select("*, scheme:schemes(*)")
                    .eq("id", cr_id)
                    .limit(1)
                    .execute()
                )
                r_rows = r_res.data if isinstance(getattr(r_res, "data", None), list) else []
                if r_rows and isinstance(r_rows[0], dict):
                    rnd = r_rows[0]
                    group["current_round_number"] = int(rnd.get("round_number") or group.get("current_round_number") or 1)
                    if rnd.get("scheme"):
                        group["scheme"] = rnd["scheme"]
                    if rnd.get("scheme_id"):
                        group["scheme_id"] = rnd["scheme_id"]
                    if rnd.get("start_date"):
                        group["start_date"] = rnd["start_date"]
                    if rnd.get("weekly_installment") is not None:
                        group["weekly_installment"] = rnd["weekly_installment"]
                    if rnd.get("funding_source"):
                        group["funding_source"] = rnd["funding_source"]
                    if rnd.get("recycled_sub_type"):
                        group["recycled_sub_type"] = rnd["recycled_sub_type"]
                    if rnd.get("owner_investment_amount") is not None:
                        group["owner_investment_amount"] = rnd["owner_investment_amount"]
                elif is_renewed:
                    raise HTTPException(status_code=500, detail="Current round metadata missing for renewed group.")
            except HTTPException:
                raise
            except Exception as e:
                if is_renewed:
                    raise HTTPException(status_code=500, detail=f"Failed to load current round metadata for renewed group: {e}")

        c_rows = _fetch_all_group_rows(
            self.db,
            "collections",
            "id, loan_cycle_id, amount_paid, payment_status",
            lambda q: q.eq("group_id", gid).eq("payment_status", "Paid"),
        )
        lifetime = sum(
            (Decimal(str(r.get("amount_paid") or "0.00")) for r in c_rows if r.get("payment_status") in (None, "Paid")),
            Decimal("0.00"),
        )
        curr_col = lifetime
        if is_renewed and cr_id:
            lc_rows = _fetch_all_group_rows(
                self.db,
                "loan_cycles",
                "id, round_id",
                lambda q: q.eq("group_id", gid).eq("round_id", cr_id),
            )
            curr_cids = {str(lc["id"]) for lc in lc_rows if isinstance(lc, dict) and lc.get("id")}
            curr_col = sum(
                (
                    Decimal(str(r.get("amount_paid") or "0.00"))
                    for r in c_rows
                    if r.get("payment_status") in (None, "Paid") and str(r.get("loan_cycle_id") or "") in curr_cids
                ),
                Decimal("0.00"),
            )

        group["lifetime_collected"] = lifetime
        group["current_round_collected"] = curr_col
        overrides = load_overrides(self.db)
        self._enrich_dynamic_fields(group, total_collected=curr_col, overrides=overrides)
        return group

    def create_group(self, data: GroupCreate) -> dict:
        """
        Create a new group in 'Draft' status.
        Enforces:
        - Scheme must exist and must be 'Active' (cannot create group with Inactive scheme).
        - Group name is auto-generated if omitted.
        - Group name must be unique (HTTP 409 on duplicate).
        """
        # 1. Validate Scheme exists and is Active
        scheme_response = (
            self.db.table("schemes")
            .select("*")
            .eq("id", str(data.scheme_id))
            .execute()
        )
        if not scheme_response.data:
            raise HTTPException(status_code=404, detail="Scheme not found")

        scheme = scheme_response.data[0]
        if scheme["status"] != "Active":
            raise HTTPException(
                status_code=400,
                detail="Cannot create a group using an inactive scheme. Only active schemes can be selected for new groups.",
            )

        # 2. Determine Group Name
        if data.group_name:
            group_name = data.group_name.strip()
        else:
            suggestion = self.suggest_next_group_name(data.location)
            group_name = suggestion["suggested_name"]

        # 3. Check Group Name Uniqueness
        existing = (
            self.db.table("groups")
            .select("id")
            .eq("group_name", group_name)
            .execute()
        )
        if existing.data:
            raise HTTPException(
                status_code=409,
                detail=f"A group with the name '{group_name}' already exists.",
            )

        # 4. Insert New Group with requested status (Active by default, or Draft)
        owner_amt = Decimal(str(data.owner_investment_amount or "0.00"))
        desired_status = (
            data.status.value
            if isinstance(data.status, GroupStatus)
            else (data.status or GroupStatus.ACTIVE.value)
        )
        eff_installment = get_effective_weekly_installment(
            {"weekly_installment": data.weekly_installment}, scheme
        )
        insert_data = {
            "location": data.location,
            "scheme_id": str(data.scheme_id),
            "group_name": group_name,
            "start_date": data.start_date.isoformat() if data.start_date else None,
            "funding_source": data.funding_source or "Recycled Collections",
            "recycled_sub_type": data.recycled_sub_type or "Fully Recycled",
            "owner_investment_amount": float(owner_amt),
            "weekly_installment": float(eff_installment),
            "remarks": data.remarks,
            "status": desired_status,
        }

        try:
            response = self.db.table("groups").insert(insert_data).execute()
        except Exception as e:
            err_msg = str(e).lower()
            if "weekly_installment" in err_msg:
                insert_data.pop("weekly_installment", None)
            if "recycled_sub_type" in err_msg or "owner_investment_amount" in err_msg:
                insert_data.pop("recycled_sub_type", None)
                insert_data.pop("owner_investment_amount", None)
                if "funding_source" in err_msg:
                    insert_data.pop("funding_source", None)
                response = self.db.table("groups").insert(insert_data).execute()
            elif "funding_source" in err_msg:
                insert_data.pop("funding_source", None)
                response = self.db.table("groups").insert(insert_data).execute()
            elif "weekly_installment" in err_msg:
                response = self.db.table("groups").insert(insert_data).execute()
            else:
                raise

        if not response.data:
            raise HTTPException(status_code=500, detail="Failed to create group")

        new_group = response.data[0]
        new_group["scheme"] = scheme
        if eff_installment:
            set_group_override(str(new_group["id"]), eff_installment, self.db)
        self._enrich_dynamic_fields(new_group)

        # 5. Automatically create investment entry if extra owner cash was introduced
        self._sync_group_investment(
            group_id=str(new_group["id"]),
            group_name=group_name,
            funding_source=data.funding_source,
            recycled_sub_type=data.recycled_sub_type,
            owner_investment_amount=owner_amt,
            start_date_val=data.start_date,
        )

        invalidate_dashboard_cache()
        return new_group

    def _sync_group_investment(
        self,
        group_id: str,
        group_name: str,
        funding_source: Optional[str],
        recycled_sub_type: Optional[str],
        owner_investment_amount: Optional[Decimal],
        start_date_val: Optional[date],
    ) -> None:
        """
        Synchronizes the linked investments record for a group's CURRENT round only.

        SAFETY (Group Loan Renewal):
        - NEVER overwrites or deletes an investment linked to a prior/Completed round
          (protects historical records such as GRP-0015 ₹11,520 and GRP-0022 ₹8,520).
        - When `current_round_number > 1` or the group is Completed/Closed, generic
          group metadata edits do NOT touch investments — renewal investments are
          created exclusively inside `renew_group_atomic()`.
        """
        owner_amt = Decimal(str(owner_investment_amount or "0.00"))
        fs = funding_source or "Recycled Collections"
        sub_type = recycled_sub_type or "Fully Recycled"

        with cash_ledger_lock:
            # Inspect group's round state; never mutate historical/renewed round investments here
            current_round_id: Optional[str] = None
            try:
                g_meta_res = (
                    self.db.table("groups")
                    .select("status, current_round_id, current_round_number")
                    .eq("id", str(group_id))
                    .execute()
                )
                g_meta_rows = g_meta_res.data if isinstance(getattr(g_meta_res, "data", None), list) else []
                if g_meta_rows and isinstance(g_meta_rows[0], dict):
                    g_meta = g_meta_rows[0]
                    current_round_id = str(g_meta["current_round_id"]) if g_meta.get("current_round_id") else None
                    if int(g_meta.get("current_round_number") or 1) > 1:
                        logger.info("Skipping _sync_group_investment for renewed group %s (managed by renewal RPC).", group_id)
                        return
                    if g_meta.get("status") in ("Completed", "Closed"):
                        logger.info("Skipping _sync_group_investment for %s group %s to protect historical investments.", g_meta.get("status"), group_id)
                        return
            except Exception:
                # Pre-migration / minimal unit-test mocks may not expose current_round_id/current_round_number
                pass

            try:
                q = self.db.table("investments").select("id, round_id").eq("group_id", str(group_id))
                existing = q.execute()
                raw_existing = existing.data if isinstance(getattr(existing, "data", None), list) else []
                if current_round_id:
                    # Strictly scope to the active current round; never touch other rounds
                    existing_data = [
                        r for r in raw_existing
                        if isinstance(r, dict) and (r.get("round_id") is None or str(r.get("round_id")) == current_round_id)
                    ]
                else:
                    existing_data = raw_existing
            except Exception:
                try:
                    existing = self.db.table("investments").select("id").eq("group_id", str(group_id)).execute()
                    existing_data = existing.data if isinstance(getattr(existing, "data", None), list) else []
                except Exception:
                    existing_data = []

            if fs == "Recycled Collections" and sub_type == "Recycled + Owner Investment" and owner_amt > Decimal("0.00"):
                inv_date = start_date_val or date.today()
                if get_business_week(inv_date) == 1 or inv_date <= date(2026, 8, 15):
                    inv_type = "Initial"
                else:
                    inv_type = "Additional"

                inv_payload = {
                    "investment_type": inv_type,
                    "amount": float(owner_amt),
                    "investment_date": inv_date.isoformat(),
                    "description": f"Owner cash added for group {group_name} (Recycled + Owner Investment)",
                    "group_id": str(group_id),
                }

                try:
                    if existing_data:
                        self.db.table("investments").update(inv_payload).eq("id", existing_data[0]["id"]).execute()
                    else:
                        self.db.table("investments").insert(inv_payload).execute()
                except Exception as e:
                    logger.warning("Could not sync investment record for group %s: %s", group_id, e)
            elif fs == "Additional Investment":
                # Additional Investment group: calculate net capital from active members and group scheme
                try:
                    g_res = (
                        self.db.table("groups")
                        .select("scheme:schemes(loan_amount, note_cost), members(id, status)")
                        .eq("id", str(group_id))
                        .execute()
                    )
                    g_data = g_res.data[0] if (g_res and g_res.data) else {}
                    scheme = g_data.get("scheme") or {}
                    la = Decimal(str(scheme.get("loan_amount") or "10000.00"))
                    nc = Decimal(str(scheme.get("note_cost") or "100.00"))
                    net_given = la - nc
                    mems = [m for m in (g_data.get("members") or []) if m.get("status") != "Closed"]
                    amt = net_given * Decimal(len(mems))
                except Exception:
                    amt = Decimal("0.00")

                if amt > Decimal("0.00"):
                    inv_date = start_date_val or date.today()
                    inv_payload = {
                        "investment_type": "Additional",
                        "amount": float(amt),
                        "investment_date": inv_date.isoformat(),
                        "description": f"Capital deployed for group {group_name} (Additional Investment)",
                        "group_id": str(group_id),
                    }
                    try:
                        if not existing_data:
                            self.db.table("investments").insert(inv_payload).execute()
                    except Exception as e:
                        logger.warning("Could not sync investment record for additional group %s: %s", group_id, e)
            else:
                if existing_data:
                    try:
                        self.db.table("investments").delete().eq("id", existing_data[0]["id"]).execute()
                    except Exception as e:
                        logger.warning("Could not remove linked investment for group %s: %s", group_id, e)

    def _resolve_active_round_context(self, group: dict) -> tuple[Optional[str], Optional[dict], Optional[Decimal], Optional[date]]:
        """
        Resolves (round_id, scheme, effective_weekly_installment, start_date) from
        the group's current active round when group_rounds metadata exists.
        Fails closed (HTTP 500) if a renewed group (current_round_number > 1) is
        missing its current round record.
        """
        curr_round_id = str(group["current_round_id"]) if group.get("current_round_id") else None
        is_renewed = int(group.get("current_round_number") or 1) > 1
        scheme = group.get("scheme")
        eff_inst = (
            Decimal(str(group["weekly_installment"]))
            if group.get("weekly_installment") is not None
            else (Decimal(str(scheme["weekly_installment"])) if scheme and scheme.get("weekly_installment") is not None else None)
        )
        raw_start = group.get("start_date")
        start_d = date.fromisoformat(str(raw_start)[:10]) if raw_start else None

        if curr_round_id:
            try:
                r_res = (
                    self.db.table("group_rounds")
                    .select("id, round_number, status, scheme_id, weekly_installment, start_date, scheme:schemes(*)")
                    .eq("id", curr_round_id)
                    .limit(1)
                    .execute()
                )
                r_rows = r_res.data if isinstance(getattr(r_res, "data", None), list) else []
                if r_rows and isinstance(r_rows[0], dict):
                    rnd = r_rows[0]
                    if rnd.get("scheme"):
                        scheme = rnd["scheme"]
                    if rnd.get("weekly_installment") is not None:
                        eff_inst = Decimal(str(rnd["weekly_installment"]))
                    if rnd.get("start_date"):
                        start_d = date.fromisoformat(str(rnd["start_date"])[:10])
                elif is_renewed:
                    raise HTTPException(status_code=500, detail="Current round metadata missing for renewed group.")
            except HTTPException:
                raise
            except Exception as e:
                if is_renewed:
                    raise HTTPException(status_code=500, detail=f"Failed to load current round metadata for renewed group: {e}")
        elif is_renewed:
            raise HTTPException(status_code=500, detail="Renewed group is missing current_round_id.")

        return curr_round_id, scheme, eff_inst, start_d

    def _sync_current_round_record(
        self,
        group: dict,
        updates: dict,
        sync_active_cycle_installment: bool = False,
    ) -> None:
        """
        Explicitly synchronizes Draft / Active current round metadata (and active
        cycle weekly_installment when overridden). NEVER mutates Completed/Closed
        rounds or Round 1 rows of renewed groups.
        """
        curr_rid = str(group.get("current_round_id") or "")
        if not curr_rid:
            return
        rnd_payload: dict = {}
        for k in ("status", "start_date", "weekly_installment", "funding_source", "recycled_sub_type", "owner_investment_amount"):
            if k in updates and updates[k] is not None:
                rnd_payload[k] = updates[k]
        if not rnd_payload:
            return
        try:
            r_res = (
                self.db.table("group_rounds")
                .select("id, round_number, status")
                .eq("id", curr_rid)
                .limit(1)
                .execute()
            )
            r_rows = r_res.data if isinstance(getattr(r_res, "data", None), list) else []
            if not r_rows or not isinstance(r_rows[0], dict):
                return
            rnd_row = r_rows[0]
            if rnd_row.get("status") in ("Completed", "Closed"):
                return
            self.db.table("group_rounds").update(rnd_payload).eq("id", curr_rid).execute()
            if sync_active_cycle_installment and "weekly_installment" in rnd_payload:
                self.db.table("loan_cycles").update(
                    {"weekly_installment": float(rnd_payload["weekly_installment"])}
                ).eq("group_id", str(group["id"])).eq("round_id", curr_rid).eq("status", "Active").execute()
        except Exception as e:
            logger.error("Failed to synchronize current group_rounds %s: %s", curr_rid, e)
            if int(group.get("current_round_number") or 1) > 1:
                raise HTTPException(
                    status_code=500,
                    detail=f"Failed to synchronize active round metadata: {e}",
                )

    def _ensure_active_members_have_cycles(self, group_id: str, group: dict) -> None:
        """
        Self-healing check: If this group is Active, ensures every Active member
        has a loan cycle and loan transaction for the CURRENT round.
        """
        if group.get("status") != "Active":
            return

        with cash_ledger_lock:
            curr_round_id, scheme, eff_inst, resolved_start = self._resolve_active_round_context(group)
            if not scheme:
                return

            try:
                m_res = (
                    self.db.table("members")
                    .select("id, member_name, customer_id, joined_week, joined_date")
                    .eq("group_id", str(group_id))
                    .eq("status", "Active")
                    .execute()
                )
                active_members = m_res.data or []
                if not active_members:
                    return

                c_res = self.db.table("loan_cycles").select("member_id, round_id, status").eq("group_id", str(group_id)).execute()
                if curr_round_id:
                    cycled_mids = {
                        str(r["member_id"])
                        for r in (c_res.data or [])
                        if str(r.get("round_id") or "") == curr_round_id or r.get("status") == "Active"
                    }
                else:
                    cycled_mids = {str(r["member_id"]) for r in (c_res.data or [])}

                loan_amount = Decimal(str(scheme["loan_amount"]))
                note_cost = Decimal(str(scheme.get("note_cost", "0.00")))
                cash_given = loan_amount - note_cost
                start_d = resolved_start or date.today()
                cycle_inst = eff_inst if eff_inst is not None else Decimal(str(scheme.get("weekly_installment") or "0.00"))

                for m in active_members:
                    mid = str(m["id"])
                    if mid not in cycled_mids:
                        logger.info("Auto-healing missing loan cycle for member %s in group %s", mid, group_id)
                        c_insert = {
                            "member_id": mid,
                            "group_id": str(group_id),
                            "scheme_id": scheme["id"],
                            "cycle_number": 1,
                            "start_date": start_d.isoformat(),
                            "status": "Active",
                        }
                        if curr_round_id:
                            c_insert["round_id"] = curr_round_id
                        if m.get("customer_id"):
                            c_insert["customer_id"] = m["customer_id"]
                        if cycle_inst > Decimal("0.00"):
                            c_insert["weekly_installment"] = float(cycle_inst)
                        c_insert["joined_week"] = int(m.get("joined_week") or 1)
                        c_insert["joined_date"] = str(m.get("joined_date") or start_d.isoformat())[:10]

                        c_res_new = self.db.table("loan_cycles").insert(c_insert).execute()
                        if c_res_new.data:
                            new_cycle_id = c_res_new.data[0]["id"]
                            tx_insert = {
                                "loan_cycle_id": new_cycle_id,
                                "member_id": mid,
                                "loan_amount": float(loan_amount),
                                "note_cost": float(note_cost),
                                "cash_given": float(cash_given),
                                "disbursement_date": start_d.isoformat(),
                            }
                            self.db.table("loan_transactions").insert(tx_insert).execute()
                            cycled_mids.add(mid)
            except Exception as e:
                logger.warning("Error during active members loan cycle reconciliation: %s", e)

    def update_group(self, group_id: UUID, data: GroupUpdate) -> dict:
        """
        Update group metadata (group_name, location, start_date, remarks).
        Per business rules, scheme_id is immutable.
        """
        # Ensure group exists
        current_group = self.get_group_by_id(group_id)

        update_dict = data.model_dump(exclude_unset=True)
        if not update_dict:
            return current_group

        # If group_name is being modified, verify uniqueness
        if "group_name" in update_dict and update_dict["group_name"] != current_group["group_name"]:
            new_name = update_dict["group_name"].strip()
            existing = (
                self.db.table("groups")
                .select("id")
                .eq("group_name", new_name)
                .execute()
            )
            if existing.data and str(existing.data[0]["id"]) != str(group_id):
                raise HTTPException(
                    status_code=409,
                    detail=f"A group with the name '{new_name}' already exists.",
                )
            update_dict["group_name"] = new_name

        if "start_date" in update_dict and update_dict["start_date"] is not None:
            update_dict["start_date"] = update_dict["start_date"].isoformat()

        if "owner_investment_amount" in update_dict and update_dict["owner_investment_amount"] is not None:
            update_dict["owner_investment_amount"] = float(update_dict["owner_investment_amount"])

        eff_installment_override = None
        if "weekly_installment" in update_dict and update_dict["weekly_installment"] is not None:
            eff_installment_override = Decimal(str(update_dict["weekly_installment"]))
            set_group_override(str(group_id), eff_installment_override, self.db)
            update_dict["weekly_installment"] = float(eff_installment_override)

        try:
            response = (
                self.db.table("groups")
                .update(update_dict)
                .eq("id", str(group_id))
                .execute()
            )
        except Exception as e:
            err_msg = str(e).lower()
            if "weekly_installment" in err_msg:
                update_dict.pop("weekly_installment", None)
            if "recycled_sub_type" in err_msg or "owner_investment_amount" in err_msg or "funding_source" in err_msg:
                update_dict.pop("recycled_sub_type", None)
                update_dict.pop("owner_investment_amount", None)
                update_dict.pop("funding_source", None)
            if not update_dict:
                current_group["weekly_installment"] = eff_installment_override or current_group.get("weekly_installment")
                return current_group
            response = (
                self.db.table("groups")
                .update(update_dict)
                .eq("id", str(group_id))
                .execute()
            )

        if not response.data:
            raise HTTPException(status_code=500, detail="Failed to update group")

        updated_group = response.data[0]
        updated_group["scheme"] = current_group.get("scheme")
        if current_group.get("current_round_id") and not updated_group.get("current_round_id"):
            updated_group["current_round_id"] = current_group["current_round_id"]
        if current_group.get("current_round_number") is not None and updated_group.get("current_round_number") is None:
            updated_group["current_round_number"] = current_group["current_round_number"]

        # Synchronize Draft/Active current round metadata (never touches Completed/Closed rounds!)
        self._sync_current_round_record(
            updated_group,
            update_dict,
            sync_active_cycle_installment=("weekly_installment" in update_dict and eff_installment_override is not None),
        )

        self._enrich_dynamic_fields(updated_group)
        if eff_installment_override:
            updated_group["weekly_installment"] = eff_installment_override

        # Sync linked investment record
        s_date_str = updated_group.get("start_date")
        s_date = date.fromisoformat(str(s_date_str)[:10]) if s_date_str else None
        self._sync_group_investment(
            group_id=str(group_id),
            group_name=updated_group.get("group_name", current_group["group_name"]),
            funding_source=updated_group.get("funding_source"),
            recycled_sub_type=updated_group.get("recycled_sub_type"),
            owner_investment_amount=Decimal(str(updated_group.get("owner_investment_amount") or "0.00")),
            start_date_val=s_date,
        )
        self._ensure_active_members_have_cycles(str(group_id), updated_group)

        invalidate_dashboard_cache()
        return updated_group

    def update_group_status(self, group_id: UUID, data: GroupStatusUpdate) -> dict:
        """
        Update group status following allowed lifecycle transitions.
        Preserves historical data on closure.

        Draft -> Active transition (BR-026):
        When a Draft group is activated, the system automatically creates Loan Cycles
        and Loan Transactions for every existing Active member that does not already
        have a loan cycle.  This ensures no member is left without a disbursement
        record after activation, which would cause "No active loan cycle found" errors
        when the collector tries to record their first payment.
        """
        current_group = self.get_group_by_id(group_id)
        current_status = current_group["status"]
        new_status = data.status.value

        if current_status == new_status:
            return current_group

        allowed_transitions = VALID_STATUS_TRANSITIONS.get(current_status, set())
        if new_status not in allowed_transitions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid status transition from '{current_status}' to '{new_status}'.",
            )

        with cash_ledger_lock:
            response = (
                self.db.table("groups")
                .update({"status": new_status})
                .eq("id", str(group_id))
                .execute()
            )
            if not response.data:
                raise HTTPException(status_code=500, detail="Failed to update group status")

            updated_group = response.data[0]
            updated_group["scheme"] = current_group.get("scheme")
            if current_group.get("current_round_id") and not updated_group.get("current_round_id"):
                updated_group["current_round_id"] = current_group["current_round_id"]
            if current_group.get("current_round_number") is not None and updated_group.get("current_round_number") is None:
                updated_group["current_round_number"] = current_group["current_round_number"]

            # On Draft -> Active: synchronize current round record & disburse loans
            if current_status == "Draft" and new_status == "Active":
                self._sync_current_round_record(
                    updated_group,
                    {
                        "status": "Active",
                        "start_date": updated_group.get("start_date") or current_group.get("start_date") or date.today().isoformat(),
                        "weekly_installment": float(current_group["weekly_installment"]) if current_group.get("weekly_installment") is not None else None,
                    },
                    sync_active_cycle_installment=False,
                )
                self._disburse_loans_for_draft_members(group_id, {**current_group, **updated_group, "scheme": current_group.get("scheme")})

        self._enrich_dynamic_fields(updated_group)
        invalidate_dashboard_cache()
        return updated_group

    def _disburse_loans_for_draft_members(
        self, group_id: UUID, group: dict
    ) -> None:
        """
        Called during Draft -> Active transition.

        For every Active member in this group that does NOT yet have a loan cycle,
        creates:
          - loan_cycles row  (cycle_number=1, round_id, weekly_installment, status=Active)
          - loan_transactions row  (loan_amount, note_cost, cash_given per scheme)

        Members who already have a cycle (e.g. group was partially activated
        before) are skipped to preserve idempotency.

        ACCOUNTING: This creates the Cash Out (disbursement) records that correspond
        to the loan being handed to each member.  No Cash In records are created
        here.  The collector must record payment collections separately.
        """
        with cash_ledger_lock:
            curr_round_id, scheme, eff_inst, resolved_start = self._resolve_active_round_context(group)
            if not scheme:
                logger.warning(
                    "Group %s has no scheme; skipping loan disbursement on activation.", group_id
                )
                return

            loan_amount = Decimal(str(scheme["loan_amount"]))
            note_cost = Decimal(str(scheme.get("note_cost", "0.00")))
            cash_given = loan_amount - note_cost
            disbursement_date = resolved_start or date.today()
            cycle_inst = eff_inst if eff_inst is not None else Decimal(str(scheme.get("weekly_installment") or "0.00"))

            # Fetch all Active members of this group
            members_res = (
                self.db.table("members")
                .select("id, member_name, customer_id, joined_week, joined_date")
                .eq("group_id", str(group_id))
                .eq("status", "Active")
                .execute()
            )
            members = members_res.data or []
            if not members:
                return

            # Fetch existing loan cycles for this group to avoid double-disbursement
            existing_cycles_res = (
                self.db.table("loan_cycles")
                .select("member_id")
                .eq("group_id", str(group_id))
                .execute()
            )
            already_cycled = {
                str(row["member_id"]) for row in (existing_cycles_res.data or [])
            }

            for member in members:
                member_id = str(member["id"])
                if member_id in already_cycled:
                    logger.info(
                        "Member %s already has a loan cycle; skipping on group activation.",
                        member_id,
                    )
                    continue

                # Create Loan Cycle with current round & effective installment metadata
                cycle_insert = {
                    "member_id": member_id,
                    "group_id": str(group_id),
                    "scheme_id": scheme["id"],
                    "cycle_number": 1,
                    "start_date": disbursement_date.isoformat(),
                    "status": "Active",
                }
                if curr_round_id:
                    cycle_insert["round_id"] = curr_round_id
                if member.get("customer_id"):
                    cycle_insert["customer_id"] = member["customer_id"]
                if cycle_inst > Decimal("0.00"):
                    cycle_insert["weekly_installment"] = float(cycle_inst)
                cycle_insert["joined_week"] = int(member.get("joined_week") or 1)
                cycle_insert["joined_date"] = str(member.get("joined_date") or disbursement_date.isoformat())[:10]

                cycle_res = self.db.table("loan_cycles").insert(cycle_insert).execute()
                if not cycle_res.data:
                    logger.error(
                        "Failed to create loan cycle for member %s during group activation.",
                        member_id,
                    )
                    continue

                cycle = cycle_res.data[0]

                # Create Loan Transaction (Cash Out - Immutable)
                tx_insert = {
                    "loan_cycle_id": cycle["id"],
                    "member_id": member_id,
                    "loan_amount": float(loan_amount),
                    "note_cost": float(note_cost),
                    "cash_given": float(cash_given),
                    "disbursement_date": disbursement_date.isoformat(),
                    "remarks": f"Loan disbursement on group activation for {member.get('member_name', '')}",
                }
                tx_res = (
                    self.db.table("loan_transactions").insert(tx_insert).execute()
                )
                if not tx_res.data:
                    logger.error(
                        "Failed to create loan transaction for member %s during group activation.",
                        member_id,
                    )

    def _enrich_dynamic_fields(
        self,
        group: dict,
        member_count: Optional[int] = None,
        total_collected: Optional[Decimal] = None,
        overrides: Optional[dict[str, Decimal]] = None,
    ) -> None:
        """
        Calculates dynamic values (member_count, total_group_amount, total_collected).
        Per BR-004: Total Group Amount = Scheme loan amount × active member count.
        NEVER stored in DB table.
        """
        if member_count is not None:
            group["member_count"] = member_count
        elif "id" in group and group["id"]:
            try:
                m_rows = _fetch_all_group_rows(
                    self.db,
                    "members",
                    "id",
                    lambda q: q.eq("group_id", str(group["id"])).eq("status", "Active"),
                )
                group["member_count"] = len(m_rows)
            except Exception as e:
                logger.error(
                    "Failed to query active members for group %s: %s",
                    group.get("id"),
                    e,
                )
                raise HTTPException(status_code=500, detail=f"Database error loading active member count: {e}")
        else:
            group["member_count"] = group.get("member_count", 0) or 0

        if total_collected is not None:
            group["total_collected"] = total_collected
        elif "total_collected" not in group:
            group["total_collected"] = Decimal("0.00")

        member_cnt = group["member_count"]

        scheme = group.get("scheme")
        if scheme and "loan_amount" in scheme and member_cnt > 0:
            loan_amount = Decimal(str(scheme["loan_amount"]))
            group["total_group_amount"] = loan_amount * member_cnt
        else:
            group["total_group_amount"] = Decimal("0.00")

        if not group.get("funding_source"):
            group["funding_source"] = "Recycled Collections"

        if not group.get("recycled_sub_type"):
            group["recycled_sub_type"] = "Fully Recycled"

        if group.get("owner_investment_amount") is None:
            group["owner_investment_amount"] = Decimal("0.00")
        else:
            group["owner_investment_amount"] = Decimal(str(group["owner_investment_amount"]))

        group["weekly_installment"] = get_effective_weekly_installment(group, scheme, self.db, overrides=overrides)
        if scheme:
            sched = calculate_repayment_schedule(
                scheme=scheme,
                group=group,
                total_paid_amount=Decimal("0.00"),
                paid_installment_count=0,
                db=self.db,
                overrides=overrides,
            )
            group["scheme_weekly_installment"] = sched.scheme_weekly_installment
            group["contractual_repayment"] = sched.contractual_repayment
            group["scheduled_total_weeks"] = sched.scheduled_total_weeks
            group["final_installment_amount"] = sched.final_installment_amount
        else:
            group["scheme_weekly_installment"] = get_scheme_weekly_installment(scheme, group)


def _fetch_all_group_rows(db: Client, table_name: str, select: str, apply_filters) -> list[dict]:
    """Deterministic paginated read helper to avoid PostgREST 1,000-row truncation."""
    rows: list[dict] = []
    page_size = 1000
    offset = 0
    while True:
        query = apply_filters(db.table(table_name).select(select))
        res = query.order("id", desc=False).range(offset, offset + page_size - 1).execute()
        page = res.data or []
        if not isinstance(page, list):
            break
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += page_size
    return rows


def sync_group_completion_status(
    db: Client,
    group_id: Optional[str | UUID],
    completion_date: Optional[date] = None,
) -> dict:
    """
    Single authoritative Requirement 5 group lifecycle synchronizer.

    Rules:
    - Strictly preserves intentional Draft, Closed, and Renewed group statuses.
    - Never auto-completes empty groups (0 members or 0 loan cycles).
    - Uses R6 contractual repayment (scheme.weekly_installment × scheme.total_weeks)
      minus actual Paid collections — NEVER week counts or override installments.
    - Inspects ALL loan cycles belonging to the group OR its members, so an older
      unpaid historical cycle is NEVER silently ignored when a newer cycle exists.
    - A Closed member/cycle status alone NEVER disregards unpaid money; genuine
      early closure with ₹0.00 remaining contractual balance counts as settled.
    - Missing cycles, missing scheme config, or ambiguous statuses prevent
      automatic completion and are returned/logged in `flagged_issues`.
    - Active -> Completed ONLY when every relevant obligation has ₹0.00 remaining.
    - Completed -> Active if a payment reversal reopens any obligation (> ₹0.00).

    Note: In multi-worker production deployments, Python callers alone cannot
    provide cross-process atomicity. Draft Migration 009 mirrors this exact
    check inside `close_loan_early_atomic` under PostgreSQL row locks.
    """
    gid = str(group_id) if group_id else ""
    result = {
        "group_id": gid,
        "previous_status": None,
        "new_status": None,
        "changed": False,
        "flagged_issues": [],
    }
    if not gid:
        return result

    try:
        g_res = (
            db.table("groups")
            .select("*, scheme:schemes(id, loan_amount, weekly_installment, total_weeks)")
            .eq("id", gid)
            .execute()
        )
        g_rows = g_res.data if isinstance(getattr(g_res, "data", None), list) else []
        if not g_rows or not isinstance(g_rows[0], dict):
            return result
        group = g_rows[0]
        current_status = group.get("status")
        result["previous_status"] = current_status
        result["new_status"] = current_status

        # Preserve intentional Draft, Closed, and Renewed statuses strictly.
        if current_status not in ("Active", "Completed"):
            return result

        # Fetch all members belonging to this group
        m_res = (
            db.table("members")
            .select("id, member_code, status, group_id")
            .eq("group_id", gid)
            .execute()
        )
        members = m_res.data if isinstance(getattr(m_res, "data", None), list) else []
        if not members:
            if current_status == "Active":
                result["flagged_issues"].append("empty_group")
            return result

        member_ids = [str(m["id"]) for m in members if m.get("id") is not None]
        # Wait: keep full set for identifying truly ambiguous strings, while requiring
        # terminal statuses ('Completed', 'Closed') for Active -> Completed transitions.
        terminal_statuses = {"Completed", "Closed"}
        allowed_member_statuses = {"Active", "Completed", "Closed"}
        allowed_cycle_statuses = {"Active", "Completed", "Closed"}
        non_terminal_members: list[str] = []

        for m in members:
            m_status = m.get("status")
            if m_status not in allowed_member_statuses:
                result["flagged_issues"].append(f"ambiguous_member_status:{m.get('id')}:{m_status}")
            elif m_status not in terminal_statuses:
                non_terminal_members.append(str(m.get("id") or ""))

        # Fetch ALL loan cycles linked to this group OR to any member in this group
        # (ensures older unpaid historical cycles and renewals are NEVER ignored).
        c_by_grp_res = (
            db.table("loan_cycles")
            .select("id, member_id, group_id, scheme_id, cycle_number, status, scheme:schemes(id, loan_amount, weekly_installment, total_weeks)")
            .eq("group_id", gid)
            .execute()
        )
        c_by_grp = c_by_grp_res.data if isinstance(getattr(c_by_grp_res, "data", None), list) else []

        c_by_mem: list[dict] = []
        if member_ids:
            c_by_mem_res = (
                db.table("loan_cycles")
                .select("id, member_id, group_id, scheme_id, cycle_number, status, scheme:schemes(id, loan_amount, weekly_installment, total_weeks)")
                .in_("member_id", member_ids)
                .execute()
            )
            c_by_mem = c_by_mem_res.data if isinstance(getattr(c_by_mem_res, "data", None), list) else []

        cycles_map: dict[str, dict] = {}
        for c in c_by_grp + c_by_mem:
            if isinstance(c, dict) and c.get("id") is not None:
                cycles_map[str(c["id"])] = c
        all_cycles = list(cycles_map.values())

        if not all_cycles:
            if current_status == "Active":
                result["flagged_issues"].append("no_loan_cycles")
            return result

        cycled_member_ids = {str(c.get("member_id") or "") for c in all_cycles}
        for mid in member_ids:
            if mid not in cycled_member_ids:
                result["flagged_issues"].append(f"missing_loan_cycle:{mid}")

        member_status_map = {str(m["id"]): m.get("status") for m in members if m.get("id") is not None}

        # Fetch ALL Paid collections for all relevant cycles (paginated)
        cycle_ids = list(cycles_map.keys())
        paid_rows = _fetch_all_group_rows(
            db,
            "collections",
            "id, loan_cycle_id, amount_paid, week_number, payment_status",
            lambda q: q.in_("loan_cycle_id", cycle_ids).eq("payment_status", "Paid"),
        )
        paid_by_cycle: dict[str, tuple[Decimal, int, list[int]]] = {}
        for row in paid_rows:
            if row.get("payment_status") is not None and row.get("payment_status") != "Paid":
                continue
            cid = str(row.get("loan_cycle_id") or "")
            if cid not in cycles_map:
                continue
            prev_amt, prev_cnt, prev_wks = paid_by_cycle.get(cid, (Decimal("0.00"), 0, []))
            amt = Decimal(str(row.get("amount_paid") or "0.00"))
            wks = list(prev_wks)
            if row.get("week_number") is not None:
                wks.append(int(row["week_number"]))
            paid_by_cycle[cid] = (prev_amt + amt, prev_cnt + 1, wks)

        owing_cycles: list[str] = []
        non_terminal_cycles: list[str] = []
        for cid, cycle in cycles_map.items():
            c_status = cycle.get("status")
            if c_status not in allowed_cycle_statuses:
                result["flagged_issues"].append(f"ambiguous_cycle_status:{cid}:{c_status}")
                continue
            if c_status not in terminal_statuses:
                non_terminal_cycles.append(cid)
            c_scheme = cycle.get("scheme") or group.get("scheme")
            if not c_scheme or not c_scheme.get("total_weeks") or not c_scheme.get("weekly_installment"):
                result["flagged_issues"].append(f"missing_scheme:{cid}")
                continue

            tot_paid, paid_cnt, wk_nums = paid_by_cycle.get(cid, (Decimal("0.00"), 0, []))
            sched = calculate_repayment_schedule(
                scheme=c_scheme,
                group=group,
                total_paid_amount=tot_paid,
                paid_installment_count=paid_cnt,
                existing_week_numbers=wk_nums,
                db=db,
            )
            if sched.remaining_amount > Decimal("0.00"):
                owing_cycles.append(cid)
                m_stat = member_status_map.get(str(cycle.get("member_id") or ""))
                if m_stat == "Closed" or c_status == "Closed":
                    result["flagged_issues"].append(
                        f"closed_with_unpaid_balance:{cid}:{sched.remaining_amount}"
                    )

        target_status = current_status
        if (
            current_status == "Active"
            and not result["flagged_issues"]
            and not owing_cycles
            and not non_terminal_members
            and not non_terminal_cycles
        ):
            target_status = "Completed"
        elif current_status == "Active" and not owing_cycles and (non_terminal_members or non_terminal_cycles):
            # Matches Migration 009: never auto-complete while any member or cycle remains Active
            for mid in non_terminal_members:
                result["flagged_issues"].append(f"active_member_not_completed:{mid}")
            for cid in non_terminal_cycles:
                result["flagged_issues"].append(f"active_cycle_not_completed:{cid}")
        elif current_status == "Completed" and owing_cycles:
            target_status = "Active"

        if target_status != current_status:
            upd_res = (
                db.table("groups")
                .update({"status": target_status})
                .eq("id", gid)
                .eq("status", current_status)
                .execute()
            )
            if getattr(upd_res, "data", None):
                result["new_status"] = target_status
                result["changed"] = True
                # Keep current group_rounds row synchronized on Active <-> Completed (incl. end_date!)
                round_sync_err: Optional[Exception] = None
                try:
                    curr_rid = group.get("current_round_id")
                    if curr_rid:
                        rnd_upd: dict = {"status": target_status}
                        if target_status == "Completed":
                            rnd_upd["end_date"] = (completion_date or date.today()).isoformat()
                        elif target_status == "Active":
                            rnd_upd["end_date"] = None
                        db.table("group_rounds").update(rnd_upd).eq("id", str(curr_rid)).execute()
                except Exception as rnd_err:
                    logger.error("Failed to sync group_rounds status for %s: %s", gid, rnd_err)
                    if int(group.get("current_round_number") or 1) > 1:
                        round_sync_err = rnd_err
                invalidate_dashboard_cache()
                if round_sync_err is not None:
                    raise HTTPException(
                        status_code=500,
                        detail=f"Failed to synchronize renewed round status for group {group.get('group_code') or gid}: {round_sync_err}",
                    )
                logger.info(
                    "Group lifecycle auto-sync: group=%s %s -> %s (cycles=%d, owing=%d)",
                    group.get("group_code") or gid,
                    current_status,
                    target_status,
                    len(all_cycles),
                    len(owing_cycles),
                )
        elif result["flagged_issues"]:
            logger.warning(
                "Group %s kept in '%s' due to lifecycle flags: %s",
                group.get("group_code") or gid,
                current_status,
                ", ".join(result["flagged_issues"]),
            )
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("Failed to sync group completion status for group %s: %s", gid, e)

    return result


def get_group_service(db: Client) -> GroupService:
    """Dependency provider for GroupService."""
    return GroupService(db)
