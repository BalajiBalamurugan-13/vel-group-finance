-- =============================================================================
-- VEL GROUP FINANCE — Requirement 6: Historical Member joined_week Correction
-- Affected Groups: GRP-0039, GRP-0049, GRP-0060, GRP-0061, GRP-0062, GRP-0063
-- Affected Members: Exactly 21 members (W3/W6/W7/W11 -> W1)
-- STATUS: PREPARED — DO NOT EXECUTE WITHOUT EXPLICIT APPROVAL
-- =============================================================================
--
-- PROBLEM SUMMARY:
--   During historical registration, 21 first-week members across 6 groups had
--   the global business-week number (or shifted value) stored in members.joined_week
--   instead of group-relative Week 1:
--     • GRP-0039 (start 2026-10-12): M-0160..M-0162 (3 members, jdate 2026-10-12, W3  -> W1)
--     • GRP-0049 (start 2026-11-03): M-0203..M-0204 (2 members, jdate 2026-11-03, W6  -> W1)
--     • GRP-0060 (start 2026-10-21): M-0177..M-0179 (3 members, jdate 2026-10-21, W11 -> W1)
--     • GRP-0061 (start 2026-10-21): M-0180..M-0184 (5 members, jdate 2026-10-21, W11 -> W1)
--     • GRP-0062 (start 2026-10-21): M-0185..M-0189 (5 members, jdate 2026-10-21, W7  -> W1)
--     • GRP-0063 (start 2026-11-04): M-0190..M-0192 (3 members, jdate 2026-11-04, W7  -> W1)
--   Total: 21 members.
--
-- PRESERVED RECORDS:
--   • M-0076 (0eb22d03-5947-4da0-a8a8-7d15091ab00e): joined_date 2026-09-30,
--     joined_week = 1 — explicitly checked and preserved untouched.
--   • All other members across all groups remain completely untouched.
--   • Zero collections, loan_cycles, or loan_transactions are modified.
--
-- PRE-CORRECTION BACKUP FILE:
--   supabase/corrections/req6_joined_week_pre_correction_backup.json
--
-- ROLLBACK DRY-RUN INSTRUCTIONS:
--   1. Temporarily replace the final `COMMIT;` with `ROLLBACK;` (or wrap in a
--      transaction where you execute `ROLLBACK;` at the end).
--   2. Run the entire block in Supabase SQL Editor.
--   3. Confirm `PRE-CORRECTION BACKUP SNAPSHOT` and `REQUIREMENT 6 CORRECTION
--      VERIFIED SUCCESSFULLY` notices appear without errors, and verify that
--      zero production rows remain modified after `ROLLBACK;`.
--   4. Restore `COMMIT;` before actual production execution.
-- =============================================================================

BEGIN;

DO $$
DECLARE
    v_user                  TEXT;
    v_pre_group_matches     INTEGER;
    v_pre_member_matches    INTEGER;
    v_pre_mismatch_details  TEXT;
    v_pre_m0076_matches     INTEGER;
    v_pre_collections_cnt   INTEGER;
    v_pre_other_jw_check    BIGINT;
    v_backup_snapshot       JSONB;
    v_rows_updated          INTEGER;
    v_post_w1_matches       INTEGER;
    v_post_m0076_matches    INTEGER;
    v_post_collections_cnt  INTEGER;
    v_post_other_jw_check   BIGINT;

    v_m0076_id CONSTANT UUID := '0eb22d03-5947-4da0-a8a8-7d15091ab00e';
    v_m0076_gid CONSTANT UUID := '815c919e-f5b3-4061-86a9-5671c1dd8008';

    v_target_member_ids CONSTANT UUID[] := ARRAY[
        -- GRP-0039
        'af65cf7b-6a53-4283-84f4-4e8fb8a42331'::UUID, -- M-0160
        '5271e4e3-85d4-4bd8-aa79-76a5e7fbc482'::UUID, -- M-0161
        'e71df6d6-147f-41cc-9c42-60f6f8db2fb6'::UUID, -- M-0162
        -- GRP-0049
        '1f912106-437e-4c89-8c9d-da29d22b6845'::UUID, -- M-0203
        '2f935756-dc95-4e50-b0a9-40546e0ffbef'::UUID, -- M-0204
        -- GRP-0060
        'e80c2238-b887-49dd-8c68-c9b19caa8df7'::UUID, -- M-0177
        'ddef8f99-d782-4cbc-af24-4ded095d491c'::UUID, -- M-0178
        'a906546f-ff1c-4e50-b8b7-3a30065a9c4f'::UUID, -- M-0179
        -- GRP-0061
        'e349c429-49a9-40ac-bbad-e62687633e29'::UUID, -- M-0180
        '097542df-8362-4e02-b14c-56aeaef945aa'::UUID, -- M-0181
        'e53e9c48-fd58-41c1-9a79-721b08ff3241'::UUID, -- M-0182
        '23088033-7a8f-48c4-81a3-80c618f23169'::UUID, -- M-0183
        '0476a879-3940-47a5-9f5d-e71d58ffdd8a'::UUID, -- M-0184
        -- GRP-0062
        '24087185-a474-414a-b7b2-835d402cdd78'::UUID, -- M-0185
        '42d504d3-7a5a-4659-bc15-e1d4466d8201'::UUID, -- M-0186
        '734fe3e9-1bce-4e35-b030-e0322d262a10'::UUID, -- M-0187
        'b52867de-cee4-4a2f-9666-19b290252542'::UUID, -- M-0188
        '6780fee9-ec95-40a9-b42e-d8060f905e22'::UUID, -- M-0189
        -- GRP-0063
        '18e6d651-6e5c-4264-9252-6bf6372e294b'::UUID, -- M-0190
        '9140c81b-5913-41fa-b583-71ab0bc5b390'::UUID, -- M-0191
        '9c0d5dd5-ab42-4428-915c-00ddf8c49bf5'::UUID  -- M-0192
    ];

    v_target_group_ids CONSTANT UUID[] := ARRAY[
        '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, -- GRP-0039
        '3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, -- GRP-0049
        'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, -- GRP-0060
        '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, -- GRP-0061
        '57b34495-c561-4c97-8024-377b1213fd55'::UUID, -- GRP-0062
        '5d1bf9da-3336-4585-9743-301feea74457'::UUID  -- GRP-0063
    ];
BEGIN
    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 1: Verify administrative database role
    -- ─────────────────────────────────────────────────────────────────────────
    v_user := current_user;
    IF v_user NOT IN ('postgres', 'supabase_admin') THEN
        RAISE EXCEPTION
            'SAFETY ABORT: Script must be executed as postgres or supabase_admin. Current user is "%".',
            v_user;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 2: Acquire row-level locks on groups and members before validation
    -- ─────────────────────────────────────────────────────────────────────────
    PERFORM id
    FROM groups
    WHERE id = ANY(v_target_group_ids) OR id = v_m0076_gid
    ORDER BY id
    FOR SHARE;

    PERFORM id
    FROM members
    WHERE id = ANY(v_target_member_ids) OR id = v_m0076_id
    ORDER BY id
    FOR UPDATE;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 3: Precondition checks (groups, 21 target members, preserved M-0076)
    -- ─────────────────────────────────────────────────────────────────────────
    WITH expected_groups(id, group_code, start_date) AS (
        VALUES
            ('4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, 'GRP-0039', '2026-10-12'::DATE),
            ('3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, 'GRP-0049', '2026-11-03'::DATE),
            ('d5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, 'GRP-0060', '2026-10-21'::DATE),
            ('76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, 'GRP-0061', '2026-10-21'::DATE),
            ('57b34495-c561-4c97-8024-377b1213fd55'::UUID, 'GRP-0062', '2026-10-21'::DATE),
            ('5d1bf9da-3336-4585-9743-301feea74457'::UUID, 'GRP-0063', '2026-11-04'::DATE)
    )
    SELECT COUNT(*) INTO v_pre_group_matches
    FROM expected_groups eg
    JOIN groups g ON g.id = eg.id
    WHERE g.group_code IS NOT DISTINCT FROM eg.group_code
      AND g.start_date IS NOT DISTINCT FROM eg.start_date;

    IF v_pre_group_matches <> 6 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [groups]: Expected 6 exact group matches, found %.',
            v_pre_group_matches;
    END IF;

    WITH expected_members(id, member_code, group_id, joined_date, old_joined_week) AS (
        VALUES
            -- GRP-0039
            ('af65cf7b-6a53-4283-84f4-4e8fb8a42331'::UUID, 'M-0160', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE, 3),
            ('5271e4e3-85d4-4bd8-aa79-76a5e7fbc482'::UUID, 'M-0161', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE, 3),
            ('e71df6d6-147f-41cc-9c42-60f6f8db2fb6'::UUID, 'M-0162', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE, 3),
            -- GRP-0049
            ('1f912106-437e-4c89-8c9d-da29d22b6845'::UUID, 'M-0203', '3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, '2026-11-03'::DATE, 6),
            ('2f935756-dc95-4e50-b0a9-40546e0ffbef'::UUID, 'M-0204', '3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, '2026-11-03'::DATE, 6),
            -- GRP-0060
            ('e80c2238-b887-49dd-8c68-c9b19caa8df7'::UUID, 'M-0177', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE, 11),
            ('ddef8f99-d782-4cbc-af24-4ded095d491c'::UUID, 'M-0178', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE, 11),
            ('a906546f-ff1c-4e50-b8b7-3a30065a9c4f'::UUID, 'M-0179', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE, 11),
            -- GRP-0061
            ('e349c429-49a9-40ac-bbad-e62687633e29'::UUID, 'M-0180', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE, 11),
            ('097542df-8362-4e02-b14c-56aeaef945aa'::UUID, 'M-0181', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE, 11),
            ('e53e9c48-fd58-41c1-9a79-721b08ff3241'::UUID, 'M-0182', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE, 11),
            ('23088033-7a8f-48c4-81a3-80c618f23169'::UUID, 'M-0183', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE, 11),
            ('0476a879-3940-47a5-9f5d-e71d58ffdd8a'::UUID, 'M-0184', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE, 11),
            -- GRP-0062
            ('24087185-a474-414a-b7b2-835d402cdd78'::UUID, 'M-0185', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE, 7),
            ('42d504d3-7a5a-4659-bc15-e1d4466d8201'::UUID, 'M-0186', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE, 7),
            ('734fe3e9-1bce-4e35-b030-e0322d262a10'::UUID, 'M-0187', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE, 7),
            ('b52867de-cee4-4a2f-9666-19b290252542'::UUID, 'M-0188', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE, 7),
            ('6780fee9-ec95-40a9-b42e-d8060f905e22'::UUID, 'M-0189', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE, 7),
            -- GRP-0063
            ('18e6d651-6e5c-4264-9252-6bf6372e294b'::UUID, 'M-0190', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE, 7),
            ('9140c81b-5913-41fa-b583-71ab0bc5b390'::UUID, 'M-0191', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE, 7),
            ('9c0d5dd5-ab42-4428-915c-00ddf8c49bf5'::UUID, 'M-0192', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE, 7)
    )
    SELECT
        COUNT(*) FILTER (
            WHERE m.id IS NOT NULL
              AND m.member_code IS NOT DISTINCT FROM em.member_code
              AND m.group_id    IS NOT DISTINCT FROM em.group_id
              AND m.joined_date IS NOT DISTINCT FROM em.joined_date
              AND m.joined_week IS NOT DISTINCT FROM em.old_joined_week
        ),
        STRING_AGG(
            CASE
                WHEN m.id IS NULL THEN em.member_code || ':MISSING'
                WHEN m.member_code IS DISTINCT FROM em.member_code
                  OR m.group_id    IS DISTINCT FROM em.group_id
                  OR m.joined_date IS DISTINCT FROM em.joined_date
                  OR m.joined_week IS DISTINCT FROM em.old_joined_week
                THEN em.member_code || '(got jw=' || COALESCE(m.joined_week::TEXT, 'NULL')
                     || ', jdate=' || COALESCE(m.joined_date::TEXT, 'NULL')
                     || ', gid=' || COALESCE(m.group_id::TEXT, 'NULL') || ')'
                ELSE NULL
            END,
            '; '
        )
    INTO v_pre_member_matches, v_pre_mismatch_details
    FROM expected_members em
    LEFT JOIN members m ON m.id = em.id;

    IF v_pre_member_matches <> 21 OR v_pre_mismatch_details IS NOT NULL THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [members]: Expected 21 exact member matches, found %. Mismatches: %',
            v_pre_member_matches,
            COALESCE(v_pre_mismatch_details, 'none');
    END IF;

    -- Explicitly verify preserved reference member M-0076
    SELECT COUNT(*) INTO v_pre_m0076_matches
    FROM members
    WHERE id          = v_m0076_id
      AND member_code IS NOT DISTINCT FROM 'M-0076'
      AND group_id    IS NOT DISTINCT FROM v_m0076_gid
      AND joined_date IS NOT DISTINCT FROM '2026-09-30'::DATE
      AND joined_week IS NOT DISTINCT FROM 1;

    IF v_pre_m0076_matches <> 1 THEN
        RAISE EXCEPTION
            'PRECONDITION FAILURE [M-0076]: Expected M-0076 unchanged before correction, found % matches.',
            v_pre_m0076_matches;
    END IF;

    -- Baseline financial/non-target invariants
    SELECT COUNT(*) INTO v_pre_collections_cnt
    FROM collections
    WHERE member_id = ANY(v_target_member_ids);

    SELECT COALESCE(SUM(joined_week), 0) INTO v_pre_other_jw_check
    FROM members
    WHERE NOT (id = ANY(v_target_member_ids));

    -- Capture locked in-transaction backup snapshot
    SELECT jsonb_build_object(
        'captured_at', NOW(),
        'actor', v_user,
        'target_members', (
            SELECT jsonb_agg(to_jsonb(m) ORDER BY m.member_seq)
            FROM members m
            WHERE m.id = ANY(v_target_member_ids)
        ),
        'preserved_m0076', (
            SELECT to_jsonb(m) FROM members m WHERE m.id = v_m0076_id
        ),
        'pre_collections_count', v_pre_collections_cnt
    ) INTO v_backup_snapshot;

    RAISE NOTICE 'PRE-CORRECTION BACKUP SNAPSHOT: %', v_backup_snapshot;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 4: Targeted UPDATE of joined_week -> 1 for the exact 21 UUIDs
    -- ─────────────────────────────────────────────────────────────────────────
    UPDATE members
    SET
        joined_week = 1,
        updated_at  = NOW()
    WHERE id = ANY(v_target_member_ids)
      AND joined_week IS DISTINCT FROM 1;

    GET DIAGNOSTICS v_rows_updated = ROW_COUNT;
    IF v_rows_updated <> 21 THEN
        RAISE EXCEPTION
            'UPDATE ROW-COUNT MISMATCH: Expected 21 rows updated, got %.',
            v_rows_updated;
    END IF;

    -- ─────────────────────────────────────────────────────────────────────────
    -- STEP 5: Postcondition checks
    -- ─────────────────────────────────────────────────────────────────────────
    WITH expected_post(id, member_code, group_id, joined_date) AS (
        VALUES
            ('af65cf7b-6a53-4283-84f4-4e8fb8a42331'::UUID, 'M-0160', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE),
            ('5271e4e3-85d4-4bd8-aa79-76a5e7fbc482'::UUID, 'M-0161', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE),
            ('e71df6d6-147f-41cc-9c42-60f6f8db2fb6'::UUID, 'M-0162', '4b4ee23a-1951-429f-b2f4-c9942a9fdbde'::UUID, '2026-10-12'::DATE),
            ('1f912106-437e-4c89-8c9d-da29d22b6845'::UUID, 'M-0203', '3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, '2026-11-03'::DATE),
            ('2f935756-dc95-4e50-b0a9-40546e0ffbef'::UUID, 'M-0204', '3473f8b0-b9b0-4824-b92a-0b34b93811bb'::UUID, '2026-11-03'::DATE),
            ('e80c2238-b887-49dd-8c68-c9b19caa8df7'::UUID, 'M-0177', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE),
            ('ddef8f99-d782-4cbc-af24-4ded095d491c'::UUID, 'M-0178', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE),
            ('a906546f-ff1c-4e50-b8b7-3a30065a9c4f'::UUID, 'M-0179', 'd5ca38bc-5963-4801-81b2-bbfc72a43247'::UUID, '2026-10-21'::DATE),
            ('e349c429-49a9-40ac-bbad-e62687633e29'::UUID, 'M-0180', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE),
            ('097542df-8362-4e02-b14c-56aeaef945aa'::UUID, 'M-0181', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE),
            ('e53e9c48-fd58-41c1-9a79-721b08ff3241'::UUID, 'M-0182', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE),
            ('23088033-7a8f-48c4-81a3-80c618f23169'::UUID, 'M-0183', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE),
            ('0476a879-3940-47a5-9f5d-e71d58ffdd8a'::UUID, 'M-0184', '76ea8e5c-e9da-4dd5-9405-8e11d5dd37a1'::UUID, '2026-10-21'::DATE),
            ('24087185-a474-414a-b7b2-835d402cdd78'::UUID, 'M-0185', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE),
            ('42d504d3-7a5a-4659-bc15-e1d4466d8201'::UUID, 'M-0186', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE),
            ('734fe3e9-1bce-4e35-b030-e0322d262a10'::UUID, 'M-0187', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE),
            ('b52867de-cee4-4a2f-9666-19b290252542'::UUID, 'M-0188', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE),
            ('6780fee9-ec95-40a9-b42e-d8060f905e22'::UUID, 'M-0189', '57b34495-c561-4c97-8024-377b1213fd55'::UUID, '2026-10-21'::DATE),
            ('18e6d651-6e5c-4264-9252-6bf6372e294b'::UUID, 'M-0190', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE),
            ('9140c81b-5913-41fa-b583-71ab0bc5b390'::UUID, 'M-0191', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE),
            ('9c0d5dd5-ab42-4428-915c-00ddf8c49bf5'::UUID, 'M-0192', '5d1bf9da-3336-4585-9743-301feea74457'::UUID, '2026-11-04'::DATE)
    )
    SELECT COUNT(*) INTO v_post_w1_matches
    FROM expected_post ep
    JOIN members m ON m.id = ep.id
    WHERE m.member_code IS NOT DISTINCT FROM ep.member_code
      AND m.group_id    IS NOT DISTINCT FROM ep.group_id
      AND m.joined_date IS NOT DISTINCT FROM ep.joined_date
      AND m.joined_week IS NOT DISTINCT FROM 1;

    IF v_post_w1_matches <> 21 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [target_members]: Expected 21 members with joined_week=1, found %.',
            v_post_w1_matches;
    END IF;

    SELECT COUNT(*) INTO v_post_m0076_matches
    FROM members
    WHERE id          = v_m0076_id
      AND member_code IS NOT DISTINCT FROM 'M-0076'
      AND group_id    IS NOT DISTINCT FROM v_m0076_gid
      AND joined_date IS NOT DISTINCT FROM '2026-09-30'::DATE
      AND joined_week IS NOT DISTINCT FROM 1;

    IF v_post_m0076_matches <> 1 THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [M-0076]: Reference member M-0076 state changed unexpectedly!';
    END IF;

    SELECT COUNT(*) INTO v_post_collections_cnt
    FROM collections
    WHERE member_id = ANY(v_target_member_ids);

    IF v_post_collections_cnt IS DISTINCT FROM v_pre_collections_cnt THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [collections]: Collection count changed (% -> %).',
            v_pre_collections_cnt, v_post_collections_cnt;
    END IF;

    SELECT COALESCE(SUM(joined_week), 0) INTO v_post_other_jw_check
    FROM members
    WHERE NOT (id = ANY(v_target_member_ids));

    IF v_post_other_jw_check IS DISTINCT FROM v_pre_other_jw_check THEN
        RAISE EXCEPTION
            'POSTCONDITION FAILURE [non_target_members]: Non-target joined_week checksum changed (% -> %).',
            v_pre_other_jw_check, v_post_other_jw_check;
    END IF;

    RAISE NOTICE 'REQUIREMENT 6 CORRECTION VERIFIED SUCCESSFULLY: % members updated to joined_week=1; M-0076 and % collection rows untouched.',
        v_rows_updated, v_post_collections_cnt;
END $$;

COMMIT;
-- For dry-run testing, replace `COMMIT;` above with `ROLLBACK;` before executing.


-- =============================================================================
-- READ-ONLY VERIFICATION QUERIES (Run separately before/after execution)
-- =============================================================================
--
-- 1. Inspect the 21 affected members and M-0076 alongside their groups:
-- SELECT
--     g.group_code,
--     g.start_date AS group_start_date,
--     m.member_code,
--     m.joined_date,
--     m.joined_week,
--     m.status,
--     m.updated_at
-- FROM members m
-- JOIN groups g ON g.id = m.group_id
-- WHERE m.member_code IN (
--     'M-0160','M-0161','M-0162',
--     'M-0177','M-0178','M-0179',
--     'M-0180','M-0181','M-0182','M-0183','M-0184',
--     'M-0185','M-0186','M-0187','M-0188','M-0189',
--     'M-0190','M-0191','M-0192',
--     'M-0203','M-0204',
--     'M-0076'
-- )
-- ORDER BY g.group_code, m.member_seq;
--
-- 2. Check whether any member across the database has joined_week <> group-relative BW week:
-- SELECT
--     g.group_code,
--     g.start_date AS group_start_date,
--     m.member_code,
--     m.joined_date,
--     m.joined_week AS stored_joined_week,
--     GREATEST(1, (
--         ((GREATEST(0, (m.joined_date - DATE '2026-08-09')) / 7) + 1)
--         - ((GREATEST(0, (g.start_date - DATE '2026-08-09')) / 7) + 1)
--         + 1
--     )) AS expected_relative_bw_week
-- FROM members m
-- JOIN groups g ON g.id = m.group_id
-- WHERE g.start_date IS NOT NULL
--   AND m.joined_date IS NOT NULL
--   AND m.joined_date >= DATE '2026-08-09'
--   AND g.start_date >= DATE '2026-08-09'
-- ORDER BY g.group_code, m.member_seq;

