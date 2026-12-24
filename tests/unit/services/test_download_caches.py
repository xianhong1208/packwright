"""
Tests for the caches of uv and the frontend tools, and their size caps.
Source: app/services/download_caches.py, build_dispatcher.no_builds

The tools are not run: a stand-in records each command and deletes only the
files the test names, all of them under tmp_path.
"""

import asyncio
import contextlib
import os
import time
from types import SimpleNamespace

import pytest

from app.schemas.task import FrontendBuildTool
from app.services import build_dispatcher, download_caches

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

MIB = 1024 * 1024


def _fill(path, mib=1):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(mib * MIB))
    return path


@pytest.fixture
def caches(mocker, monkeypatch, tmp_path):
    """Caps of 2 MiB on two cache directories, and a home of its own."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    settings = SimpleNamespace(
        workspace_cleanup_enabled=True, uv_binary="uv", build_env_passthrough_names=[],
        bootstrap_uv_cache_dir=str(tmp_path / "uv-cache"), frontend_cache_dir=str(tmp_path / "frontend-cache"),
        uv_cache_max_gb=2 / 1024, frontend_cache_max_gb=2 / 1024,
    )
    mocker.patch("app.config.get_settings", return_value=settings)
    mocker.patch("app.services.build_env.get_settings", return_value=settings)
    return SimpleNamespace(
        settings=settings, home=home, uv=tmp_path / "uv-cache", frontend=tmp_path / "frontend-cache",
    )


@pytest.fixture
def tools(caches, mocker):
    """uv, npm and pnpm: ``calls`` lists what ran, ``deletes`` maps a command to the files it removes."""
    state = SimpleNamespace(calls=[], env={}, deletes={})

    async def run(command, root, extra):
        line = " ".join(command)
        state.calls.append(line)
        state.env[line] = dict(extra)
        for path in state.deletes.get(line, []):
            path.unlink()

    mocker.patch.object(download_caches, "_run", run)
    mocker.patch.object(download_caches.shutil, "which", return_value="/usr/bin/tool")
    return state


async def test_tc_dlc_001_a_cache_under_its_cap_is_left_alone(caches, tools):
    """TC-DLC-001: nothing runs and nothing is deleted while the caches are under their caps."""
    kept = [_fill(caches.uv / "a"), _fill(caches.frontend / "npm" / "a")]
    assert await download_caches.sweep_download_caches() == []
    assert tools.calls == []
    assert all(p.exists() for p in kept)


async def test_tc_dlc_002_what_uv_no_longer_needs_goes_first(caches, tools):
    """TC-DLC-002: when uv's prune is enough, the rest of its cache stays."""
    used, unused = _fill(caches.uv / "used"), _fill(caches.uv / "unused", 2)
    tools.deletes["uv cache prune"] = [unused]
    assert await download_caches.sweep_download_caches() == ["uv"]
    assert tools.calls == ["uv cache prune"]
    assert tools.env["uv cache prune"] == {"UV_CACHE_DIR": str(caches.uv)}
    assert used.exists()


async def test_tc_dlc_003_a_cache_still_over_its_cap_is_emptied(caches, tools):
    """TC-DLC-003: uv's own clean empties a cache its prune could not bring under the cap."""
    tools.deletes["uv cache clean"] = [_fill(caches.uv / "used", 3)]
    assert await download_caches.sweep_download_caches() == ["uv"]
    assert tools.calls == ["uv cache prune", "uv cache clean"]
    assert tools.env["uv cache clean"] == {"UV_CACHE_DIR": str(caches.uv)}


async def test_tc_dlc_004_the_frontend_tools_share_one_cap(caches, tools):
    """TC-DLC-004: four caches of 1 MiB are over a cap of 2 MiB together, and all go; other files stay."""
    for tool in ("npm", "yarn", "pnpm", "bun"):
        _fill(caches.frontend / tool / "a")
    _fill(caches.frontend / "notes")
    assert await download_caches.sweep_download_caches() == ["frontend"]
    assert [p.name for p in caches.frontend.iterdir()] == ["notes"]
    assert tools.calls == ["npm cache verify", "pnpm store prune"]
    assert tools.env["npm cache verify"]["npm_config_cache"] == f"{caches.frontend}/npm"
    assert tools.env["pnpm store prune"]["pnpm_config_store_dir"] == f"{caches.frontend}/pnpm"


async def test_tc_dlc_005_the_frontend_caches_stay_when_pruning_is_enough(caches, tools):
    """TC-DLC-005: only what pnpm no longer needs is deleted when that is enough."""
    used, unused = _fill(caches.frontend / "npm" / "used"), _fill(caches.frontend / "pnpm" / "unused", 2)
    tools.deletes["pnpm store prune"] = [unused]
    assert await download_caches.sweep_download_caches() == ["frontend"]
    assert used.exists()


async def test_tc_dlc_006_no_cap_no_directory_or_no_sweep(caches, tools):
    """TC-DLC-006: a cap of 0, an empty directory setting, or the sweep turned off cleans nothing."""
    kept = [_fill(caches.uv / "a", 3), _fill(caches.frontend / "npm" / "a", 3)]
    caches.settings.workspace_cleanup_enabled = False
    assert await download_caches.sweep_download_caches() == []
    caches.settings.workspace_cleanup_enabled = True
    caches.settings.uv_cache_max_gb = 0
    caches.settings.frontend_cache_dir = ""
    assert await download_caches.sweep_download_caches() == []
    assert tools.calls == [] and all(p.exists() for p in kept)


@pytest.mark.parametrize("where", [".cache/uv", ".cache", ".cache/uv/packwright"])
async def test_tc_dlc_007_the_accounts_uv_cache_is_never_swept(caches, tools, where):
    """TC-DLC-007: a directory that is, holds or lies in the account's own cache is refused."""
    caches.settings.bootstrap_uv_cache_dir = str(caches.home / where)
    _fill(caches.home / where / "a", 3)
    assert await download_caches.sweep_download_caches() == []
    assert tools.calls == []


async def test_tc_dlc_008_the_accounts_frontend_caches_are_never_swept(caches, tools):
    """TC-DLC-008: FRONTEND_CACHE_DIR set to a folder that holds an account's cache is refused."""
    caches.settings.frontend_cache_dir = str(caches.home / ".cache")
    kept = _fill(caches.home / ".cache" / "pnpm" / "a", 3)
    assert await download_caches.sweep_download_caches() == []
    assert kept.exists()


def _tool(tmp_path, body):
    """A uv that does nothing but ``body``."""
    path = tmp_path / "uv"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


async def test_tc_dlc_009_a_failing_uv_does_not_stop_the_sweep(caches, tmp_path):
    """TC-DLC-009: uv failing leaves its cache, and the frontend caches are still cleaned."""
    caches.settings.uv_binary = _tool(tmp_path, "exit 1")
    kept, gone = _fill(caches.uv / "a", 3), _fill(caches.frontend / "yarn" / "a", 3)
    assert await download_caches.sweep_download_caches() == ["uv", "frontend"]
    assert kept.exists() and not gone.exists()


async def test_tc_dlc_010_a_hanging_tool_is_stopped(caches, tmp_path, monkeypatch):
    """TC-DLC-010: builds wait for the sweep, so a command that never ends is killed."""
    monkeypatch.setattr(download_caches, "COMMAND_TIMEOUT", 0.3)
    caches.settings.uv_binary = _tool(tmp_path, f"echo $$ > {tmp_path}/pid; exec sleep 60")
    _fill(caches.uv / "a", 3)
    await asyncio.wait_for(download_caches.sweep_download_caches(), 30)
    pid = int((tmp_path / "pid").read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)  # signal 0 only asks whether it is there


async def test_tc_dlc_021_the_tools_do_not_run_inside_the_cache(caches, tmp_path):
    """TC-DLC-021: uv fails with "The project directory is inside the cache directory" when they do."""
    caches.settings.uv_binary = _tool(tmp_path, f"pwd > {tmp_path}/pwd")
    _fill(caches.uv / "a", 3)
    await download_caches.sweep_download_caches()
    assert not (tmp_path / "pwd").read_text().startswith(str(caches.uv))


async def test_tc_dlc_022_a_missing_uv_does_not_stop_the_sweep(caches, tmp_path):
    """TC-DLC-022: uv was uninstalled; the frontend caches are still cleaned."""
    caches.settings.uv_binary = str(tmp_path / "no-uv")
    kept, gone = _fill(caches.uv / "a", 3), _fill(caches.frontend / "bun" / "a", 3)
    assert await download_caches.sweep_download_caches() == ["uv", "frontend"]
    assert kept.exists() and not gone.exists()


async def test_tc_dlc_023_the_venv_bootstrap_uses_the_uv_cache(caches, mocker, tmp_path):
    """TC-DLC-023: every uv command of the bootstrap gets the cache directory, created beforehand."""
    from app.schemas.task import BuildConfig

    caches.settings.uv_binary = _tool(tmp_path, f'[ -d "$UV_CACHE_DIR" ] && echo "$UV_CACHE_DIR" >> {tmp_path}/seen')
    caches.settings.git_auto_venv = True
    caches.settings.subprocess_path = "/usr/bin:/bin"
    caches.settings.venv_bootstrap_timeout = 30
    mocker.patch.object(build_dispatcher.task_manager, "append_log", mocker.AsyncMock())
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname = "p"\nversion = "1.0"\n')
    config = BuildConfig(project_type="backend_only", source_type="local", project_path=str(project))
    with contextlib.suppress(Exception):  # this uv creates no .venv, which the bootstrap may refuse
        await build_dispatcher._prepare_venv("t", project, config)
    assert set((tmp_path / "seen").read_text().split()) == {str(caches.uv)}


async def test_tc_dlc_011_hard_links_count_once(tmp_path):
    """TC-DLC-011: a file linked twice inside a cache takes its space once."""
    os.link(_fill(tmp_path / "a"), tmp_path / "b")
    assert MIB <= download_caches.disk_usage(tmp_path) < 1.5 * MIB


async def test_tc_dlc_020_directories_count(tmp_path):
    """TC-DLC-020: the size is what `du` says; a pnpm store has hundreds of small directories."""
    for n in range(50):
        (tmp_path / str(n)).mkdir()
    du = await asyncio.create_subprocess_exec("du", "-sk", str(tmp_path), stdout=asyncio.subprocess.PIPE)
    expected = int((await du.communicate())[0].split()[0]) * 1024
    assert download_caches.disk_usage(tmp_path) == expected > 0


async def test_tc_dlc_012_the_sweep_waits_for_builds_and_builds_for_the_sweep(caches, tools):
    """TC-DLC-012: nothing is deleted while a build runs, and no build starts during the clean-up."""
    cached = _fill(caches.uv / "a", 3)
    tools.deletes["uv cache clean"] = [cached]
    release, seen = asyncio.Event(), []

    async def build(until=None):
        async with build_dispatcher._holding_slot():
            if until:
                await until.wait()
            seen.append(cached.exists())

    running = asyncio.create_task(build(release))
    await asyncio.sleep(0)
    sweep = asyncio.create_task(download_caches.sweep_download_caches())
    await asyncio.wait({sweep}, timeout=0.5)
    assert not sweep.done() and tools.calls == []
    release.set()
    await running
    await asyncio.gather(sweep, build())
    assert seen == [True, False]


async def test_tc_dlc_013_a_full_queue_does_not_keep_the_sweep_out():
    """TC-DLC-013: with one slot and builds always waiting, the sweep gets in between two of them."""
    slot, order = asyncio.Semaphore(1), []

    async def build(n):
        async with slot, build_dispatcher._holding_slot():
            await asyncio.sleep(0.01)
            order.append(n)

    async def sweep():
        async with build_dispatcher.no_builds():
            order.append("sweep")
            await asyncio.sleep(0.05)
            order.append("swept")

    builds = [asyncio.create_task(build(n)) for n in range(4)]
    await asyncio.sleep(0)
    await asyncio.gather(sweep(), *builds)
    assert order == [0, "sweep", "swept", 1, 2, 3]


async def test_tc_dlc_014_builds_go_on_after_a_sweep_that_failed():
    """TC-DLC-014: an error during the sweep, or a cancel while it waits, lets builds start."""
    with pytest.raises(RuntimeError):
        async with build_dispatcher.no_builds():
            raise RuntimeError
    async with asyncio.timeout(5), build_dispatcher._holding_slot():
        waiting = asyncio.create_task(build_dispatcher.no_builds().__aenter__())
        await asyncio.sleep(0)
        waiting.cancel()
        await asyncio.wait({waiting})
    async with asyncio.timeout(5), build_dispatcher._holding_slot():
        pass


@pytest.mark.parametrize("tool, expected", [
    (FrontendBuildTool.NPM, {"npm_config_cache": "npm"}),
    (FrontendBuildTool.PNPM, {
        "npm_config_cache": "npm", "npm_config_store_dir": "pnpm", "pnpm_config_store_dir": "pnpm"}),
    (FrontendBuildTool.YARN, {
        "npm_config_cache": "npm", "npm_config_cache_folder": "yarn/v1", "YARN_GLOBAL_FOLDER": "yarn/berry"}),
    (FrontendBuildTool.BUN, {"npm_config_cache": "npm", "BUN_INSTALL_CACHE_DIR": "bun"}),
])
async def test_tc_dlc_015_each_tool_gets_its_own_cache(caches, tool, expected):
    """TC-DLC-015: the names each tool reads, and the host's own spelling of them does not win."""
    host = {"PATH": "/bin", "NPM_CONFIG_CACHE": "/host", "NPM_CONFIG_REGISTRY": "https://npm.example"}
    env = download_caches.frontend_environment(tool, host, download_caches.frontend_cache_dir())
    assert env == {
        "PATH": "/bin", "NPM_CONFIG_REGISTRY": "https://npm.example",
        **{name: f"{caches.frontend}/{place}" for name, place in expected.items()},
    }


async def test_tc_dlc_016_a_hosts_yarn_cache_folder_is_not_passed_on(caches):
    """TC-DLC-016: YARN_CACHE_FOLDER would send Yarn 1 elsewhere and hide a cache Yarn 2+ has in the project."""
    env = download_caches.frontend_environment(
        FrontendBuildTool.YARN, {"YARN_CACHE_FOLDER": "/host"}, download_caches.frontend_cache_dir())
    assert "YARN_CACHE_FOLDER" not in env


async def test_tc_dlc_017_an_empty_setting_leaves_the_tools_alone(caches):
    """TC-DLC-017: FRONTEND_CACHE_DIR= keeps what the host says."""
    caches.settings.frontend_cache_dir = ""
    host = {"NPM_CONFIG_CACHE": "/host"}
    root = download_caches.frontend_cache_dir()
    assert download_caches.frontend_environment(FrontendBuildTool.NPM, host, root) == host


async def test_tc_dlc_018_directories_are_absolute(caches, monkeypatch, tmp_path):
    """TC-DLC-018: a relative setting is Packwright's folder, not the project's the tool runs in."""
    monkeypatch.chdir(tmp_path)
    caches.settings.bootstrap_uv_cache_dir = "./data/uv-cache"
    assert download_caches.uv_cache_dir() == (tmp_path / "data" / "uv-cache").resolve()


async def test_tc_dlc_019_the_frontend_build_runs_with_the_cache(caches, mocker, tmp_path):
    """TC-DLC-019: the install and build commands get the environment of their tool."""
    from app.services import frontend_worker

    step = mocker.patch.object(frontend_worker, "run_step", mocker.AsyncMock(return_value=SimpleNamespace(ok=True)))
    await frontend_worker._run_command("t", ["bun", "install"], tmp_path, FrontendBuildTool.BUN)
    env = step.call_args.kwargs["env"]
    assert env["BUN_INSTALL_CACHE_DIR"] == f"{caches.frontend}/bun"
    assert env["CI"] == "true"


@pytest.fixture
def projects(caches, mocker, tmp_path):
    """Caches of isolated builds of three projects, the first unused for longest; 9 is deleted."""
    caches.settings.compile_cache_max_gb = 0
    root = tmp_path / "ws" / ".caches"
    mocker.patch.object(download_caches.isolation, "cache_root", return_value=root)
    for age, project in ((300, "1"), (200, "2"), (100, "3"), (0, "9")):
        for kind in ("uv", "compile"):
            (root / project / kind).mkdir(parents=True)
            (root / project / kind / "f").write_bytes(b"x" * MIB)
        os.utime(root / project, (time.time() - age, time.time() - age))
    rows = mocker.MagicMock()
    rows.scalars.return_value = [1, 2, 3]
    session = mocker.MagicMock()
    session.return_value.__aenter__ = mocker.AsyncMock(
        return_value=mocker.MagicMock(execute=mocker.AsyncMock(return_value=rows)))
    session.return_value.__aexit__ = mocker.AsyncMock(return_value=False)
    mocker.patch("app.database.async_session", session)
    return root


async def test_tc_dlc_024_the_longest_unused_projects_go_first(caches, projects):
    """TC-DLC-024: the cap holds for all projects together; the kinds are counted apart, and
    a deleted project's caches go whatever the size."""
    caches.settings.uv_cache_max_gb = 2.5 * MIB / download_caches.GIB
    assert await download_caches.sweep_project_caches() == ["9", "1/uv"]
    assert (projects / "1/compile/f").exists() and (projects / "2/uv/f").exists() and not (projects / "9").exists()


async def test_tc_dlc_025_a_cache_a_build_uses_stays(caches, projects):
    """TC-DLC-025: the project whose build runs now is passed over for the next one."""
    caches.settings.uv_cache_max_gb = 2.5 * MIB / download_caches.GIB
    with download_caches.isolation.hold_cache("1"):
        assert await download_caches.sweep_project_caches() == ["9", "2/uv"]


async def test_tc_dlc_026_being_cleaned_is_not_being_used(caches, projects):
    """TC-DLC-026: dropping one kind leaves the project's last use as it was, or it would
    look freshly used in the next kind and the next sweep."""
    before = (projects / "1").stat().st_mtime
    caches.settings.uv_cache_max_gb = 2.5 * MIB / download_caches.GIB
    await download_caches.sweep_project_caches()
    assert (projects / "1").stat().st_mtime == before
