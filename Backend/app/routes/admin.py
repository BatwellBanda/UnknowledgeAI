import uuid
from typing import Literal
from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session
from app.core.security import require_role
from app.models.user import User
from app.schemas.admin import AdminOverview
from app.schemas.user import AccountStatusChange, AdminUserResponse
from app.services import admin_service
from database.connection import get_db

router = APIRouter(prefix="/admin", tags=["Administration"])


def admin_user_view(user: User) -> AdminUserResponse:
    return AdminUserResponse(id=user.id, full_name=user.full_name, email=user.email, role=user.role.name,
                             is_active=user.is_active, suspended_at=user.suspended_at, created_at=user.created_at)


@router.get("/users", response_model=list[AdminUserResponse])
def users(
    q: str | None = Query(None, max_length=150), role: Literal["STUDENT", "LECTURER", "ADMIN"] | None = None,
    active: bool | None = None, offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db), _: User = Depends(require_role("ADMIN")),
):
    return [admin_user_view(u) for u in admin_service.list_users(db, q, role, active, offset, limit)]


@router.patch("/users/{user_id}/status", response_model=AdminUserResponse)
def account_status(user_id: uuid.UUID, data: AccountStatusChange, db: Session = Depends(get_db),
                   admin: User = Depends(require_role("ADMIN"))):
    return admin_user_view(admin_service.set_account_status(db, user_id, data.active, admin))


@router.get("/overview", response_model=AdminOverview)
def overview(db: Session = Depends(get_db), _: User = Depends(require_role("ADMIN"))):
    return admin_service.overview(db)
