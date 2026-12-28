"""
VEL Finance — Financial Calculation Helpers
=============================================
Centralized utilities for financial rules, defaults, overrides, and the
single authoritative fixed-contract repayment schedule calculation.

Key Accounting Rule (Requirement 6):
- A scheme defines the IMMUTABLE contractual terms:
      contractual_repayment = scheme.weekly_installment × scheme.total_weeks
      contractual_profit    = contractual_repayment − scheme.loan_amount
- A group-level weekly_installment override changes ONLY the repayment
  schedule (amount per installment and resulting number of installments),
  NEVER the contractual repayment obligation or agreed profit.
- Historically paid weeks are NEVER inferred by dividing total_paid by the
  current override installment. Contract amount, actual money paid, payment
  record count, remaining balance, and remaining installments are all kept
  strictly distinct.
"""

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import logging
from typing import Any, Iterable, Mapping, Optional

logger = logging.getLogger(__name__)

DEFAULT_WEEKLY_INSTALLMENT = Decimal("760.00")
ZERO = Decimal("0.00")
TWO_PLACES = Decimal("0.01")

_NO_DB_OVERRIDES: dict[str, Decimal] = {}
OVERRIDE_PAGE_SIZE = 1000


def _get_db():
    try:
        from app.db.supabase import get_optional_supabase_client
        return get_optional_supabase_client()
    except Exception:
        return None


def load_overrides(db: Optional[Any] = None) -> dict[str, Decimal]:
    """
    Loads ALL group-specific weekly installment overrides freshly from the
    settings table (paginated, unique deterministic ordering).
    Filters `group_weekly_installment:` keys cleanly in Python to stay
    compatible across PostgREST and test query builders.
    Read-only — never mutates the database and never serves stale cross-worker
    in-memory cache values when a DB client is available.
    """
    client = db or _get_db()
    if not client:
        return dict(_NO_DB_OVERRIDES)

    overrides: dict[str, Decimal] = {}
    offset = 0
    try:
        while True:
            query = (
                client.table("settings")
                .select("key, value")
                .order("key", desc=False)
                .range(offset, offset + OVERRIDE_PAGE_SIZE - 1)
            )
            res = query.execute()
            page = res.data or []
            if not isinstance(page, list):
                break
            for row in page:
                if not isinstance(row, dict):
                    continue
                key = str(row.get("key") or "")
                if not key.startswith("group_weekly_installment:"):
                    continue
                val = row.get("value")
                gid = key.split("group_weekly_installment:", 1)[-1]
                if gid and val is not None and str(val).strip() != "":
                    try:
                        overrides[gid] = Decimal(str(val))
                    except Exception:
                        logger.warning("Skipping invalid override setting %s=%r", key, val)
            if len(page) < OVERRIDE_PAGE_SIZE:
                break
            offset += OVERRIDE_PAGE_SIZE
    except Exception as e:
        logger.warning("Could not load group installment overrides from settings: %s", e)
    return overrides


def get_group_override(
    group_id: str,
    db: Optional[Any] = None,
    overrides: Optional[Mapping[str, Decimal]] = None,
) -> Optional[Decimal]:
    """
    Returns the stored weekly installment override for a group_id, or None if none set.
    Reads from the caller-supplied per-request `overrides` snapshot if given,
    otherwise queries `settings` freshly from DB (zero stale cross-worker cache).
    """
    gid = str(group_id)
    if overrides is not None:
        return overrides.get(gid)

    client = db or _get_db()
    if not client:
        return _NO_DB_OVERRIDES.get(gid)

    try:
        res = (
            client.table("settings")
            .select("key, value")
            .eq("key", f"group_weekly_installment:{gid}")
            .limit(1)
            .execute()
        )
        rows = res.data or []
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict):
                continue
            val = row.get("value")
            if val is not None and str(val).strip() != "":
                return Decimal(str(val))
        return None
    except Exception as e:
        logger.warning("Could not read group installment override for %s: %s", gid, e)
        return None


def set_group_override(group_id: str, installment: Decimal, db: Optional[Any] = None) -> None:
    """
    Persists a group-specific weekly installment override to the settings table.
    No global cross-worker cache is relied upon; readers fetch fresh values.
    """
    gid = str(group_id)
    dec = Decimal(str(installment))
    client = db or _get_db()
    if not client:
        _NO_DB_OVERRIDES[gid] = dec
        return

    try:
        client.table("settings").upsert({
            "key": f"group_weekly_installment:{gid}",
            "value": str(float(dec)),
        }).execute()
    except Exception as e:
        logger.warning("Could not persist group installment override in settings: %s", e)


def _to_decimal(val: Any, fallback: Decimal = ZERO) -> Decimal:
    if val is None:
        return fallback
    try:
        return Decimal(str(val))
    except Exception:
        return fallback


def get_scheme_weekly_installment(
    scheme: Optional[Mapping[str, Any]] = None,
    group: Optional[Mapping[str, Any]] = None,
) -> Decimal:
    """
    Returns the ORIGINAL contractual weekly installment defined on the scheme.
    NEVER uses group-level overrides.
    """
    if scheme is None and group and isinstance(group.get("scheme"), (dict, Mapping)):
        scheme = group["scheme"]
    if scheme:
        dec = _to_decimal(scheme.get("weekly_installment"), ZERO)
        if dec > ZERO:
            return dec
    return DEFAULT_WEEKLY_INSTALLMENT


def get_effective_weekly_installment(
    group: Optional[Mapping[str, Any]] = None,
    scheme: Optional[Mapping[str, Any]] = None,
    db: Optional[Any] = None,
    overrides: Optional[Mapping[str, Decimal]] = None,
) -> Decimal:
    """
    Returns the effective SCHEDULE weekly installment for a group.

    Resolution Priority:
    1. group['weekly_installment'] (if explicitly set in dict/DB column and > 0)
    2. Overrides in settings table (via per-request `overrides` snapshot or fresh DB read)
    3. scheme['weekly_installment'] (if scheme is passed and > 0)
    4. group['scheme']['weekly_installment'] (if scheme is embedded in group)
    5. DEFAULT_WEEKLY_INSTALLMENT (Decimal('760.00'))

    IMPORTANT: Use this ONLY for repayment schedule amounts — NEVER to compute
    contractual repayment or contractual profit (use get_scheme_weekly_installment
    or calculate_repayment_schedule instead).
    """
    if group:
        group_val = group.get("weekly_installment")
        if group_val is not None:
            dec = _to_decimal(group_val, ZERO)
            if dec > ZERO:
                return dec

        gid = str(group.get("id") or "")
        if gid:
            override = get_group_override(gid, db, overrides=overrides)
            if override is not None and override > ZERO:
                return override

        if scheme is None and isinstance(group.get("scheme"), (dict, Mapping)):
            scheme = group["scheme"]

    if scheme:
        dec = _to_decimal(scheme.get("weekly_installment"), ZERO)
        if dec > ZERO:
            return dec

    return DEFAULT_WEEKLY_INSTALLMENT


@dataclass(frozen=True)
class RepaymentSchedule:
    """Authoritative fixed-contract repayment state for one loan cycle / member."""

    # Original scheme terms (immutable)
    scheme_loan_amount: Decimal
    scheme_weekly_installment: Decimal
    scheme_total_weeks: int
    effective_weekly_installment: Decimal

    # Fixed contractual obligation & profit (ALWAYS derived from scheme)
    contractual_repayment: Decimal
    contractual_profit: Decimal

    # Actual recorded payments
    total_paid_amount: Decimal
    paid_installment_count: int
    next_week_number: int

    # Monetary balances
    remaining_amount: Decimal
    overpaid_amount: Decimal
    is_fully_paid: bool

    # Remaining repayment schedule at current effective_weekly_installment
    remaining_full_installments: int
    remaining_installments: int
    final_installment_amount: Decimal
    next_installment_amount: Decimal
    scheduled_total_weeks: int
    is_final_installment: bool
    completion_percentage: float


def calculate_repayment_schedule(
    scheme: Optional[Mapping[str, Any]],
    group: Optional[Mapping[str, Any]] = None,
    total_paid_amount: Any = ZERO,
    paid_installment_count: int = 0,
    existing_week_numbers: Optional[Iterable[int]] = None,
    db: Optional[Any] = None,
    effective_weekly_installment: Optional[Decimal] = None,
    overrides: Optional[Mapping[str, Decimal]] = None,
) -> RepaymentSchedule:
    """
    Single authoritative fixed-contract repayment schedule calculation.

    Guarantees:
    - contractual_repayment = scheme.weekly_installment × scheme.total_weeks
    - contractual_profit    = contractual_repayment − scheme.loan_amount
    - remaining_amount      = max(0, contractual_repayment − total_paid_amount)
    - overpaid_amount       = max(0, total_paid_amount − contractual_repayment)
    - is_fully_paid         = (remaining_amount <= 0)  [money-based, never row-count!]
    - remaining_installments & final_installment_amount derived strictly from
      remaining_amount ÷ effective_weekly_installment.
    - next_installment_amount = min(effective_weekly_installment, remaining_amount)
    - next_week_number avoids collisions even when missed/duplicate weeks exist.
    """
    resolved_scheme = scheme
    if resolved_scheme is None and group and isinstance(group.get("scheme"), (dict, Mapping)):
        resolved_scheme = group["scheme"]

    loan_amount = _to_decimal((resolved_scheme or {}).get("loan_amount"), ZERO).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    scheme_weeks = int((resolved_scheme or {}).get("total_weeks") or 0)
    scheme_inst = get_scheme_weekly_installment(resolved_scheme, group).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    if effective_weekly_installment is not None and Decimal(str(effective_weekly_installment)) > ZERO:
        eff_inst = Decimal(str(effective_weekly_installment)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    else:
        eff_inst = get_effective_weekly_installment(group, resolved_scheme, db, overrides=overrides).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    if eff_inst <= ZERO:
        eff_inst = scheme_inst

    # Fixed contractual obligation (never inflated/deflated by group override)
    contractual_repayment = (scheme_inst * Decimal(scheme_weeks)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    contractual_profit = (contractual_repayment - loan_amount).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)

    paid_dec = _to_decimal(total_paid_amount, ZERO).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    paid_count = max(0, int(paid_installment_count or 0))

    # Avoid conflicting week numbers even with missed or duplicate weeks
    max_existing_week = 0
    if existing_week_numbers is not None:
        valid_weeks = [int(w) for w in existing_week_numbers if w is not None and int(w) > 0]
        if valid_weeks:
            max_existing_week = max(valid_weeks)
    next_week_number = max(paid_count, max_existing_week) + 1

    remaining_amount = max(ZERO, (contractual_repayment - paid_dec).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))
    overpaid_amount = max(ZERO, (paid_dec - contractual_repayment).quantize(TWO_PLACES, rounding=ROUND_HALF_UP))
    is_fully_paid = remaining_amount <= ZERO

    if is_fully_paid or eff_inst <= ZERO:
        rem_full = 0
        rem_count = 0
        final_inst = ZERO
        next_inst = ZERO
        is_final = False
    else:
        rem_full = int(remaining_amount // eff_inst)
        remainder = (remaining_amount - (eff_inst * Decimal(rem_full))).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
        if remainder > ZERO:
            rem_count = rem_full + 1
            final_inst = remainder
        else:
            rem_count = rem_full
            final_inst = eff_inst
        next_inst = min(eff_inst, remaining_amount)
        is_final = rem_count == 1

    scheduled_total_weeks = paid_count + rem_count

    if contractual_repayment > ZERO:
        pct = min(100.0, round(float((paid_dec / contractual_repayment) * Decimal("100")), 2))
    else:
        pct = 0.0

    return RepaymentSchedule(
        scheme_loan_amount=loan_amount,
        scheme_weekly_installment=scheme_inst,
        scheme_total_weeks=scheme_weeks,
        effective_weekly_installment=eff_inst,
        contractual_repayment=contractual_repayment,
        contractual_profit=contractual_profit,
        total_paid_amount=paid_dec,
        paid_installment_count=paid_count,
        next_week_number=next_week_number,
        remaining_amount=remaining_amount,
        overpaid_amount=overpaid_amount,
        is_fully_paid=is_fully_paid,
        remaining_full_installments=rem_full,
        remaining_installments=rem_count,
        final_installment_amount=final_inst,
        next_installment_amount=next_inst,
        scheduled_total_weeks=scheduled_total_weeks,
        is_final_installment=is_final,
        completion_percentage=pct,
    )


def build_schedule_installments(
    total_obligation: Decimal,
    effective_weekly_installment: Decimal,
) -> list[Decimal]:
    """
    Returns the ordered list of scheduled installment amounts covering total_obligation
    at effective_weekly_installment (e.g., 13680 at 1000 -> [1000]*13 + [680]).
    Used for weekly expected collection timelines.
    """
    rem = _to_decimal(total_obligation, ZERO).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    inst = _to_decimal(effective_weekly_installment, ZERO).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    if rem <= ZERO or inst <= ZERO:
        return []
    full = int(rem // inst)
    tail = (rem - (inst * Decimal(full))).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
    schedule = [inst] * full
    if tail > ZERO:
        schedule.append(tail)
    return schedule


def assign_chronological_week_number(
    existing_paid_rows: Iterable[Mapping[str, Any]],
    target_date_str: Optional[str],
) -> tuple[int, bool]:
    """
    Assigns a duplicate-free installment week_number without silently renumbering
    previously issued receipts.

    Returns `(week_number, needs_manual_review_warning)`:
    - Regular / catch-up / new-latest payment (`target_date >= max existing date`,
      or no prior rows): assigns `max(paid_count, max_existing_week) + 1`, warning=False.
    - Backdated missed payment (`target_date < max existing date`):
      - If an unused gap week exists strictly between the latest prior receipt
        (`payment_date <= target_date`) and the earliest later receipt
        (`payment_date > target_date`), fills the smallest unused gap week, warning=False.
      - Otherwise (e.g. later receipt already took the consecutive slot), avoids
        creating a duplicate or overwriting issued receipts by assigning
        `max(paid_count, max_existing_week) + 1` with `warning=True`.
    """
    rows = list(existing_paid_rows or [])
    used_weeks: set[int] = set()
    dated_rows: list[tuple[str, int]] = []
    for r in rows:
        wn = r.get("week_number")
        if wn is None:
            continue
        w_int = int(wn)
        if w_int > 0:
            used_weeks.add(w_int)
            pd = str(r.get("payment_date") or "")[:10]
            if pd:
                dated_rows.append((pd, w_int))

    default_next = max(len(rows), max(used_weeks) if used_weeks else 0) + 1
    tgt = str(target_date_str or "")[:10]
    if not tgt or not dated_rows:
        return default_next, False

    max_existing_date = max(pd for pd, _ in dated_rows)
    if tgt >= max_existing_date:
        return default_next, False

    # Backdated entry strictly before at least one already-recorded payment
    prior_weeks = [w for pd, w in dated_rows if pd <= tgt]
    later_weeks = [w for pd, w in dated_rows if pd > tgt]
    lower_bound = max(prior_weeks) if prior_weeks else 0
    upper_bound = min(later_weeks) if later_weeks else default_next

    for candidate in range(lower_bound + 1, upper_bound):
        if candidate not in used_weeks:
            return candidate, False

    # No free chronological gap slot — keep duplicate-free & flag for review
    return default_next, True
