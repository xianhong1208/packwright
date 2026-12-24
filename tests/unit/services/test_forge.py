"""
Tests for releases on GitHub and Gitea.
Source: app/services/forge.py

The server is a stand-in that keeps releases in memory and answers as the two
services do; the same calls were run against a real Gitea when this was written.
"""

import json
import re
import threading

import httpx
import pytest

from app.services import forge
from app.services.forge import Forge, ReleaseError, parse_repository
from app.services.publishing import PublishError

pytestmark = pytest.mark.unit


class Server:
    """Releases of one repository. ``fail`` maps "METHOD what" to a status to answer instead."""

    def __init__(self, kind):
        self.kind, self.releases, self.fail, self.calls, self.next_id = kind, [], {}, [], 1
        self.page = 100 if kind == "github" else 50
        self.can_push = self.token_writes = True
        self.tags = set()
        # GitHub: commits whose workflow files differ from the default branch's.
        self.other_workflows = set()

    def add(self, tag, files=(), **extra):
        release = {
            "id": self.next_id, "tag_name": tag, "name": tag, "body": "", "draft": False, "immutable": False, "assets": [],
            "html_url": f"https://forge/{tag}", "upload_url": f"https://uploads.forge/{self.next_id}/assets{{?name,label}}",
            **extra,
        }
        self.next_id += 1
        self.releases.append(release)
        for name in files:
            self.attach(release, name, b"old")
        return release

    def attach(self, release, name, content):
        release["assets"].append({"id": self.next_id, "name": name, "content": content})
        self.next_id += 1

    def names(self, tag):
        return sorted(f["name"] for r in self.releases if r["tag_name"] == tag for f in r["assets"])

    def __call__(self, request):
        path, method = request.url.path, request.method
        body = request.read()
        what = "upload" if method == "POST" and path.endswith("/assets") else \
            "file" if re.search(r"/assets/\d+$", path) else "release" if "/releases" in path else "repository"
        self.calls.append((method, what, request))
        if f"{method} {what}" in self.fail:
            return httpx.Response(self.fail[f"{method} {what}"], json={"message": "it went wrong"})
        if "/git/matching-refs/tags/" in path:
            assert self.kind == "github"
            start = path.split("/git/matching-refs/tags/")[1]
            return httpx.Response(200, json=[{"ref": f"refs/tags/{t}"} for t in sorted(self.tags) if t.startswith(start)])
        if what == "repository":
            return httpx.Response(200, json={"permissions": {"push": self.can_push}})
        numbers = [int(n) for n in re.findall(r"/(\d+)(?=/|$)", path)]
        release = next((r for r in self.releases if numbers and r["id"] == numbers[0]), None)
        if what == "upload":
            name = request.url.params["name"]
            if self.kind == "gitea":
                assert b'name="attachment"' in body
                body = body.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            else:
                assert int(request.headers["content-length"]) == len(body)
            self.attach(release, name, body)
            return httpx.Response(201, json={})
        if what == "file":
            for r in self.releases:
                r["assets"] = [f for f in r["assets"] if f["id"] != numbers[-1]]
            return httpx.Response(204)
        if method == "DELETE":
            if not self.token_writes:
                return httpx.Response(403, json={"message": "scope"})
            if release is None:
                return httpx.Response(404, json={"message": "Not Found"})
            self.releases.remove(release)
            return httpx.Response(204)
        if method == "POST":
            asked = json.loads(body)
            if asked.get("target_commitish") in self.other_workflows:
                return httpx.Response(403, json={"message": "Resource not accessible by personal access token"})
            return httpx.Response(201, json=self.shown(self.add(asked.pop("tag_name"), **asked)))
        if method == "PATCH":
            release.update(json.loads(body))
            return httpx.Response(200, json=self.shown(release))
        rows = release["assets"] if path.endswith("/assets") else self.releases
        size, page = int(request.url.params.get("per_page") or request.url.params.get("limit") or 50), \
            int(request.url.params.get("page", 1))
        assert size <= self.page
        return httpx.Response(200, json=[self.shown(r) for r in rows[(page - 1) * size:page * size]])

    @staticmethod
    def shown(row):
        return {k: v for k, v in row.items() if k not in ("content", "assets")}


@pytest.fixture(params=["github", "gitea"])
def server(request, mocker):
    server = Server(request.param)
    client = httpx.Client
    mocker.patch.object(forge.httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(server), **kw))
    return server


@pytest.fixture
def client(server):
    url = "https://github.com/acme/shop" if server.kind == "github" else "https://git.example.com/acme/shop"
    return Forge(parse_repository(server.kind, url), "s3cret-token")


@pytest.fixture
def files(tmp_path):
    paths = [tmp_path / "shop-1.0.0.tar.gz", tmp_path / "shop-1.0.0.tar.gz.sha256"]
    paths[0].write_bytes(b"\x00archive\r\n" * 1000)
    paths[1].write_bytes(b"sum")
    return paths


def test_tc_forge_001_a_new_release_is_public_only_once_complete(server, client, files):
    """TC-FORGE-001: created as a draft at the built commit, filled, then published."""
    published = client.publish("v1.0.0", files, draft=False, commit="c" * 40)
    [release] = server.releases
    assert (published.url, published.draft, release["draft"]) == (release["html_url"], False, False)
    assert release["name"] == "v1.0.0" and release["target_commitish"] == "c" * 40
    assert [f["content"] for f in release["assets"]] == [f.read_bytes() for f in files]
    writes = [(m, w) for m, w, _ in server.calls if m != "GET"]
    assert writes == [("POST", "release"), ("POST", "upload"), ("POST", "upload"), ("PATCH", "release")]
    assert json.loads(next(r for m, w, r in server.calls if (m, w) == ("POST", "release")).read())["draft"] is True


def test_tc_forge_015_an_old_tag_with_other_workflow_files(server, client, files):
    """TC-FORGE-015: GitHub refuses such a commit from a token without Workflows even when the tag is there, where the
    commit is of no use, so it is not sent; without the tag, the message says what to do."""
    if server.kind == "gitea":
        pytest.skip("Gitea has no such rule")
    server.other_workflows, server.tags = {"c" * 40}, {"v1.0.0", "v1.1.0-rc1"}
    client.publish("v1.0.0", files, draft=False, commit="c" * 40)
    assert "target_commitish" not in server.releases[0] and server.releases[0]["draft"] is False
    with pytest.raises(ReleaseError, match="no tag v1.1.0 yet.*Workflows"):
        client.publish("v1.1.0", files, draft=False, commit="c" * 40)
    assert len(server.releases) == 1


def test_tc_forge_002_a_new_release_can_stay_a_draft(server, client, files):
    """TC-FORGE-002: with draft on, a person publishes it."""
    assert client.publish("v1.0.0", files, draft=True).draft is True
    assert server.releases[0]["draft"] is True and "target_commitish" not in server.releases[0]


@pytest.mark.parametrize("was_draft", [True, False])
def test_tc_forge_003_an_existing_release_keeps_everything_but_gains_files(server, client, files, was_draft):
    """TC-FORGE-003: its title, text, state and files stay, whatever the project's draft setting."""
    server.add("v1.0.0", ["notes.pdf"], name="The big one", body="Hand-written", draft=was_draft)
    assert client.publish("v1.0.0", files, draft=not was_draft).draft is was_draft
    [release] = server.releases
    assert (release["name"], release["body"], release["draft"]) == ("The big one", "Hand-written", was_draft)
    assert server.names("v1.0.0") == ["notes.pdf", "shop-1.0.0.tar.gz", "shop-1.0.0.tar.gz.sha256"]


def test_tc_forge_004_a_published_file_is_never_replaced(server, client, files):
    """TC-FORGE-004: one name taken: nothing at all is written, and the message names it."""
    server.add("v1.0.0", [files[1].name])
    with pytest.raises(ReleaseError, match=r"already has shop-1\.0\.0\.tar\.gz\.sha256\."):
        client.publish("v1.0.0", files, draft=False)
    assert all(m == "GET" for m, _, _ in server.calls)


@pytest.mark.parametrize("fails", ["POST upload", "PATCH release"])
def test_tc_forge_005_a_failed_new_release_is_removed(server, client, files, fails):
    """TC-FORGE-005: no half-filled draft stays behind, so trying again works."""
    server.fail[fails] = 500
    with pytest.raises(ReleaseError, match="HTTP 500.*it went wrong"):
        client.publish("v1.0.0", files, draft=False)
    assert server.releases == []
    server.fail.clear()
    client.publish("v1.0.0", files, draft=False)


def test_tc_forge_006_a_failed_addition_takes_back_only_its_own_files(server, client, files, mocker):
    """TC-FORGE-006: the first file was uploaded, the second was not: the first goes, older ones stay."""
    server.add("v1.0.0", ["notes.pdf"])
    upload = Forge._upload

    def second_fails(self, release, file):
        if file == files[1]:
            raise ReleaseError("Uploading: HTTP 502")
        upload(self, release, file)

    mocker.patch.object(Forge, "_upload", second_fails)
    with pytest.raises(ReleaseError, match="502"):
        client.publish("v1.0.0", files, draft=False)
    assert server.names("v1.0.0") == ["notes.pdf"]


def test_tc_forge_007_a_release_and_a_file_beyond_the_first_page_are_found(server, client, files):
    """TC-FORGE-007: with hundreds of releases the right one is used, not a second one made."""
    server.add("v1.0.0")
    server.releases = [server.add(f"old-{n}") for n in range(120)] + server.releases[:1]
    client.publish("v1.0.0", files, draft=False)
    assert len(server.releases) == 121 and len(server.names("v1.0.0")) == 2


def test_tc_forge_008_stopping_ends_an_upload(server, files):
    """TC-FORGE-008: a server shutting down does not wait for the upload, and the draft is removed."""
    stop = threading.Event()
    stop.set()
    url = "https://github.com/acme/shop" if server.kind == "github" else "https://git.example.com/acme/shop"
    with pytest.raises(PublishError, match="was stopped"):
        Forge(parse_repository(server.kind, url), "t", stop).publish("v1.0.0", files, draft=False)
    assert server.releases == []


def test_tc_forge_009_an_immutable_release_is_refused(server, client, files):
    """TC-FORGE-009: said before uploading gigabytes."""
    server.add("v1.0.0", immutable=True)
    with pytest.raises(ReleaseError, match="immutable"):
        client.publish("v1.0.0", files, draft=False)


def test_tc_forge_010_githubs_file_limit_is_checked_first(server, client, files, monkeypatch):
    """TC-FORGE-010: GitHub refuses 2 GiB; Gitea's limit is the server's own."""
    monkeypatch.setattr(forge, "GITHUB_MAX_FILE", 1000)
    if server.kind == "github":
        with pytest.raises(ReleaseError, match="under 2 GiB"):
            client.publish("v1.0.0", files, draft=False)
        assert server.calls == []
    else:
        client.publish("v1.0.0", files, draft=False)


@pytest.mark.parametrize("status, says", [(401, "expired"), (403, "write access"), (404, "check the address"), (301, "has moved")])
def test_tc_forge_011_errors_say_what_to_do_and_never_the_token(server, client, status, says):
    """TC-FORGE-011: a redirect is not followed either: it would take the token along."""
    server.fail["GET repository"] = status
    if status == 301:
        client._http._transport.handler = lambda r: (server(r), httpx.Response(301, headers={"location": "https://evil/"}))[1]
    with pytest.raises(ReleaseError, match=says) as error:
        client.check()
    assert "s3cret" not in str(error.value) and len(server.calls) == 1


def test_tc_forge_012_the_check_finds_a_token_that_only_reads(server, client):
    """TC-FORGE-012: the user may push but the token may not; or the user may not. Nothing is changed."""
    server.add("v1.0.0")
    client.check()
    server.token_writes = False
    with pytest.raises(ReleaseError, match="not write"):
        client.check()
    server.token_writes, server.can_push = True, False
    with pytest.raises(ReleaseError, match="not write"):
        client.check()
    assert len(server.releases) == 1


@pytest.mark.parametrize("kind, url, api", [
    ("github", "https://github.com/acme/shop.git", "https://api.github.com/repos/acme/shop"),
    ("github", "https://GitHub.com/acme/shop/", "https://api.github.com/repos/acme/shop"),
    ("github", "https://ghe.example.com/acme/shop", "https://ghe.example.com/api/v3/repos/acme/shop"),
    ("gitea", "http://10.0.0.5:3000/acme/shop", "http://10.0.0.5:3000/api/v1/repos/acme/shop"),
    ("gitea", "https://example.com/git/acme/shop", "https://example.com/git/api/v1/repos/acme/shop"),
])
def test_tc_forge_013_where_the_api_is(kind, url, api):
    """TC-FORGE-013: github.com, GitHub Enterprise, and a Gitea on a port or under a path."""
    assert parse_repository(kind, url).api == api


@pytest.mark.parametrize("kind, url", [
    ("github", "github.com/acme/shop"), ("github", "https://github.com/acme"), ("github", "https://github.com/acme/shop/releases"),
    ("github", "http://github.com/acme/shop"), ("gitea", "https://user:pw@example.com/acme/shop"), ("gitea", "ssh://example.com/a/b"),
    ("gitea", "https://example.com/a/b?x=1"), ("gitea", "https://example.com/a/../b"), ("gitea", "https://example.com:x/a/b"),
    ("gitlab", "https://gitlab.com/a/b"), ("gitea", ""),
])
def test_tc_forge_014_addresses_that_are_not_a_repository(kind, url):
    """TC-FORGE-014: refused when saved, not after the next build."""
    with pytest.raises(ReleaseError):
        parse_repository(kind, url)
