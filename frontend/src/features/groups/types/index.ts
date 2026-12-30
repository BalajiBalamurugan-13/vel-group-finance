export type GroupStatus = 'Draft' | 'Active' | 'Completed' | 'Renewed' | 'Closed';

export interface GroupSchemeSummary {
  id: string;
  scheme_code?: string | null; // SCH-0001 — added in migration 002
  scheme_name: string;
  loan_amount: number;
  weekly_installment: number;
  total_weeks: number;
  note_cost: number;
  status: string;
}

export type GroupFundingSource = 'Initial Investment' | 'Additional Investment' | 'Recycled Collections';
export type RecycledSubType = 'Fully Recycled' | 'Recycled + Owner Investment';

export interface Group {
  id: string;
  group_code?: string | null; // GRP-0001 — added in migration 002
  scheme_id: string;
  location: string;
  group_name: string;
  start_date: string | null;
  funding_source?: GroupFundingSource;
  recycled_sub_type?: RecycledSubType;
  owner_investment_amount?: number;
  status: GroupStatus;
  remarks: string | null;
  member_count: number;
  total_group_amount: number;
  total_collected?: number;
  current_round_id?: string | null;
  current_round_number?: number;
  current_round_collected?: number | null;
  lifetime_collected?: number | null;
  weekly_installment?: number;
  scheme_weekly_installment?: number;
  contractual_repayment?: number;
  scheduled_total_weeks?: number;
  final_installment_amount?: number;
  scheme?: GroupSchemeSummary;
  created_at: string;
  updated_at: string;
}

export interface GroupCreate {
  location: string;
  scheme_id: string;
  group_name?: string;
  start_date?: string;
  funding_source?: GroupFundingSource;
  recycled_sub_type?: RecycledSubType;
  owner_investment_amount?: number;
  weekly_installment?: number;
  status?: GroupStatus;
  remarks?: string;
}

export interface GroupUpdate {
  group_name?: string;
  location?: string;
  start_date?: string;
  funding_source?: GroupFundingSource;
  recycled_sub_type?: RecycledSubType;
  owner_investment_amount?: number;
  weekly_installment?: number;
  remarks?: string;
}

export interface GroupStatusUpdate {
  status: GroupStatus;
}

export interface GroupSuggestNameResponse {
  suggested_name: string;
  next_number: number;
}

export interface GroupFiltersState {
  status?: GroupStatus | 'All';
  location?: string;
  search?: string;
}

export interface RenewalParticipantInput {
  member_id?: string | null;
  customer_id?: string | null;
  member_name?: string | null;
  phone_number?: string | null;
  address?: string | null;
  nominee?: string | null;
  id_proof?: string | null;
  remarks?: string | null;
}

export interface PreviousRoundMemberSummary {
  member_id: string;
  customer_id?: string | null;
  customer_code?: string | null;
  member_code?: string | null;
  member_name: string;
  phone_number: string;
  address: string;
  nominee?: string | null;
  id_proof?: string | null;
  previous_status: string;
  previous_round_status?: string | null;
  is_eligible: boolean;
  ineligibility_reason?: string | null;
  total_cycles_completed: number;
  previous_paid_amount: string | number;
}

export interface EligibleCustomerItem {
  customer_id: string;
  customer_code?: string | null;
  member_id: string;
  member_code?: string | null;
  member_name: string;
  phone_number: string;
  address: string;
  last_group_id: string;
  last_group_code?: string | null;
  last_group_name: string;
  last_status: string;
  total_cycles: number;
  is_eligible: boolean;
  ineligibility_reason?: string | null;
}

export interface RenewalPreviewRequest {
  scheme_id: string;
  start_date: string;
  disbursement_date?: string;
  weekly_installment?: number;
  funding_source: GroupFundingSource;
  recycled_sub_type: RecycledSubType;
  owner_investment_amount: number;
  remarks?: string;
  participants: RenewalParticipantInput[];
}

export interface RenewalPreviewResponse {
  group_id: string;
  group_code?: string | null;
  group_name: string;
  group_status: string;
  current_round_number: number;
  next_round_number: number;
  is_group_eligible: boolean;
  group_ineligibility_reasons: string[];
  previous_members: PreviousRoundMemberSummary[];
  selected_count: number;
  returning_count: number;
  cross_group_count: number;
  new_count: number;
  scheme_id?: string | null;
  scheme_name?: string | null;
  loan_amount_per_member: string | number;
  note_cost_per_member: string | number;
  net_cash_per_member: string | number;
  scheme_weekly_installment: string | number;
  weekly_installment: string | number;
  total_weeks: number;
  scheduled_total_weeks: number;
  final_installment_amount: string | number;
  contractual_repayment_per_member: string | number;
  total_principal: string | number;
  total_note_cost: string | number;
  total_net_cash_disbursed: string | number;
  total_contractual_repayment: string | number;
  total_agreed_profit: string | number;
  funding_source: GroupFundingSource;
  recycled_sub_type: RecycledSubType;
  owner_investment_amount: string | number;
  effective_new_investment: string | number;
  available_cash_before: string | number;
  effective_available_cash: string | number;
  cash_shortfall: string | number;
  projected_remaining_cash: string | number;
  is_cash_sufficient: boolean;
  is_opening_cash_active: boolean;
  opening_cash_date?: string | null;
  max_prior_settlement_date?: string | null;
  renewal_feature_enabled?: boolean;
  can_confirm: boolean;
  blocking_errors: string[];
}

export interface RenewalConfirmResponse {
  group_id: string;
  group_code?: string | null;
  group_name: string;
  group_status: string;
  round_id: string;
  round_number: number;
  scheme_id: string;
  scheme_name: string;
  weekly_installment: string | number;
  start_date: string;
  disbursement_date: string;
  funding_source: string;
  recycled_sub_type: string;
  owner_investment_amount: string | number;
  investment_id?: string | null;
  investment_code?: string | null;
  participant_count: number;
  total_principal: string | number;
  total_note_cost: string | number;
  total_net_cash_disbursed: string | number;
  total_contractual_repayment: string | number;
  available_cash_before: string | number;
  available_cash_after: string | number;
  idempotent_replay: boolean;
}

export interface GroupRoundInvestment {
  id: string;
  investment_code?: string | null;
  investment_type: string;
  amount: string | number;
  investment_date: string;
  description?: string | null;
}

export interface GroupRoundHistoryMember {
  member_id: string;
  customer_id?: string | null;
  customer_code?: string | null;
  member_code?: string | null;
  member_name: string;
  membership_role: string;
  member_status_in_round: string;
  previous_member_status?: string | null;
  joined_week: number;
  joined_date?: string | null;
  loan_cycle_id?: string | null;
  cycle_number?: number | null;
  loan_amount: string | number;
  note_cost: string | number;
  cash_given: string | number;
  total_paid: string | number;
  outstanding: string | number;
}

export interface GroupRoundHistoryItem {
  round_id: string;
  round_code?: string | null;
  round_number: number;
  status: string;
  scheme_id: string;
  scheme_code?: string | null;
  scheme_name: string;
  loan_amount: string | number;
  scheme_weekly_installment: string | number;
  weekly_installment: string | number;
  total_weeks: number;
  note_cost: string | number;
  start_date?: string | null;
  end_date?: string | null;
  disbursement_date?: string | null;
  funding_source: string;
  recycled_sub_type: string;
  owner_investment_amount: string | number;
  renewed_from_round_id?: string | null;
  remarks?: string | null;
  member_count: number;
  total_principal: string | number;
  total_note_cost: string | number;
  total_net_cash_disbursed: string | number;
  total_contractual_repayment: string | number;
  total_collected: string | number;
  total_outstanding: string | number;
  investments: GroupRoundInvestment[];
  members: GroupRoundHistoryMember[];
  created_at?: string | null;
}
