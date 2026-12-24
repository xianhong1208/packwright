"""add release_targets

The GitHub or Gitea repository a project publishes its builds to (#10,
app/services/releases). A new table only; existing data is untouched.

Revision ID: b9d2f6a4c8e1
Revises: a7c3e9b1d5f4
Create Date: 2026-12-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "b9d2f6a4c8e1"
down_revision: Union[str, Sequence[str], None] = "a7c3e9b1d5f4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "release_targets",
        sa.Column(
            "project_id", sa.Integer(),
            sa.ForeignKey("projects.id", ondelete="CASCADE", name="fk_release_targets_project_id"),
            primary_key=True, autoincrement=False,
        ),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("url", sa.String(length=500), nullable=False),
        sa.Column("token_encrypted", sa.Text(), nullable=False),
        sa.Column("token_hint", sa.String(length=8), nullable=True),
        sa.Column("on_tag", sa.Boolean(), nullable=False),
        sa.Column("draft", sa.Boolean(), nullable=False),
        sa.Column("created_by", sa.String(length=100), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("release_targets")
