"""Publishing builds to a GitHub or Gitea release (app/services/releases).

Everyone who may build sees where a project publishes; its creator and holders of
project:manage set it, and publish a build by hand. API tokens reach none of this.
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.publishing import DB, AuthUser, CanBuild, CanSeeBuilds, audit, build_for, project_for
from app.models.release_target import ReleaseTarget
from app.schemas.release import BuildRelease, PublishRequest, ReleaseCheck, ReleaseTargetIn, ReleaseTargetOut
from app.schemas.task import TaskStatus
from app.services import releases
from app.services.artifacts import OutputGone, stored_output
from app.services.audit import AuditAction, ResourceType
from app.services.crypto import encrypt_secret
from app.services.forge import Forge, ReleaseError, Repository, parse_repository
from app.services.git_credentials import token_hint
from app.services.packwright_toml import built_config
from app.services.projects import may_change
from app.services.publishing import PublishError, stored_token, tag_built

router = APIRouter(prefix="/api", tags=["releases"])


def _parsed(kind: str, url: str) -> Repository:
    try:
        return parse_repository(kind, url)
    except ReleaseError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/projects/{project_id}/release-target", response_model=ReleaseTargetOut | None)
async def get_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ReleaseTarget | None:
    await project_for(db, project_id, user, change=False)
    return await db.get(ReleaseTarget, project_id)


@router.put("/projects/{project_id}/release-target", response_model=ReleaseTargetOut)
async def set_target(
    project_id: int, body: ReleaseTargetIn, db: DB, user: AuthUser, request: Request, _: None = CanBuild,
) -> ReleaseTarget:
    await project_for(db, project_id, user, change=True)
    repository = _parsed(body.kind, body.url)
    token = (body.token or "").strip()
    row = await db.get(ReleaseTarget, project_id)
    if not token:
        if row is None:
            raise HTTPException(status_code=422, detail="Enter a token that can write to the repository")
        # Sending the stored token to another server would hand it over.
        if _parsed(row.kind, row.url).base != repository.base or row.kind != body.kind:
            raise HTTPException(status_code=422, detail="This is another server: enter a token for it")
    if row is None:
        row = ReleaseTarget(project_id=project_id, created_by=user.username)
        db.add(row)
    row.kind, row.url, row.on_tag, row.draft = body.kind, repository.url, body.on_tag, body.draft
    if token:
        row.token_encrypted, row.token_hint = encrypt_secret(token), token_hint(token)
    await db.commit()
    await audit(db, AuditAction.RELEASE_TARGET_SET, ResourceType.RELEASE_TARGET, project_id, user, request,
                 url=row.url, on_tag=row.on_tag, draft=row.draft, new_token=bool(token))
    await db.refresh(row)
    return row


async def _target(db: AsyncSession, project_id: int) -> ReleaseTarget:
    row = await db.get(ReleaseTarget, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This project has no repository to publish to")
    return row


@router.delete("/projects/{project_id}/release-target", status_code=204)
async def delete_target(project_id: int, db: DB, user: AuthUser, request: Request, _: None = CanBuild) -> None:
    await project_for(db, project_id, user, change=True)
    row = await _target(db, project_id)
    url = row.url
    await db.delete(row)
    await db.commit()
    await audit(db, AuditAction.RELEASE_TARGET_DELETE, ResourceType.RELEASE_TARGET, project_id, user, request, url=url)


@router.post("/projects/{project_id}/release-target/check", response_model=ReleaseCheck)
async def check_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ReleaseCheck:
    """Ask the server whether the stored token reaches the repository."""
    await project_for(db, project_id, user, change=True)
    row = await _target(db, project_id)

    def ask() -> None:
        with Forge(parse_repository(row.kind, row.url), stored_token(row)) as forge:
            forge.check()

    try:
        await asyncio.to_thread(ask)
    except PublishError as error:
        return ReleaseCheck(ok=False, error=str(error))
    return ReleaseCheck(ok=True)


@router.get("/history/{task_id}/release", response_model=BuildRelease)
async def get_build_release(task_id: str, db: DB, user: AuthUser, _: None = CanSeeBuilds) -> BuildRelease:
    """Where this build was or can be published."""
    # Before the row is read: the other way round, one that ends in between is
    # neither being published nor has an outcome, and the page stops asking.
    publishing = task_id in releases.publisher.running
    task, project = await build_for(db, task_id, user)
    target = await db.get(ReleaseTarget, project.id) if project else None
    config = built_config(task.effective_config, task.config) or {}
    return BuildRelease(
        repository=target.url if target else None,
        can_publish=bool(target and task.status == TaskStatus.COMPLETED and may_change(project, user)),
        publishing=publishing,
        suggested_tag=tag_built(config) or task.version or "",
        last=(task.result or {}).get(releases.publisher.key),
    )


@router.post("/history/{task_id}/release", response_model=BuildRelease, status_code=202)
async def publish_build(
    task_id: str, body: PublishRequest, db: DB, user: AuthUser, request: Request, _: None = CanSeeBuilds,
) -> BuildRelease:
    """Start publishing a build under a tag. How it went is in the build's release afterwards."""
    task, project = await build_for(db, task_id, user)
    if project is None or await db.get(ReleaseTarget, project.id) is None:
        raise HTTPException(status_code=409, detail="The build's project has no repository to publish to")
    if not may_change(project, user):
        raise HTTPException(
            status_code=403, detail="Only whoever created this project, or a project manager, may publish its builds"
        )
    if task.status != TaskStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="Only a build that passed can be published")
    try:
        stored_output(task)
        tag = releases.check_tag(body.tag)
    except OutputGone as gone:
        raise HTTPException(status_code=409, detail=str(gone)) from gone
    except ReleaseError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        releases.start(task_id, tag, user.username)
    except PublishError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await audit(db, AuditAction.RELEASE_PUBLISH, ResourceType.TASK, task_id, user, request, tag=tag)
    return await get_build_release(task_id, db, user)
