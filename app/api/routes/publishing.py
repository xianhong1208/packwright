"""What the routes for releases and for image registries share: who may do what, and the audit log."""

from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.auth import get_client_ip
from app.database import get_db
from app.models.project import Project
from app.models.task import Task
from app.services.audit import AuditAction, AuditStatus, ResourceType, log_action
from app.services.permission import (
    CurrentUser,
    PermissionCode,
    get_current_user,
    require_any_permission,
    require_permission,
)
from app.services.projects import may_change

DB = Annotated[AsyncSession, Depends(get_db)]
AuthUser = Annotated[CurrentUser, Depends(get_current_user)]
CanBuild = Depends(require_permission(PermissionCode.TASK_CREATE))
CanSeeBuilds = Depends(require_any_permission(PermissionCode.HISTORY_VIEW_OWN, PermissionCode.HISTORY_VIEW_ALL))


async def project_for(db: AsyncSession, project_id: int, user: CurrentUser, *, change: bool) -> Project:
    project = await db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found")
    if change and not may_change(project, user):
        raise HTTPException(
            status_code=403, detail="Only whoever created this project, or a project manager, may change where it publishes"
        )
    return project


async def build_for(db: AsyncSession, task_id: str, user: CurrentUser) -> tuple[Task, Project | None]:
    task = await db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    if not user.has_permission(PermissionCode.HISTORY_VIEW_ALL) and task.user_name != user.username:
        raise HTTPException(status_code=403, detail="Access denied")
    return task, await db.get(Project, task.project_id) if task.project_id else None


async def audit(db: AsyncSession, action: AuditAction, resource: ResourceType, resource_id: int | str,
                user: CurrentUser, request: Request, **details) -> None:
    await log_action(db, action, resource, AuditStatus.SUCCESS, resource_id=resource_id, actor_id=user.id,
                     actor_name=user.username, ip_address=get_client_ip(request),
                     user_agent=request.headers.get("user-agent"), details=details)
