"""The download caches of uv and the frontend tools: where they are, and their size caps.

Packwright gives uv and npm/yarn/pnpm/bun cache directories of their own
(BOOTSTRAP_UV_CACHE_DIR, FRONTEND_CACHE_DIR), so that it can keep them under a
size cap without touching the caches the account uses for other work. Neither uv
nor the frontend tools have a cap themselves. ccache does, so the compile cache
is not handled here.

A cache over its cap is first cleaned with the tools' own commands, which drop
what they no longer need. If it is still over, it is emptied; the next builds
download again. Both happen only while no build runs (build_dispatcher.no_builds):
an install that loses its cache halfway fails.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
from collections.abc import Mapping
from pathlib import Path

from app import config
from app.schemas.task import FrontendBuildTool
from app.services.build_env import build_environment

logger = logging.getLogger(__name__)

_spawn = asyncio.create_subprocess_exec

GIB = 1024**3
# Builds wait while a cache is cleaned, so a command that hangs must not hold them for long.
COMMAND_TIMEOUT = 300.0
FIRST_SWEEP_AFTER = 60.0  # lets the service finish starting
# The only entries of FRONTEND_CACHE_DIR that are Packwright's to delete.
FRONTEND_TOOLS = ("npm", "yarn", "pnpm", "bun")


def uv_cache_dir() -> Path | None:
    """uv's cache for venv bootstraps; None when it is uv's own default."""
    return _absolute(config.get_settings().bootstrap_uv_cache_dir)


def frontend_cache_dir() -> Path | None:
    """The directory with one cache per frontend tool; None when each uses its default."""
    return _absolute(config.get_settings().frontend_cache_dir)


def _absolute(value: str) -> Path | None:
    # Absolute because the tools run in the project's folder, not in Packwright's.
    return Path(value).expanduser().resolve() if value.strip() else None


def frontend_environment(tool: FrontendBuildTool, base: Mapping[str, str]) -> dict[str, str]:
    """``base`` with the caches of the frontend tools inside FRONTEND_CACHE_DIR."""
    root = frontend_cache_dir()
    if root is None:
        return dict(base)
    # npm's for every tool: the scripts of a yarn or pnpm project call npx too.
    ours = {"npm_config_cache": str(root / "npm")}
    dropped = set()
    if tool == FrontendBuildTool.PNPM:
        store = str(root / "pnpm")
        # pnpm 9 and 10 read the first name only, pnpm 12 the second.
        ours |= {"npm_config_store_dir": store, "pnpm_config_store_dir": store}
    elif tool == FrontendBuildTool.YARN:
        # Yarn 1 reads the first, Yarn 2 and later the second. YARN_CACHE_FOLDER would
        # work for both, but in Yarn 2+ it also replaces a cache committed with the project.
        ours |= {"npm_config_cache_folder": str(root / "yarn" / "v1"), "YARN_GLOBAL_FOLDER": str(root / "yarn" / "berry")}
        dropped = {"yarn_cache_folder"}
    elif tool == FrontendBuildTool.BUN:
        ours["BUN_INSTALL_CACHE_DIR"] = str(root / "bun")
    # The tools ignore the case of these names, so a host's NPM_CONFIG_CACHE could win.
    dropped |= {name.lower() for name in ours}
    return {name: value for name, value in base.items() if name.lower() not in dropped} | ours


async def sweep_download_caches() -> list[str]:
    """Bring each cache that is over its cap back under it; the names of those cleaned."""
    settings = config.get_settings()
    if not settings.workspace_cleanup_enabled:
        return []
    cleaned = []
    for name, root, cap_gb in (
        ("uv", uv_cache_dir(), settings.uv_cache_max_gb),
        ("frontend", frontend_cache_dir(), settings.frontend_cache_max_gb),
    ):
        if root is None or cap_gb <= 0 or not root.is_dir():
            continue
        if _is_account_cache(root):
            logger.warning("The %s cache %s holds a cache this account also uses: its cap is not applied", name, root)
            continue
        cap = int(cap_gb * GIB)
        if await asyncio.to_thread(disk_usage, root) > cap:
            await _clean(name, root, cap)
            cleaned.append(name)
    return cleaned


async def _clean(name: str, root: Path, cap: int) -> None:
    from app.services.build_dispatcher import no_builds

    async with no_builds():
        before = await asyncio.to_thread(disk_usage, root)
        await (_prune_uv(root) if name == "uv" else _prune_frontend(root))
        after = await asyncio.to_thread(disk_usage, root)
        emptied = after > cap
        if emptied:
            await (_empty_uv(root) if name == "uv" else asyncio.to_thread(_empty_frontend, root))
            after = await asyncio.to_thread(disk_usage, root)
    logger.log(
        logging.WARNING if after > cap else logging.INFO,
        "%s cache %s: %.2f GiB, over its cap of %.2f GiB; %.2f GiB after %s",
        name, root, before / GIB, cap / GIB, after / GIB,
        "emptying it" if emptied else "removing what was unused",
    )


async def _prune_uv(root: Path) -> None:
    await _run([config.get_settings().uv_binary, "cache", "prune"], root, {"UV_CACHE_DIR": str(root)})


async def _empty_uv(root: Path) -> None:
    await _run([config.get_settings().uv_binary, "cache", "clean"], root, {"UV_CACHE_DIR": str(root)})


async def _prune_frontend(root: Path) -> None:
    # Yarn and Bun have no command that removes only what is unused.
    for tool, command in (
        (FrontendBuildTool.NPM, ["npm", "cache", "verify"]),
        (FrontendBuildTool.PNPM, ["pnpm", "store", "prune"]),
    ):
        if (root / tool.value).is_dir() and shutil.which(command[0]):
            await _run(command, root, frontend_environment(tool, {}))


def _empty_frontend(root: Path) -> None:
    for tool in FRONTEND_TOOLS:
        if (root / tool).is_dir():
            shutil.rmtree(root / tool, onerror=_log_undeleted)


def _log_undeleted(_function, path, exc_info) -> None:
    logger.warning("Could not delete %s: %s", path, exc_info[1])


async def _run(command: list[str], root: Path, extra: Mapping[str, str]) -> None:
    """Run a tool's clean-up command. One that fails is logged: the size decides what follows.

    It runs beside the cache ``root``: uv refuses to clean a cache it is started in.
    """
    try:
        process = await _spawn(
            *command, cwd=str(root.parent), env=build_environment(extra), stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
    except OSError as error:
        logger.warning("%s could not run: %s", " ".join(command), error)
        return
    try:
        output, _ = await asyncio.wait_for(process.communicate(), COMMAND_TIMEOUT)
    except TimeoutError:
        logger.warning("%s was stopped after %.0f s", " ".join(command), COMMAND_TIMEOUT)
        return
    finally:
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
    if process.returncode:
        logger.warning("%s failed: %s", " ".join(command), output.decode(errors="replace").strip()[-500:])


def disk_usage(root: Path) -> int:
    """Bytes ``root`` takes on disk as ``du`` counts them: directories too, hard links once."""
    total = 0
    seen: set[tuple[int, int]] = set()
    for folder, _, files in os.walk(root):
        for name in (".", *files):
            try:
                info = os.lstat(os.path.join(folder, name))
            except OSError:  # deleted since the folder was listed
                continue
            if info.st_nlink > 1 and name != ".":
                if (info.st_dev, info.st_ino) in seen:
                    continue
                seen.add((info.st_dev, info.st_ino))
            total += info.st_blocks * 512
    return total


def _is_account_cache(root: Path) -> bool:
    """Whether ``root`` is, holds or lies in a cache the account's own tools use by default."""
    home = Path.home()
    cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    defaults = (
        cache / "uv", home / ".npm", cache / "yarn", home / ".yarn", cache / "pnpm", data / "pnpm", home / ".bun",
    )
    return any(root.is_relative_to(d) or d.is_relative_to(root) for d in (p.resolve() for p in defaults))


async def sweep_loop() -> None:
    """Sweep a minute after the start, then every WORKSPACE_CLEANUP_INTERVAL_HOURS.

    Apart from workspace_cleanup's loop: this one waits for running builds to end,
    and the other clean-ups should not wait with it.
    """
    await asyncio.sleep(FIRST_SWEEP_AFTER)
    while True:
        try:
            await sweep_download_caches()
        except Exception:
            logger.exception("Download cache sweep raised an exception")
        await asyncio.sleep(max(1, config.get_settings().workspace_cleanup_interval_hours) * 3600)
