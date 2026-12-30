-- ============================================================================
-- VEL Group Finance — Migration 011 (LOCAL ONLY — DO NOT EXECUTE ON PROD YET)
-- Prerequisite Global Cash Coordination, Authoritative Cash Check &
-- Atomic Expense Mutation RPC
-- ============================================================================
-- PURPOSE:
--   Provides a single shared PostgreSQL transaction-scoped advisory lock and
--   authoritative cash-balance reader so ALL cash-affecting writers
--   (renewals, disbursements, investments, expenses, cash settings, AND
--   collections inserts/updates/deletes/reversals) serialize in one strict
--   total lock order with zero AB/BA deadlock cycles.
--
-- CANONICAL TOTAL LOCK ORDER:
--   1. vel_group_finance_cash_ledger (advisory xact lock — acquired FIRST!)
--   2. schemes (FOR SHARE)
--   3. groups (ORDER BY id FOR UPDATE)
--   4. group_rounds (ORDER BY id FOR UPDATE)
--   5. customers (ORDER BY id FOR UPDATE)
--   6. members (ORDER BY id FOR UPDATE)
--   7. loan_cycles (ORDER BY id FOR UPDATE)
--   8. collections / loan_transactions / investments / expenses
--
-- NOTE ON TRIGGER EXECUTION ORDER:
--   PostgreSQL fires BEFORE triggers in alphabetical order by trigger name.
--   `trg_a_collections_cash_lock` is intentionally prefixed with `trg_a_` so it
--   ALWAYS fires BEFORE `trg_prevent_collection_overpayment` (Migration 009),
--   guaranteeing the cash lock is acquired BEFORE any `loan_cycles` row lock.
--
-- STRICT CASH POLICY:
--   - `settings['enforce_strict_cash_guard']` defaults to 'false' so ordinary
--     lending is NOT blocked without explicit approval.
--   - `renew_group_atomic()` (Migration 012) ALWAYS enforces strict cash checks.
--   - Does NOT bundle or depend on draft Migration 010.
-- ============================================================================

BEGIN;

-- 1. Canonical global cash advisory lock helper
CREATE OR REPLACE FUNCTION acquire_cash_ledger_lock()
RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('vel_group_finance_cash_ledger', 0));
END;
$$;

COMMENT ON FUNCTION acquire_cash_ledger_lock() IS
'Acquires the transaction-scoped global advisory lock coordinating ALL cash-affecting writes.';

-- 2. Authoritative Available Cash reader (mirrors DashboardService.get_summary())
CREATE OR REPLACE FUNCTION get_authoritative_available_cash(
    p_as_of_date DATE DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_opening_bal_raw TEXT;
    v_opening_date_raw TEXT;
    v_excluded_raw TEXT;
    v_offset_raw TEXT;
    v_settings_exp_raw TEXT;
    v_is_opening_active BOOLEAN := FALSE;
    v_opening_balance NUMERIC(12,2) := 0.00;
    v_opening_date DATE := NULL;
    v_migration_offset NUMERIC(12,2) := 0.00;
    v_excluded_ids UUID[] := ARRAY[]::UUID[];
    v_total_collections NUMERIC(12,2) := 0.00;
    v_period_collections NUMERIC(12,2) := 0.00;
    v_total_investments NUMERIC(12,2) := 0.00;
    v_period_investments NUMERIC(12,2) := 0.00;
    v_total_disbursements NUMERIC(12,2) := 0.00;
    v_period_disbursements NUMERIC(12,2) := 0.00;
    v_total_expenses NUMERIC(12,2) := 0.00;
    v_period_expenses NUMERIC(12,2) := 0.00;
    v_available_cash NUMERIC(12,2) := 0.00;
    v_has_expenses_table BOOLEAN := FALSE;
    v_settings_exp_json JSONB := '[]'::JSONB;
    v_table_exp_json JSONB := '[]'::JSONB;
BEGIN
    SELECT value INTO v_opening_bal_raw FROM settings WHERE key = 'opening_cash_balance';
    SELECT value INTO v_opening_date_raw FROM settings WHERE key = 'opening_cash_date';
    SELECT value INTO v_excluded_raw FROM settings WHERE key = 'opening_cash_excluded_loan_tx_ids';
    SELECT value INTO v_offset_raw FROM settings WHERE key = 'migration_offset_amount';
    SELECT value INTO v_settings_exp_raw FROM settings WHERE key = 'business_expenses';

    IF (NULLIF(TRIM(v_opening_bal_raw), '') IS NOT NULL)
       <> (NULLIF(TRIM(v_opening_date_raw), '') IS NOT NULL) THEN
        RAISE EXCEPTION 'Incomplete opening cash checkpoint configuration: both opening_cash_balance and opening_cash_date must be set together.';
    END IF;

    IF NULLIF(TRIM(v_opening_bal_raw), '') IS NOT NULL THEN
        v_is_opening_active := TRUE;
        v_opening_balance := TRIM(v_opening_bal_raw)::NUMERIC(12,2);
        v_opening_date := LEFT(TRIM(v_opening_date_raw), 10)::DATE;

        IF NULLIF(TRIM(v_excluded_raw), '') IS NOT NULL THEN
            SELECT COALESCE(ARRAY_AGG(elem::UUID), ARRAY[]::UUID[])
            INTO v_excluded_ids
            FROM jsonb_array_elements_text(v_excluded_raw::JSONB) AS elem
            WHERE NULLIF(TRIM(elem), '') IS NOT NULL;
        END IF;
    ELSIF NULLIF(TRIM(v_offset_raw), '') IS NOT NULL THEN
        v_migration_offset := TRIM(v_offset_raw)::NUMERIC(12,2);
    END IF;

    -- Collections (Paid only)
    SELECT
        COALESCE(SUM(amount_paid), 0.00),
        COALESCE(SUM(amount_paid) FILTER (
            WHERE NOT v_is_opening_active OR payment_date >= v_opening_date
        ), 0.00)
    INTO v_total_collections, v_period_collections
    FROM collections
    WHERE payment_status = 'Paid'
      AND (p_as_of_date IS NULL OR payment_date <= p_as_of_date);

    -- Investments
    SELECT
        COALESCE(SUM(amount), 0.00),
        COALESCE(SUM(amount) FILTER (
            WHERE NOT v_is_opening_active OR investment_date >= v_opening_date
        ), 0.00)
    INTO v_total_investments, v_period_investments
    FROM investments
    WHERE (p_as_of_date IS NULL OR investment_date <= p_as_of_date);

    -- Loan Disbursements (cash_given; excludes explicit checkpoint-excluded IDs from period)
    SELECT
        COALESCE(SUM(cash_given), 0.00),
        COALESCE(SUM(cash_given) FILTER (
            WHERE (NOT v_is_opening_active OR disbursement_date >= v_opening_date)
              AND (NOT v_is_opening_active OR NOT (id = ANY(v_excluded_ids)))
        ), 0.00)
    INTO v_total_disbursements, v_period_disbursements
    FROM loan_transactions
    WHERE (p_as_of_date IS NULL OR disbursement_date <= p_as_of_date);

    -- Expenses (merge settings['business_expenses'] + public.expenses if present, deduped by id; table wins)
    IF NULLIF(TRIM(v_settings_exp_raw), '') IS NOT NULL THEN
        v_settings_exp_json := v_settings_exp_raw::JSONB;
        IF jsonb_typeof(v_settings_exp_json) <> 'array' THEN
            RAISE EXCEPTION 'Malformed settings[business_expenses]: expected JSON array.';
        END IF;
    END IF;

    v_has_expenses_table := (to_regclass('public.expenses') IS NOT NULL);
    IF v_has_expenses_table THEN
        EXECUTE 'SELECT COALESCE(jsonb_agg(jsonb_build_object(''id'', id::TEXT, ''amount'', amount, ''date'', date::TEXT)), ''[]''::JSONB) FROM public.expenses'
        INTO v_table_exp_json;
    END IF;

    WITH all_exp AS (
        SELECT
            COALESCE(NULLIF(TRIM(e->>'id'), ''), '__settings_' || ord::TEXT) AS exp_id,
            COALESCE((e->>'amount')::NUMERIC(12,2), 0.00) AS amount,
            NULLIF(LEFT(TRIM(e->>'date'), 10), '')::DATE AS exp_date,
            1 AS src_prio
        FROM jsonb_array_elements(v_settings_exp_json) WITH ORDINALITY AS t(e, ord)
        UNION ALL
        SELECT
            COALESCE(NULLIF(TRIM(e->>'id'), ''), '__table_' || ord::TEXT) AS exp_id,
            COALESCE((e->>'amount')::NUMERIC(12,2), 0.00) AS amount,
            NULLIF(LEFT(TRIM(e->>'date'), 10), '')::DATE AS exp_date,
            2 AS src_prio
        FROM jsonb_array_elements(v_table_exp_json) WITH ORDINALITY AS t(e, ord)
    ),
    dedup AS (
        SELECT DISTINCT ON (exp_id) exp_id, amount, exp_date
        FROM all_exp
        ORDER BY exp_id, src_prio DESC
    )
    SELECT
        COALESCE(SUM(amount), 0.00),
        COALESCE(SUM(amount) FILTER (
            WHERE NOT v_is_opening_active OR (exp_date IS NOT NULL AND exp_date >= v_opening_date)
        ), 0.00)
    INTO v_total_expenses, v_period_expenses
    FROM dedup
    WHERE p_as_of_date IS NULL OR exp_date IS NULL OR exp_date <= p_as_of_date;

    IF v_is_opening_active THEN
        v_available_cash := v_opening_balance + v_period_collections + v_period_investments - v_period_disbursements - v_period_expenses;
    ELSE
        v_available_cash := (v_total_collections + v_total_investments - v_total_disbursements - v_total_expenses) + v_migration_offset;
    END IF;

    RETURN jsonb_build_object(
        'is_opening_cash_active', v_is_opening_active,
        'opening_cash_balance', v_opening_balance,
        'opening_cash_date', v_opening_date,
        'migration_offset', v_migration_offset,
        'total_collections', v_total_collections,
        'period_collections', v_period_collections,
        'total_investments', v_total_investments,
        'period_investments', v_period_investments,
        'total_disbursements', v_total_disbursements,
        'period_disbursements', v_period_disbursements,
        'total_expenses', v_total_expenses,
        'period_expenses', v_period_expenses,
        'available_cash', v_available_cash
    );
END;
$$;

-- 3. Strict cash-out assertion helper
CREATE OR REPLACE FUNCTION assert_sufficient_cash_for_outflow(
    p_cash_out NUMERIC(12,2),
    p_new_inflow NUMERIC(12,2) DEFAULT 0.00,
    p_context TEXT DEFAULT 'Cash outflow'
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_cash JSONB;
    v_available NUMERIC(12,2);
    v_effective NUMERIC(12,2);
    v_shortfall NUMERIC(12,2);
BEGIN
    PERFORM acquire_cash_ledger_lock();

    v_cash := get_authoritative_available_cash(NULL);
    v_available := (v_cash->>'available_cash')::NUMERIC(12,2);
    v_effective := v_available + COALESCE(p_new_inflow, 0.00);

    IF COALESCE(p_cash_out, 0.00) > v_effective THEN
        v_shortfall := p_cash_out - v_effective;
        RAISE EXCEPTION 'Insufficient available cash for %: required %, available % (existing cash: %, new owner investment: %), shortfall %.',
            p_context, p_cash_out, v_effective, v_available, COALESCE(p_new_inflow, 0.00), v_shortfall;
    END IF;

    RETURN v_cash || jsonb_build_object(
        'new_inflow', COALESCE(p_new_inflow, 0.00),
        'effective_available_cash', v_effective,
        'cash_out', COALESCE(p_cash_out, 0.00),
        'projected_remaining_cash', v_effective - COALESCE(p_cash_out, 0.00)
    );
END;
$$;

-- 4. Atomic business_expenses mutator (fixes cross-worker JSON read-modify-write lost updates!)
--    Writes safely to settings['business_expenses'] (and public.expenses if present) under global cash lock.
CREATE OR REPLACE FUNCTION mutate_business_expense_atomic(
    p_op TEXT,
    p_expense_id TEXT,
    p_payload JSONB DEFAULT '{}'::JSONB
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_raw TEXT;
    v_arr JSONB := '[]'::JSONB;
    v_out JSONB := '[]'::JSONB;
    v_elem JSONB;
    v_found BOOLEAN := FALSE;
    v_record JSONB := NULL;
    v_has_table BOOLEAN := FALSE;
    v_now_iso TEXT := TO_CHAR(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"');
BEGIN
    PERFORM acquire_cash_ledger_lock();

    v_has_table := (to_regclass('public.expenses') IS NOT NULL);
    SELECT value INTO v_raw FROM settings WHERE key = 'business_expenses' FOR UPDATE;
    IF NULLIF(TRIM(v_raw), '') IS NOT NULL THEN
        v_arr := v_raw::JSONB;
    END IF;

    IF p_op = 'insert' THEN
        v_record := jsonb_build_object(
            'id', p_expense_id,
            'amount', (p_payload->>'amount')::NUMERIC(12,2),
            'note', TRIM(COALESCE(p_payload->>'note', '')),
            'date', LEFT(TRIM(COALESCE(p_payload->>'date', (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE::TEXT)), 10),
            'category', COALESCE(NULLIF(TRIM(p_payload->>'category'), ''), 'General'),
            'created_at', COALESCE(NULLIF(TRIM(p_payload->>'created_at'), ''), v_now_iso)
        );
        IF v_has_table THEN
            EXECUTE 'INSERT INTO public.expenses (id, amount, note, date, category, created_at) VALUES ($1::UUID, $2::NUMERIC, $3, $4::DATE, $5, $6::TIMESTAMPTZ)'
            USING p_expense_id, (v_record->>'amount')::NUMERIC(12,2), v_record->>'note', (v_record->>'date')::DATE, v_record->>'category', (v_record->>'created_at')::TIMESTAMPTZ;
        ELSE
            v_out := jsonb_build_array(v_record) || v_arr;
            INSERT INTO settings (key, value, description, created_at, updated_at)
            VALUES ('business_expenses', v_out::TEXT, 'Business expenses and cash withdrawals list', NOW(), NOW())
            ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = NOW();
        END IF;
        RETURN jsonb_build_object('ok', TRUE, 'record', v_record);

    ELSIF p_op = 'update' THEN
        IF v_has_table THEN
            EXECUTE 'UPDATE public.expenses SET amount = COALESCE($2::NUMERIC, amount), note = COALESCE($3, note), date = COALESCE($4::DATE, date), category = COALESCE($5, category) WHERE id = $1::UUID RETURNING to_jsonb(expenses.*)'
            INTO v_record
            USING p_expense_id,
                CASE WHEN p_payload ? 'amount' THEN (p_payload->>'amount')::NUMERIC(12,2) ELSE NULL END,
                CASE WHEN p_payload ? 'note' THEN TRIM(p_payload->>'note') ELSE NULL END,
                CASE WHEN p_payload ? 'date' THEN LEFT(TRIM(p_payload->>'date'), 10)::DATE ELSE NULL END,
                CASE WHEN p_payload ? 'category' THEN COALESCE(NULLIF(TRIM(p_payload->>'category'), ''), 'General') ELSE NULL END;
            IF v_record IS NOT NULL THEN v_found := TRUE; END IF;
        END IF;

        FOR v_elem IN SELECT value FROM jsonb_array_elements(v_arr) LOOP
            IF COALESCE(v_elem->>'id', '') = p_expense_id THEN
                v_elem := v_elem || jsonb_strip_nulls(jsonb_build_object(
                    'amount', CASE WHEN p_payload ? 'amount' THEN (p_payload->>'amount')::NUMERIC(12,2) ELSE NULL END,
                    'note', CASE WHEN p_payload ? 'note' THEN TRIM(p_payload->>'note') ELSE NULL END,
                    'date', CASE WHEN p_payload ? 'date' THEN LEFT(TRIM(p_payload->>'date'), 10) ELSE NULL END,
                    'category', CASE WHEN p_payload ? 'category' THEN COALESCE(NULLIF(TRIM(p_payload->>'category'), ''), 'General') ELSE NULL END
                ));
                v_found := TRUE;
                IF v_record IS NULL THEN v_record := v_elem; END IF;
            END IF;
            v_out := v_out || jsonb_build_array(v_elem);
        END LOOP;

        IF v_found AND jsonb_array_length(v_arr) > 0 THEN
            UPDATE settings SET value = v_out::TEXT, updated_at = NOW() WHERE key = 'business_expenses';
        END IF;
        IF NOT v_found THEN
            RETURN jsonb_build_object('ok', FALSE, 'not_found', TRUE);
        END IF;
        RETURN jsonb_build_object('ok', TRUE, 'record', v_record);

    ELSIF p_op = 'delete' THEN
        IF v_has_table THEN
            EXECUTE 'DELETE FROM public.expenses WHERE id = $1::UUID RETURNING to_jsonb(expenses.*)'
            INTO v_record USING p_expense_id;
            IF v_record IS NOT NULL THEN v_found := TRUE; END IF;
        END IF;

        FOR v_elem IN SELECT value FROM jsonb_array_elements(v_arr) LOOP
            IF COALESCE(v_elem->>'id', '') = p_expense_id THEN
                v_found := TRUE;
            ELSE
                v_out := v_out || jsonb_build_array(v_elem);
            END IF;
        END LOOP;

        IF v_found AND jsonb_array_length(v_arr) > 0 THEN
            UPDATE settings SET value = v_out::TEXT, updated_at = NOW() WHERE key = 'business_expenses';
        END IF;
        RETURN jsonb_build_object('ok', TRUE, 'deleted', v_found);
    ELSE
        RAISE EXCEPTION 'Invalid mutate_business_expense_atomic op: %', p_op;
    END IF;
END;
$$;

-- 5. Global serialization trigger for ALL cash-affecting tables
--    (collections, loan_transactions, investments, expenses, cash settings).
--    Acquires `vel_group_finance_cash_ledger` BEFORE any row-level lock triggers.
CREATE OR REPLACE FUNCTION trg_serialize_cash_ledger()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_strict_flag TEXT;
    v_cash JSONB;
    v_avail NUMERIC(12,2);
    v_caller_role TEXT;
BEGIN
    IF TG_TABLE_NAME = 'settings' THEN
        IF COALESCE(NEW.key, OLD.key) NOT IN (
            'business_expenses',
            'opening_cash_balance',
            'opening_cash_date',
            'opening_cash_excluded_loan_tx_ids',
            'migration_offset_amount',
            'renewal_feature_enabled'
        ) THEN
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END IF;
    END IF;

    -- Acquire global cash advisory lock FIRST
    PERFORM acquire_cash_ledger_lock();

    -- Optional strict negative-cash guard for direct loan_transactions inserts
    -- (defaults to 'false'; renew_group_atomic() always enforces strict cash check).
    v_caller_role := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user);
    IF TG_TABLE_NAME = 'loan_transactions' AND TG_OP = 'INSERT'
       AND v_caller_role NOT IN ('postgres', 'supabase_admin')
       AND COALESCE(current_setting('vel.in_checked_renewal', true), '') <> 'true'
    THEN
        SELECT value INTO v_strict_flag FROM settings WHERE key = 'enforce_strict_cash_guard';
        IF LOWER(COALESCE(v_strict_flag, 'false')) = 'true' THEN
            v_cash := get_authoritative_available_cash(NULL);
            v_avail := (v_cash->>'available_cash')::NUMERIC(12,2);
            IF NEW.cash_given > v_avail THEN
                RAISE EXCEPTION 'Insufficient available cash for disbursement: required %, available %, shortfall %.',
                    NEW.cash_given, v_avail, (NEW.cash_given - v_avail);
            END IF;
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

-- Named `trg_a_collections_cash_lock` so PostgreSQL fires it ALPHABETICALLY BEFORE
-- `trg_prevent_collection_overpayment` (Migration 009) which locks `loan_cycles FOR UPDATE`!
DROP TRIGGER IF EXISTS trg_a_collections_cash_lock ON collections;
CREATE TRIGGER trg_a_collections_cash_lock
    BEFORE INSERT OR UPDATE OR DELETE ON collections
    FOR EACH ROW
    EXECUTE FUNCTION trg_serialize_cash_ledger();

DROP TRIGGER IF EXISTS trg_loan_transactions_cash_lock ON loan_transactions;
CREATE TRIGGER trg_loan_transactions_cash_lock
    BEFORE INSERT ON loan_transactions
    FOR EACH ROW
    EXECUTE FUNCTION trg_serialize_cash_ledger();

DROP TRIGGER IF EXISTS trg_investments_cash_lock ON investments;
CREATE TRIGGER trg_investments_cash_lock
    BEFORE INSERT OR UPDATE OR DELETE ON investments
    FOR EACH ROW
    EXECUTE FUNCTION trg_serialize_cash_ledger();

DROP TRIGGER IF EXISTS trg_settings_cash_lock ON settings;
CREATE TRIGGER trg_settings_cash_lock
    BEFORE INSERT OR UPDATE OR DELETE ON settings
    FOR EACH ROW
    EXECUTE FUNCTION trg_serialize_cash_ledger();

DO $$
BEGIN
    IF to_regclass('public.expenses') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS trg_expenses_cash_lock ON public.expenses';
        EXECUTE 'CREATE TRIGGER trg_expenses_cash_lock BEFORE INSERT OR UPDATE OR DELETE ON public.expenses FOR EACH ROW EXECUTE FUNCTION trg_serialize_cash_ledger()';
    END IF;
END $$;

-- 6. Strict privilege hardening (backend service_role ONLY)
REVOKE ALL ON FUNCTION acquire_cash_ledger_lock() FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION get_authoritative_available_cash(DATE) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION assert_sufficient_cash_for_outflow(NUMERIC, NUMERIC, TEXT) FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION mutate_business_expense_atomic(TEXT, TEXT, JSONB) FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION acquire_cash_ledger_lock() TO service_role;
GRANT EXECUTE ON FUNCTION get_authoritative_available_cash(DATE) TO service_role;
GRANT EXECUTE ON FUNCTION assert_sufficient_cash_for_outflow(NUMERIC, NUMERIC, TEXT) TO service_role;
GRANT EXECUTE ON FUNCTION mutate_business_expense_atomic(TEXT, TEXT, JSONB) TO service_role;

COMMIT;
