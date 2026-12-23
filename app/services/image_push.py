"""Push a successful build's Docker image to a registry (#11).

A project names one image repository, with a user name and token for it
(app/models/image_target). A build of a Git tag is pushed as soon as it passes,
under its version; any other Docker build when the project's creator or a manager
asks. app/services/publishing runs it, app/services/registry does the talking.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import threading
from collections import defaultdict

from app.database import async_session
from app.models.image_target import ImageTarget
from app.models.task import Task
from app.services import publishing
from app.services.artifacts import OutputGone, stored_output
from app.services.docker_worker import docker_tag
from app.services.packwright_toml import built_config
from app.services.publishing import tag_built
from app.services.registry import Pushed, Registry, RegistryError, parse_image

logger = logging.getLogger(__name__)

publisher = publishing.Publisher("image_push")
# A registry has no "only if it is not there": two pushes to one repository go one
# after the other, or both would find a tag free, or move latest past each other.
_turns: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)


def suggested_tag(version: str | None, config: dict) -> str:
    """The build's version, as its image is tagged on the build host; for a tag build without one, the Git tag."""
    name = version or tag_built(config)
    return docker_tag(name) if name else ""


async def push_tag_build(task_id: str) -> None:
    """After a build: push its image if it is a passed build of a tag and its project wants that. Never raises."""
    try:
        found = await publishing.passed_tag_build(task_id, ImageTarget, "Image not pushed")
        if found and found[1].get("docker_enabled"):
            start(task_id, suggested_tag(found[0].version, found[1]), "a tag build")
    except Exception:
        logger.exception("The image of build %s was not pushed", task_id)


def start(task_id: str, tag: str, by: str) -> None:
    """Push in the background."""
    async def work() -> tuple[dict, str]:
        address, pushed = await _push(task_id, tag)
        name = f"{address.removeprefix('http://')}:{tag}"
        line = f"{'The registry already has this image' if pushed.already else 'Pushed the image'}: {name}"
        if pushed.latest:
            line += ", also as latest"
        elif pushed.latest_note:
            line += f"; latest was left alone: {pushed.latest_note}"
        return (
            {"image": name, "digest": pushed.digest, "latest": pushed.latest, "latest_note": pushed.latest_note},
            line,
        )

    publisher.start(task_id, tag, by, work, f"The image was not pushed as {tag}")


async def _push(task_id: str, tag: str) -> tuple[str, Pushed]:
    async with async_session() as db:
        task = await db.get(Task, task_id)
        target = await db.get(ImageTarget, task.project_id) if task and task.project_id else None
    if task is None or target is None:
        raise RegistryError("The project has no registry to push to")
    token = publishing.stored_token(target)
    config = built_config(task.effective_config, task.config) or {}
    try:
        output = stored_output(task)
    except OutputGone as error:
        raise RegistryError(str(error)) from error
    repository = parse_image(target.image)
    # A branch build pushed by hand is not a release, whatever it is called.
    latest = target.latest and tag_built(config) is not None

    def work() -> Pushed:
        folder = publishing.scratch() / f"{task_id}-image"
        shutil.rmtree(folder, ignore_errors=True)
        folder.mkdir(parents=True)
        try:
            with _turns[repository.address], Registry(repository, target.username, token, publishing.stop) as registry:
                return registry.push(output.path, tag, folder, latest=latest)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    return repository.address, await asyncio.to_thread(work)
