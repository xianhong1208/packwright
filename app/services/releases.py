"""Publish a successful build's files to a GitHub or Gitea release (#10).

A project names one repository and a token for it (app/models/release_target).
A build of a Git tag is published to that tag's release as soon as it passes;
any other build when the project's creator or a manager asks, under a tag they
confirm. The files are the download (an archive, or a Docker build's exported
image), its SHA-256 and the SBOM.

Publishing runs after the build and outside its slot, and never changes the
build's status: a release that failed is recorded on the build and can be tried
again. Which builds are being published is kept in memory only, so a restart
cannot leave one "publishing" for ever.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tarfile
import threading
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

from app.config import get_settings
from app.database import async_session
from app.models.project import Project
from app.models.release_target import ReleaseTarget
from app.models.task import Task
from app.schemas.task import TaskStatus
from app.services import artifact_retention, build_records
from app.services.artifacts import OutputGone, StoredOutput, stored_output
from app.services.crypto import DecryptionError, decrypt_secret
from app.services.forge import Forge, Published, ReleaseError, parse_repository
from app.services.packwright_toml import built_config
from app.services.task_manager import task_manager

logger = logging.getLogger(__name__)

RESULT_KEY = "release"

publishing: set[str] = set()
_jobs: set[asyncio.Task[None]] = set()
_stop = threading.Event()
# Two builds for one release (say, two architectures of one tag) go one after the
# other: together, both would find no release and each create its own.
_turns: defaultdict[tuple[str, str], threading.Lock] = defaultdict(threading.Lock)

# What git accepts as a tag name (git check-ref-format), less what no release needs.
_TAG = re.compile(r"(?!-)(?!.*(\.\.|//|/\.|\.lock(/|$)|@\{))[^\x00-\x20\x7f~^:?*\[\\]{1,200}(?<![./])")


def check_tag(tag: str) -> str:
    tag = tag.strip()
    if tag == "@" or tag.startswith((".", "/")) or not _TAG.fullmatch(tag):
        raise ReleaseError(f"{tag!r} cannot be a tag name" if tag else "Enter the tag to publish under")
    return tag


def _same_repository(a: str, b: str) -> bool:
    def key(url: str) -> str:
        return url.strip().lower().split("://", 1)[-1].rsplit("@", 1)[-1].removesuffix("/").removesuffix(".git")

    return bool(a) and key(a) == key(b)


def tag_built(config: dict) -> str | None:
    """The Git tag a build was made from."""
    if config.get("source_type") == "git" and config.get("git_ref_type") == "tag":
        return config.get("git_ref") or None
    return None


async def publish_tag_build(task_id: str) -> None:
    """After a build: publish it if it is a passed build of a tag and its project wants that. Never raises."""
    try:
        async with async_session() as db:
            task = await db.get(Task, task_id)
            if task is None or task.project_id is None or task.status != TaskStatus.COMPLETED:
                return
            target = await db.get(ReleaseTarget, task.project_id)
            config = built_config(task.effective_config, task.config) or {}
            tag = tag_built(config)
            if target is None or not target.on_tag or tag is None:
                return
            project = await db.get(Project, task.project_id)
        # Anyone who may build can point one build at another repository; that
        # must not go out under the project's name.
        if not _same_repository(config.get("git_url", ""), (project.config or {}).get("git_url", "")):
            await task_manager.append_log(task_id, "Not published: this build is not of the project's own repository")
            return
        start(task_id, tag, "a tag build")
    except Exception:
        logger.exception("Build %s was not published", task_id)


def start(task_id: str, tag: str, by: str) -> None:
    """Publish in the background. The output is protected from the clean-up from here on."""
    if task_id in publishing:
        raise ReleaseError("This build is already being published")
    publishing.add(task_id)
    artifact_retention.downloading[task_id] += 1
    job = asyncio.create_task(_run(task_id, tag, by), name=f"publish-{task_id}")
    _jobs.add(job)
    job.add_done_callback(_jobs.discard)


async def _run(task_id: str, tag: str, by: str) -> None:
    outcome: dict = {"tag": tag, "by": by, "ok": False, "url": None, "draft": None, "files": [], "error": None}
    try:
        outcome["repository"], published, outcome["files"] = await _publish(task_id, tag)
        outcome |= {"ok": True, "url": published.url, "draft": published.draft}
        line = f"Published to {'the draft release' if published.draft else 'the release'} {tag}: {published.url}"
    except ReleaseError as error:
        outcome["error"] = str(error)
        line = f"⚠ Not published to the release {tag}: {error}"
    except Exception as error:
        logger.exception("Publishing build %s failed", task_id)
        outcome["error"] = f"{type(error).__name__}: {error}"[:300]
        line = f"⚠ Not published to the release {tag}: {outcome['error']}"
    try:
        outcome["at"] = datetime.now(timezone.utc).isoformat()
        await _record(task_id, outcome)
        await task_manager.append_log(task_id, line)
    except Exception:
        logger.exception("The outcome of publishing build %s was not saved: %s", task_id, line)
    finally:
        artifact_retention.downloading.subtract([task_id])
        publishing.discard(task_id)


async def _publish(task_id: str, tag: str) -> tuple[str, Published, list[str]]:
    async with async_session() as db:
        task = await db.get(Task, task_id)
        target = await db.get(ReleaseTarget, task.project_id) if task and task.project_id else None
    if task is None or target is None:
        raise ReleaseError("The project has no repository to publish to")
    try:
        token = decrypt_secret(target.token_encrypted)
    except DecryptionError as error:
        raise ReleaseError(
            "The stored token could not be decrypted (SETTINGS_ENCRYPTION_KEY changed); enter it again"
        ) from error
    config = built_config(task.effective_config, task.config) or {}
    try:
        output = stored_output(task)
    except OutputGone as error:
        raise ReleaseError(str(error)) from error
    repository = parse_repository(target.kind, target.url)
    # Only the source repository has the commit.
    commit = task.commit_sha if _same_repository(config.get("git_url", ""), target.url) else None

    def work() -> tuple[Published, list[str]]:
        folder = _scratch() / task_id
        try:
            files = _pack(output, task_id, folder)
            with _turns[repository.url.lower(), tag], Forge(repository, token, _stop) as forge:
                return forge.publish(tag, files, draft=target.draft, commit=commit), [f.name for f in files]
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    published, names = await asyncio.to_thread(work)
    return repository.url, published, names


def _scratch() -> Path:
    # Beside the outputs, for the space; the sweeps skip names that start with a dot.
    return Path(get_settings().git_workspace_dir).resolve() / ".releases"


def _pack(output: StoredOutput, task_id: str, folder: Path) -> list[Path]:
    """The files to attach, named after the build so that several builds fit in one release."""
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    archive = folder / f"{output.name}.tar.gz"
    records = build_records.existing(task_id)
    if output.path.is_file():
        archive.symlink_to(output.path.resolve())
    else:
        with tarfile.open(archive, "w:gz", compresslevel=6) as tar:
            tar.add(output.path, arcname=output.arcname)
            for record in records:
                tar.add(record, arcname=record.name)
    sums = folder / f"{archive.name}.sha256"
    sums.write_text(build_records.sums_line(build_records.sha256_file(archive), archive.name), encoding="utf-8")
    files = [archive, sums]
    for record in records:
        if record.name == build_records.SBOM:
            files.append(folder / f"{output.name}.{build_records.SBOM}")
            shutil.copyfile(record, files[-1])
    return files


async def _record(task_id: str, outcome: dict) -> None:
    async with async_session() as db:
        # In memory for a while after a build, and then only in the database.
        await task_manager.merge_result(task_id, {RESULT_KEY: outcome}, db)
        task = await db.get(Task, task_id, populate_existing=True)
        if task is not None and (task.result or {}).get(RESULT_KEY) != outcome:
            task.result = {**(task.result or {}), RESULT_KEY: outcome}
            await db.commit()


def clear_scratch() -> None:
    """Remove archives a stopped server left half packed."""
    shutil.rmtree(_scratch(), ignore_errors=True)


async def shutdown() -> None:
    """Stop uploads; each takes back what it had added."""
    _stop.set()
    if _jobs:
        await asyncio.wait(_jobs, timeout=20)
