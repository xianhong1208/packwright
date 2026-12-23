"""
Unit tests for the environment Nuitka runs in when there is no .venv-pyXYZ (#53).
Source: app/services/nuitka_toolchain.py, and its use in app/services/nuitka_worker.py
"""

import subprocess
import sys
from pathlib import Path

import pytest

from app.schemas.task import BuildConfig
from app.services import nuitka_worker
from app.services.nuitka_toolchain import isolated_python


def _imports(python: str, module: str) -> bool:
    return subprocess.run([python, "-c", f"import {module}"], capture_output=True, check=False).returncode == 0


@pytest.mark.unit
def test_tc_tch_001_only_nuitka_is_importable(tmp_path):
    """TC-TCH-001: the environment runs this Python with Nuitka and zstandard, and has none of Packwright's packages."""
    python = isolated_python(tmp_path / "cache")

    assert _imports(python, "nuitka")
    assert _imports(python, "zstandard")
    for module in ("bcrypt", "cryptography", "fastapi", "sqlalchemy", "pip"):
        assert not _imports(python, module), module
    version = subprocess.run([python, "-c", "import sys; print(sys.version)"], capture_output=True, text=True, check=True)
    assert version.stdout.strip() == sys.version.strip()


@pytest.mark.unit
def test_tc_tch_002_it_is_made_once(tmp_path):
    """TC-TCH-002: a second build gets the same path (ccache keys on it) without rebuilding, and nothing is left behind."""
    first = isolated_python(tmp_path)
    marker = Path(first).parent / "marker"
    marker.touch()

    assert isolated_python(tmp_path) == first
    assert marker.exists()
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.unit
@pytest.mark.parametrize("broken", ["bin/python", "lib/python*/site-packages/nuitka"])
def test_tc_tch_003_a_broken_one_is_rebuilt(tmp_path, broken):
    """TC-TCH-003: a link that no longer leads anywhere (Packwright moved, its Python was replaced) is repaired."""
    python = isolated_python(tmp_path)
    link = next(Path(python).parent.parent.glob(broken))
    link.unlink()
    link.symlink_to(tmp_path / "gone")

    assert isolated_python(tmp_path) == python
    assert _imports(python, "nuitka")


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("pack_mode", ["full", "external"])
@pytest.mark.parametrize("project_has_it", [True, False])
async def test_tc_tch_004_a_build_never_runs_in_packwrights_environment(tmp_path, mocker, pack_mode, project_has_it):
    """TC-TCH-004: with no .venv-pyXYZ, the compile command starts an interpreter that cannot import Packwright's
    packages, and zstandard is excluded in Full mode only when the project does not install it."""
    project = tmp_path / "project"
    site_packages = project / ".venv" / "lib" / "python3.13" / "site-packages"
    site_packages.mkdir(parents=True)
    (project / "main.py").write_text("print('hi')\n")
    if project_has_it:
        (site_packages / "zstandard").mkdir()

    tm = nuitka_worker.task_manager
    for name in ("append_log", "set_stage", "set_result", "update_task", "set_process"):
        mocker.patch.object(tm, name, mocker.AsyncMock())
    mocker.patch.object(nuitka_worker, "_APP_ROOT", tmp_path / "no-toolchains-here")
    step = mocker.patch.object(nuitka_worker, "run_step", mocker.AsyncMock(side_effect=RuntimeError("stop here")))

    await nuitka_worker.run_nuitka_build(
        "task-toolchain", BuildConfig(project_path=str(project), source_type="local", pack_mode=pack_mode), db=None
    )

    cmd = step.await_args.args[1]
    assert _imports(cmd[0], "nuitka")
    assert not _imports(cmd[0], "bcrypt")
    # External mode always leaves it out: the project's copy goes to libs/.
    assert ("--nofollow-import-to=zstandard" in cmd) is (pack_mode == "external" or not project_has_it)
    assert cmd.count("--nofollow-import-to=zstandard") <= 1


@pytest.mark.unit
def test_tc_tch_005_a_toolchain_package_asked_for_by_name_is_kept(tmp_path):
    """TC-TCH-005: excluded with its submodules and without Nuitka's guard, so it is missing the ordinary way;
    not excluded when Include packages names it."""

    def cmd(include: str) -> list[str]:
        return nuitka_worker.build_nuitka_command(
            BuildConfig(project_path=str(tmp_path), pack_mode="full", include_packages=include),
            nuitka_python="python", project_path=tmp_path, output_dir=tmp_path, entry_point=tmp_path / "main.py",
            output_name="app", jobs=1, debug=False, lazy_packages=[], stdlib=None, installed_packages=[],
            toolchain_only=["zstandard"],
        ).cmd

    excluded = cmd("")
    assert "--nofollow-import-to=zstandard" in excluded
    assert "--nofollow-import-to=zstandard.*" in excluded
    assert "--no-deployment-flag=excluded-module-usage" in excluded
    assert not [a for a in cmd("zstandard") if a.startswith("--nofollow-import-to")]


@pytest.mark.unit
def test_tc_tch_006_a_project_without_a_venv_has_no_packages(tmp_path):
    """TC-TCH-006: get_installed_packages does not answer with Packwright's own packages."""
    assert nuitka_worker.get_installed_packages(tmp_path / ".venv") == []
