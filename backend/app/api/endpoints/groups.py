from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query, status
from supabase import Client

from app.core.auth import AuthenticatedFamilyUser, require_family_user
from app.db.supabase import get_supabase_client
from app.schemas import SuccessResponse
from app.schemas.group import (
    GroupCreate,
    GroupStatus,
    GroupStatusUpdate,
    GroupUpdate,
)
from app.schemas.renewal import RenewalConfirmRequest, RenewalPreviewRequest
from app.services.group_service import GroupService, get_group_service
from app.services.renewal_service import RenewalService, get_renewal_service

router = APIRouter()


def get_service(db: Client = Depends(get_supabase_client)) -> GroupService:
    """Dependency injection for the GroupService."""
    return get_group_service(db)


def get_renewal_svc(db: Client = Depends(get_supabase_client)) -> RenewalService:
    """Dependency injection for the RenewalService."""
    return get_renewal_service(db)


@router.get("", response_model=SuccessResponse)
async def list_groups(
    status: Optional[GroupStatus] = Query(None, description="Filter groups by status"),
    location: Optional[str] = Query(None, description="Filter groups by location"),
    search: Optional[str] = Query(None, description="Search groups by name"),
    service: GroupService = Depends(get_service),
):
    """
    List all groups with optional filters (status, location, search).
    """
    groups = service.get_groups(status=status, location=location, search=search)
    return SuccessResponse(message="Groups retrieved successfully.", data=groups)


@router.get("/suggest-name", response_model=SuccessResponse)
async def suggest_group_name(
    location: str = Query(..., min_length=1, description="Location to generate running group name for"),
    service: GroupService = Depends(get_service),
):
    """
    Suggests next available group name for a given location (e.g. 'PTM 3').
    Helper endpoint for UI form pre-filling.
    """
    suggestion = service.suggest_next_group_name(location=location)
    return SuccessResponse(message="Suggested group name generated.", data=suggestion)


@router.get("/locations", response_model=SuccessResponse)
async def list_locations(
    service: GroupService = Depends(get_service),
):
    """
    Get all distinct group locations for autocomplete suggestions.
    """
    locations = service.get_distinct_locations()
    return SuccessResponse(message="Locations retrieved successfully.", data=locations)


@router.get("/eligible-customers", response_model=SuccessResponse)
async def list_eligible_customers(
    search: Optional[str] = Query(None, description="Search by name, phone, code, or group"),
    exclude_group_id: Optional[UUID] = Query(None, description="Exclude members already in this group"),
    renewal_service: RenewalService = Depends(get_renewal_svc),
):
    """
    Search existing customers eligible for renewal (never auto-merges by phone or name).
    """
    items = renewal_service.get_eligible_customers(
        search=search, exclude_group_id=exclude_group_id
    )
    return SuccessResponse(message="Eligible customers retrieved successfully.", data=items)


@router.get("/{group_id}", response_model=SuccessResponse)
async def get_group(
    group_id: UUID,
    service: GroupService = Depends(get_service),
):
    """
    Get detailed information for a single group.
    """
    group = service.get_group_by_id(group_id)
    return SuccessResponse(message="Group retrieved successfully.", data=group)


@router.post("", response_model=SuccessResponse, status_code=status.HTTP_201_CREATED)
async def create_group(
    data: GroupCreate,
    service: GroupService = Depends(get_service),
):
    """
    Create a new finance group in Draft status.
    Requires an Active scheme. Auto-generates group_name if omitted.
    """
    group = service.create_group(data)
    return SuccessResponse(message="Group created successfully.", data=group)


@router.put("/{group_id}", response_model=SuccessResponse)
async def update_group(
    group_id: UUID,
    data: GroupUpdate,
    service: GroupService = Depends(get_service),
):
    """
    Update group metadata. Scheme ID cannot be modified.
    """
    group = service.update_group(group_id, data)
    return SuccessResponse(message="Group updated successfully.", data=group)


@router.patch("/{group_id}/status", response_model=SuccessResponse)
async def update_group_status(
    group_id: UUID,
    data: GroupStatusUpdate,
    service: GroupService = Depends(get_service),
):
    """
    Update group lifecycle status (Draft -> Active -> Completed -> Closed).
    """
    group = service.update_group_status(group_id, data)
    return SuccessResponse(message="Group status updated successfully.", data=group)


@router.get("/{group_id}/rounds", response_model=SuccessResponse)
async def get_group_rounds(
    group_id: UUID,
    renewal_service: RenewalService = Depends(get_renewal_svc),
):
    """
    List complete round-by-round immutable history for a group.
    """
    rounds = renewal_service.get_group_rounds(group_id)
    return SuccessResponse(message="Group rounds retrieved successfully.", data=rounds)


@router.get("/{group_id}/renewal-preview", response_model=SuccessResponse)
async def get_default_renewal_preview(
    group_id: UUID,
    renewal_service: RenewalService = Depends(get_renewal_svc),
):
    """
    Load default preselected previous-round members and live cash check for renewal.
    """
    preview = renewal_service.get_default_preview(group_id)
    return SuccessResponse(message="Renewal preview calculated successfully.", data=preview)


@router.post("/{group_id}/renewal-preview", response_model=SuccessResponse)
async def calculate_renewal_preview(
    group_id: UUID,
    data: RenewalPreviewRequest,
    renewal_service: RenewalService = Depends(get_renewal_svc),
):
    """
    Server-authoritative financial preview for a proposed renewal (read-only).
    """
    preview = renewal_service.preview_renewal(group_id, data)
    return SuccessResponse(message="Renewal preview calculated successfully.", data=preview)


@router.post("/{group_id}/renew", response_model=SuccessResponse, status_code=status.HTTP_201_CREATED)
async def renew_group(
    group_id: UUID,
    data: RenewalConfirmRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    user: AuthenticatedFamilyUser = Depends(require_family_user),
    renewal_service: RenewalService = Depends(get_renewal_svc),
):
    """
    Atomically renew a settled Completed group into a new Active round.
    Requires Idempotency-Key header (or idempotency_key in body).
    """
    result = renewal_service.confirm_renewal(
        group_id=group_id,
        data=data,
        idempotency_key=idempotency_key or data.idempotency_key or "",
        actor=user.email,
    )
    return SuccessResponse(
        message=f"Group renewed into Round {result.round_number} successfully.",
        data=result,
    )
