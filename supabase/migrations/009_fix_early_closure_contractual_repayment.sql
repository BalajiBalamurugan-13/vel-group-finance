-- ============================================================
-- VEL Group Finance — Migration 009 (DRAFT — DO NOT EXECUTE YET)
-- Fixed-Contract Early Loan Closure, Automatic Group Completion &
-- DB-Level Overpayment Guard (Requirements 5 & 6)
-- ============================================================
-- Atomic execution: wrapped in BEGIN ... COMMIT.
-- Both member and loan_cycle statuses must be 'Completed' or 'Closed'
-- (never 'Active') AND every contractual balance must be fully settled
-- before Active -> Completed transition occurs.
--
-- RELEASE-TIME MIGRATION DEPENDENCY:
--   Required before production release for atomic early loan closure
--   (`close_loan_early_atomic`) and DB-level overpayment protection.
--
-- CONCURRENCY & LOCK ORDERING NOTES:
--   - `close_loan_early_atomic()` acquires locks in the canonical order:
--       schemes (FOR SHARE) -> groups (FOR UPDATE) -> members (ORDER BY id FOR UPDATE)
--       -> loan_cycles (ORDER BY id FOR UPDATE) -> collections (INSERT)
--   - `trg_prevent_collection_overpayment` fires BEFORE INSERT OR UPDATE on
--     `collections` and locks `loan_cycles FOR UPDATE`. Deadlocks (40P01)
--     cannot be guaranteed impossible under simultaneous direct edits + RPC writes;
--     PostgreSQL cleanly aborts one transaction for client retry.
--   - Python `_bulk_recording_lock` serializes only within a single worker process.
-- ============================================================

BEGIN;

-- 1. Replace close_loan_early_atomic RPC (R6 contractual + R5 auto group completion)
CREATE OR REPLACE FUNCTION close_loan_early_atomic(
    p_member_id UUID,
    p_settlement_date DATE DEFAULT CURRENT_DATE,
    p_collector_id UUID DEFAULT NULL,
    p_remarks TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_group_id UUID;
    v_scheme_id UUID;
    v_cycle_id UUID;
    v_member RECORD;
    v_group RECORD;
    v_scheme RECORD;
    v_cycle RECORD;
    v_collector_id UUID;
    v_total_weeks INT;
    v_scheme_installment NUMERIC(12,2);
    v_schedule_installment NUMERIC(12,2);
    v_contractual_repayment NUMERIC(12,2);
    v_total_paid_so_far NUMERIC(12,2);
    v_weeks_paid INT;
    v_max_week INT;
    v_remaining_weeks INT;
    v_early_closure_amount NUMERIC(12,2);
    v_starting_week INT;
    v_remarks TEXT;
    v_new_coll RECORD;
    v_existing_closure RECORD;
    v_group_status TEXT;
    v_grp_member_count INT;
    v_grp_bad_member_count INT;
    v_grp_missing_cycle_count INT;
    v_grp_cycle_count INT;
    v_grp_bad_cycle_count INT;
    v_grp_owing_cycle_count INT;
BEGIN
    -- Use Asia/Kolkata (IST) business date so closures between 00:00 and 05:29 IST are not rejected as future dates.
    IF p_settlement_date > (NOW() AT TIME ZONE 'Asia/Kolkata')::date THEN
        RAISE EXCEPTION 'Settlement payment date cannot be in the future.';
    END IF;

    -- Read-only discovery of IDs so locks can be acquired in canonical order:
    --   schemes (FOR SHARE) -> groups (FOR UPDATE) -> members -> loan_cycles
    SELECT m.group_id, COALESCE(lc.scheme_id, g.scheme_id), lc.id
    INTO v_group_id, v_scheme_id, v_cycle_id
    FROM members m
    LEFT JOIN groups g ON g.id = m.group_id
    LEFT JOIN LATERAL (
        SELECT id, scheme_id
        FROM loan_cycles
        WHERE member_id = m.id AND status = 'Active'
        ORDER BY cycle_number DESC
        LIMIT 1
    ) lc ON TRUE
    WHERE m.id = p_member_id;

    IF v_group_id IS NULL THEN
        RAISE EXCEPTION 'Member not found.';
    END IF;

    -- Canonical lock acquisition order
    IF v_scheme_id IS NOT NULL THEN
        SELECT * INTO v_scheme FROM schemes WHERE id = v_scheme_id FOR SHARE;
    END IF;

    SELECT * INTO v_group FROM groups WHERE id = v_group_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Group not found for member.';
    END IF;

    -- Lock ALL members in this group in deterministic UUID order
    PERFORM id FROM members WHERE group_id = v_group_id ORDER BY id FOR UPDATE;

    SELECT * INTO v_member FROM members WHERE id = p_member_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member not found.';
    END IF;
    IF v_member.status != 'Active' THEN
        RAISE EXCEPTION 'Member is in % status (must be Active).', v_member.status;
    END IF;

    -- Lock ALL cycles belonging to this group or its members in deterministic UUID order
    PERFORM id
    FROM loan_cycles
    WHERE group_id = v_group_id
       OR member_id IN (SELECT id FROM members WHERE group_id = v_group_id)
    ORDER BY id
    FOR UPDATE;

    SELECT * INTO v_cycle
    FROM loan_cycles
    WHERE member_id = p_member_id AND status = 'Active'
    ORDER BY cycle_number DESC
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'No active loan cycle found for this member.';
    END IF;

    -- Re-resolve scheme after locking in case scheme_id differed
    IF v_scheme.id IS NULL OR v_scheme.id <> COALESCE(v_cycle.scheme_id, v_group.scheme_id) THEN
        SELECT * INTO v_scheme FROM schemes WHERE id = COALESCE(v_cycle.scheme_id, v_group.scheme_id);
    END IF;

    IF v_scheme.id IS NULL THEN
        RAISE EXCEPTION 'Loan scheme configuration not found.';
    END IF;

    v_total_weeks := v_scheme.total_weeks;
    -- Contractual repayment ALWAYS comes from original scheme terms, NEVER group override
    v_scheme_installment := v_scheme.weekly_installment;
    v_schedule_installment := COALESCE(v_group.weekly_installment, v_scheme.weekly_installment);
    v_contractual_repayment := v_scheme_installment * v_total_weeks;

    SELECT * INTO v_existing_closure
    FROM collections
    WHERE loan_cycle_id = v_cycle.id
      AND payment_status = 'Paid'
      AND (remarks ILIKE '%early loan closure%' OR remarks ILIKE '%early closure%')
    LIMIT 1;

    IF FOUND THEN
        RAISE EXCEPTION 'Loan already settled early via Receipt %.', v_existing_closure.receipt_code;
    END IF;

    -- Actual paid total, actual record count, and max week number (never divide total_paid / override)
    SELECT
        COALESCE(SUM(amount_paid), 0.00),
        COUNT(*)::INT,
        COALESCE(MAX(week_number), 0)::INT
    INTO v_total_paid_so_far, v_weeks_paid, v_max_week
    FROM collections
    WHERE loan_cycle_id = v_cycle.id AND payment_status = 'Paid';

    v_early_closure_amount := GREATEST(0.00, v_contractual_repayment - v_total_paid_so_far);

    IF v_early_closure_amount <= 0.00 THEN
        RAISE EXCEPTION 'Loan is already 100%% repaid.';
    END IF;

    IF v_schedule_installment > 0 THEN
        v_remaining_weeks := CEIL(v_early_closure_amount / v_schedule_installment)::INT;
    ELSE
        v_remaining_weeks := 1;
    END IF;

    v_collector_id := p_collector_id;
    IF v_collector_id IS NULL THEN
        SELECT id INTO v_collector_id FROM collectors WHERE status = 'Active' ORDER BY created_at LIMIT 1;
        IF v_collector_id IS NULL THEN
            SELECT id INTO v_collector_id FROM collectors ORDER BY created_at LIMIT 1;
        END IF;
    END IF;

    v_starting_week := GREATEST(v_weeks_paid, v_max_week) + 1;
    v_remarks := COALESCE(
        NULLIF(TRIM(p_remarks), ''),
        'Early Loan Closure - Settled ' || v_remaining_weeks || ' remaining installment(s) for Rs. ' || TO_CHAR(v_early_closure_amount, 'FM999,999,999.00') || ' on ' || p_settlement_date::TEXT
    );

    INSERT INTO collections (
        loan_cycle_id,
        member_id,
        group_id,
        collector_id,
        week_number,
        payment_date,
        amount_paid,
        payment_status,
        remarks
    ) VALUES (
        v_cycle.id,
        v_member.id,
        v_cycle.group_id,
        v_collector_id,
        v_starting_week,
        p_settlement_date,
        v_early_closure_amount,
        'Paid',
        v_remarks
    )
    RETURNING * INTO v_new_coll;

    UPDATE members
    SET status = 'Completed', updated_at = NOW()
    WHERE id = v_member.id;

    UPDATE loan_cycles
    SET status = 'Completed', end_date = p_settlement_date, updated_at = NOW()
    WHERE id = v_cycle.id;

    -- ── R5: Automatic Group Completion (strictly Active -> Completed) ───────
    -- Checks ALL members and ALL historical/current cycles of the group.
    -- Closed status alone never disregards unpaid contractual balance.
    -- Preserves Draft, Closed, and Renewed group statuses untouched.
    v_group_status := v_group.status;
    IF v_group.status = 'Active' THEN
        SELECT
            COUNT(*)::INT,
            COUNT(*) FILTER (WHERE status NOT IN ('Completed', 'Closed'))::INT
        INTO v_grp_member_count, v_grp_bad_member_count
        FROM members
        WHERE group_id = v_group.id;

        SELECT COUNT(*)::INT INTO v_grp_missing_cycle_count
        FROM members m
        WHERE m.group_id = v_group.id
          AND NOT EXISTS (
              SELECT 1 FROM loan_cycles lc
              WHERE lc.member_id = m.id
          );

        WITH grp_cycles AS (
            SELECT
                lc.id,
                lc.status,
                s.weekly_installment,
                s.total_weeks,
                COALESCE(SUM(c.amount_paid) FILTER (WHERE c.payment_status = 'Paid'), 0.00) AS paid_total
            FROM loan_cycles lc
            LEFT JOIN schemes s ON s.id = lc.scheme_id
            LEFT JOIN collections c ON c.loan_cycle_id = lc.id
            WHERE lc.group_id = v_group.id
               OR lc.member_id IN (SELECT id FROM members WHERE group_id = v_group.id)
            GROUP BY lc.id, lc.status, s.weekly_installment, s.total_weeks
        )
        SELECT
            COUNT(*)::INT,
            COUNT(*) FILTER (
                WHERE status NOT IN ('Completed', 'Closed')
                   OR weekly_installment IS NULL
                   OR total_weeks IS NULL
                   OR weekly_installment <= 0
                   OR total_weeks <= 0
            )::INT,
            COUNT(*) FILTER (
                WHERE weekly_installment IS NOT NULL
                  AND total_weeks IS NOT NULL
                  AND paid_total < (weekly_installment * total_weeks)
            )::INT
        INTO v_grp_cycle_count, v_grp_bad_cycle_count, v_grp_owing_cycle_count
        FROM grp_cycles;

        IF v_grp_member_count >= 1
           AND v_grp_cycle_count >= 1
           AND v_grp_bad_member_count = 0
           AND v_grp_missing_cycle_count = 0
           AND v_grp_bad_cycle_count = 0
           AND v_grp_owing_cycle_count = 0
        THEN
            UPDATE groups
            SET status = 'Completed', updated_at = NOW()
            WHERE id = v_group.id AND status = 'Active';
            v_group_status := 'Completed';
        END IF;
    END IF;

    RETURN jsonb_build_object(
        'member_id', v_member.id,
        'member_name', v_member.member_name,
        'member_code', v_member.member_code,
        'group_id', v_group.id,
        'group_name', v_group.group_name,
        'group_status', v_group_status,
        'loan_cycle_id', v_cycle.id,
        'cycle_number', v_cycle.cycle_number,
        'settlement_date', p_settlement_date,
        'weeks_previously_paid', v_weeks_paid,
        'weeks_settled_by_closure', v_remaining_weeks,
        'total_weeks', v_total_weeks,
        'weekly_installment', v_schedule_installment,
        'total_contractual_amount', v_contractual_repayment,
        'amount_previously_paid', v_total_paid_so_far,
        'early_closure_amount', v_early_closure_amount,
        'final_total_paid', v_total_paid_so_far + v_early_closure_amount,
        'outstanding_amount', 0.00,
        'member_status', 'Completed',
        'cycle_status', 'Completed',
        'receipt_id', v_new_coll.id,
        'receipt_code', v_new_coll.receipt_code,
        'remarks', v_remarks
    );
END;
$$;

REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM anon;
REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM authenticated;
GRANT EXECUTE ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) TO service_role;

-- 2. Database-level concurrency-safe overpayment guard trigger on collections
CREATE OR REPLACE FUNCTION prevent_collection_overpayment()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_cycle RECORD;
    v_scheme RECORD;
    v_contractual NUMERIC(12,2);
    v_other_paid NUMERIC(12,2);
    v_new_total NUMERIC(12,2);
BEGIN
    IF NEW.payment_status <> 'Paid' THEN
        RETURN NEW;
    END IF;

    -- Serialize concurrent writes for the same loan cycle
    SELECT id, scheme_id INTO v_cycle
    FROM loan_cycles
    WHERE id = NEW.loan_cycle_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    SELECT weekly_installment, total_weeks INTO v_scheme
    FROM schemes
    WHERE id = v_cycle.scheme_id;

    IF NOT FOUND THEN
        RETURN NEW;
    END IF;

    v_contractual := v_scheme.weekly_installment * v_scheme.total_weeks;

    SELECT COALESCE(SUM(amount_paid), 0.00) INTO v_other_paid
    FROM collections
    WHERE loan_cycle_id = NEW.loan_cycle_id
      AND payment_status = 'Paid'
      AND (TG_OP = 'INSERT' OR id <> NEW.id);

    v_new_total := v_other_paid + NEW.amount_paid;

    -- Allow downward corrections on existing rows ONLY within the same loan cycle
    -- (moving a Paid receipt to another cycle or changing status must pass the cap).
    IF TG_OP = 'UPDATE'
       AND OLD.payment_status = 'Paid'
       AND NEW.loan_cycle_id = OLD.loan_cycle_id
       AND NEW.amount_paid <= OLD.amount_paid
    THEN
        RETURN NEW;
    END IF;

    IF v_new_total > v_contractual THEN
        RAISE EXCEPTION 'Overpayment rejected: new total % exceeds contractual repayment % (other paid: %, attempted: %).',
            v_new_total, v_contractual, v_other_paid, NEW.amount_paid;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_prevent_collection_overpayment ON collections;
CREATE TRIGGER trg_prevent_collection_overpayment
    BEFORE INSERT OR UPDATE OF amount_paid, payment_status, loan_cycle_id
    ON collections
    FOR EACH ROW
    EXECUTE FUNCTION prevent_collection_overpayment();

COMMIT;
