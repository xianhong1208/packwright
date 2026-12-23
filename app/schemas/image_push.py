"""Request and response bodies for pushing images to a registry.

The token goes in, never out: responses carry `token_hint` only.
"""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class ImageTargetIn(BaseModel):
    image: str = Field(max_length=500)
    username: str = Field(min_length=1, max_length=255, pattern=r"^[^:\x00-\x1f]+$")
    # Left out: the stored one stays. Longer than a Git token: some registries hand out signed ones.
    token: str | None = Field(default=None, min_length=1, max_length=5000)
    on_tag: bool = True
    latest: bool = False


class ImageTargetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    image: str
    username: str
    token_hint: str | None
    on_tag: bool
    latest: bool
    created_by: str
    updated_at: datetime


class PushRequest(BaseModel):
    tag: str = Field(max_length=200)


class PushOutcome(BaseModel):
    """The last attempt to push a build's image."""

    ok: bool
    tag: str
    by: str
    at: datetime
    # With its tag, as `docker pull` takes it.
    image: str | None = None
    digest: str | None = None
    latest: bool = False
    # Why latest was left alone.
    latest_note: str | None = None
    error: str | None = None


class BuildImage(BaseModel):
    # Null: the build made no image, or its project pushes nowhere.
    image: str | None = None
    can_push: bool = False
    pushing: bool = False
    suggested_tag: str = ""
    last: PushOutcome | None = None
