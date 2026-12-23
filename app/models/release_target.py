"""Where a project publishes the files of its builds: one GitHub or Gitea repository.

The token can write to that repository, so it belongs to this project alone, is
stored encrypted like a Git token and is never sent back to the browser.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ReleaseTarget(Base):
    __tablename__ = "release_targets"

    # One per project; deleting the project deletes it.
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE", name="fk_release_targets_project_id"),
        primary_key=True, autoincrement=False,
    )
    # github | gitea
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    token_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Publish a build of a tag as soon as it passes.
    on_tag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Leave a release created by Packwright as a draft, for a person to publish.
    draft: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
