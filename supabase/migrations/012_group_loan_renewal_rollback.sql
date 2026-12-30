-- ============================================================================
-- VEL Group Finance — Migration 012 Complete Self-Contained Safe Rollback
-- ============================================================================
-- SAFETY RULE:
--   Only safe BEFORE any real group renewal has occurred.
--   Automatically HARD-ABORTS if any round_number > 1, cycle_number > 1,
--   multi-group customer_id link, or renewal idempotency key exists.
--
-- RESTORES (zero manual re-apply needed!):
--   1. Exact pre-012 `close_loan_early_atomic()` definition (Migration 009)
--      with strict `service_role`-only execute grants.
--   2. Exact pre-012 readable views (Migrations 002 & 004) with strict
--      `REVOKE ALL FROM PUBLIC, anon, authenticated; GRANT SELECT TO service_role`.
--   3. Removes `settings['renewal_feature_enabled']` rollout gate key.
--   4. Leaves Migration 011 intact (or run `011_cash_guard_coordination_rollback.sql`
--      afterwards to revert 011 too).
-- ============================================================================

BEGIN;

DO $$
DECLARE
    v_renewed_rounds INT := 0;
    v_renewed_cycles INT := 0;
    v_multi_member_customers INT := 0;
    v_renew_idemp INT := 0;
BEGIN
    IF to_regclass('public.group_rounds') IS NOT NULL THEN
        SELECT COUNT(*) INTO v_renewed_rounds FROM group_rounds WHERE round_number > 1;
    END IF;
    SELECT COUNT(*) INTO v_renewed_cycles FROM loan_cycles WHERE cycle_number > 1;
    IF to_regclass('public.members') IS NOT NULL THEN
        SELECT COUNT(*) INTO v_multi_member_customers FROM (
            SELECT customer_id FROM members WHERE customer_id IS NOT NULL
            GROUP BY customer_id HAVING COUNT(*) > 1
        ) t;
    END IF;
    IF to_regclass('public.group_renewal_idempotency_keys') IS NOT NULL THEN
        SELECT COUNT(*) INTO v_renew_idemp FROM group_renewal_idempotency_keys;
    END IF;

    IF v_renewed_rounds > 0 OR v_renewed_cycles > 0 OR v_multi_member_customers > 0 OR v_renew_idemp > 0 THEN
        RAISE EXCEPTION
            'UNSAFE ROLLBACK BLOCKED: Real renewal data exists (rounds>1: %, cycles>1: %, multi-group customers: %, idempotency keys: %). '
            'Pause renewals via settings[renewal_feature_enabled] = false instead of rolling back to legacy schema/code.',
            v_renewed_rounds, v_renewed_cycles, v_multi_member_customers, v_renew_idemp;
    END IF;
END $$;

-- 1. Drop triggers installed by Migration 012
DROP TRIGGER IF EXISTS trg_groups_after_insert_round ON groups;
DROP TRIGGER IF EXISTS trg_groups_after_update_sync_round ON groups;
DROP TRIGGER IF EXISTS trg_members_before_insert_customer ON members;
DROP TRIGGER IF EXISTS trg_members_after_insert_grm ON members;
DROP TRIGGER IF EXISTS trg_loan_cycles_before_insert_round ON loan_cycles;
DROP TRIGGER IF EXISTS trg_loan_cycles_after_write_grm ON loan_cycles;
DROP TRIGGER IF EXISTS trg_investments_protect_history ON investments;
DROP TRIGGER IF EXISTS trg_groups_protect_renewed_metadata ON groups;
DROP TRIGGER IF EXISTS trg_collections_protect_prior_rounds ON collections;

-- 2. Drop new RPCs & trigger functions
DROP FUNCTION IF EXISTS renew_group_atomic(UUID, JSONB, TEXT, TEXT);
DROP FUNCTION IF EXISTS add_member_to_renewed_round_atomic(UUID, JSONB, TEXT, TEXT);
DROP FUNCTION IF EXISTS set_renewal_feature_enabled(BOOLEAN, TEXT);
DROP FUNCTION IF EXISTS trg_groups_ensure_initial_round();
DROP FUNCTION IF EXISTS trg_groups_sync_current_round();
DROP FUNCTION IF EXISTS trg_members_ensure_customer_before();
DROP FUNCTION IF EXISTS trg_members_ensure_round_member_after();
DROP FUNCTION IF EXISTS trg_loan_cycles_populate_round_before();
DROP FUNCTION IF EXISTS trg_loan_cycles_link_grm_after();
DROP FUNCTION IF EXISTS trg_investments_protect_history();
DROP FUNCTION IF EXISTS trg_groups_protect_renewed_metadata();
DROP FUNCTION IF EXISTS trg_collections_protect_prior_rounds();

-- 3. Drop views that depend on added columns
DROP VIEW IF EXISTS v_group_rounds_readable;
DROP VIEW IF EXISTS v_groups_readable;
DROP VIEW IF EXISTS v_investments_readable;
DROP VIEW IF EXISTS v_loan_cycles_readable;
DROP VIEW IF EXISTS v_collections_readable;
DROP VIEW IF EXISTS v_loan_transactions_readable;

-- 4. Drop unique indexes & constraints added by Migration 012
DROP INDEX IF EXISTS uq_loan_cycles_one_active_per_customer;
DROP INDEX IF EXISTS uq_collections_paid_cycle_week;
DROP INDEX IF EXISTS uq_investments_idempotency_key;

ALTER TABLE groups DROP CONSTRAINT IF EXISTS groups_current_round_same_group_fkey;
ALTER TABLE groups DROP CONSTRAINT IF EXISTS groups_current_round_number_positive;
ALTER TABLE loan_cycles DROP CONSTRAINT IF EXISTS loan_cycles_round_same_group_fkey;
ALTER TABLE loan_cycles DROP CONSTRAINT IF EXISTS loan_cycles_round_member_unique;
ALTER TABLE loan_cycles DROP CONSTRAINT IF EXISTS loan_cycles_weekly_installment_positive;
ALTER TABLE loan_cycles DROP CONSTRAINT IF EXISTS loan_cycles_joined_week_positive;
ALTER TABLE loan_transactions DROP CONSTRAINT IF EXISTS loan_transactions_loan_cycle_unique;
ALTER TABLE investments DROP CONSTRAINT IF EXISTS investments_round_same_group_fkey;

-- 5. Drop additive columns
ALTER TABLE groups DROP COLUMN IF EXISTS current_round_id;
ALTER TABLE groups DROP COLUMN IF EXISTS current_round_number;
ALTER TABLE members DROP COLUMN IF EXISTS customer_id;
ALTER TABLE loan_cycles DROP COLUMN IF EXISTS round_id;
ALTER TABLE loan_cycles DROP COLUMN IF EXISTS customer_id;
ALTER TABLE loan_cycles DROP COLUMN IF EXISTS weekly_installment;
ALTER TABLE loan_cycles DROP COLUMN IF EXISTS joined_week;
ALTER TABLE loan_cycles DROP COLUMN IF EXISTS joined_date;
ALTER TABLE investments DROP COLUMN IF EXISTS round_id;
ALTER TABLE investments DROP COLUMN IF EXISTS idempotency_key;

-- 6. Drop new tables & rollout gate setting
DROP TABLE IF EXISTS member_onboarding_idempotency_keys;
DROP TABLE IF EXISTS group_renewal_idempotency_keys;
DROP TABLE IF EXISTS group_round_members;
DROP TABLE IF EXISTS group_rounds;
DROP TABLE IF EXISTS customers;
DELETE FROM settings WHERE key = 'renewal_feature_enabled';

-- 7. Restore exact Migration 009 close_loan_early_atomic() definition & grants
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
    IF p_settlement_date > (NOW() AT TIME ZONE 'Asia/Kolkata')::date THEN
        RAISE EXCEPTION 'Settlement payment date cannot be in the future.';
    END IF;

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

    IF v_scheme_id IS NOT NULL THEN
        SELECT * INTO v_scheme FROM schemes WHERE id = v_scheme_id FOR SHARE;
    END IF;

    SELECT * INTO v_group FROM groups WHERE id = v_group_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Group not found for member.';
    END IF;

    PERFORM id FROM members WHERE group_id = v_group_id ORDER BY id FOR UPDATE;

    SELECT * INTO v_member FROM members WHERE id = p_member_id;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Member not found.';
    END IF;
    IF v_member.status != 'Active' THEN
        RAISE EXCEPTION 'Member is in % status (must be Active).', v_member.status;
    END IF;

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

    IF v_scheme.id IS NULL OR v_scheme.id <> COALESCE(v_cycle.scheme_id, v_group.scheme_id) THEN
        SELECT * INTO v_scheme FROM schemes WHERE id = COALESCE(v_cycle.scheme_id, v_group.scheme_id);
    END IF;

    IF v_scheme.id IS NULL THEN
        RAISE EXCEPTION 'Loan scheme configuration not found.';
    END IF;

    v_total_weeks := v_scheme.total_weeks;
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
        loan_cycle_id, member_id, group_id, collector_id,
        week_number, payment_date, amount_paid, payment_status, remarks
    ) VALUES (
        v_cycle.id, v_member.id, v_cycle.group_id, v_collector_id,
        v_starting_week, p_settlement_date, v_early_closure_amount, 'Paid', v_remarks
    )
    RETURNING * INTO v_new_coll;

    UPDATE members SET status = 'Completed', updated_at = NOW() WHERE id = v_member.id;
    UPDATE loan_cycles SET status = 'Completed', end_date = p_settlement_date, updated_at = NOW() WHERE id = v_cycle.id;

    v_group_status := v_group.status;
    IF v_group.status = 'Active' THEN
        SELECT COUNT(*)::INT, COUNT(*) FILTER (WHERE status NOT IN ('Completed', 'Closed'))::INT
        INTO v_grp_member_count, v_grp_bad_member_count
        FROM members WHERE group_id = v_group.id;

        SELECT COUNT(*)::INT INTO v_grp_missing_cycle_count
        FROM members m
        WHERE m.group_id = v_group.id
          AND NOT EXISTS (SELECT 1 FROM loan_cycles lc WHERE lc.member_id = m.id);

        WITH grp_cycles AS (
            SELECT lc.id, lc.status, s.weekly_installment, s.total_weeks,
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
            COUNT(*) FILTER (WHERE status NOT IN ('Completed', 'Closed') OR weekly_installment IS NULL OR total_weeks IS NULL OR weekly_installment <= 0 OR total_weeks <= 0)::INT,
            COUNT(*) FILTER (WHERE weekly_installment IS NOT NULL AND total_weeks IS NOT NULL AND paid_total < (weekly_installment * total_weeks))::INT
        INTO v_grp_cycle_count, v_grp_bad_cycle_count, v_grp_owing_cycle_count
        FROM grp_cycles;

        IF v_grp_member_count >= 1 AND v_grp_cycle_count >= 1 AND v_grp_bad_member_count = 0
           AND v_grp_missing_cycle_count = 0 AND v_grp_bad_cycle_count = 0 AND v_grp_owing_cycle_count = 0
        THEN
            UPDATE groups SET status = 'Completed', updated_at = NOW() WHERE id = v_group.id AND status = 'Active';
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

REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) TO service_role;

-- 8. Restore exact pre-012 readable views (Migrations 002 & 004) with locked-down privileges
CREATE VIEW v_collections_readable AS
SELECT
    c.id, c.receipt_code, c.week_number, c.amount_paid, c.payment_status,
    c.payment_date, c.remarks, c.created_at,
    c.member_id, m.member_code, m.member_name, m.phone_number,
    c.group_id, g.group_code, g.group_name, g.location,
    c.loan_cycle_id, lc.cycle_code, lc.cycle_number,
    c.collector_id, col.collector_code, col.collector_name
FROM collections c
LEFT JOIN members m ON c.member_id = m.id
LEFT JOIN groups g ON c.group_id = g.id
LEFT JOIN loan_cycles lc ON c.loan_cycle_id = lc.id
LEFT JOIN collectors col ON c.collector_id = col.id;

CREATE VIEW v_loan_transactions_readable AS
SELECT
    lt.id, lt.transaction_code, lt.loan_amount, lt.note_cost, lt.cash_given,
    lt.disbursement_date, lt.remarks, lt.created_at,
    lt.member_id, m.member_code, m.member_name,
    lt.loan_cycle_id, lc.cycle_code, lc.cycle_number,
    lc.group_id, g.group_code, g.group_name
FROM loan_transactions lt
LEFT JOIN members m ON lt.member_id = m.id
LEFT JOIN loan_cycles lc ON lt.loan_cycle_id = lc.id
LEFT JOIN groups g ON lc.group_id = g.id;

CREATE VIEW v_investments_readable AS
SELECT
    id, investment_code, investment_type, amount, investment_date,
    description, group_id, created_at, updated_at
FROM investments;

CREATE VIEW v_groups_readable AS
SELECT
    g.id, g.group_code, g.group_name, g.location, g.start_date, g.status,
    g.funding_source, g.recycled_sub_type, g.owner_investment_amount,
    g.remarks, g.created_at, g.updated_at,
    g.scheme_id, s.scheme_code, s.scheme_name, s.loan_amount,
    s.weekly_installment, s.total_weeks, s.note_cost
FROM groups g
LEFT JOIN schemes s ON g.scheme_id = s.id;

CREATE VIEW v_loan_cycles_readable AS
SELECT
    lc.id, lc.cycle_code, lc.cycle_number, lc.status, lc.start_date, lc.end_date,
    lc.created_at, lc.updated_at,
    lc.member_id, m.member_code, m.member_name,
    lc.group_id, g.group_code, g.group_name, g.location,
    lc.scheme_id, s.scheme_code, s.scheme_name, s.loan_amount,
    s.weekly_installment, s.total_weeks
FROM loan_cycles lc
LEFT JOIN members m ON lc.member_id = m.id
LEFT JOIN groups g ON lc.group_id = g.id
LEFT JOIN schemes s ON lc.scheme_id = s.id;

-- Lock down ALL recreated views (no PII exposed to anon/authenticated)
REVOKE ALL ON TABLE v_collections_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_loan_transactions_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_investments_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_groups_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_loan_cycles_readable FROM PUBLIC, anon, authenticated;

GRANT SELECT ON TABLE v_collections_readable TO service_role;
GRANT SELECT ON TABLE v_loan_transactions_readable TO service_role;
GRANT SELECT ON TABLE v_investments_readable TO service_role;
GRANT SELECT ON TABLE v_groups_readable TO service_role;
GRANT SELECT ON TABLE v_loan_cycles_readable TO service_role;

COMMIT;
