"""
Unit tests for a build's SHA256SUMS, manifest and SBOM files.
Source: app/services/build_records
"""

import json
import subprocess
import uuid
from types import SimpleNamespace

import pytest

from app.schemas.task import BuildConfig, ProjectType, TaskStatus
from app.services import build_records
from app.services.paths import build_records_dir, docker_export_path
from app.services.process_runner import StepResult

SECRET = "sk-do-not-publish"


@pytest.fixture
def build(mocker, tmp_path):
    """Write the records of a frontend build of ``tmp_path``; returns (folder, result, log)."""
    tm = build_records.task_manager
    log: list[str] = []
    mocker.patch.object(tm, "update_task", mocker.AsyncMock())
    mocker.patch.object(tm, "append_log", mocker.AsyncMock(side_effect=lambda _t, line: log.append(line)))
    merge = mocker.patch.object(tm, "merge_result", mocker.AsyncMock())

    async def _run(image_id=None, status=TaskStatus.RUNNING, **config):
        task_id = str(uuid.uuid4())
        mocker.patch.object(tm, "get_task", mocker.AsyncMock(return_value=SimpleNamespace(
            status=status, project_name="shop", commit_sha="a" * 40, trigger="tag", result=None)))
        if config.get("docker_enabled"):
            docker_export_path(task_id).parent.mkdir(parents=True, exist_ok=True)
            docker_export_path(task_id).write_bytes(b"image")
        cfg = BuildConfig(**{"project_type": ProjectType.FRONTEND_ONLY, "project_path": str(tmp_path),
                             "frontend_dir": ".", "output_dir": "dist", "version": "1.2.0", **config})
        await build_records.write_records(task_id, cfg, mocker.MagicMock(), image_id)
        result = merge.await_args.args[1]["records"] if merge.await_args else None
        return build_records_dir(task_id), result, log

    (tmp_path / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "dist" / "index.html").write_text("<html></html>")
    (tmp_path / "dist" / "assets" / "app.js").write_text("x")
    (tmp_path / "package.json").write_text('{"name": "web"}')
    return _run


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_001_sums_verify_where_the_archive_is_unpacked(build, tmp_path):
    """TC-REC-001: sha256sum itself accepts the file, and it covers every output file
    plus the manifest and SBOM; a link has no content of its own to sum."""
    (tmp_path / "dist" / "link").symlink_to("index.html")
    folder, result, _ = await build()
    for name in build_records.FILES:
        (tmp_path / name).write_bytes((folder / name).read_bytes())
    check = subprocess.run(["sha256sum", "-c", "--strict", "SHA256SUMS"], cwd=tmp_path, capture_output=True, text=True)
    assert check.returncode == 0, check.stderr
    assert check.stdout.count(": OK") == 4
    assert result["files"] == ["SHA256SUMS", "manifest.json", "sbom.cdx.json"] and result["error"] is None
    assert sorted(p.name for p in folder.iterdir()) == sorted(build_records.FILES)
    assert not (tmp_path / "dist" / "sbom.cdx.json").exists()


@pytest.mark.unit
def test_tc_rec_008_a_name_cannot_forge_a_line():
    """TC-REC-008: a newline or backslash is written as GNU sha256sum writes it (checked
    against 9.4; the sha256sum of Ubuntu 26.04 does not read such lines back)."""
    assert build_records.sums_line("ab", "dist/odd\nname\\.txt") == "\\ab  dist/odd\\nname\\\\.txt\n"
    assert build_records.sums_line("ab", "dist/a b.txt") == "ab  dist/a b.txt\n"


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_002_the_manifest_holds_no_secret_or_server_path(build, tmp_path):
    """TC-REC-002: where it came from is there; env values, URL credentials and the
    build server's folders are not."""
    folder, _, _ = await build(
        source_type="git", git_url=f"https://bot:{SECRET}@git.example.com/shop.git", git_ref="v1.2.0",
        frontend_env_content=f"KEY={SECRET}", docker_env_vars=f"KEY={SECRET}",
    )
    text = "".join((folder / n).read_text() for n in build_records.FILES)
    assert SECRET not in text and str(tmp_path) not in text
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["source"] == {"type": "git", "url": "https://git.example.com/shop.git",
                                  "ref": "v1.2.0", "commit": "a" * 40}
    assert (manifest["project"], manifest["version"], manifest["trigger"]) == ("shop", "1.2.0", "tag")


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_003_a_failure_leaves_the_build_alone(build, mocker):
    """TC-REC-003: the error is on the result and in the log, nothing half-written stays,
    and nothing is raised into the build."""
    mocker.patch.object(build_records.sbom, "document", side_effect=RuntimeError("boom"))
    folder, result, log = await build()
    assert result["files"] == [] and "boom" in result["error"]
    assert not folder.exists() and any("boom" in line for line in log)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_004_a_cancelled_build_gets_none(build):
    """TC-REC-004: Cancel during the last step writes nothing."""
    folder, result, _ = await build(status=TaskStatus.CANCELLED)
    assert result is None and not folder.exists()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_005_an_image_is_listed_by_its_download_name(build, mocker):
    """TC-REC-005: Docker: the exported file is summed, and Syft's packages are added,
    scanned by image id rather than by a tag that can move."""
    mocker.patch.object(build_records.shutil, "which", return_value="/usr/local/bin/syft")

    async def syft(_task, cmd, **_kwargs):
        target = cmd[-1].partition("=")[2]
        with open(target, "w") as f:
            json.dump({"components": [{"type": "library", "name": "zlib1g", "version": "1", "purl": "pkg:deb/debian/zlib1g@1"}]}, f)
        return StepResult(0)

    step = mocker.patch.object(build_records, "run_step", side_effect=syft)
    folder, result, _ = await build(image_id="sha256:abc", docker_enabled=True, docker_image_name="team/shop")
    assert "docker:sha256:abc" in step.call_args.args[1]
    assert (folder / "SHA256SUMS").read_text().splitlines()[0].endswith("  team_shop-1.2.0.tar.gz")
    assert "zlib1g" in (folder / "sbom.cdx.json").read_text() and result["components"] == 1


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("installed, outcome, expected", [
    (False, None, "not installed"),
    (True, StepResult(1), "failed"),
    (True, StepResult(None, timed_out=True), "longer than 15 minutes"),
])
async def test_tc_rec_006_a_missing_scan_is_said(build, mocker, installed, outcome, expected):
    """TC-REC-006: no Syft, or a failed scan: the rest is written and the gap is named."""
    mocker.patch.object(build_records.shutil, "which", return_value="/syft" if installed else None)
    mocker.patch.object(build_records, "run_step", mocker.AsyncMock(return_value=outcome))
    folder, result, _ = await build(image_id="sha256:abc", docker_enabled=True, docker_image_name="shop")
    assert result["files"] and any(expected in n for n in result["notes"])
    assert expected in (folder / "sbom.cdx.json").read_text()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_tc_rec_007_a_build_into_the_project_folder_is_not_summed(build):
    """TC-REC-007: with no output directory the archive is the whole project, .venv and all."""
    folder, result, _ = await build(output_dir="")
    assert [line.split("  ")[1] for line in (folder / "SHA256SUMS").read_text().splitlines()] == ["manifest.json", "sbom.cdx.json"]
    assert any("project folder itself" in n for n in result["notes"])
