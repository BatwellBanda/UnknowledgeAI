"""Add account suspension for administrators.

Revision ID: b6e4f2a9c815
Revises: a3d9e6f1c204
"""
from alembic import op
import sqlalchemy as sa

revision = "b6e4f2a9c815"
down_revision = "a3d9e6f1c204"
branch_labels = None
depends_on = None


def upgrade():
    # Existing accounts stay active.
    op.add_column("users", sa.Column("is_active", sa.Boolean(), server_default=sa.true(), nullable=False))
    op.add_column("users", sa.Column("suspended_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_column("users", "suspended_at")
    op.drop_column("users", "is_active")
