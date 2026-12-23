"""Publishing builds to a GitHub or Gitea release (app/services/releases).

Everyone who may build sees where a project publishes; its creator and holders of
project:manage set it, and publish a build by hand. API tokens reach none of this.
"""

import asyncio
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_client_ip
from app.database import get_db
from app.models.project import Project
from app.models.release_target import ReleaseTarget
from app.models.task import Task
from app.schemas.release import BuildRelease, PublishRequest, ReleaseCheck, ReleaseTargetIn, ReleaseTargetOut
from app.schemas.task import TaskStatus
from app.services import releases
from app.services.artifacts import OutputGone, stored_output
from app.services.audit import AuditAction, AuditStatus, ResourceType, log_action
from app.services.crypto import DecryptionError, decrypt_secret, encrypt_secret
from app.services.forge import Forge, ReleaseError, Repository, parse_repository
from app.services.git_credentials import token_hint
from app.services.packwright_toml import built_config
from app.services.permission import (
    CurrentUser,
    PermissionCode,
    get_current_user,
    require_any_permission,
    require_permission,
)
from app.services.projects import may_change

router = APIRouter(prefix="/api", tags=["releases"])

DB = Annotated[AsyncSession, Depends(get_db)]
AuthUser = Annotated[CurrentUser, Depends(get_current_user)]
CanBuild = Depends(require_permission(PermissionCode.TASK_CREATE))
CanSeeBuilds = Depends(require_any_permission(PermissionCode.HISTORY_VIEW_OWN, PermissionCode.HISTORY_VIEW_ALL))


async def _project(db: AsyncSession, project_id: int, user: CurrentUser, *, change: bool) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if change and not may_change(project, user):
        raise HTTPException(
            status_code=403, detail="Only whoever created this project, or a project manager, may change where it publishes"
        )
    return project


async def _audit(db: AsyncSession, action: AuditAction, resource: ResourceType, resource_id: int | str,
                 user: CurrentUser, request: Request, **details) -> None:
    await log_action(db, action, resource, AuditStatus.SUCCESS, resource_id=resource_id, actor_id=user.id,
                     actor_name=user.username, ip_address=get_client_ip(request),
                     user_agent=request.headers.get("user-agent"), details=details)


def _parsed(kind: str, url: str) -> Repository:
    try:
        return parse_repository(kind, url)
    except ReleaseError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.get("/projects/{project_id}/release-target", response_model=ReleaseTargetOut | None)
async def get_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ReleaseTarget | None:
    await _project(db, project_id, user, change=False)
    return await db.get(ReleaseTarget, project_id)


@router.put("/projects/{project_id}/release-target", response_model=ReleaseTargetOut)
async def set_target(
    project_id: int, body: ReleaseTargetIn, db: DB, user: AuthUser, request: Request, _: None = CanBuild,
) -> ReleaseTarget:
    await _project(db, project_id, user, change=True)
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
    await _audit(db, AuditAction.RELEASE_TARGET_SET, ResourceType.RELEASE_TARGET, project_id, user, request,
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
    await _project(db, project_id, user, change=True)
    row = await _target(db, project_id)
    url = row.url
    await db.delete(row)
    await db.commit()
    await _audit(db, AuditAction.RELEASE_TARGET_DELETE, ResourceType.RELEASE_TARGET, project_id, user, request, url=url)


@router.post("/projects/{project_id}/release-target/check", response_model=ReleaseCheck)
async def check_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ReleaseCheck:
    """Ask the server whether the stored token reaches the repository."""
    await _project(db, project_id, user, change=True)
    row = await _target(db, project_id)

    def ask() -> None:
        with Forge(parse_repository(row.kind, row.url), decrypt_secret(row.token_encrypted)) as forge:
            forge.check()

    try:
        await asyncio.to_thread(ask)
    except ReleaseError as error:
        return ReleaseCheck(ok=False, error=str(error))
    except DecryptionError:
        return ReleaseCheck(ok=False, error="The stored token could not be decrypted; enter it again")
    return ReleaseCheck(ok=True)


async def _build(db: AsyncSession, task_id: str, user: CurrentUser) -> tuple[Task, Project | None]:
    task = await db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if not user.has_permission(PermissionCode.HISTORY_VIEW_ALL) and task.user_name != user.username:
        raise HTTPException(status_code=403, detail="Access denied")
    return task, await db.get(Project, task.project_id) if task.project_id else None


@router.get("/history/{task_id}/release", response_model=BuildRelease)
async def get_build_release(task_id: str, db: DB, user: AuthUser, _: None = CanSeeBuilds) -> BuildRelease:
    """Where this build was or can be published."""
    # Before the row is read: the other way round, one that ends in between is
    # neither being published nor has an outcome, and the page stops asking.
    publishing = task_id in releases.publishing
    task, project = await _build(db, task_id, user)
    target = await db.get(ReleaseTarget, project.id) if project else None
    config = built_config(task.effective_config, task.config) or {}
    return BuildRelease(
        repository=target.url if target else None,
        can_publish=bool(target and task.status == TaskStatus.COMPLETED and may_change(project, user)),
        publishing=publishing,
        suggested_tag=releases.tag_built(config) or task.version or "",
        last=(task.result or {}).get(releases.RESULT_KEY),
    )


@router.post("/history/{task_id}/release", response_model=BuildRelease, status_code=202)
async def publish_build(
    task_id: str, body: PublishRequest, db: DB, user: AuthUser, request: Request, _: None = CanSeeBuilds,
) -> BuildRelease:
    """Start publishing a build under a tag. How it went is in the build's release afterwards."""
    task, project = await _build(db, task_id, user)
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
    except ReleaseError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await _audit(db, AuditAction.RELEASE_PUBLISH, ResourceType.TASK, task_id, user, request, tag=tag)
    return await get_build_release(task_id, db, user)
