"""Request and response bodies for publishing builds to a release.

The token goes in, never out: responses carry `token_hint` only.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ReleaseTargetIn(BaseModel):
    kind: Literal["github", "gitea"]
    url: str = Field(max_length=500)
    # Left out: the stored one stays.
    token: str | None = Field(default=None, min_length=1, max_length=1000)
    on_tag: bool = True
    draft: bool = True


class ReleaseTargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    kind: Literal["github", "gitea"]
    url: str
    token_hint: str | None
    on_tag: bool
    draft: bool
    created_by: str
    updated_at: datetime


class ReleaseCheck(BaseModel):
    ok: bool
    error: str | None = None


class PublishRequest(BaseModel):
    tag: str = Field(max_length=200)


class ReleaseOutcome(BaseModel):
    """The last attempt to publish a build."""

    ok: bool
    tag: str
    by: str
    at: datetime
    repository: str | None = None
    url: str | None = None
    draft: bool | None = None
    files: list[str] = []
    error: str | None = None


class BuildRelease(BaseModel):
    # Null: the build's project publishes nowhere.
    repository: str | None = None
    can_publish: bool = False
    publishing: bool = False
    suggested_tag: str = ""
    last: ReleaseOutcome | None = None
