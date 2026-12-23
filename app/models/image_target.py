"""Where a project pushes the Docker images of its builds: one image repository in one registry.

The token can write there, so it belongs to this project alone, is stored
encrypted like a Git token and is never sent back to the browser.
"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ImageTarget(Base):
    __tablename__ = "image_targets"

    # One per project; deleting the project deletes it.
    project_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("projects.id", ondelete="CASCADE", name="fk_image_targets_project_id"),
        primary_key=True, autoincrement=False,
    )
    # registry.example.com/team/app: no tag, and http:// in front only for a registry without TLS.
    image: Mapped[str] = mapped_column(String(500), nullable=False)
    username: Mapped[str] = mapped_column(String(255), nullable=False)
    token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    token_hint: Mapped[str | None] = mapped_column(String(8), nullable=True)
    # Push the image of a build of a tag as soon as it passes.
    on_tag: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Move the tag latest along with a release that is the newest one.
    latest: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str] = mapped_column(String(100), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
