"""Pushing a build's Docker image to a registry (app/services/image_push).

The rules are those of releases: everyone who may build sees where a project
pushes; its creator and holders of project:manage set it, and push an image by
hand. API tokens reach none of this.
"""

import asyncio

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.publishing import DB, AuthUser, CanBuild, CanSeeBuilds, audit, build_for, project_for
from app.models.image_target import ImageTarget
from app.schemas.image_push import BuildImage, ImageTargetIn, ImageTargetOut, PushRequest
from app.schemas.release import ReleaseCheck
from app.schemas.task import TaskStatus
from app.services import image_push
from app.services.artifacts import OutputGone, stored_output
from app.services.audit import AuditAction, ResourceType
from app.services.crypto import encrypt_secret
from app.services.git_credentials import token_hint
from app.services.packwright_toml import built_config
from app.services.projects import may_change
from app.services.publishing import PublishError, stored_token
from app.services.registry import Registry, RegistryError, check_tag, parse_image

router = APIRouter(prefix="/api", tags=["image registry"])


@router.get("/projects/{project_id}/image-target", response_model=ImageTargetOut | None)
async def get_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ImageTarget | None:
    await project_for(db, project_id, user, change=False)
    return await db.get(ImageTarget, project_id)


@router.put("/projects/{project_id}/image-target", response_model=ImageTargetOut)
async def set_target(
    project_id: int, body: ImageTargetIn, db: DB, user: AuthUser, request: Request, _: None = CanBuild,
) -> ImageTarget:
    await project_for(db, project_id, user, change=True)
    try:
        repository = parse_image(body.image)
    except RegistryError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    token = (body.token or "").strip()
    row = await db.get(ImageTarget, project_id)
    if not token:
        if row is None:
            raise HTTPException(status_code=422, detail="Enter a token that can push to the registry")
        # Sending the stored token to another server, or without TLS, would hand it over.
        if parse_image(row.image).base != repository.base:
            raise HTTPException(status_code=422, detail="This is another registry: enter a token for it")
    if row is None:
        row = ImageTarget(project_id=project_id, created_by=user.username)
        db.add(row)
    row.image, row.username = repository.address, body.username.strip()
    row.on_tag, row.latest = body.on_tag, body.latest
    if token:
        row.token_encrypted, row.token_hint = encrypt_secret(token), token_hint(token)
    await db.commit()
    await audit(db, AuditAction.IMAGE_TARGET_SET, ResourceType.IMAGE_TARGET, project_id, user, request,
                image=row.image, username=row.username, on_tag=row.on_tag, latest=row.latest, new_token=bool(token))
    await db.refresh(row)
    return row


async def _target(db: AsyncSession, project_id: int) -> ImageTarget:
    row = await db.get(ImageTarget, project_id)
    if row is None:
        raise HTTPException(status_code=404, detail="This project has no registry to push to")
    return row


@router.delete("/projects/{project_id}/image-target", status_code=204)
async def delete_target(project_id: int, db: DB, user: AuthUser, request: Request, _: None = CanBuild) -> None:
    await project_for(db, project_id, user, change=True)
    row = await _target(db, project_id)
    image = row.image
    await db.delete(row)
    await db.commit()
    await audit(db, AuditAction.IMAGE_TARGET_DELETE, ResourceType.IMAGE_TARGET, project_id, user, request, image=image)


@router.post("/projects/{project_id}/image-target/check", response_model=ReleaseCheck)
async def check_target(project_id: int, db: DB, user: AuthUser, _: None = CanBuild) -> ReleaseCheck:
    """Ask the registry whether the stored token may push to the repository."""
    await project_for(db, project_id, user, change=True)
    row = await _target(db, project_id)

    def ask() -> None:
        with Registry(parse_image(row.image), row.username, stored_token(row)) as registry:
            registry.check()

    try:
        await asyncio.to_thread(ask)
    except PublishError as error:
        return ReleaseCheck(ok=False, error=str(error))
    return ReleaseCheck(ok=True)


@router.get("/history/{task_id}/image", response_model=BuildImage)
async def get_build_image(task_id: str, db: DB, user: AuthUser, _: None = CanSeeBuilds) -> BuildImage:
    """Where this build's image was or can be pushed."""
    # Before the row is read, as in releases.get_build_release.
    pushing = task_id in image_push.publisher.running
    task, project = await build_for(db, task_id, user)
    config = built_config(task.effective_config, task.config) or {}
    target = await db.get(ImageTarget, project.id) if project and config.get("docker_enabled") else None
    return BuildImage(
        image=target.image.removeprefix("http://") if target else None,
        can_push=bool(target and task.status == TaskStatus.COMPLETED and may_change(project, user)),
        pushing=pushing,
        suggested_tag=image_push.suggested_tag(task.version, config),
        last=(task.result or {}).get(image_push.publisher.key),
    )


@router.post("/history/{task_id}/image", response_model=BuildImage, status_code=202)
async def push_image(
    task_id: str, body: PushRequest, db: DB, user: AuthUser, request: Request, _: None = CanSeeBuilds,
) -> BuildImage:
    """Start pushing a build's image under a tag. How it went is in the build's image afterwards."""
    task, project = await build_for(db, task_id, user)
    if not (built_config(task.effective_config, task.config) or {}).get("docker_enabled"):
        raise HTTPException(status_code=409, detail="This build made no Docker image")
    if project is None or await db.get(ImageTarget, project.id) is None:
        raise HTTPException(status_code=409, detail="The build's project has no registry to push to")
    if not may_change(project, user):
        raise HTTPException(
            status_code=403, detail="Only whoever created this project, or a project manager, may push its images"
        )
    if task.status != TaskStatus.COMPLETED:
        raise HTTPException(status_code=409, detail="Only the image of a build that passed can be pushed")
    try:
        stored_output(task)
        tag = check_tag(body.tag)
    except OutputGone as gone:
        raise HTTPException(status_code=409, detail=str(gone)) from gone
    except RegistryError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    try:
        image_push.start(task_id, tag, user.username)
    except PublishError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    await audit(db, AuditAction.IMAGE_PUSH, ResourceType.TASK, task_id, user, request, tag=tag)
    return await get_build_image(task_id, db, user)
