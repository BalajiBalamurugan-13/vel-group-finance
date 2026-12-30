"""
VEL Finance — Expense Service
=============================
Handles tracking of business expenses and cash withdrawals (e.g., Lender Repayment).
All recorded expenses & lender repayments directly deduct from Available Cash
on the Dashboard.

Storage note:
Migration 007 (public.expenses table) is NOT applied in production yet, so
production currently persists entries in settings['business_expenses'].
This service handles the missing-table error (PGRST205 / relation does not exist)
explicitly while propagating all other database errors instead of silently
returning zeros or empty lists. If both stores ever contain records, entries
are merged and deduplicated by id to prevent double-counting.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import logging
from typing import Optional
from uuid import uuid4

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_ist_today
from app.core.cash_guard import cash_ledger_lock
from app.schemas.expense import ExpenseCreate, ExpenseUpdate, is_lender_repayment_category

logger = logging.getLogger(__name__)

SETTINGS_KEY_EXPENSES = "business_expenses"
PAGE_SIZE = 1000


def is_missing_expenses_table_error(exc: Exception) -> bool:
    """
    Returns True ONLY when the exception indicates that the `expenses` table
    does not exist in Supabase/PostgREST schema cache.
    All other errors (network, auth, timeout, constraint violations) must fail loudly.
    """
    msg = str(exc).lower()
    if "pgrst205" in msg:
        return True
    if "could not find the table" in msg and "expenses" in msg:
        return True
    if "relation" in msg and "expenses" in msg and "does not exist" in msg:
        return True
    return False


def _invalidate_dashboard_cache() -> None:
    # Local import avoids circular dependency with dashboard_service.py
    from app.services.dashboard_service import invalidate_dashboard_cache
    invalidate_dashboard_cache()


class ExpenseService:
    def __init__(self, db: Client):
        self.db = db

    def _load_expenses_from_settings(self) -> list[dict]:
        """
        Loads expenses stored in settings['business_expenses'].
        Propagates database and JSON-corruption errors instead of silently returning [].
        """
        res = (
            self.db.table("settings")
            .select("key, value")
            .eq("key", SETTINGS_KEY_EXPENSES)
            .limit(1)
            .execute()
        )
        rows = res.data or []
        target_row = next(
            (r for r in rows if r.get("key") in (None, SETTINGS_KEY_EXPENSES)),
            None,
        )
        if not target_row or not target_row.get("value"):
            return []

        parsed = json.loads(target_row["value"])
        if not isinstance(parsed, list):
            raise ValueError(f"Expected list in settings['{SETTINGS_KEY_EXPENSES}'], got {type(parsed).__name__}")
        return parsed

    def _save_expenses_to_settings(self, expenses: list[dict]) -> None:
        """Saves expenses into the settings table."""
        val_str = json.dumps(expenses, ensure_ascii=False)
        now_iso = datetime.now(timezone.utc).isoformat()
        existing = (
            self.db.table("settings")
            .select("id")
            .eq("key", SETTINGS_KEY_EXPENSES)
            .limit(1)
            .execute()
        )
        if existing.data:
            self.db.table("settings").update({
                "value": val_str,
                "updated_at": now_iso,
            }).eq("key", SETTINGS_KEY_EXPENSES).execute()
        else:
            self.db.table("settings").insert({
                "key": SETTINGS_KEY_EXPENSES,
                "value": val_str,
                "description": "Business expenses and cash withdrawals list",
                "created_at": now_iso,
                "updated_at": now_iso,
            }).execute()

    def _fetch_all_table_expenses(self) -> tuple[list[dict], bool]:
        """
        Paginates all rows from public.expenses.
        Returns (rows, table_exists). Returns ([], False) ONLY if the table is missing.
        Re-raises any other database error.
        """
        rows: list[dict] = []
        offset = 0
        try:
            while True:
                res = (
                    self.db.table("expenses")
                    .select("*")
                    .order("id", desc=False)
                    .range(offset, offset + PAGE_SIZE - 1)
                    .execute()
                )
                page = res.data or []
                if not isinstance(page, list):
                    raise ValueError("Unexpected non-list response from expenses query")
                rows.extend(page)
                if len(page) < PAGE_SIZE:
                    break
                offset += PAGE_SIZE
            return rows, True
        except Exception as e:
            if is_missing_expenses_table_error(e):
                logger.info("public.expenses table not present (using settings['%s']).", SETTINGS_KEY_EXPENSES)
                return [], False
            logger.error("Database error querying expenses table: %s", e)
            raise

    def get_merged_expenses(self) -> list[dict]:
        """
        Returns ALL expense/withdrawal records across public.expenses (if present)
        and legacy settings['business_expenses'], deduplicated by id (table wins).
        No row cap applied.
        """
        table_rows, _ = self._fetch_all_table_expenses()
        settings_rows = self._load_expenses_from_settings()

        merged_by_id: dict[str, dict] = {}
        unkeyed_rows: list[dict] = []

        for row in settings_rows:
            rid = str(row["id"]) if row.get("id") is not None else ""
            if rid:
                merged_by_id[rid] = row
            else:
                unkeyed_rows.append(row)

        for row in table_rows:
            rid = str(row["id"]) if row.get("id") is not None else ""
            if rid:
                merged_by_id[rid] = row
            else:
                unkeyed_rows.append(row)

        return list(merged_by_id.values()) + unkeyed_rows

    def add_expense(self, data: ExpenseCreate) -> dict:
        """
        Adds a new expense or lender repayment withdrawal.
        Serialized via cash_ledger_lock matching Migration 011's DB advisory lock.
        Invalidates dashboard cache so Available Cash updates immediately.
        """
        with cash_ledger_lock:
            expense_id = str(uuid4())
            now_iso = datetime.now(timezone.utc).isoformat()
            date_str = data.date.isoformat() if hasattr(data.date, "isoformat") else str(data.date)[:10]
            category = (data.category or "General").strip() or "General"

            record = {
                "id": expense_id,
                "amount": float(data.amount),
                "note": data.note.strip(),
                "date": date_str,
                "category": category,
                "created_at": now_iso,
            }

            # Prefer Migration 011 atomic RPC under global cash lock (eliminates multi-worker
            # JSON read-modify-write lost updates on settings['business_expenses']!).
            try:
                rpc_res = self.db.rpc(
                    "mutate_business_expense_atomic",
                    {"p_op": "insert", "p_expense_id": expense_id, "p_payload": record},
                ).execute()
                if isinstance(getattr(rpc_res, "data", None), dict) and rpc_res.data.get("ok"):
                    _invalidate_dashboard_cache()
                    logger.info("Added expense atomically: category=%s, amount=%s", category, record["amount"])
                    return record
            except Exception as rpc_err:
                if "pgrst202" not in str(rpc_err).lower() and "does not exist" not in str(rpc_err).lower() and "could not find" not in str(rpc_err).lower():
                    raise

            saved_via_table = False
            try:
                res = self.db.table("expenses").insert({
                    "id": expense_id,
                    "amount": float(data.amount),
                    "note": data.note.strip(),
                    "date": date_str,
                    "category": category,
                    "created_at": now_iso,
                }).execute()
                if res.data:
                    saved_via_table = True
            except Exception as e:
                if is_missing_expenses_table_error(e):
                    logger.info("public.expenses table missing; saving expense to settings['%s'].", SETTINGS_KEY_EXPENSES)
                else:
                    logger.error("Failed to insert expense into expenses table: %s", e)
                    raise

            if not saved_via_table:
                expenses = self._load_expenses_from_settings()
                expenses.insert(0, record)
                self._save_expenses_to_settings(expenses)

            _invalidate_dashboard_cache()
            logger.info("Added expense: category=%s, amount=%s", category, record["amount"])
            return record

    def get_expenses(
        self,
        start_date: Optional[date] = None,
        end_date: Optional[date] = None,
        limit: int = 100,
    ) -> list[dict]:
        """
        Retrieves expenses and lender repayments, ordered newest first.
        """
        filtered = self.get_merged_expenses()
        if start_date:
            s_str = start_date.isoformat()
            filtered = [e for e in filtered if str(e.get("date", ""))[:10] >= s_str]
        if end_date:
            e_str = end_date.isoformat()
            filtered = [e for e in filtered if str(e.get("date", ""))[:10] <= e_str]

        filtered.sort(
            key=lambda x: (str(x.get("date", ""))[:10], str(x.get("created_at", ""))),
            reverse=True,
        )
        return filtered[:limit]

    def delete_expense(self, expense_id: str) -> bool:
        """
        Deletes an expense/withdrawal by ID and updates dashboard available cash.
        Serialized via cash_ledger_lock matching Migration 011.
        Propagates non-missing-table database errors.
        """
        with cash_ledger_lock:
            try:
                rpc_res = self.db.rpc(
                    "mutate_business_expense_atomic",
                    {"p_op": "delete", "p_expense_id": str(expense_id), "p_payload": {}},
                ).execute()
                if isinstance(getattr(rpc_res, "data", None), dict) and rpc_res.data.get("ok"):
                    if rpc_res.data.get("deleted"):
                        _invalidate_dashboard_cache()
                    return bool(rpc_res.data.get("deleted"))
            except Exception as rpc_err:
                if "pgrst202" not in str(rpc_err).lower() and "does not exist" not in str(rpc_err).lower() and "could not find" not in str(rpc_err).lower():
                    raise

            deleted = False
            try:
                res = self.db.table("expenses").delete().eq("id", expense_id).execute()
                if res.data:
                    deleted = True
            except Exception as e:
                if not is_missing_expenses_table_error(e):
                    logger.error("Failed to delete expense from expenses table: %s", e)
                    raise

            expenses = self._load_expenses_from_settings()
            new_list = [e for e in expenses if str(e.get("id")) != str(expense_id)]
            if len(new_list) < len(expenses):
                self._save_expenses_to_settings(new_list)
                deleted = True

            if deleted:
                _invalidate_dashboard_cache()
            return deleted

    def update_expense(self, expense_id: str, data: ExpenseUpdate) -> dict:
        """
        Updates an expense/withdrawal by ID and recalculates Available Cash.
        Serialized via cash_ledger_lock matching Migration 011.
        Propagates non-missing-table database errors.
        """
        with cash_ledger_lock:
            update_fields: dict = {}
            if data.amount is not None:
                update_fields["amount"] = float(data.amount)
            if data.note is not None:
                update_fields["note"] = data.note.strip()
            if data.date is not None:
                update_fields["date"] = data.date.isoformat() if hasattr(data.date, "isoformat") else str(data.date)[:10]
            if data.category is not None:
                update_fields["category"] = data.category.strip() or "General"

            if not update_fields:
                raise HTTPException(status_code=400, detail="No fields provided for update.")

            try:
                rpc_res = self.db.rpc(
                    "mutate_business_expense_atomic",
                    {"p_op": "update", "p_expense_id": str(expense_id), "p_payload": update_fields},
                ).execute()
                if isinstance(getattr(rpc_res, "data", None), dict):
                    if rpc_res.data.get("not_found"):
                        raise HTTPException(status_code=404, detail="Expense not found.")
                    if rpc_res.data.get("ok") and rpc_res.data.get("record"):
                        _invalidate_dashboard_cache()
                        return rpc_res.data["record"]
            except HTTPException:
                raise
            except Exception as rpc_err:
                if "pgrst202" not in str(rpc_err).lower() and "does not exist" not in str(rpc_err).lower() and "could not find" not in str(rpc_err).lower():
                    raise

            updated_record = None
            try:
                res = self.db.table("expenses").update(update_fields).eq("id", expense_id).execute()
                if res.data:
                    updated_record = res.data[0]
            except Exception as e:
                if not is_missing_expenses_table_error(e):
                    logger.error("Failed to update expense in expenses table: %s", e)
                    raise

            expenses = self._load_expenses_from_settings()
            found_in_settings = False
            for e in expenses:
                if str(e.get("id")) == str(expense_id):
                    e.update(update_fields)
                    found_in_settings = True
                    if not updated_record:
                        updated_record = e
                    break

            if found_in_settings:
                self._save_expenses_to_settings(expenses)

            if not updated_record:
                raise HTTPException(status_code=404, detail="Expense not found.")

            _invalidate_dashboard_cache()
            return updated_record

    def get_total_expenses(self) -> Decimal:
        """
        Calculates the exact grand total of all expenses & lender repayments.
        Uses Decimal arithmetic across all deduplicated records with no row cap.
        """
        tot = Decimal("0.00")
        for e in self.get_merged_expenses():
            amt = e.get("amount")
            if amt is not None:
                tot += Decimal(str(amt))
        return tot

    def get_summary(self, target_date: Optional[date] = None) -> dict:
        """
        Returns full expense summary with uncapped exact totals split between
        operating expenses and lender repayments, plus IST today-only breakdowns
        and recent entries list.
        """
        today_val = (target_date or get_ist_today()).isoformat()
        all_expenses = self.get_merged_expenses()
        all_expenses.sort(
            key=lambda x: (str(x.get("date", ""))[:10], str(x.get("created_at", ""))),
            reverse=True,
        )

        total_expense = Decimal("0.00")
        today_expense = Decimal("0.00")
        today_operating_expense = Decimal("0.00")
        today_operating_expense_count = 0
        today_lender_repayment = Decimal("0.00")
        today_lender_repayment_count = 0
        operating_expense_total = Decimal("0.00")
        lender_repayment_total = Decimal("0.00")

        for e in all_expenses:
            amt = Decimal(str(e.get("amount") or "0.00"))
            is_lender = is_lender_repayment_category(e.get("category"))
            exp_date = str(e.get("date", ""))[:10]

            total_expense += amt
            if is_lender:
                lender_repayment_total += amt
            else:
                operating_expense_total += amt

            if exp_date == today_val:
                today_expense += amt
                if is_lender:
                    today_lender_repayment += amt
                    today_lender_repayment_count += 1
                else:
                    today_operating_expense += amt
                    today_operating_expense_count += 1

        return {
            "business_date": today_val,
            "total_expense": total_expense,
            "today_expense": today_expense,
            "today_operating_expense": today_operating_expense,
            "today_operating_expense_count": today_operating_expense_count,
            "today_lender_repayment": today_lender_repayment,
            "today_lender_repayment_count": today_lender_repayment_count,
            "operating_expense_total": operating_expense_total,
            "lender_repayment_total": lender_repayment_total,
            "count": len(all_expenses),
            "expenses": all_expenses[:200],
        }
