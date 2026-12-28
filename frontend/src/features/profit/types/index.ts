export type InvestmentType = 'Initial' | 'Additional';

export interface Investment {
  id: string;
  investment_code?: string | null;
  investment_type: InvestmentType;
  amount: number;
  investment_date: string;
  business_week: number;
  group_id?: string | null;
  description?: string | null;
  created_at: string;
  updated_at: string;
}

export interface InvestmentCreate {
  investment_type: InvestmentType;
  amount: number;
  investment_date: string;
  description?: string;
  group_id?: string;
}

export interface InvestmentSummary {
  total_initial_investment: number;
  total_additional_investment: number;
  total_owner_investment: number;
  count_initial: number;
  count_additional: number;
  investments: Investment[];
}

export interface ProfitSummary {
  total_owner_investment: number;
  total_initial_investment: number;
  total_additional_investment: number;

  total_loan_capital_deployed: number;
  total_contractual_repayment: number;
  total_contractual_profit: number;

  total_actual_collections: number;
  total_outstanding: number;

  principal_recovered: number;
  principal_remaining: number;

  // R10 Principal-First Recovered Profit Breakdown
  total_recovered_profit?: number | string;
  remaining_potential_profit?: number | string;
  settled_loans_profit?: number | string;
  settled_loans_count?: number;
  settled_completed_groups_count?: number;
  settled_completed_groups_profit?: number | string;
  settled_active_groups_count?: number;
  settled_active_groups_profit?: number | string;
  active_partial_profit?: number | string;
  active_partial_profit_count?: number;
  active_principal_only_count?: number;
  operating_expenses_total?: number | string;
  lender_repayments_total?: number | string;
  recovered_profit_after_operating_expenses?: number | string;
  total_note_cost?: number | string;
  total_overpayment_anomaly?: number | string;
  overpayment_anomaly_count?: number;

  total_groups_count: number;
  total_members_count: number;
  active_loan_cycles_count: number;
  groups_by_funding_source: Record<string, number>;
}

export interface GroupCreationSummary {
  id: string;
  group_name: string;
  group_code?: string | null;
  location: string;
  funding_source: string;
  recycled_sub_type?: string;
  owner_investment_amount?: number;
  member_count: number;
  loan_capital: number;
}

export interface WeeklyFinancialBreakdown {
  week_number: number;
  start_date: string;
  end_date: string;

  initial_investment: number;
  additional_investment: number;
  total_investment: number;

  groups_created_count: number;
  groups_created: GroupCreationSummary[];
  members_added_count: number;
  loan_capital_deployed: number;
  funding_source_breakdown: Record<string, number>;

  expected_collection: number;
  actual_collection: number;
  collection_gap: number;

  contractual_profit: number;
}

export type ProfitAuditStatusFilter =
  | 'all'
  | 'recovered'
  | 'settled'
  | 'settled_completed_group'
  | 'settled_active_group'
  | 'active'
  | 'active_partial'
  | 'completed'
  | 'closed'
  | 'anomaly';

export interface ProfitAuditGroupOption {
  id: string;
  group_code?: string | null;
  group_name: string;
  status: string;
}

export interface ProfitAuditMemberItem {
  loan_cycle_id: string;
  cycle_code?: string | null;
  cycle_number: number;
  cycle_status: string;
  member_id: string;
  member_code?: string | null;
  member_name: string;
  member_status: string;
  group_id: string;
  group_code?: string | null;
  group_name: string;
  group_status: string;
  location: string;
  scheme_name: string;
  scheme_principal: string;
  contractual_repayment: string;
  actual_paid: string;
  principal_recovered: string;
  agreed_profit: string;
  recovered_profit: string;
  remaining_profit: string;
  overpayment_amount: string;
  is_fully_settled: boolean;
  is_early_closure: boolean;
  has_overpayment_anomaly: boolean;
  period_paid: string;
  period_principal_recovered: string;
  period_recovered_profit: string;
}

export interface ProfitAuditResponse {
  date_filter_active: boolean;
  from_date?: string | null;
  to_date?: string | null;
  total_cycles: number;
  settled_count: number;
  active_partial_count: number;
  active_principal_only_count: number;
  overpayment_count: number;
  total_scheme_principal: string;
  total_contractual_repayment: string;
  total_actual_paid: string;
  total_principal_recovered: string;
  total_agreed_profit: string;
  total_recovered_profit: string;
  total_remaining_profit: string;
  total_overpayment_anomaly: string;
  total_period_paid: string;
  total_period_principal_recovered: string;
  total_period_recovered_profit: string;
  groups: ProfitAuditGroupOption[];
  items: ProfitAuditMemberItem[];
}
