export type MemberStatus = 'Active' | 'Completed' | 'Closed';

export interface LoanTransaction {
  id: string;
  transaction_code?: string | null; // TXN-0001 — added in migration 002
  loan_cycle_id: string;
  member_id: string;
  loan_amount: string | number;
  note_cost: string | number;
  cash_given: string | number;
  disbursement_date: string;
  remarks?: string | null;
  created_at: string;
}

export interface LoanCycle {
  id: string;
  cycle_code?: string | null; // LC-0001 — added in migration 002
  member_id: string;
  customer_id?: string | null;
  group_id: string;
  group_name?: string | null;
  group_code?: string | null;
  round_id?: string | null;
  round_number?: number | null;
  scheme_id: string;
  scheme_name?: string | null;
  loan_amount?: string | number | null;
  weekly_installment?: string | number | null;
  scheme_weekly_installment?: string | number | null;
  total_weeks?: number | null;
  contractual_repayment?: string | number | null;
  total_paid_amount?: string | number | null;
  outstanding_amount?: string | number | null;
  joined_week?: number | null;
  joined_date?: string | null;
  cycle_number: number;
  status: string;
  start_date?: string | null;
  end_date?: string | null;
  loan_transaction?: LoanTransaction | null;
}

export interface Member {
  id: string;
  member_code?: string | null; // M-0001 — added in migration 002
  customer_id?: string | null;
  group_id: string;
  round_number?: number | null;
  member_name: string;
  phone_number: string;
  address: string;
  photo_url?: string | null;
  nominee?: string | null;
  id_proof?: string | null;
  joined_week: number;
  joined_date?: string | null;
  status: MemberStatus;
  remarks?: string | null;
  group_name?: string | null;
  location?: string | null;
  scheme_name?: string | null;
  loan_amount?: string | number | null;
  note_cost?: string | number | null;
  cash_given?: string | number | null;
  weekly_installment?: string | number | null;
  scheme_weekly_installment?: string | number | null;
  contractual_repayment?: string | number | null;
  immediate_collection?: string | number | null;
  /** Total scheme duration in weeks (e.g. 18 weeks) */
  total_weeks?: number | null;
  /** Total weeks under current installment schedule (e.g. 14 weeks at ₹1,000) */
  scheduled_total_weeks?: number | null;
  current_cycle?: LoanCycle | null;
  loan_history?: LoanCycle[];
  /** Actual count of Paid collection records — populated by backend */
  weeks_paid?: number;
  remaining_installments?: number | null;
  next_installment_amount?: string | number | null;
  final_installment_amount?: string | number | null;
  next_week_number?: number | null;
  is_final_installment?: boolean;
  /** Sum of amount_paid for Paid collections — populated by backend bulk query */
  total_paid_amount?: number;
  /** Authoritative outstanding balance = max(0, contractual_repayment - total_paid_amount) */
  outstanding_amount?: string | number | null;
  overpaid_amount?: string | number | null;
  /** Authoritative completion % = min(100, cycle_paid / contractual_repayment * 100) */
  completion_percentage?: number | null;
  created_at: string;
  updated_at: string;
}

export interface MemberCreate {
  group_id: string;
  member_name: string;
  phone_number: string;
  address: string;
  photo_url?: string | null;
  nominee?: string | null;
  id_proof?: string | null;
  joined_date?: string | null;
  remarks?: string | null;
}

export interface MemberUpdate {
  group_id?: string;
  member_name?: string;
  phone_number?: string;
  address?: string;
  photo_url?: string | null;
  nominee?: string | null;
  id_proof?: string | null;
  remarks?: string | null;
}

export interface MemberStatusUpdate {
  status: MemberStatus;
}

export interface MemberFiltersState {
  status?: MemberStatus | 'All';
  group_id?: string;
  search?: string;
}

export interface EarlyLoanClosureQuote {
  member_id: string;
  member_name: string;
  member_code?: string | null;
  group_id: string;
  group_name: string;
  loan_cycle_id: string;
  cycle_number: number;
  scheme_id: string;
  scheme_name: string;
  loan_amount: number;
  weekly_installment: number;
  total_weeks: number;
  weeks_paid: number;
  remaining_weeks: number;
  contractual_repayment: number;
  total_paid_so_far: number;
  early_closure_amount: number;
  suggested_date: string;
  is_eligible: boolean;
  ineligibility_reason?: string | null;
}

export interface EarlyLoanClosureRequest {
  settlement_date?: string;
  collector_id?: string;
  remarks?: string;
}

export interface EarlyLoanClosureResponse {
  member_id: string;
  member_name: string;
  member_code?: string | null;
  group_id: string;
  group_name: string;
  loan_cycle_id: string;
  cycle_number: number;
  settlement_date: string;
  weeks_previously_paid: number;
  weeks_settled_by_closure: number;
  total_weeks: number;
  weekly_installment: number;
  total_contractual_amount: number;
  amount_previously_paid: number;
  early_closure_amount: number;
  final_total_paid: number;
  outstanding_amount: number;
  member_status: string;
  cycle_status: string;
  receipt_id: string;
  receipt_code?: string | null;
  remarks?: string | null;
}
