/**
 * VEL Finance — Expenses Types
 * ==============================
 * Types mirroring backend Expense schemas.
 */

export const LENDER_REPAYMENT_CATEGORY = 'Lender Repayment';

export const OPERATING_EXPENSE_CATEGORIES = [
  'General',
  'Travel / Petrol',
  'Printing / Paper',
  'Tea / Refreshments',
  'Office',
] as const;

export const EXPENSE_CATEGORIES = [
  ...OPERATING_EXPENSE_CATEGORIES,
  LENDER_REPAYMENT_CATEGORY,
] as const;

export function isLenderRepaymentCategory(category?: string | null): boolean {
  return (category ?? '').trim().toLowerCase() === LENDER_REPAYMENT_CATEGORY.toLowerCase();
}

export interface Expense {
  id: string;
  amount: number | string;
  note: string;
  date: string;
  category?: string;
  created_at?: string;
}

export interface ExpenseCreatePayload {
  amount: number;
  note: string;
  date: string;
  category?: string;
}

export interface ExpenseSummary {
  business_date?: string;
  total_expense: number | string;
  today_expense: number | string;
  today_operating_expense?: number | string;
  today_operating_expense_count?: number;
  today_lender_repayment?: number | string;
  today_lender_repayment_count?: number;
  operating_expense_total?: number | string;
  lender_repayment_total?: number | string;
  count: number;
  expenses: Expense[];
}
