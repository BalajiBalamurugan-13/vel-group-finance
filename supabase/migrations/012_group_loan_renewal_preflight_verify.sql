-- ============================================================================
-- VEL Group Finance — Migration 012 Preflight & Post-Migration Verification
-- READ-ONLY — SAFE TO RUN ANYTIME (ZERO WRITES, ZERO HARDCODED COUNTS)
-- ============================================================================

-- ── 1. PREFLIGHT CHECKS (run BEFORE applying 011 & 012) ─────────────────────
SELECT 'preflight_duplicate_tx_per_cycle' AS check_name, COUNT(*) AS violation_count
FROM (
    SELECT loan_cycle_id FROM loan_transactions
    GROUP BY loan_cycle_id HAVING COUNT(*) > 1
) t;

SELECT 'preflight_duplicate_paid_week_per_cycle' AS check_name, COUNT(*) AS violation_count
FROM (
    SELECT loan_cycle_id, week_number FROM collections
    WHERE payment_status = 'Paid'
    GROUP BY loan_cycle_id, week_number HAVING COUNT(*) > 1
) t;

SELECT 'preflight_cycle_member_group_mismatch' AS check_name, COUNT(*) AS violation_count
FROM loan_cycles lc
JOIN members m ON m.id = lc.member_id
WHERE lc.group_id <> m.group_id;

SELECT 'preflight_collection_cycle_mismatch' AS check_name, COUNT(*) AS violation_count
FROM collections c
JOIN loan_cycles lc ON lc.id = c.loan_cycle_id
WHERE c.group_id <> lc.group_id OR c.member_id <> lc.member_id;

SELECT 'preflight_baseline_totals' AS check_name,
       (SELECT COUNT(*) FROM groups) AS total_groups,
       (SELECT COUNT(*) FROM members) AS total_members,
       (SELECT COUNT(*) FROM loan_cycles) AS total_cycles,
       (SELECT COUNT(*) FROM loan_transactions) AS total_txs,
       (SELECT COALESCE(SUM(loan_amount), 0) FROM loan_transactions) AS sum_loan_principal,
       (SELECT COALESCE(SUM(note_cost), 0) FROM loan_transactions) AS sum_note_cost,
       (SELECT COALESCE(SUM(cash_given), 0) FROM loan_transactions) AS sum_net_cash_disbursed,
       (SELECT COUNT(*) FROM collections WHERE payment_status = 'Paid') AS paid_collections_count,
       (SELECT COALESCE(SUM(amount_paid), 0) FROM collections WHERE payment_status = 'Paid') AS sum_paid_collections,
       (SELECT COUNT(*) FROM investments) AS investments_count,
       (SELECT COALESCE(SUM(amount), 0) FROM investments) AS sum_investments;

-- ── 2. POST-MIGRATION ZERO-DRIFT & INTEGRITY CHECKS (run AFTER 011 & 012) ───
SELECT 'post_groups_missing_current_round' AS check_name, COUNT(*) AS violation_count
FROM groups WHERE current_round_id IS NULL;

SELECT 'post_members_missing_customer' AS check_name, COUNT(*) AS violation_count
FROM members WHERE customer_id IS NULL;

SELECT 'post_cycles_missing_round_or_terms' AS check_name, COUNT(*) AS violation_count
FROM loan_cycles
WHERE round_id IS NULL OR customer_id IS NULL OR weekly_installment IS NULL;

SELECT 'post_investments_group_linked_missing_round' AS check_name, COUNT(*) AS violation_count
FROM investments
WHERE group_id IS NOT NULL AND round_id IS NULL;

SELECT 'post_round_member_count_delta' AS check_name,
       (SELECT COUNT(*) FROM group_round_members) - (SELECT COUNT(*) FROM members) AS delta;

SELECT 'post_customers_vs_members_delta' AS check_name,
       (SELECT COUNT(*) FROM customers) - (SELECT COUNT(*) FROM members) AS delta;

SELECT 'post_groups_with_multiple_active_rounds' AS check_name, COUNT(*) AS violation_count
FROM (
    SELECT group_id FROM group_rounds WHERE status = 'Active'
    GROUP BY group_id HAVING COUNT(*) > 1
) t;

SELECT 'post_customers_with_overlapping_active_loans' AS check_name, COUNT(*) AS violation_count
FROM (
    SELECT customer_id FROM loan_cycles WHERE status = 'Active' AND customer_id IS NOT NULL
    GROUP BY customer_id HAVING COUNT(*) > 1
) t;

SELECT 'post_completed_group_investments_preserved' AS check_name,
       COUNT(*) AS linked_inv_count,
       COALESCE(SUM(i.amount), 0) AS linked_inv_sum
FROM investments i
JOIN groups g ON g.id = i.group_id
WHERE g.status = 'Completed';

SELECT 'post_authoritative_cash' AS check_name,
       get_authoritative_available_cash(NULL) AS cash_snapshot;
