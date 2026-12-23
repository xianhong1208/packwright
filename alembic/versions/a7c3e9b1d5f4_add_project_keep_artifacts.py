"""add projects.keep_artifacts

How many artifacts of its successful builds a project keeps (#8,
app/services/artifact_retention). NULL, which every existing project gets, follows
ARTIFACTS_KEEP_PER_PROJECT; 0 keeps them by age instead.

Revision ID: a7c3e9b1d5f4
Revises: f1c5a8e3d7b2
Create Date: 2026-12-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "a7c3e9b1d5f4"
down_revision: Union[str, Sequence[str], None] = "f1c5a8e3d7b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("keep_artifacts", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("keep_artifacts")
