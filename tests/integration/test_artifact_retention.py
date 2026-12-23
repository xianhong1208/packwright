"""
Keeping the last N artifacts of a project (#8).
Source: app/services/artifact_retention.py, app/services/workspace_cleanup.py (the sweeps),
        app/services/build_dispatcher._trim_artifacts, app/api/routes/projects.py

The real sweeps run against real files and rows: what matters is which outputs are
still on disk afterwards, since a wrong answer deletes something for good.
"""

import json
import os
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.api.routes import tasks as tasks_route
from app.config import get_settings
from app.services import artifact_retention, build_dispatcher, workspace_cleanup
from app.services.build_records import build_records_dir
from app.services.paths import docker_export_path, git_workspace

from .test_artifact_download import _db_file, _download
from .test_projects import _build, _git, _h

OLD = 400  # days: past every age limit


@pytest.fixture
def token(admin_tokens) -> str:
    return admin_tokens["access_token"]


@pytest.fixture(autouse=True)
def settings(mocker):
    """The site's number is 2 here; a test changes what it needs."""
    s = get_settings()
    mocker.patch.object(s, "artifacts_keep_per_project", 2)
    mocker.patch.object(s, "workspace_cleanup_enabled", True)  # off in tests/conftest.py
    return s


@pytest.fixture(autouse=True)
def leave_no_rows(client):
    """The dashboard lists 25 projects: the ones made here would crowd out those of other tests."""
    with sqlite3.connect(_db_file()) as con:
        builds = {r[0] for r in con.execute("SELECT task_id FROM history")}
        projects = {r[0] for r in con.execute("SELECT id FROM projects")}
    yield
    with sqlite3.connect(_db_file()) as con:
        for table, key, before in (("history", "task_id", builds), ("projects", "id", projects)):
            new = {r[0] for r in con.execute(f"SELECT {key} FROM {table}")} - before
            con.executemany(f"DELETE FROM {table} WHERE {key} = ?", [(k,) for k in new])


@pytest.fixture
def project(client, token, no_builds) -> int:
    name = f"keep-{uuid.uuid4().hex[:8]}"
    return _build(client, token, name, _git(f"https://git.example.com/{name}.git"))["project_id"]


def _output(project_id: int | None, days: float, *, docker=False, status="COMPLETED", effective=None):
    """A finished build that ended `days` ago, with its output on disk. Returns (task id, the artifact's path)."""
    task_id = str(uuid.uuid4())
    when = datetime.now(timezone.utc) - timedelta(days=days)
    config = {"source_type": "git", "project_path": "", "output_dir": "dist", "docker_enabled": docker}
    with sqlite3.connect(_db_file()) as con:
        con.execute(
            "INSERT INTO history (task_id, user_name, project_name, python_version, start_time, end_time, status,"
            " config, effective_config, project_id) VALUES (?, 'admin', 'demo', '3.13', ?, ?, ?, ?, ?, ?)",
            (task_id, f"{when:%Y-%m-%d %H:%M:%S.%f}", f"{when:%Y-%m-%d %H:%M:%S.%f}", status, json.dumps(config),
             json.dumps({"config": {**config, **effective}}) if effective else None, project_id),
        )
    if docker:
        path = docker_export_path(task_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"image")
    else:
        path = git_workspace(task_id)
        (path / "dist").mkdir(parents=True)
        (path / "dist" / "app").write_bytes(b"built")
    os.utime(path, (time.time() - days * 86400,) * 2)
    return task_id, path


def _keep(client, token, project_id, number):
    r = client.put(f"/api/projects/{project_id}", json={"keep_artifacts": number}, headers=_h(token))
    assert r.status_code == 200, r.text
    return r.json()


def _sweep(client):
    client.portal.call(workspace_cleanup.sweep_workspaces)
    client.portal.call(workspace_cleanup.sweep_docker_images)


@pytest.mark.integration
@pytest.mark.parametrize("docker", [False, True])
def test_tc_int_129_the_newest_n_stay_whatever_their_age(client, project, docker):
    """TC-INT-129: the newest two outputs of a project stay although they are past the age limit; the third goes
    although it would be young enough in another project."""
    kept = [_output(project, OLD + i, docker=docker)[1] for i in range(2)]
    surplus = _output(project, OLD + 5, docker=docker)[1]
    _sweep(client)
    assert [p.exists() for p in kept] == [True, True]
    assert not surplus.exists()

    newer = [_output(project, 0.01 * i, docker=docker)[1] for i in range(1, 3)]
    _sweep(client)
    assert [p.exists() for p in newer + kept] == [True, True, False, False]


@pytest.mark.integration
def test_tc_int_130_what_the_count_does_not_decide_goes_by_age(client, project):
    """TC-INT-130: builds of no project and failed builds keep the age limits, and neither they nor a running build
    take one of the project's places."""
    unfiled_old, unfiled_new = _output(None, OLD)[1], _output(None, 1)[1]
    image_old, image_new = _output(None, OLD, docker=True)[1], _output(None, 1, docker=True)[1]
    failed_old, failed_new = _output(project, OLD, status="FAILED")[1], _output(project, 1, status="FAILED")[1]
    running = _output(project, OLD, status="RUNNING")[1]
    kept = [_output(project, 100 + i)[1] for i in range(2)]

    _sweep(client)

    assert not any(p.exists() for p in (unfiled_old, image_old, failed_old))
    assert all(p.exists() for p in (unfiled_new, image_new, failed_new, running, *kept))


@pytest.mark.integration
def test_tc_int_131_only_outputs_that_exist_are_counted(client, project):
    """TC-INT-131: a newer build whose output is gone does not push out one that can still be downloaded."""
    _, gone = _output(project, 1)
    workspace_cleanup._safe_rmtree(gone)
    _output(project, 2, effective={"docker_enabled": True})  # its workspace is there, its image is not
    kept = [_output(project, 100 + i)[1] for i in range(2)]
    _sweep(client)
    assert all(p.exists() for p in kept)


@pytest.mark.integration
def test_tc_int_132_an_image_is_counted_not_its_workspace(client, project):
    """TC-INT-132: a Docker build (packwright.toml may make it one) has one artifact, its image. A workspace it left
    behind goes by age."""
    task_id, workspace = _output(project, OLD, effective={"docker_enabled": True})
    image = docker_export_path(task_id)
    image.parent.mkdir(parents=True, exist_ok=True)
    image.write_bytes(b"image")
    os.utime(image, (time.time() - OLD * 86400,) * 2)
    other = _output(project, OLD + 1)[1]
    _sweep(client)
    assert image.exists() and other.exists()
    assert not workspace.exists()


@pytest.mark.integration
def test_tc_int_133_a_project_sets_its_own_number(client, token, project):
    """TC-INT-133: a project's number wins over the site's, null goes back to it, 0 means by age, and leaving it out
    of an update changes nothing."""
    assert _keep(client, token, project, None)["keep_artifacts_default"] == 2
    outputs = [_output(project, 100 + i)[1] for i in range(4)]

    assert _keep(client, token, project, 3)["keep_artifacts"] == 3
    assert client.put(f"/api/projects/{project}", json={}, headers=_h(token)).json()["keep_artifacts"] == 3
    _sweep(client)
    assert [p.exists() for p in outputs] == [True, True, True, False]

    assert _keep(client, token, project, None)["keep_artifacts"] is None
    _sweep(client)
    assert [p.exists() for p in outputs] == [True, True, False, False]

    fresh = [_output(project, 0.1 * i)[1] for i in range(1, 5)]
    _keep(client, token, project, 0)
    _sweep(client)
    assert [p.exists() for p in fresh + outputs] == [True] * 4 + [False] * 4


@pytest.mark.integration
@pytest.mark.parametrize("number", [-1, 1001, "many"])
def test_tc_int_134_a_number_that_makes_no_sense_is_refused(client, token, project, number):
    """TC-INT-134: a negative, huge or non-numeric count gets 422."""
    r = client.put(f"/api/projects/{project}", json={"keep_artifacts": number}, headers=_h(token))
    assert r.status_code == 422


@pytest.mark.integration
def test_tc_int_135_a_finished_build_trims_only_its_own_project(client, token, project, no_builds, mocker):
    """TC-INT-135: after a build passes, its project's surplus goes at once, says so in the log, and leaves other
    projects, records and history alone. A failed build trims nothing."""
    other = _build(client, token, f"o-{uuid.uuid4().hex[:8]}", _git(f"https://git.example.com/{uuid.uuid4().hex}.git"))["project_id"]
    others = [_output(other, 100 + i)[1] for i in range(3)]
    mine = [_output(project, 100 + i) for i in range(3)]
    images = [_output(project, 200 + i, docker=True)[1] for i in range(2)]
    record = build_records_dir(mine[2][0]) / "SHA256SUMS"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("x")

    log = mocker.patch.object(build_dispatcher.task_manager, "append_log", mocker.AsyncMock())
    state = mocker.Mock(status="failed", project_id=project)
    mocker.patch.object(build_dispatcher.task_manager, "get_task", mocker.AsyncMock(return_value=state))
    client.portal.call(build_dispatcher._trim_artifacts, "t")
    assert mine[2][1].exists()

    state.status = "completed"
    client.portal.call(build_dispatcher._trim_artifacts, "t")

    assert [p.exists() for _, p in mine] == [True, True, False]
    assert not any(p.exists() for p in images)
    assert all(p.exists() for p in others)
    assert "Removed 3 older artifacts" in log.await_args.args[1]
    assert record.exists()
    assert client.get(f"/api/history/{mine[2][0]}", headers=_h(token)).status_code == 200
    r = _download(client, {"access_token": token}, mine[2][0])
    assert r.status_code == 404 and "cleaned up" in r.json()["detail"]


@pytest.mark.integration
@pytest.mark.parametrize("off", ["workspace_cleanup_enabled", "docker_images_cleanup_enabled"])
def test_tc_int_136_turned_off_cleanup_deletes_nothing(client, project, settings, mocker, off):
    """TC-INT-136: with a cleanup turned off, the count does not delete that kind either."""
    docker = off.startswith("docker")
    mocker.patch.object(settings, off, False)
    outputs = [_output(project, 100 + i, docker=docker)[1] for i in range(3)]
    client.portal.call(artifact_retention.trim_project, project)
    _sweep(client)
    assert all(p.exists() for p in outputs)


@pytest.mark.integration
def test_tc_int_137_a_download_under_way_is_not_cut_short(client, token, project, mocker):
    """TC-INT-137: an output being packed for a download stays until it has been sent."""
    outputs = [_output(project, 100 + i) for i in range(3)]
    task_id, path = outputs[2]
    still_there = []
    real_open = tasks_route.tarfile.open

    def packing(*args, **kwargs):  # runs in the thread that packs the archive, before it reads anything
        client.portal.call(artifact_retention.trim_project, project)
        still_there.append(path.exists())
        return real_open(*args, **kwargs)

    mocker.patch.object(tasks_route.tarfile, "open", side_effect=packing)
    r = _download(client, {"access_token": token}, task_id)

    assert still_there == [True]
    assert r.status_code == 200 and r.content
    client.portal.call(artifact_retention.trim_project, project)
    assert not path.exists()


@pytest.mark.integration
def test_tc_int_138_no_database_no_deletion(client, project, mocker):
    """TC-INT-138: when the projects' numbers cannot be read, a sweep deletes nothing rather than going by age."""
    outputs = [_output(project, OLD, docker=d)[1] for d in (False, True)]
    mocker.patch.object(artifact_retention, "verdicts", side_effect=RuntimeError("database is gone"))
    client.portal.call(workspace_cleanup.sweep_workspaces)
    with pytest.raises(RuntimeError):
        client.portal.call(workspace_cleanup.sweep_docker_images)
    assert all(p.exists() for p in outputs)
