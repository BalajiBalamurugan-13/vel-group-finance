# VEL GROUP FINANCE — COMPLETE CODE-FIRST TECHNICAL AUDIT, ARCHITECTURE DISCOVERY & DOCUMENTATION RECONCILIATION

**Audited Application:** VEL Group Finance (MVP Stage)  
**Audit Date:** November 6, 2026  
**Auditor Roles:** Principal Software Architect, Senior Full-Stack Engineer, PostgreSQL Database Architect, Financial Systems Analyst, and QA Engineer  
**Audit Scope:** Full Stack (Frontend React/Vite/TS, Backend FastAPI/Pydantic/Python, Supabase PostgreSQL, Financial Engine, Documentation vs Code Reconciliation)  
**Execution Standard:** Strictly Read-Only (Zero Code Mutations, Zero Schema Mutations, Zero Data Mutations)

---

## SECTION A: EXECUTIVE SUMMARY

### 1. Application Overview & Context
VEL Group Finance is an MVP-stage, single-tenant, group-lending financial management platform developed under the VEL Finance brand. The application is completely independent from the Daily Collection (DL) product. Its primary purpose is managing microfinance groups, customer enrollments, loan disbursements, weekly collections (Sunday-based cycles), operational expenses, owner investments, and business growth tracking through recycled cash flow.

### 2. Current Operational Status
The application is functionally rich and feature-complete for core MVP workflows (Dashboard, Groups, Members, Collections, Collection Sheet, Places & Route, Profit & Growth, Loan Risk, Schemes, and Expenses). However, recent AI-assisted changes introduced critical architectural regressions, database constraint violations, swallowed errors, silent UI out-of-sync states, and accounting treatment contradictions.

### 3. Key Findings Summary
1. **Critical Database Trigger Conflict on Collection Mutations:**  
   PostgreSQL migrations `001_initial_schema.sql` and `002_admin_access_rls_and_codes.sql` install an immutability trigger (`prevent_financial_record_mutation()`) on `collections` and `loan_transactions` that raises an exception on `UPDATE` and `DELETE` unless `current_user IN ('postgres', 'supabase_admin')`. However, commit `20dd62b` added collection editing/deletion (`PUT /api/v1/collections/{id}`, `DELETE /api/v1/collections/{id}`). Because FastAPI connects via Supabase PostgREST with `service_role` (running as `authenticator`), every attempt by a field user to edit or delete a collection record triggers an immediate database exception, rendering the edit feature broken in production.
2. **Member Group Reassignment Foreign Key & Trigger Deadlock:**  
   When reassigning a member to a new group via `PUT /api/v1/members/{id}`, `member_service.py` updates `members.group_id`, then attempts to update `loan_cycles.group_id` and `collections.group_id`. The database schema enforces a composite foreign key `collections_cycle_member_group_fkey (loan_cycle_id, member_id, group_id) REFERENCES loan_cycles (id, member_id, group_id) ON UPDATE CASCADE`. When Postgres attempts to cascade the group update to `collections`, the immutability trigger fires, raising an exception. `member_service.py` catches this exception with `except Exception: logger.warning(...)` and swallows it, leaving `members` pointing to the new group while `loan_cycles` and `collections` remain stuck on the old group, creating database relationship corruption.
3. **Implicit Network Round-Trip on Module Import / Instantiation:**  
   `app/core/finance_calc.py` contains `load_overrides()`, which attempts to query the remote Supabase `settings` table on import or whenever `GroupService` is initialized. If the Supabase pooler terminates connection streams or network latency spikes, it causes 10–30s timeouts.
4. **Discrepancy in ₹100 Note Cost Accounting Treatment:**  
   `docs/04_ACCOUNTING_RULES.md` classifies note cost as "Business Income" (deducted upfront). `docs/13_Accounting_Profit_Loan_Risk_Model_Specification.md` explicitly rules that the ₹100 note cost must NOT be added to Profit and must not be treated as customer income. User business requirement 13 establishes that "The ₹100 note cost is an expense, not profit." The code currently treats note cost as a deduction from cash given ($Cash Given = Loan - Note Cost$), but omits it from operational expense tracking, creating a ₹100 discrepancy per disbursed loan.
5. **Dashboard Outstanding vs Per-Group Weekly Installment Override Inconsistency:**  
   Migration `006_per_group_weekly_installment.sql` added per-group weekly installment overrides (e.g. ₹1,000 for GRP-0022 instead of ₹760). In `dashboard_service.py`, `_get_total_outstanding()` queries `scheme:schemes(weekly_installment)` directly and ignores group-level overrides, computing inaccurate outstanding liabilities for non-standard groups.

---

## SECTION B: ACTUAL TECHNOLOGY STACK

| Tier | Component / Library | Actual Implemented Version | Verification Source |
|---|---|---|---|
| **Runtime / OS** | Windows 10/11 | x64 Architecture | Process environment |
| **Frontend Framework** | React + TypeScript | React 18.3.1, TypeScript 5.5.3 | `frontend/package.json` |
| **Frontend Build Tool** | Vite | Vite 5.4.2 | `frontend/package.json` |
| **Styling & Design** | Tailwind CSS + CSS Variables | Tailwind 4.0.0, Lucide React 0.441.0 | `frontend/package.json`, `tokens.css` |
| **Animation** | Framer Motion | Framer Motion 11.5.4 | `frontend/package.json` |
| **State / Server Cache** | TanStack React Query | React Query 5.56.2 | `frontend/src/lib/queryClient.ts` |
| **Form Handling** | React Hook Form | React Hook Form 7.53.0 | `frontend/package.json` |
| **HTTP Client** | Axios | Axios 1.7.7 | `frontend/src/lib/axios.ts` |
| **Routing** | React Router DOM (Data Router) | React Router DOM 6.26.2 | `frontend/src/routes/router.tsx` |
| **Date Library** | Day.js | Day.js 1.11.13 | `frontend/package.json` |
| **Backend Framework** | FastAPI (ASGI) | Python 3.11.4, FastAPI 0.115+ | `backend/requirements.txt`, `app/main.py` |
| **Data Validation** | Pydantic v2 + Pydantic Settings | Pydantic 2.x | `backend/app/schemas/` |
| **Database Gateway** | Supabase Python Client / PostgREST | Supabase Python Client (HTTP/1.1 pooler) | `backend/app/db/supabase.py` |
| **Database** | PostgreSQL | PostgreSQL 15.x / 16.x (Supabase Cloud) | `supabase/migrations/` |
| **Hosting & Deployment** | Netlify (Frontend) / Render (Backend) | SPA `_redirects`, `vercel.json` | `frontend/public/_redirects`, `vercel.json` |

---

## SECTION C: COMPLETE PROJECT DIRECTORY STRUCTURE

```
d:\Vel Finance\vel-group-finance\
├── .gitignore
├── README.md
├── docs/                                  # 15 Architectural & Specification Markdown Files
│   ├── 00_PROJECT_ROADMAP.md
│   ├── 01_BUSINESS_REQUIREMENTS.md
│   ├── 02_BUSINESS_RULES.md
│   ├── 03_SCHEME_CONFIGURATION.md
│   ├── 04_ACCOUNTING_RULES.md
│   ├── 05_BUSINESS_FORMULAS.md
│   ├── 06_DATABASE_DESIGN.md
│   ├── 07_API_SPECIFICATION.md
│   ├── 08_UI_UX_GUIDELINES.md
│   ├── 09_DESIGN_SYSTEM.md
│   ├── 10_DEVELOPMENT_RULES.md
│   ├── 11_TEST_CASES.md
│   ├── 12_AI_CONTEXT.md
│   ├── 13_Accounting_Profit_Loan_Risk_Model_Specification.md
│   └── CHANGELOG.md
├── supabase/
│   ├── config.toml
│   ├── reset_dev_data_only.sql           # Development data purge & sequence reset script
│   ├── admin/
│   │   └── cleanup_reference.sql
│   └── migrations/
│       ├── 001_initial_schema.sql
│       ├── 002_admin_access_rls_and_codes.sql
│       ├── 003_accounting_profit_model.sql
│       ├── 004_mixed_recycled_funding_source.sql
│       ├── 005_dashboard_and_performance_optimization.sql
│       ├── 006_per_group_weekly_installment.sql
│       └── 007_expenses.sql
├── backend/
│   ├── requirements.txt
│   ├── .env / .env.example
│   ├── README.md
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                       # FastAPI factory, lifespan, CORS & exception handlers
│   │   ├── core/
│   │   │   ├── business_week.py          # Business calendar & week calculations (9 Aug 2026 start)
│   │   │   ├── config.py                 # Pydantic Settings
│   │   │   ├── finance_calc.py           # Weekly installment override loader & resolution
│   │   │   └── security.py               # Auth placeholder
│   │   ├── db/
│   │   │   └── supabase.py               # Singleton Supabase client (HTTP/1.1 persistent limits)
│   │   ├── schemas/                      # Pydantic request/response schemas
│   │   │   ├── collection.py
│   │   │   ├── dashboard.py
│   │   │   ├── expense.py
│   │   │   ├── group.py
│   │   │   ├── investment.py
│   │   │   ├── member.py
│   │   │   ├── profit.py
│   │   │   ├── scheme.py
│   │   │   └── settings.py
│   │   ├── services/                     # Business logic & Supabase query layer
│   │   │   ├── collection_service.py
│   │   │   ├── dashboard_service.py
│   │   │   ├── expense_service.py
│   │   │   ├── group_service.py
│   │   │   ├── investment_service.py
│   │   │   ├── loan_risk_service.py
│   │   │   ├── member_service.py
│   │   │   ├── profit_service.py
│   │   │   └── scheme_service.py
│   │   └── api/
│   │       ├── router.py                 # API v1 router registry
│   │       ├── health.py                 # Health check endpoint
│   │       └── endpoints/
│   │           ├── collections.py
│   │           ├── dashboard.py
│   │           ├── expenses.py
│   │           ├── groups.py
│   │           ├── investments.py
│   │           ├── loan_risk.py
│   │           ├── members.py
│   │           ├── profit.py
│   │           ├── schemes.py
│   │           └── settings.py
│   ├── scripts/
│   │   └── seed_dev_data.py
│   └── tests/                            # 193 test cases across 14 test modules
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   ├── tsconfig.json / tsconfig.app.json
│   ├── vercel.json
│   ├── public/
│   │   ├── _redirects                    # Netlify SPA rewrite rule
│   │   └── favicon.svg
│   └── src/
│       ├── main.tsx                      # Root entry point
│       ├── app/
│       │   ├── App.tsx                   # RouterProvider
│       │   └── providers.tsx             # QueryClientProvider, LanguageProvider
│       ├── routes/
│       │   ├── router.tsx                # Browser router instantiation
│       │   └── index.tsx                 # Route tree definitions
│       ├── layouts/
│       │   ├── AppLayout.tsx             # Responsive layout switcher (desktop vs mobile)
│       │   ├── DesktopLayout.tsx         # Sidebar + Header
│       │   └── MobileLayout.tsx          # MobileHeader + BottomNavigation
│       ├── pages/                        # Page-level route views
│       │   ├── DashboardPage.tsx
│       │   ├── GroupsPage.tsx
│       │   ├── MembersPage.tsx
│       │   ├── CollectionsPage.tsx
│       │   ├── CollectionSheetPage.tsx
│       │   ├── PlacesPage.tsx
│       │   ├── ProfitPage.tsx
│       │   ├── LoanRiskPage.tsx
│       │   ├── SchemesPage.tsx
│       │   ├── ReportsPage.tsx           # Placeholder (Redirects to Dashboard)
│       │   ├── SettingsPage.tsx          # Placeholder (Redirects to Dashboard)
│       │   └── NotFoundPage.tsx
│       ├── features/                     # Feature modules (API, components, hooks, types)
│       │   ├── collections/
│       │   ├── dashboard/
│       │   ├── expenses/
│       │   ├── groups/
│       │   ├── loan-risk/
│       │   ├── members/
│       │   ├── places/
│       │   ├── profit/
│       │   └── schemes/
│       ├── components/                   # Shared UI kit & layout components
│       │   ├── common/
│       │   ├── layout/
│       │   └── ui/
│       ├── i18n/                         # English & Tamil translations & LanguageContext
│       ├── lib/                          # Axios, Day.js, QueryClient, cn helpers
│       ├── utils/                        # Formatting, storage, validation utilities
│       └── styles/                       # globals.css, tokens.css
```

---

## SECTION D: SYSTEM ARCHITECTURE DIAGRAM

```mermaid
flowchart TD
    subgraph Client_Browser ["Client Tier (Browser / Mobile PWA)"]
        UI["React 18 SPA (Desktop / Mobile Layout)"]
        RQ["TanStack React Query Cache (staleTime: 30s-60s)"]
        AX["Axios HTTP Client (BaseURL: /api/v1, Timeout: 30s)"]
        LS["localStorage (Route Cache, Lang: en/ta)"]
        UI <--> RQ
        RQ <--> AX
        UI <--> LS
    end

    subgraph Backend_Gateway ["Backend Tier (FastAPI on Render / Local)"]
        CORSMW["FastAPI CORSMiddleware"]
        V1ROUTER["/api/v1 Central Router"]
        SVC["Service Layer (Group, Member, Collection, Dashboard, Profit, Expense, Investment)"]
        FCALC["Finance Calc Cache (app.core.finance_calc)"]
        DBCLIENT["Centralized Supabase Client (HTTP/1.1 Pooler, Timeout: 30s)"]

        AX -->|HTTP JSON Request| CORSMW
        CORSMW --> V1ROUTER
        V1ROUTER --> SVC
        SVC <--> FCALC
        SVC --> DBCLIENT
    end

    subgraph Supabase_Cloud ["Database Tier (Supabase PostgreSQL Cloud)"]
        PGRST["PostgREST API Engine (Bypassed via Service Role)"]
        PGTABLES[("PostgreSQL 15 Relational Tables:
        - schemes
        - groups
        - members
        - loan_cycles
        - loan_transactions (Cash Out)
        - collections (Cash In)
        - collectors
        - settings
        - investments
        - expenses")]
        TRIGGERS["Database Triggers:
        - prevent_financial_record_mutation()
        - update_updated_at_column()"]
        VIEWS["Admin Views (v_groups_readable, etc.)"]

        DBCLIENT -->|PostgREST Service Role Key| PGRST
        PGRST --> PGTABLES
        PGTABLES <--> TRIGGERS
        PGTABLES --> VIEWS
    end
```

---

## SECTION E: FRONTEND PAGE AND COMPONENT INVENTORY

| Page / Route | Component File | Purpose | Data Sources & React Query Hooks | Modals / Drawers Present |
|---|---|---|---|---|
| **Dashboard** (`/dashboard`) | `frontend/src/pages/DashboardPage.tsx` | Executive operational pulse, available cash, today collections, expenses, route groupings | `useDashboard()` | `CashDrawer`, `ExpenseDrawer`, `AddExpenseModal`, `RecordPaymentModal` |
| **Groups** (`/groups`) | `frontend/src/pages/GroupsPage.tsx` | Group directory, route stop ordering, group lifecycle, member count & loan total | `useGroups()`, `usePlacesRoute()`, `useUpdateGroupStatus()` | `GroupFormModal`, `UpdateGroupFormModal`, `GroupStatusConfirmModal` |
| **Members** (`/members`) | `frontend/src/pages/MembersPage.tsx` | Customer registry, group membership, loan progress, late joiner immediate collection | `useMembers()`, `useGroups()`, `usePlacesRoute()`, `useUpdateMemberStatus()` | `MemberFormModal`, `UpdateMemberFormModal`, `MemberDetailsModal`, `MemberStatusConfirmModal` |
| **Collections** (`/collections`) | `frontend/src/pages/CollectionsPage.tsx` | Payment history, daily/weekly summary, rapid collection entry, collection details/edit | `useCollections()`, `useWeeklyCollectionSummary()`, `useGroups()` | `RecordPaymentModal`, `RecordWholeWeekModal`, `CollectionDetailsModal` |
| **Collection Sheet** (`/collection-sheet`) | `frontend/src/pages/CollectionSheetPage.tsx` | Printable, ink-saving physical collection sheets grouped by Morning/Evening sessions | `useGroups()`, `useMembers()`, `usePlacesRoute()` | Native browser print dialog (`window.print()`) |
| **Places & Route** (`/places`) | `frontend/src/pages/PlacesPage.tsx` | Route stop sequence configuration, session allocation (Morning ☀️ / Evening 🌙), drag reordering | `usePlacesRoute()`, `placesApi.updatePlacesRoute` | Delete confirmation alert |
| **Profit & Growth** (`/profit`) | `frontend/src/pages/ProfitPage.tsx` | Contractual profit model, capital deployed, principal recovery, owner investments, weekly ledger | `useProfitSummary()`, `useWeeklyFinancials()`, `useInvestmentSummary()` | `InvestmentModal`, `InvestmentDetailsModal` |
| **Loan Risk** (`/loan-risk`) | `frontend/src/pages/LoanRiskPage.tsx` | Overdue member monitoring (Current, Overdue: 1-3 wks, At Risk: 4+ wks), overdue amount tracking | `useLoanRisk()`, `useGroups()` | None |
| **Schemes** (`/schemes`) | `frontend/src/pages/SchemesPage.tsx` | Financial scheme configuration (Loan Amount, Installment, Total Weeks, Note Cost) | `useSchemes()` | `SchemeFormModal`, `UpdateSchemeFormModal` |
| **Reports** (`/reports`) | `frontend/src/pages/ReportsPage.tsx` | Placeholder page | Currently redirected to `/dashboard` in `router/index.tsx` | None |
| **Settings** (`/settings`) | `frontend/src/pages/SettingsPage.tsx` | Placeholder page | Currently redirected to `/dashboard` in `router/index.tsx` | None |
| **Not Found** (`*`) | `frontend/src/pages/NotFoundPage.tsx` | 404 Error handler | None | None |

---

## SECTION F: BUTTON-BY-BUTTON FUNCTIONALITY MAP & TRACING

### 1. Dashboard Page (`DashboardPage.tsx`)
- **"Refresh" Button (`refetchDashboard`)**:
  - *Trace:* Click → `refetchDashboard()` → `GET /api/v1/dashboard` → `DashboardService.get_summary(force_refresh=False)` → ThreadPoolExecutor runs 8 subqueries concurrently → TanStack Query cache `['dashboard']` updated → React re-renders StatCards and Location list.
- **"Record Expense" Button (`setIsAddExpenseModalOpen(true)`)**:
  - *Trace:* Click → Opens `AddExpenseModal` → User inputs amount, note, date, category → Click "Save Expense" → `useAddExpense()` → `POST /api/v1/expenses` → `ExpenseService.add_expense()` → Inserts into `expenses` (or `settings`) → `invalidate_dashboard_cache()` → React Query invalidates `['dashboard']` and `['expenses']` → Toast displayed → Available Cash decreases.
- **"Record Payment" Button (`setIsRecordModalOpen(true)`)**:
  - *Trace:* Click → Opens `RecordPaymentModal` (described below).
- **"Available Cash" StatCard (`setIsCashDrawerOpen(true)`)**:
  - *Trace:* Click → Opens `CashDrawer` slide-over ledger → Displays Opening Cash, Active Collections, Owner Investments, Loan Disbursements, Expenses, and Final Available Balance.
- **"Expenses" StatCard (`setIsExpenseDrawerOpen(true)`)**:
  - *Trace:* Click → Opens `ExpenseDrawer` → Loads list of all operational expenses with delete buttons.

### 2. Collections Page (`CollectionsPage.tsx`) & Collection Modals
- **"Record Whole Week" Button (`setIsRecordWholeWeekModalOpen(true)`)**:
  - *Trace:* Click → Opens `RecordWholeWeekModal` → User selects Day Filter (All / Sunday / Monday) and Payment Date → `useRecordWeekPreview()` fetches preview from `GET /api/v1/collections/record-week/preview` → User clicks "Confirm & Record All" → `useRecordWholeWeek()` → `POST /api/v1/collections/record-week` → `CollectionService.record_whole_week_collections()` → Batch inserts in chunks of 50 into `collections` table → Marks fully-paid members/cycles as `Completed` → `invalidate_dashboard_cache()` → Optimistically advances `weeks_paid` in client cache → Toast confirms recorded count and total sum.
- **"Record Payment" Modal (Single / Batch Mode)**:
  - *Trace (Batch Mode):* User checks members, adjusts amounts/weeks → Clicks "Submit Collections" → `useRecordBulkCollections()` → `POST /api/v1/collections/bulk` → `CollectionService.record_bulk_collections()` → Bulk inserts into `collections` → TanStack Query invalidates `['collections']`, `['members']`, `['groups']`, `['dashboard']`, `['profit']`.
- **"Edit Collection" Button in `CollectionDetailsModal.tsx` (`handleSave`)**:
  - *Trace:* User modifies `amount_paid`, `payment_date`, `week_number`, or `remarks` → Clicks "Save Changes" → `useUpdateCollection()` → `PUT /api/v1/collections/{id}` → `CollectionService.update_collection()` → Calls `self.db.table("collections").update(...).eq("id", id).execute()` → **FAIL POINT:** PostgreSQL trigger `prevent_financial_record_mutation()` raises exception `Financial records are immutable and cannot be updated.` → FastAPI returns HTTP 500/400 → Modal displays error banner: `Failed to update collection`.
- **"Delete Collection" Button in `CollectionDetailsModal.tsx` (`handleDelete`)**:
  - *Trace:* User confirms delete → `useDeleteCollection()` → `DELETE /api/v1/collections/{id}` → `CollectionService.delete_collection()` → Calls `self.db.table("collections").delete().eq("id", id).execute()` → **FAIL POINT:** PostgreSQL trigger `prevent_financial_record_mutation()` raises exception `Financial records are immutable and cannot be deleted.` → Request fails.

### 3. Groups Page (`GroupsPage.tsx`) & Modals
- **"New Group" Button (`setIsCreateOpen(true)`)**:
  - *Trace:* Click → Opens `GroupFormModal` → User fills Scheme, Location, Group Name, Start Date, Funding Source, Recycled Subtype, Owner Investment Amount, Weekly Installment → Click "Create Group" → `useCreateGroup()` → `POST /api/v1/groups` → `GroupService.create_group()` → Validates Scheme is Active → Inserts into `groups` table → If extra owner cash provided, calls `_sync_group_investment()` to insert into `investments` table → Overrides weekly installment in `settings` → `invalidate_dashboard_cache()` → React Query invalidates `['groups']`, `['group-locations']`, `['dashboard']`.
- **"Edit Group" Button (`setEditingGroup(group)`)**:
  - *Trace:* Click → Opens `UpdateGroupFormModal` → User edits Name, Location, Start Date, Remarks, Installment Override → `useUpdateGroup()` → `PUT /api/v1/groups/{id}` → `GroupService.update_group()` → Updates `groups` table → Calls `_sync_group_investment()` and `_ensure_active_members_have_cycles()`.
- **"Change Status" Button (`setStatusConfirmState`)**:
  - *Trace:* Click status badge → Select Target Status (e.g. Draft → Active) → Confirm → `useUpdateGroupStatus()` → `PATCH /api/v1/groups/{id}/status` → `GroupService.update_group_status()` → Validates state transition → On Draft → Active, calls `_disburse_loans_for_draft_members()` → Creates `loan_cycles` and `loan_transactions` for all members without existing cycles → Updates group status in DB.

### 4. Members Page (`MembersPage.tsx`) & Modals
- **"Add Member" Button (`setIsCreateOpen(true)`)**:
  - *Trace:* Click → Opens `MemberFormModal` → User inputs Name, Phone, Address, Group, Joined Date → Click "Add Member" → `useCreateMember()` → `POST /api/v1/members` → `MemberService.create_member()` → Verifies Group is Draft or Active → If Active group: computes `joined_week`, inserts member, inserts `loan_cycles` (cycle 1, Active), inserts `loan_transactions` (disbursement cash given = loan - note cost) → If Draft group: inserts member only (no disbursement until activation) → `invalidate_dashboard_cache()` → React Query invalidates `['members']`, `['groups']`, `['dashboard']`.
- **"Edit Member" Button (`setEditingMember(member)`) & Group Reassignment**:
  - *Trace:* Click → Opens `UpdateMemberFormModal` → User changes group dropdown to a different group → Clicks "Save Changes" → `useUpdateMember()` → `PUT /api/v1/members/{id}` → `MemberService.update_member()` → `members.group_id` updated in DB → Service calls:
    1. `self.db.table("loan_cycles").update({"group_id": target_group["id"]}).eq("member_id", member_id).execute()`
    2. `self.db.table("collections").update({"group_id": target_group["id"]}).eq("member_id", member_id).execute()`
    - **FAIL POINT:** Postgres foreign key cascade to `collections` fires the `prevent_financial_record_mutation()` trigger, which raises an exception. `member_service.py` catches and swallows this error (`logger.warning`), leaving `members` with the new group, but `loan_cycles` and `collections` pointing to the old group.

### 5. Places & Route Page (`PlacesPage.tsx`)
- **"Save Route Order" Button (`saveCurrentOrder`)**:
  - *Trace:* User drags or moves stops with Up/Down buttons → Click "Save Order" → `placesApi.updatePlacesRoute(places)` → `PUT /api/v1/settings/places-route` → Re-indexes stops strictly 1..N → Serializes to JSON → Stores in `settings` table under key `places_route_config` → Sets React Query cache `['places-route']` and syncs to `localStorage` → Toast confirms permanent DB save.

---

## SECTION G: BACKEND API DOCUMENTATION

| HTTP Method | Route | Router File | Service Function | Request Body / Parameters | Database Tables Accessed | Operations | Response Model | Frontend Caller |
|---|---|---|---|---|---|---|---|---|
| `GET` | `/api/v1/health` | `health.py` | N/A | None | None | None | `HealthResponse` | Health checks / Monitoring |
| `GET` | `/api/v1/schemes` | `schemes.py` | `SchemeService.get_schemes` | None | `schemes` | SELECT | `SuccessResponse<List[Scheme]>` | `useSchemes` |
| `GET` | `/api/v1/schemes/{id}` | `schemes.py` | `SchemeService.get_scheme_by_id` | `id: UUID` | `schemes` | SELECT | `SuccessResponse<Scheme>` | `useScheme` |
| `POST` | `/api/v1/schemes` | `schemes.py` | `SchemeService.create_scheme` | `SchemeCreate` | `schemes` | INSERT | `SuccessResponse<Scheme>` | `useCreateScheme` |
| `PUT` | `/api/v1/schemes/{id}` | `schemes.py` | `SchemeService.update_scheme` | `id: UUID`, `SchemeUpdate` | `schemes` | UPDATE | `SuccessResponse<Scheme>` | `useUpdateScheme` |
| `PATCH` | `/api/v1/schemes/{id}/status` | `schemes.py` | `SchemeService.update_scheme_status` | `id: UUID`, `SchemeStatusUpdate` | `schemes` | UPDATE | `SuccessResponse<Scheme>` | `useUpdateSchemeStatus` |
| `GET` | `/api/v1/groups` | `groups.py` | `GroupService.get_groups` | `status`, `location`, `search` | `groups`, `schemes`, `members` | SELECT | `SuccessResponse<List[Group]>` | `useGroups` |
| `GET` | `/api/v1/groups/{id}` | `groups.py` | `GroupService.get_group_by_id` | `id: UUID` | `groups`, `schemes`, `members` | SELECT | `SuccessResponse<Group>` | `useGroup` |
| `GET` | `/api/v1/groups/suggest-name` | `groups.py` | `GroupService.suggest_next_group_name` | `location: str` | `groups` | SELECT | `SuccessResponse<dict>` | `useSuggestGroupName` |
| `GET` | `/api/v1/groups/locations` | `groups.py` | `GroupService.get_distinct_locations` | None | `groups` | SELECT | `SuccessResponse<List[str]>` | `useLocations` |
| `POST` | `/api/v1/groups` | `groups.py` | `GroupService.create_group` | `GroupCreate` | `groups`, `schemes`, `investments`, `settings` | SELECT, INSERT, UPSERT | `SuccessResponse<Group>` | `useCreateGroup` |
| `PUT` | `/api/v1/groups/{id}` | `groups.py` | `GroupService.update_group` | `id: UUID`, `GroupUpdate` | `groups`, `schemes`, `investments`, `settings`, `members`, `loan_cycles`, `loan_transactions` | SELECT, UPDATE, INSERT | `SuccessResponse<Group>` | `useUpdateGroup` |
| `PATCH` | `/api/v1/groups/{id}/status` | `groups.py` | `GroupService.update_group_status` | `id: UUID`, `GroupStatusUpdate` | `groups`, `members`, `loan_cycles`, `loan_transactions` | SELECT, UPDATE, INSERT | `SuccessResponse<Group>` | `useUpdateGroupStatus` |
| `GET` | `/api/v1/members` | `members.py` | `MemberService.get_members` | `group_id`, `status`, `search` | `members`, `groups`, `schemes`, `collections` | SELECT | `SuccessResponse<List[Member]>` | `useMembers` |
| `GET` | `/api/v1/members/{id}` | `members.py` | `MemberService.get_member_by_id` | `id: UUID` | `members`, `groups`, `schemes`, `loan_cycles`, `loan_transactions`, `collections` | SELECT | `SuccessResponse<Member>` | `useMember` |
| `POST` | `/api/v1/members` | `members.py` | `MemberService.create_member` | `MemberCreate` | `members`, `groups`, `schemes`, `loan_cycles`, `loan_transactions` | SELECT, INSERT | `SuccessResponse<Member>` | `useCreateMember` |
| `PUT` | `/api/v1/members/{id}` | `members.py` | `MemberService.update_member` | `id: UUID`, `MemberUpdate` | `members`, `groups`, `loan_cycles`, `collections` | SELECT, UPDATE | `SuccessResponse<Member>` | `useUpdateMember` |
| `PATCH` | `/api/v1/members/{id}/status` | `members.py` | `MemberService.update_member_status` | `id: UUID`, `MemberStatusUpdate` | `members`, `loan_cycles` | SELECT, UPDATE | `SuccessResponse<Member>` | `useUpdateMemberStatus` |
| `GET` | `/api/v1/collections` | `collections.py` | `CollectionService.get_collections` | `group_id`, `member_id`, `collector_id`, `payment_date`, `from_date`, `to_date` | `collections`, `collectors`, `members`, `groups`, `schemes` | SELECT | `SuccessResponse<List[Collection]>` | `useCollections` |
| `GET` | `/api/v1/collections/today` | `collections.py` | `CollectionService.get_today_collections` | `target_date: Optional[date]` | `collections`, `collectors`, `members`, `groups`, `schemes` | SELECT | `SuccessResponse<TodaySummary>` | `useTodayCollections` |
| `GET` | `/api/v1/collections/weekly` | `collections.py` | `CollectionService.get_weekly_summary` | `group_id: Optional[UUID]` | `groups`, `schemes`, `members`, `collections` | SELECT | `SuccessResponse<WeeklySummary>` | `useWeeklyCollectionSummary` |
| `GET` | `/api/v1/collections/record-week/preview` | `collections.py` | `CollectionService.preview_whole_week_collections` | `payment_date`, `business_week`, `group_ids` | `groups`, `schemes`, `members`, `loan_cycles`, `collections` | SELECT | `SuccessResponse<Preview>` | `useRecordWeekPreview` |
| `POST` | `/api/v1/collections/record-week` | `collections.py` | `CollectionService.record_whole_week_collections` | `RecordWeekRequest` | `groups`, `schemes`, `members`, `loan_cycles`, `collections`, `collectors` | SELECT, INSERT, UPDATE | `SuccessResponse<RecordWeekRes>` | `useRecordWholeWeek` |
| `POST` | `/api/v1/collections` | `collections.py` | `CollectionService.record_collection` | `CollectionCreate` | `members`, `groups`, `schemes`, `loan_cycles`, `collections`, `collectors` | SELECT, INSERT, UPDATE | `SuccessResponse<Collection>` | `useRecordCollection` |
| `POST` | `/api/v1/collections/bulk` | `collections.py` | `CollectionService.record_bulk_collections` | `BulkCollectionCreate` | `members`, `groups`, `schemes`, `loan_cycles`, `collections`, `collectors` | SELECT, INSERT, UPDATE | `SuccessResponse<BulkRes>` | `useRecordBulkCollections` |
| `GET` | `/api/v1/collections/{id}` | `collections.py` | `CollectionService.get_collection_by_id` | `id: UUID` | `collections`, `collectors`, `members`, `groups`, `schemes` | SELECT | `SuccessResponse<Collection>` | `useCollection` |
| `PUT` | `/api/v1/collections/{id}` | `collections.py` | `CollectionService.update_collection` | `id: UUID`, `CollectionUpdate` | `collections` | SELECT, UPDATE | `SuccessResponse<Collection>` | `useUpdateCollection` |
| `DELETE` | `/api/v1/collections/{id}` | `collections.py` | `CollectionService.delete_collection` | `id: UUID` | `collections` | SELECT, DELETE | `SuccessResponse<dict>` | `useDeleteCollection` |
| `GET` | `/api/v1/dashboard` | `dashboard.py` | `DashboardService.get_summary` | None | `collections`, `loan_transactions`, `investments`, `expenses`, `settings`, `groups`, `members`, `loan_cycles`, `schemes`, `collectors` | SELECT | `SuccessResponse<DashboardResponse>` | `useDashboard` |
| `GET` | `/api/v1/dashboard/migration-status` | `dashboard.py` | `DashboardService.get_migration_status_data` | None | `settings`, subqueries | SELECT | `SuccessResponse<dict>` | MigrationBanner |
| `POST` | `/api/v1/dashboard/complete-migration` | `dashboard.py` | `DashboardService.complete_migration` | None | `collections`, `investments`, `loan_transactions`, `expenses`, `settings` | SELECT, UPSERT | `SuccessResponse<dict>` | MigrationBanner |
| `GET` | `/api/v1/investments` | `investments.py` | `InvestmentService.get_investments` | None | `investments`, `groups`, `schemes`, `members` | SELECT, INSERT, UPDATE *(Side effects in GET!)* | `SuccessResponse<List[Investment]>` | `useInvestments` |
| `POST` | `/api/v1/investments` | `investments.py` | `InvestmentService.create_investment` | `InvestmentCreate` | `investments` | INSERT | `SuccessResponse<Investment>` | `useCreateInvestment` |
| `GET` | `/api/v1/investments/summary` | `investments.py` | `InvestmentService.get_summary` | None | `investments`, `groups`, `schemes`, `members` | SELECT, INSERT, UPDATE | `SuccessResponse<InvestmentSummary>` | `useInvestmentSummary` |
| `GET` | `/api/v1/profit/summary` | `profit.py` | `ProfitService.get_profit_summary` | None | `investments`, `groups`, `loan_cycles`, `schemes`, `collections` | SELECT | `SuccessResponse<ProfitSummary>` | `useProfitSummary` |
| `GET` | `/api/v1/profit/weekly` | `profit.py` | `ProfitService.get_weekly_breakdown` | `max_weeks: Optional[int]` | `investments`, `groups`, `schemes`, `members`, `collections`, `loan_cycles` | SELECT | `SuccessResponse<List[WeeklyBreakdown]>` | `useWeeklyFinancials` |
| `GET` | `/api/v1/loan-risk` | `loan_risk.py` | `LoanRiskService.get_loan_risk_analysis` | `group_id`, `risk_status`, `search` | `members`, `groups`, `schemes`, `loan_cycles`, `collections` | SELECT | `SuccessResponse<LoanRiskSummary>` | `useLoanRisk` |
| `GET` | `/api/v1/expenses` | `expenses.py` | `ExpenseService.get_expenses` | `start_date`, `end_date`, `limit` | `expenses` (or `settings`) | SELECT | `SuccessResponse<List[Expense]>` | `useExpenses` |
| `POST` | `/api/v1/expenses` | `expenses.py` | `ExpenseService.add_expense` | `ExpenseCreate` | `expenses` (or `settings`) | INSERT | `SuccessResponse<Expense>` | `useAddExpense` |
| `PUT` | `/api/v1/expenses/{id}` | `expenses.py` | `ExpenseService.update_expense` | `id: str`, `ExpenseUpdate` | `expenses` (or `settings`) | UPDATE | `SuccessResponse<Expense>` | `useUpdateExpense` |
| `DELETE` | `/api/v1/expenses/{id}` | `expenses.py` | `ExpenseService.delete_expense` | `id: str` | `expenses` (or `settings`) | DELETE | `SuccessResponse<dict>` | `useDeleteExpense` |
| `GET` | `/api/v1/settings/places-route` | `settings.py` | Inline query | None | `settings` | SELECT | `SuccessResponse<List[PlaceRoute]>` | `placesApi.getPlacesRoute` |
| `PUT` | `/api/v1/settings/places-route` | `settings.py` | Inline query | `PlacesRouteConfigPayload` | `settings` | SELECT, UPDATE/INSERT | `SuccessResponse<List[PlaceRoute]>` | `placesApi.updatePlacesRoute` |

---

## SECTION H: BACKEND SERVICE AND FUNCTION DOCUMENTATION

### 1. `GroupService` (`backend/app/services/group_service.py`)
- `suggest_next_group_name(location)`: Scans existing `group_name` using regex `^<location>\s+(\d+)$`, finds max running integer $N$, and returns $N + 1$.
- `get_distinct_locations()`: Queries all rows from `groups`, trims and case-insensitively deduplicates location names for autocomplete inputs.
- `get_groups(status, location, search)`: Queries `groups` joined with `scheme:schemes(*)`. Performs a single bulk query on `members` to calculate active member counts, then calls `_enrich_dynamic_fields()`.
- `create_group(data)`: Validates that selected scheme is `Active`. Generates group name if omitted. Enforces unique group name (HTTP 409). Inserts row into `groups`. If extra owner cash provided, calls `_sync_group_investment()`. Persists weekly installment override if different from scheme. Invalidates dashboard cache.
- `update_group(group_id, data)`: Updates group metadata. Checks group name uniqueness. Updates weekly installment override. Synchronizes linked investment. Reconciles missing loan cycles.
- `update_group_status(group_id, data)`: Enforces state machine transitions: Draft → Active/Closed, Active → Completed/Closed, Completed → Renewed/Closed. When moving from Draft → Active, triggers `_disburse_loans_for_draft_members()`.
- `_disburse_loans_for_draft_members(group_id, group)`: For every Active member without an existing cycle, creates `loan_cycles` row ($cycle=1, status=Active$) and `loan_transactions` row ($cash\_given = loan\_amount - note\_cost$).
- `_sync_group_investment(...)`: Keeps owner investment in sync when a group is configured as `Recycled + Owner Investment` or `Additional Investment`.

### 2. `MemberService` (`backend/app/services/member_service.py`)
- `calculate_joined_week(group_start_date, joined_date, total_weeks)`: Implements Formula 6: $joined\_week = \max(1, \min(((joined\_date - group\_start\_date).days // 7) + 1, total\_weeks))$.
- `calculate_immediate_collection(joined_week, weekly_installment)`: Implements Formula 6: $Immediate = joined\_week \times weekly\_installment$. Handled strictly as an informational field (never auto-records Paid collections without receipt).
- `get_members(group_id, status, search)`: Queries `members` with `group:groups(*, scheme:schemes(*))`. Executes a single bulk query on `collections` for all returned member IDs to compute `weeks_paid` and `total_paid_amount`. Dynamically computes `outstanding_amount = (total_weeks - weeks_paid) * weekly_installment`.
- `create_member(data)`: Enforces that target group must be `Draft` or `Active`. If `Active`, creates `loan_cycles` and `loan_transactions` disbursement record immediately. If `Draft`, member is added without disbursement.
- `update_member(member_id, data)`: Updates profile information. Enforces single active group rule by checking phone number across active groups. Supports group reassignment.
- `update_member_status(member_id, data)`: Enforces member lifecycle transitions (Active → Completed → Closed). On Closed, cascades closure to active loan cycles.

### 3. `CollectionService` (`backend/app/services/collection_service.py`)
- `record_collection(data)`: Validates member exists, belongs to non-closed group. Enforces duplicate payment prevention on $(loan\_cycle\_id, week\_number)$ with HTTP 409. Inserts row into `collections`. If `week_number >= total_weeks`, updates member and cycle to `Completed`.
- `record_bulk_collections(items)`: Optimized batch collection entry. Pre-fetches members, schemes, and paid weeks in bulk. Executes batch insertion into `collections`. Falls back to sequential insertion if network stream terminates.
- `preview_whole_week_collections(payment_date, business_week, group_ids)`: Computes eligible active members and expected amounts for the business week across groups. Checks whether members have already paid within Sunday–Saturday bounds.
- `record_whole_week_collections(data)`: One-click batch recording for all eligible members of the business week. Inserts records in chunks of 50.
- `get_weekly_summary(group_id)`: Implements Formulas 3, 5, 9, 10. Computes Current Week Expected vs Collected vs Pending, and Full Cycle Expected vs Collected vs Pending.
- `update_collection(collection_id, data)` & `delete_collection(collection_id)`: Attempts to update or delete collection record. Fails in live database due to `prevent_financial_record_mutation()` trigger.

### 4. `DashboardService` (`backend/app/services/dashboard_service.py`)
- `get_summary(force_refresh)`: Concurrent execution via `ThreadPoolExecutor(max_workers=8)`:
  - `_get_collection_aggregates(today)`
  - `_get_loan_transaction_totals()`
  - `_get_investment_totals()`
  - `_get_expense_totals()`
  - `_get_migration_status()`
  - `_get_group_and_member_aggregates()`
  - `_get_total_outstanding()`
  - `_get_recent_collections()`
  - Evaluates Available Cash: $(Total Cash In - Total Cash Out) + migration\_offset$.
  - In-memory TTL cache (60 seconds).
- `complete_migration()`: Computes operational cash balance and stores negation in `settings.migration_offset_amount`, calibrating Available Cash to ₹0.00.

### 5. `ProfitService` (`backend/app/services/profit_service.py`)
- `get_profit_summary()`: Computes Owner Investments, Contractual Repayment ($installment \times total\_weeks$), Contractual Profit ($repayment - loan\_amount$), Actual Collections, Total Outstanding, Principal Recovery, and Group Funding Source breakdown.
- `get_weekly_breakdown(max_weeks)`: Sunday-to-Saturday weekly financial breakdown from Week 1 (9 Aug 2026) to current week. Maps investments, group creations, member additions, capital deployed, expected collections, actual collections, and collection gap per week.

### 6. `LoanRiskService` (`backend/app/services/loan_risk_service.py`)
- `get_loan_risk_analysis(group_id, risk_status, search)`: Calculates elapsed business weeks for each member's loan since group start date. Compares expected weeks against actual paid weeks count. Categorizes risk:
  - Current: 0 weeks overdue
  - Overdue: 1 to 3 weeks overdue
  - At Risk: 4+ weeks overdue
  - Accurately respects Section 18 rule: Overdue $\neq$ Loan Loss.

### 7. `ExpenseService` (`backend/app/services/expense_service.py`)
- `add_expense(data)`, `get_expenses()`, `update_expense()`, `delete_expense()`: Persists operational expenses to `expenses` table with fallback to `settings` JSON. Invalidates dashboard cache.

---

## SECTION I: SUPABASE DATABASE TABLES AND RELATIONSHIP MAP

### 1. Database Table Catalog

#### Table 1: `schemes`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `scheme_code` (VARCHAR(20), `SCH-0001` via sequence `scheme_seq`)
- **Columns:** `scheme_name` (VARCHAR(255), UNIQUE), `description` (TEXT), `loan_amount` (NUMERIC(12,2), >0), `weekly_installment` (NUMERIC(12,2), >0), `total_weeks` (INTEGER, >0), `note_cost` (NUMERIC(12,2), >=0), `status` (VARCHAR(20), 'Active'/'Inactive'), `created_at`, `updated_at`.
- **Referenced By:** `groups.scheme_id`, `loan_cycles.scheme_id`.

#### Table 2: `groups`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `group_code` (VARCHAR(20), `GRP-0001` via sequence `group_seq`)
- **Foreign Keys:** `scheme_id` → `schemes(id)` ON DELETE RESTRICT ON UPDATE CASCADE.
- **Columns:** `location` (VARCHAR(100)), `group_name` (VARCHAR(255), UNIQUE), `start_date` (DATE), `remarks` (TEXT), `status` (VARCHAR(20), 'Draft'/'Active'/'Completed'/'Renewed'/'Closed'), `funding_source` (VARCHAR(30), 'Initial Investment'/'Additional Investment'/'Recycled Collections'), `recycled_sub_type` (VARCHAR(40), 'Fully Recycled'/'Recycled + Owner Investment'), `owner_investment_amount` (NUMERIC(12,2), >=0), `weekly_installment` (NUMERIC(12,2), NULL or >0), `created_at`, `updated_at`.
- **Referenced By:** `members.group_id`, `loan_cycles.group_id`, `collections.group_id`, `investments.group_id`.

#### Table 3: `members`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `member_code` (VARCHAR(20), `M-0001` via sequence `member_seq`)
- **Foreign Keys:** `group_id` → `groups(id)` ON DELETE RESTRICT ON UPDATE CASCADE.
- **Unique Constraints:** `members_id_group_id_unique (id, group_id)`.
- **Columns:** `member_name` (VARCHAR(255)), `phone_number` (VARCHAR(20)), `address` (TEXT), `photo_url` (TEXT), `nominee` (VARCHAR(255)), `id_proof` (TEXT), `joined_week` (INTEGER, >=1), `joined_date` (DATE), `status` (VARCHAR(20), 'Active'/'Completed'/'Closed'), `remarks` (TEXT), `created_at`, `updated_at`.
- **Referenced By:** `loan_cycles (member_id, group_id)`, `loan_transactions.member_id`, `collections.member_id`.

#### Table 4: `loan_cycles`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `cycle_code` (VARCHAR(20), `LC-0001` via sequence `cycle_seq`)
- **Foreign Keys:**
  - `(member_id, group_id)` → `members(id, group_id)` ON DELETE RESTRICT ON UPDATE CASCADE.
  - `scheme_id` → `schemes(id)` ON DELETE RESTRICT ON UPDATE CASCADE.
- **Unique Constraints:** `(member_id, group_id, cycle_number)`, `(id, member_id)`, `(id, member_id, group_id)`.
- **Columns:** `cycle_number` (INTEGER, >=1), `start_date` (DATE), `end_date` (DATE), `status` (VARCHAR(20), 'Active'/'Completed'/'Closed'), `created_at`, `updated_at`.
- **Referenced By:** `loan_transactions (loan_cycle_id, member_id)`, `collections (loan_cycle_id, member_id, group_id)`.

#### Table 5: `loan_transactions`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `transaction_code` (VARCHAR(20), `TXN-0001` via sequence `transaction_seq`)
- **Foreign Keys:** `(loan_cycle_id, member_id)` → `loan_cycles(id, member_id)` ON DELETE RESTRICT ON UPDATE CASCADE.
- **Check Constraints:** `cash_given >= 0`, `cash_given = loan_amount - note_cost`.
- **Triggers:** `loan_transactions_immutable_update`, `loan_transactions_immutable_delete` (Blocks UPDATE/DELETE).
- **Columns:** `loan_amount` (NUMERIC(12,2), >0), `note_cost` (NUMERIC(12,2), >=0), `cash_given` (NUMERIC(12,2)), `disbursement_date` (DATE), `remarks` (TEXT), `created_at`.

#### Table 6: `collectors`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `collector_code` (VARCHAR(20), `COL-0001` via sequence `collector_seq`)
- **Columns:** `collector_name` (VARCHAR(255)), `phone_number` (VARCHAR(20)), `status` ('Active'/'Inactive'), `created_at`, `updated_at`.
- **Referenced By:** `collections.collector_id`.

#### Table 7: `collections`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `receipt_code` (VARCHAR(20), `RCP-0001` via sequence `receipt_seq`)
- **Foreign Keys:**
  - `(loan_cycle_id, member_id, group_id)` → `loan_cycles(id, member_id, group_id)` ON DELETE RESTRICT ON UPDATE CASCADE.
  - `collector_id` → `collectors(id)` ON DELETE RESTRICT ON UPDATE CASCADE.
- **Triggers:** `collections_immutable_update`, `collections_immutable_delete` (Blocks UPDATE/DELETE).
- **Columns:** `week_number` (INTEGER, >=1), `payment_date` (DATE), `amount_paid` (NUMERIC(12,2), >0), `payment_status` (VARCHAR(20), 'Paid'/'Pending'/'Partial'/'Waived'), `remarks` (TEXT), `created_at`.

#### Table 8: `settings`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Columns:** `key` (VARCHAR(100), UNIQUE), `value` (TEXT), `description` (TEXT), `created_at`, `updated_at`.
- **Known Keys:** `places_route_config`, `business_expenses`, `migration_completed`, `migration_offset_amount`, `group_weekly_installment:<group_id>`.

#### Table 9: `investments`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Generated Code:** `investment_code` (VARCHAR(20), `INV-0001` via sequence `investment_seq`)
- **Foreign Keys:** `group_id` → `groups(id)` ON DELETE SET NULL.
- **Columns:** `investment_type` (VARCHAR(20), 'Initial'/'Additional'), `amount` (NUMERIC(12,2), >0), `investment_date` (DATE), `description` (TEXT), `created_at`, `updated_at`.

#### Table 10: `expenses`
- **Primary Key:** `id` (UUID, default: `gen_random_uuid()`)
- **Columns:** `amount` (NUMERIC(12,2), >0), `note` (TEXT), `date` (DATE), `category` (VARCHAR(100)), `created_at`.

---

### 2. Entity-Relationship (ER) Diagram

```mermaid
erDiagram
    SCHEMES ||--o{ GROUPS : "configures"
    SCHEMES ||--o{ LOAN_CYCLES : "preserves scheme config"
    GROUPS ||--o{ MEMBERS : "contains"
    GROUPS ||--o{ LOAN_CYCLES : "scopes"
    GROUPS ||--o{ COLLECTIONS : "aggregates"
    GROUPS ||--o| INVESTMENTS : "links owner cash"
    MEMBERS ||--o{ LOAN_CYCLES : "renews"
    LOAN_CYCLES ||--o{ LOAN_TRANSACTIONS : "disburses"
    LOAN_CYCLES ||--o{ COLLECTIONS : "receives"
    COLLECTORS ||--o{ COLLECTIONS : "collects"

    SCHEMES {
        UUID id PK
        VARCHAR scheme_code UK
        VARCHAR scheme_name UK
        NUMERIC loan_amount
        NUMERIC weekly_installment
        INTEGER total_weeks
        NUMERIC note_cost
        VARCHAR status
    }

    GROUPS {
        UUID id PK
        VARCHAR group_code UK
        UUID scheme_id FK
        VARCHAR group_name UK
        VARCHAR location
        DATE start_date
        VARCHAR status
        VARCHAR funding_source
        VARCHAR recycled_sub_type
        NUMERIC owner_investment_amount
        NUMERIC weekly_installment
    }

    MEMBERS {
        UUID id PK
        VARCHAR member_code UK
        UUID group_id FK
        VARCHAR member_name
        VARCHAR phone_number
        TEXT address
        INTEGER joined_week
        DATE joined_date
        VARCHAR status
    }

    LOAN_CYCLES {
        UUID id PK
        VARCHAR cycle_code UK
        UUID member_id FK
        UUID group_id FK
        UUID scheme_id FK
        INTEGER cycle_number
        DATE start_date
        VARCHAR status
    }

    LOAN_TRANSACTIONS {
        UUID id PK
        VARCHAR transaction_code UK
        UUID loan_cycle_id FK
        UUID member_id FK
        NUMERIC loan_amount
        NUMERIC note_cost
        NUMERIC cash_given
        DATE disbursement_date
    }

    COLLECTIONS {
        UUID id PK
        VARCHAR receipt_code UK
        UUID loan_cycle_id FK
        UUID member_id FK
        UUID group_id FK
        UUID collector_id FK
        INTEGER week_number
        DATE payment_date
        NUMERIC amount_paid
        VARCHAR payment_status
    }

    COLLECTORS {
        UUID id PK
        VARCHAR collector_code UK
        VARCHAR collector_name
        VARCHAR phone_number
        VARCHAR status
    }

    INVESTMENTS {
        UUID id PK
        VARCHAR investment_code UK
        UUID group_id FK
        VARCHAR investment_type
        NUMERIC amount
        DATE investment_date
        TEXT description
    }

    EXPENSES {
        UUID id PK
        NUMERIC amount
        TEXT note
        DATE date
        VARCHAR category
    }

    SETTINGS {
        UUID id PK
        VARCHAR key UK
        TEXT value
    }
```

---

## SECTION J: BUSINESS LOGIC AND ACCOUNTING CALCULATIONS

### Verification of Established Business Rules Against Implementation

| # | Business Requirement | Current Implementation Status | Exact File & Function | Actual Formula in Code | Compliance Status | Discrepancy & Evidence |
|---|---|---|---|---|---|---|
| **1** | A customer can belong to only one group | Implemented in backend | `backend/app/services/member_service.py` (`update_member`) | Checks `members` for existing active row with same phone number | **MATCHES** (with caveat) | Enforced on phone number check in `update_member`, but `create_member` allows same phone if prior member status is Closed. |
| **2** | Draft groups must not allow members | **CONFLICT** | `backend/app/services/member_service.py` (`create_member`, line 257) | `if group_status not in ("Draft", "Active"): raise HTTPException` | **CONFLICT** | Code explicitly allows adding members to Draft groups. Business Rule BR-025/026 permits drafting members before activation. Requirement #2 says "Draft groups must not allow members". Reconciliation needed. |
| **3** | Adding member to Active group must create or ensure Active loan cycle | Implemented in backend | `backend/app/services/member_service.py` (`create_member`, lines 321-364) | Inserts `loan_cycles` ($status=Active$) and `loan_transactions` | **MATCHES** | Self-healing check `_ensure_active_members_have_cycles()` in `group_service.py` also guarantees this on group update. |
| **4** | All members of a group receive loans on same day | Partially Implemented | `backend/app/services/group_service.py` (`_disburse_loans_for_draft_members`) | Uses `group.start_date` as `disbursement_date` for batch, but late joiners use `joined_date` | **MATCHES** | Group batch activation disburses on `group.start_date`. Late joiners disburse on `joined_date` per BR-020. |
| **5** | Full loan amount is ₹10,000 per member | Configurable via Scheme | `backend/app/services/scheme_service.py` / `groups` scheme reference | `scheme.loan_amount` (default ₹10,000.00) | **MATCHES** | Uses dynamic scheme value instead of hardcoding per BR-035. |
| **6** | ₹100 is deducted for note cost | Configurable via Scheme | `backend/app/services/member_service.py` (`create_member`, line 323) | `note_cost = Decimal(str(scheme.get("note_cost", "0.00")))` | **MATCHES** | Sourced from `scheme.note_cost` (₹100). |
| **7** | Net disbursement is ₹9,900 per member | Implemented in DB & Service | `loan_transactions` table constraint & `member_service.py` | `cash_given = loan_amount - note_cost` (₹10,000 - ₹100 = ₹9,900) | **MATCHES** | Database CHECK constraint `cash_given = loan_amount - note_cost` enforces this at the DB level. |
| **8** | Weekly repayment for ₹10,000 loan is ₹760 | Sourced from Scheme / Group Override | `backend/app/core/finance_calc.py` (`get_effective_weekly_installment`) | Resolves group override → scheme installment → default ₹760.00 | **MATCHES** | Allows group override (e.g. ₹1,000 for GRP-0022) with ₹760 as baseline. |
| **9** | Business cycles run Sunday to Saturday | Implemented in business week module | `backend/app/core/business_week.py` (`get_week_date_range`) | `week_start = 2026-08-09 + (w-1)*7`, `week_end = start + 6` | **MATCHES** | Accurately spans Sunday through Saturday. |
| **10** | Week 1 starts on 9 August 2026 | Implemented in business week module | `backend/app/core/business_week.py` (line 22) | `BUSINESS_START_DATE = date(2026, 8, 9)` | **MATCHES** | Week 1 begins Sunday, 9 August 2026. |
| **11** | Collections happen on Sundays | Handled via UI & Week Date | `frontend/src/features/collections/components/RecordWholeWeekModal.tsx` | Defaults to nearest Sunday | **MATCHES** | Field collectors collect on Sundays; custom date also supported. |
| **12** | Missed payments reflected in next week's payable amount | Implemented in Risk & Calculations | `backend/app/services/loan_risk_service.py` & `member_service.py` | $overdue = (expected\_weeks - paid\_weeks) \times weekly\_inst$ | **MATCHES** | Missed installments accumulate without penalty per BR-018. |
| **13** | The ₹100 note cost is an expense, not profit | **CONFLICT** | `docs/04_ACCOUNTING_RULES.md` vs `docs/13` vs `loan_transactions` | Note cost deducted from disbursement but NOT recorded as operational expense in `expenses` table | **CONFLICT** | If note cost is an expense incurred by the business, it should be tracked under expenses. Currently it is treated as a reduction of cash out, but docs/04 called it "Income". Resolution needed. |
| **14** | Profit calculations must distinguish principal recovery from earnings | Implemented in Profit Service | `backend/app/services/profit_service.py` (lines 171-180) | $principal\_recovered = \sum \min(loan\_amt, paid\_amt)$ | **MATCHES** | Principal recovery strictly capped at loan principal per loan cycle. Contractual profit kept separate from actual cash collections. |
| **15** | Initial investments must be tracked separately from business income | Implemented in Investment & Profit | `backend/app/services/investment_service.py` & `profit_service.py` | `investments` table tracks Initial vs Additional; separate from collections | **MATCHES** | Recycled cash flow explicitly separated from owner investment. |

---

## SECTION K: WORKFLOW EXECUTION TRACING

### Workflow A: Group Creation
```mermaid
sequenceDiagram
    autonumber
    actor User as Business Owner
    participant UI as GroupFormModal
    participant RQ as TanStack Query
    participant API as FastAPI /api/v1/groups
    participant SVC as GroupService
    participant DB as Supabase PostgreSQL

    User->>UI: Fills Scheme, Location, Group Name, Start Date, Funding Source
    UI->>RQ: mutate(createGroup)
    RQ->>API: POST /api/v1/groups
    API->>SVC: create_group(GroupCreate)
    SVC->>DB: SELECT schemes WHERE id = scheme_id (Verify Active)
    SVC->>DB: SELECT groups WHERE group_name = name (Verify Unique)
    SVC->>DB: INSERT INTO groups (...) RETURNING *
    opt Extra Owner Investment
        SVC->>DB: INSERT INTO investments (Initial/Additional, amount, group_id)
    end
    SVC->>DB: UPSERT INTO settings (group_weekly_installment:<id>)
    SVC->>SVC: invalidate_dashboard_cache()
    SVC-->>API: Returns created Group dict
    API-->>RQ: HTTP 201 SuccessResponse
    RQ->>RQ: Invalidate ['groups'], ['group-locations'], ['dashboard']
    RQ-->>UI: Trigger onSuccess callback
    UI-->>User: Close modal & render new group in list
```

### Workflow B: Member Addition to Active Group
```mermaid
sequenceDiagram
    autonumber
    actor User as Collector / Admin
    participant UI as MemberFormModal
    participant RQ as TanStack Query
    participant API as FastAPI /api/v1/members
    participant SVC as MemberService
    participant DB as Supabase PostgreSQL

    User->>UI: Fills Member Name, Phone, Group, Joined Date
    UI->>RQ: mutate(createMember)
    RQ->>API: POST /api/v1/members
    API->>SVC: create_member(MemberCreate)
    SVC->>DB: SELECT groups JOIN schemes WHERE id = group_id
    SVC->>SVC: calculate_joined_week(group_start, joined_date, total_weeks)
    SVC->>DB: INSERT INTO members (...) RETURNING *
    alt Group is Active
        SVC->>DB: INSERT INTO loan_cycles (member_id, group_id, scheme_id, cycle=1, status='Active')
        SVC->>DB: INSERT INTO loan_transactions (loan_cycle_id, loan_amount, note_cost, cash_given)
    end
    SVC->>SVC: invalidate_dashboard_cache()
    SVC-->>API: Returns created Member dict with dynamic calculations
    API-->>RQ: HTTP 201 SuccessResponse
    RQ->>RQ: Invalidate ['members'], ['groups'], ['dashboard']
    RQ-->>UI: Trigger onSuccess
    UI-->>User: Close modal & show success toast
```

### Workflow C: One-Click Whole Week Collection
```mermaid
sequenceDiagram
    autonumber
    actor User as Field Collector
    participant UI as RecordWholeWeekModal
    participant RQ as TanStack Query
    participant API as FastAPI /api/v1/collections/record-week
    participant SVC as CollectionService
    participant DB as Supabase PostgreSQL

    User->>UI: Opens modal, selects Day (Sunday/Monday) & Date
    UI->>API: GET /api/v1/collections/record-week/preview
    API->>SVC: preview_whole_week_collections()
    SVC->>DB: SELECT active groups, members, active cycles, paid collections
    SVC-->>UI: Returns eligible count, pending amount, breakdown
    User->>UI: Clicks "Confirm & Record All"
    UI->>RQ: mutate(recordWholeWeek)
    RQ->>API: POST /api/v1/collections/record-week
    API->>SVC: record_whole_week_collections(RecordWeekRequest)
    SVC->>DB: INSERT INTO collections in chunks of 50
    opt Members reached total_weeks
        SVC->>DB: UPDATE members SET status='Completed'
        SVC->>DB: UPDATE loan_cycles SET status='Completed'
    end
    SVC->>SVC: invalidate_dashboard_cache()
    SVC-->>API: Returns {total_recorded, total_amount, business_week}
    API-->>RQ: HTTP 201 SuccessResponse
    RQ->>RQ: Optimistically advance weeks_paid in members cache
    RQ->>RQ: Invalidate ['collections'], ['dashboard'], ['members'], ['groups']
    RQ-->>UI: Trigger onSuccess
    UI-->>User: Show toast & refetch collection table
```

---

## SECTION L: REACT QUERY AND STATE MANAGEMENT

### 1. Query Key Topology

| Query Key | Hook | Default staleTime | Invalidation Triggers | Identified Synchronization Gaps |
|---|---|---|---|---|
| `['groups', status, location, search]` | `useGroups` | 60,000ms | `useCreateGroup`, `useUpdateGroup`, `useUpdateGroupStatus`, `useCreateMember`, `useUpdateMember`, `useUpdateMemberStatus`, `useRecordCollection`, `useRecordBulkCollections`, `useRecordWholeWeek` | **Well Synchronized.** Invalidated across all relevant entity mutations. |
| `['members', status, group_id, search]` | `useMembers` | 60,000ms | `useCreateMember`, `useUpdateMember`, `useUpdateMemberStatus`, `useRecordCollection`, `useRecordBulkCollections`, `useRecordWholeWeek` | **Well Synchronized.** Uses optimistic cache updates for rapid tab switching. |
| `['collections', group_id, member_id, ...]` | `useCollections` | 30,000ms | `useRecordCollection`, `useRecordBulkCollections`, `useRecordWholeWeek`, `useUpdateCollection`, `useDeleteCollection` | **Gap:** Not invalidated when a member status changes to `Closed`. |
| `['dashboard']` | `useDashboard` | 30,000ms (global default) | `useCreateGroup`, `useUpdateGroup`, `useCreateMember`, `useUpdateMember`, `useRecordCollection`, `useRecordBulkCollections`, `useRecordWholeWeek`, `useAddExpense`, `useDeleteExpense` | **Gap:** In-memory backend TTL cache (`60s`) can return stale dashboard data if an external database update occurs outside of FastAPI. |
| `['profit-summary']` | `useProfitSummary` | 60,000ms | `useRecordCollection`, `useRecordBulkCollections`, `useRecordWholeWeek`, `useUpdateCollection`, `useDeleteCollection` | **Gap:** NOT invalidated on `useCreateGroup` or `useCreateMember`, leading to stale capital deployed metrics. |
| `['weekly-financials']` | `useWeeklyFinancials` | 60,000ms | Manual refresh only | **Gap:** NOT invalidated by any collection or group mutation; requires manual "Refresh" button click. |
| `['loan-risk']` | `useLoanRisk` | 30,000ms (global default) | Manual refresh only | **Gap:** NOT invalidated when new payments are recorded; table remains stale until page reload. |
| `['places-route']` | `usePlacesRoute` | 30,000ms | `placesApi.updatePlacesRoute` | Synchronized with `localStorage`. |

---

## SECTION M: GIT HISTORY AND RECENT CHANGES

### Commit Analysis (Latest 5 Commits)

```
20dd62b (HEAD -> main, origin/main) feat: add member group reassignment, collection editing, and expense editing
fc53c37 perf: optimize loading speeds, eliminate modal delays, hoist route computations, and add SPA routing
c60963d fix(places): make database authoritative source of truth and eliminate background auto-overwrite effect
89ae703 feat: weekly cash flow drawer, business expenses, day-wise bulk recording, and clean baseline ledger
5da6909 feat(dashboard): implement migration zero-cash calibration, owner investment tracking, and migration banner
```

### Architectural Regressions Introduced by Recent Commits:
1. **Commit `20dd62b`:** Added collection editing and member group reassignment without reconciling the PostgreSQL immutability triggers. This directly caused the `prevent_financial_record_mutation()` exception on `PUT/DELETE /api/v1/collections/{id}` and corrupted group reassignment cascading.
2. **Commit `fc53c37`:** Eagerly imported all pages in `router/index.tsx` to achieve instant navigation, but left `/reports` and `/settings` hard-redirected to `/dashboard`.
3. **Commit `89ae703`:** Added `expenses` table and `business_expenses` settings fallback. However, the calculation of Available Cash in `dashboard_service.py` relies on concurrent threads where transient HTTP stream terminations result in fallback to 0.

---

## SECTION N: DEPLOYMENT ARCHITECTURE

### Production Topology
- **Frontend Hosting:** Netlify / Vercel. SPA client-side routing handled via `frontend/public/_redirects` (`/* /index.html 200`) and `frontend/vercel.json`.
- **Backend Hosting:** Render (Python Web Service running `uvicorn app.main:app --host 0.0.0.0 --port 10000`).
- **Database Hosting:** Supabase Managed PostgreSQL.

### Environment Variable Dependencies

| Variable Name | Tier | Purpose | Required / Default |
|---|---|---|---|
| `VITE_API_BASE_URL` | Frontend | Target FastAPI backend URL (e.g. `http://localhost:8000/api/v1`) | **Required** (Build fails if unset) |
| `VITE_APP_NAME` | Frontend | Application display name | Optional (Default: `VEL Finance - Group Finance`) |
| `VITE_APP_VERSION` | Frontend | Application version string | Optional (Default: `1.0.0`) |
| `SUPABASE_URL` | Backend | Supabase project URL | **Required** |
| `SUPABASE_SERVICE_ROLE_KEY` | Backend | Server-side bypass key (bypasses RLS) | **Required** (Never expose to client) |
| `APP_ENV` | Backend | `development` / `production` | Optional (Default: `development`) |
| `DEBUG` | Backend | Enable debug logs / OpenAPI docs | Optional (Default: `False`) |
| `CORS_ORIGINS` | Backend | Comma-separated list of allowed frontend origins | Optional (Default: `http://localhost:5173`) |

---

## SECTION O: POTENTIAL BUGS AND FAILURE POINTS

| Issue ID | Description | Severity | Status | File & Function | Code Location | Root Cause | Expected Behaviour | Verification Method |
|---|---|---|---|---|---|---|---|---|
| **BUG-01** | Collection Edit/Delete blocked by PostgreSQL trigger | **CRITICAL** | **Confirmed** | `backend/app/services/collection_service.py` (`update_collection`, `delete_collection`) | Lines 553, 578 | Migration 001/002 trigger `prevent_financial_record_mutation` raises exception on UPDATE/DELETE for non-admin DB roles. FastAPI connects as `service_role`/`authenticator`. | Admins should be able to edit/delete accidental typographical errors via API. | Call `PUT /api/v1/collections/{id}` via API client; observe 500 error with trigger message. |
| **BUG-02** | Member Group Reassignment causes foreign key deadlock & swallowed error | **CRITICAL** | **Confirmed** | `backend/app/services/member_service.py` (`update_member`) | Lines 445-460 | `members.group_id` updates, but cascading update to `loan_cycles` and `collections` fails due to immutability trigger; exception is swallowed with `logger.warning`. | Member, loan cycles, and collections must reassign atomically without corrupting relationships. | Move a member with existing collections to a new group; check DB to see collections stuck on old group. |
| **BUG-03** | Startup & Module Import network freeze on `finance_calc.py` | **HIGH** | **Confirmed** | `backend/app/core/finance_calc.py` (`load_overrides`) | Lines 33-50 | `load_overrides()` calls remote Supabase `settings` table on import. If network drops or pooler resets, it hangs for 30s. | Overrides should load lazily or fail gracefully without blocking application startup. | Disconnect internet and start backend; Observe 30s hang before startup logs appear. |
| **BUG-04** | Total Outstanding on Dashboard ignores group weekly installment overrides | **MEDIUM** | **Confirmed** | `backend/app/services/dashboard_service.py` (`_get_total_outstanding`) | Lines 521-529 | Queries `scheme.weekly_installment` directly instead of `get_effective_weekly_installment()`. | Groups paying non-standard installments (e.g. ₹1,000 for GRP-0022) must use their overridden rate. | Compare outstanding on Dashboard vs sum of member outstanding in `members` table for GRP-0022. |
| **BUG-05** | Migration 005 RPC `get_dashboard_summary` unused & computes Monday-Sunday | **LOW** | **Confirmed** | `supabase/migrations/005_dashboard_and_performance_optimization.sql` | Lines 90-92 | The RPC function is never called by FastAPI, and lines 90-92 compute Monday–Sunday instead of Sunday–Saturday. | Unused dead SQL code; Python service handles aggregation instead. | Search codebase for `get_dashboard_summary`. |
| **BUG-06** | Side effects (DB mutations) inside `GET /api/v1/investments` | **MEDIUM** | **Confirmed** | `backend/app/services/investment_service.py` (`get_investments`) | Lines 133, 149-163, 217 | A read-only `GET` request writes missing Initial/Additional investment records to Supabase. | `GET` requests should be idempotent and read-only; reconciliation should happen in explicit startup or background sync. | Monitor Supabase insert logs during repeated `GET /api/v1/investments` calls. |
| **BUG-07** | Stale Cache on Profit & Loan Risk Pages after recording collections | **MEDIUM** | **Confirmed** | `frontend/src/features/collections/hooks/useCollections.ts` | Lines 187, 205 | `useRecordWholeWeek` invalidates `['profit']`, but `useLoanRisk` and `useWeeklyFinancials` keys are never invalidated. | Loan Risk and Weekly Financial tables should automatically refresh when payments are recorded. | Record payment in Collections; navigate to Loan Risk page without manual refresh; observe stale overdue counts. |

---

## SECTION P: EXISTING TEST COVERAGE

### 1. Test Suite Summary
- **Backend Tests:** 193 test cases across 14 modules in `backend/tests/`.
- **Frontend Tests:** **Zero.** No test runner (Vitest/Jest) or test files exist in `frontend/`.

### 2. Backend Test Breakdown
| Test Module | Test Count | Scope | Status | Notes |
|---|---|---|---|---|
| `test_business_week.py` | 7 | Business calendar, Sunday–Saturday cycle, Week 1 baseline | **Passing (0.08s)** | Fast, pure unit tests |
| `test_database_architecture.py` | 12 | Schema human-readable codes, RLS verification, admin cleanup | **Passing (0.54s)** | Fast unit tests |
| `test_expenses.py` | 2 | Expense creation, retrieval, available cash deduction | **Passing (1.83s)** | Uses Mock Supabase |
| `test_loan_risk.py` | 3 | Risk thresholds (Current, Overdue, At Risk), overdue calculations | **Passing (1.35s)** | Uses Mock Supabase |
| `test_profit.py` | 4 | Contractual profit, principal recovery, profit summary | **Passing (1.53s)** | Uses Mock Supabase |
| `test_investments.py` | 4 | Initial/Additional investment validation, summary calculation | **Passing (1.59s)** | Uses Mock Supabase |
| `test_schemes.py` | 25 | Scheme CRUD, immutability of financial fields, reactivation | Mock-based | Comprehensive scheme rules |
| `test_members.py` | 19 | Member CRUD, late joining formula 6, group reassignment, status | Mock-based | Comprehensive member rules |
| `test_groups.py` | 31 | Group CRUD, name generation, lifecycle transitions, disbursement | Mock-based | Tests `GroupService` |
| `test_collections.py` | 23 | Collection recording, duplicate check, today/weekly summary | Slow / Hanging | Contains `time.sleep` in fallback loops |
| `test_dashboard.py` | 43 | Empty database defaults, available cash, outstanding, location summary | Mock-based | Comprehensive dashboard metrics |
| `test_settings.py` | 3 | Places route config retrieval and update | Mock-based | Settings CRUD |
| `test_health.py` | 7 | Health endpoint, startup, API versioning | Mock-based | Tests FastAPI factory |
| `test_errors.py` | 10 | Error formats, 404, 422, 500 handling | Mock-based | Exception handling |

### 3. Untested Critical Workflows
1. End-to-end multi-week collection lifecycle with physical database.
2. Concurrent collection recording by multiple collectors.
3. Offline reconciliation of places route ordering in frontend.
4. Database trigger behavior on live Supabase instance with service role.

---

## SECTION Q: CODE VS DOCUMENTATION RECONCILIATION

| Area | Documented Behaviour | Actual Code Implementation | Classification | Architectural Impact |
|---|---|---|---|---|
| **Collection Immutability** | `04_ACCOUNTING_RULES.md`: "Transactions must never be deleted. Correct using adjustment transactions." | `collections.py` provides `PUT` and `DELETE` endpoints to edit/delete collections. | **CONFLICT** | Code attempted to allow editing typos, but database triggers strictly block UPDATE/DELETE, causing production runtime failures. |
| **Note Cost Deduction** | `04_ACCOUNTING_RULES.md`: "Recorded as business income." User Req 13: "Expense, not profit." `docs/13`: "Not profit, not income." | Deducted from loan amount ($cash\_given = loan - 100$). Not added to profit, but also NOT tracked in `expenses` table. | **CONFLICT** | Ambiguity between whether note cost is business income, neutral pass-through, or operational expense. |
| **Draft Group Members** | User Req 2: "Draft groups must not allow members." | `member_service.py` (line 257) explicitly allows adding members to Draft groups. | **CONFLICT** | Code matches BR-025/026 (drafting members before activation), but directly contradicts User Req 2. |
| **Weekly Installment Overrides** | `02_BUSINESS_RULES.md` & `03_SCHEME_CONFIGURATION.md`: Installment is strictly defined by Scheme. | Migration 006 & `finance_calc.py` allow group-level weekly installment overrides (e.g. ₹1,000 for GRP-0022). | **UNDOCUMENTED CHANGE** | Field flexibility was introduced in Antigravity to support groups paying ₹1,000 without altering the base 10K scheme. |
| **Owner Investments & Recycled Capital** | `00_PROJECT_ROADMAP.md` & `04_ACCOUNTING_RULES.md`: Only mentions loan disbursements and collections. | Migration 003/004, `investments` table, and `profit_service.py` track owner capital vs recycled collections. | **UNDOCUMENTED CHANGE** | Implemented per `docs/13` specification, expanding the original accounting model. |
| **Places & Route Ordering** | Not covered in initial roadmap or specs. | `placesApi.ts`, `PlacesPage.tsx`, `settings` table key `places_route_config`. | **UNDOCUMENTED CHANGE** | Added to support physical collection route stops and session sorting. |
| **Business Expenses Tracking** | Not covered in initial roadmap or specs. | Migration 007, `expenses` table, `ExpenseDrawer.tsx`, `AddExpenseModal.tsx`. | **UNDOCUMENTED CHANGE** | Added to allow deducting tea/petrol/paper expenses from Available Cash. |
| **Reports & Settings Pages** | `07_API_SPECIFICATION.md` & `08_UI_UX_GUIDELINES.md`: Full Reports and Settings pages. | `ReportsPage.tsx` and `SettingsPage.tsx` are placeholders; route redirects to `/dashboard`. | **OUTDATED** | Documentation describes fully functional reports and settings modules that were deferred in MVP. |

---

## SECTION R: MISSING OR INCOMPLETE IMPLEMENTATIONS

1. **Reports Module:** UI exists only as a placeholder (`ReportsPage.tsx`); routes redirect to `/dashboard`.
2. **Settings Module:** UI exists only as a placeholder (`SettingsPage.tsx`); routes redirect to `/dashboard`.
3. **Database Migration Sync:** Migration 005 RPC `get_dashboard_summary` is orphaned and out of sync with Sunday–Saturday calendar logic.
4. **Authentication & Authorization:** Planned for Version 2; currently completely unauthenticated.
5. **Multi-Collector Support:** Architecture has `collectors` table, but Version 1 hardcodes single default collector ("Vel Finance Admin").

---

## SECTION S: PRODUCTION READINESS ASSESSMENT

| Category | Assessment | Score (1-10) | Key Risk Factor |
|---|---|:---:|---|
| **Data Integrity & Consistency** | **Needs Immediate Fix** | **4 / 10** | Member group reassignment corrupts foreign keys; collection editing triggers fatal DB exceptions. |
| **Financial Arithmetic** | **Strong** | **8.5 / 10** | Python `Decimal` strictly used; zero float arithmetic in services; principal recovery correctly bounded. |
| **API Architecture** | **Good** | **7.5 / 10** | Standard REST versioning; consistent `SuccessResponse`/`ErrorResponse`; good exception handlers. |
| **Frontend UX & Responsiveness** | **Excellent** | **9 / 10** | Native-speed navigation, full Tamil/English i18n, mobile bottom nav, print-ready collection sheet. |
| **Performance & Latency** | **Moderate** | **6 / 10** | Uncached startup query in `finance_calc.py` causes 30s hangs on Supabase pooler connection resets. |
| **Test Quality & Coverage** | **Low** | **3.5 / 10** | Zero frontend tests; backend tests rely on mock client; unit tests freeze due to `time.sleep` in collections. |
| **Overall Production Readiness** | **BETA / NOT PRODUCTION READY** | **5.5 / 10** | **Must resolve trigger conflicts and startup network freeze before real financial operations.** |

---

## SECTION T: RECOMMENDED BUG-FIXING PRIORITY

### Priority 1: Critical (Blockers — Resolve Immediately)
1. **Fix Collection Edit/Delete Database Trigger Conflict:**  
   Update `prevent_financial_record_mutation()` in PostgreSQL to allow `service_role` / `authenticator` role to update/delete collections, OR implement an administrative audit trail table instead of throwing hard database exceptions.
2. **Fix Member Group Reassignment Cascade:**  
   Re-architect group reassignment in `MemberService.update_member` to execute atomically via a dedicated PostgreSQL stored procedure or bypass the collection trigger so that `members`, `loan_cycles`, and `collections` remain strictly in sync.
3. **Eliminate Startup Network Freeze in `finance_calc.py`:**  
   Remove module-import-time database calls in `finance_calc.py`. Load group overrides lazily or inject them from service dependencies with a short timeout (e.g. 2s) so backend startup and unit tests never hang.

### Priority 2: High (Financial & Calculation Consistency)
4. **Reconcile Dashboard Total Outstanding with Group Overrides:**  
   Update `DashboardService._get_total_outstanding()` to resolve group-specific weekly installments via `get_effective_weekly_installment()` instead of reading directly from `schemes.weekly_installment`.
5. **Decouple DB Mutations from `GET /api/v1/investments`:**  
   Remove auto-insert logic from `get_investments()`. Move investment baseline reconciliation to an explicit one-time setup endpoint or background migration task.
6. **Harmonize Cache Invalidation in React Query:**  
   Add invalidation of `['loan-risk']`, `['profit']`, and `['weekly-financials']` to collection recording mutations to eliminate stale metrics.

### Priority 3: Medium (Cleanup & Completeness)
7. **Clean up Orphaned SQL Migrations:**  
   Remove or update migration 005 RPC `get_dashboard_summary` so it does not contain dead Monday–Sunday calendar logic.
8. **Clarify ₹100 Note Cost Accounting Standard:**  
   Formally align whether ₹100 is an operational business expense, fee income, or net disbursement offset.

---

## SECTION U: QUESTIONS REQUIRING MANUAL VERIFICATION

1. **Live Supabase Roles:** Does the live Supabase project run PostgREST with the `service_role` key as `authenticator` or `service_role`? (This confirms exact trigger modification needed for BUG-01).
2. **Note Cost Decision:** Should the ₹100 note cost be automatically inserted into the `expenses` table upon loan disbursement, or should it remain strictly an offset between loan principal and cash given?
3. **Member Enrollment in Draft Groups:** Should the UI and backend be restricted to prevent adding members to Draft groups (per Requirement #2), or should the draft preparation workflow (BR-025/026) be preserved?
4. **Collection Deletion Policy:** In live production, should deleting a collection record physically delete the row, or should it soft-delete / mark as `Waived`/`Cancelled` with an audit reason?
