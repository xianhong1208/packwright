"""Push an exported Docker image to a registry, over the registry's HTTP API.

The image is the file the build kept (``docker save``, gzipped), not whatever the
Docker host has under that name by now, and neither a Docker daemon nor a login
stored on disk is involved. Any registry of the OCI distribution API will do.

Blocking code, run in a worker thread by app/services/image_push: an image can be
several GB. Nothing here logs or returns the token.

A tag appears in the registry only with its manifest, which goes last, so nobody
pulls half an image; what a failed attempt had uploaded is not referenced by
anything and is removed by the registry's own clean-up.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import tarfile
import threading
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any
from urllib.parse import urljoin

import httpx

from app.services.publishing import PublishError, Upload

MAX_ADDRESS_LENGTH = 500
DOCKER_HUB = "docker.io"
LATEST = "latest"

_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
_CONFIG = "application/vnd.docker.container.image.v1+json"
_LAYER = "application/vnd.docker.image.rootfs.diff.tar.gzip"
_ANY_MANIFEST = ", ".join((
    _MANIFEST, "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json", "application/vnd.oci.image.index.v1+json",
))
_CHUNK = 1024 * 1024
_MAX_PAGES = 200
# Per read or write, not for the whole upload; a registry may take a while to store a large layer.
_TIMEOUT = httpx.Timeout(30, read=300, write=120)

_HOST = re.compile(r"(?:[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?|\[[0-9A-Fa-f:.]+\])(?::[0-9]{1,5})?")
_NAME = re.compile(r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*")
_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_RELEASE = re.compile(r"v?([0-9]+(?:\.[0-9]+)+)")


class RegistryError(PublishError):
    """The image could not be pushed; the message says why, for the person who set it up."""


@dataclass(frozen=True)
class ImageRepository:
    scheme: str
    host: str
    path: str

    @property
    def address(self) -> str:
        """As a person writes it, and as `docker pull` takes it (less the http://)."""
        return f"{'http://' if self.scheme == 'http' else ''}{self.host}/{self.path}"

    @property
    def base(self) -> str:
        return f"{self.scheme}://{'registry-1.docker.io' if self.host == DOCKER_HUB else self.host}"

    @property
    def api(self) -> str:
        return f"{self.base}/v2/{self.path}"


@dataclass(frozen=True)
class Manifest:
    content: bytes
    media_type: str
    # The image's own id: its configuration's digest. None for a multi-platform image.
    config: str | None

    @property
    def digest(self) -> str:
        return _digest(self.content)


@dataclass(frozen=True)
class Pushed:
    digest: str
    # The registry had this very image under the tag already.
    already: bool
    latest: bool
    # Why latest was left alone, when it was asked for.
    latest_note: str | None = None


def parse_image(address: str) -> ImageRepository:
    """The repository an image address names (no tag), or RegistryError."""
    example = "for example registry.example.com/team/app, ghcr.io/owner/app or owner/app for Docker Hub"
    address = address.strip()
    scheme, separator, rest = address.partition("://")
    if not separator:
        scheme, rest = "https", address
    scheme = scheme.lower()
    host, _, path = rest.removesuffix("/").partition("/")
    # Docker's rule: without a dot, a port or "localhost", the first part is a Docker Hub account.
    if not separator and not ("." in host or ":" in host or host == "localhost"):
        host, path = DOCKER_HUB, rest.removesuffix("/")
    host = host.lower()
    if host in ("index.docker.io", "registry-1.docker.io", "hub.docker.com", "registry.hub.docker.com"):
        host = DOCKER_HUB
    if len(address) > MAX_ADDRESS_LENGTH or scheme not in ("https", "http") or not path:
        raise RegistryError(f"Enter the image's address, {example}")
    if "@" in rest or ":" in path:
        raise RegistryError("Enter the address without a tag, digest or user name")
    if not _HOST.fullmatch(host):
        raise RegistryError(f"{host!r} is not a registry's address")
    if host == DOCKER_HUB and (scheme != "https" or path.count("/") != 1):
        raise RegistryError("For Docker Hub, enter owner/name")
    if path != path.lower():
        raise RegistryError("An image's name must be in lower case")
    if not all(_NAME.fullmatch(part) for part in path.split("/")):
        raise RegistryError(f"{path!r} is not an image name, {example}")
    return ImageRepository(scheme, host, path)


def check_tag(tag: str) -> str:
    tag = tag.strip()
    if not _TAG.fullmatch(tag):
        raise RegistryError(f"{tag!r} cannot be an image tag" if tag else "Enter the tag to push")
    return tag


def release_version(tag: str) -> tuple[int, ...] | None:
    """1.2.0 or v1.2.0 as numbers that compare; None for anything else, such as 1.3.0-rc1 or 1.2.0-alpine."""
    match = _RELEASE.fullmatch(tag)
    if match is None:
        return None
    numbers = [int(n) for n in match[1].split(".")]
    while len(numbers) > 1 and numbers[-1] == 0:
        numbers.pop()
    return tuple(numbers)


def _digest(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


class SavedImage:
    """What `docker save` wrote: a tar with the image's configuration and its layers."""

    def __init__(self, path: Path, stop: threading.Event) -> None:
        self._stop = stop
        try:
            self._tar = tarfile.open(path, "r:")
        except (tarfile.TarError, OSError) as error:
            raise RegistryError("The build's image file cannot be read") from error
        try:
            [entry] = json.loads(self._member("manifest.json").read())
            self.config = self._member(entry["Config"]).read()
            self.layers: list[str] = entry["Layers"]
        except (ValueError, KeyError, TypeError) as error:
            self._tar.close()
            raise RegistryError("The build's image file is not a Docker image") from error

    def __enter__(self) -> SavedImage:
        return self

    def __exit__(self, *_: object) -> None:
        self._tar.close()

    def _member(self, name: str) -> IO[bytes]:
        found = self._tar.extractfile(name)  # follows the links older Dockers write for a repeated layer
        if found is None:
            raise KeyError(name)
        return found

    def write_layer(self, name: str, target: Path) -> None:
        """The layer, gzipped, as registries keep it."""
        try:
            source = self._member(name)
        except KeyError as error:
            raise RegistryError("The build's image file is incomplete") from error
        magic = source.read(4)
        source.seek(0)
        if magic == b"\x28\xb5\x2f\xfd":
            raise RegistryError("The image has layers compressed with zstd, which Packwright cannot push")
        with target.open("wb") as out:
            if magic[:2] == b"\x1f\x8b":
                _copy(source, out, self._stop)
            else:
                with gzip.GzipFile(filename="", fileobj=out, mode="wb", compresslevel=6, mtime=0) as packed:
                    _copy(source, packed, self._stop)


def _copy(source: IO[bytes], target: Any, stop: threading.Event) -> None:
    while chunk := source.read(_CHUNK):
        if stop.is_set():
            raise RegistryError("Packwright was stopped before the image was pushed")
        target.write(chunk)


def _described(path: Path, media_type: str) -> dict:
    with path.open("rb") as f:
        return {"mediaType": media_type, "size": path.stat().st_size,
                "digest": f"sha256:{hashlib.file_digest(f, 'sha256').hexdigest()}"}


class Registry:
    """One image repository, with one user name and token."""

    def __init__(self, repository: ImageRepository, username: str, token: str, stop: threading.Event | None = None) -> None:
        self.repository = repository
        self._basic = "Basic " + base64.b64encode(f"{username}:{token}".encode()).decode()
        self._stop = stop or threading.Event()
        # Redirects are not followed: they would carry the token along.
        self._http = httpx.Client(timeout=_TIMEOUT, headers={"User-Agent": "Packwright"})
        self._authorization: str | None = None
        self._realm: httpx.URL | None = None
        self._expires = 0.0

    def __enter__(self) -> Registry:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    # --- Requests and signing in ---

    def _send(self, method: str, url: str, doing: str, *, file: Path | None = None, **kwargs: Any) -> httpx.Response:
        """One request, signing in when the registry asks for it."""
        # An upload may be sent on to a storage host, which must not get the token.
        ours = url.startswith(f"{self.repository.base}/")
        headers = kwargs.pop("headers", {})
        if file is not None:
            headers |= {"Content-Type": "application/octet-stream", "Content-Length": str(file.stat().st_size)}
        response = self._once(method, url, doing, ours, file, headers, kwargs)
        if response.status_code == 401 and ours and "www-authenticate" in response.headers:
            self._sign_in(response, doing)
            response = self._once(method, url, doing, ours, file, headers, kwargs)
        return response

    def _once(self, method: str, url: str, doing: str, ours: bool, file: Path | None, headers: dict, kwargs: dict) -> httpx.Response:
        if ours and self._realm is not None and time.monotonic() > self._expires:
            self._fetch_token(doing)
        if ours and self._authorization:
            headers = headers | {"Authorization": self._authorization}
        if file is None:
            return self._try(doing, method, url, headers=headers, **kwargs)
        with Upload(file, self._stop) as content:
            return self._try(doing, method, url, headers=headers, content=content, **kwargs)

    def _try(self, doing: str, method: str, url: str | httpx.URL, **kwargs: Any) -> httpx.Response:
        try:
            return self._http.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            raise RegistryError(f"{doing}: could not reach {httpx.URL(url).host} ({type(error).__name__})") from error
        except httpx.InvalidURL as error:
            raise RegistryError(f"{doing}: the registry answered with an address that is not valid") from error

    def _sign_in(self, response: httpx.Response, doing: str) -> None:
        """Answer the registry's challenge: the user name and token themselves, or what its token service gives for them."""
        challenge = response.headers.get("www-authenticate", "")
        kind = challenge.split(" ", 1)[0].lower()
        if kind == "basic":
            self._realm, self._authorization = None, self._basic
            return
        params = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        if kind != "bearer" or not params.get("realm"):
            raise RegistryError(f"{doing}: the registry asks for a way to sign in that Packwright does not know")
        try:
            realm = httpx.URL(params["realm"])
        except httpx.InvalidURL as error:
            raise RegistryError(f"{doing}: the registry's sign-in address is not valid") from error
        if realm.scheme != "https" and not (realm.scheme == self.repository.scheme == "http"):
            raise RegistryError(f"{doing}: the registry wants the token sent over an unencrypted connection")
        # Always for pushing, also when only reading: to someone who may not push, a repository that is
        # not there yet and one that is not theirs look the same.
        query = {"scope": f"repository:{self.repository.path}:pull,push"}
        if params.get("service"):
            query["service"] = params["service"]
        self._realm = realm.copy_merge_params(query)
        self._fetch_token(doing)

    def _fetch_token(self, doing: str) -> None:
        assert self._realm is not None
        response = self._try(doing, "GET", self._realm, headers={"Authorization": self._basic})
        if response.status_code in (401, 403):
            raise RegistryError(f"{doing}: the user name or token was refused; the token may have expired")
        try:
            body = response.json() if response.is_success else {}
            token = body.get("token") or body.get("access_token")
            lifetime = int(body.get("expires_in") or 60)
        except (ValueError, TypeError, AttributeError):
            token = None
        if not token:
            raise RegistryError(f"{doing}: the registry's sign-in service answered HTTP {response.status_code} without a token")
        self._authorization = f"Bearer {token}"
        self._expires = time.monotonic() + max(lifetime - 10, 5)

    def _refused(self, response: httpx.Response, doing: str) -> RegistryError:
        status = response.status_code
        if response.is_redirect:
            return RegistryError(f"{doing}: the registry has moved; enter its new address in the project's settings")
        hint = {
            401: "the user name or token was refused, or may not push to this repository",
            403: "the token may not push to this repository",
            404: "not found; check the address. Some registries need the project created first",
            413: "a proxy in front of the registry refuses a layer this large",
            429: "the registry's rate limit is reached; try again later",
        }.get(status)
        detail = ""
        with suppress(ValueError, AttributeError, TypeError):
            detail = "; ".join(str(e.get("message") or e.get("code")) for e in response.json()["errors"])[:300]
        return RegistryError(f"{doing}: HTTP {status}" + (f", {hint}" if hint else "") + (f" ({detail})" if detail else ""))

    # --- What the registry has ---

    def manifest(self, tag: str) -> Manifest | None:
        """What a tag names, or None without the tag."""
        doing = f"Looking for {tag}"
        response = self._send("GET", f"{self.repository.api}/manifests/{tag}", doing, headers={"Accept": _ANY_MANIFEST})
        if response.status_code == 404:
            return None
        if not response.is_success:
            raise self._refused(response, doing)
        try:
            config = response.json().get("config") or {}
        except (ValueError, AttributeError) as error:
            raise RegistryError(f"{doing}: this address does not answer like a registry") from error
        return Manifest(response.content, response.headers.get("content-type", _MANIFEST), config.get("digest"))

    def tags(self) -> list[str]:
        doing, url, found = "Listing the tags", f"{self.repository.api}/tags/list?n=1000", []
        for _ in range(_MAX_PAGES):
            response = self._send("GET", url, doing)
            if not response.is_success:
                raise self._refused(response, doing)
            try:
                found += response.json().get("tags") or []
            except (ValueError, AttributeError) as error:
                raise RegistryError(f"{doing}: this address does not answer like a registry") from error
            following = response.links.get("next", {}).get("url")
            if not following:
                break
            url = urljoin(url, following)
        return found

    def check(self) -> None:
        """Whether the token may push here: an upload is opened and given up, which leaves nothing."""
        doing = "Checking the registry"
        opened = self._open_upload(doing)
        with suppress(RegistryError):
            self._send("DELETE", opened, doing)

    # --- Pushing ---

    def push(self, image: Path, tag: str, folder: Path, *, latest: bool = False) -> Pushed:
        """Push the exported image file as ``tag``, which must not be there with another image.

        ``latest`` moves that tag along, unless ``tag`` is no release or the
        registry has a newer one. ``folder`` is empty, for the unpacked parts.
        """
        unpacked = folder / "image.tar"
        try:
            with gzip.open(image, "rb") as packed, unpacked.open("wb") as out:
                _copy(packed, out, self._stop)
        except (EOFError, gzip.BadGzipFile) as error:
            raise RegistryError("The build's image file is damaged") from error
        with SavedImage(unpacked, self._stop) as saved:
            there = self.manifest(tag)
            if there and there.config != _digest(saved.config):
                raise RegistryError(
                    f"The registry already has another image as {tag}. A tag that is pushed is not replaced: delete it "
                    "there first, or use another version"
                )
            manifest = there or self._upload_parts(saved, folder)
        if not there:
            self._put(tag, manifest)
        note = None
        if latest:
            try:
                note = self._why_not_latest(tag)
                if note is None:
                    self._put(LATEST, manifest)
            except RegistryError as error:
                raise RegistryError(f"{tag} was pushed, but {LATEST} was not updated. {error}") from error
        return Pushed(manifest.digest, already=bool(there), latest=latest and note is None, latest_note=note)

    def _why_not_latest(self, tag: str) -> str | None:
        version = release_version(tag)
        if version is None:
            return f"{tag} is not a release version"
        newer = [(v, t) for t in self.tags() if (v := release_version(t)) and v > version]
        return f"the registry has {max(newer)[1]}, which is newer" if newer else None

    def _upload_parts(self, saved: SavedImage, folder: Path) -> Manifest:
        """Upload what the registry does not have; the manifest that puts it together."""
        part = folder / "part"
        part.write_bytes(saved.config)
        config = _described(part, _CONFIG)
        self._upload(part, config["digest"], "Uploading the image's configuration")
        layers: dict[str, dict] = {}
        for number, name in enumerate(saved.layers, 1):
            if name not in layers:
                saved.write_layer(name, part)
                layers[name] = _described(part, _LAYER)
                self._upload(part, layers[name]["digest"], f"Uploading layer {number} of {len(saved.layers)}")
        content = json.dumps({"schemaVersion": 2, "mediaType": _MANIFEST, "config": config,
                              "layers": [layers[name] for name in saved.layers]}).encode()
        return Manifest(content, _MANIFEST, config["digest"])

    def _open_upload(self, doing: str) -> str:
        url = f"{self.repository.api}/blobs/uploads/"
        response = self._send("POST", url, doing, headers={"Content-Length": "0"})
        return self._next(response, url, 202, doing)

    def _next(self, response: httpx.Response, url: str, expected: int, doing: str) -> str:
        """Where the registry wants the upload continued."""
        if response.status_code != expected:
            raise self._refused(response, doing)
        if not response.headers.get("location"):
            raise RegistryError(f"{doing}: this address does not answer like a registry")
        return urljoin(url, response.headers["location"])

    def _upload(self, file: Path, digest: str, doing: str) -> None:
        response = self._send("HEAD", f"{self.repository.api}/blobs/{digest}", doing)
        if response.is_success or response.is_redirect:  # there, or on the registry's storage host
            return
        if response.status_code != 404:
            raise self._refused(response, doing)
        url = self._open_upload(doing)
        url = self._next(self._send("PATCH", url, doing, file=file), url, 202, doing)
        response = self._send("PUT", str(httpx.URL(url).copy_merge_params({"digest": digest})), doing,
                              headers={"Content-Length": "0"})
        if response.status_code != 201:
            raise self._refused(response, doing)

    def _put(self, tag: str, manifest: Manifest) -> None:
        doing = f"Pushing {tag}"
        response = self._send("PUT", f"{self.repository.api}/manifests/{tag}", doing, content=manifest.content,
                              headers={"Content-Type": manifest.media_type})
        if response.status_code not in (200, 201, 202):
            raise self._refused(response, doing)
