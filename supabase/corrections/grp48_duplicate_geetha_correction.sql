-- =============================================================================
-- VEL GROUP FINANCE — GRP-0048 Duplicate Geetha Correction
-- Ticket: GRP-0048 / Keezhavallam 4 (கீழவள்ளம் 4)
-- STATUS: PREPARED — AWAITING USER REVIEW AND APPROVAL BEFORE EXECUTION
-- =============================================================================
--
-- PROBLEM SUMMARY:
--   GRP-0048 (கீழவள்ளம் 4) has 5 real members but 6 were registered. Geetha
--   (M-0198) was entered twice — a duplicate registration M-0199 was created.
--   As a result, one of Tamil Maran's (M-0200) receipts was wrongly booked
--   under the duplicate Geetha, and RCP-2049 (Geetha's Week 3 payment) was
--   recorded under M-0199 instead of M-0198. Tamil Maran's week numbers are
--   also wrong (recorded as 1 and 2 instead of 2 and 3 because his Week 1
--   receipt RCP-1973 was booked under M-0199, shifting all subsequent numbering).
--
-- CONFIRMED FACTS (from physical ledger):
--   • M-0198 (கீதா)         — genuine Geetha, RETAIN
--   • M-0199 (கீதா)         — duplicate registration, DELETE after reassignments
--   • M-0200 (தமிழ் மாறன்)  — Tamil Maran, genuine
--   • RCP-1972: M-0198, Nov 4,  Week 1  → RETAIN (already correct)
--   • RCP-1973: M-0199, Nov 4,  Week 1  → REASSIGN to M-0200 / LC-0200 / Week 1
--   • RCP-1997: M-0198, Nov 11, Week 2  → RETAIN (already correct)
--   • RCP-2049: M-0199, Nov 18, Week 2  → REASSIGN to M-0198 / LC-0198 / Week 3
--   • RCP-1998: M-0200, Nov 11, Week 1  → CORRECT week_number 1 → 2
--   • RCP-2050: M-0200, Nov 18, Week 2  → CORRECT week_number 2 → 3
--
-- LIVE DATABASE UUIDs (captured 2026-11-28 by investigate_grp48_correction.py):
--   Group GRP-0048    : 2b6a6825-1e4e-479a-ae49-1401631684ab
--   M-0198 (Geetha)   : 086ffd9a-07d7-41bd-ab8c-f80f7f62cf92
--   M-0199 (duplicate): a1c904d3-2eef-4337-8767-115b1453aa2b
--   M-0200 (TamilMaran): 33eb077b-d25e-4139-8de9-45e631ffb4e4
--   LC-0198           : 5decb315-a2cc-43d3-bfc2-4d2e78181ab8
--   LC-0199           : eca7110c-ea0a-46bd-92f5-9b507a13cff8
--   LC-0200           : 2896bc3a-eb3e-4e17-8c0a-d77eddf326ca
--   TXN-0199          : 8283b08e-4d59-4163-97e3-c70d9c00444e
--   RCP-1972 (coll)   : efdbc75d-9a15-43f9-9c23-f703e9d9b614
--   RCP-1973 (coll)   : b644f212-6fe7-444d-afcd-d4468c550b5c
--   RCP-1997 (coll)   : 53d5d70c-6c52-42bc-9227-2763795b8993
--   RCP-1998 (coll)   : f195b5bf-cd62-4dfc-bf6f-1f0bbe8925b6
--   RCP-2049 (coll)   : 02a975f3-8b61-48a4-9e05-a15e786778c7
--   RCP-2050 (coll)   : 13e7e755-cdf5-4289-9098-39d3b589c7e3
--
-- AUDIT & SAFETY GUARANTEES:
--   1. Explicit transaction (BEGIN … COMMIT) — full atomicity.
--   2. Enforces execution as 'postgres' or 'supabase_admin' role (required by
--      the prevent_financial_record_mutation() trigger).
--   3. Row-level locking: Acquires exclusive row locks (FOR UPDATE) on all
--      6 target collection rows before any reads or writes begin.
--   4. Precondition verification: Exact UUID, member_id, loan_cycle_id,
--      payment_date, amount, status, and week_number checks before every DML.
--      Aborts with a descriptive message on any mismatch.
--   5. NULL-safe validations: Uses IS DISTINCT FROM throughout.
--   6. Targeted UPDATEs: Only modifies the minimum columns needed. No amount,
--      payment_date, group_id, collector_id, or receipt_code is touched.
--   7. FK-safe DELETE ordering:
--        a) All collections reassigned away from M-0199 (zero rows remain)
--        b) loan_transactions deleted by exact UUID (TXN-0199)
--        c) loan_cycles deleted by exact UUID (LC-0199)
--        d) members deleted by exact UUID (M-0199)
--   8. Row-count assertions after every DML via GET DIAGNOSTICS.
--   9. Postcondition verification: loan cycle continuity (weeks 1–3 each),
--      zero M-0199 survivors, correct member count, global duplicate check.
--  10. Final inspection SELECT returns all 4 key receipts for visual sign-off.
-- =============================================================================

BEGIN;

DO $$
DECLARE
    -- ── Role / actor ──────────────────────────────────────────────────────────
    v_user TEXT;

    -- ── Precondition counters ─────────────────────────────────────────────────
    v_precheck_count        INTEGER;
    v_collision_count       INTEGER;

    -- ── Pre-correction backup snapshot ───────────────────────────────────────
    v_backup_snapshot       JSONB;

    -- ── DML row-count accumulators ────────────────────────────────────────────
    v_rows_updated          INTEGER;
    v_rows_deleted          INTEGER;

    -- ── Postcondition counters ────────────────────────────────────────────────
    v_post_m199_survivors   INTEGER;
    v_post_lc199_survivors  INTEGER;
    v_post_txn199_survivors INTEGER;
    v_post_grp_members      INTEGER;
    v_post_global_dupes     INTEGER;
    v_post_m198_weeks       INTEGER[];
    v_post_m200_weeks       INTEGER[];

    -- ── Hard-coded UUIDs (verified against live DB 2026-11-28) ───────────────
    v_grp_id       CONSTANT UUID := '2b6a6825-1e4e-479a-ae49-1401631684ab';
    v_m198_id      CONSTANT UUID := '086ffd9a-07d7-41bd-ab8c-f80f7f62cf92';
    v_m199_id      CONSTANT UUID := 'a1c904d3-2eef-4337-8767-115b1453aa2b';
    v_m200_id      CONSTANT UUID := '33eb077b-d25e-4139-8de9-45e631ffb4e4';
    v_lc198_id     CONSTANT UUID := '5decb315-a2cc-43d3-bfc2-4d2e78181ab8';
    v_lc199_id     CONSTANT UUID := 'eca7110c-ea0a-46bd-92f5-9b507a13cff8';
    v_lc200_id     CONSTANT UUID := '2896bc3a-eb3e-4e17-8c0a-d77eddf326ca';
    v_txn199_id    CONSTANT UUID := '8283b08e-4d59-4163-97e3-c70d9c00444e';
    -- Collections
    v_rcp1972_id   CONSTANT UUID := 'efdbc75d-9a15-43f9-9c23-f703e9d9b614';  -- Geetha W1  RETAIN
    v_rcp1973_id   CONSTANT UUID := 'b644f212-6fe7-444d-afcd-d4468c550b5c';  -- → M-0200 W1
    v_rcp1997_id   CONSTANT UUID := '53d5d70c-6c52-42bc-9227-2763795b8993';  -- Geetha W2  RETAIN
    v_rcp1998_id   CONSTANT UUID := 'f195b5bf-cd62-4dfc-bf6f-1f0bbe8925b6';  -- M-0200 W1→2
    v_rcp2049_id   CONSTANT UUID := '02a975f3-8b61-48a4-9e05-a15e786778c7';  -- → M-0198 W3
    v_rcp2050_id   CONSTANT UUID := '13e7e755-cdf5-4289-9098-39d3b589c7e3';  -- M-0200 W2→3

BEGIN

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 1: Verify current database role
    -- ─────────────────────────────────────────────────────────────────────────
    v_user := current_user;
    IF v_user NOT IN ('postgres', 'supabase_admin') THEN
        RAISE EXCEPTION
            'SAFETY ABORT: This script must be executed as postgres or supabase_admin. '
            'Current user is "%". Non-admin roles will be blocked by '
            'prevent_financial_record_mutation().',
            v_user;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 2: Acquire exclusive row-level locks on all 6 target collection rows
    -- Prevents concurrent modifications between validation and DML.
    -- ─────────────────────────────────────────────────────────────────────────
    PERFORM id
    FROM collections
    WHERE id IN (
        v_rcp1972_id,  -- RCP-1972 (read-only verify)
        v_rcp1973_id,  -- RCP-1973 → reassign to M-0200
        v_rcp1997_id,  -- RCP-1997 (read-only verify)
        v_rcp1998_id,  -- RCP-1998 → week 1→2
        v_rcp2049_id,  -- RCP-2049 → reassign to M-0198
        v_rcp2050_id   -- RCP-2050 → week 2→3
    )
    FOR UPDATE;

    -- Also lock M-0199, LC-0199, TXN-0199 rows for the pending delete
    PERFORM id FROM members          WHERE id = v_m199_id  FOR UPDATE;
    PERFORM id FROM loan_cycles      WHERE id = v_lc199_id FOR UPDATE;
    PERFORM id FROM loan_transactions WHERE id = v_txn199_id FOR UPDATE;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 3: Precondition checks — Verify all 6 collection rows exist with
    --          exact current state before any mutation is attempted.
    -- ─────────────────────────────────────────────────────────────────────────

    -- 3a: RCP-1972 — must already be M-0198 / LC-0198, Week 1, Nov 4 (RETAIN)
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp1972_id
      AND member_id      =  v_m198_id
      AND loan_cycle_id  =  v_lc198_id
      AND week_number    =  1
      AND payment_date   = '2026-11-04'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-1972]: Expected 1 row with M-0198/LC-0198/'
            'Week1/Nov4/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3b: RCP-1973 — must currently be M-0199 / LC-0199, Week 1, Nov 4
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp1973_id
      AND member_id      =  v_m199_id
      AND loan_cycle_id  =  v_lc199_id
      AND week_number    =  1
      AND payment_date   = '2026-11-04'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-1973]: Expected 1 row with M-0199/LC-0199/'
            'Week1/Nov4/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3c: RCP-1997 — must already be M-0198 / LC-0198, Week 2, Nov 11 (RETAIN)
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp1997_id
      AND member_id      =  v_m198_id
      AND loan_cycle_id  =  v_lc198_id
      AND week_number    =  2
      AND payment_date   = '2026-11-11'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-1997]: Expected 1 row with M-0198/LC-0198/'
            'Week2/Nov11/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3d: RCP-1998 — must be M-0200 / LC-0200, Week 1 (wrong), Nov 11
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp1998_id
      AND member_id      =  v_m200_id
      AND loan_cycle_id  =  v_lc200_id
      AND week_number    =  1
      AND payment_date   = '2026-11-11'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-1998]: Expected 1 row with M-0200/LC-0200/'
            'Week1/Nov11/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3e: RCP-2049 — must currently be M-0199 / LC-0199, Week 2, Nov 18
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp2049_id
      AND member_id      =  v_m199_id
      AND loan_cycle_id  =  v_lc199_id
      AND week_number    =  2
      AND payment_date   = '2026-11-18'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-2049]: Expected 1 row with M-0199/LC-0199/'
            'Week2/Nov18/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3f: RCP-2050 — must be M-0200 / LC-0200, Week 2 (wrong), Nov 18
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE id             =  v_rcp2050_id
      AND member_id      =  v_m200_id
      AND loan_cycle_id  =  v_lc200_id
      AND week_number    =  2
      AND payment_date   = '2026-11-18'::DATE
      AND payment_status = 'Paid'
      AND amount_paid    IS NOT DISTINCT FROM 380.00;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [RCP-2050]: Expected 1 row with M-0200/LC-0200/'
            'Week2/Nov18/Paid/380, found %.',
            v_precheck_count;
    END IF;

    -- 3g: Verify M-0199 exists as a member in GRP-0048 and is Active
    SELECT COUNT(*) INTO v_precheck_count
    FROM members
    WHERE id       = v_m199_id
      AND group_id = v_grp_id
      AND status   = 'Active';

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [M-0199]: Expected 1 Active member with UUID '
            'a1c904d3-2eef-4337-8767-115b1453aa2b in GRP-0048, found %.',
            v_precheck_count;
    END IF;

    -- 3h: Verify LC-0199 exists and belongs to M-0199
    SELECT COUNT(*) INTO v_precheck_count
    FROM loan_cycles
    WHERE id        = v_lc199_id
      AND member_id = v_m199_id
      AND group_id  = v_grp_id;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [LC-0199]: Expected 1 loan cycle with UUID '
            'eca7110c-ea0a-46bd-92f5-9b507a13cff8 belonging to M-0199, found %.',
            v_precheck_count;
    END IF;

    -- 3i: Verify TXN-0199 exists and belongs to LC-0199
    SELECT COUNT(*) INTO v_precheck_count
    FROM loan_transactions
    WHERE id            = v_txn199_id
      AND loan_cycle_id = v_lc199_id;

    IF v_precheck_count <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [TXN-0199]: Expected 1 loan transaction with UUID '
            '8283b08e-4d59-4163-97e3-c70d9c00444e belonging to LC-0199, found %.',
            v_precheck_count;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 4: Collision checks — Verify that destination slots are empty
    -- ─────────────────────────────────────────────────────────────────────────

    -- 4a: M-0200 / LC-0200 must NOT have any Week 1 collection other than
    --     RCP-1998 (which is moved 1→2 in UPDATE 2 before RCP-1973 moves here)
    SELECT COUNT(*) INTO v_collision_count
    FROM collections
    WHERE loan_cycle_id = v_lc200_id
      AND week_number   = 1
      AND id           <> v_rcp1998_id;

    IF v_collision_count <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: LC-0200 (Tamil Maran) already has % other collection(s) '
            'at week_number=1. Cannot reassign RCP-1973.',
            v_collision_count;
    END IF;

    -- 4b: M-0198 / LC-0198 must NOT already have a Week 3 collection (we are
    --     about to move RCP-2049 there)
    SELECT COUNT(*) INTO v_collision_count
    FROM collections
    WHERE loan_cycle_id = v_lc198_id
      AND week_number   = 3;

    IF v_collision_count <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: LC-0198 (Geetha) already has % collection(s) at '
            'week_number=3. Cannot reassign RCP-2049.',
            v_collision_count;
    END IF;

    -- 4c: M-0200 / LC-0200 must NOT have any Week 2 collection other than
    --     RCP-2050 (which is moved 2→3 in UPDATE 1 before RCP-1998 moves here)
    SELECT COUNT(*) INTO v_collision_count
    FROM collections
    WHERE loan_cycle_id = v_lc200_id
      AND week_number   = 2
      AND id           <> v_rcp2050_id;

    IF v_collision_count <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: LC-0200 (Tamil Maran) already has % other collection(s) '
            'at week_number=2. Cannot correct RCP-1998 to Week 2.',
            v_collision_count;
    END IF;

    -- 4d: M-0200 / LC-0200 must NOT already have a Week 3 collection (RCP-2050
    --     is being corrected from 2→3)
    SELECT COUNT(*) INTO v_collision_count
    FROM collections
    WHERE loan_cycle_id = v_lc200_id
      AND week_number   = 3
      AND id           <> v_rcp2050_id;

    IF v_collision_count <> 0 THEN
        RAISE EXCEPTION
            'COLLISION ABORT: LC-0200 (Tamil Maran) already has % other collection(s) '
            'at week_number=3. Cannot correct RCP-2050 to Week 3.',
            v_collision_count;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 4e: Point-in-time backup snapshot of all rows to be updated/deleted
    --   Logged after FOR UPDATE locks & checks pass, before any DML mutates rows.
    -- ─────────────────────────────────────────────────────────────────────────
    SELECT jsonb_build_object(
        'member_m199',        (SELECT row_to_json(m)  FROM members m           WHERE m.id  = v_m199_id),
        'loan_cycle_lc199',   (SELECT row_to_json(lc) FROM loan_cycles lc      WHERE lc.id = v_lc199_id),
        'loan_txn_txn199',    (SELECT row_to_json(lt) FROM loan_transactions lt WHERE lt.id = v_txn199_id),
        'collections_before', (
            SELECT jsonb_agg(row_to_json(c) ORDER BY c.receipt_code)
            FROM collections c
            WHERE c.id IN (v_rcp1973_id, v_rcp1998_id, v_rcp2049_id, v_rcp2050_id)
        )
    )
    INTO v_backup_snapshot;
    RAISE NOTICE 'BACKUP SNAPSHOT (pre-correction): %', v_backup_snapshot::TEXT;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 5: DML — UPDATE 1 (execute first to free LC-0200 Week 2)
    --   RCP-2050 (13e7e755): Correct Tamil Maran's Nov 18 week_number 2 → 3
    -- ─────────────────────────────────────────────────────────────────────────
    UPDATE collections
    SET week_number = 3
    WHERE id          = v_rcp2050_id
      AND member_id   = v_m200_id
      AND loan_cycle_id = v_lc200_id
      AND week_number = 2
      AND payment_date = '2026-11-18'::DATE;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE [RCP-2050 week correction]: Expected 1 row updated, got %.',
            v_rows_updated;
    END IF;
    RAISE NOTICE 'UPDATE 1 OK: RCP-2050 week_number corrected 2 → 3 (LC-0200 Week 2 freed).';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 6: DML — UPDATE 2 (execute second to free LC-0200 Week 1)
    --   RCP-1998 (f195b5bf): Correct Tamil Maran's Nov 11 week_number 1 → 2
    --   His Week 1 (RCP-1973) was wrongly under M-0199; moving RCP-1998 from
    --   1 → 2 frees Week 1 for RCP-1973 with zero transient duplicates.
    -- ─────────────────────────────────────────────────────────────────────────
    UPDATE collections
    SET week_number = 2
    WHERE id          = v_rcp1998_id
      AND member_id   = v_m200_id
      AND loan_cycle_id = v_lc200_id
      AND week_number = 1
      AND payment_date = '2026-11-11'::DATE;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE [RCP-1998 week correction]: Expected 1 row updated, got %.',
            v_rows_updated;
    END IF;
    RAISE NOTICE 'UPDATE 2 OK: RCP-1998 week_number corrected 1 → 2 (LC-0200 Week 1 freed).';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 7: DML — UPDATE 3 (now LC-0200 Week 1 is empty)
    --   RCP-1973 (b644f212): Reassign from M-0199/LC-0199/Week1
    --                        to M-0200/LC-0200/Week1
    --   Nov 4 Tamil Maran payment was wrongly booked under duplicate Geetha.
    --   week_number stays 1; only member_id and loan_cycle_id change.
    -- ─────────────────────────────────────────────────────────────────────────
    UPDATE collections
    SET member_id     = v_m200_id,
        loan_cycle_id = v_lc200_id
    WHERE id          = v_rcp1973_id
      AND member_id   = v_m199_id
      AND loan_cycle_id = v_lc199_id
      AND week_number = 1
      AND payment_date = '2026-11-04'::DATE;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE [RCP-1973 reassign]: Expected 1 row updated, got %.',
            v_rows_updated;
    END IF;
    RAISE NOTICE 'UPDATE 3 OK: RCP-1973 reassigned → M-0200 / LC-0200 / Week 1.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 8: DML — UPDATE 4
    --   RCP-2049 (02a975f3): Reassign from M-0199/LC-0199/Week2
    --                        to M-0198/LC-0198/Week3
    --   Geetha's Nov 18 (Week 3) payment was booked under the duplicate slot.
    -- ─────────────────────────────────────────────────────────────────────────
    UPDATE collections
    SET member_id     = v_m198_id,
        loan_cycle_id = v_lc198_id,
        week_number   = 3
    WHERE id          = v_rcp2049_id
      AND member_id   = v_m199_id
      AND loan_cycle_id = v_lc199_id
      AND week_number = 2
      AND payment_date = '2026-11-18'::DATE;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    IF v_rows_updated <> 1 THEN
        RAISE EXCEPTION
            'UPDATE FAILURE [RCP-2049 reassign]: Expected 1 row updated, got %.',
            v_rows_updated;
    END IF;
    RAISE NOTICE 'UPDATE 4 OK: RCP-2049 reassigned → M-0198 / LC-0198 / Week 3.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 9: Safety check — Confirm zero collections remain under M-0199
    --   After the two reassignments above, LC-0199 / M-0199 must own nothing.
    --   This is the FK prerequisite for deleting LC-0199.
    -- ─────────────────────────────────────────────────────────────────────────
    SELECT COUNT(*) INTO v_precheck_count
    FROM collections
    WHERE member_id = v_m199_id
       OR loan_cycle_id = v_lc199_id;

    IF v_precheck_count <> 0 THEN
        RAISE EXCEPTION
            'SAFETY ABORT [pre-delete check]: % collection(s) still reference M-0199 '
            'or LC-0199. All must be reassigned before deletion.',
            v_precheck_count;
    END IF;
    RAISE NOTICE 'PRE-DELETE CHECK OK: Zero collections remain under M-0199 / LC-0199.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 10: DML — DELETE loan_transactions for LC-0199 (TXN-0199)
    --   Must delete before loan_cycles due to FK constraint.
    -- ─────────────────────────────────────────────────────────────────────────
    DELETE FROM loan_transactions
    WHERE id            = v_txn199_id
      AND loan_cycle_id = v_lc199_id;

    GET DIAGNOSTICS v_rows_deleted = ROW_COUNT;
    IF v_rows_deleted <> 1 THEN
        RAISE EXCEPTION
            'DELETE FAILURE [TXN-0199]: Expected to delete 1 loan transaction, deleted %.',
            v_rows_deleted;
    END IF;
    RAISE NOTICE 'DELETE 1 OK: TXN-0199 (loan_transaction) deleted.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 11: DML — DELETE loan cycle LC-0199
    --   Must delete before members due to FK constraint.
    -- ─────────────────────────────────────────────────────────────────────────
    DELETE FROM loan_cycles
    WHERE id        = v_lc199_id
      AND member_id = v_m199_id;

    GET DIAGNOSTICS v_rows_deleted = ROW_COUNT;
    IF v_rows_deleted <> 1 THEN
        RAISE EXCEPTION
            'DELETE FAILURE [LC-0199]: Expected to delete 1 loan cycle, deleted %.',
            v_rows_deleted;
    END IF;
    RAISE NOTICE 'DELETE 2 OK: LC-0199 (loan_cycle) deleted.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 12: DML — DELETE member M-0199
    -- ─────────────────────────────────────────────────────────────────────────
    DELETE FROM members
    WHERE id       = v_m199_id
      AND group_id = v_grp_id;

    GET DIAGNOSTICS v_rows_deleted = ROW_COUNT;
    IF v_rows_deleted <> 1 THEN
        RAISE EXCEPTION
            'DELETE FAILURE [M-0199]: Expected to delete 1 member, deleted %.',
            v_rows_deleted;
    END IF;
    RAISE NOTICE 'DELETE 3 OK: M-0199 (member) deleted.';

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 13: Postcondition verification
    -- ─────────────────────────────────────────────────────────────────────────

    -- 13a: M-0199 must be gone from members
    SELECT COUNT(*) INTO v_post_m199_survivors FROM members      WHERE id = v_m199_id;
    SELECT COUNT(*) INTO v_post_lc199_survivors FROM loan_cycles  WHERE id = v_lc199_id;
    SELECT COUNT(*) INTO v_post_txn199_survivors FROM loan_transactions WHERE id = v_txn199_id;

    IF v_post_m199_survivors <> 0 THEN
        RAISE EXCEPTION 'POSTCONDITION FAILURE: M-0199 still exists in members table.';
    END IF;
    IF v_post_lc199_survivors <> 0 THEN
        RAISE EXCEPTION 'POSTCONDITION FAILURE: LC-0199 still exists in loan_cycles table.';
    END IF;
    IF v_post_txn199_survivors <> 0 THEN
        RAISE EXCEPTION 'POSTCONDITION FAILURE: TXN-0199 still exists in loan_transactions table.';
    END IF;

    -- 13b: GRP-0048 must now have exactly 5 members
    SELECT COUNT(*) INTO v_post_grp_members FROM members WHERE group_id = v_grp_id;
    IF v_post_grp_members <> 5 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: GRP-0048 should have 5 members after deletion, '
            'but found %.',
            v_post_grp_members;
    END IF;
    RAISE NOTICE 'POST-CHECK OK: GRP-0048 now has 5 members.';

    -- 13c: Verify M-0198 (Geetha) has exactly weeks [1,2,3] paid in LC-0198
    SELECT ARRAY_AGG(week_number ORDER BY week_number)
    INTO v_post_m198_weeks
    FROM collections
    WHERE loan_cycle_id = v_lc198_id
      AND payment_status = 'Paid';

    IF v_post_m198_weeks IS DISTINCT FROM ARRAY[1,2,3] THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [M-0198 / LC-0198]: Expected paid weeks [1,2,3], '
            'got %.',
            v_post_m198_weeks;
    END IF;
    RAISE NOTICE 'POST-CHECK OK: M-0198 (Geetha) paid weeks = [1,2,3].';

    -- 13d: Verify M-0200 (Tamil Maran) has exactly weeks [1,2,3] paid in LC-0200
    SELECT ARRAY_AGG(week_number ORDER BY week_number)
    INTO v_post_m200_weeks
    FROM collections
    WHERE loan_cycle_id = v_lc200_id
      AND payment_status = 'Paid';

    IF v_post_m200_weeks IS DISTINCT FROM ARRAY[1,2,3] THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [M-0200 / LC-0200]: Expected paid weeks [1,2,3], '
            'got %.',
            v_post_m200_weeks;
    END IF;
    RAISE NOTICE 'POST-CHECK OK: M-0200 (Tamil Maran) paid weeks = [1,2,3].';

    -- 13e: Global duplicate check — no (loan_cycle_id, week_number) pair should
    --      appear more than once across all Paid collections in the entire DB
    SELECT COUNT(*) INTO v_post_global_dupes
    FROM (
        SELECT loan_cycle_id, week_number
        FROM collections
        WHERE payment_status = 'Paid'
        GROUP BY loan_cycle_id, week_number
        HAVING COUNT(*) > 1
    ) sub;

    IF v_post_global_dupes <> 0 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE: Found % duplicate (loan_cycle_id, week_number) '
            'pairs globally in Paid collections. INVESTIGATE before committing.',
            v_post_global_dupes;
    END IF;
    RAISE NOTICE 'POST-CHECK OK: Zero duplicate (loan_cycle_id, week_number) pairs globally.';

    RAISE NOTICE '=====================================================================';
    RAISE NOTICE 'SUCCESS: GRP-0048 duplicate Geetha correction complete.';
    RAISE NOTICE '  RCP-1973 → reassigned to M-0200 / LC-0200 / Week 1';
    RAISE NOTICE '  RCP-2049 → reassigned to M-0198 / LC-0198 / Week 3';
    RAISE NOTICE '  RCP-1998 → week_number corrected 1→2 (M-0200)';
    RAISE NOTICE '  RCP-2050 → week_number corrected 2→3 (M-0200)';
    RAISE NOTICE '  TXN-0199 / LC-0199 / M-0199 deleted.';
    RAISE NOTICE '  GRP-0048 now has 5 members. Zero global duplicates.';
    RAISE NOTICE '=====================================================================';

END $$;

COMMIT;


-- =============================================================================
-- POST-EXECUTION VERIFICATION QUERY — Run after COMMIT to visually confirm
-- the final state of the 4 key receipts and their corrected associations.
-- =============================================================================
-- Expected output (6 rows):
--   RCP-1972  M-0198 Geetha     LC-0198  2026-11-04  Week 1  ₹380  Paid  (unchanged)
--   RCP-1973  M-0200 TamilMaran LC-0200  2026-11-04  Week 1  ₹380  Paid  (reassigned)
--   RCP-1997  M-0198 Geetha     LC-0198  2026-11-11  Week 2  ₹380  Paid  (unchanged)
--   RCP-1998  M-0200 TamilMaran LC-0200  2026-11-11  Week 2  ₹380  Paid  (week corrected)
--   RCP-2049  M-0198 Geetha     LC-0198  2026-11-18  Week 3  ₹380  Paid  (reassigned + week)
--   RCP-2050  M-0200 TamilMaran LC-0200  2026-11-18  Week 3  ₹380  Paid  (week corrected)
-- =============================================================================

SELECT
    c.receipt_code,
    m.member_code,
    m.member_name,
    lc.cycle_code,
    c.payment_date,
    c.week_number,
    c.amount_paid,
    c.payment_status,
    c.id            AS collection_id,
    c.member_id,
    c.loan_cycle_id
FROM collections c
JOIN members     m  ON c.member_id      = m.id
JOIN loan_cycles lc ON c.loan_cycle_id  = lc.id
WHERE c.id IN (
    'efdbc75d-9a15-43f9-9c23-f703e9d9b614',  -- RCP-1972
    'b644f212-6fe7-444d-afcd-d4468c550b5c',  -- RCP-1973
    '53d5d70c-6c52-42bc-9227-2763795b8993',  -- RCP-1997
    'f195b5bf-cd62-4dfc-bf6f-1f0bbe8925b6',  -- RCP-1998
    '02a975f3-8b61-48a4-9e05-a15e786778c7',  -- RCP-2049
    '13e7e755-cdf5-4289-9098-39d3b589c7e3'   -- RCP-2050
)
ORDER BY m.member_code, c.week_number;


-- =============================================================================
-- POST-EXECUTION LOAN-CYCLE CONTINUITY VERIFICATION
-- Expected: Both LC-0198 and LC-0200 show consecutive_valid = TRUE
-- =============================================================================

WITH cycle_stats AS (
    SELECT
        lc.cycle_code,
        c.loan_cycle_id,
        COUNT(*)                                              AS total_paid,
        COUNT(DISTINCT c.week_number)                        AS distinct_weeks,
        MIN(c.week_number)                                   AS min_week,
        MAX(c.week_number)                                   AS max_week,
        ARRAY_AGG(c.week_number ORDER BY c.week_number)      AS recorded_weeks
    FROM collections c
    JOIN loan_cycles lc ON c.loan_cycle_id = lc.id
    WHERE c.loan_cycle_id IN (
        '5decb315-a2cc-43d3-bfc2-4d2e78181ab8',   -- LC-0198 (Geetha)
        '2896bc3a-eb3e-4e17-8c0a-d77eddf326ca'    -- LC-0200 (Tamil Maran)
    )
      AND c.payment_status = 'Paid'
    GROUP BY lc.cycle_code, c.loan_cycle_id
)
SELECT
    cs.cycle_code,
    cs.loan_cycle_id,
    cs.total_paid,
    cs.min_week,
    cs.max_week,
    cs.recorded_weeks,
    (
        cs.min_week = 1
        AND cs.max_week = cs.total_paid
        AND cs.distinct_weeks = cs.total_paid
        AND cs.recorded_weeks = ARRAY(SELECT generate_series(1::INT, cs.total_paid::INT))
    ) AS consecutive_valid
FROM cycle_stats cs
ORDER BY cs.cycle_code;


-- =============================================================================
-- POST-EXECUTION GROUP MEMBER COUNT VERIFICATION
-- Expected: 5 rows — M-0197, M-0198, M-0200, M-0201, M-0202
-- M-0199 must NOT appear.
-- =============================================================================

SELECT
    m.member_code,
    m.member_name,
    m.status,
    m.joined_date,
    m.id AS member_uuid
FROM members m
WHERE m.group_id = '2b6a6825-1e4e-479a-ae49-1401631684ab'   -- GRP-0048
ORDER BY m.member_code;

