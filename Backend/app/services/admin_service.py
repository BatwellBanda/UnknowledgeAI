"""Account administration and a platform overview for ADMIN users.

Admins manage accounts, not content: nothing here returns a document's name, text or owner.
"""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from sqlalchemy import func, or_
from sqlalchemy.orm import Session
from app.models.course import Course, Enrollment
from app.models.document import Document
from app.models.processing_job import ProcessingJob
from app.models.role import Role
from app.models.user import User
from app.schemas.admin import AccountCounts, AdminOverview, MaterialCounts, ProcessingCounts
from app.services import auth_service
from app.services.media_service import RECORDING_TYPES


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def list_users(db: Session, q: str | None, role: str | None, active: bool | None, offset: int, limit: int) -> list[User]:
    query = db.query(User).join(Role, Role.id == User.role_id)
    if q:
        pattern = f"%{escape_like(q.strip().lower())}%"
        query = query.filter(or_(func.lower(User.email).like(pattern, escape="\\"),
                                 func.lower(User.full_name).like(pattern, escape="\\")))
    if role:
        query = query.filter(Role.name == role)
    if active is not None:
        query = query.filter(User.is_active.is_(active))
    return query.order_by(func.lower(User.full_name), User.id).offset(offset).limit(limit).all()


def set_account_status(db: Session, user_id, active: bool, admin: User) -> User:
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="Admins cannot suspend their own account")
    user = db.get(User, user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    if user.is_active == active:
        return user
    user.is_active = active
    user.suspended_at = None if active else datetime.now(timezone.utc)
    if not active:
        # Sign the account out everywhere, including playback links.
        auth_service.revoke_tokens(db, user)
    else:
        db.commit()
    db.refresh(user)
    return user


def as_utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def overview(db: Session) -> AdminOverview:
    now = datetime.now(timezone.utc)
    by_role = {name: count for name, count in db.query(Role.name, func.count(User.id)).outerjoin(
        User, User.role_id == Role.id).group_by(Role.name).all()}
    suspended = db.query(func.count(User.id)).filter(User.is_active.is_(False)).scalar()
    statuses = {status: count for status, count in db.query(Document.processing_status, func.count(Document.id)).group_by(
        Document.processing_status).all()}
    total, storage = db.query(func.count(Document.id), func.coalesce(func.sum(Document.file_size_bytes), 0)).one()
    published = db.query(func.count(Document.id)).filter(Document.visibility == "course").scalar()
    recordings = db.query(func.count(Document.id)).filter(Document.file_type.in_(sorted(RECORDING_TYPES))).scalar()
    jobs = {status: count for status, count in db.query(ProcessingJob.status, func.count(ProcessingJob.id)).filter(
        ProcessingJob.status.in_(["queued", "running"])).group_by(ProcessingJob.status).all()}
    failed = db.query(func.count(ProcessingJob.id)).filter(
        ProcessingJob.status == "failed", ProcessingJob.created_at >= now - timedelta(days=7)).scalar()
    oldest = db.query(func.min(ProcessingJob.created_at)).filter(ProcessingJob.status == "queued").scalar()
    wait = max(0, int((now - as_utc(oldest)).total_seconds())) if oldest else 0
    return AdminOverview(
        generated_at=now,
        accounts=AccountCounts(total=sum(by_role.values()), suspended=suspended, by_role=by_role),
        courses=db.query(func.count(Course.id)).scalar(),
        enrolments=db.query(func.count(Enrollment.id)).scalar(),
        materials=MaterialCounts(total=total, published=published, recordings=recordings, storage_bytes=int(storage), by_status=statuses),
        processing=ProcessingCounts(queued=jobs.get("queued", 0), running=jobs.get("running", 0),
                                    failed_last_7_days=failed, oldest_queued_wait_seconds=wait),
    )
