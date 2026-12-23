"""
Tests for pushing an image to a registry.
Source: app/services/registry.py

The registry is a stand-in that keeps blobs and tags in memory and refuses what a
real one refuses; the same pushes were run against the CNCF distribution registry
and Gitea's when this was written, and read back with crane.
"""

import base64
import gzip
import hashlib
import io
import json
import re
import tarfile
import threading

import httpx
import pytest

from app.services import registry
from app.services.publishing import PublishError
from app.services.registry import Registry, RegistryError, check_tag, parse_image, release_version

pytestmark = pytest.mark.unit

TOKEN = "secret-token-value"


def sha(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class Server:
    """One registry at registry.example.com. ``auth`` is how it wants people to sign in."""

    def __init__(self):
        self.auth = "bearer"
        self.blobs, self.manifests, self.calls = {}, {}, []
        self.realm, self.lifetime, self.can_push, self.storage = "https://auth.example.com/token?v=1", 300, True, None
        self.fail, self.valid, self.uploads, self.page = {}, set(), {}, 1000

    def __call__(self, request):
        url, method = request.url, request.method
        self.calls.append(request)
        given = request.headers.get("authorization", "")
        basic = "Basic " + base64.b64encode(f"ci:{TOKEN}".encode()).decode()
        if url.host == "auth.example.com":
            if given != basic:
                return httpx.Response(401)
            assert dict(url.params) == {"v": "1", "service": "reg", "scope": "repository:team/app:pull,push"}
            self.valid = {f"t{len(self.calls)}"}
            return httpx.Response(200, json={"token": min(self.valid), "expires_in": self.lifetime})
        if url.host == "storage.example.com":
            assert not given
        elif self.auth == "bearer" and given.removeprefix("Bearer ") not in self.valid:
            return httpx.Response(401, headers={"www-authenticate": f'Bearer realm="{self.realm}",service="reg",scope="x"'})
        elif self.auth == "basic" and given != basic:
            return httpx.Response(401, headers={"www-authenticate": 'Basic realm="reg"'})
        elif self.auth == "digest":
            return httpx.Response(401, headers={"www-authenticate": 'Digest realm="reg"'})
        path = url.path.removeprefix("/v2/team/app")
        for what, status in self.fail.items():
            if re.fullmatch(what, f"{method} {path}"):
                return httpx.Response(status, json={"errors": [{"code": "X", "message": "it went wrong"}]})
        return self.answer(request, method, path)

    def answer(self, request, method, path):
        if path == "/tags/list":
            tags = sorted(self.manifests)
            start = tags.index(last) + 1 if (last := request.url.params.get("last")) else 0
            page = tags[start:start + self.page]
            more = {"link": f'</v2/team/app/tags/list?last={page[-1]}>; rel="next"'} if tags[start + self.page:] else {}
            return httpx.Response(200, json={"tags": page or None}, headers=more)
        if path == "/blobs/uploads/":
            if not self.can_push:
                return httpx.Response(401, headers={"www-authenticate":
                                                    f'Bearer realm="{self.realm}",service="reg",error="insufficient_scope"'})
            self.uploads["u1"] = b""
            host = f"https://{self.storage}" if self.storage else ""
            return httpx.Response(202, headers={"location": f"{host}/v2/team/app/blobs/uploads/u1?state=a"})
        if path.startswith("/blobs/uploads/"):
            assert request.url.params["state"] == "a"
            body = request.read()
            if method == "DELETE":
                self.uploads.clear()
                return httpx.Response(204)
            if method == "PATCH":
                assert int(request.headers["content-length"]) == len(body)
                self.uploads["u1"] += body
                return httpx.Response(202, headers={"location": str(request.url)})
            content = self.uploads.pop("u1")
            if request.url.params["digest"] != sha(content):
                return httpx.Response(400)
            self.blobs[sha(content)] = content
            return httpx.Response(201)
        kind, name = path.strip("/").split("/", 1)
        if kind == "blobs":
            return httpx.Response(200 if name in self.blobs else 404)
        if method == "PUT":
            manifest = json.loads(request.content)
            if any(d["digest"] not in self.blobs or len(self.blobs[d["digest"]]) != d["size"]
                   for d in (manifest["config"], *manifest["layers"])):
                return httpx.Response(400)
            self.manifests[name] = (request.content, request.headers["content-type"])
            return httpx.Response(201)
        if name not in self.manifests:
            return httpx.Response(404)
        content, media_type = self.manifests[name]
        return httpx.Response(200, content=content, headers={"content-type": media_type})

    def files(self, tag):
        """What pulling a tag gives: its configuration and its unpacked layers."""
        manifest = json.loads(self.manifests[tag][0])
        return json.loads(self.blobs[manifest["config"]["digest"]]), \
            [gzip.decompress(self.blobs[layer["digest"]]) for layer in manifest["layers"]]

    def sent(self, method, part=""):
        return [r for r in self.calls if r.method == method and part in r.url.path]


@pytest.fixture
def server(mocker):
    server = Server()
    real = httpx.Client
    mocker.patch.object(registry.httpx, "Client", lambda **kw: real(**kw, transport=httpx.MockTransport(server)))
    return server


@pytest.fixture
def image(tmp_path):
    def make(version="1", layers=(b"base", b"app", b"base"), *, names=None, raw=None):
        """An image as `docker save` and the build write it."""
        config = json.dumps({"version": version}).encode()
        members = {f"blobs/sha256/{hashlib.sha256(x).hexdigest()}": x for x in (config, *layers)}
        entry = {"Config": f"blobs/{sha(config).replace(':', '/')}", "RepoTags": ["app:1"],
                 "Layers": names or [f"blobs/{sha(x).replace(':', '/')}" for x in layers]}
        members["manifest.json"] = raw if raw is not None else json.dumps([entry]).encode()
        path = tmp_path / f"image-{version}.tar.gz"
        with tarfile.open(path, "w:gz") as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path
    return make


@pytest.fixture
def push(tmp_path):
    folder = tmp_path / "scratch"
    folder.mkdir()

    def push(image, tag="1.0.0", *, address="registry.example.com/team/app", token=TOKEN, stop=None, **kwargs):
        with Registry(parse_image(address), "ci", token, stop) as client:
            return client.push(image, tag, folder, **kwargs)
    return push


@pytest.mark.parametrize("given,address,base", [
    ("acme/shop", "docker.io/acme/shop", "https://registry-1.docker.io"),
    (" docker.io/acme/shop/ ", "docker.io/acme/shop", "https://registry-1.docker.io"),
    ("https://index.docker.io/acme/shop", "docker.io/acme/shop", "https://registry-1.docker.io"),
    ("GHCR.io/acme/shop", "ghcr.io/acme/shop", "https://ghcr.io"),
    ("https://registry.example.com:5000/a/b/c", "registry.example.com:5000/a/b/c", "https://registry.example.com:5000"),
    ("http://registry:5000/app", "http://registry:5000/app", "http://registry:5000"),
    ("localhost/app", "localhost/app", "https://localhost"),
])
def test_tc_rgy_001_addresses(given, address, base):
    """TC-RGY-001: written as for `docker pull`; TLS unless http:// says otherwise."""
    found = parse_image(given)
    assert (found.address, found.base) == (address, base)
    assert parse_image(found.address) == found


@pytest.mark.parametrize("given", [
    "", "shop", "ghcr.io", "ghcr.io/", "ghcr.io/acme/shop:1.0", "ghcr.io/acme/shop@sha256:00", "ghcr.io/acme/Shop",
    "ghcr.io/acme/../x", "ghcr.io/acme//x", "me:secret@ghcr.io/acme/shop", "ftp://ghcr.io/acme/shop", "http://docker.io/acme/shop",
    "docker.io/a/b/c", "ghcr.io/acme/shop?x=1", "gh cr.io/acme/shop", "x." + "a" * 500 + "/b",
])
def test_tc_rgy_002_what_is_no_address(given):
    """TC-RGY-002: a tag, a digest or a user name in it included; a password in it is not repeated."""
    with pytest.raises(RegistryError) as error:
        parse_image(given)
    assert "secret" not in str(error.value)


def test_tc_rgy_003_tags_and_versions():
    """TC-RGY-003: what can be a tag, and which tags are releases that latest may follow."""
    assert check_tag(" v1.2.0-rc.1_x ") == "v1.2.0-rc.1_x"
    for tag in ("", "-x", ".x", "a b", "a:b", "a/b", "x" * 129, "1.0+build"):
        with pytest.raises(RegistryError):
            check_tag(tag)
    assert release_version("v1.10.0") > release_version("1.9.3")
    assert release_version("1.2") == release_version("1.2.0")
    assert all(release_version(t) is None for t in ("1.3.0-rc1", "1.2.0-alpine", "latest", "20261223", "1.2.x"))


@pytest.mark.parametrize("auth", ["bearer", "basic", "none"])
def test_tc_rgy_004_pushing(server, image, push, auth):
    """TC-RGY-004: what is pulled is what was built, whichever way the registry wants people to sign in."""
    server.auth = auth
    pushed = push(image())
    assert server.files("1.0.0") == ({"version": "1"}, [b"base", b"app", b"base"])
    assert pushed.digest == sha(server.manifests["1.0.0"][0])
    assert (pushed.already, pushed.latest, pushed.latest_note) == (False, False, None)
    assert set(server.manifests) == {"1.0.0"}
    # The repeated layer went once, and the manifest last.
    assert len(server.sent("PATCH")) == len(server.sent("HEAD")) == 3
    assert (server.calls[-1].method, server.calls[-1].url.path) == ("PUT", "/v2/team/app/manifests/1.0.0")


def test_tc_rgy_005_what_the_registry_has_is_not_sent_again(server, image, push):
    """TC-RGY-005: a layer that is there, also where the registry only points at its storage, is not uploaded."""
    push(image("1", layers=(b"base", b"one")))
    before = len(server.sent("PATCH"))
    push(image("2", layers=(b"base", b"two")), "2.0.0")
    assert len(server.sent("PATCH")) == before + 2
    server.fail = {r"HEAD /blobs/.*": 307}
    before = len(server.sent("PATCH"))
    with pytest.raises(RegistryError, match="HTTP 400"):  # this stand-in never had the new configuration
        push(image("3", layers=(b"base",)), "3.0.0")
    assert len(server.sent("PATCH")) == before


def test_tc_rgy_006_a_pushed_tag_is_not_replaced(server, image, push):
    """TC-RGY-006: another image under the tag is refused before anything is uploaded; the same one counts as pushed."""
    first = push(image("1"))
    content, uploads = server.manifests["1.0.0"], len(server.sent("POST"))
    with pytest.raises(RegistryError, match="already has another image as 1.0.0"):
        push(image("2"), latest=True)
    server.manifests["multi"] = (b'{"manifests": []}', "application/vnd.oci.image.index.v1+json")
    with pytest.raises(RegistryError, match="already has another image as multi"):
        push(image("1"), "multi")
    again = push(image("1"))
    assert (again.already, again.digest) == (True, first.digest)
    assert server.manifests["1.0.0"] == content and len(server.sent("POST")) == uploads


def test_tc_rgy_007_latest_follows_the_newest_release(server, image, push):
    """TC-RGY-007: an older version and a pre-release leave it alone and say why; tags are read to the last page."""
    server.page = 1
    assert push(image("a"), "1.9.0", latest=True).latest
    assert push(image("b"), "1.10.0", latest=True).latest
    old = push(image("c"), "1.9.1", latest=True)
    assert not old.latest and "1.10.0, which is newer" in old.latest_note
    rc = push(image("d"), "2.0.0-rc1", latest=True)
    assert not rc.latest and "not a release version" in rc.latest_note
    assert server.manifests["latest"] == server.manifests["1.10.0"]
    push(image("e"), "3.0.0")
    assert server.manifests["latest"] == server.manifests["1.10.0"]
    assert "3.0.0, which is newer" in push(image("f"), "2.0.0", latest=True).latest_note


def test_tc_rgy_008_latest_that_failed_can_be_repeated(server, image, push):
    """TC-RGY-008: the message says that the version is there, and the next attempt moves latest without another upload."""
    server.fail = {"PUT /manifests/latest": 500}
    with pytest.raises(RegistryError, match="1.0.0 was pushed, but latest was not updated.*HTTP 500.*it went wrong"):
        push(image(), latest=True)
    # As another tool may have written it: latest gets the same bytes, so the same digest.
    content, media_type = server.manifests["1.0.0"]
    there = server.manifests["1.0.0"] = (content + b"\n", media_type)
    server.fail, uploads = {}, len(server.sent("POST"))
    pushed = push(image(), latest=True)
    assert pushed.already and pushed.latest and len(server.sent("POST")) == uploads
    assert server.manifests["latest"] == server.manifests["1.0.0"] == there


def test_tc_rgy_009_a_failed_push_leaves_no_tag(server, image, push):
    """TC-RGY-009: nor does one that is stopped."""
    server.fail = {r"PATCH /blobs/uploads/u1": 413}
    with pytest.raises(RegistryError, match="layer this large"):
        push(image())
    server.fail, stop, before = {}, threading.Event(), len(server.calls)
    stop.set()
    with pytest.raises(PublishError, match="was stopped"):
        push(image(), stop=stop)
    assert len(server.calls) == before
    assert server.manifests == {}


def test_tc_rgy_010_the_token_goes_nowhere_else(server, image, push):
    """TC-RGY-010: not to the storage host an upload is sent on to, not after a redirect, not in the clear."""
    server.storage = "storage.example.com"
    push(image())  # the stand-in refuses a credential on that host
    assert any(r.url.host == "storage.example.com" for r in server.calls)
    server.fail = {"GET /manifests/1.0.0": 307}
    with pytest.raises(RegistryError, match="has moved"):
        push(image())
    server.fail, server.valid, server.realm = {}, set(), "http://auth.example.com/token"
    before = len(server.calls)
    with pytest.raises(RegistryError, match="unencrypted"):
        push(image())
    assert [r.url.host for r in server.calls[before:]] == ["registry.example.com"]


def test_tc_rgy_011_signing_in_fails(server, image, push):
    """TC-RGY-011: the reason, never the token."""
    with pytest.raises(RegistryError, match="token was refused") as error:
        push(image(), token="wrong-token")
    assert "wrong-token" not in str(error.value)
    server.auth = "digest"
    with pytest.raises(RegistryError, match="does not know"):
        push(image())


def test_tc_rgy_012_a_push_longer_than_the_sign_in(server, image, push, mocker):
    """TC-RGY-012: an expired sign-in is renewed before the next upload rather than refused halfway through it."""
    clock = mocker.patch.object(registry.time, "monotonic", return_value=0.0)
    clock.side_effect = lambda: clock.return_value
    refused = server.answer

    def later(request, method, path):
        if method == "POST":
            clock.return_value += 301
            server.valid = set()
        return refused(request, method, path)

    server.answer = later
    push(image())
    assert "1.0.0" in server.manifests
    assert len(server.sent("PATCH")) == 3  # each layer went once


def test_tc_rgy_013_checking_changes_nothing(server):
    """TC-RGY-013: a token that may only read is found out; no upload is left open."""
    with Registry(parse_image("registry.example.com/team/app"), "ci", TOKEN) as client:
        client.check()
        assert server.uploads == {} and server.manifests == {}
        server.can_push = False
        with pytest.raises(RegistryError, match="may not push"):
            client.check()


@pytest.mark.parametrize("case", ["not gzip", "cut off", "no manifest", "layer missing", "zstd"])
def test_tc_rgy_014_a_file_that_is_no_image(server, image, push, tmp_path, case):
    """TC-RGY-014: said in words, and nothing gets a tag."""
    path = tmp_path / "bad.tar.gz"
    if case == "not gzip":
        path.write_bytes(b"image")
    elif case == "cut off":
        path.write_bytes(image().read_bytes()[:-40])
    elif case == "no manifest":
        path = image(raw=b"[]")
    elif case == "layer missing":
        path = image(names=["blobs/sha256/none"])
    else:
        path = image(layers=(b"\x28\xb5\x2f\xfdrest",))
    with pytest.raises(RegistryError, match="image"):
        push(path)
    assert server.manifests == {}


def test_tc_rgy_015_layers_that_are_compressed_go_as_they_are(server, image, push):
    """TC-RGY-015: Docker's containerd store saves them gzipped; packing them twice would break the image."""
    layer = gzip.compress(b"app")
    push(image(layers=(layer,)))
    assert layer in server.blobs.values()


def test_tc_rgy_016_a_registry_that_cannot_be_reached(server, image, push, mocker):
    """TC-RGY-016: names the host."""
    mocker.patch.object(server, "answer", side_effect=httpx.ConnectError("no"))
    with pytest.raises(RegistryError, match="could not reach registry.example.com"):
        push(image())
