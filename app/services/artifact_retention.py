"""Keep the last N artifacts of each project (#8).

A project's successful builds keep their output by count, not by age: the newest
N that still have one stay downloadable however old they are, and the rest go.
By age alone, a project built twice a year had nothing to download a week after
each build, while one built on every push filled the disk within that week.

The count applies to the artifact itself: the exported image of a Docker build,
the workspace that holds the output of any other. Everything else (failed builds,
builds filed under no project, a Docker build's leftover workspace, directories
nobody knows) keeps the age rules of workspace_cleanup.
"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from pathlib import Path

from sqlalchemy import select

from app.config import get_settings
from app.database import async_session
from app.models.project import Project
from app.models.task import Task
from app.schemas.task import TaskStatus
from app.services.packwright_toml import built_config

logger = logging.getLogger(__name__)

_EXPORT_SUFFIX = ".tar.gz"

# Builds whose output is being packed for a download right now. The files are read
# as they are sent, so removing them would cut the download short.
downloading: Counter[str] = Counter()


def _on_disk() -> tuple[dict[str, Path], dict[str, Path]]:
    """What is stored, by task id: (workspaces, exported images)."""
    settings = get_settings()
    root, images = Path(settings.git_workspace_dir).resolve(), Path(settings.docker_images_dir)
    workspaces = {
        p.name: p for p in (root.iterdir() if root.is_dir() else ())
        if not p.name.startswith(".") and p.is_dir() and not p.is_symlink()
    }
    exports = {
        p.name.removesuffix(_EXPORT_SUFFIX): p for p in (images.iterdir() if images.is_dir() else ())
        if p.name.endswith(_EXPORT_SUFFIX) and p.is_file() and not p.is_symlink()
    }
    return workspaces, exports


async def verdicts(project_id: int | None = None) -> dict[Path, bool]:
    """Path of each stored artifact that a project's count decides on -> keep it?

    A path that is not in the answer is not for the count to decide.
    """
    workspaces, exports = await asyncio.to_thread(_on_disk)
    default = get_settings().artifacts_keep_per_project
    query = (
        select(Task.task_id, Task.project_id, Task.config, Task.effective_config, Project.keep_artifacts)
        .join(Project, Project.id == Task.project_id)
        .where(Task.status == TaskStatus.COMPLETED, Task.task_id.in_(workspaces.keys() | exports.keys()))
        # As the project's page lists them.
        .order_by(Task.start_time.desc(), Task.task_id)
    )
    if project_id is not None:
        query = query.where(Task.project_id == project_id)
    async with async_session() as db:
        rows = (await db.execute(query)).all()

    seen: Counter[int] = Counter()
    keep: dict[Path, bool] = {}
    for row in rows:
        limit = default if row.keep_artifacts is None else row.keep_artifacts
        if limit <= 0:
            continue
        docker = (built_config(row.effective_config, row.config) or {}).get("docker_enabled")
        path = (exports if docker else workspaces).get(row.task_id)
        if path is None:
            continue
        seen[row.project_id] += 1
        keep[path] = seen[row.project_id] <= limit or bool(downloading[row.task_id])
    return keep


async def trim_project(project_id: int) -> int:
    """Remove the artifacts a project has beyond its count; how many went.

    Run after each of its builds: a project built on every push should not have to
    wait hours for the sweep.
    """
    from app.services import workspace_cleanup

    settings = get_settings()
    images = Path(settings.docker_images_dir)
    removed = 0
    for path, keep in (await verdicts(project_id)).items():
        is_image = path.parent == images
        enabled = settings.docker_images_cleanup_enabled if is_image else settings.workspace_cleanup_enabled
        if keep or not enabled:
            continue
        if is_image:
            await asyncio.to_thread(path.unlink, missing_ok=True)
            removed += 1
        elif await asyncio.to_thread(workspace_cleanup.delete_one_workspace, path.name):
            removed += 1
    return removed
