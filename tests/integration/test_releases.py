"""
Publishing builds to a release (#10).
Source: app/api/routes/releases.py, app/services/releases.py

Everything is real but the server at the other end: Forge.publish is replaced by
one that keeps the files it was given. tests/unit/services/test_forge.py covers it.
"""

import hashlib
import io
import json
import sqlite3
import tarfile
import threading
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.models.release_target import ReleaseTarget
from app.services import artifact_retention, publishing, releases
from app.services.build_records import build_records_dir
from app.services.crypto import decrypt_secret
from app.services.forge import Forge, Published, ReleaseError
from app.services.paths import docker_export_path, git_workspace

from .test_api_tokens import _new as _new_api_token
from .test_artifact_download import _db_file
from .test_projects import _build, _git, _h, _viewer

pytestmark = pytest.mark.integration

REPO = "https://github.com/acme/shop"
TOKEN = "github_pat_0123456789WXYZ"


@pytest.fixture
def token(admin_tokens) -> str:
    return admin_tokens["access_token"]


@pytest.fixture(autouse=True)
def leave_no_rows(client):
    """The dashboard lists 25 projects: the ones made here would crowd out those of other tests."""
    tables = (("history", "task_id"), ("release_targets", "project_id"), ("image_targets", "project_id"), ("projects", "id"))
    with sqlite3.connect(_db_file()) as con:
        before = {t: {r[0] for r in con.execute(f"SELECT {k} FROM {t}")} for t, k in tables}
    yield
    with sqlite3.connect(_db_file()) as con:
        for table, key in tables:
            new = {r[0] for r in con.execute(f"SELECT {key} FROM {table}")} - before[table]
            con.executemany(f"DELETE FROM {table} WHERE {key} = ?", [(k,) for k in new])


@pytest.fixture
def project(client, token, no_builds) -> SimpleNamespace:
    name = f"rel-{uuid.uuid4().hex[:8]}"
    url = f"https://git.example.com/acme/{name}.git"
    return SimpleNamespace(id=_build(client, token, name, _git(url))["project_id"], url=url)


@pytest.fixture
def forge(mocker):
    """What was published: (repository, token, tag, {name: content}, draft, commit)."""
    state = SimpleNamespace(published=[], error=None, wait=None)

    def publish(self, tag, files, *, draft, commit=None):
        if state.wait:
            assert state.wait.wait(10)
        if state.error:
            raise state.error
        state.published.append(SimpleNamespace(
            url=self.repository.url, token=self._http.headers["authorization"], tag=tag, draft=draft, commit=commit,
            files={f.name: f.read_bytes() for f in files}))
        return Published(url=f"{self.repository.url}/releases/{tag}", draft=draft)

    mocker.patch.object(Forge, "publish", publish)
    return state


def _set(client, session, project_id, **change):
    return client.put(f"/api/projects/{project_id}/release-target", headers=_h(session),
                      json={"kind": "github", "url": REPO, "token": TOKEN, **change})


def _finished(project, *, status="COMPLETED", docker=False, output=True, version="1.2.0", user="admin", **config):
    """A finished build of the project with its output, and its records, on disk."""
    task_id = str(uuid.uuid4())
    config = {"source_type": "git", "git_url": project.url, "git_ref": "main", "git_ref_type": "branch", "project_path": "",
              "output_dir": "dist", "output_name": "shop", "docker_enabled": docker, **config}
    with sqlite3.connect(_db_file()) as con:
        con.execute(
            "INSERT INTO history (task_id, user_name, project_name, python_version, start_time, status, config, version,"
            " project_id, commit_sha) VALUES (?, ?, 'shop', '3.13', '2026-12-23 00:00:00', ?, ?, ?, ?, ?)",
            (task_id, user, status, json.dumps(config), version, project.id, "c" * 40),
        )
    if output and docker:
        docker_export_path(task_id).parent.mkdir(parents=True, exist_ok=True)
        docker_export_path(task_id).write_bytes(b"image")
    elif output:
        (git_workspace(task_id) / "dist").mkdir(parents=True)
        (git_workspace(task_id) / "dist" / "app").write_bytes(b"built")
    build_records_dir(task_id).mkdir(parents=True)
    for name in ("SHA256SUMS", "manifest.json", "sbom.cdx.json"):
        (build_records_dir(task_id) / name).write_text(name)
    return task_id


def _release(client, token, task_id) -> dict:
    r = client.get(f"/api/history/{task_id}/release", headers=_h(token))
    assert r.status_code == 200, r.text
    return r.json()


def _settled(client, token, task_id) -> dict:
    deadline = time.monotonic() + 10
    while (release := _release(client, token, task_id))["publishing"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return release


def _publish(client, token, task_id, tag="v1.2.0"):
    return client.post(f"/api/history/{task_id}/release", json={"tag": tag}, headers=_h(token))


def test_tc_int_139_the_token_is_stored_encrypted_and_never_shown(client, token, project):
    """TC-INT-139: the answer has its last characters only; the row has it encrypted; setting it is audited without it."""
    assert client.get(f"/api/projects/{project.id}/release-target", headers=_h(token)).json() is None
    r = _set(client, token, project.id, url=f"{REPO}.git")
    assert r.status_code == 200, r.text
    assert TOKEN not in r.text
    assert (r.json()["url"], r.json()["token_hint"], r.json()["on_tag"], r.json()["draft"]) == (REPO, "WXYZ", True, True)
    with sqlite3.connect(_db_file()) as con:
        [stored] = con.execute("SELECT token_encrypted FROM release_targets WHERE project_id = ?", (project.id,)).fetchone()
        details = con.execute("SELECT details FROM audit_logs WHERE action = 'release_target_set'").fetchall()
    assert TOKEN not in stored and decrypt_secret(stored) == TOKEN
    assert details and TOKEN not in str(details)


def test_tc_int_140_the_stored_token_never_goes_to_another_server(client, token, project):
    """TC-INT-140: other settings and another repository of the same server keep it; another server or service needs
    a new one, or whoever edits the address could collect it."""
    assert _set(client, token, project.id, token=None).status_code == 422
    _set(client, token, project.id)
    r = _set(client, token, project.id, token=None, url="https://github.com/acme/other", draft=False)
    assert r.status_code == 200 and r.json()["token_hint"] == "WXYZ" and r.json()["draft"] is False
    for change in ({"url": "https://evil.example.com/acme/shop"}, {"kind": "gitea"}):
        r = _set(client, token, project.id, token=None, **change)
        assert r.status_code == 422 and "another server" in r.json()["detail"]
    assert _set(client, token, project.id, url="https://github.com/acme").status_code == 422


def test_tc_int_141_only_the_creator_or_a_manager_sets_it_and_publishes(client, token, project, forge):
    """TC-INT-141: another builder sees where a project publishes but cannot change it, check it, or publish, not even
    a build of their own; an API token reaches none of it."""
    _set(client, token, project.id)
    other = _viewer(client, token, f"rel-{uuid.uuid4().hex[:8]}")
    name = client.get("/auth/me", headers=_h(other)).json()["username"]
    base = f"/api/projects/{project.id}/release-target"
    assert client.get(base, headers=_h(other)).json()["url"] == REPO
    assert _set(client, other, project.id).status_code == 403
    assert client.post(f"{base}/check", headers=_h(other)).status_code == 403
    assert client.delete(base, headers=_h(other)).status_code == 403
    own, admins = _finished(project, user=name), _finished(project)
    assert _release(client, other, own)["can_publish"] is False
    assert _publish(client, other, own).status_code == 403
    assert client.get(f"/api/history/{admins}/release", headers=_h(other)).status_code == 403
    assert _publish(client, other, admins).status_code == 403

    api = _new_api_token(client, token)["token"]
    assert client.get(base, headers=_h(api)).status_code == 403
    assert _publish(client, api, admins).status_code == 403
    assert forge.published == []


def test_tc_int_142_publishing_by_hand_attaches_the_download_its_sum_and_the_sbom(client, token, project, forge):
    """TC-INT-142: under the version by default; the archive holds the output and its records."""
    _set(client, token, project.id)
    task_id = _finished(project)
    before = _release(client, token, task_id)
    assert (before["can_publish"], before["suggested_tag"], before["last"]) == (True, "1.2.0", None)

    r = _publish(client, token, task_id)
    assert r.status_code == 202 and r.json()["publishing"] is True
    last = _settled(client, token, task_id)["last"]

    [sent] = forge.published
    assert (sent.url, sent.token, sent.tag, sent.draft, sent.commit) == (REPO, f"Bearer {TOKEN}", "v1.2.0", True, None)
    archive = sent.files["shop-1.2.0.tar.gz"]
    names = tarfile.open(fileobj=io.BytesIO(archive)).getnames()
    assert {"dist/app", "SHA256SUMS", "manifest.json", "sbom.cdx.json"} <= set(names)
    assert sent.files["shop-1.2.0.tar.gz.sha256"].decode() == f"{hashlib.sha256(archive).hexdigest()}  shop-1.2.0.tar.gz\n"
    assert set(sent.files) == {"shop-1.2.0.tar.gz", "shop-1.2.0.tar.gz.sha256", "shop-1.2.0.sbom.cdx.json"}
    assert last["ok"] and last["by"] == "admin" and last["draft"] and last["url"].endswith("/v1.2.0")
    assert sorted(last["files"]) == sorted(sent.files)
    assert not (publishing.scratch() / task_id).exists()


@pytest.mark.parametrize("relative", [False, True])
def test_tc_int_143_a_docker_build_publishes_its_image_file(client, token, project, forge, mocker, monkeypatch, relative):
    """TC-INT-143: the exported image as it is, not packed again; also from a relative folder, which is the default."""
    if relative:
        images = Path(get_settings().docker_images_dir).resolve()
        images.mkdir(parents=True, exist_ok=True)
        monkeypatch.chdir(images.parent)
        mocker.patch.object(get_settings(), "docker_images_dir", f"./{images.name}")
    _set(client, token, project.id)
    task_id = _finished(project, docker=True, docker_image_name="shop-api")
    _publish(client, token, task_id)
    assert _settled(client, token, task_id)["last"]["ok"]
    assert forge.published[0].files["shop-api-1.2.0.tar.gz"] == b"image"
    assert docker_export_path(task_id).read_bytes() == b"image"


def test_tc_int_144_a_failed_attempt_is_kept_and_can_be_repeated(client, token, project, forge):
    """TC-INT-144: the build stays passed; the reason is on it; the next attempt replaces the record."""
    _set(client, token, project.id)
    task_id = _finished(project)
    forge.error = ReleaseError("The release v1.2.0 already has shop-1.2.0.tar.gz")
    _publish(client, token, task_id)
    last = _settled(client, token, task_id)["last"]
    assert not last["ok"] and "already has" in last["error"]
    assert client.get(f"/api/history/{task_id}", headers=_h(token)).json()["status"] == "completed"
    forge.error = RuntimeError("surprise")
    _publish(client, token, task_id)
    assert "surprise" in _settled(client, token, task_id)["last"]["error"]
    forge.error = None
    _publish(client, token, task_id)
    assert _settled(client, token, task_id)["last"]["ok"]


def test_tc_int_145_what_cannot_be_published(client, token, project, forge):
    """TC-INT-145: no repository, a failed build, an output that is gone, or something that is not a tag name."""
    task_id = _finished(project)
    assert _release(client, token, task_id)["repository"] is None
    assert _publish(client, token, task_id).status_code == 409
    _set(client, token, project.id)
    assert _publish(client, token, _finished(project, status="FAILED")).status_code == 409
    assert _publish(client, token, _finished(project, output=False)).status_code == 409
    for tag in ("", " ", "a b", "-x", "a..b", "x.lock", "a:b", ".x", "x/", "@"):
        assert _publish(client, token, task_id, tag).status_code == 422, tag
    assert forge.published == []


def test_tc_int_146_the_output_is_safe_while_it_is_published(client, token, project, forge, mocker):
    """TC-INT-146: a project that keeps one artifact does not delete the one being uploaded; a second click is refused."""
    mocker.patch.object(get_settings(), "workspace_cleanup_enabled", True)  # off in tests/conftest.py
    _set(client, token, project.id)
    client.put(f"/api/projects/{project.id}", json={"keep_artifacts": 1}, headers=_h(token))
    task_id = _finished(project)
    with sqlite3.connect(_db_file()) as con:
        con.execute("UPDATE history SET start_time = '2020-01-01 00:00:00' WHERE task_id = ?", (task_id,))
    _finished(project)
    forge.wait = threading.Event()
    _publish(client, token, task_id)
    client.portal.call(artifact_retention.trim_project, project.id)
    assert (git_workspace(task_id) / "dist" / "app").exists()
    assert _publish(client, token, task_id).status_code == 409
    forge.wait.set()
    assert _settled(client, token, task_id)["last"]["ok"]
    client.portal.call(artifact_retention.trim_project, project.id)
    assert not git_workspace(task_id).exists()


def _after_build(client, token, task_id):
    client.portal.call(releases.publish_tag_build, task_id)
    return _settled(client, token, task_id)["last"]


def test_tc_int_147_a_passed_tag_build_publishes_itself(client, token, project, forge):
    """TC-INT-147: to the release of the tag, not of the version; public when the project says so."""
    _set(client, token, project.id, draft=False)
    last = _after_build(client, token, _finished(project, git_ref="v2.0.0", git_ref_type="tag"))
    assert last["ok"] and last["tag"] == "v2.0.0" and last["draft"] is False
    assert forge.published[0].tag == "v2.0.0"


@pytest.mark.parametrize("case", ["branch", "failed", "off", "no target", "another repository"])
def test_tc_int_148_no_other_build_publishes_itself(client, token, project, forge, case):
    """TC-INT-148: least of all one that an override pointed at someone else's code."""
    if case != "no target":
        _set(client, token, project.id, on_tag=case != "off")
    config = {"git_ref": "v2.0.0", "git_ref_type": "branch" if case == "branch" else "tag"}
    if case == "another repository":
        config["git_url"] = "https://evil.example.com/shop.git"
    task_id = _finished(project, status="FAILED" if case == "failed" else "COMPLETED", **config)
    assert _after_build(client, token, task_id) is None
    assert forge.published == []


def test_tc_int_149_the_commit_goes_along_only_to_the_source_repository(client, token, project, forge):
    """TC-INT-149: a tag the server has to create is put on the commit that was built; another repository has no such commit."""
    _set(client, token, project.id, kind="gitea", url=project.url)
    _publish(client, token, task_id := _finished(project))
    _settled(client, token, task_id)
    assert forge.published[0].commit == "c" * 40


def test_tc_int_152_a_page_never_sees_neither_running_nor_done(client, token, project, forge, mocker):
    """TC-INT-152: publishing that ends while the page's request reads the build is still reported as running, so the
    page asks again."""
    from app.api.routes import releases as route

    _set(client, token, project.id)
    task_id = _finished(project)
    read = route.build_for

    async def ends_after_the_read(*args):
        found = await read(*args)
        releases.publisher.running.discard(task_id)
        return found

    mocker.patch.object(route, "build_for", ends_after_the_read)
    releases.publisher.running.add(task_id)
    assert _release(client, token, task_id)["publishing"] is True
    assert _release(client, token, task_id)["publishing"] is False


def test_tc_int_150_deleting(client, token, project, forge):
    """TC-INT-150: removing the repository stops publishing; deleting a project deletes its token."""
    _set(client, token, project.id)
    assert client.delete(f"/api/projects/{project.id}/release-target", headers=_h(token)).status_code == 204
    assert client.get(f"/api/projects/{project.id}/release-target", headers=_h(token)).json() is None
    _set(client, token, project.id)
    assert client.delete(f"/api/projects/{project.id}", headers=_h(token)).status_code in (200, 204)
    with sqlite3.connect(_db_file()) as con:
        assert con.execute(f"SELECT count(*) FROM {ReleaseTarget.__tablename__} WHERE project_id = ?", (project.id,)).fetchone() == (0,)


def test_tc_int_151_the_check_reports_what_the_server_says(client, token, project, mocker):
    """TC-INT-151: with the stored token, and as an answer rather than an error page."""
    _set(client, token, project.id)
    check = mocker.patch.object(Forge, "check")
    url = f"/api/projects/{project.id}/release-target/check"
    assert client.post(url, headers=_h(token)).json() == {"ok": True, "error": None}
    check.side_effect = ReleaseError("the token was refused")
    assert client.post(url, headers=_h(token)).json() == {"ok": False, "error": "the token was refused"}
