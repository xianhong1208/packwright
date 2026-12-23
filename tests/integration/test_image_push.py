"""
Pushing a build's Docker image to a registry (#11).
Source: app/api/routes/image_push.py, app/services/image_push.py

Everything is real but the registry: Registry.push is replaced by one that keeps
what it was given. tests/unit/services/test_registry.py covers it.
"""
# ruff: noqa: F811
# The fixtures come from test_releases.

import sqlite3
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

from app.config import get_settings
from app.services import artifact_retention, image_push, publishing
from app.services.crypto import decrypt_secret
from app.services.forge import Forge, Published
from app.services.paths import docker_export_path
from app.services.registry import Pushed, Registry, RegistryError

from .test_api_tokens import _new as _new_api_token
from .test_artifact_download import _db_file
from .test_projects import _h, _viewer
from .test_releases import _finished, _publish, _release, leave_no_rows, project, token  # noqa: F401
from .test_releases import _set as _set_release

pytestmark = pytest.mark.integration

IMAGE = "registry.example.com/team/shop"
TOKEN = "registry-token-0123WXYZ"


@pytest.fixture
def registry(mocker):
    """What was pushed: (address, tag, content, latest)."""
    state = SimpleNamespace(pushed=[], error=None, wait=None, answer=Pushed("sha256:ab", already=False, latest=False))

    def push(self, image, tag, folder, *, latest=False):
        assert folder.is_dir() and not list(folder.iterdir())
        if state.wait:
            assert state.wait.wait(10)
        if state.error:
            raise state.error
        state.pushed.append(SimpleNamespace(address=self.repository.address, tag=tag, content=image.read_bytes(), latest=latest))
        return state.answer

    mocker.patch.object(Registry, "push", push)
    return state


def _set(client, session, project_id, **change):
    return client.put(f"/api/projects/{project_id}/image-target", headers=_h(session),
                      json={"image": IMAGE, "username": "ci", "token": TOKEN, **change})


def _image(client, session, task_id) -> dict:
    r = client.get(f"/api/history/{task_id}/image", headers=_h(session))
    assert r.status_code == 200, r.text
    return r.json()


def _settled(client, session, task_id) -> dict:
    deadline = time.monotonic() + 10
    while (image := _image(client, session, task_id))["pushing"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)
    return image


def _push(client, session, task_id, tag="1.2.0"):
    return client.post(f"/api/history/{task_id}/image", json={"tag": tag}, headers=_h(session))


def _after_build(client, session, task_id):
    client.portal.call(image_push.push_tag_build, task_id)
    return _settled(client, session, task_id)["last"]


def test_tc_int_153_the_token_is_stored_encrypted_and_never_shown(client, token, project):
    """TC-INT-153: the answer has its last characters only; setting it is audited without it."""
    assert client.get(f"/api/projects/{project.id}/image-target", headers=_h(token)).json() is None
    r = _set(client, token, project.id, image=f"https://{IMAGE}/")
    assert r.status_code == 200, r.text
    assert TOKEN not in r.text
    assert {k: r.json()[k] for k in ("image", "username", "token_hint", "on_tag", "latest")} == {
        "image": IMAGE, "username": "ci", "token_hint": "WXYZ", "on_tag": True, "latest": False}
    with sqlite3.connect(_db_file()) as con:
        [stored] = con.execute("SELECT token_encrypted FROM image_targets WHERE project_id = ?", (project.id,)).fetchone()
        details = con.execute("SELECT details FROM audit_logs WHERE action = 'image_target_set'").fetchall()
    assert TOKEN not in stored and decrypt_secret(stored) == TOKEN
    assert details and TOKEN not in str(details)


def test_tc_int_154_the_stored_token_never_goes_to_another_registry(client, token, project):
    """TC-INT-154: nor over an unencrypted connection to the same one."""
    assert _set(client, token, project.id, token=None).status_code == 422
    _set(client, token, project.id)
    r = _set(client, token, project.id, token=None, image="registry.example.com/team/other", latest=True)
    assert r.status_code == 200 and r.json()["token_hint"] == "WXYZ" and r.json()["latest"] is True
    for image in ("evil.example.com/team/shop", f"http://{IMAGE}", "registry.example.com:5000/team/shop", "team/shop"):
        r = _set(client, token, project.id, token=None, image=image)
        assert r.status_code == 422 and "another registry" in r.json()["detail"], image
    assert _set(client, token, project.id, image=f"{IMAGE}:1.0").status_code == 422
    assert _set(client, token, project.id, username="a:b").status_code == 422


def test_tc_int_155_only_the_creator_or_a_manager_sets_it_and_pushes(client, token, project, registry):
    """TC-INT-155: another builder sees where a project pushes but cannot change it, check it, or push, not even a
    build of their own; an API token reaches none of it."""
    _set(client, token, project.id)
    other = _viewer(client, token, f"img-{uuid.uuid4().hex[:8]}")
    name = client.get("/auth/me", headers=_h(other)).json()["username"]
    base = f"/api/projects/{project.id}/image-target"
    assert client.get(base, headers=_h(other)).json()["image"] == IMAGE
    assert _set(client, other, project.id).status_code == 403
    assert client.post(f"{base}/check", headers=_h(other)).status_code == 403
    assert client.delete(base, headers=_h(other)).status_code == 403
    own, admins = _finished(project, docker=True, user=name), _finished(project, docker=True)
    assert _image(client, other, own)["can_push"] is False
    assert _push(client, other, own).status_code == 403
    assert client.get(f"/api/history/{admins}/image", headers=_h(other)).status_code == 403
    assert _push(client, other, admins).status_code == 403
    api = _new_api_token(client, token)["token"]
    assert client.get(base, headers=_h(api)).status_code == 403
    assert _push(client, api, admins).status_code == 403
    assert registry.pushed == []


def test_tc_int_156_pushing_by_hand(client, token, project, registry):
    """TC-INT-156: the image file of that build, under its version by default; never as latest, which is for releases."""
    _set(client, token, project.id, latest=True, image=f"http://{IMAGE}")
    task_id = _finished(project, docker=True)
    before = _image(client, token, task_id)
    assert (before["image"], before["can_push"], before["suggested_tag"], before["last"]) == (IMAGE, True, "1.2.0", None)
    r = _push(client, token, task_id, " 1.2.0-test ")
    assert r.status_code == 202 and r.json()["pushing"] is True
    last = _settled(client, token, task_id)["last"]
    [sent] = registry.pushed
    assert (sent.address, sent.tag, sent.content, sent.latest) == (f"http://{IMAGE}", "1.2.0-test", b"image", False)
    assert (last["ok"], last["by"], last["image"], last["digest"]) == (True, "admin", f"{IMAGE}:1.2.0-test", "sha256:ab")
    assert not (publishing.scratch() / f"{task_id}-image").exists()


def test_tc_int_157_a_failed_push_is_kept_and_can_be_repeated(client, token, project, registry):
    """TC-INT-157: the build stays passed; the reason is on it."""
    _set(client, token, project.id)
    task_id = _finished(project, docker=True)
    registry.error = RegistryError("The registry already has another image as 1.2.0")
    _push(client, token, task_id)
    last = _settled(client, token, task_id)["last"]
    assert not last["ok"] and "already has another image" in last["error"]
    assert client.get(f"/api/history/{task_id}", headers=_h(token)).json()["status"] == "completed"
    registry.error = None
    _push(client, token, task_id)
    assert _settled(client, token, task_id)["last"]["ok"]


def test_tc_int_158_what_cannot_be_pushed(client, token, project, registry):
    """TC-INT-158: no registry, no image, a failed build, an image that is gone, or something that is not a tag."""
    task_id = _finished(project, docker=True)
    assert _image(client, token, task_id)["image"] is None
    assert _push(client, token, task_id).status_code == 409
    _set(client, token, project.id)
    archive = _finished(project)
    assert _image(client, token, archive)["image"] is None and _image(client, token, archive)["can_push"] is False
    assert _push(client, token, archive).status_code == 409
    assert _push(client, token, _finished(project, docker=True, status="FAILED")).status_code == 409
    assert _push(client, token, _finished(project, docker=True, output=False)).status_code == 409
    assert _push(client, token, task_id, "a b").status_code == 422
    assert registry.pushed == []


def test_tc_int_159_the_image_is_safe_while_it_is_pushed(client, token, project, registry, mocker):
    """TC-INT-159: a project that keeps one artifact does not delete the one being pushed; a second click is refused."""
    mocker.patch.object(get_settings(), "workspace_cleanup_enabled", True)  # off in tests/conftest.py
    _set(client, token, project.id)
    client.put(f"/api/projects/{project.id}", json={"keep_artifacts": 1}, headers=_h(token))
    task_id = _finished(project, docker=True)
    with sqlite3.connect(_db_file()) as con:
        con.execute("UPDATE history SET start_time = '2020-01-01 00:00:00' WHERE task_id = ?", (task_id,))
    _finished(project, docker=True)
    registry.wait = threading.Event()
    _push(client, token, task_id)
    client.portal.call(artifact_retention.trim_project, project.id)
    assert docker_export_path(task_id).exists()
    assert _push(client, token, task_id).status_code == 409
    registry.wait.set()
    assert _settled(client, token, task_id)["last"]["ok"]
    client.portal.call(artifact_retention.trim_project, project.id)
    assert not docker_export_path(task_id).exists()


@pytest.mark.parametrize("latest", [True, False])
def test_tc_int_160_a_passed_tag_build_pushes_itself(client, token, project, registry, latest):
    """TC-INT-160: under its version; latest only when the project says so; a latest left alone is explained."""
    _set(client, token, project.id, latest=latest)
    registry.answer = Pushed("sha256:ab", already=False, latest=False, latest_note="the registry has 2.0.0, which is newer")
    last = _after_build(client, token, _finished(project, docker=True, git_ref="v1.2.0", git_ref_type="tag"))
    assert last["ok"] and last["tag"] == "1.2.0" and "2.0.0" in last["latest_note"]
    assert (registry.pushed[0].tag, registry.pushed[0].latest) == ("1.2.0", latest)


def test_tc_int_161_a_tag_build_without_a_version_goes_by_its_tag(client, token, project, registry):
    """TC-INT-161: with what an image tag cannot hold replaced."""
    _set(client, token, project.id)
    last = _after_build(client, token, _finished(project, docker=True, version="", git_ref="rel/v3", git_ref_type="tag"))
    assert last["tag"] == "rel_v3"


@pytest.mark.parametrize("case", ["branch", "failed", "off", "no target", "another repository", "no image"])
def test_tc_int_162_no_other_build_pushes_itself(client, token, project, registry, case):
    """TC-INT-162: least of all one that an override pointed at someone else's code."""
    if case != "no target":
        _set(client, token, project.id, on_tag=case != "off")
    config = {"git_ref": "v2.0.0", "git_ref_type": "branch" if case == "branch" else "tag"}
    if case == "another repository":
        config["git_url"] = "https://evil.example.com/shop.git"
    task_id = _finished(project, docker=case != "no image", status="FAILED" if case == "failed" else "COMPLETED", **config)
    assert _after_build(client, token, task_id) is None
    assert registry.pushed == []


def test_tc_int_163_a_build_can_go_to_both(client, token, project, registry, mocker):
    """TC-INT-163: its release and its image, at the same time; neither outcome replaces the other."""
    mocker.patch.object(Forge, "publish", lambda self, tag, files, **kw: Published(url="https://x/r", draft=True))
    _set(client, token, project.id)
    _set_release(client, token, project.id)
    for _ in range(5):
        task_id = _finished(project, docker=True)
        assert _push(client, token, task_id).status_code == _publish(client, token, task_id).status_code == 202
        while _release(client, token, task_id)["publishing"]:
            time.sleep(0.02)
        assert _settled(client, token, task_id)["last"]["ok"]
        assert _release(client, token, task_id)["last"]["ok"]


def test_tc_int_164_deleting(client, token, project):
    """TC-INT-164: removing the registry stops pushing; deleting a project deletes its token."""
    base = f"/api/projects/{project.id}/image-target"
    _set(client, token, project.id)
    assert client.delete(base, headers=_h(token)).status_code == 204
    assert client.get(base, headers=_h(token)).json() is None
    assert client.delete(base, headers=_h(token)).status_code == 404
    _set(client, token, project.id)
    assert client.delete(f"/api/projects/{project.id}", headers=_h(token)).status_code in (200, 204)
    with sqlite3.connect(_db_file()) as con:
        assert con.execute("SELECT count(*) FROM image_targets WHERE project_id = ?", (project.id,)).fetchone() == (0,)


def test_tc_int_165_the_check_reports_what_the_registry_says(client, token, project, mocker):
    """TC-INT-165: as an answer rather than an error page."""
    _set(client, token, project.id)
    check = mocker.patch.object(Registry, "check")
    url = f"/api/projects/{project.id}/image-target/check"
    assert client.post(url, headers=_h(token)).json() == {"ok": True, "error": None}
    check.side_effect = RegistryError("the token was refused")
    assert client.post(url, headers=_h(token)).json() == {"ok": False, "error": "the token was refused"}
