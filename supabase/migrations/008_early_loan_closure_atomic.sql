-- ============================================================
-- VEL Group Finance — Migration 008: Atomic Early Loan Closure
-- ============================================================
-- Provides true ACID transactional guarantee for Individual Early Loan Closure.
-- 1. Acquires row-level write locks (SELECT ... FOR UPDATE) on member and loan cycle.
-- 2. Prevents concurrent double-settlements across multiple worker processes.
-- 3. Calculates exact 100% remaining scheduled repayment (no waiver/discount).
-- 4. Atomically inserts the collection receipt, updates member to Completed,
--    and updates loan cycle to Completed in a SINGLE PostgreSQL transaction.
-- 5. Native rollback: if any step fails, the entire transaction aborts with zero partial state.
-- ============================================================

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
    v_member RECORD;
    v_group RECORD;
    v_scheme RECORD;
    v_cycle RECORD;
    v_collector_id UUID;
    v_total_weeks INT;
    v_weekly_installment NUMERIC;
    v_contractual_repayment NUMERIC;
    v_total_paid_so_far NUMERIC;
    v_weeks_paid INT;
    v_remaining_weeks INT;
    v_early_closure_amount NUMERIC;
    v_starting_week INT;
    v_remarks TEXT;
    v_new_coll RECORD;
    v_existing_closure RECORD;
BEGIN
    -- 1. Validate settlement date (cannot be future date)
    IF p_settlement_date > CURRENT_DATE THEN
        RAISE EXCEPTION 'Settlement payment date cannot be in the future.';
    END IF;

    -- 2. Lock and fetch member (row-level lock prevents concurrent settlement)
    SELECT * INTO v_member
    FROM members
    WHERE id = p_member_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member not found.';
    END IF;

    IF v_member.status != 'Active' THEN
        RAISE EXCEPTION 'Member is in % status (must be Active).', v_member.status;
    END IF;

    -- 3. Lock and fetch latest active loan cycle
    SELECT * INTO v_cycle
    FROM loan_cycles
    WHERE member_id = p_member_id AND status = 'Active'
    ORDER BY cycle_number DESC
    LIMIT 1
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'No active loan cycle found for this member.';
    END IF;

    -- 4. Fetch group and scheme details
    SELECT * INTO v_group FROM groups WHERE id = v_member.group_id;
    SELECT * INTO v_scheme FROM schemes WHERE id = COALESCE(v_cycle.scheme_id, v_group.scheme_id);

    v_total_weeks := COALESCE(v_scheme.total_weeks, 18);
    v_weekly_installment := COALESCE(v_group.weekly_installment, v_scheme.weekly_installment, 760.00);
    v_contractual_repayment := v_weekly_installment * v_total_weeks;

    -- 5. Check if an early closure receipt already exists for this loan cycle
    SELECT * INTO v_existing_closure
    FROM collections
    WHERE loan_cycle_id = v_cycle.id
      AND payment_status = 'Paid'
      AND (remarks ILIKE '%early loan closure%' OR remarks ILIKE '%early closure%')
    LIMIT 1;

    IF FOUND THEN
        RAISE EXCEPTION 'Loan already settled early via Receipt %.', v_existing_closure.receipt_code;
    END IF;

    -- 6. Calculate total paid so far and remaining balance
    SELECT COALESCE(SUM(amount_paid), 0) INTO v_total_paid_so_far
    FROM collections
    WHERE loan_cycle_id = v_cycle.id AND payment_status = 'Paid';

    IF v_weekly_installment > 0 THEN
        v_weeks_paid := LEAST(v_total_weeks, FLOOR((v_total_paid_so_far + 0.01) / v_weekly_installment)::INT);
    ELSE
        v_weeks_paid := v_total_weeks;
    END IF;

    v_remaining_weeks := GREATEST(0, v_total_weeks - v_weeks_paid);
    v_early_closure_amount := GREATEST(0, v_contractual_repayment - v_total_paid_so_far);

    IF v_early_closure_amount <= 0 OR v_remaining_weeks = 0 THEN
        RAISE EXCEPTION 'Loan is already 100%% repaid.';
    END IF;

    -- 7. Resolve collector ID
    v_collector_id := p_collector_id;
    IF v_collector_id IS NULL THEN
        SELECT id INTO v_collector_id FROM collectors WHERE is_active = true ORDER BY collector_code LIMIT 1;
        IF v_collector_id IS NULL THEN
            SELECT id INTO v_collector_id FROM collectors ORDER BY created_at LIMIT 1;
        END IF;
    END IF;

    -- 8. Prepare remarks
    v_starting_week := CASE WHEN v_weeks_paid < v_total_weeks THEN v_weeks_paid + 1 ELSE v_total_weeks END;
    v_remarks := COALESCE(
        NULLIF(TRIM(p_remarks), ''),
        'Early Loan Closure - Settled ' || v_remaining_weeks || ' remaining installments (Weeks ' || v_starting_week || ' to ' || v_total_weeks || ') for Rs. ' || TO_CHAR(v_early_closure_amount, 'FM999,999,999.00') || ' on ' || p_settlement_date::TEXT
    );

    -- 9. Insert single settlement collection record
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
        v_total_weeks,
        p_settlement_date,
        v_early_closure_amount,
        'Paid',
        v_remarks
    )
    RETURNING * INTO v_new_coll;

    -- 10. Update member status to Completed
    UPDATE members
    SET status = 'Completed', updated_at = NOW()
    WHERE id = v_member.id;

    -- 11. Update loan cycle status to Completed
    UPDATE loan_cycles
    SET status = 'Completed', end_date = p_settlement_date, updated_at = NOW()
    WHERE id = v_cycle.id;

    -- 12. Return JSON summary
    RETURN jsonb_build_object(
        'member_id', v_member.id,
        'member_name', v_member.member_name,
        'member_code', v_member.member_code,
        'group_id', v_group.id,
        'group_name', v_group.group_name,
        'loan_cycle_id', v_cycle.id,
        'cycle_number', v_cycle.cycle_number,
        'settlement_date', p_settlement_date,
        'weeks_previously_paid', v_weeks_paid,
        'weeks_settled_by_closure', v_remaining_weeks,
        'total_weeks', v_total_weeks,
        'weekly_installment', v_weekly_installment,
        'total_contractual_amount', v_contractual_repayment,
        'amount_previously_paid', v_total_paid_so_far,
        'early_closure_amount', v_early_closure_amount,
        'final_total_paid', v_contractual_repayment,
        'outstanding_amount', 0.00,
        'member_status', 'Completed',
        'cycle_status', 'Completed',
        'receipt_id', v_new_coll.id,
        'receipt_code', v_new_coll.receipt_code,
        'remarks', v_remarks
    );
END;
$$;

COMMENT ON FUNCTION close_loan_early_atomic IS
'Atomically closes an active member loan early with row-level locks and ACID guarantee.';

-- ── Security & Permission Hardening ─────────────────────────
-- 1. Revoke public/unauthorized execution
REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM anon;
REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM authenticated;

-- 2. Grant execution strictly to backend service_role only
GRANT EXECUTE ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) TO service_role;

