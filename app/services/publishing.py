"""What publishing a build's files (releases) and pushing its image (image_push) share.

Both run after the build and outside its slot, and never change the build's
status: an attempt that failed is recorded on the build and can be repeated.
Which builds are being published is kept in memory only, so a restart cannot
leave one "publishing" for ever.
"""

from __future__ import annotations

import asyncio
import io
import logging
import shutil
import threading
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import get_settings
from app.database import async_session
from app.models.project import Project
from app.models.task import Task
from app.schemas.task import TaskStatus
from app.services import artifact_retention
from app.services.crypto import DecryptionError, decrypt_secret
from app.services.packwright_toml import built_config
from app.services.task_manager import task_manager

logger = logging.getLogger(__name__)

# Set at shutdown: whatever is being uploaded stops.
stop = threading.Event()
_jobs: set[asyncio.Task[None]] = set()
# A release and an image of one build can end at the same moment, and both write its result.
_recording = asyncio.Lock()


class PublishError(Exception):
    """It could not be published; the message says why, for the person who set it up."""


class Upload(io.BufferedReader):
    """A file that stops being read once ``stop`` is set, so a shutdown does not wait for it."""

    def __init__(self, path: Path, stop: threading.Event) -> None:
        super().__init__(io.FileIO(path))
        self._stop = stop

    def read(self, size: int | None = -1, /) -> bytes:
        if self._stop.is_set():
            raise PublishError("Packwright was stopped during the upload")
        return super().read(-1 if size is None else size)


class Publisher:
    """One way of publishing; its last outcome is in the build's result under ``key``."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.running: set[str] = set()

    def start(self, task_id: str, tag: str, by: str, work: Callable[[], Awaitable[tuple[dict, str]]], failed: str) -> None:
        """Do ``work`` in the background: it gives what to record and a line for the build's log.

        The output is protected from the clean-up from here on.
        """
        if task_id in self.running:
            raise PublishError("This build is already being published")
        self.running.add(task_id)
        artifact_retention.downloading[task_id] += 1
        job = asyncio.create_task(self._run(task_id, {"tag": tag, "by": by}, work, failed), name=f"{self.key}-{task_id}")
        _jobs.add(job)
        job.add_done_callback(_jobs.discard)

    async def _run(self, task_id: str, outcome: dict, work: Callable[[], Awaitable[tuple[dict, str]]], failed: str) -> None:
        try:
            details, line = await work()
            outcome |= {"ok": True, "error": None, **details}
        except Exception as error:
            if isinstance(error, PublishError):
                reason = str(error)
            else:
                logger.exception("Publishing build %s failed", task_id)
                reason = f"{type(error).__name__}: {error}"[:300]
            outcome |= {"ok": False, "error": reason}
            line = f"⚠ {failed}: {reason}"
        try:
            outcome["at"] = datetime.now(timezone.utc).isoformat()
            await self._record(task_id, outcome)
            await task_manager.append_log(task_id, line)
        except Exception:
            logger.exception("The outcome of publishing build %s was not saved: %s", task_id, line)
        finally:
            artifact_retention.downloading.subtract([task_id])
            self.running.discard(task_id)

    async def _record(self, task_id: str, outcome: dict) -> None:
        async with _recording, async_session() as db:
            # In memory for a while after a build, and then only in the database.
            await task_manager.merge_result(task_id, {self.key: outcome}, db)
            task = await db.get(Task, task_id, populate_existing=True)
            if task is not None and (task.result or {}).get(self.key) != outcome:
                task.result = {**(task.result or {}), self.key: outcome}
                await db.commit()


def same_repository(a: str, b: str) -> bool:
    def key(url: str) -> str:
        return url.strip().lower().split("://", 1)[-1].rsplit("@", 1)[-1].removesuffix("/").removesuffix(".git")

    return bool(a) and key(a) == key(b)


def tag_built(config: dict) -> str | None:
    """The Git tag a build was made from."""
    if config.get("source_type") == "git" and config.get("git_ref_type") == "tag":
        return config.get("git_ref") or None
    return None


async def passed_tag_build(task_id: str, target_model: type, skipped: str) -> tuple[Task, dict] | None:
    """The build and its settings, if it is a passed build of a tag and its project's target wants those published.

    Anyone who may build can point one build at another repository; that must not
    go out under the project's name, so it is not (``skipped`` starts the log line).
    """
    async with async_session() as db:
        task = await db.get(Task, task_id)
        if task is None or task.project_id is None or task.status != TaskStatus.COMPLETED:
            return None
        target: Any = await db.get(target_model, task.project_id)
        config = built_config(task.effective_config, task.config) or {}
        if target is None or not target.on_tag or tag_built(config) is None:
            return None
        project = await db.get(Project, task.project_id)
    if not same_repository(config.get("git_url", ""), (project.config or {}).get("git_url", "")):
        await task_manager.append_log(task_id, f"{skipped}: this build is not of the project's own repository")
        return None
    return task, config


def stored_token(target: Any) -> str:
    try:
        return decrypt_secret(target.token_encrypted)
    except DecryptionError as error:
        raise PublishError(
            "The stored token could not be decrypted (SETTINGS_ENCRYPTION_KEY changed); enter it again"
        ) from error


def scratch() -> Path:
    # Beside the outputs, for the space; the sweeps skip names that start with a dot.
    folder = Path(get_settings().git_workspace_dir).resolve() / ".releases"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)  # not for running builds to read
    return folder


def clear_scratch() -> None:
    """Remove what a stopped server left half packed."""
    shutil.rmtree(scratch(), ignore_errors=True)


async def shutdown() -> None:
    """Stop uploads; each takes back what it had added."""
    stop.set()
    if _jobs:
        await asyncio.wait(_jobs, timeout=20)
