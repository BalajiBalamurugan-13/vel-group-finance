-- =============================================================================
-- VEL GROUP FINANCE — October 18, 2026 Week-Number Correction
-- STATUS: TRANSACTION EXECUTED AND COMMITTED IN PRODUCTION
-- =============================================================================
--
-- TARGET: 19 collection records from the October 18, 2026 recording operation.
--   • 11 records in groups started 2026-10-04: week_number 2 → 3
--   •  8 records in groups started 2026-09-27: week_number 3 → 4
--
-- AUDIT & SAFETY VERIFICATION:
--   1. Explicit transaction (BEGIN ... COMMIT).
--   2. Enforces execution as 'postgres' or 'supabase_admin' role (required by
--      the prevent_financial_record_mutation() trigger).
--   3. Row-level locking: Acquires exclusive row locks (FOR UPDATE) on exactly
--      the 19 target rows to prevent any concurrent modification between
--      precondition checks and execution.
--   4. Precondition verification: Exactly 11 Week 2 records and 8 Week 3 records
--      must exist matching the target UUIDs, payment_date='2026-10-18', and
--      payment_status='Paid'. Aborts if any count or value mismatches.
--   5. NULL-safe validations: Uses IS DISTINCT FROM to guarantee detection of
--      any unexpected values, including NULLs.
--   6. Status-agnostic collision check: Aborts if any destination week (Week 3 or 4)
--      has a collection record under ANY payment status (Paid, Pending, Partial, Waived)
--      for any of the 19 affected loan cycles.
--   7. Targeted UPDATE statements: Only updates collections.week_number.
--      Zero modifications to amount_paid, payment_date, member_id, loan_cycle_id,
--      group_id, collector_id, or any other financial column.
--   8. Strict row-count assertions: Verifies exactly 11 rows and 8 rows updated.
--   9. Postcondition verification: Confirms 0 duplicates for the affected loan cycles
--      and 0 duplicates globally before transaction commit.
--  10. Strict loan-cycle continuity check: Validates that each affected cycle
--      forms an exact consecutive sequence [1, 2, ..., N] with no gaps and no duplicates.
--  11. Targeted inspection query: Returns all 19 updated rows with member,
--      group, and loan cycle context for final visual confirmation.
-- =============================================================================

BEGIN;

DO $$
DECLARE
    v_user TEXT;
    v_w2_target_count INTEGER;
    v_w3_target_count INTEGER;
    v_invalid_status_date_count INTEGER;
    v_w3_dest_collisions INTEGER;
    v_w4_dest_collisions INTEGER;
    v_updated_w2_to_w3 INTEGER;
    v_updated_w3_to_w4 INTEGER;
    v_post_check_w2_remaining INTEGER;
    v_post_check_w3_remaining INTEGER;
    v_post_target_cycle_dupes INTEGER;
    v_post_global_dupes INTEGER;

    -- The 11 target IDs to be updated from Week 2 to Week 3
    -- (Groups: Palayapalayam 3 [3], Ilanthopu 1 [3], Perunthotam 2 [5])
    v_w2_ids UUID[] := ARRAY[
        '05dd93fa-3b8e-4e0c-be4f-bd91173b4756'::UUID, -- Palayapalayam 3 | பிரியதர்ஷினி (M-0142)
        'bbdbd684-6691-4d0a-b3f5-38e7619f332f'::UUID, -- Palayapalayam 3 | மெர்லின் (M-0143)
        '38ddb082-4a7f-4b8b-af3c-e1a23a671177'::UUID, -- Palayapalayam 3 | வனிதா (M-0144)
        '5c2295db-d3b1-44a1-b10e-34b1260faf0d'::UUID, -- Ilanthopu 1     | சித்ரா (M-0145)
        '0d367307-9425-432d-b53e-ed3bad9936fb'::UUID, -- Ilanthopu 1     | சங்கரி (M-0146)
        '8ac1fee8-6de9-4cee-b700-75f31f9ac527'::UUID, -- Ilanthopu 1     | சிந்துஜா (M-0147)
        'a0610ac6-cb2a-4cf0-9b71-d41fdacd2cc5'::UUID, -- Perunthotam 2   | சங்கீதா (M-0148)
        'f1c6dc9c-4cb0-4faa-b0d2-25ca0bd2f489'::UUID, -- Perunthotam 2   | செல்வகுமாரி (M-0149)
        '29b36652-034a-410e-8a1c-5d742b1158ec'::UUID, -- Perunthotam 2   | பானுமதி (M-0150)
        'bd8a06dd-6d36-4462-9ca9-f095186ae95b'::UUID, -- Perunthotam 2   | வாசுகி (M-0151)
        '3ad6ba78-04f2-4d31-b06b-137d949b3dd5'::UUID  -- Perunthotam 2   | தமிழரசி (M-0152)
    ];

    -- The 8 target IDs to be updated from Week 3 to Week 4
    -- (Groups: Kadaikkan Vinayaganallur 5 [3], Thirunagiri 5 [5])
    v_w3_ids UUID[] := ARRAY[
        '74fd7730-3f89-49fc-8851-c29929d1c9d2'::UUID, -- Kadaikkan Vinayaganallur 5 | கிருத்திகா (M-0134)
        '875fde29-89ea-4f2e-ab1f-1b962de44f1e'::UUID, -- Kadaikkan Vinayaganallur 5 | ரேவதி (M-0135)
        '9c9f2111-268d-440a-be83-02cd48847811'::UUID, -- Kadaikkan Vinayaganallur 5 | செல்வி (M-0136)
        '43f1f9ca-cbfd-49cd-9ebb-b5411715164d'::UUID, -- Thirunagiri 5              | கிருத்திகா (M-0137)
        'd88dce8c-78c3-440e-9abf-3ef783e9b4d2'::UUID, -- Thirunagiri 5              | வசுமதி (M-0138)
        '456924f2-1921-4119-9c34-33082802a08c'::UUID, -- Thirunagiri 5              | வேம்பு (M-0139)
        '966c8fd5-cea4-48f6-9541-6de94c960b02'::UUID, -- Thirunagiri 5              | சங்கீதா (M-0140)
        '0dd019e2-9d10-4ae5-ac33-4654d75cae7e'::UUID  -- Thirunagiri 5              | காளியம்மாள் (M-0141)
    ];

    v_affected_cycles UUID[];
BEGIN
    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 1: Verify current database role
    -- ─────────────────────────────────────────────────────────────────────────
    v_user := current_user;
    IF v_user NOT IN ('postgres', 'supabase_admin') THEN
        RAISE EXCEPTION
            'SAFETY ABORT: This script must be executed as postgres or supabase_admin. Current user is "%". '
            'Non-admin roles will be blocked by prevent_financial_record_mutation().',
            v_user;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 2: Acquire exclusive row-level locks on all 19 target records
    -- Prevents concurrent modifications between validation and update.
    -- ─────────────────────────────────────────────────────────────────────────
    PERFORM id
    FROM collections
    WHERE id = ANY(v_w2_ids || v_w3_ids)
    FOR UPDATE;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 3: Precondition check — Verify target records exist with exact state
    -- ─────────────────────────────────────────────────────────────────────────
    -- Check 3a: Count of Week 2 records
    SELECT COUNT(*)
    INTO v_w2_target_count
    FROM collections
    WHERE id = ANY(v_w2_ids)
      AND week_number = 2
      AND payment_date = '2026-10-18'::DATE
      AND payment_status = 'Paid';

    IF v_w2_target_count <> 11 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE: Expected exactly 11 Week 2 records with payment_date=2026-10-18 and status=Paid, found %.',
            v_w2_target_count;
    END IF;

    -- Check 3b: Count of Week 3 records
    SELECT COUNT(*)
    INTO v_w3_target_count
    FROM collections
    WHERE id = ANY(v_w3_ids)
      AND week_number = 3
      AND payment_date = '2026-10-18'::DATE
      AND payment_status = 'Paid';

    IF v_w3_target_count <> 8 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE: Expected exactly 8 Week 3 records with payment_date=2026-10-18 and status=Paid, found %.',
            v_w3_target_count;
    END IF;

    -- Check 3c: NULL-safe check — Verify no target ID has invalid date or status (catches NULLs)
    SELECT COUNT(*)
    INTO v_invalid_status_date_count
    FROM collections
    WHERE id = ANY(v_w2_ids || v_w3_ids)
      AND (payment_date IS DISTINCT FROM '2026-10-18'::DATE
           OR payment_status IS DISTINCT FROM 'Paid');

    IF v_invalid_status_date_count <> 0 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE: Found % target record(s) with invalid payment_date, non-Paid status, or NULL.',
            v_invalid_status_date_count;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 4: Precondition check — Status-agnostic destination week collision check
    -- Checks for ANY existing record (Paid, Pending, Partial, Waived) in destination week
    -- ─────────────────────────────────────────────────────────────────────────
    -- Check destination Week 3 collisions across the 11 target cycles
    SELECT COUNT(*)
    INTO v_w3_dest_collisions
    FROM collections c_existing
    WHERE c_existing.loan_cycle_id IN (
        SELECT loan_cycle_id FROM collections WHERE id = ANY(v_w2_ids)
    )
    AND c_existing.week_number = 3;

    IF v_w3_dest_collisions <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: Found % existing collection record(s) with destination week_number=3 for the 11 target cycles.',
            v_w3_dest_collisions;
    END IF;

    -- Check destination Week 4 collisions across the 8 target cycles
    SELECT COUNT(*)
    INTO v_w4_dest_collisions
    FROM collections c_existing
    WHERE c_existing.loan_cycle_id IN (
        SELECT loan_cycle_id FROM collections WHERE id = ANY(v_w3_ids)
    )
    AND c_existing.week_number = 4;

    IF v_w4_dest_collisions <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: Found % existing collection record(s) with destination week_number=4 for the 8 target cycles.',
            v_w4_dest_collisions;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 5: Execute targeted updates
    -- ─────────────────────────────────────────────────────────────────────────
    -- Update 1: Week 2 → Week 3 (11 records)
    UPDATE collections
    SET week_number = 3
    WHERE id = ANY(v_w2_ids)
      AND week_number = 2
      AND payment_date = '2026-10-18'::DATE
      AND payment_status = 'Paid';

    GET DIAGNOSTICS v_updated_w2_to_w3 = ROW_COUNT;
    IF v_updated_w2_to_w3 <> 11 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE: Expected exactly 11 rows updated for Week 2 -> Week 3, actual updated: %.',
            v_updated_w2_to_w3;
    END IF;

    -- Update 2: Week 3 → Week 4 (8 records)
    UPDATE collections
    SET week_number = 4
    WHERE id = ANY(v_w3_ids)
      AND week_number = 3
      AND payment_date = '2026-10-18'::DATE
      AND payment_status = 'Paid';

    GET DIAGNOSTICS v_updated_w3_to_w4 = ROW_COUNT;
    IF v_updated_w3_to_w4 <> 8 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE: Expected exactly 8 rows updated for Week 3 -> Week 4, actual updated: %.',
            v_updated_w3_to_w4;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 6: Postcondition validation before commit
    -- ─────────────────────────────────────────────────────────────────────────
    -- Verify 0 target records remain at Week 2
    SELECT COUNT(*)
    INTO v_post_check_w2_remaining
    FROM collections
    WHERE id = ANY(v_w2_ids)
      AND week_number = 2;

    IF v_post_check_w2_remaining <> 0 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: % target records still remain at week_number=2.',
            v_post_check_w2_remaining;
    END IF;

    -- Verify 0 target records remain at Week 3 (for the 8 Week 3 -> 4 records)
    SELECT COUNT(*)
    INTO v_post_check_w3_remaining
    FROM collections
    WHERE id = ANY(v_w3_ids)
      AND week_number = 3;

    IF v_post_check_w3_remaining <> 0 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: % target records still remain at week_number=3.',
            v_post_check_w3_remaining;
    END IF;

    -- Collect all 19 loan cycle IDs for targeted duplicate check
    SELECT ARRAY_AGG(DISTINCT loan_cycle_id)
    INTO v_affected_cycles
    FROM collections
    WHERE id = ANY(v_w2_ids || v_w3_ids);

    -- Check for duplicate week numbers in the 19 affected loan cycles (across ANY status)
    SELECT COUNT(*)
    INTO v_post_target_cycle_dupes
    FROM (
        SELECT loan_cycle_id, week_number
        FROM collections
        WHERE loan_cycle_id = ANY(v_affected_cycles)
        GROUP BY loan_cycle_id, week_number
        HAVING COUNT(*) > 1
    ) sub;

    IF v_post_target_cycle_dupes <> 0 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: Found % duplicate (loan_cycle_id, week_number) pairs among affected cycles.',
            v_post_target_cycle_dupes;
    END IF;

    -- Check for duplicate week numbers globally across the entire database (Paid collections)
    SELECT COUNT(*)
    INTO v_post_global_dupes
    FROM (
        SELECT loan_cycle_id, week_number
        FROM collections
        WHERE payment_status = 'Paid'
        GROUP BY loan_cycle_id, week_number
        HAVING COUNT(*) > 1
    ) sub;

    IF v_post_global_dupes <> 0 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: Found % duplicate (loan_cycle_id, week_number) pairs globally in collections.',
            v_post_global_dupes;
    END IF;

    RAISE NOTICE 'SUCCESS: All 19 records successfully updated and verified. 11 rows (W2->W3) + 8 rows (W3->W4). Zero duplicates remain.';
END $$;

COMMIT;


-- =============================================================================
-- POST-EXECUTION TARGETED VERIFICATION QUERY
-- =============================================================================
-- Run this query after the transaction commits to inspect the final state
-- of all 19 corrected records and their parent member/group entities.
-- Expected output:
--   • 11 rows with week_number = 3
--   •  8 rows with week_number = 4
--   • Total rows: 19
-- =============================================================================

SELECT
    c.id AS collection_id,
    g.group_name,
    m.member_code,
    m.member_name,
    c.payment_date,
    c.week_number AS corrected_week_number,
    c.amount_paid,
    c.payment_status,
    c.loan_cycle_id,
    c.created_at
FROM collections c
JOIN members m ON c.member_id = m.id
JOIN groups g ON c.group_id = g.id
WHERE c.id IN (
    -- Palayapalayam 3 (3 members, now Week 3)
    '05dd93fa-3b8e-4e0c-be4f-bd91173b4756',
    'bbdbd684-6691-4d0a-b3f5-38e7619f332f',
    '38ddb082-4a7f-4b8b-af3c-e1a23a671177',
    -- Ilanthopu 1 (3 members, now Week 3)
    '5c2295db-d3b1-44a1-b10e-34b1260faf0d',
    '0d367307-9425-432d-b53e-ed3bad9936fb',
    '8ac1fee8-6de9-4cee-b700-75f31f9ac527',
    -- Perunthotam 2 (5 members, now Week 3)
    'a0610ac6-cb2a-4cf0-9b71-d41fdacd2cc5',
    'f1c6dc9c-4cb0-4faa-b0d2-25ca0bd2f489',
    '29b36652-034a-410e-8a1c-5d742b1158ec',
    'bd8a06dd-6d36-4462-9ca9-f095186ae95b',
    '3ad6ba78-04f2-4d31-b06b-137d949b3dd5',
    -- Kadaikkan Vinayaganallur 5 (3 members, now Week 4)
    '74fd7730-3f89-49fc-8851-c29929d1c9d2',
    '875fde29-89ea-4f2e-ab1f-1b962de44f1e',
    '9c9f2111-268d-440a-be83-02cd48847811',
    -- Thirunagiri 5 (5 members, now Week 4)
    '43f1f9ca-cbfd-49cd-9ebb-b5411715164d',
    'd88dce8c-78c3-440e-9abf-3ef783e9b4d2',
    '456924f2-1921-4119-9c34-33082802a08c',
    '966c8fd5-cea4-48f6-9541-6de94c960b02',
    '0dd019e2-9d10-4ae5-ac33-4654d75cae7e'
)
ORDER BY c.week_number, g.group_name, m.member_code;


-- =============================================================================
-- POST-EXECUTION LOAN-CYCLE CONTINUITY VERIFICATION
-- =============================================================================
-- Mathematically airtight consecutive installment validation:
--   1. min_week = 1 (starts at Week 1)
--   2. max_week = total_paid_installments (reaches Week N)
--   3. distinct_weeks = total_paid_installments (Pigeonhole: zero duplicates)
--   4. recorded_weeks = ARRAY(1, 2, ..., N) (Exact contiguous sequence match,
--      detects gaps and duplicate canceling, e.g., [1, 3, 3])
-- Expected output: exactly 19 rows, each showing consecutive_valid = TRUE.
-- =============================================================================

WITH target_cycles AS (
    SELECT DISTINCT loan_cycle_id
    FROM collections
    WHERE id IN (
        '05dd93fa-3b8e-4e0c-be4f-bd91173b4756', 'bbdbd684-6691-4d0a-b3f5-38e7619f332f',
        '38ddb082-4a7f-4b8b-af3c-e1a23a671177', '5c2295db-d3b1-44a1-b10e-34b1260faf0d',
        '0d367307-9425-432d-b53e-ed3bad9936fb', '8ac1fee8-6de9-4cee-b700-75f31f9ac527',
        'a0610ac6-cb2a-4cf0-9b71-d41fdacd2cc5', 'f1c6dc9c-4cb0-4faa-b0d2-25ca0bd2f489',
        '29b36652-034a-410e-8a1c-5d742b1158ec', 'bd8a06dd-6d36-4462-9ca9-f095186ae95b',
        '3ad6ba78-04f2-4d31-b06b-137d949b3dd5', '74fd7730-3f89-49fc-8851-c29929d1c9d2',
        '875fde29-89ea-4f2e-ab1f-1b962de44f1e', '9c9f2111-268d-440a-be83-02cd48847811',
        '43f1f9ca-cbfd-49cd-9ebb-b5411715164d', 'd88dce8c-78c3-440e-9abf-3ef783e9b4d2',
        '456924f2-1921-4119-9c34-33082802a08c', '966c8fd5-cea4-48f6-9541-6de94c960b02',
        '0dd019e2-9d10-4ae5-ac33-4654d75cae7e'
    )
),
cycle_stats AS (
    SELECT
        c.loan_cycle_id,
        COUNT(*) AS total_paid_installments,
        COUNT(DISTINCT c.week_number) AS distinct_weeks,
        MIN(c.week_number) AS min_week,
        MAX(c.week_number) AS max_week,
        ARRAY_AGG(c.week_number ORDER BY c.week_number) AS recorded_weeks
    FROM collections c
    JOIN target_cycles tc ON c.loan_cycle_id = tc.loan_cycle_id
    WHERE c.payment_status = 'Paid'
    GROUP BY c.loan_cycle_id
)
SELECT
    cs.loan_cycle_id,
    cs.total_paid_installments,
    cs.distinct_weeks,
    cs.min_week,
    cs.max_week,
    cs.recorded_weeks,
    (cs.min_week = 1 
     AND cs.max_week = cs.total_paid_installments 
     AND cs.distinct_weeks = cs.total_paid_installments
     AND cs.recorded_weeks = ARRAY(SELECT generate_series(1::INT, cs.total_paid_installments::INT))
    ) AS consecutive_valid
FROM cycle_stats cs
ORDER BY cs.max_week, cs.loan_cycle_id;
