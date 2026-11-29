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
  group_id: string;
  scheme_id: string;
  cycle_number: number;
  status: string;
  start_date?: string | null;
  end_date?: string | null;
  loan_transaction?: LoanTransaction | null;
}

export interface Member {
  id: string;
  member_code?: string | null; // M-0001 — added in migration 002
  group_id: string;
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
  immediate_collection?: string | number | null;
  /** Total scheme duration in weeks (e.g. 18 weeks) */
  total_weeks?: number | null;
  current_cycle?: LoanCycle | null;
  /** Number of Paid collection records — populated by backend bulk query */
  weeks_paid?: number;
  /** Sum of amount_paid for Paid collections — populated by backend bulk query */
  total_paid_amount?: number;
  /** Authoritative outstanding balance = (total_weeks - weeks_paid) * weekly_installment (Formula 5) */
  outstanding_amount?: string | number | null;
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
