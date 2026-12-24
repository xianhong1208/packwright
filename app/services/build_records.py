"""The three files that say what a build produced: SHA256SUMS, manifest.json, sbom.cdx.json.

They live in BUILD_RECORDS_DIR/<task_id>/, not in the output: a frontend's output
is published as it is, and an SBOM in it would tell every visitor which versions
the site runs. The download adds them beside the output directory, and a build's
page serves them one by one. No sweep touches them, so what an old release was
made of can still be looked up after its output has expired.

SHA256SUMS lists the files inside the archive, not the archive: that one is
compressed while it is being downloaded, so it does not exist yet here. An
exported Docker image does, and is listed by the name it downloads as.

Writing them never fails a build. What went wrong, or is not covered, is in the
build log, on the build's page and in the files themselves.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit, urlunsplit

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.task import BuildConfig, FrontendBuildTool, PackMode, ProjectType, SourceType
from app.services import sbom
from app.services.build_env import build_environment
from app.services.paths import build_records_dir, docker_export_path, download_name, safe_join
from app.services.process_runner import is_cancelled, run_step
from app.services.task_manager import task_manager
from app.version import __version__

SUMS, MANIFEST, SBOM = "SHA256SUMS", "manifest.json", "sbom.cdx.json"
RecordName = Literal["SHA256SUMS", "manifest.json", "sbom.cdx.json"]
FILES = (SUMS, MANIFEST, SBOM)

# Working files, removed once the records are written.
_REPORT = "nuitka-report.xml"
_TOOLCHAIN = "toolchain-site-packages"
_SCAN = "syft.json"

SYFT_TIMEOUT = 900


def report_path(task_id: str) -> Path:
    """Where the Nuitka step leaves its compilation report for the SBOM."""
    folder = build_records_dir(task_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder / _REPORT


def note_toolchain(task_id: str, nuitka_python: str) -> None:
    """Remember which interpreter compiled: its own packages can end up in the binary."""
    report_path(task_id).with_name(_TOOLCHAIN).write_text(str(Path(nuitka_python).parent.parent), encoding="utf-8")


def existing(task_id: str) -> list[Path]:
    """The record files a build has; none for a build made before they existed."""
    folder = build_records_dir(task_id)
    return [folder / name for name in FILES if (folder / name).is_file()]


def discard(task_id: str) -> None:
    """Drop what a build that did not complete left behind."""
    shutil.rmtree(build_records_dir(task_id), ignore_errors=True)


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def sums_line(digest: str, name: str) -> str:
    """One `sha256sum -c` line. A name with a backslash or newline is escaped the
    way coreutils does it, or it could forge another line."""
    if "\\" in name or "\n" in name or "\r" in name:
        name = name.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
        return f"\\{digest}  {name}\n"
    return f"{digest}  {name}\n"


def output_files(output_dir: Path) -> list[Path]:
    """Every regular file the archive holds. Links are archived as links, so they
    have no content of their own to sum."""
    files = []
    for folder, _dirs, names in os.walk(output_dir):
        files.extend(p for n in names if (p := Path(folder) / n).is_file() and not p.is_symlink())
    return sorted(files)


def public_git_url(url: str) -> str:
    """The repository's address without a user or token someone typed into it."""
    parts = urlsplit(url)
    if not parts.scheme or "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


def _site_packages(venv: Path) -> list[Path]:
    return sorted(venv.glob("lib/python*/site-packages"))


def _collect(task_id: str, config: BuildConfig, output: Path | None, notes: list[str]) -> tuple[list, dict[str, str]]:
    """The application's own components, and the tools that made it."""
    project = Path(config.project_path)
    folder = build_records_dir(task_id)
    groups: list[list] = []
    tools: dict[str, str] = {}

    if config.project_type != ProjectType.FRONTEND_ONLY:
        report = folder / _REPORT
        if report.is_file():
            toolchain = folder / _TOOLCHAIN
            venvs = [project / ".venv"]
            if toolchain.is_file():
                venvs.append(Path(toolchain.read_text(encoding="utf-8")))
            compiled = sbom.compiled_components(report, [s for v in venvs for s in _site_packages(v)])
            groups.append(compiled.components)
            tools = {"nuitka": compiled.nuitka_version, "python": compiled.python_version}
        else:
            notes.append("Nuitka wrote no compilation report, so the packages compiled into the binary are not listed.")
        if config.pack_mode == PackMode.EXTERNAL and output is not None:
            groups.append(sbom.shipped_components(output))

    if config.project_type != ProjectType.BACKEND_ONLY:
        frontend = project / config.frontend_dir
        in_image = config.docker_enabled and config.project_type == ProjectType.FRONTEND_ONLY
        if in_image:
            lock = frontend / "package-lock.json"
            if config.frontend_build_tool == FrontendBuildTool.NPM and lock.is_file():
                groups.append(sbom.lockfile_components(lock))
            else:
                notes.append(
                    "The frontend was installed inside the Docker build and has no package-lock.json "
                    "to read, so its npm packages are not listed."
                )
        elif not (frontend / "package.json").is_file():
            notes.append("The frontend has no package.json, so its npm packages are not listed.")
        else:
            components, missing = sbom.node_components(frontend)
            groups.append(components)
            if missing:
                notes.append(f"Not found in node_modules, so not listed: {', '.join(missing[:20])}"
                             + (f" and {len(missing) - 20} more" if len(missing) > 20 else "") + ".")
    return sbom.merge(*groups), tools


async def _scan_image(task_id: str, image_id: str, notes: list[str]) -> list:
    """The image's packages, by Syft. By id: the tag may already be another build's."""
    if not shutil.which("syft"):
        notes.append("Syft is not installed on the build server, so the image's system packages are not listed.")
        return []
    target = build_records_dir(task_id) / _SCAN
    await task_manager.append_log(task_id, "Listing the image's packages with Syft...")
    result = await run_step(
        task_id,
        ["syft", "scan", f"docker:{image_id}", "-q", "-o", f"cyclonedx-json@{sbom.SPEC_VERSION}={target}"],
        cwd=target.parent, timeout=SYFT_TIMEOUT,
        env=build_environment({"SYFT_CHECK_FOR_APP_UPDATE": "false"}),
    )
    if not result.ok or not target.is_file():
        why = f"took longer than {SYFT_TIMEOUT // 60} minutes" if result.timed_out else "failed, see the build log"
        notes.append(f"Syft's scan of the image {why}, so its system packages are not listed.")
        return []
    return await asyncio.to_thread(sbom.image_components, target)


def _output_dir(config: BuildConfig) -> Path | None:
    """The directory the download packs, or None when that is the whole project."""
    project = Path(config.project_path)
    output = safe_join(project, config.output_dir or ("dist" if config.docker_enabled else ""))
    return output if output != project.resolve() and output.is_dir() else None


def _manifest(task_id: str, task, config: BuildConfig, when: str, tools: dict[str, str], notes: list[str]) -> dict:
    """What was built, from what and how. No setting's value that could be a secret
    (env files, Docker ENV, custom commands), and no path of the build server."""
    source: dict = {"type": config.source_type.value}
    if config.source_type == SourceType.GIT:
        source |= {"url": public_git_url(config.git_url), "ref": config.git_ref, "commit": task.commit_sha}
    build: dict = {"project_type": config.project_type.value, "docker": config.docker_enabled}
    if config.project_type != ProjectType.FRONTEND_ONLY:
        build |= {"pack_mode": config.pack_mode.value, "onefile": config.onefile, "entry_point": config.entry_point}
    if config.project_type != ProjectType.BACKEND_ONLY:
        build["frontend_tool"] = config.frontend_build_tool.value
    return {
        "schema": 1,
        "build_id": task_id,
        "project": task.project_name,
        "version": config.version or None,
        "built_at": when,
        "trigger": task.trigger,
        "source": source,
        "build": build,
        "tools": {"packwright": __version__, **{k: v for k, v in tools.items() if v}},
        "notes": notes,
    }


async def _write(task_id: str, config: BuildConfig, image_id: str | None) -> dict:
    task = await task_manager.get_task(task_id)
    folder = build_records_dir(task_id)
    folder.mkdir(parents=True, exist_ok=True)
    when = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    notes: list[str] = []
    output = _output_dir(config)

    components, tools = await asyncio.to_thread(_collect, task_id, config, output, notes)
    if config.docker_enabled:
        if image_id:
            components = sbom.merge(components, await _scan_image(task_id, image_id, notes))
        else:
            notes.append("The image was not found after the build, so its system packages are not listed.")

    # name in the archive (or the image's download name) -> file
    summed: dict[str, Path] = {}
    if config.docker_enabled:
        export = docker_export_path(task_id)
        if export.is_file():
            summed[f"{download_name(config.docker_image_name or task.project_name, config.version)}.tar.gz"] = export
        else:
            notes.append("The image could not be exported, so SHA256SUMS does not list it.")
    elif output is not None:
        base = Path(config.output_dir)
        summed = {(base / f.relative_to(output)).as_posix(): f for f in await asyncio.to_thread(output_files, output)}
    else:
        notes.append("The output directory is the project folder itself, so SHA256SUMS does not list its files.")

    manifest = _manifest(task_id, task, config, when, tools, notes)
    if config.docker_enabled:
        manifest["image"] = {"name": task.result.image.name if task.result and task.result.image else None,
                             "id": image_id}
    bom = sbom.document(
        task_id=task_id, name=task.project_name, version=config.version, timestamp=when,
        tools=[("Packwright", __version__), *((k, v) for k, v in tools.items() if v)],
        components=components, notes=notes,
    )

    def store() -> None:
        lines = [sums_line(sha256_file(path), name) for name, path in summed.items()]
        for name, data in ((MANIFEST, manifest), (SBOM, bom)):
            (folder / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            lines.append(sums_line(sha256_file(folder / name), name))
        (folder / SUMS).write_text("".join(lines), encoding="utf-8")
        for name in (_REPORT, _TOOLCHAIN, _SCAN):
            (folder / name).unlink(missing_ok=True)

    await asyncio.to_thread(store)
    return {"files": list(FILES), "components": len(components), "notes": notes, "error": None}


async def write_records(task_id: str, config: BuildConfig, db: AsyncSession, image_id: str | None = None) -> None:
    """Write a successful build's records, before it is reported as completed."""
    if await is_cancelled(task_id):
        return
    await task_manager.update_task(task_id, "status_msg", "Writing checksums and SBOM...")
    try:
        record = await _write(task_id, config, image_id)
    except Exception as e:  # the program is built; its paperwork must not fail it
        await asyncio.to_thread(discard, task_id)
        record = {"files": [], "components": 0, "notes": [], "error": f"{type(e).__name__}: {e}"}
        await task_manager.append_log(task_id, f"⚠ No checksums, manifest or SBOM for this build: {record['error']}")
    else:
        await task_manager.append_log(
            task_id, f"Wrote {', '.join(FILES)} ({record['components']} components in the SBOM)"
        )
        for note in record["notes"]:
            await task_manager.append_log(task_id, f"⚠ SBOM: {note}")
    await task_manager.merge_result(task_id, {"records": record}, db)
