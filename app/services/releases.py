"""Publish a successful build's files to a GitHub or Gitea release (#10).

A project names one repository and a token for it (app/models/release_target).
A build of a Git tag is published to that tag's release as soon as it passes;
any other build when the project's creator or a manager asks, under a tag they
confirm. The files are the download (an archive, or a Docker build's exported
image), its SHA-256 and the SBOM. app/services/publishing runs it.
"""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
import tarfile
import threading
from collections import defaultdict
from pathlib import Path

from app.database import async_session
from app.models.release_target import ReleaseTarget
from app.models.task import Task
from app.services import build_records, publishing
from app.services.artifacts import OutputGone, StoredOutput, stored_output
from app.services.forge import Forge, Published, ReleaseError, parse_repository
from app.services.packwright_toml import built_config
from app.services.publishing import same_repository, tag_built

logger = logging.getLogger(__name__)

publisher = publishing.Publisher("release")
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


async def publish_tag_build(task_id: str) -> None:
    """After a build: publish it if it is a passed build of a tag and its project wants that. Never raises."""
    try:
        found = await publishing.passed_tag_build(task_id, ReleaseTarget, "Not published")
        if found:
            start(task_id, tag_built(found[1]) or "", "a tag build")
    except Exception:
        logger.exception("Build %s was not published", task_id)


def start(task_id: str, tag: str, by: str) -> None:
    """Publish in the background."""
    async def work() -> tuple[dict, str]:
        repository, published, files = await _publish(task_id, tag)
        return (
            {"repository": repository, "url": published.url, "draft": published.draft, "files": files},
            f"Published to {'the draft release' if published.draft else 'the release'} {tag}: {published.url}",
        )

    publisher.start(task_id, tag, by, work, f"Not published to the release {tag}")


async def _publish(task_id: str, tag: str) -> tuple[str, Published, list[str]]:
    async with async_session() as db:
        task = await db.get(Task, task_id)
        target = await db.get(ReleaseTarget, task.project_id) if task and task.project_id else None
    if task is None or target is None:
        raise ReleaseError("The project has no repository to publish to")
    token = publishing.stored_token(target)
    config = built_config(task.effective_config, task.config) or {}
    try:
        output = stored_output(task)
    except OutputGone as error:
        raise ReleaseError(str(error)) from error
    repository = parse_repository(target.kind, target.url)
    # Only the source repository has the commit.
    commit = task.commit_sha if same_repository(config.get("git_url", ""), target.url) else None

    def work() -> tuple[Published, list[str]]:
        folder = publishing.scratch() / task_id
        try:
            files = _pack(output, task_id, folder)
            with _turns[repository.url.lower(), tag], Forge(repository, token, publishing.stop) as forge:
                return forge.publish(tag, files, draft=target.draft, commit=commit), [f.name for f in files]
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    published, names = await asyncio.to_thread(work)
    return repository.url, published, names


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
