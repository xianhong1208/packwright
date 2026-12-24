"""Releases on GitHub and Gitea (or Forgejo): find or create one, attach files.

Blocking code, run in a worker thread by app/services/releases: an upload can be
several GB. Nothing here logs or returns the token.

A release Packwright creates is a draft until every file is on it, so nobody
downloads half a release. One that exists already keeps its title, text and state,
and a file it already has is never replaced. When anything fails, what this
attempt added is taken off again, so the next attempt starts clean.
"""

from __future__ import annotations

import io
import logging
import threading
from collections.abc import Iterator
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

logger = logging.getLogger(__name__)

KINDS = ("github", "gitea")
NAMES = {"github": "GitHub", "gitea": "Gitea"}
MAX_URL_LENGTH = 500
# GitHub refuses a release file of this size or more.
GITHUB_MAX_FILE = 2 * 1024**3
# Per read or write, not for the whole upload; a server may take a while to store a large file.
_TIMEOUT = httpx.Timeout(30, read=300, write=120)
_MAX_PAGES = 200
READ_ONLY = "The token can read this repository but not write to it"


class ReleaseError(Exception):
    """The files could not be published; the message says why, for the person who set it up."""


@dataclass(frozen=True)
class Repository:
    kind: str
    base: str  # scheme, host and, for a Gitea under a path, that path
    path: str  # owner/name

    @property
    def url(self) -> str:
        return f"{self.base}/{self.path}"

    @property
    def api(self) -> str:
        if self.kind == "gitea":
            root = f"{self.base}/api/v1"
        elif self.base == "https://github.com":
            root = "https://api.github.com"
        else:
            root = f"{self.base}/api/v3"  # GitHub Enterprise Server
        return f"{root}/repos/{quote(self.path)}"


@dataclass(frozen=True)
class Published:
    url: str
    draft: bool


def parse_repository(kind: str, url: str) -> Repository:
    """The repository a page or clone URL names, or ReleaseError."""
    if kind not in KINDS:
        raise ReleaseError(f"Unknown service {kind!r}")
    url = url.strip()
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError as error:
        raise ReleaseError("The port in the repository URL is not valid") from error
    if len(url) > MAX_URL_LENGTH or parts.scheme not in ("https", "http") or not parts.hostname:
        raise ReleaseError("Enter the repository's address, for example https://github.com/owner/name")
    if parts.username or parts.password:
        raise ReleaseError("Leave the user name and token out of the address; the token has its own field")
    segments = [s for s in parts.path.removesuffix("/").removesuffix(".git").split("/") if s]
    if len(segments) < 2 or (kind == "github" and len(segments) != 2) or parts.query or parts.fragment \
            or any(s in (".", "..") for s in segments):
        raise ReleaseError("The address must end in owner/name, for example https://github.com/owner/name")
    if kind == "github" and parts.hostname.lower() == "github.com" and parts.scheme != "https":
        raise ReleaseError("Use https:// for github.com")
    host = parts.hostname.lower() if ":" not in parts.hostname else f"[{parts.hostname}]"
    base = "/".join([f"{parts.scheme}://{host}{f':{port}' if port else ''}", *segments[:-2]])
    return Repository(kind, base, "/".join(segments[-2:]))


class _Upload(io.BufferedReader):
    """A file that stops being read once ``stop`` is set, so a shutdown does not wait for it."""

    def __init__(self, path: Path, stop: threading.Event) -> None:
        super().__init__(io.FileIO(path))
        self._stop = stop

    def read(self, size: int | None = -1, /) -> bytes:
        if self._stop.is_set():
            raise ReleaseError("Packwright was stopped during the upload")
        return super().read(-1 if size is None else size)


class Forge:
    """One repository's releases, with one token."""

    def __init__(self, repository: Repository, token: str, stop: threading.Event | None = None) -> None:
        self.repository = repository
        self._stop = stop or threading.Event()
        github = repository.kind == "github"
        self._name = NAMES[repository.kind]
        # Redirects are not followed: they would carry the token along.
        self._http = httpx.Client(timeout=_TIMEOUT, headers={
            "Authorization": f"Bearer {token}" if github else f"token {token}",
            "Accept": "application/vnd.github+json" if github else "application/json",
            "User-Agent": "Packwright",
        })

    def __enter__(self) -> Forge:
        return self

    def __exit__(self, *_: object) -> None:
        self._http.close()

    def _call(self, method: str, url: str, doing: str, **kwargs: Any) -> Any:
        """The JSON answer, or ReleaseError naming what was being done and what went wrong."""
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx.HTTPError as error:
            raise ReleaseError(f"{doing}: could not reach {urlsplit(url).hostname} ({type(error).__name__})") from error
        if response.is_success:
            return response.json() if response.content else None
        raise ReleaseError(f"{doing}: {self._reason(response)}")

    def _reason(self, response: httpx.Response) -> str:
        status = response.status_code
        if response.is_redirect:
            return "the repository has moved; enter its new address in the project's settings"
        hint = {
            401: "the token was refused; it may have expired",
            403: "the token may not do this; it needs write access to the repository's "
                 + ("contents" if self.repository.kind == "github" else "code and releases"),
            404: "not found; check the address, and that the token can see the repository",
            413: "the file is larger than the server accepts",
        }.get(status)
        detail = ""
        with suppress(ValueError, AttributeError):
            body = response.json()
            errors = [e.get("message") or f"{e.get('field', '')} {e.get('code', '')}".strip()
                      for e in body.get("errors") or [] if isinstance(e, dict)]
            detail = "; ".join(str(p) for p in (body.get("message"), *errors) if p)[:300]
        return f"HTTP {status}" + (f", {hint}" if hint else "") + (f" ({detail})" if detail else "")

    def _pages(self, url: str, doing: str) -> Iterator[dict]:
        size = {"per_page": 100} if self.repository.kind == "github" else {"limit": 50}
        for page in range(1, _MAX_PAGES + 1):
            rows = self._call("GET", url, doing, params={**size, "page": page})
            yield from rows or []
            if not rows:
                return

    def check(self) -> None:
        """Whether the token reaches the repository and may write to it; changes nothing."""
        found = self._call("GET", self.repository.api, "Checking the repository")
        if not (found.get("permissions") or {}).get("push", True):
            raise ReleaseError(READ_ONLY)
        # That was about the token's user. The token itself may be limited to reading,
        # which only a write shows: there is no release 0 to delete.
        with suppress(httpx.HTTPError):
            if self._http.delete(f"{self.repository.api}/releases/0").status_code == 403:
                raise ReleaseError(READ_ONLY)

    def _find(self, tag: str) -> dict | None:
        # Listed, not asked for by tag: that finds no drafts.
        doing = "Looking for the release"
        return next((r for r in self._pages(f"{self.repository.api}/releases", doing) if r.get("tag_name") == tag), None)

    def _has_tag(self, tag: str) -> bool:
        """Whether GitHub has the tag; it then does not use a commit that is sent along, but may refuse
        it (see publish). Gitea just ignores one, so it is not asked."""
        if self.repository.kind == "gitea":
            return False
        found = self._call("GET", f"{self.repository.api}/git/matching-refs/tags/{quote(tag)}", "Looking for the tag")
        return any(ref.get("ref") == f"refs/tags/{tag}" for ref in found or [])

    def _files(self, release: dict) -> list[dict]:
        if self.repository.kind == "gitea":  # its asset list has no pages
            return self._call("GET", f"{self.repository.api}/releases/{release['id']}/assets", "Listing its files") or []
        return list(self._pages(f"{self.repository.api}/releases/{release['id']}/assets", "Listing its files"))

    def publish(self, tag: str, files: list[Path], *, draft: bool, commit: str | None = None) -> Published:
        """Attach ``files`` to the release of ``tag``, creating it when there is none.

        ``draft`` is for a release created here. ``commit`` is where the server puts
        the tag if it does not exist yet; without it, on the default branch.
        """
        if self.repository.kind == "github":
            for file in files:
                if file.stat().st_size >= GITHUB_MAX_FILE:
                    raise ReleaseError(f"{file.name} is {file.stat().st_size / 1024**3:.1f} GiB; GitHub takes files under 2 GiB")
        release = self._find(tag)
        created = release is None
        if release is None:
            body: dict[str, Any] = {"tag_name": tag, "name": tag, "draft": True}
            if commit and not self._has_tag(tag):
                body["target_commitish"] = commit
            try:
                release = self._call("POST", f"{self.repository.api}/releases", "Creating the release", json=body)
            except ReleaseError as error:
                if "target_commitish" in body and self.repository.kind == "github" and "HTTP 403" in str(error):
                    raise ReleaseError(
                        f"{error}. There is no tag {tag} yet, and GitHub refuses to put one on a commit whose workflow files "
                        "differ from the default branch's unless the token also has Workflows: Read and write. Push the tag "
                        "first, or give the token that permission"
                    ) from error
                raise
        elif release.get("immutable"):
            raise ReleaseError(f"The release {tag} is immutable; files cannot be added to it")
        else:
            taken = {f["name"] for f in self._files(release)} & {f.name for f in files}
            if taken:
                raise ReleaseError(
                    f"The release {tag} already has {', '.join(sorted(taken))}. Files that are published are not "
                    "replaced: delete them from the release first, or use another version"
                )
        try:
            for file in files:
                self._upload(release, file)
            if created and not draft:
                release = self._call("PATCH", f"{self.repository.api}/releases/{release['id']}", "Publishing the draft",
                                     json={"tag_name": tag, "draft": False})
        except BaseException:
            self._take_back(release, created, {f.name for f in files})
            raise
        return Published(url=release["html_url"], draft=bool(release["draft"]))

    def _upload(self, release: dict, file: Path) -> None:
        doing = f"Uploading {file.name}"
        with _Upload(file, self._stop) as content:
            if self.repository.kind == "github":
                self._call("POST", release["upload_url"].split("{")[0], doing, params={"name": file.name}, content=content,
                           headers={"Content-Type": "application/octet-stream", "Content-Length": str(file.stat().st_size)})
            else:
                self._call("POST", f"{self.repository.api}/releases/{release['id']}/assets", doing,
                           params={"name": file.name}, files={"attachment": (file.name, content)})

    def _take_back(self, release: dict, created: bool, names: set[str]) -> None:
        """Undo a failed attempt. ``publish`` checked that none of ``names`` was there before it."""
        api = f"{self.repository.api}/releases"
        try:
            if created:
                self._call("DELETE", f"{api}/{release['id']}", "Removing the unfinished draft")
                return
            for file in self._files(release):
                if file["name"] in names:
                    where = f"{api}/assets/{file['id']}" if self.repository.kind == "github" \
                        else f"{api}/{release['id']}/assets/{file['id']}"
                    self._call("DELETE", where, f"Removing {file['name']}")
        except (ReleaseError, httpx.HTTPError) as error:
            logger.warning("Could not clean up the release after a failed attempt: %s", error)
