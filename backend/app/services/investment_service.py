"""
VEL Finance — Investment Service
================================
Service layer for Owner Capital / Investments.
Per 13_Accounting_Profit_Loan_Risk_Model_Specification.md.
"""
from datetime import date
from decimal import Decimal
import logging
from typing import List, Optional
from uuid import UUID

from fastapi import HTTPException
from supabase import Client

from app.core.business_week import get_business_week
from app.core.cash_guard import cash_ledger_lock
from app.schemas.investment import InvestmentCreate
from app.services.dashboard_service import invalidate_dashboard_cache

logger = logging.getLogger(__name__)


class InvestmentService:
    def __init__(self, db: Client):
        self.db = db

    def _fetch_all(self, table: str, select: str = "*") -> list[dict]:
        """Paginates all rows deterministically by unique id."""
        rows: list[dict] = []
        offset = 0
        page_size = 1000
        while True:
            res = (
                self.db.table(table)
                .select(select)
                .order("id", desc=False)
                .range(offset, offset + page_size - 1)
                .execute()
            )
            page = res.data or []
            if not isinstance(page, list):
                break
            rows.extend(page)
            if len(page) < page_size:
                break
            offset += page_size
        return rows

    def get_investments(self) -> List[dict]:
        """
        STRICTLY READ-ONLY list of all investments sorted by date ascending,
        enriched with Sunday-based business week and exact Decimal amounts.

        Never inserts, updates, deletes, or synthesizes hardcoded investment
        records during GET requests. Explicit investment entries must be created
        via create_investment() or group creation/update flows.
        """
        try:
            rows = self._fetch_all("investments", "*")
        except Exception as e:
            if "does not exist" in str(e).lower() or "pgrst205" in str(e).lower():
                logger.warning("investments table not yet present in Supabase: %s", e)
                return []
            raise

        for r in rows:
            inv_date_raw = r.get("investment_date")
            if isinstance(inv_date_raw, str):
                inv_date = date.fromisoformat(inv_date_raw[:10])
            else:
                inv_date = inv_date_raw
            r["business_week"] = get_business_week(inv_date) if inv_date else 1
            r["amount"] = Decimal(str(r.get("amount") or "0.00"))

        rows.sort(
            key=lambda r: (
                str(r.get("investment_date") or "")[:10],
                str(r.get("created_at") or ""),
                str(r.get("id") or ""),
            )
        )
        return rows

    def create_investment(self, data: InvestmentCreate) -> dict:
        """
        Record owner investment (Initial or Additional).
        Serialized via cash_ledger_lock matching Migration 011's DB advisory lock.
        """
        with cash_ledger_lock:
            payload = {
                "investment_type": data.investment_type,
                "amount": float(data.amount),
                "investment_date": data.investment_date.isoformat(),
                "description": data.description,
            }
            if data.group_id:
                payload["group_id"] = str(data.group_id)

            try:
                response = self.db.table("investments").insert(payload).execute()
            except Exception as e:
                if "group_id" in str(e).lower() and "group_id" in payload:
                    payload.pop("group_id", None)
                    try:
                        response = self.db.table("investments").insert(payload).execute()
                    except Exception as e2:
                        raise HTTPException(status_code=500, detail=f"Failed to record investment: {e2}")
                elif "does not exist" in str(e).lower() or "pgrst205" in str(e).lower():
                    raise HTTPException(
                        status_code=503,
                        detail=(
                            "Investments table is not yet installed in Supabase. "
                            "Please apply migration 003_accounting_profit_model.sql in your Supabase SQL editor."
                        ),
                    )
                else:
                    raise HTTPException(status_code=500, detail=f"Failed to record investment: {e}")

            if not response.data:
                raise HTTPException(status_code=500, detail="Failed to create investment record")

            record = response.data[0]
            record["business_week"] = get_business_week(data.investment_date)
            record["amount"] = Decimal(str(record.get("amount") or "0.00"))
            invalidate_dashboard_cache()
            return record

    def get_summary(self) -> dict:
        """
        Aggregate total initial, total additional, and total owner investment.
        """
        investments = self.get_investments()
        total_initial = Decimal("0.00")
        total_additional = Decimal("0.00")
        count_initial = 0
        count_additional = 0

        for inv in investments:
            amt = Decimal(str(inv["amount"]))
            if inv["investment_type"] == "Initial":
                total_initial += amt
                count_initial += 1
            elif inv["investment_type"] == "Additional":
                total_additional += amt
                count_additional += 1

        return {
            "total_initial_investment": total_initial,
            "total_additional_investment": total_additional,
            "total_owner_investment": total_initial + total_additional,
            "count_initial": count_initial,
            "count_additional": count_additional,
            "investments": investments,
        }


def get_investment_service(db: Client) -> InvestmentService:
    return InvestmentService(db)
