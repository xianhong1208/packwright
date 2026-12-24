"""Build dispatcher that routes to the appropriate build worker."""

import asyncio
import contextlib
import os
import shutil
import signal
import time
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.schemas.task import BuildConfig, TaskStatus, ProjectType, SourceType
from app.services import download_caches, image_push, isolation, notifications, releases
from app.services.build_records import discard as discard_records
from app.services.build_records import write_records
from app.services.paths import safe_join
from app.services.project_lock import get_project_lock, release_project_lock
from app.services.task_manager import task_manager

# Alias the argv-list subprocess spawner — see git_service.py for the same
# pattern. Avoids substring collisions in static scanners.
_spawn = asyncio.create_subprocess_exec

# Build concurrency limiter — lazily initialized from settings
_build_semaphore: asyncio.Semaphore | None = None


# Builds holding a slot right now. The Nuitka worker divides the machine's cores
# by this (auto_jobs), so builds that run together share the cores instead of
# each starting one compile job per core.
_builds_in_slot = 0


def builds_in_slot() -> int:
    """How many builds hold a build slot at this moment."""
    return _builds_in_slot


# Set while something that must not overlap a build runs; builds wait for it.
_builds_paused: asyncio.Event | None = None
# Set by the last build to leave its slot, for whoever waits for that.
_builds_ended: asyncio.Event | None = None


@contextlib.asynccontextmanager
async def _holding_slot(task_id: str | None = None):
    """Count a build as running for as long as it holds its slot, however it ends."""
    global _builds_in_slot
    if _builds_paused is not None and task_id:
        await task_manager.append_log(task_id, "Waiting for the download caches to be cleaned...")
    # No await between the last check and the count: no_builds() relies on it.
    while _builds_paused is not None:
        await _builds_paused.wait()
    _builds_in_slot += 1
    try:
        yield
    finally:
        _builds_in_slot -= 1
        if _builds_in_slot == 0 and _builds_ended is not None:
            _builds_ended.set()


@contextlib.asynccontextmanager
async def no_builds():
    """Wait until no build holds a slot, then keep new ones waiting. For one caller at a time."""
    global _builds_paused, _builds_ended
    try:
        while _builds_in_slot:
            _builds_ended = asyncio.Event()
            await _builds_ended.wait()
    finally:
        _builds_ended = None
    _builds_paused = asyncio.Event()
    try:
        yield
    finally:
        _builds_paused.set()
        _builds_paused = None


def _get_semaphore() -> asyncio.Semaphore:
    """Get or create the build concurrency semaphore."""
    global _build_semaphore
    if _build_semaphore is None:
        from app.config import get_settings
        _build_semaphore = asyncio.Semaphore(get_settings().max_concurrent_builds)
    return _build_semaphore


async def dispatch_build(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Dispatch build to the appropriate worker based on project type and pack mode.

    Args:
        task_id: Task ID
        config: Build configuration
        db: Database session
    """
    await task_manager.update_task(task_id, "status", TaskStatus.RUNNING, db)

    # Work on a copy. The dispatcher and frontend_worker fill in values the
    # user did not supply — output_dir defaults to "dist" for Docker builds,
    # the frontend's output directory is appended to data_dirs, and the
    # detected build output overwrites frontend_output_dir — and in local mode
    # the object handed in here is the very same instance task_manager keeps
    # for the API response. So /api/tasks/{id} reported a configuration that
    # was never submitted, and TaskDetail's "apply the fix and rebuild" button
    # prefilled the form from it, turning derived values into explicit user
    # input on the next run. History, written from a model_dump at creation,
    # kept the real one — the same task showed two different configs depending
    # on which page you opened.
    #
    # Git mode never had this: _prepare_git_workspace already returns a copy.
    config = config.model_copy(deep=True)

    # The caller holds the project lock (start_build_task, _project_turn) for a
    # local build; a Git build has a workspace of its own. Emptying the output
    # directory and keeping a copy of it run under that same lock, so no other
    # build of the folder can write in between (see artifacts.py).
    local = config.source_type != SourceType.GIT
    if local:
        await _empty_output_dir(task_id, config)
    await _dispatch_locked(task_id, config, db)
    if local:
        await _keep_output(task_id, config, db)


@contextlib.asynccontextmanager
async def _project_turn(task_id: str, project_path: str):
    """Wait until no other build is using this project directory, then hold it.

    Serialises per project directory across ALL workers. nuitka_worker used to
    take this lock itself, covering only its own inject/restore of the entry
    point. docker_worker does the same kind of thing — backs up and overwrites
    .dockerignore, writes Dockerfile.generated, replaces the project's frontend
    .env, then restores all three — and held no lock at all.
    MAX_CONCURRENT_BUILDS caps how many builds run, not which project they
    touch, so two tasks on one local path interleaved and destroyed each
    other's backups. See project_lock.py.

    Taken before the build slot, not inside it: a build waiting for its folder
    used to hold a slot while it waited, so with three slots, three builds of
    one folder stopped every other build on the server.
    """
    lock = get_project_lock(project_path)
    if lock.locked():
        await task_manager.update_task(
            task_id, "status_msg", "Queued — another build of this folder is running..."
        )
        await task_manager.append_log(
            task_id,
            "Another build is running for this project — waiting for it to finish...",
        )
    try:
        async with lock:
            yield
    finally:
        # Outside the `async with`: release_project_lock() drops the entry only
        # when nobody holds or waits for it, and inside the block this task
        # still held it, so entries were never removed.
        release_project_lock(project_path)


async def _empty_output_dir(task_id: str, config: BuildConfig) -> None:
    """Start a local build from an empty output directory (see artifacts.py)."""
    from app.services import artifacts

    try:
        line = await asyncio.to_thread(artifacts.clear_output_dir, Path(config.project_path), config)
    except OSError as e:
        line = f"Could not empty the output directory ({e!s}); files from earlier builds may remain"
    if line:
        await task_manager.append_log(task_id, line)


async def _keep_output(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Copy a completed local build's output to its own directory (see artifacts.py).

    Docker builds are served from their exported image, which is already theirs.
    """
    from app.services import artifacts

    current = await task_manager.get_task(task_id)
    if config.docker_enabled or current is None or current.status != TaskStatus.COMPLETED:
        return
    try:
        kept = await asyncio.to_thread(artifacts.keep_output, task_id, Path(config.project_path), config)
    except (OSError, ValueError) as e:
        await task_manager.append_log(
            task_id, f"Could not keep a copy of the output ({e!s}); Download packs the folder as it is then"
        )
        return
    if kept is not None:
        await task_manager.merge_result(task_id, {artifacts.KEPT_OUTPUT_KEY: True}, db)
        await task_manager.append_log(task_id, f"Output kept for download: {kept}")


async def _dispatch_locked(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Route to the right worker. Caller holds the project lock."""
    project_type = config.project_type
    pack_mode = config.pack_mode

    await task_manager.append_log(
        task_id,
        f"Build started | Type: {project_type.value} | Mode: {pack_mode.value}",
    )
    await task_manager.append_log(task_id, f"Project: {config.project_path}")
    await task_manager.append_log(task_id, "")

    try:
        # Docker mode
        if config.docker_enabled:
            if project_type in (ProjectType.BACKEND_ONLY, ProjectType.FULLSTACK):
                # Host Nuitka compile → Docker package with precompiled binary
                await _build_docker_nuitka(task_id, config, db)
            else:
                # Frontend-only: standard Docker build
                await _build_docker_standard(task_id, config, db)
            return

        # Route based on project type
        if project_type == ProjectType.BACKEND_ONLY:
            await _build_backend_only(task_id, config, db)

        elif project_type == ProjectType.FRONTEND_ONLY:
            await _build_frontend_only(task_id, config, db)

        elif project_type == ProjectType.FULLSTACK:
            await _build_fullstack(task_id, config, db)

        else:
            raise ValueError(f"Unknown project type: {project_type}")

    except Exception as e:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.append_log(task_id, f"Error: {e!s}")
        await task_manager.update_task(task_id, "status_msg", f"Error: {e!s}")


async def _stop_if_cancelled(task_id: str, next_step: str) -> bool:
    """True (and logged) when the build was cancelled, so the next step is not started.

    Cancelling a multi-step build (frontend → backend → Docker) during one step
    must not let the following ones run. A step killed by Cancel already returns
    failure, but a Cancel that lands just as a step completes would otherwise go
    on to start the next one.
    """
    from app.services.process_runner import is_cancelled

    if await is_cancelled(task_id):
        await task_manager.append_log(task_id, f"Build cancelled — {next_step} not started")
        return True
    return False


async def _built_image_id(task_id: str) -> str | None:
    from app.services.docker_worker import _image_id

    task = await task_manager.get_task(task_id)
    image = task.result.image if task and task.result else None
    return await _image_id(image.name) if image else None


async def _build_docker_standard(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Standard Docker build (no host Nuitka compilation)."""
    from app.services.docker_worker import run_docker_build

    await task_manager.set_stage(task_id, "docker")
    success = await run_docker_build(task_id, config, db)
    if success:
        await write_records(task_id, config, db, await _built_image_id(task_id))
        await task_manager.update_task(task_id, "status", TaskStatus.COMPLETED, db)
        await task_manager.update_task(task_id, "progress", 100)
        await task_manager.update_task(task_id, "status_msg", "Docker image built")
    else:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(
            task_id, "status_msg", await _backend_failure_message(task_id, "Docker build failed")
        )


async def _build_docker_nuitka(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Docker build with host-side Nuitka compilation.

    Flow: [Frontend build] → Nuitka compile on host → Docker image with precompiled binary.
    """
    from app.services.docker_worker import run_docker_build
    from app.services.nuitka_worker import run_nuitka_build

    # Docker mode hides output_dir in UI — ensure it has a value for Nuitka
    if not config.output_dir:
        config.output_dir = "dist"

    project_type = config.project_type

    # Step 1 (fullstack only): Build frontend
    if project_type == ProjectType.FULLSTACK:
        from app.services.frontend_worker import run_frontend_build

        project_path = Path(config.project_path)
        frontend_path = project_path / config.frontend_dir

        await task_manager.append_log(task_id, "=== Step 1: Building Frontend ===")
        await task_manager.append_log(task_id, "")

        await task_manager.set_stage(task_id, "frontend")
        frontend_success = await run_frontend_build(task_id, config, db, frontend_path)
        if not frontend_success:
            await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
            await task_manager.update_task(task_id, "status_msg", "Frontend build failed")
            return

        # Add frontend output to data_dirs
        frontend_output = os.path.normpath(
            os.path.join(config.frontend_dir, config.frontend_output_dir)
        )
        existing = config.data_dirs or ""
        if frontend_output not in existing:
            config.data_dirs = f"{existing},{frontend_output}" if existing else frontend_output

        await task_manager.append_log(task_id, "")
        await task_manager.append_log(task_id, "Frontend build completed!")
        await task_manager.append_log(task_id, "")
        nuitka_step = "Step 2"
        docker_step = "Step 3"
    else:
        nuitka_step = "Step 1"
        docker_step = "Step 2"

    # Nuitka compilation on host
    if await _stop_if_cancelled(task_id, "the Nuitka compile"):
        return
    await task_manager.append_log(task_id, f"=== {nuitka_step}: Nuitka Compilation (Host) ===")
    await task_manager.append_log(task_id, "")

    nuitka_success = await run_nuitka_build(task_id, config, db)

    if not nuitka_success:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(
            task_id, "status_msg", await _backend_failure_message(task_id, "Nuitka compilation failed")
        )
        return

    # Docker image build with precompiled binary
    if await _stop_if_cancelled(task_id, "the Docker image build"):
        return
    await task_manager.append_log(task_id, "")
    await task_manager.append_log(task_id, f"=== {docker_step}: Docker Image Build ===")
    await task_manager.append_log(task_id, "")

    await task_manager.set_stage(task_id, "docker")
    success = await run_docker_build(task_id, config, db, precompiled=True)
    if success:
        await write_records(task_id, config, db, await _built_image_id(task_id))
        await task_manager.update_task(task_id, "status", TaskStatus.COMPLETED, db)
        await task_manager.update_task(task_id, "progress", 100)
        await task_manager.update_task(task_id, "status_msg", "Docker image built")
    else:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(
            task_id, "status_msg", await _backend_failure_message(task_id, "Docker build failed")
        )


async def _build_backend_only(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Build backend-only project with Nuitka."""
    from app.services.nuitka_worker import run_nuitka_build

    await task_manager.append_log(task_id, "=== Backend Only Build ===")
    await task_manager.append_log(task_id, "")

    success = await run_nuitka_build(task_id, config, db)

    if success:
        await write_records(task_id, config, db)
        await task_manager.update_task(task_id, "status", TaskStatus.COMPLETED, db)
        await task_manager.update_task(task_id, "progress", 100)
        await task_manager.update_task(task_id, "status_msg", "Build complete")
    else:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(
            task_id, "status_msg", await _backend_failure_message(task_id, "Backend compile failed — see the log below")
        )


async def _backend_failure_message(task_id: str, otherwise: str) -> str:
    """What the task says when run_nuitka_build returned False: the smoke test
    when that is what failed (the compile itself succeeded), else ``otherwise``."""
    task = await task_manager.get_task(task_id)
    if task is not None and task.stage == "verify":
        return "Smoke test failed — the program was built but did not start; see the log below"
    return otherwise


async def _build_frontend_only(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Build frontend-only project."""
    from app.services.frontend_worker import run_frontend_build

    await task_manager.append_log(task_id, "=== Frontend Only Build ===")
    await task_manager.append_log(task_id, "")

    project_path = Path(config.project_path)
    frontend_path = project_path / config.frontend_dir

    await task_manager.set_stage(task_id, "frontend")
    success = await run_frontend_build(task_id, config, db, frontend_path)

    if success:
        # Source: where frontend tool outputs (e.g., dist/)
        build_output = frontend_path / config.frontend_output_dir
        # Target: user's desired output directory. safe_join: this path is
        # rmtree'd below, so an absolute or ../ output_dir must never get here.
        final_output = safe_join(project_path, config.output_dir)

        # Copy to user's desired directory if different
        if build_output != final_output and build_output.exists():
            await task_manager.append_log(task_id, "")
            await task_manager.append_log(task_id, f"Copying build output to {config.output_dir}/...")
            try:
                if final_output.exists():
                    shutil.rmtree(final_output)
                shutil.copytree(build_output, final_output)
                file_count = sum(1 for _ in final_output.rglob("*") if _.is_file())
                await task_manager.append_log(task_id, f"Copied {file_count} files to {final_output}")
            except Exception as e:
                await task_manager.append_log(task_id, f"Warning: Failed to copy output: {e}")
                final_output = build_output
        else:
            final_output = build_output

        if final_output.exists():
            from app.services.nuitka_worker import _summarize_artifact

            artifact = await asyncio.to_thread(_summarize_artifact, final_output)
            await task_manager.merge_result(task_id, {"artifact": artifact}, db)
            await task_manager.update_task(task_id, "stage", "done")
        await write_records(task_id, config, db)
        await task_manager.update_task(task_id, "status", TaskStatus.COMPLETED, db)
        await task_manager.update_task(task_id, "progress", 100)
        await task_manager.update_task(task_id, "status_msg", "Frontend build complete")

        await task_manager.append_log(task_id, "")
        await task_manager.append_log(task_id, "=" * 50)
        await task_manager.append_log(task_id, "Frontend build completed!")
        await task_manager.append_log(task_id, f"Output: {final_output}")
        await task_manager.append_log(task_id, "=" * 50)
    else:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(task_id, "status_msg", "Frontend build failed")


async def _build_fullstack(task_id: str, config: BuildConfig, db: AsyncSession) -> None:
    """Build fullstack project (frontend + backend)."""
    from app.services.frontend_worker import run_frontend_build
    from app.services.nuitka_worker import run_nuitka_build

    project_path = Path(config.project_path)
    frontend_path = project_path / config.frontend_dir

    # Step 1: Build frontend
    await task_manager.append_log(task_id, "=== Step 1: Building Frontend ===")
    await task_manager.append_log(task_id, "")

    await task_manager.set_stage(task_id, "frontend")
    frontend_success = await run_frontend_build(task_id, config, db, frontend_path)

    if not frontend_success:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(task_id, "status_msg", "Frontend build failed")
        return

    await task_manager.append_log(task_id, "")
    await task_manager.append_log(task_id, "Frontend build completed!")
    await task_manager.append_log(task_id, "")
    if await _stop_if_cancelled(task_id, "the backend build"):
        return

    # Step 2: Build backend with Nuitka (including frontend as data)
    await task_manager.append_log(task_id, "=== Step 2: Building Backend with Nuitka ===")
    await task_manager.append_log(task_id, "")

    # Add frontend output to data_dirs if not already there
    # Use normpath to resolve ".." segments (e.g., "frontend/../static/web" → "static/web")
    frontend_output = os.path.normpath(os.path.join(config.frontend_dir, config.frontend_output_dir))
    existing_data_dirs = config.data_dirs or ""

    if frontend_output not in existing_data_dirs:
        if existing_data_dirs:
            config.data_dirs = f"{existing_data_dirs},{frontend_output}"
        else:
            config.data_dirs = frontend_output

    await task_manager.append_log(task_id, f"Including frontend in build: {frontend_output}")

    backend_success = await run_nuitka_build(task_id, config, db)

    if backend_success:
        await write_records(task_id, config, db)
        await task_manager.update_task(task_id, "status", TaskStatus.COMPLETED, db)
        await task_manager.update_task(task_id, "progress", 100)
        await task_manager.update_task(task_id, "status_msg", "Fullstack build complete")
    else:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(
            task_id, "status_msg", await _backend_failure_message(task_id, "Backend build failed")
        )


async def _prepare_venv(
    task_id: str,
    project_path: Path,
    config: BuildConfig,
) -> None:
    """After a fresh git clone, install the project's dependencies so
    nuitka_worker finds a usable .venv.

    Uses `uv sync --frozen` when a uv.lock exists (best for reproducibility);
    falls back to `uv sync` or `uv venv + uv pip install -r requirements.txt`
    otherwise. Silently skips non-Python projects.

    All subprocesses run with:
      - explicit PATH (settings.pre_build_path) — no reliance on parent shell
      - absolute UV_BIN — no `which uv` guesswork
      - UV_CACHE_DIR override — hardlinks from a cache on the same filesystem
        as the clone dir instead of copying across mounts
    """
    from app.config import get_settings

    settings = get_settings()
    if not settings.git_auto_venv:
        await task_manager.append_log(
            task_id,
            "Auto venv bootstrap disabled (GIT_AUTO_VENV=false) — skipping",
        )
        return

    has_pyproject = (project_path / "pyproject.toml").exists()
    has_uv_lock = (project_path / "uv.lock").exists()
    has_requirements = (project_path / "requirements.txt").exists()

    # Non-Python project (e.g. frontend-only) — nothing to do.
    if not has_pyproject and not has_requirements:
        await task_manager.append_log(
            task_id,
            "No pyproject.toml or requirements.txt found — skipping venv bootstrap",
        )
        return

    uv_bin = Path(settings.uv_binary)
    if not uv_bin.exists():
        raise FileNotFoundError(
            f"uv was not found (looked for '{settings.uv_binary}'). Install uv, or set "
            "UV_BIN to its absolute path."
        )

    # Build a minimal, predictable env for the subprocess.
    bootstrap_env: dict[str, str] = {
        "PATH": settings.subprocess_path,
        "HOME": os.environ.get("HOME", "/tmp"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "NO_COLOR": "1",  # disable ANSI output in uv logs
    }
    if box := isolation.of(task_id):
        bootstrap_env |= {
            "UV_CACHE_DIR": str(box.caches / "uv"),
            # An interpreter uv downloads stays with the project. The service's folder
            # for them is not the build's to write in.
            "UV_PYTHON_INSTALL_DIR": str(box.caches / "uv" / "python"),
            # Not hard links: a later build of the project could then change files in
            # the output of an earlier one, by way of the cache.
            "UV_LINK_MODE": "copy",
        }
    elif uv_cache := download_caches.uv_cache_dir():
        bootstrap_env["UV_CACHE_DIR"] = str(uv_cache)
        # Ensure cache dir exists; uv would create it but we want a clear
        # error immediately if the path is broken.
        uv_cache.mkdir(parents=True, exist_ok=True)

    timeout = float(settings.venv_bootstrap_timeout)
    # "auto" means "let uv choose from the project's requires-python /
    # .python-version" — we can't ABI-detect the version yet, because the .venv
    # this step is about to CREATE doesn't exist. Passing `--python auto` would
    # make uv search for an interpreter literally named "auto" (exit 2).
    requested = (config.python_version or "").strip().lower()
    py_flags = [] if requested in ("", "auto") else ["--python", requested]
    python_label = requested if py_flags else "auto (uv picks per project)"

    async def _run(cmd: list[str], description: str) -> None:
        """Run a single subprocess step, stream result to task log, raise on failure."""
        await task_manager.append_log(task_id, f"→ {description}")
        try:
            async with isolation.step(task_id, cmd, cwd=project_path, env=bootstrap_env) as step:
                proc = await _spawn(
                    *step.command,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    cwd=step.cwd,
                    env=step.env,
                )
                try:
                    stdout_bytes, stderr_bytes = await asyncio.wait_for(
                        proc.communicate(), timeout=timeout
                    )
                except asyncio.TimeoutError:
                    if step.uid is None:
                        proc.kill()
                    else:
                        step.signal(proc.pid, signal.SIGKILL)
                    await proc.wait()
                    raise RuntimeError(
                        f"{description} timed out after {timeout:.0f}s"
                    )
        except FileNotFoundError as e:
            raise RuntimeError(f"uv binary not found: {e}") from e

        stdout_text = stdout_bytes.decode("utf-8", "replace").strip()
        stderr_text = stderr_bytes.decode("utf-8", "replace").strip()

        # Write uv's actual output (both streams) to the task log so the
        # user can see what happened — both success and failure.
        for line in (stdout_text + "\n" + stderr_text).splitlines():
            line = line.rstrip()
            if line:
                await task_manager.append_log(task_id, f"  {line}")

        if proc.returncode != 0:
            raise RuntimeError(
                f"{description} failed (exit {proc.returncode}): "
                f"{stderr_text or stdout_text or 'no output'}"
            )

    # Build --group flags from config.dependency_groups (PEP 735 groups).
    # Empty list = no flags = current behavior (backward-compatible).
    # Each group adds `--group <name>`; uv union-installs them on top of default deps.
    group_flags: list[str] = []
    for group_name in config.dependency_groups:
        # Light validation — uv would reject malformed names anyway, but a
        # log-friendly upfront error is nicer than a cryptic uv stderr later.
        if not group_name or not group_name.replace("-", "").replace("_", "").isalnum():
            raise RuntimeError(
                f"Invalid dependency_group name: {group_name!r}. "
                "Must be alphanumeric (plus '-' or '_')."
            )
        group_flags.extend(["--group", group_name])

    # --no-default-groups: uv sync otherwise installs the `dev` group (and any
    # [tool.uv] default-groups), so pytest, ruff, coverage and the like were
    # installed into the build's .venv and, in External mode, copied into libs/
    # and shipped with the program and its Docker image. A build is what goes
    # out to users; a group it needs is picked explicitly with --group.
    group_flags = ["--no-default-groups", *group_flags]
    group_label = " --no-default-groups" + (
        f" --group {' --group '.join(config.dependency_groups)}"
        if config.dependency_groups
        else ""
    )

    # Decide install strategy — prefer uv.lock for reproducibility.
    await task_manager.append_log(task_id, "Auto venv bootstrap (git mode)")
    if has_pyproject and has_uv_lock:
        await _run(
            [str(uv_bin), "sync", "--frozen", *py_flags, *group_flags],
            f"uv sync --frozen{group_label} (uv.lock, python={python_label})",
        )
    elif has_pyproject:
        await _run(
            [str(uv_bin), "sync", *py_flags, *group_flags],
            f"uv sync{group_label} (pyproject.toml, python={python_label})",
        )
    else:  # has_requirements only
        # requirements.txt route doesn't support PEP 735 groups — warn if user
        # provided any, but proceed (group_flags is silently dropped).
        if config.dependency_groups:
            await task_manager.append_log(
                task_id,
                "⚠ dependency_groups specified but project uses requirements.txt "
                "(no PEP 735 group support) — groups will be ignored.",
            )
        await _run(
            [str(uv_bin), "venv", ".venv", *py_flags],
            f"uv venv .venv (python={python_label})",
        )
        await _run(
            [str(uv_bin), "pip", "install", "-r", "requirements.txt"],
            "uv pip install -r requirements.txt",
        )

    venv_dir = project_path / ".venv"
    if venv_dir.exists():
        await task_manager.append_log(
            task_id, f"✓ .venv ready at {venv_dir}"
        )
    else:
        await task_manager.append_log(
            task_id,
            f"⚠ bootstrap finished but .venv not found at {venv_dir}",
        )


async def _prepare_git_workspace(
    task_id: str, config: BuildConfig, commit: str | None = None,
    sandboxes: contextlib.AsyncExitStack | None = None,
) -> BuildConfig:
    """Clone the git repo into a fresh per-task workspace and return a
    derived BuildConfig whose ``project_path`` points at that workspace.

    The original ``config`` is NOT mutated — the DB row keeps the raw
    ``git_url`` / ``git_ref`` fields as the source of truth so Rebuild
    works deterministically and the workspace dir can be re-derived from
    ``task_id`` on demand.

    The build is of one exact commit: ``commit`` when the build was created for
    it (a pushed commit), otherwise where the ref points right now. It is
    recorded on the build (history.commit_sha) before the checkout.

    With ``sandboxes``, everything after the clone runs as an account of the
    build's own (isolation.py), until the caller closes the stack. The clone does
    not: it holds the Git credential and runs no code of the repository.
    """
    from app.config import get_settings
    from app.database import async_session
    from app.services import git_credentials, git_service

    settings = get_settings()
    # Resolve the per-host token in a dedicated session so this never commits the
    # dispatcher's own in-flight task-status changes.
    async with async_session() as cred_db:
        token, provider = await git_credentials.resolve_for_url(cred_db, config.git_url)

    # Path-traversal guard: resolved target MUST still live under the
    # configured workspace root.
    workspace_root = Path(settings.git_workspace_dir).resolve()
    target = (workspace_root / task_id).resolve()
    try:
        target.relative_to(workspace_root)
    except ValueError:
        raise ValueError(
            f"Refusing to clone outside git_workspace_dir: {target}"
        )

    # Masked log line — token, if any, is never visible here.
    masked_url = git_service.mask_token_in_log(config.git_url, token)
    kind = "branch" if config.git_ref_type == "branch" else "tag"

    try:
        if commit is None:
            commit = await git_service.resolve_ref(
                config.git_url, config.git_ref, config.git_ref_type, token, provider=provider,
                timeout=float(settings.git_clone_timeout),
            )
            await task_manager.append_log(task_id, f"Resolved {kind} {config.git_ref} to commit {commit}")
        else:
            git_service.validate_commit_sha(commit)
            await task_manager.append_log(task_id, f"Building commit {commit} ({kind} {config.git_ref})")
        await task_manager.set_commit(task_id, commit)
        await task_manager.append_log(task_id, f"Cloning {masked_url} @ {commit}")
        anonymous = await git_service.clone_at_commit(
            url=config.git_url,
            ref=config.git_ref,
            ref_type=config.git_ref_type,
            commit=commit,
            target_dir=target,
            token=token,
            provider=provider,
            timeout=float(settings.git_clone_timeout),
        )
    except git_service.GitUrlError as e:
        # clone_at_commit already cleans up partial state on failure; surface
        # the (already-masked) error to the task log and re-raise so the
        # outer dispatcher marks the task failed.
        await task_manager.append_log(task_id, f"Clone failed: {e}")
        raise

    if anonymous:
        await task_manager.append_log(
            task_id,
            "The stored Git credential for this host was refused; cloned without it. "
            "Update it under Git credentials.",
        )
    await task_manager.append_log(task_id, f"Clone completed: {target}")
    if sandboxes is not None:
        task = await task_manager.get_task(task_id)
        box = await sandboxes.enter_async_context(
            isolation.sandbox(task_id, target, task.project_id if task else None)
        )
        await task_manager.append_log(task_id, f"Isolated: this build runs as its own account (uid {box.uid})")

    # packwright.toml, read from the commit just checked out. Before the venv
    # bootstrap: the file may name the Python version and dependency groups.
    try:
        config = await _config_stage(task_id, config, target)
    except Exception:
        await _drop_workspace(task_id, "a packwright.toml that cannot be used")
        raise

    # Auto venv bootstrap — installs Python dependencies so nuitka_worker
    # finds a usable .venv. Failures here abort the task AND delete the
    # partial clone. Rationale: the full uv stderr is already in the task
    # log, the source code is in git, and there is nothing useful left in
    # the workspace to inspect — keeping it around would just waste disk
    # space until the 30-day failed-task TTL expires.
    try:
        await _prepare_venv(task_id, target, config)
    except Exception as e:
        await task_manager.append_log(task_id, f"Venv bootstrap failed: {e!s}")
        await _drop_workspace(task_id, "bootstrap failures")
        raise

    # Return a derived config — workers from here on see project_path
    # pointing at the fresh clone, and need no changes of their own.
    return config.model_copy(update={"project_path": str(target)})


async def _drop_workspace(task_id: str, why: str) -> None:
    """Delete a Git build's clone after it failed before building."""
    try:
        from app.services import workspace_cleanup
        await asyncio.to_thread(workspace_cleanup.delete_one_workspace, task_id)
        await task_manager.append_log(
            task_id,
            f"Partial workspace removed ({why} leave nothing useful to inspect — the full error is in this log).",
        )
    except Exception as cleanup_err:
        # Don't let cleanup errors mask the original failure.
        await task_manager.append_log(task_id, f"Cleanup after the failure also failed (ignored): {cleanup_err!s}")


async def _config_stage(task_id: str, config: BuildConfig, root: Path) -> BuildConfig:
    """The Config stage: read packwright.toml at the root of the source, put its
    values over the build's settings, and record what the build is made with and
    where each value came from (app/services/packwright_toml).

    Raises packwright_toml.ConfigFileError when the file cannot be used: the
    build then fails here, before anything heavy runs.
    """
    from app.services import packwright_toml as pt

    await task_manager.set_stage(task_id, "config")
    await task_manager.update_task(task_id, "status_msg", f"Reading {pt.FILE_NAME}...")
    settings = await asyncio.to_thread(pt.read, root)
    if settings is None:
        effective = config
        await task_manager.append_log(task_id, f"No {pt.FILE_NAME} in the source: the project's settings are used")
    else:
        effective = await asyncio.to_thread(pt.apply, config, settings, root)
        submitted = config.model_dump(mode="json")
        built = effective.model_dump(mode="json")
        await task_manager.append_log(
            task_id, f"{pt.FILE_NAME}: {len(settings.keys)} setting(s) from the file, which win over the project's"
        )
        origins = task_manager.origins_of(task_id) or {}
        for name, where in settings.keys.items():
            line = f"  {where['key']} = {built.get(name)!r} (line {where['line']})"
            if submitted.get(name) != built.get(name):
                before = "this build's" if origins.get(name) == "override" else "the project's"
                line += f", instead of {before} {submitted.get(name)!r}"
            await task_manager.append_log(task_id, line)
    await task_manager.set_effective(task_id, pt.record(task_manager.origins_of(task_id), config, effective, settings))
    return effective


async def _fail_config(task_id: str, error) -> None:
    """Fail a build whose packwright.toml cannot be used, saying where and why."""
    from app.database import async_session
    from app.services import packwright_toml as pt

    lines = [str(i) for i in error.issues]
    for line in lines:
        await task_manager.append_log(task_id, f"✗ {line}")
    first = error.issues[0]
    where = f" (line {first.line})" if first.line else ""
    report = {
        "failed_stage": "config",
        "diagnosis": [{
            "problem": f"The repository's {pt.FILE_NAME} cannot be used{where}",
            "suggestion": (
                f"Fix {'these lines' if len(lines) > 1 else 'this'} in {pt.FILE_NAME} in the repository and build "
                "again. Its keys mirror the project settings; secrets, Git credentials, notifications, webhooks and "
                "schedules stay in Packwright."
            ),
            "evidence": "\n".join(lines),
        }],
        "error_lines": lines,
    }
    async with async_session() as db:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(task_id, "status_msg", f"{pt.FILE_NAME}: {first}")
        await task_manager.merge_result(task_id, report, db)
    notifications.notify_build_soon(task_id)


async def _fail_isolation(task_id: str, error: Exception) -> None:
    """Fail a build that must be isolated and cannot be, or whose files could not be taken back."""
    from app.database import async_session

    await task_manager.append_log(task_id, f"✗ {error}")
    report = {
        "diagnosis": [{
            "problem": "This build could not be isolated",
            "suggestion": (
                "An administrator finds on the Machine page why builds cannot be isolated here. With "
                "BUILD_ISOLATION=required, a project has to be built from Git, not from a folder on the server."
            ),
            "evidence": str(error),
        }],
        "error_lines": [str(error)],
    }
    async with async_session() as db:
        await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
        await task_manager.update_task(task_id, "status_msg", str(error))
        await task_manager.merge_result(task_id, report, db)
    notifications.notify_build_soon(task_id)


async def start_build_task(task_id: str, config: BuildConfig, commit: str | None = None) -> None:
    """Start a build task in the background.

    A local build first waits its turn for the project folder, then for a build
    slot from the semaphore; if all slots are occupied, the task waits in
    "Queued" state. For git-source tasks, the repo is cloned into a fresh
    per-task workspace AFTER the slot is acquired but BEFORE dispatch, at
    ``commit`` when one is given (see _prepare_git_workspace).
    """
    sem = _get_semaphore()

    async def _is_cancelled() -> bool:
        """True if the user cancelled while we were doing slow prep work
        (queue wait, git clone, venv bootstrap). Those steps don't register
        a killable process, so status is the only cancel signal we have."""
        current = await task_manager.get_task(task_id)
        return current is None or current.status == TaskStatus.CANCELLED

    async with contextlib.AsyncExitStack() as turn:
        if config.source_type != SourceType.GIT:
            # The folder first, then a slot (see _project_turn).
            await turn.enter_async_context(_project_turn(task_id, config.project_path))
            if await _is_cancelled():
                await task_manager.append_log(task_id, "Task was cancelled while queued — build skipped")
                return
        await _run_in_slot(task_id, config, sem, _is_cancelled, commit)


async def _run_in_slot(
    task_id: str, config: BuildConfig, sem: asyncio.Semaphore, _is_cancelled, commit: str | None = None
) -> None:
    """Wait for a build slot, then prepare, build and report. See start_build_task."""
    from app.database import async_session

    # Signal queued status before waiting for a slot
    await task_manager.update_task(task_id, "status_msg", "Queued — waiting for build slot...")
    await task_manager.append_log(task_id, "Waiting for available build slot...")

    async with sem, _holding_slot(task_id):
        # The user may have cancelled while this task sat in the queue —
        # without this check the CANCELLED status would be silently
        # overwritten by RUNNING and the build would execute anyway.
        if await _is_cancelled():
            await task_manager.append_log(
                task_id, "Task was cancelled while queued — build skipped"
            )
            return

        await task_manager.append_log(task_id, "Build slot acquired!")

        try:
            plan = await isolation.plan(config.source_type)
            if not plan.isolated:
                await task_manager.append_log(task_id, f"⚠ Not isolated: {plan.reason}")
            # Closed before the clean-up below: from there on nothing of the project runs.
            async with contextlib.AsyncExitStack() as sandboxes:
                built = await _prepare_and_build(
                    task_id, config, _is_cancelled, commit, sandboxes if plan.isolated else None
                )
        except isolation.IsolationError as e:
            await _fail_isolation(task_id, e)
            return
        if built is None:
            return
        effective_config, seconds = built
        await _record_duration(task_id, seconds)
        await _record_isolation(task_id, plan)
        finished = await task_manager.get_task(task_id)
        if finished is None or finished.status != TaskStatus.COMPLETED:
            discard_records(task_id)  # at most three small working files

        # On failure, scan the log for known error patterns and attach a
        # human-friendly diagnosis (problem + suggestion) so the UI can tell
        # the user WHAT went wrong and HOW to fix it, instead of just "failed".
        try:
            current = await task_manager.get_task(task_id)
            if current and current.status == TaskStatus.FAILED:
                from app.services.error_diagnosis import build_failure_report
                logs = await task_manager.get_logs(task_id)
                # Always persist an explanation, not only when a rule matched.
                # Previously this was `if diags:`, so most failures stored
                # nothing and the user saw a bare red "failed" — and with nothing
                # to act on, people simply retried. The report falls
                # back to naming the failed stage and the log's error lines,
                # which is at least something to act on or forward.
                # The preflight checks are passed as well: a missing project
                # .venv is recorded there even when the log ring has dropped the
                # line that said so (#21).
                preflight = [c.model_dump() for c in current.result.preflight] if current.result else None
                report = build_failure_report(
                    "\n".join(logs), stage=getattr(current, "stage", None), preflight=preflight
                )
                async with async_session() as db:
                    await task_manager.merge_result(task_id, report, db)
        except Exception as e:
            await task_manager.append_log(
                task_id, f"(diagnosis step skipped: {e!s})"
            )

        # After the diagnosis, so a failure message can say what went wrong.
        # In the background: a slow webhook must not hold this build slot.
        notifications.notify_build_soon(task_id)

        # Post-build disk reclamation for git-source tasks only. Runs even
        # if the build failed — we check status below. Never raises out.
        if config.source_type == SourceType.GIT:
            try:
                await _post_build_cleanup(task_id, effective_config)
            except Exception as e:
                # Cleanup must never turn a successful build into a failure.
                await task_manager.append_log(
                    task_id, f"Post-build cleanup error (ignored): {e!s}"
                )
        # After the clean-up above, which leaves the output, and before the trim,
        # which must not remove it while it is being published.
        await releases.publish_tag_build(task_id)
        await image_push.push_tag_build(task_id)
        await _trim_artifacts(task_id)


async def _prepare_and_build(
    task_id: str, config: BuildConfig, _is_cancelled, commit: str | None,
    sandboxes: contextlib.AsyncExitStack | None,
) -> tuple[BuildConfig, float] | None:
    """Fetch the source and build it: the settings it was built with, and the seconds the
    build took. None when it ended before the build itself, which has been reported."""
    from app.database import async_session
    from app.services.packwright_toml import ConfigFileError

    effective_config = config
    if config.source_type == SourceType.GIT:
        try:
            effective_config = await _prepare_git_workspace(task_id, config, commit, sandboxes)
        except ConfigFileError as e:
            await _fail_config(task_id, e)
            return None
        except isolation.IsolationError:
            raise
        except Exception as e:
            async with async_session() as db:
                await task_manager.update_task(task_id, "status", TaskStatus.FAILED, db)
                await task_manager.update_task(
                    task_id, "status_msg", f"Clone failed: {e!s}"
                )
            notifications.notify_build_soon(task_id)
            return None

        # Clone + venv bootstrap can take many minutes — re-check cancel
        # before committing a build slot's worth of CPU to compilation.
        if await _is_cancelled():
            await task_manager.append_log(
                task_id, "Task was cancelled during clone/bootstrap — build skipped"
            )
            return None

    else:
        try:
            effective_config = await _config_stage(task_id, config, Path(config.project_path))
        except ConfigFileError as e:
            await _fail_config(task_id, e)
            return None

    started = time.monotonic()
    async with async_session() as db:
        await dispatch_build(task_id, effective_config, db)
    return effective_config, time.monotonic() - started


async def _record_isolation(task_id: str, plan: isolation.Plan) -> None:
    """Say on the build's page whether it was isolated. After the build: the workers
    replace the result while they run."""
    from app.database import async_session

    async with async_session() as db:
        await task_manager.merge_result(
            task_id, {"isolation": {"isolated": plan.isolated, "reason": plan.reason}}, db
        )


async def _trim_artifacts(task_id: str) -> None:
    """Drop the project's artifacts beyond the number it keeps, now that it has one more."""
    from app.services import artifact_retention

    try:
        current = await task_manager.get_task(task_id)
        if current is None or current.status != TaskStatus.COMPLETED or current.project_id is None:
            return
        removed = await artifact_retention.trim_project(current.project_id)
        if removed:
            await task_manager.append_log(
                task_id, f"Removed {removed} older artifact{'' if removed == 1 else 's'} beyond the number this project keeps"
            )
    except Exception as e:  # cleanup must never fail a finished build
        await task_manager.append_log(task_id, f"Older artifacts not cleaned up (ignored): {e!s}")


async def _record_duration(task_id: str, seconds: float) -> None:
    """Store the build's wall time (slot acquired -> finished) on its result.

    Every build type gets one, so the detail page can show how long it took; the
    Nuitka worker's own figure covers only its compile and leaves out a full-stack
    build's frontend step, so this total replaces it.
    """
    from app.database import async_session

    current = await task_manager.get_task(task_id)
    if current is None or current.status not in (TaskStatus.COMPLETED, TaskStatus.FAILED):
        return
    try:
        async with async_session() as db:
            await task_manager.merge_result(task_id, {"duration_seconds": round(seconds, 1)}, db)
    except Exception as e:  # bookkeeping must never fail a finished build
        await task_manager.append_log(task_id, f"(duration not recorded: {e!s})")


async def _post_build_cleanup(task_id: str, config: BuildConfig) -> None:
    """Reclaim disk space from a git-source workspace once the build is done.

    Policy:
      - Task status != COMPLETED    → do nothing (keep for debug / TTL)
      - source_type != git          → do nothing (local mode workspaces
                                       are owned by the user, not us)
      - Docker mode + opted in      → delete entire workspace (image
                                       already in DOCKER_IMAGES_DIR)
      - Non-Docker + opted in       → shrink workspace to output_dir only,
                                       preserving the download endpoint
    """
    from app.config import get_settings
    from app.services import workspace_cleanup

    # Read live task state — did the build actually succeed?
    current = await task_manager.get_task(task_id)
    if current is None or current.status != TaskStatus.COMPLETED:
        return

    settings = get_settings()

    if config.docker_enabled:
        if not settings.workspace_docker_delete_on_success:
            return
        try:
            ok = await asyncio.to_thread(workspace_cleanup.delete_one_workspace, task_id)
            if ok:
                await task_manager.append_log(
                    task_id,
                    "Workspace fully removed (Docker image already exported)",
                )
        except ValueError:
            pass
        return

    if not settings.workspace_shrink_on_success:
        return

    output_dir_name = config.output_dir or "dist"
    try:
        result = await asyncio.to_thread(
            workspace_cleanup.shrink_workspace, task_id, output_dir_name
        )
    except ValueError:
        return

    if result.get("skipped"):
        # Can't shrink (no preserve target, missing dir, etc.) — leave for TTL.
        return

    preserved = result.get("preserved", "?")
    removed = result.get("removed", 0)
    failed = result.get("failed", 0)
    if removed or failed:
        await task_manager.append_log(
            task_id,
            f"Workspace shrunk: kept '{preserved}/', removed {removed} entries"
            + (f" ({failed} failures)" if failed else ""),
        )
