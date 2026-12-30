-- ============================================================================
-- VEL Group Finance — Migration 011 Standalone Rollback (PRE-012 ONLY)
-- ============================================================================
-- Must run AFTER `012_group_loan_renewal_rollback.sql` if reverting both 012 & 011.
-- ============================================================================

BEGIN;

DO $$
BEGIN
    IF to_regclass('public.group_rounds') IS NOT NULL THEN
        RAISE EXCEPTION 'Rollback Migration 012 first before rolling back Migration 011.';
    END IF;
END $$;

DROP TRIGGER IF EXISTS trg_a_collections_cash_lock ON collections;
DROP TRIGGER IF EXISTS trg_loan_transactions_cash_lock ON loan_transactions;
DROP TRIGGER IF EXISTS trg_investments_cash_lock ON investments;
DROP TRIGGER IF EXISTS trg_settings_cash_lock ON settings;

DO $$
BEGIN
    IF to_regclass('public.expenses') IS NOT NULL THEN
        EXECUTE 'DROP TRIGGER IF EXISTS trg_expenses_cash_lock ON public.expenses';
    END IF;
END $$;

DROP FUNCTION IF EXISTS trg_serialize_cash_ledger();
DROP FUNCTION IF EXISTS mutate_business_expense_atomic(TEXT, TEXT, JSONB);
DROP FUNCTION IF EXISTS assert_sufficient_cash_for_outflow(NUMERIC, NUMERIC, TEXT);
DROP FUNCTION IF EXISTS get_authoritative_available_cash(DATE);
DROP FUNCTION IF EXISTS acquire_cash_ledger_lock();

COMMIT;
