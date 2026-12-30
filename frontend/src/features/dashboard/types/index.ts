/**
 * VEL Finance — Dashboard Feature Types
 * ========================================
 * TypeScript types mirroring backend DashboardResponse schema.
 * All monetary values are represented as strings (serialised from Python Decimal).
 * Never parse these strings into JS float — display as-is.
 */

export interface GroupLocationSummary {
  location: string;
  active_groups: number;
  active_members: number;
}

export interface RecentCollection {
  id: string;
  receipt_code?: string | null; // RCP-0001 — added in migration 002
  member_id: string;
  member_code?: string | null; // M-0001
  member_name: string | null;
  group_id: string;
  group_code?: string | null; // GRP-0001
  group_name: string | null;
  location: string | null;
  collector_name: string | null;
  week_number: number;
  /** Decimal string from backend — never parse to float */
  amount_paid: string;
  payment_date: string; // ISO date string
  payment_status: string;
}

export interface DashboardSummary {
  /** Formula 11: Total Paid Collections − Total Loan Cash Given */
  available_cash: string;
  total_cash_in: string;
  total_cash_out: string;
  /** Authoritative business date in Asia/Kolkata (YYYY-MM-DD) */
  business_date?: string;
  /** SUM of today's paid collection amounts */
  todays_collection: string;
  todays_collection_count?: number;
  /** SUM of today's operating expenses in Asia/Kolkata (excludes lender repayments) */
  todays_operating_expenses?: string;
  todays_operating_expenses_count?: number;
  /** SUM of today's Lender Repayment withdrawals in Asia/Kolkata */
  todays_lender_repayments?: string;
  todays_lender_repayments_count?: number;
  /** Consolidated weekly activity metrics */
  weekly_expected?: string;
  weekly_collected?: string;
  weekly_pending?: string;
  weekly_progress?: number;
  /** SUM(loan_transactions.cash_given) — actual cash handed to members (net of note cost) */
  total_disbursement: string;
  /** SUM(loan_transactions.loan_amount) — gross loan principal issued per Formula 16 */
  total_loan_amount: string;
  /** SUM(loan_transactions.note_cost) — note cost income recognised upfront */
  total_note_cost: string;
  /** Formula 5/19: SUM(remaining_installments × weekly_installment) for active cycles */
  total_outstanding: string;
  active_groups: number;
  active_members: number;
  total_groups: number;
  total_members: number;
  groups_by_location: GroupLocationSummary[];
  recent_collections: RecentCollection[];
  /** Owner investments sum added to cash in */
  total_investment?: string;
  /** Total collections sum */
  total_collection?: string;
  /** Total expenses and lender repayments sum deducted from available cash */
  total_expenses?: string;
  operating_expenses_total?: string;
  lender_repayments_total?: string;
  expenses_count?: number;
  /** Opening cash checkpoint breakdown (authoritative when is_opening_cash_active is true) */
  is_opening_cash_active?: boolean;
  opening_cash_balance?: string | null;
  opening_cash_date?: string | null;
  excluded_loan_tx_count?: number;
  excluded_loan_tx_amount?: string;
  period_collections?: string;
  period_collections_count?: number;
  period_investments?: string;
  period_investments_count?: number;
  period_disbursements?: string;
  period_loan_principal?: string;
  period_note_cost?: string;
  period_disbursement_count?: number;
  period_operating_expenses?: string;
  period_operating_expenses_count?: number;
  period_lender_repayments?: string;
  period_lender_repayments_count?: number;
  period_expenses_total?: string;
  /** Active cycle weekly cash ledger fields */
  weekly_opening_cash?: string;
  weekly_investment?: string;
  weekly_disbursement?: string;
  weekly_disbursement_count?: number;
  /** Calibration offset applied during data migration (0.00 when checkpoint is active) */
  migration_offset?: string;
  /** Whether initial migration calibration has been performed */
  is_migration_completed?: boolean;
}

export interface DisbursementAuditItem {
  id: string;
  transaction_code?: string | null;
  member_id: string;
  member_code?: string | null;
  member_name?: string | null;
  group_id?: string | null;
  group_code?: string | null;
  group_name?: string | null;
  loan_cycle_id?: string | null;
  cycle_number?: number | null;
  round_number?: number | null;
  disbursement_date: string; // ISO YYYY-MM-DD
  /** Decimal strings from backend */
  loan_amount: string;
  note_cost: string;
  cash_given: string;
}

export interface DisbursementAuditResponse {
  is_opening_cash_active: boolean;
  opening_cash_date?: string | null;
  count: number;
  total_loan_amount: string;
  total_note_cost: string;
  total_cash_given: string;
  items: DisbursementAuditItem[];
  excluded_count: number;
  excluded_total_loan_amount: string;
  excluded_total_note_cost: string;
  excluded_total_cash_given: string;
  excluded_items: DisbursementAuditItem[];
}

export interface MigrationStatusResponse {
  completed: boolean;
  completed_at: string | null;
  offset_amount: string;
  current_balance: string;
}

export interface CompleteMigrationResponse {
  message: string;
  offset_amount: string;
  completed_at: string;
}
