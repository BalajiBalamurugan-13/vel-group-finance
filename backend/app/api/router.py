"""
VEL Finance — API v1 Router
==============================
Central router for all /api/v1/ endpoints.

Current routes (Foundation Milestone):
    GET  /api/v1/health  — Application health check

Future routes (to be added per 07_API_SPECIFICATION.md):
    /api/v1/schemes          — Scheme management
    /api/v1/groups           — Group management
    /api/v1/members          — Member management
    /api/v1/loan-cycles      — Loan cycle management
    /api/v1/loan-transactions — Loan disbursement records
    /api/v1/collections      — Weekly payment recording
    /api/v1/collectors       — Collector management
    /api/v1/dashboard        — Dashboard statistics
    /api/v1/reports          — Business reports
    /api/v1/settings         — Application configuration

Add each module's router as its milestone is implemented:
    from app.api.v1.schemes import router as schemes_router
    api_router.include_router(schemes_router, prefix="/schemes")

Per docs/10_DEVELOPMENT_RULES.md:
    "One responsibility per endpoint."
    "REST naming conventions."
"""

from fastapi import APIRouter, Depends

from app.core.auth import require_family_user
from app.api.health import router as health_router
from app.api.endpoints.auth import router as auth_router
from app.api.endpoints.schemes import router as schemes_router
from app.api.endpoints.groups import router as groups_router
from app.api.endpoints.members import router as members_router
from app.api.endpoints.collections import router as collections_router
from app.api.endpoints.dashboard import router as dashboard_router
from app.api.endpoints.investments import router as investments_router
from app.api.endpoints.profit import router as profit_router
from app.api.endpoints.loan_risk import router as loan_risk_router
from app.api.endpoints.settings import router as settings_router
from app.api.endpoints.expenses import router as expenses_router

api_router = APIRouter(prefix="/api/v1")

# ── Public Routes (Health + Auth) ───────────────────────────────────────────
api_router.include_router(health_router)
api_router.include_router(auth_router, prefix="/auth", tags=["Auth"])

# ── Protected Routes (Approved Family Accounts Only) ─────────────────────────
_protected = [Depends(require_family_user)]
api_router.include_router(schemes_router, prefix="/schemes", tags=["Schemes"], dependencies=_protected)
api_router.include_router(groups_router, prefix="/groups", tags=["Groups"], dependencies=_protected)
api_router.include_router(members_router, prefix="/members", tags=["Members"], dependencies=_protected)
api_router.include_router(collections_router, prefix="/collections", tags=["Collections"], dependencies=_protected)
api_router.include_router(dashboard_router, prefix="/dashboard", tags=["Dashboard"], dependencies=_protected)
api_router.include_router(investments_router, prefix="/investments", tags=["Investments"], dependencies=_protected)
api_router.include_router(profit_router, prefix="/profit", tags=["Profit"], dependencies=_protected)
api_router.include_router(loan_risk_router, prefix="/loan-risk", tags=["Loan Risk"], dependencies=_protected)
api_router.include_router(settings_router, prefix="/settings", tags=["Settings"], dependencies=_protected)
api_router.include_router(expenses_router, prefix="/expenses", tags=["Expenses"], dependencies=_protected)

# ── Future Module Routes (add as each milestone is implemented) ────────────────

# from app.api.groups import router as groups_router
# api_router.include_router(groups_router, prefix="/groups", tags=["Groups"])

# from app.api.members import router as members_router
# api_router.include_router(members_router, prefix="/members", tags=["Members"])

# from app.api.loan_cycles import router as loan_cycles_router
# api_router.include_router(loan_cycles_router, prefix="/loan-cycles", tags=["Loan Cycles"])

# from app.api.loan_transactions import router as loan_transactions_router
# api_router.include_router(loan_transactions_router, prefix="/loan-transactions", tags=["Loan Transactions"])

# from app.api.collections import router as collections_router
# api_router.include_router(collections_router, prefix="/collections", tags=["Collections"])

# from app.api.collectors import router as collectors_router
# api_router.include_router(collectors_router, prefix="/collectors", tags=["Collectors"])

# from app.api.reports import router as reports_router
# api_router.include_router(reports_router, prefix="/reports", tags=["Reports"])  # Future milestone

# from app.api.settings import router as settings_router
# api_router.include_router(settings_router, prefix="/settings", tags=["Settings"])
