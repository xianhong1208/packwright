"""add image_targets

The registry a project pushes its Docker images to (#11,
app/services/image_push). A new table only; existing data is untouched.

Revision ID: c4e8a1d7f3b6
Revises: b9d2f6a4c8e1
Create Date: 2026-12-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c4e8a1d7f3b6"
down_revision: Union[str, Sequence[str], None] = "b9d2f6a4c8e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "image_targets",
        sa.Column(
            "project_id", sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE", name="fk_image_targets_project_id"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("image", sa.String(length=500), nullable=False),
        sa.Column("username", sa.String(length=255), nullable=False),
        sa.Column("token_encrypted", sa.Text(), nullable=False),
        sa.Column("token_hint", sa.String(length=8), nullable=True),
        sa.Column("on_tag", sa.Boolean(), nullable=False),
        sa.Column("latest", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("image_targets")
