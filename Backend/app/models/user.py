import uuid
from sqlalchemy import Boolean, Column, String, ForeignKey, DateTime, Integer, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import relationship
from database.connection import Base

class User(Base):
    __tablename__ = "users"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name = Column(String(150), nullable=False)
    email = Column(String(150), unique=True, nullable=False, index=True)
    hashed_password = Column(String(255), nullable=False)
    role_id = Column(UUID(as_uuid=True), ForeignKey("roles.id"), nullable=False)
    # Incremented on logout or password change to revoke all issued tokens.
    token_version = Column(Integer, nullable=False, default=0, server_default="0")
    # An admin can suspend an account: it cannot sign in, and its sessions are revoked. Its data is kept.
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    suspended_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    role = relationship("Role")
