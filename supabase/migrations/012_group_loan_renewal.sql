-- ============================================================================
-- VEL Group Finance — Migration 012 (LOCAL ONLY — DO NOT EXECUTE ON PROD YET)
-- Group Loan Renewal: Additive Rounds, Customer Identity, Immutable History,
-- Atomic Renewal RPC, Historical Investment Protection & Round-Aware Completion
-- ============================================================================
-- PREREQUISITES:
--   - Migration 001..006, 009 applied.
--   - Migration 011 (`011_cash_guard_coordination.sql`) applied.
--   - Does NOT require or bundle draft Migration 010.
--   - Does NOT hardcode any production baseline counts or monetary values.
--
-- DESIGN GUARANTEES:
--   1. Additive only: zero renamed/dropped columns, zero mutated financial rows.
--   2. Backfills `customers` strictly 1:1 from `members` (NO auto-merge by name/phone).
--   3. Backfills `group_rounds` 1:1 from `groups` (Round 1 snapshot).
--   4. Backfills `group_round_members` 1:1 from `members` (preserves Closed/Completed).
--   5. Composite FKs enforce same-group integrity for round pointers, cycles,
--      round memberships, and investments at the PostgreSQL level.
--   6. Partial unique index prevents overlapping Active loans per customer.
--   7. `loan_transactions UNIQUE (loan_cycle_id)` prevents duplicate disbursements.
--   8. Partial unique index `collections (loan_cycle_id, week_number) WHERE Paid`.
--   9. Protects earlier rounds' linked `investments` from overwrite/deletion.
--  10. `renew_group_atomic()` is ACID atomic, idempotent (with payload-conflict
--      rejection), concurrency-safe (global cash lock + canonical row locks),
--      and strictly enforces Available Cash >= Net Cash Disbursed.
-- ============================================================================

BEGIN;

-- ============================================================================
-- SECTION A: PREREQUISITE CHECK
-- ============================================================================
DO $$
BEGIN
    IF to_regprocedure('public.acquire_cash_ledger_lock()') IS NULL THEN
        RAISE EXCEPTION 'Migration 012 requires Migration 011 (acquire_cash_ledger_lock) to be applied first.';
    END IF;
    IF to_regprocedure('public.get_authoritative_available_cash(date)') IS NULL THEN
        RAISE EXCEPTION 'Migration 012 requires Migration 011 (get_authoritative_available_cash) to be applied first.';
    END IF;
END $$;

-- ============================================================================
-- SECTION B: NEW TABLES (customers, group_rounds, group_round_members, idempotency)
-- ============================================================================

-- B.1 customers: Canonical person identity (explicit linking only — NEVER auto-merge)
CREATE TABLE IF NOT EXISTS customers (
    id              UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    customer_seq    BIGINT          GENERATED ALWAYS AS IDENTITY,
    customer_code   TEXT            GENERATED ALWAYS AS ('CUST-' || LPAD(customer_seq::TEXT, 4, '0')) STORED UNIQUE,
    full_name       VARCHAR(255)    NOT NULL,
    phone_number    VARCHAR(20)     NOT NULL,
    address         TEXT            NOT NULL,
    photo_url       TEXT,
    nominee         VARCHAR(255),
    id_proof        TEXT,
    remarks         TEXT,
    created_at      TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ     NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE customers IS
'Canonical customer identity. Backfilled 1:1 from members with NO speculative merging on shared phones or names.';

CREATE INDEX IF NOT EXISTS idx_customers_code ON customers (customer_code);
CREATE INDEX IF NOT EXISTS idx_customers_phone ON customers (phone_number);
CREATE INDEX IF NOT EXISTS idx_customers_name ON customers (full_name);

-- B.2 group_rounds: Immutable per-round contractual terms & funding snapshot
CREATE TABLE IF NOT EXISTS group_rounds (
    id                      UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    round_seq               BIGINT          GENERATED ALWAYS AS IDENTITY,
    round_code              TEXT            GENERATED ALWAYS AS ('RND-' || LPAD(round_seq::TEXT, 4, '0')) STORED UNIQUE,
    group_id                UUID            NOT NULL REFERENCES groups(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    round_number            INTEGER         NOT NULL CHECK (round_number >= 1),

    -- Contractual terms snapshot (immutable after creation for this round)
    scheme_id               UUID            NOT NULL REFERENCES schemes(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    weekly_installment      NUMERIC(12,2)   NOT NULL CHECK (weekly_installment > 0),
    start_date              DATE,
    end_date                DATE,
    disbursement_date       DATE,

    -- Funding source snapshot (strictly isolated per round)
    funding_source          VARCHAR(30)     NOT NULL DEFAULT 'Recycled Collections'
                                CHECK (funding_source IN ('Initial Investment', 'Additional Investment', 'Recycled Collections')),
    recycled_sub_type       VARCHAR(40)     NOT NULL DEFAULT 'Fully Recycled'
                                CHECK (recycled_sub_type IN ('Fully Recycled', 'Recycled + Owner Investment')),
    owner_investment_amount NUMERIC(12,2)   NOT NULL DEFAULT 0.00 CHECK (owner_investment_amount >= 0),

    -- Lifecycle & lineage
    status                  VARCHAR(20)     NOT NULL DEFAULT 'Active'
                                CHECK (status IN ('Draft', 'Active', 'Completed', 'Closed')),
    renewed_from_round_id   UUID            REFERENCES group_rounds(id) ON DELETE RESTRICT,
    remarks                 TEXT,
    idempotency_key         TEXT            UNIQUE,
    created_by              TEXT,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),

    CONSTRAINT group_rounds_group_number_unique UNIQUE (group_id, round_number),
    CONSTRAINT group_rounds_id_group_id_unique UNIQUE (id, group_id)
);

COMMENT ON TABLE group_rounds IS
'Per-round contractual snapshot (scheme, installment override, dates, funding, status) for a group.';

CREATE INDEX IF NOT EXISTS idx_group_rounds_group_id ON group_rounds (group_id);
CREATE INDEX IF NOT EXISTS idx_group_rounds_status ON group_rounds (status);
CREATE INDEX IF NOT EXISTS idx_group_rounds_start_date ON group_rounds (start_date);
CREATE UNIQUE INDEX IF NOT EXISTS uq_group_rounds_one_active
    ON group_rounds (group_id)
    WHERE status = 'Active';

-- B.3 group_round_members: Immutable per-round membership, status & joining record
CREATE TABLE IF NOT EXISTS group_round_members (
    id                      UUID            PRIMARY KEY DEFAULT gen_random_uuid(),
    group_id                UUID            NOT NULL,
    round_id                UUID            NOT NULL,
    member_id               UUID            NOT NULL,
    customer_id             UUID            NOT NULL REFERENCES customers(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    loan_cycle_id           UUID            REFERENCES loan_cycles(id) ON DELETE RESTRICT ON UPDATE CASCADE,

    member_status_in_round  VARCHAR(20)     NOT NULL DEFAULT 'Active'
                                CHECK (member_status_in_round IN ('Active', 'Completed', 'Closed')),
    previous_member_status  VARCHAR(20)
                                CHECK (previous_member_status IS NULL OR previous_member_status IN ('Active', 'Completed', 'Closed')),
    membership_role         VARCHAR(30)     NOT NULL DEFAULT 'Initial'
                                CHECK (membership_role IN ('Initial', 'Returning', 'CrossGroupReturning', 'New')),
    joined_week             INTEGER         NOT NULL DEFAULT 1 CHECK (joined_week >= 1),
    joined_date             DATE,
    created_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    updated_at              TIMESTAMPTZ     NOT NULL DEFAULT NOW(),

    CONSTRAINT grm_round_member_unique UNIQUE (round_id, member_id),
    CONSTRAINT grm_round_customer_unique UNIQUE (round_id, customer_id),
    CONSTRAINT grm_round_group_fkey
        FOREIGN KEY (round_id, group_id) REFERENCES group_rounds(id, group_id)
        ON DELETE RESTRICT ON UPDATE CASCADE,
    CONSTRAINT grm_member_group_fkey
        FOREIGN KEY (member_id, group_id) REFERENCES members(id, group_id)
        ON DELETE RESTRICT ON UPDATE CASCADE
);

COMMENT ON TABLE group_round_members IS
'Preserves round-specific member status (including prior Closed early closures), joining week/date, and customer link.';

CREATE INDEX IF NOT EXISTS idx_grm_group_id ON group_round_members (group_id);
CREATE INDEX IF NOT EXISTS idx_grm_round_id ON group_round_members (round_id);
CREATE INDEX IF NOT EXISTS idx_grm_member_id ON group_round_members (member_id);
CREATE INDEX IF NOT EXISTS idx_grm_customer_id ON group_round_members (customer_id);
CREATE INDEX IF NOT EXISTS idx_grm_loan_cycle_id ON group_round_members (loan_cycle_id);

-- B.4 group_renewal_idempotency_keys: Safe retry & payload-conflict rejection
CREATE TABLE IF NOT EXISTS group_renewal_idempotency_keys (
    idempotency_key     TEXT        PRIMARY KEY,
    group_id            UUID        NOT NULL REFERENCES groups(id) ON DELETE RESTRICT,
    request_fingerprint TEXT        NOT NULL,
    response_payload    JSONB       NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- B.5 member_onboarding_idempotency_keys: Safe retry for atomic renewed-round late joiners
CREATE TABLE IF NOT EXISTS member_onboarding_idempotency_keys (
    idempotency_key     TEXT        PRIMARY KEY,
    group_id            UUID        NOT NULL REFERENCES groups(id) ON DELETE RESTRICT,
    request_fingerprint TEXT        NOT NULL,
    response_payload    JSONB       NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- ============================================================================
-- SECTION C: ADDITIVE COLUMNS ON EXISTING TABLES
-- ============================================================================

ALTER TABLE groups
    ADD COLUMN IF NOT EXISTS current_round_id UUID,
    ADD COLUMN IF NOT EXISTS current_round_number INTEGER NOT NULL DEFAULT 1;

ALTER TABLE members
    ADD COLUMN IF NOT EXISTS customer_id UUID REFERENCES customers(id) ON DELETE RESTRICT ON UPDATE CASCADE;

ALTER TABLE loan_cycles
    ADD COLUMN IF NOT EXISTS round_id UUID,
    ADD COLUMN IF NOT EXISTS customer_id UUID REFERENCES customers(id) ON DELETE RESTRICT ON UPDATE CASCADE,
    ADD COLUMN IF NOT EXISTS weekly_installment NUMERIC(12,2),
    ADD COLUMN IF NOT EXISTS joined_week INTEGER NOT NULL DEFAULT 1,
    ADD COLUMN IF NOT EXISTS joined_date DATE;

ALTER TABLE investments
    ADD COLUMN IF NOT EXISTS round_id UUID,
    ADD COLUMN IF NOT EXISTS idempotency_key TEXT;

-- Add CHECK constraints idempotently
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'groups_current_round_number_positive') THEN
        ALTER TABLE groups ADD CONSTRAINT groups_current_round_number_positive CHECK (current_round_number >= 1);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loan_cycles_weekly_installment_positive') THEN
        ALTER TABLE loan_cycles ADD CONSTRAINT loan_cycles_weekly_installment_positive CHECK (weekly_installment IS NULL OR weekly_installment > 0);
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loan_cycles_joined_week_positive') THEN
        ALTER TABLE loan_cycles ADD CONSTRAINT loan_cycles_joined_week_positive CHECK (joined_week >= 1);
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS idx_groups_current_round_id ON groups (current_round_id);
CREATE INDEX IF NOT EXISTS idx_members_customer_id ON members (customer_id);
CREATE INDEX IF NOT EXISTS idx_loan_cycles_round_id ON loan_cycles (round_id);
CREATE INDEX IF NOT EXISTS idx_loan_cycles_customer_id ON loan_cycles (customer_id);
CREATE INDEX IF NOT EXISTS idx_investments_round_id ON investments (round_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_investments_idempotency_key
    ON investments (idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- ============================================================================
-- SECTION D: 1:1 BACKFILL (ZERO MERGING, ZERO FINANCIAL VALUE CHANGES)
-- ============================================================================

-- D.1 Snapshot pre-migration financial totals for dynamic zero-drift verification
DO $$
DECLARE
    v_pre_groups INT;
    v_pre_members INT;
    v_pre_cycles INT;
    v_pre_txs INT;
    v_pre_colls INT;
    v_pre_invs INT;
    v_pre_tx_loan NUMERIC(12,2);
    v_pre_tx_note NUMERIC(12,2);
    v_pre_tx_cash NUMERIC(12,2);
    v_pre_coll_sum NUMERIC(12,2);
    v_pre_inv_sum NUMERIC(12,2);
    v_dup_tx INT;
    v_dup_col_wk INT;
    v_has_legacy_ov BOOLEAN := FALSE;
BEGIN
    SELECT COUNT(*) INTO v_pre_groups FROM groups;
    SELECT COUNT(*) INTO v_pre_members FROM members;
    SELECT COUNT(*) INTO v_pre_cycles FROM loan_cycles;
    SELECT COUNT(*) INTO v_pre_txs FROM loan_transactions;
    SELECT COUNT(*) INTO v_pre_colls FROM collections WHERE payment_status = 'Paid';
    SELECT COUNT(*) INTO v_pre_invs FROM investments;
    SELECT COALESCE(SUM(loan_amount), 0), COALESCE(SUM(note_cost), 0), COALESCE(SUM(cash_given), 0)
      INTO v_pre_tx_loan, v_pre_tx_note, v_pre_tx_cash FROM loan_transactions;
    SELECT COALESCE(SUM(amount_paid), 0) INTO v_pre_coll_sum FROM collections WHERE payment_status = 'Paid';
    SELECT COALESCE(SUM(amount), 0) INTO v_pre_inv_sum FROM investments;

    -- Verify zero duplicate loan_transactions per cycle & zero duplicate Paid weeks per cycle
    SELECT COUNT(*) INTO v_dup_tx FROM (
        SELECT loan_cycle_id FROM loan_transactions GROUP BY loan_cycle_id HAVING COUNT(*) > 1
    ) d;
    IF v_dup_tx > 0 THEN
        RAISE EXCEPTION 'Cannot add UNIQUE(loan_cycle_id) on loan_transactions: found % duplicate cycles.', v_dup_tx;
    END IF;

    SELECT COUNT(*) INTO v_dup_col_wk FROM (
        SELECT loan_cycle_id, week_number FROM collections WHERE payment_status = 'Paid'
        GROUP BY loan_cycle_id, week_number HAVING COUNT(*) > 1
    ) d;
    IF v_dup_col_wk > 0 THEN
        RAISE EXCEPTION 'Cannot add unique Paid week index on collections: found % duplicate (loan_cycle_id, week_number).', v_dup_col_wk;
    END IF;

    -- 1. Backfill customers 1:1 from members (using deterministic member id order; never merges)
    INSERT INTO customers (id, full_name, phone_number, address, photo_url, nominee, id_proof, remarks, created_at, updated_at)
    SELECT
        m.id,
        m.member_name,
        m.phone_number,
        m.address,
        m.photo_url,
        m.nominee,
        m.id_proof,
        m.remarks,
        m.created_at,
        m.updated_at
    FROM members m
    WHERE m.customer_id IS NULL
      AND NOT EXISTS (SELECT 1 FROM customers c WHERE c.id = m.id)
    ORDER BY m.created_at, m.id;

    UPDATE members m
    SET customer_id = m.id
    WHERE m.customer_id IS NULL
      AND EXISTS (SELECT 1 FROM customers c WHERE c.id = m.id);

    -- 2. Backfill group_rounds 1:1 from groups (Round 1 snapshot)
    --    Uses groups.weekly_installment -> settings override -> schemes.weekly_installment
    INSERT INTO group_rounds (
        group_id, round_number, scheme_id, weekly_installment, start_date, end_date,
        disbursement_date, funding_source, recycled_sub_type, owner_investment_amount,
        status, remarks, created_at, updated_at
    )
    SELECT
        g.id,
        1,
        g.scheme_id,
        COALESCE(
            NULLIF(g.weekly_installment, 0),
            NULLIF(st.value, '')::NUMERIC(12,2),
            s.weekly_installment
        ),
        g.start_date,
        CASE WHEN g.status IN ('Completed', 'Closed') THEN lc_end.max_end_date ELSE NULL END,
        g.start_date,
        COALESCE(g.funding_source, 'Recycled Collections'),
        COALESCE(g.recycled_sub_type, 'Fully Recycled'),
        COALESCE(g.owner_investment_amount, 0.00),
        CASE WHEN g.status = 'Renewed' THEN 'Completed' ELSE g.status END,
        g.remarks,
        g.created_at,
        g.updated_at
    FROM groups g
    JOIN schemes s ON s.id = g.scheme_id
    LEFT JOIN settings st ON st.key = ('group_weekly_installment:' || g.id::TEXT)
    LEFT JOIN (
        SELECT group_id, MAX(end_date) AS max_end_date
        FROM loan_cycles
        GROUP BY group_id
    ) lc_end ON lc_end.group_id = g.id
    WHERE NOT EXISTS (
        SELECT 1 FROM group_rounds gr WHERE gr.group_id = g.id AND gr.round_number = 1
    )
    ORDER BY g.created_at, g.id;

    -- 3. Populate groups.current_round_id and current_round_number
    UPDATE groups g
    SET current_round_id = gr.id,
        current_round_number = gr.round_number
    FROM (
        SELECT DISTINCT ON (group_id) id, group_id, round_number
        FROM group_rounds
        ORDER BY group_id, round_number DESC
    ) gr
    WHERE gr.group_id = g.id
      AND g.current_round_id IS NULL;

    -- 4. Backfill loan_cycles round_id, customer_id, weekly_installment, joined_week, joined_date
    UPDATE loan_cycles lc
    SET round_id = gr.id,
        customer_id = m.customer_id,
        weekly_installment = gr.weekly_installment,
        joined_week = COALESCE(m.joined_week, 1),
        joined_date = m.joined_date
    FROM group_rounds gr, members m
    WHERE gr.group_id = lc.group_id AND gr.round_number = 1
      AND m.id = lc.member_id
      AND (lc.round_id IS NULL OR lc.customer_id IS NULL OR lc.weekly_installment IS NULL);

    -- 5. Backfill group_round_members 1:1 from members (preserves Closed/Completed accurately)
    INSERT INTO group_round_members (
        group_id, round_id, member_id, customer_id, loan_cycle_id,
        member_status_in_round, previous_member_status, membership_role,
        joined_week, joined_date, created_at, updated_at
    )
    SELECT
        m.group_id,
        gr.id,
        m.id,
        m.customer_id,
        lc.id,
        m.status,
        NULL,
        'Initial',
        COALESCE(m.joined_week, 1),
        m.joined_date,
        m.created_at,
        m.updated_at
    FROM members m
    JOIN group_rounds gr ON gr.group_id = m.group_id AND gr.round_number = 1
    LEFT JOIN loan_cycles lc ON lc.member_id = m.id AND lc.round_id = gr.id
    WHERE NOT EXISTS (
        SELECT 1 FROM group_round_members grm WHERE grm.round_id = gr.id AND grm.member_id = m.id
    );

    -- 6. Backfill investments.round_id for group-linked historical investments
    UPDATE investments i
    SET round_id = gr.id
    FROM group_rounds gr
    WHERE i.group_id = gr.group_id
      AND gr.round_number = 1
      AND i.group_id IS NOT NULL
      AND i.round_id IS NULL;

    -- 7. Dynamic Zero-Drift Assertions inside transaction
    IF (SELECT COUNT(*) FROM groups) <> v_pre_groups THEN
        RAISE EXCEPTION 'Zero-drift violation: groups count changed.';
    END IF;
    IF (SELECT COUNT(*) FROM groups WHERE current_round_id IS NULL) > 0 THEN
        RAISE EXCEPTION 'Backfill incomplete: groups with NULL current_round_id.';
    END IF;
    IF (SELECT COUNT(*) FROM members) <> v_pre_members THEN
        RAISE EXCEPTION 'Zero-drift violation: members count changed.';
    END IF;
    IF (SELECT COUNT(*) FROM members WHERE customer_id IS NULL) > 0 THEN
        RAISE EXCEPTION 'Backfill incomplete: members with NULL customer_id.';
    END IF;
    IF (SELECT COUNT(*) FROM loan_cycles) <> v_pre_cycles THEN
        RAISE EXCEPTION 'Zero-drift violation: loan_cycles count changed.';
    END IF;
    IF (SELECT COUNT(*) FROM loan_cycles WHERE round_id IS NULL OR customer_id IS NULL OR weekly_installment IS NULL) > 0 THEN
        RAISE EXCEPTION 'Backfill incomplete: loan_cycles missing round_id/customer_id/weekly_installment.';
    END IF;
    IF (SELECT COUNT(*) FROM group_round_members) <> v_pre_members THEN
        RAISE EXCEPTION 'Backfill mismatch: group_round_members count != members count.';
    END IF;
    IF (SELECT COUNT(*) FROM loan_transactions) <> v_pre_txs THEN
        RAISE EXCEPTION 'Zero-drift violation: loan_transactions count changed.';
    END IF;
    IF (SELECT COALESCE(SUM(loan_amount), 0) FROM loan_transactions) <> v_pre_tx_loan
       OR (SELECT COALESCE(SUM(note_cost), 0) FROM loan_transactions) <> v_pre_tx_note
       OR (SELECT COALESCE(SUM(cash_given), 0) FROM loan_transactions) <> v_pre_tx_cash THEN
        RAISE EXCEPTION 'Zero-drift violation: loan_transactions monetary totals changed.';
    END IF;
    IF (SELECT COUNT(*) FROM collections WHERE payment_status = 'Paid') <> v_pre_colls
       OR (SELECT COALESCE(SUM(amount_paid), 0) FROM collections WHERE payment_status = 'Paid') <> v_pre_coll_sum THEN
        RAISE EXCEPTION 'Zero-drift violation: Paid collections count or sum changed.';
    END IF;
    IF (SELECT COUNT(*) FROM investments) <> v_pre_invs
       OR (SELECT COALESCE(SUM(amount), 0) FROM investments) <> v_pre_inv_sum THEN
        RAISE EXCEPTION 'Zero-drift violation: investments count or sum changed.';
    END IF;
END $$;

-- ============================================================================
-- SECTION E: DATABASE-LEVEL INTEGRITY CONSTRAINTS & UNIQUE INDEXES
-- ============================================================================

DO $$
BEGIN
    -- Same-group round pointer constraint on groups
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'groups_current_round_same_group_fkey') THEN
        ALTER TABLE groups
            ADD CONSTRAINT groups_current_round_same_group_fkey
            FOREIGN KEY (current_round_id, id) REFERENCES group_rounds(id, group_id)
            ON DELETE RESTRICT;
    END IF;

    -- Same-group round constraint on loan_cycles
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loan_cycles_round_same_group_fkey') THEN
        ALTER TABLE loan_cycles
            ADD CONSTRAINT loan_cycles_round_same_group_fkey
            FOREIGN KEY (round_id, group_id) REFERENCES group_rounds(id, group_id)
            ON DELETE RESTRICT;
    END IF;

    -- Same-group round constraint on investments (when round_id IS NOT NULL)
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'investments_round_same_group_fkey') THEN
        ALTER TABLE investments
            ADD CONSTRAINT investments_round_same_group_fkey
            FOREIGN KEY (round_id, group_id) REFERENCES group_rounds(id, group_id)
            ON DELETE RESTRICT;
    END IF;

    -- One loan cycle per member per round
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loan_cycles_round_member_unique') THEN
        ALTER TABLE loan_cycles
            ADD CONSTRAINT loan_cycles_round_member_unique UNIQUE (round_id, member_id);
    END IF;

    -- Exactly one disbursement per loan cycle
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'loan_transactions_loan_cycle_unique') THEN
        ALTER TABLE loan_transactions
            ADD CONSTRAINT loan_transactions_loan_cycle_unique UNIQUE (loan_cycle_id);
    END IF;
END $$;

-- Enforce at most ONE Active loan cycle per customer across ALL groups
CREATE UNIQUE INDEX IF NOT EXISTS uq_loan_cycles_one_active_per_customer
    ON loan_cycles (customer_id)
    WHERE status = 'Active' AND customer_id IS NOT NULL;

-- Enforce unique Paid week_number per loan cycle (allows Pending/Partial/Waived)
CREATE UNIQUE INDEX IF NOT EXISTS uq_collections_paid_cycle_week
    ON collections (loan_cycle_id, week_number)
    WHERE payment_status = 'Paid';

-- updated_at triggers for new tables
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'customers_updated_at') THEN
        CREATE TRIGGER customers_updated_at BEFORE UPDATE ON customers FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'group_rounds_updated_at') THEN
        CREATE TRIGGER group_rounds_updated_at BEFORE UPDATE ON group_rounds FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_trigger WHERE tgname = 'grm_updated_at') THEN
        CREATE TRIGGER grm_updated_at BEFORE UPDATE ON group_round_members FOR EACH ROW EXECUTE FUNCTION update_updated_at_column();
    END IF;
END $$;

-- ============================================================================
-- SECTION F: BACKWARD-COMPATIBILITY & HISTORICAL INVESTMENT PROTECTION TRIGGERS
-- ============================================================================

-- F.1 Auto-create Round 1 for any ordinary newly inserted group (even from older app code)
CREATE OR REPLACE FUNCTION trg_groups_ensure_initial_round()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_round_id UUID;
    v_scheme_inst NUMERIC(12,2);
BEGIN
    IF NEW.current_round_id IS NULL THEN
        SELECT weekly_installment INTO v_scheme_inst FROM schemes WHERE id = NEW.scheme_id;
        INSERT INTO group_rounds (
            group_id, round_number, scheme_id, weekly_installment,
            start_date, disbursement_date,
            funding_source, recycled_sub_type, owner_investment_amount,
            status, remarks
        ) VALUES (
            NEW.id, 1, NEW.scheme_id,
            COALESCE(NULLIF(NEW.weekly_installment, 0), v_scheme_inst, 760.00),
            NEW.start_date, NEW.start_date,
            COALESCE(NEW.funding_source, 'Recycled Collections'),
            COALESCE(NEW.recycled_sub_type, 'Fully Recycled'),
            COALESCE(NEW.owner_investment_amount, 0.00),
            CASE WHEN NEW.status = 'Renewed' THEN 'Active' ELSE NEW.status END,
            NEW.remarks
        )
        RETURNING id INTO v_round_id;

        UPDATE groups
        SET current_round_id = v_round_id,
            current_round_number = 1
        WHERE id = NEW.id;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_groups_after_insert_round ON groups;
CREATE TRIGGER trg_groups_after_insert_round
    AFTER INSERT ON groups
    FOR EACH ROW
    EXECUTE FUNCTION trg_groups_ensure_initial_round();

-- F.2 Auto-create 1:1 customer identity & current-round membership for new members
CREATE OR REPLACE FUNCTION trg_members_ensure_customer_before()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_cust_id UUID;
BEGIN
    IF NEW.customer_id IS NULL THEN
        INSERT INTO customers (full_name, phone_number, address, photo_url, nominee, id_proof, remarks)
        VALUES (NEW.member_name, NEW.phone_number, NEW.address, NEW.photo_url, NEW.nominee, NEW.id_proof, NEW.remarks)
        RETURNING id INTO v_cust_id;
        NEW.customer_id := v_cust_id;
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION trg_members_ensure_round_member_after()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_round_id UUID;
    v_round_number INT;
    v_role VARCHAR(30);
BEGIN
    SELECT g.current_round_id, COALESCE(gr.round_number, g.current_round_number, 1)
    INTO v_round_id, v_round_number
    FROM groups g
    LEFT JOIN group_rounds gr ON gr.id = g.current_round_id
    WHERE g.id = NEW.group_id;

    IF v_round_id IS NOT NULL THEN
        v_role := CASE WHEN COALESCE(v_round_number, 1) > 1 THEN 'New' ELSE 'Initial' END;
        INSERT INTO group_round_members (
            group_id, round_id, member_id, customer_id,
            member_status_in_round, membership_role, joined_week, joined_date
        ) VALUES (
            NEW.group_id, v_round_id, NEW.id, NEW.customer_id,
            NEW.status, v_role, COALESCE(NEW.joined_week, 1), NEW.joined_date
        )
        ON CONFLICT (round_id, member_id) DO NOTHING;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_members_before_insert_customer ON members;
CREATE TRIGGER trg_members_before_insert_customer
    BEFORE INSERT ON members
    FOR EACH ROW
    EXECUTE FUNCTION trg_members_ensure_customer_before();

DROP TRIGGER IF EXISTS trg_members_after_insert_grm ON members;
CREATE TRIGGER trg_members_after_insert_grm
    AFTER INSERT ON members
    FOR EACH ROW
    EXECUTE FUNCTION trg_members_ensure_round_member_after();

-- F.3 Auto-populate round_id, customer_id, weekly_installment on loan_cycles if omitted
CREATE OR REPLACE FUNCTION trg_loan_cycles_populate_round_before()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_round RECORD;
    v_mem RECORD;
    v_scheme_inst NUMERIC(12,2);
BEGIN
    IF NEW.round_id IS NULL THEN
        SELECT id, weekly_installment INTO v_round
        FROM group_rounds
        WHERE group_id = NEW.group_id
        ORDER BY (status = 'Active') DESC, round_number DESC
        LIMIT 1;
        IF FOUND THEN
            NEW.round_id := v_round.id;
            IF NEW.weekly_installment IS NULL THEN
                NEW.weekly_installment := v_round.weekly_installment;
            END IF;
        END IF;
    END IF;

    IF NEW.weekly_installment IS NULL AND NEW.round_id IS NOT NULL THEN
        SELECT weekly_installment INTO NEW.weekly_installment
        FROM group_rounds WHERE id = NEW.round_id;
    END IF;
    IF NEW.weekly_installment IS NULL THEN
        SELECT weekly_installment INTO v_scheme_inst FROM schemes WHERE id = NEW.scheme_id;
        NEW.weekly_installment := v_scheme_inst;
    END IF;

    IF NEW.customer_id IS NULL THEN
        SELECT customer_id, joined_week, joined_date INTO v_mem FROM members WHERE id = NEW.member_id;
        IF FOUND THEN
            NEW.customer_id := v_mem.customer_id;
            IF NEW.joined_week IS NULL THEN
                NEW.joined_week := COALESCE(v_mem.joined_week, 1);
            END IF;
            IF NEW.joined_date IS NULL THEN
                NEW.joined_date := v_mem.joined_date;
            END IF;
        END IF;
    END IF;

    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION trg_loan_cycles_link_grm_after()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF NEW.round_id IS NOT NULL AND NEW.customer_id IS NOT NULL THEN
        INSERT INTO group_round_members (
            group_id, round_id, member_id, customer_id, loan_cycle_id,
            member_status_in_round, joined_week, joined_date
        ) VALUES (
            NEW.group_id, NEW.round_id, NEW.member_id, NEW.customer_id, NEW.id,
            NEW.status, COALESCE(NEW.joined_week, 1), NEW.joined_date
        )
        ON CONFLICT (round_id, member_id) DO UPDATE
        SET loan_cycle_id = COALESCE(EXCLUDED.loan_cycle_id, group_round_members.loan_cycle_id),
            member_status_in_round = EXCLUDED.member_status_in_round,
            joined_week = COALESCE(EXCLUDED.joined_week, group_round_members.joined_week),
            joined_date = COALESCE(EXCLUDED.joined_date, group_round_members.joined_date),
            updated_at = NOW();
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_loan_cycles_before_insert_round ON loan_cycles;
CREATE TRIGGER trg_loan_cycles_before_insert_round
    BEFORE INSERT ON loan_cycles
    FOR EACH ROW
    EXECUTE FUNCTION trg_loan_cycles_populate_round_before();

DROP TRIGGER IF EXISTS trg_loan_cycles_after_write_grm ON loan_cycles;
CREATE TRIGGER trg_loan_cycles_after_write_grm
    AFTER INSERT OR UPDATE OF status ON loan_cycles
    FOR EACH ROW
    EXECUTE FUNCTION trg_loan_cycles_link_grm_after();

-- F.4 Auto-link investments.round_id & protect historical rounds' investments from overwrite/delete
CREATE OR REPLACE FUNCTION trg_investments_protect_history()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_curr_round_id UUID;
    v_old_round_status TEXT;
BEGIN
    -- On INSERT: auto-attach current round_id if group_id is provided and round_id omitted
    IF TG_OP = 'INSERT' THEN
        IF NEW.group_id IS NOT NULL AND NEW.round_id IS NULL THEN
            SELECT current_round_id INTO v_curr_round_id FROM groups WHERE id = NEW.group_id;
            NEW.round_id := v_curr_round_id;
        END IF;
        RETURN NEW;
    END IF;

    -- Allow database administrators for explicit audited corrections.
    -- NOTE: Inside SECURITY DEFINER triggers, `current_user` is the function owner,
    -- so inspect the effective caller role (`current_setting('role', true)` / `session_user`).
    IF COALESCE(NULLIF(current_setting('role', true), 'none'), session_user) IN ('postgres', 'supabase_admin') THEN
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;
        END IF;
        RETURN NEW;
    END IF;

    -- Block application-level overwrite/deletion of investments tied to Completed/Closed
    -- or non-current historical rounds (protects GRP-0015 ₹11,520 & GRP-0022 ₹8,520).
    IF OLD.round_id IS NOT NULL THEN
        SELECT status INTO v_old_round_status FROM group_rounds WHERE id = OLD.round_id;
        SELECT current_round_id INTO v_curr_round_id FROM groups WHERE id = OLD.group_id;
        IF v_old_round_status IN ('Completed', 'Closed')
           OR (v_curr_round_id IS NOT NULL AND OLD.round_id <> v_curr_round_id)
        THEN
            RAISE EXCEPTION 'Historical investment % belongs to a completed/previous round and cannot be modified or deleted.',
                COALESCE(OLD.investment_code, OLD.id::TEXT);
        END IF;
    END IF;

    IF TG_OP = 'DELETE' THEN
        RETURN OLD;
    END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_investments_protect_history ON investments;
CREATE TRIGGER trg_investments_protect_history
    BEFORE INSERT OR UPDATE OR DELETE ON investments
    FOR EACH ROW
    EXECUTE FUNCTION trg_investments_protect_history();

-- F.5 Prevent older app versions from silently mutating a renewed group's round-scoped columns
--     via generic groups UPDATE after Round 2+ exists.
CREATE OR REPLACE FUNCTION trg_groups_protect_renewed_metadata()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
BEGIN
    IF COALESCE(NULLIF(current_setting('role', true), 'none'), session_user) IN ('postgres', 'supabase_admin')
       OR COALESCE(current_setting('vel.in_checked_renewal', true), '') = 'true'
    THEN
        RETURN NEW;
    END IF;

    IF OLD.current_round_number > 1 AND NEW.scheme_id <> OLD.scheme_id THEN
        RAISE EXCEPTION 'Cannot mutate groups.scheme_id directly on a renewed group; use Renew Loan workflow.';
    END IF;

    -- Prevent generic status edit from marking a Completed group Renewed without creating a round
    IF OLD.status = 'Completed' AND NEW.status = 'Renewed' THEN
        RAISE EXCEPTION 'Direct status transition Completed -> Renewed is disabled; use renew_group_atomic().';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_groups_protect_renewed_metadata ON groups;
CREATE TRIGGER trg_groups_protect_renewed_metadata
    BEFORE UPDATE ON groups
    FOR EACH ROW
    EXECUTE FUNCTION trg_groups_protect_renewed_metadata();

-- F.6 Synchronize ordinary Draft activation & current-round edits from `groups` -> `group_rounds`
--     and active `loan_cycles.weekly_installment` (NEVER mutates Completed/Closed historical rounds!).
CREATE OR REPLACE FUNCTION trg_groups_sync_current_round()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_rnd_status TEXT;
    v_rnd_number INT;
    v_eff_inst NUMERIC(12,2);
    v_scheme_inst NUMERIC(12,2);
BEGIN
    IF COALESCE(current_setting('vel.in_checked_renewal', true), '') = 'true'
       OR NEW.current_round_id IS NULL
    THEN
        RETURN NEW;
    END IF;

    SELECT status, round_number INTO v_rnd_status, v_rnd_number
    FROM group_rounds WHERE id = NEW.current_round_id;

    -- Never mutate already Completed or Closed historical round snapshots
    IF v_rnd_status NOT IN ('Draft', 'Active') THEN
        RETURN NEW;
    END IF;

    -- Only propagate legacy `groups.*` term columns for Round 1 (non-renewed groups);
    -- renewed rounds (round_number > 1) are updated explicitly via round-aware endpoints/RPCs.
    IF v_rnd_number = 1 THEN
        SELECT weekly_installment INTO v_scheme_inst FROM schemes WHERE id = NEW.scheme_id;
        v_eff_inst := COALESCE(NULLIF(NEW.weekly_installment, 0), v_scheme_inst, 760.00);

        UPDATE group_rounds
        SET status = CASE WHEN NEW.status = 'Renewed' THEN status ELSE NEW.status END,
            start_date = COALESCE(NEW.start_date, start_date),
            disbursement_date = COALESCE(
                CASE WHEN OLD.status = 'Draft' AND NEW.status = 'Active' THEN NEW.start_date ELSE disbursement_date END,
                NEW.start_date
            ),
            weekly_installment = v_eff_inst,
            funding_source = COALESCE(NEW.funding_source, funding_source),
            recycled_sub_type = COALESCE(NEW.recycled_sub_type, recycled_sub_type),
            owner_investment_amount = COALESCE(NEW.owner_investment_amount, owner_investment_amount),
            remarks = NEW.remarks,
            end_date = CASE WHEN NEW.status IN ('Completed', 'Closed') AND end_date IS NULL THEN (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE ELSE end_date END,
            updated_at = NOW()
        WHERE id = NEW.current_round_id
          AND status IN ('Draft', 'Active');

        -- Keep active cycles' schedule installment override aligned (never changes scheme_id!)
        IF NEW.weekly_installment IS DISTINCT FROM OLD.weekly_installment THEN
            UPDATE loan_cycles
            SET weekly_installment = v_eff_inst,
                updated_at = NOW()
            WHERE round_id = NEW.current_round_id
              AND status = 'Active';
        END IF;
    ELSIF NEW.status IN ('Completed', 'Closed') AND OLD.status = 'Active' THEN
        -- For renewed rounds (R2+), still propagate group Active -> Completed/Closed transition cleanly
        UPDATE group_rounds
        SET status = NEW.status,
            end_date = COALESCE(end_date, (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE),
            updated_at = NOW()
        WHERE id = NEW.current_round_id
          AND status = 'Active';
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_groups_after_update_sync_round ON groups;
CREATE TRIGGER trg_groups_after_update_sync_round
    AFTER UPDATE ON groups
    FOR EACH ROW
    EXECUTE FUNCTION trg_groups_sync_current_round();

-- F.7 Protect historical previous rounds' receipts from app-level repricing/deletion
--     (DB administrators remain exempt for audited corrections).
CREATE OR REPLACE FUNCTION trg_collections_protect_prior_rounds()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_cyc_round_id UUID;
    v_curr_round_id UUID;
    v_caller_role TEXT;
BEGIN
    v_caller_role := COALESCE(NULLIF(current_setting('role', true), 'none'), session_user);
    IF v_caller_role IN ('postgres', 'supabase_admin') THEN
        IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
        RETURN NEW;
    END IF;

    SELECT round_id INTO v_cyc_round_id FROM loan_cycles WHERE id = OLD.loan_cycle_id;
    SELECT current_round_id INTO v_curr_round_id FROM groups WHERE id = OLD.group_id;

    IF v_cyc_round_id IS NOT NULL AND v_curr_round_id IS NOT NULL AND v_cyc_round_id <> v_curr_round_id THEN
        RAISE EXCEPTION 'Cannot modify or delete receipt % from a previous completed round (round_id: %). Use an audited admin adjustment instead.',
            COALESCE(OLD.receipt_code, OLD.id::TEXT), v_cyc_round_id;
    END IF;

    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS trg_collections_protect_prior_rounds ON collections;
CREATE TRIGGER trg_collections_protect_prior_rounds
    BEFORE UPDATE OR DELETE ON collections
    FOR EACH ROW
    EXECUTE FUNCTION trg_collections_protect_prior_rounds();

-- Default rollout gate: PAUSED ('false') until operator finishes upgrade & explicitly enables!
INSERT INTO settings (key, value, description, created_at, updated_at)
VALUES ('renewal_feature_enabled', 'false', 'Rollout gate for Group Loan Renewal (set true only after backend + frontend deploy).', NOW(), NOW())
ON CONFLICT (key) DO NOTHING;

-- ============================================================================
-- SECTION G: ATOMIC, IDEMPOTENT, CONCURRENCY-SAFE GROUP RENEWAL RPC
-- ============================================================================
CREATE OR REPLACE FUNCTION renew_group_atomic(
    p_group_id UUID,
    p_payload JSONB,
    p_idempotency_key TEXT,
    p_actor TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_key TEXT;
    v_fingerprint TEXT;
    v_existing RECORD;
    v_group RECORD;
    v_prev_round RECORD;
    v_scheme RECORD;
    v_scheme_id UUID;
    v_start_date DATE;
    v_disbursement_date DATE;
    v_weekly_installment NUMERIC(12,2);
    v_funding_source VARCHAR(30);
    v_recycled_sub_type VARCHAR(40);
    v_owner_inv_amount NUMERIC(12,2);
    v_remarks TEXT;
    v_participants JSONB;
    v_part JSONB;
    v_part_count INT;
    v_new_round_number INT;
    v_new_round_id UUID;
    v_loan_amount NUMERIC(12,2);
    v_note_cost NUMERIC(12,2);
    v_cash_given NUMERIC(12,2);
    v_total_principal NUMERIC(12,2);
    v_total_note_cost NUMERIC(12,2);
    v_total_net_cash NUMERIC(12,2);
    v_total_repayment NUMERIC(12,2);
    v_cash_check JSONB;
    v_ist_today DATE;
    v_unsettled_count INT;
    v_bad_cycle_count INT;
    v_active_cycle_count INT;
    v_seen_customers UUID[] := ARRAY[]::UUID[];
    v_seen_members UUID[] := ARRAY[]::UUID[];
    v_cust_id UUID;
    v_mem_id UUID;
    v_prev_mem_status TEXT;
    v_role VARCHAR(30);
    v_next_cycle_num INT;
    v_new_cycle_id UUID;
    v_new_tx_id UUID;
    v_new_inv_id UUID := NULL;
    v_new_inv_code TEXT := NULL;
    v_created_participants JSONB := '[]'::JSONB;
    v_member_rec RECORD;
    v_cust_rec RECORD;
    v_active_overlap RECORD;
    v_inv_type VARCHAR(20);
    v_result JSONB;
    v_force_fail_after INT;
    v_idx INT := 0;
    v_gate_val TEXT;
    v_opening_date DATE;
    v_max_prior_settlement DATE;
    v_post_cash NUMERIC(12,2);
    v_expected_cash NUMERIC(12,2);
BEGIN
    v_key := NULLIF(TRIM(p_idempotency_key), '');
    IF v_key IS NULL THEN
        RAISE EXCEPTION 'Idempotency key is required for group renewal.';
    END IF;
    IF p_payload IS NULL OR jsonb_typeof(p_payload) <> 'object' THEN
        RAISE EXCEPTION 'Renewal payload must be a JSON object.';
    END IF;

    -- 1. Global cash serialization lock FIRST (canonical lock order prevents deadlocks
    --    across concurrent separate-group renewals, gate toggles, disbursements, investments & expenses).
    PERFORM acquire_cash_ledger_lock();

    -- 2. Recheck enforceable rollout gate INSIDE the serialized transaction so any
    --    concurrent gate disable blocks queued renewals reliably (defaults to 'false').
    --    NOTE: Plain MVCC SELECT (NO FOR SHARE) avoids AB-BA 40P01 deadlock if a direct
    --    UPDATE settings locks the row before trg_serialize_cash_ledger acquires the cash lock.
    --    Because acquire_cash_ledger_lock() is already held here, any committed toggle is visible
    --    and any in-flight toggle cannot complete its trigger until we commit/rollback.
    SELECT value INTO v_gate_val
    FROM settings
    WHERE key = 'renewal_feature_enabled';
    IF LOWER(COALESCE(TRIM(v_gate_val), 'false')) <> 'true' THEN
        RAISE EXCEPTION 'RENEWAL_DISABLED: Group Loan Renewal is currently paused by rollout gate (settings.renewal_feature_enabled).';
    END IF;

    -- 3. Serialize same idempotency key & check replay vs conflicting payload
    PERFORM pg_advisory_xact_lock(hashtextextended('vel_renew_idemp:' || v_key, 0));
    v_fingerprint := encode(sha256(convert_to(p_group_id::TEXT || '|' || p_payload::TEXT, 'UTF8')), 'hex');

    SELECT * INTO v_existing
    FROM group_renewal_idempotency_keys
    WHERE idempotency_key = v_key;

    IF FOUND THEN
        IF v_existing.group_id <> p_group_id OR v_existing.request_fingerprint <> v_fingerprint THEN
            RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT: Idempotency key was already used with a different renewal payload.';
        END IF;
        RETURN v_existing.response_payload || jsonb_build_object('idempotent_replay', true);
    END IF;

    -- 3. Parse & validate request fields
    v_ist_today := (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE;
    v_scheme_id := (p_payload->>'scheme_id')::UUID;
    v_start_date := (p_payload->>'start_date')::DATE;
    v_disbursement_date := COALESCE((p_payload->>'disbursement_date')::DATE, v_start_date, v_ist_today);
    v_funding_source := COALESCE(NULLIF(TRIM(p_payload->>'funding_source'), ''), 'Recycled Collections');
    v_recycled_sub_type := COALESCE(NULLIF(TRIM(p_payload->>'recycled_sub_type'), ''), 'Fully Recycled');
    v_owner_inv_amount := COALESCE((p_payload->>'owner_investment_amount')::NUMERIC(12,2), 0.00);
    v_remarks := NULLIF(TRIM(p_payload->>'remarks'), '');
    v_participants := p_payload->'participants';

    IF v_scheme_id IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: scheme_id is required.';
    END IF;
    IF v_start_date IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: start_date is required.';
    END IF;
    IF v_disbursement_date > v_ist_today THEN
        RAISE EXCEPTION 'VALIDATION: Disbursement date cannot be in the future (IST today: %).', v_ist_today;
    END IF;
    IF v_funding_source NOT IN ('Initial Investment', 'Additional Investment', 'Recycled Collections') THEN
        RAISE EXCEPTION 'VALIDATION: Invalid funding_source: %.', v_funding_source;
    END IF;
    IF v_funding_source <> 'Recycled Collections' THEN
        v_recycled_sub_type := 'Fully Recycled';
    END IF;
    IF v_recycled_sub_type NOT IN ('Fully Recycled', 'Recycled + Owner Investment') THEN
        RAISE EXCEPTION 'VALIDATION: Invalid recycled_sub_type: %.', v_recycled_sub_type;
    END IF;
    IF v_owner_inv_amount < 0 THEN
        RAISE EXCEPTION 'VALIDATION: owner_investment_amount cannot be negative.';
    END IF;
    IF v_funding_source = 'Recycled Collections' AND v_recycled_sub_type = 'Fully Recycled' AND v_owner_inv_amount > 0 THEN
        RAISE EXCEPTION 'VALIDATION: Fully Recycled funding cannot include owner_investment_amount > 0.';
    END IF;
    IF v_participants IS NULL OR jsonb_typeof(v_participants) <> 'array' OR jsonb_array_length(v_participants) = 0 THEN
        RAISE EXCEPTION 'VALIDATION: At least one member must be selected for renewal.';
    END IF;
    v_part_count := jsonb_array_length(v_participants);

    -- 4. Lock scheme, group, rounds, members, cycles in canonical order
    SELECT * INTO v_scheme FROM schemes WHERE id = v_scheme_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: Selected scheme not found.';
    END IF;
    IF v_scheme.status <> 'Active' THEN
        RAISE EXCEPTION 'VALIDATION: Selected scheme "%" is inactive.', v_scheme.scheme_name;
    END IF;

    v_weekly_installment := COALESCE(NULLIF((p_payload->>'weekly_installment')::NUMERIC(12,2), 0), v_scheme.weekly_installment);
    IF v_weekly_installment <= 0 THEN
        RAISE EXCEPTION 'VALIDATION: Weekly installment must be greater than zero.';
    END IF;

    SELECT * INTO v_group FROM groups WHERE id = p_group_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: Group not found.';
    END IF;
    IF v_group.status <> 'Completed' THEN
        RAISE EXCEPTION 'VALIDATION: Only a fully settled Completed group can be renewed (current status: %).', v_group.status;
    END IF;

    -- Lock all rounds for this group
    PERFORM id FROM group_rounds WHERE group_id = p_group_id ORDER BY id FOR UPDATE;
    IF EXISTS (SELECT 1 FROM group_rounds WHERE group_id = p_group_id AND status = 'Active') THEN
        RAISE EXCEPTION 'VALIDATION: Group already has an Active round.';
    END IF;

    SELECT * INTO v_prev_round
    FROM group_rounds
    WHERE group_id = p_group_id
    ORDER BY round_number DESC
    LIMIT 1;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: Previous round record missing for group.';
    END IF;

    -- Lock all members & loan cycles of this group
    PERFORM id FROM members WHERE group_id = p_group_id ORDER BY id FOR UPDATE;
    PERFORM id FROM loan_cycles WHERE group_id = p_group_id ORDER BY id FOR UPDATE;

    -- 5. Verify ALL previous cycles of this group are 100% settled (contractual rule)
    SELECT COUNT(*)::INT INTO v_active_cycle_count
    FROM loan_cycles
    WHERE group_id = p_group_id AND status = 'Active';
    IF v_active_cycle_count > 0 THEN
        RAISE EXCEPTION 'VALIDATION: Group still has % Active loan cycle(s).', v_active_cycle_count;
    END IF;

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
        WHERE lc.group_id = p_group_id
        GROUP BY lc.id, lc.status, s.weekly_installment, s.total_weeks
    )
    SELECT
        COUNT(*) FILTER (WHERE status NOT IN ('Completed', 'Closed') OR weekly_installment IS NULL OR total_weeks IS NULL)::INT,
        COUNT(*) FILTER (WHERE weekly_installment IS NOT NULL AND total_weeks IS NOT NULL AND paid_total < (weekly_installment * total_weeks))::INT
    INTO v_bad_cycle_count, v_unsettled_count
    FROM grp_cycles;

    IF v_bad_cycle_count > 0 OR v_unsettled_count > 0 THEN
        RAISE EXCEPTION 'VALIDATION: Cannot renew — % unsettled cycle(s) and % invalid-status cycle(s) remain.', v_unsettled_count, v_bad_cycle_count;
    END IF;

    -- 5b. Pre-settlement disbursement date guard (must be on/after latest prior settlement)
    SELECT GREATEST(
        (SELECT MAX(end_date) FROM loan_cycles WHERE group_id = p_group_id),
        (SELECT MAX(payment_date) FROM collections WHERE group_id = p_group_id AND payment_status = 'Paid')
    ) INTO v_max_prior_settlement;

    IF v_max_prior_settlement IS NOT NULL AND v_disbursement_date < v_max_prior_settlement THEN
        RAISE EXCEPTION 'VALIDATION: Disbursement date (%) cannot be before the latest prior settlement date (%).',
            v_disbursement_date, v_max_prior_settlement;
    END IF;

    -- 6. Compute round financial totals
    v_loan_amount := v_scheme.loan_amount;
    v_note_cost := COALESCE(v_scheme.note_cost, 0.00);
    v_cash_given := v_loan_amount - v_note_cost;
    v_total_principal := v_loan_amount * v_part_count;
    v_total_note_cost := v_note_cost * v_part_count;
    v_total_net_cash := v_cash_given * v_part_count;
    v_total_repayment := (v_scheme.weekly_installment * v_scheme.total_weeks) * v_part_count;

    -- BLOCKER 1 FIX: NEVER fabricate or implicitly default Additional Investment!
    -- Require explicit genuinely received owner cash > 0 for both Additional Investment
    -- and Recycled + Owner Investment.
    IF v_funding_source = 'Additional Investment' AND v_owner_inv_amount <= 0 THEN
        RAISE EXCEPTION 'VALIDATION: Enter the explicitly confirmed genuinely new owner investment amount (> 0) for Additional Investment funding.';
    END IF;
    IF v_funding_source = 'Recycled Collections' AND v_recycled_sub_type = 'Recycled + Owner Investment' AND v_owner_inv_amount <= 0 THEN
        RAISE EXCEPTION 'VALIDATION: Enter genuinely received new owner investment amount (> 0) for Recycled + Owner Investment funding.';
    END IF;

    -- 7. STRICT CASH RULE + Pre-checkpoint disbursement date guard
    v_cash_check := assert_sufficient_cash_for_outflow(
        v_total_net_cash,
        v_owner_inv_amount,
        'group renewal ' || COALESCE(v_group.group_code, v_group.group_name)
    );
    IF (v_cash_check->>'is_opening_cash_active')::BOOLEAN THEN
        v_opening_date := (v_cash_check->>'opening_cash_date')::DATE;
        IF v_disbursement_date < v_opening_date THEN
            RAISE EXCEPTION 'VALIDATION: Disbursement date (%) cannot be before the active opening cash checkpoint (%).',
                v_disbursement_date, v_opening_date;
        END IF;
    END IF;

    -- 8. Validate every participant BEFORE writing (zero duplicates, zero overlapping active loans)
    FOR v_part IN SELECT value FROM jsonb_array_elements(v_participants) LOOP
        v_cust_id := NULLIF(TRIM(v_part->>'customer_id'), '')::UUID;
        v_mem_id := NULLIF(TRIM(v_part->>'member_id'), '')::UUID;

        IF v_mem_id IS NOT NULL THEN
            SELECT * INTO v_member_rec FROM members WHERE id = v_mem_id FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'VALIDATION: Referenced member_id % not found.', v_mem_id;
            END IF;
            IF v_member_rec.group_id <> p_group_id THEN
                -- Cross-group reference passed as member_id: resolve its customer_id and create a NEW membership row later!
                v_cust_id := COALESCE(v_cust_id, v_member_rec.customer_id);
                v_mem_id := NULL;
            ELSE
                IF v_cust_id IS NOT NULL AND v_member_rec.customer_id IS NOT NULL AND v_cust_id <> v_member_rec.customer_id THEN
                    RAISE EXCEPTION 'VALIDATION: member_id % does not match customer_id %.', v_mem_id, v_cust_id;
                END IF;
                v_cust_id := v_member_rec.customer_id;
            END IF;
        END IF;

        IF v_cust_id IS NOT NULL THEN
            IF v_cust_id = ANY(v_seen_customers) THEN
                RAISE EXCEPTION 'VALIDATION: Duplicate customer selection detected (%).', v_cust_id;
            END IF;
            v_seen_customers := array_append(v_seen_customers, v_cust_id);

            SELECT * INTO v_cust_rec FROM customers WHERE id = v_cust_id FOR UPDATE;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'VALIDATION: Customer % not found.', v_cust_id;
            END IF;

            -- Block unauthorized overlapping Active loan across ALL groups
            SELECT lc.id, lc.cycle_code, g.group_name INTO v_active_overlap
            FROM loan_cycles lc
            JOIN groups g ON g.id = lc.group_id
            WHERE lc.customer_id = v_cust_id AND lc.status = 'Active'
            LIMIT 1;
            IF FOUND THEN
                RAISE EXCEPTION 'VALIDATION: Customer "%" already has an active loan (%) in group "%".',
                    v_cust_rec.full_name, COALESCE(v_active_overlap.cycle_code, v_active_overlap.id::TEXT), v_active_overlap.group_name;
            END IF;
        ELSE
            -- Brand-new customer validation
            IF NULLIF(TRIM(v_part->>'member_name'), '') IS NULL
               OR NULLIF(TRIM(v_part->>'address'), '') IS NULL
               OR COALESCE(TRIM(v_part->>'phone_number'), '') !~ '^\d{10}$'
            THEN
                RAISE EXCEPTION 'VALIDATION: New member requires name, address, and 10-digit phone number.';
            END IF;
        END IF;

        IF v_mem_id IS NOT NULL THEN
            IF v_mem_id = ANY(v_seen_members) THEN
                RAISE EXCEPTION 'VALIDATION: Duplicate member selection detected (%).', v_mem_id;
            END IF;
            v_seen_members := array_append(v_seen_members, v_mem_id);
        END IF;
    END LOOP;

    -- 9. Mark session flag for our own checked triggers (scoped to this transaction)
    PERFORM set_config('vel.in_checked_renewal', 'true', true);

    -- 10. Create new group_round (status = Active so collections/sheet/completion work normally)
    v_new_round_number := v_prev_round.round_number + 1;
    INSERT INTO group_rounds (
        group_id, round_number, scheme_id, weekly_installment,
        start_date, disbursement_date,
        funding_source, recycled_sub_type, owner_investment_amount,
        status, renewed_from_round_id, remarks, idempotency_key, created_by
    ) VALUES (
        p_group_id, v_new_round_number, v_scheme_id, v_weekly_installment,
        v_start_date, v_disbursement_date,
        v_funding_source, v_recycled_sub_type, v_owner_inv_amount,
        'Active', v_prev_round.id, v_remarks, v_key, p_actor
    )
    RETURNING id INTO v_new_round_id;

    -- 11. Create genuinely new owner investment ONLY for this round (never touches Round 1..N-1!)
    IF v_owner_inv_amount > 0 THEN
        IF v_disbursement_date <= DATE '2026-08-15' THEN
            v_inv_type := 'Initial';
        ELSE
            v_inv_type := 'Additional';
        END IF;
        INSERT INTO investments (
            investment_type, amount, investment_date, description,
            group_id, round_id, idempotency_key
        ) VALUES (
            v_inv_type,
            v_owner_inv_amount,
            v_disbursement_date,
            'Owner cash added for group ' || v_group.group_name || ' Round ' || v_new_round_number || ' (' ||
                CASE WHEN v_funding_source = 'Additional Investment' THEN 'Additional Investment' ELSE v_recycled_sub_type END || ')',
            p_group_id,
            v_new_round_id,
            'renew-inv:' || v_key
        )
        RETURNING id, investment_code INTO v_new_inv_id, v_new_inv_code;
    END IF;

    -- 12. Update group pointer & status -> Active (preserving legacy Round 1 columns untouched!)
    UPDATE groups
    SET status = 'Active',
        current_round_id = v_new_round_id,
        current_round_number = v_new_round_number,
        updated_at = NOW()
    WHERE id = p_group_id;

    -- Optional test hook (strictly for isolated PostgreSQL mid-tx rollback testing; NULL in normal use)
    v_force_fail_after := NULLIF(current_setting('vel.test_fail_renewal_after_n', true), '')::INT;

    -- 13. Process each selected participant (exact 1 loan_cycle + 1 loan_transaction per person)
    FOR v_part IN SELECT value FROM jsonb_array_elements(v_participants) LOOP
        v_idx := v_idx + 1;
        IF v_force_fail_after IS NOT NULL AND v_idx > v_force_fail_after THEN
            RAISE EXCEPTION 'TEST_FORCED_FAILURE: Simulated mid-transaction failure after % participant(s).', v_force_fail_after;
        END IF;

        v_cust_id := NULLIF(TRIM(v_part->>'customer_id'), '')::UUID;
        v_mem_id := NULLIF(TRIM(v_part->>'member_id'), '')::UUID;
        v_prev_mem_status := NULL;

        -- Case A: Returning same-group member (including previously Closed early-closure members!)
        IF v_mem_id IS NOT NULL THEN
            SELECT * INTO v_member_rec FROM members WHERE id = v_mem_id;
            IF v_member_rec.group_id = p_group_id THEN
                v_prev_mem_status := v_member_rec.status;
                v_cust_id := v_member_rec.customer_id;
                v_role := 'Returning';
                -- Reactivate same member identity while leaving Round 1 group_round_members status untouched
                UPDATE members
                SET status = 'Active',
                    updated_at = NOW()
                WHERE id = v_mem_id;
            ELSE
                -- Cross-group returning customer: NEVER move old member row
                v_cust_id := COALESCE(v_cust_id, v_member_rec.customer_id);
                v_mem_id := NULL;
            END IF;
        END IF;

        -- Case B: Cross-group returning customer (or lookup existing same-group member row by customer_id)
        IF v_mem_id IS NULL AND v_cust_id IS NOT NULL THEN
            SELECT * INTO v_member_rec
            FROM members
            WHERE customer_id = v_cust_id AND group_id = p_group_id
            LIMIT 1;

            IF FOUND THEN
                v_mem_id := v_member_rec.id;
                v_prev_mem_status := v_member_rec.status;
                v_role := 'Returning';
                UPDATE members SET status = 'Active', updated_at = NOW() WHERE id = v_mem_id;
            ELSE
                SELECT * INTO v_cust_rec FROM customers WHERE id = v_cust_id;
                v_role := 'CrossGroupReturning';
                INSERT INTO members (
                    group_id, customer_id, member_name, phone_number, address,
                    photo_url, nominee, id_proof, joined_week, joined_date, status, remarks
                ) VALUES (
                    p_group_id, v_cust_id, v_cust_rec.full_name, v_cust_rec.phone_number, v_cust_rec.address,
                    v_cust_rec.photo_url, v_cust_rec.nominee, v_cust_rec.id_proof, 1, v_start_date, 'Active',
                    NULLIF(TRIM(v_part->>'remarks'), '')
                )
                RETURNING id INTO v_mem_id;
            END IF;
        END IF;

        -- Case C: Brand-new customer (never auto-merged by phone/name)
        IF v_mem_id IS NULL AND v_cust_id IS NULL THEN
            v_role := 'New';
            INSERT INTO customers (
                full_name, phone_number, address, photo_url, nominee, id_proof, remarks
            ) VALUES (
                TRIM(v_part->>'member_name'),
                TRIM(v_part->>'phone_number'),
                TRIM(v_part->>'address'),
                NULLIF(TRIM(v_part->>'photo_url'), ''),
                NULLIF(TRIM(v_part->>'nominee'), ''),
                NULLIF(TRIM(v_part->>'id_proof'), ''),
                NULLIF(TRIM(v_part->>'remarks'), '')
            )
            RETURNING id INTO v_cust_id;

            INSERT INTO members (
                group_id, customer_id, member_name, phone_number, address,
                photo_url, nominee, id_proof, joined_week, joined_date, status, remarks
            ) VALUES (
                p_group_id, v_cust_id,
                TRIM(v_part->>'member_name'),
                TRIM(v_part->>'phone_number'),
                TRIM(v_part->>'address'),
                NULLIF(TRIM(v_part->>'photo_url'), ''),
                NULLIF(TRIM(v_part->>'nominee'), ''),
                NULLIF(TRIM(v_part->>'id_proof'), ''),
                1, v_start_date, 'Active',
                NULLIF(TRIM(v_part->>'remarks'), '')
            )
            RETURNING id INTO v_mem_id;
        END IF;

        -- Compute member-specific cycle_number (independent of group round_number!)
        SELECT COALESCE(MAX(cycle_number), 0) + 1 INTO v_next_cycle_num
        FROM loan_cycles
        WHERE member_id = v_mem_id AND group_id = p_group_id;

        INSERT INTO loan_cycles (
            member_id, group_id, scheme_id, round_id, customer_id,
            cycle_number, weekly_installment, joined_week, joined_date,
            start_date, status
        ) VALUES (
            v_mem_id, p_group_id, v_scheme_id, v_new_round_id, v_cust_id,
            v_next_cycle_num, v_weekly_installment, 1, v_start_date,
            v_start_date, 'Active'
        )
        RETURNING id INTO v_new_cycle_id;

        -- Upsert exact round membership snapshot with previous status preserved
        INSERT INTO group_round_members (
            group_id, round_id, member_id, customer_id, loan_cycle_id,
            member_status_in_round, previous_member_status, membership_role,
            joined_week, joined_date
        ) VALUES (
            p_group_id, v_new_round_id, v_mem_id, v_cust_id, v_new_cycle_id,
            'Active', v_prev_mem_status, v_role, 1, v_start_date
        )
        ON CONFLICT (round_id, member_id) DO UPDATE
        SET loan_cycle_id = EXCLUDED.loan_cycle_id,
            member_status_in_round = 'Active',
            previous_member_status = COALESCE(group_round_members.previous_member_status, EXCLUDED.previous_member_status),
            membership_role = EXCLUDED.membership_role,
            joined_week = 1,
            joined_date = v_start_date,
            updated_at = NOW();

        INSERT INTO loan_transactions (
            loan_cycle_id, member_id, loan_amount, note_cost, cash_given,
            disbursement_date, remarks
        ) VALUES (
            v_new_cycle_id, v_mem_id, v_loan_amount, v_note_cost, v_cash_given,
            v_disbursement_date,
            'Round ' || v_new_round_number || ' renewal disbursement for group ' || v_group.group_name
        )
        RETURNING id INTO v_new_tx_id;

        v_created_participants := v_created_participants || jsonb_build_object(
            'member_id', v_mem_id,
            'customer_id', v_cust_id,
            'loan_cycle_id', v_new_cycle_id,
            'loan_transaction_id', v_new_tx_id,
            'cycle_number', v_next_cycle_num,
            'role', v_role,
            'previous_member_status', v_prev_mem_status
        );
    END LOOP;

    -- 14. Post-write authoritative cash equality assertion (preview == actual cash!)
    v_expected_cash := (v_cash_check->>'projected_remaining_cash')::NUMERIC(12,2);
    v_post_cash := (get_authoritative_available_cash(NULL)->>'available_cash')::NUMERIC(12,2);
    IF v_post_cash <> v_expected_cash THEN
        RAISE EXCEPTION 'CASH_RECONCILIATION_ERROR: Post-renewal authoritative cash (%) does not match projected remaining cash (%). Rolling back.',
            v_post_cash, v_expected_cash;
    END IF;

    v_result := jsonb_build_object(
        'group_id', p_group_id,
        'group_code', v_group.group_code,
        'group_name', v_group.group_name,
        'group_status', 'Active',
        'round_id', v_new_round_id,
        'round_number', v_new_round_number,
        'scheme_id', v_scheme_id,
        'scheme_name', v_scheme.scheme_name,
        'weekly_installment', v_weekly_installment,
        'start_date', v_start_date,
        'disbursement_date', v_disbursement_date,
        'funding_source', v_funding_source,
        'recycled_sub_type', v_recycled_sub_type,
        'owner_investment_amount', v_owner_inv_amount,
        'investment_id', v_new_inv_id,
        'investment_code', v_new_inv_code,
        'participant_count', v_part_count,
        'total_principal', v_total_principal,
        'total_note_cost', v_total_note_cost,
        'total_net_cash_disbursed', v_total_net_cash,
        'total_contractual_repayment', v_total_repayment,
        'available_cash_before', (v_cash_check->>'available_cash')::NUMERIC(12,2),
        'available_cash_after', (v_cash_check->>'projected_remaining_cash')::NUMERIC(12,2),
        'participants', v_created_participants,
        'idempotent_replay', false
    );

    INSERT INTO group_renewal_idempotency_keys (idempotency_key, group_id, request_fingerprint, response_payload)
    VALUES (v_key, p_group_id, v_fingerprint, v_result);

    RETURN v_result;
END;
$$;

-- ============================================================================
-- SECTION H: UPDATE close_loan_early_atomic FOR ROUND AWARENESS (NO WEAKENING)
-- ============================================================================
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
    v_round RECORD;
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

    -- Acquire global cash advisory lock FIRST (canonical total lock order; eliminates
    -- any lock-order inversion with collections/renewals triggers!)
    PERFORM acquire_cash_ledger_lock();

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

    PERFORM id FROM group_rounds WHERE group_id = v_group_id ORDER BY id FOR UPDATE;
    PERFORM id FROM members WHERE group_id = v_group_id ORDER BY id FOR UPDATE;

    SELECT * INTO v_member FROM members WHERE id = p_member_id;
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

    -- Resolve immutable round snapshot & scheme for THIS cycle (never mutable current group!)
    IF v_cycle.round_id IS NOT NULL THEN
        SELECT * INTO v_round FROM group_rounds WHERE id = v_cycle.round_id;
    ELSIF v_group.current_round_id IS NOT NULL THEN
        SELECT * INTO v_round FROM group_rounds WHERE id = v_group.current_round_id;
    END IF;

    IF v_scheme.id IS NULL OR v_scheme.id <> COALESCE(v_cycle.scheme_id, v_round.scheme_id, v_group.scheme_id) THEN
        SELECT * INTO v_scheme FROM schemes WHERE id = COALESCE(v_cycle.scheme_id, v_round.scheme_id, v_group.scheme_id);
    END IF;

    IF v_scheme.id IS NULL THEN
        RAISE EXCEPTION 'Loan scheme configuration not found.';
    END IF;

    v_total_weeks := v_scheme.total_weeks;
    v_scheme_installment := v_scheme.weekly_installment;
    v_schedule_installment := COALESCE(v_cycle.weekly_installment, v_round.weekly_installment, v_group.weekly_installment, v_scheme.weekly_installment);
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

    SELECT COALESCE(SUM(amount_paid), 0.00), COUNT(*)::INT, COALESCE(MAX(week_number), 0)::INT
    INTO v_total_paid_so_far, v_weeks_paid, v_max_week
    FROM collections
    WHERE loan_cycle_id = v_cycle.id AND payment_status = 'Paid';

    v_early_closure_amount := GREATEST(0.00, v_contractual_repayment - v_total_paid_so_far);
    IF v_early_closure_amount <= 0.00 THEN
        RAISE EXCEPTION 'Loan is already 100%% repaid.';
    END IF;

    v_remaining_weeks := CASE WHEN v_schedule_installment > 0 THEN CEIL(v_early_closure_amount / v_schedule_installment)::INT ELSE 1 END;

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

    -- Also update this round's membership status snapshot
    IF v_cycle.round_id IS NOT NULL THEN
        UPDATE group_round_members
        SET member_status_in_round = 'Completed', updated_at = NOW()
        WHERE round_id = v_cycle.round_id AND member_id = v_member.id;
    END IF;

    -- R5 Automatic Round & Group Completion (strictly Active -> Completed)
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
          AND NOT EXISTS (SELECT 1 FROM loan_cycles lc WHERE lc.member_id = m.id);

        WITH grp_cycles AS (
            SELECT
                lc.id, lc.status, s.weekly_installment, s.total_weeks,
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
                   OR weekly_installment IS NULL OR total_weeks IS NULL
                   OR weekly_installment <= 0 OR total_weeks <= 0
            )::INT,
            COUNT(*) FILTER (
                WHERE weekly_installment IS NOT NULL AND total_weeks IS NOT NULL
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
            UPDATE groups SET status = 'Completed', updated_at = NOW() WHERE id = v_group.id AND status = 'Active';
            IF v_group.current_round_id IS NOT NULL THEN
                UPDATE group_rounds
                SET status = 'Completed', end_date = p_settlement_date, updated_at = NOW()
                WHERE id = v_group.current_round_id AND status = 'Active';
            END IF;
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
        'round_id', v_cycle.round_id,
        'round_number', v_round.round_number,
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

-- ============================================================================
-- SECTION H.2: ATOMIC, RETRY-SAFE LATE-JOIN RPC FOR ACTIVE RENEWED GROUPS
-- ============================================================================
CREATE OR REPLACE FUNCTION add_member_to_renewed_round_atomic(
    p_group_id UUID,
    p_payload JSONB,
    p_idempotency_key TEXT DEFAULT NULL,
    p_actor TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_key TEXT;
    v_fingerprint TEXT;
    v_existing RECORD;
    v_group RECORD;
    v_round RECORD;
    v_scheme RECORD;
    v_member_name TEXT;
    v_phone TEXT;
    v_address TEXT;
    v_photo_url TEXT;
    v_nominee TEXT;
    v_id_proof TEXT;
    v_remarks TEXT;
    v_joined_date DATE;
    v_joined_week INT;
    v_eff_inst NUMERIC(12,2);
    v_loan_amount NUMERIC(12,2);
    v_note_cost NUMERIC(12,2);
    v_cash_given NUMERIC(12,2);
    v_cust_id UUID;
    v_mem_rec RECORD;
    v_cyc_rec RECORD;
    v_tx_rec RECORD;
    v_grm_rec RECORD;
    v_fail_stage TEXT;
    v_result JSONB;
    v_ist_today DATE;
    v_opening_date DATE;
    v_opening_bal_text TEXT;
    v_opening_date_text TEXT;
    v_start_sunday DATE;
    v_joined_sunday DATE;
BEGIN
    IF p_payload IS NULL OR jsonb_typeof(p_payload) <> 'object' THEN
        RAISE EXCEPTION 'VALIDATION: Member payload must be a JSON object.';
    END IF;

    -- 0. Mandatory Idempotency-Key BEFORE any write (prevents duplicate member + disbursement on retry)
    v_key := NULLIF(TRIM(p_idempotency_key), '');
    IF v_key IS NULL OR LENGTH(v_key) < 8 THEN
        RAISE EXCEPTION 'VALIDATION: Idempotency key (minimum 8 characters) is required for renewed-round member onboarding.';
    END IF;

    -- 1. Global cash serialization lock FIRST (canonical lock order)
    PERFORM acquire_cash_ledger_lock();

    -- 2. Idempotency check (retry-safe, rejects conflicting payloads; never deduplicates by name/phone)
    PERFORM pg_advisory_xact_lock(hashtextextended('vel_late_join_idemp:' || v_key, 0));
    v_fingerprint := encode(sha256(convert_to(p_group_id::TEXT || '|' || p_payload::TEXT, 'UTF8')), 'hex');

    SELECT * INTO v_existing
    FROM member_onboarding_idempotency_keys
    WHERE idempotency_key = v_key;

    IF FOUND THEN
        IF v_existing.group_id <> p_group_id OR v_existing.request_fingerprint <> v_fingerprint THEN
            RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT: Idempotency key was already used with a different member payload.';
        END IF;
        RETURN v_existing.response_payload || jsonb_build_object('idempotent_replay', true);
    END IF;

    -- 3. Parse & validate member fields (date checked authoritatively after loading round & checkpoint)
    v_ist_today := (NOW() AT TIME ZONE 'Asia/Kolkata')::DATE;
    v_member_name := NULLIF(TRIM(p_payload->>'member_name'), '');
    v_phone := NULLIF(TRIM(p_payload->>'phone_number'), '');
    v_address := NULLIF(TRIM(p_payload->>'address'), '');
    v_photo_url := NULLIF(TRIM(p_payload->>'photo_url'), '');
    v_nominee := NULLIF(TRIM(p_payload->>'nominee'), '');
    v_id_proof := NULLIF(TRIM(p_payload->>'id_proof'), '');
    v_remarks := NULLIF(TRIM(p_payload->>'remarks'), '');
    v_joined_date := COALESCE((p_payload->>'joined_date')::DATE, v_ist_today);

    IF v_member_name IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: member_name is required.';
    END IF;
    IF v_phone IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: phone_number is required.';
    END IF;
    IF v_address IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: address is required.';
    END IF;
    IF v_joined_date > v_ist_today THEN
        RAISE EXCEPTION 'VALIDATION: Joined/disbursement date (%) cannot be in the future (IST today: %).', v_joined_date, v_ist_today;
    END IF;

    -- 4. Lock group & resolve active round + scheme (fail closed if missing!)
    SELECT * INTO v_group FROM groups WHERE id = p_group_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: Group not found.';
    END IF;
    IF v_group.status <> 'Active' THEN
        RAISE EXCEPTION 'VALIDATION: Late-join onboarding requires an Active group (current status: %).', v_group.status;
    END IF;
    IF v_group.current_round_id IS NULL THEN
        RAISE EXCEPTION 'VALIDATION: Renewed group is missing current_round_id.';
    END IF;

    SELECT * INTO v_round FROM group_rounds WHERE id = v_group.current_round_id FOR UPDATE;
    IF NOT FOUND OR v_round.group_id <> p_group_id THEN
        RAISE EXCEPTION 'VALIDATION: Active round metadata missing for renewed group.';
    END IF;
    IF v_round.status <> 'Active' THEN
        RAISE EXCEPTION 'VALIDATION: Current round is not Active (status: %).', v_round.status;
    END IF;

    -- Enforce joined/disbursement date >= active round start date
    IF v_round.start_date IS NOT NULL AND v_joined_date < v_round.start_date THEN
        RAISE EXCEPTION 'VALIDATION: Joined/disbursement date (%) cannot be before active round start date (%).',
            v_joined_date, v_round.start_date;
    END IF;

    -- Enforce joined/disbursement date >= active opening cash checkpoint date
    SELECT value INTO v_opening_bal_text FROM settings WHERE key = 'opening_cash_balance';
    SELECT value INTO v_opening_date_text FROM settings WHERE key = 'opening_cash_date';
    IF NULLIF(TRIM(v_opening_bal_text), '') IS NOT NULL AND NULLIF(TRIM(v_opening_date_text), '') IS NOT NULL THEN
        v_opening_date := LEFT(TRIM(v_opening_date_text), 10)::DATE;
        IF v_joined_date < v_opening_date THEN
            RAISE EXCEPTION 'VALIDATION: Joined/disbursement date (%) cannot be before the active opening cash checkpoint (%).',
                v_joined_date, v_opening_date;
        END IF;
    END IF;

    SELECT * INTO v_scheme FROM schemes WHERE id = v_round.scheme_id FOR SHARE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: Active round scheme not found.';
    END IF;

    -- Authoritatively derive joined_week using Sunday-to-Saturday business-week timeline
    -- (matches backend/app/core/business_week.py; NEVER trusts client-supplied joined_week!)
    IF v_round.start_date IS NULL OR v_joined_date <= v_round.start_date THEN
        v_joined_week := 1;
    ELSE
        v_start_sunday := v_round.start_date - EXTRACT(DOW FROM v_round.start_date)::INT;
        v_joined_sunday := v_joined_date - EXTRACT(DOW FROM v_joined_date)::INT;
        v_joined_week := ((v_joined_sunday - v_start_sunday) / 7) + 1;
        v_joined_week := GREATEST(1, LEAST(COALESCE(v_scheme.total_weeks, 18), v_joined_week));
    END IF;

    v_eff_inst := COALESCE(NULLIF(v_round.weekly_installment, 0), v_scheme.weekly_installment);
    v_loan_amount := v_scheme.loan_amount;
    v_note_cost := COALESCE(v_scheme.note_cost, 0.00);
    v_cash_given := v_loan_amount - v_note_cost;

    v_fail_stage := NULLIF(current_setting('vel.test_fail_late_join', true), '');

    -- 5. Create 1:1 customer identity (never auto-merge by name or phone)
    INSERT INTO customers (full_name, phone_number, address, photo_url, nominee, id_proof, remarks)
    VALUES (v_member_name, v_phone, v_address, v_photo_url, v_nominee, v_id_proof, v_remarks)
    RETURNING id INTO v_cust_id;

    -- 6. Insert member (trg_members_after_insert_grm inserts group_round_members with role 'New')
    INSERT INTO members (
        group_id, customer_id, member_name, phone_number, address,
        photo_url, nominee, id_proof, joined_week, joined_date, status, remarks
    ) VALUES (
        p_group_id, v_cust_id, v_member_name, v_phone, v_address,
        v_photo_url, v_nominee, v_id_proof, v_joined_week, v_joined_date, 'Active', v_remarks
    )
    RETURNING * INTO v_mem_rec;

    IF v_fail_stage = 'after_member' THEN
        RAISE EXCEPTION 'TEST_FORCED_FAILURE: Simulated failure after member insert.';
    END IF;

    -- 7. Insert loan cycle linked to active round & scheme (trg_loan_cycles_after_write_grm links loan_cycle_id)
    INSERT INTO loan_cycles (
        member_id, group_id, scheme_id, round_id, customer_id,
        cycle_number, weekly_installment, joined_week, joined_date,
        start_date, status
    ) VALUES (
        v_mem_rec.id, p_group_id, v_scheme.id, v_round.id, v_cust_id,
        1, v_eff_inst, v_joined_week, v_joined_date,
        v_joined_date, 'Active'
    )
    RETURNING * INTO v_cyc_rec;

    IF v_fail_stage = 'after_cycle' THEN
        RAISE EXCEPTION 'TEST_FORCED_FAILURE: Simulated failure after loan_cycle insert.';
    END IF;

    -- 8. Insert immutable disbursement record (Cash Out)
    INSERT INTO loan_transactions (
        loan_cycle_id, member_id, loan_amount, note_cost, cash_given,
        disbursement_date, remarks
    ) VALUES (
        v_cyc_rec.id, v_mem_rec.id, v_loan_amount, v_note_cost, v_cash_given,
        v_joined_date, 'Initial loan disbursement for ' || v_member_name
    )
    RETURNING * INTO v_tx_rec;

    -- 9. Explicitly enforce exact round membership state (no duplicate INSERT!)
    UPDATE group_round_members
    SET loan_cycle_id = v_cyc_rec.id,
        membership_role = 'New',
        member_status_in_round = 'Active',
        joined_week = v_joined_week,
        joined_date = v_joined_date,
        updated_at = NOW()
    WHERE round_id = v_round.id
      AND member_id = v_mem_rec.id
    RETURNING * INTO v_grm_rec;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'VALIDATION: group_round_members record was not created for late-joining member.';
    END IF;

    IF v_fail_stage = 'after_tx' THEN
        RAISE EXCEPTION 'TEST_FORCED_FAILURE: Simulated failure after disbursement insert.';
    END IF;

    v_result := jsonb_build_object(
        'member', to_jsonb(v_mem_rec),
        'cycle', to_jsonb(v_cyc_rec),
        'loan_transaction', to_jsonb(v_tx_rec),
        'group_round_member', to_jsonb(v_grm_rec),
        'round_number', v_round.round_number,
        'idempotent_replay', false
    );

    INSERT INTO member_onboarding_idempotency_keys (
        idempotency_key, group_id, request_fingerprint, response_payload
    ) VALUES (
        v_key, p_group_id, v_fingerprint, v_result
    );

    RETURN v_result;
END;
$$;

-- ============================================================================
-- SECTION H.3: DEADLOCK-FREE OPERATOR ROLLOUT GATE PROCEDURE
-- ============================================================================
-- Always acquires `vel_group_finance_cash_ledger` BEFORE touching `settings`
-- so concurrent operator toggles and renewals NEVER hit AB-BA 40P01 deadlock.
CREATE OR REPLACE FUNCTION set_renewal_feature_enabled(
    p_enabled BOOLEAN,
    p_actor TEXT DEFAULT NULL
)
RETURNS JSONB
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public, pg_temp
AS $$
DECLARE
    v_val TEXT := CASE WHEN COALESCE(p_enabled, FALSE) THEN 'true' ELSE 'false' END;
BEGIN
    PERFORM acquire_cash_ledger_lock();

    INSERT INTO settings (key, value, description, created_at, updated_at)
    VALUES (
        'renewal_feature_enabled',
        v_val,
        'Rollout gate for Group Loan Renewal (set true only after backend + frontend deploy).',
        NOW(),
        NOW()
    )
    ON CONFLICT (key) DO UPDATE
    SET value = EXCLUDED.value,
        updated_at = NOW();

    RETURN jsonb_build_object(
        'renewal_feature_enabled', (v_val = 'true'),
        'value', v_val,
        'actor', p_actor,
        'updated_at', NOW()
    );
END;
$$;

-- ============================================================================
-- SECTION I: READABLE ADMIN VIEWS (ADDITIVE ROUND & CUSTOMER CONTEXT)
-- ============================================================================

DROP VIEW IF EXISTS v_group_rounds_readable;
CREATE VIEW v_group_rounds_readable AS
SELECT
    gr.id,
    gr.round_code,
    gr.group_id,
    g.group_code,
    g.group_name,
    g.location,
    gr.round_number,
    gr.status,
    gr.scheme_id,
    s.scheme_code,
    s.scheme_name,
    s.loan_amount,
    s.weekly_installment AS scheme_weekly_installment,
    gr.weekly_installment,
    s.total_weeks,
    s.note_cost,
    gr.start_date,
    gr.end_date,
    gr.disbursement_date,
    gr.funding_source,
    gr.recycled_sub_type,
    gr.owner_investment_amount,
    gr.renewed_from_round_id,
    gr.remarks,
    gr.created_at,
    gr.updated_at
FROM group_rounds gr
JOIN groups g ON g.id = gr.group_id
LEFT JOIN schemes s ON s.id = gr.scheme_id;

DROP VIEW IF EXISTS v_groups_readable;
CREATE VIEW v_groups_readable AS
SELECT
    g.id,
    g.group_code,
    g.group_name,
    g.location,
    COALESCE(gr.start_date, g.start_date) AS start_date,
    g.status,
    g.current_round_id,
    g.current_round_number,
    COALESCE(gr.funding_source, g.funding_source) AS funding_source,
    COALESCE(gr.recycled_sub_type, g.recycled_sub_type) AS recycled_sub_type,
    COALESCE(gr.owner_investment_amount, g.owner_investment_amount) AS owner_investment_amount,
    g.remarks,
    g.created_at,
    g.updated_at,
    COALESCE(gr.scheme_id, g.scheme_id) AS scheme_id,
    s.scheme_code,
    s.scheme_name,
    s.loan_amount,
    COALESCE(gr.weekly_installment, g.weekly_installment, s.weekly_installment) AS weekly_installment,
    s.total_weeks,
    s.note_cost
FROM groups g
LEFT JOIN group_rounds gr ON gr.id = g.current_round_id
LEFT JOIN schemes s ON s.id = COALESCE(gr.scheme_id, g.scheme_id);

DROP VIEW IF EXISTS v_investments_readable;
CREATE VIEW v_investments_readable AS
SELECT
    i.id,
    i.investment_code,
    i.investment_type,
    i.amount,
    i.investment_date,
    i.description,
    i.group_id,
    i.round_id,
    gr.round_number,
    i.created_at,
    i.updated_at
FROM investments i
LEFT JOIN group_rounds gr ON gr.id = i.round_id;

DROP VIEW IF EXISTS v_loan_cycles_readable;
CREATE VIEW v_loan_cycles_readable AS
SELECT
    lc.id,
    lc.cycle_code,
    lc.cycle_number,
    lc.status,
    lc.start_date,
    lc.end_date,
    lc.joined_week,
    lc.joined_date,
    lc.round_id,
    gr.round_code,
    gr.round_number,
    lc.customer_id,
    c.customer_code,
    lc.member_id,
    m.member_code,
    m.member_name,
    lc.group_id,
    g.group_code,
    g.group_name,
    g.location,
    lc.scheme_id,
    s.scheme_code,
    s.scheme_name,
    s.loan_amount,
    s.weekly_installment AS scheme_weekly_installment,
    COALESCE(lc.weekly_installment, gr.weekly_installment, s.weekly_installment) AS weekly_installment,
    s.total_weeks,
    lc.created_at,
    lc.updated_at
FROM loan_cycles lc
LEFT JOIN group_rounds gr ON gr.id = lc.round_id
LEFT JOIN customers c ON c.id = lc.customer_id
LEFT JOIN members m ON m.id = lc.member_id
LEFT JOIN groups g ON g.id = lc.group_id
LEFT JOIN schemes s ON s.id = lc.scheme_id;

DROP VIEW IF EXISTS v_collections_readable;
CREATE VIEW v_collections_readable AS
SELECT
    c.id,
    c.receipt_code,
    c.week_number,
    c.amount_paid,
    c.payment_status,
    c.payment_date,
    c.remarks,
    c.created_at,
    c.member_id,
    m.member_code,
    m.member_name,
    m.phone_number,
    c.group_id,
    g.group_code,
    g.group_name,
    g.location,
    c.loan_cycle_id,
    lc.cycle_code,
    lc.cycle_number,
    lc.round_id,
    gr.round_number,
    c.collector_id,
    col.collector_code,
    col.collector_name
FROM collections c
LEFT JOIN members m ON c.member_id = m.id
LEFT JOIN groups g ON c.group_id = g.id
LEFT JOIN loan_cycles lc ON c.loan_cycle_id = lc.id
LEFT JOIN group_rounds gr ON gr.id = lc.round_id
LEFT JOIN collectors col ON c.collector_id = col.id;

DROP VIEW IF EXISTS v_loan_transactions_readable;
CREATE VIEW v_loan_transactions_readable AS
SELECT
    lt.id,
    lt.transaction_code,
    lt.loan_amount,
    lt.note_cost,
    lt.cash_given,
    lt.disbursement_date,
    lt.remarks,
    lt.created_at,
    lt.member_id,
    m.member_code,
    m.member_name,
    lt.loan_cycle_id,
    lc.cycle_code,
    lc.cycle_number,
    lc.round_id,
    gr.round_number,
    lc.group_id,
    g.group_code,
    g.group_name
FROM loan_transactions lt
LEFT JOIN members m ON lt.member_id = m.id
LEFT JOIN loan_cycles lc ON lt.loan_cycle_id = lc.id
LEFT JOIN group_rounds gr ON gr.id = lc.round_id
LEFT JOIN groups g ON lc.group_id = g.id;

-- ============================================================================
-- SECTION J: ROW LEVEL SECURITY & STRICT SERVICE_ROLE GRANTS
-- ============================================================================

ALTER TABLE customers ENABLE ROW LEVEL SECURITY;
ALTER TABLE group_rounds ENABLE ROW LEVEL SECURITY;
ALTER TABLE group_round_members ENABLE ROW LEVEL SECURITY;
ALTER TABLE group_renewal_idempotency_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE member_onboarding_idempotency_keys ENABLE ROW LEVEL SECURITY;

REVOKE ALL ON TABLE customers FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE group_rounds FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE group_round_members FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE group_renewal_idempotency_keys FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE member_onboarding_idempotency_keys FROM PUBLIC, anon, authenticated;

GRANT ALL ON TABLE customers TO service_role;
GRANT ALL ON TABLE group_rounds TO service_role;
GRANT ALL ON TABLE group_round_members TO service_role;
GRANT ALL ON TABLE group_renewal_idempotency_keys TO service_role;
GRANT ALL ON TABLE member_onboarding_idempotency_keys TO service_role;

REVOKE ALL ON FUNCTION renew_group_atomic(UUID, JSONB, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION renew_group_atomic(UUID, JSONB, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION add_member_to_renewed_round_atomic(UUID, JSONB, TEXT, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION add_member_to_renewed_round_atomic(UUID, JSONB, TEXT, TEXT) TO service_role;

REVOKE ALL ON FUNCTION set_renewal_feature_enabled(BOOLEAN, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION set_renewal_feature_enabled(BOOLEAN, TEXT) TO service_role;

REVOKE ALL ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) FROM PUBLIC, anon, authenticated;
GRANT EXECUTE ON FUNCTION close_loan_early_atomic(UUID, DATE, UUID, TEXT) TO service_role;

-- Lock down ALL readable views so customer PII cannot be exposed to anon/authenticated
REVOKE ALL ON TABLE v_group_rounds_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_groups_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_investments_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_loan_cycles_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_collections_readable FROM PUBLIC, anon, authenticated;
REVOKE ALL ON TABLE v_loan_transactions_readable FROM PUBLIC, anon, authenticated;

GRANT SELECT ON TABLE v_group_rounds_readable TO service_role;
GRANT SELECT ON TABLE v_groups_readable TO service_role;
GRANT SELECT ON TABLE v_investments_readable TO service_role;
GRANT SELECT ON TABLE v_loan_cycles_readable TO service_role;
GRANT SELECT ON TABLE v_collections_readable TO service_role;
GRANT SELECT ON TABLE v_loan_transactions_readable TO service_role;

COMMIT;
