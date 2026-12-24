"""Run a build's own code as a system account that can read nothing of the service's.

A build runs code from the repository being built: package scripts, setup.py, the
program itself in the smoke test. As the service's account that code could read the
service's .env and database, and other builds. Here each build gets one of
MAX_CONCURRENT_BUILDS unprivileged uids (BUILD_UID_START and up) for as long as it
runs. The uids are never shared between two running builds, and need no passwd entry.

The service keeps doing what it did around those steps (writing the version, copying
packages, packing the output), and it can read everything. So the folder changes hands:

    give     the build's folders are chowned to its uid, and only then the step runs
    take     every process of the uid is killed, the folders are chowned back, and links
             that lead out of them are removed

While the service works in the folder no process of the build exists, and there is no
link in it that would make the service read or write a file of its own on the build's
behalf. That is the one fact everything else here depends on.

Switching users needs root, or a launcher that may: the Docker image has a copy of
setpriv with only cap_setuid and cap_setgid, executable by the service's group. Where
it is not possible, BUILD_ISOLATION=auto builds as the service account and says so;
"required" refuses to build.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.engine import make_url

from app import config
from app.schemas.task import SourceType
from app.services.task_manager import task_manager

logger = logging.getLogger(__name__)

# The image's setpriv with file capabilities; elsewhere the system's own is used.
IMAGE_LAUNCHER = Path("/usr/local/libexec/packwright/setpriv")
COMMAND_TIMEOUT = 600  # chown of a large workspace or cache
KILL_TIMEOUT = 10.0

LOCAL_REASON = "Builds of a folder on this server run as the service's own account"
OFF_REASON = "BUILD_ISOLATION is off"
# For the build's page: the problems name paths on the server.
SERVER_REASON = "This server cannot isolate builds; the Machine page tells an administrator why"

# Under GIT_WORKSPACE_DIR, so caches and workspaces share a filesystem.
_BUILDS, _CACHES, _TOOLCHAIN = ".builds", ".caches", ".toolchain"
CACHE_KINDS = ("uv", "frontend", "compile")

_FRONTEND_TOOLS = ("node", "npm", "npx", "corepack", "yarn", "pnpm", "bun")
_PYTHON_NAME = re.compile(r"python[0-9.]*t?")
# sysdeps/generic/unsecvars.h, and what is specific to Linux
_DROPPED_BY_GLIBC = re.compile(
    r"TMPDIR|TZDIR|LD_.*|GLIBC_TUNABLES|GCONV_PATH|GETCONF_DIR|HOSTALIASES|LOCALDOMAIN|LOCPATH|MALLOC_.*|NIS_PATH|NLSPATH"
    r"|RESOLV_HOST_CONF|RES_OPTIONS"
)
# Where the account's own tools keep logins that builds used to pick up.
_ACCOUNT_CONFIG = (".npmrc", ".yarnrc", ".yarnrc.yml", ".netrc", ".config/uv/uv.toml", ".config/pip/pip.conf",
                   ".config/pnpm/rc", ".bunfig.toml")


class IsolationError(RuntimeError):
    """A build that must be isolated cannot be, or its folder could not be taken back."""


def _root() -> Path:
    return Path(config.get_settings().git_workspace_dir).resolve()


# ---------- switching users ----------


def _launcher() -> str | None:
    return str(IMAGE_LAUNCHER) if IMAGE_LAUNCHER.exists() else shutil.which("setpriv")


def _as_user(uid: int) -> list[str]:
    """The command prefix that runs the rest as ``uid``: no groups, no capabilities,
    and no way to gain any (sudo and other setuid programs do nothing)."""
    return [_launcher() or "setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups",
            "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--"]


def _as_root(command: list[str]) -> list[str]:
    if os.geteuid() == 0:
        return command
    return [_launcher() or "setpriv", "--reuid=0", "--regid=0", "--clear-groups", "--", *command]


def _run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=COMMAND_TIMEOUT,
        cwd="/", env={"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C.UTF-8"},
    )


def _chown(uid: int, gid: int, paths: Iterable[Path | str]) -> None:
    # -h with -R: links themselves, never what they point to. GNU chown does a
    # folder after its contents, so a folder's own owner says the work was finished.
    done = _run(_as_root(["chown", "-hR", f"{uid}:{gid}", "--", *map(str, paths)]))
    if done.returncode:
        raise IsolationError(f"Could not change the owner of the build's files: {done.stderr.strip()[-500:]}")


def _processes_of(uid: int) -> list[int]:
    """Live processes of ``uid``. A zombie runs nothing, and init reaps it."""
    found = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            status = (entry / "status").read_text()
        except OSError:
            continue
        fields = dict(line.split(":\t", 1) for line in status.splitlines() if ":\t" in line)
        if str(uid) in fields.get("Uid", "").split() and not fields.get("State", "").startswith(("Z", "X")):
            found.append(int(entry.name))
    return found


def _signal_all(uid: int, sig: int) -> None:
    # As the uid itself, kill(-1) reaches exactly its processes, whatever session or
    # group they moved to, and the service needs no right to signal other users.
    _run([*_as_user(uid), "sh", "-c", f"kill -{int(sig)} -1"])


def _kill_all(uid: int) -> None:
    deadline = time.monotonic() + KILL_TIMEOUT
    while _processes_of(uid):
        if time.monotonic() > deadline:
            raise IsolationError(f"Processes of the build (uid {uid}) could not be stopped")
        _signal_all(uid, signal.SIGKILL)
        time.sleep(0.02)


# ---------- can this server isolate builds? ----------


@dataclass(frozen=True)
class Status:
    mode: str
    available: bool
    problems: list[str] = field(default_factory=list)
    notices: list[str] = field(default_factory=list)


def _uids() -> range:
    settings = config.get_settings()
    return range(settings.build_uid_start, settings.build_uid_start + max(1, settings.max_concurrent_builds))


def _private_paths() -> list[Path]:
    """What a build must not be able to open."""
    settings = config.get_settings()
    paths = [config.APP_ENV_FILE, Path(".env").absolute(), Path(settings.docker_images_dir).absolute(),
             Path(settings.build_records_dir).absolute()]
    # What builds that ran as the service's account cached.
    paths += [Path(folder).expanduser().absolute() for folder in (
        settings.bootstrap_uv_cache_dir, settings.frontend_cache_dir, settings.nuitka_cache_dir) if folder.strip()]
    if settings.is_sqlite and (name := make_url(settings.sync_database_url).database):
        paths += [Path(name + suffix).absolute() for suffix in ("", "-wal", "-shm", "-journal")]
    root = _root()
    if root.is_dir():
        paths += [p for p in root.iterdir() if p.name not in (_BUILDS, _CACHES, _TOOLCHAIN) and not p.is_symlink()]
    return [p for p in paths if p.exists()]


def _tighten() -> None:
    """Take "other" access away from the service's files. Where that fails (someone
    else's file), the probe below finds it."""
    for path in _private_paths():
        with contextlib.suppress(OSError):
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o007)
    root = _root()
    for folder in (root, root / _BUILDS, root / _CACHES):
        folder.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(OSError):  # enter, but not list
            folder.chmod(stat.S_IMODE(folder.stat().st_mode) & ~0o007 | 0o001)


def _tools() -> list[str]:
    """Every program a build may start, as this service finds it."""
    from app.services.nuitka_worker import _APP_ROOT

    settings = config.get_settings()
    found = [sys.executable, shutil.which(settings.uv_binary), shutil.which("ccache"), shutil.which("gcc")]
    found += [shutil.which(name) for name in _FRONTEND_TOOLS]
    found += [str(p) for p in sorted(_APP_ROOT.glob(".venv-py3*/bin/python")) if p.exists()]
    return [f for f in found if f]


def _try_handover(uid: int) -> None:
    """Give a folder away and take it back: a container may let the service switch users
    and still refuse this, and then every build would fail."""
    folder = Path(tempfile.mkdtemp(prefix=".probe-", dir=_root()))
    try:
        (folder / "file").touch()
        _chown(uid, uid, [folder])
        _chown(os.geteuid(), os.getegid(), [folder])
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# Run as a build uid. Prints one line per problem; the first says it ran at all.
_PROBE = """
echo ran
enter=$1; shift
[ -x "$enter" ] || echo "enter $enter"
while [ "$1" != -- ]; do [ -x "$1" ] || echo "tool $1"; shift; done
shift
for p in "$@"; do if [ -r "$p" ] || { [ -d "$p" ] && [ -x "$p" ]; }; then echo "secret $p"; fi; done
"""


def check() -> Status:
    """Whether builds can be isolated here, tried rather than assumed: as a build uid,
    start the tools and try to open the service's files."""
    mode = config.get_settings().build_isolation
    if mode == "off":
        return Status(mode, False, [OFF_REASON])
    if _launcher() is None:
        return Status(mode, False, ["setpriv (util-linux) is not installed"])
    uids = _uids()
    if os.geteuid() in uids or uids.start < 1:
        return Status(mode, False, [f"BUILD_UID_START={uids.start} covers the service's own account or root"])
    switching = f"Packwright runs as uid {os.geteuid()}, which may not switch users"
    try:
        if _run(_as_root(["true"])).returncode or _run([*_as_user(uids.start), "true"]).returncode:
            return Status(mode, False, [switching])
        # At 0 a build could hard-link any file and have it chowned to itself. Root reads it.
        if _run(_as_root(["cat", "/proc/sys/fs/protected_hardlinks"])).stdout.strip() != "1":
            return Status(mode, False, ["The kernel setting fs.protected_hardlinks is not 1"])
        _tighten()
        _try_handover(uids.start)
        probe = _run([*_as_user(uids.start), "sh", "-c", _PROBE, "probe", str(_root()), *_tools(), "--",
                      *map(str, _private_paths())])
    except IsolationError as error:
        return Status(mode, False, [str(error)])
    except (OSError, subprocess.TimeoutExpired) as error:
        return Status(mode, False, [f"{switching} ({error})"])
    lines = probe.stdout.splitlines()
    if lines[:1] != ["ran"]:
        return Status(mode, False, [f"A test command as uid {uids.start} failed: {probe.stderr.strip()[-300:]}"])
    said = {"enter": "A build account cannot enter {} (one of the folders above it is private)",
            "tool": "A build account cannot run {}",
            "secret": "A build account can open {}"}
    problems = [said[kind].format(path) for kind, path in (line.split(" ", 1) for line in lines[1:])]
    notices = [f"Builds do not read ~/{name} of the service's account" for name in _ACCOUNT_CONFIG
               if (Path.home() / name).is_file()]
    return Status(mode, not problems, problems, notices)


def recover() -> None:
    """Take back what builds held when the service stopped. At startup, before anything
    else touches a workspace, and also with isolation switched off since."""
    root = _root()
    left = sorted((root / _BUILDS).iterdir()) if (root / _BUILDS).is_dir() else []
    held = sorted((root / _CACHES).iterdir()) if (root / _CACHES).is_dir() else []
    held = [folder for folder in held if folder.lstat().st_uid != os.geteuid()]
    for uid in {folder.lstat().st_uid for folder in (*left, *held)} - {os.geteuid()}:
        _kill_all(uid)
    if held:
        _chown(os.geteuid(), os.getegid(), held)
    for folder in left:
        workspace = root / folder.name
        _chown(os.geteuid(), os.getegid(), [folder, *([workspace] if workspace.is_dir() else [])])
        Sandbox(os.geteuid(), workspace, folder, folder / "caches").scrub()
        shutil.rmtree(folder, ignore_errors=True)
        logger.warning("Took back the workspace of build %s, which was running when the service stopped", folder.name)


async def start() -> None:
    """At startup: clean up after a crash, and say in the log whether builds are isolated."""
    try:
        await asyncio.to_thread(recover)
    except (IsolationError, OSError, subprocess.TimeoutExpired):
        logger.exception("Could not take back the folders of builds that were interrupted")
    status = await asyncio.to_thread(check)
    if status.available:
        uids = _uids()
        logger.info("Builds are isolated: each runs as its own account (uid %d to %d)", uids.start, uids.stop - 1)
    else:
        logger.warning(
            "Builds are not isolated%s: %s", " and are refused" if status.mode == "required" else
            ", they run as the service's account and can read its files", "; ".join(status.problems),
        )
    for notice in status.notices:
        logger.warning("%s", notice)


# ---------- one build ----------


@dataclass
class Sandbox:
    """The account and folders of one running build."""

    uid: int
    workspace: Path
    folder: Path  # its home, temporary files and, without a cache of the project, caches
    caches: Path

    @property
    def home(self) -> Path:
        return self.folder / "home"

    def give(self, *also: str) -> None:
        _chown(self.uid, self.uid, [self.workspace, self.folder, *also])

    def take(self) -> list[str]:
        """Make the folders the service's again; the paths removed from them."""
        _kill_all(self.uid)
        # A build that failed before its first step has already deleted its workspace.
        folders = [path for path in (self.workspace, self.folder) if path.exists()]
        _chown(os.geteuid(), os.getegid(), folders)
        # The build may have opened its folders to other accounts.
        for path in folders:
            path.chmod(stat.S_IMODE(path.stat().st_mode) & ~0o077 | 0o700)
        return self.scrub()

    def scrub(self) -> list[str]:
        """Remove links that lead out of the build's folders, and pipes and sockets.

        The service would follow such a link: `dist/logo.png -> /srv/packwright/.env`
        ends up in the download. A virtualenv's `bin/python` is the one that has to
        stay, and only when it leads to an interpreter.
        """
        removed = []
        inside = (self.workspace.resolve(), self.folder.resolve())
        for root in inside:
            for parent, folders, files in os.walk(root):
                for name in (*folders, *files):
                    path = Path(parent, name)
                    mode = path.lstat().st_mode
                    if stat.S_ISREG(mode) or stat.S_ISDIR(mode):
                        continue
                    if stat.S_ISLNK(mode):
                        target = Path(os.path.realpath(path))
                        if any(target.is_relative_to(i) for i in inside) or self._is_interpreter(path, target):
                            continue
                    if not os.access(parent, os.W_OK):
                        os.chmod(parent, 0o700)
                    path.unlink()
                    removed.append(str(path.relative_to(root)))
        return removed

    def _is_interpreter(self, link: Path, target: Path) -> bool:
        homes = [self.caches / "uv" / "python", *map(Path, _python_folders()), Path(sys.base_prefix), Path("/usr")]
        return (link.parent.name == "bin" and _PYTHON_NAME.fullmatch(link.name) is not None
                and _PYTHON_NAME.fullmatch(target.name) is not None and target.parent.name == "bin"
                and target.is_file() and any(target.is_relative_to(h.resolve()) for h in homes))

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """``base`` with the build's own home and temporary folder."""
        path = os.pathsep.join([base.get("PATH", os.defpath), *(f"{p}/bin" for p in _python_folders())])
        return {**base, "PATH": path, "HOME": str(self.home), "TMPDIR": str(self.folder / "tmp"),
                "USER": "packwright-build", "LOGNAME": "packwright-build"}


def _python_folders() -> list[str]:
    """Interpreters uv installed for the service (UV_PYTHON_INSTALL_DIR). A build's uv
    has an install folder of its own and finds these on PATH, so it downloads neither."""
    folder = os.environ.get("UV_PYTHON_INSTALL_DIR")
    return [str(p) for p in sorted(Path(folder).glob("cpython-*")) if not p.is_symlink()] if folder else []


_running: dict[str, Sandbox] = {}
_uids_in_use: set[int] = set()
_caches_in_use: set[str] = set()


def of(task_id: str) -> Sandbox | None:
    """The sandbox of a running build; None when it runs as the service's account."""
    return _running.get(task_id)


def cache_root() -> Path:
    return _root() / _CACHES


def toolchain_root() -> Path:
    """Where the service makes a Nuitka environment that every build may run."""
    return _root() / _TOOLCHAIN


@contextlib.contextmanager
def hold_cache(project: str):
    """Keep builds from using a project's caches; yields False when one uses them now."""
    if project in _caches_in_use:
        yield False
        return
    _caches_in_use.add(project)
    try:
        yield True
    finally:
        _caches_in_use.discard(project)


@dataclass(frozen=True)
class Plan:
    """What a build about to start gets: ``reason`` says why it is not isolated."""

    isolated: bool
    reason: str | None = None


async def plan(source_type: SourceType) -> Plan:
    """Whether this build is isolated. Raises IsolationError when it has to be and cannot."""
    status = await asyncio.to_thread(check)
    local = source_type != SourceType.GIT
    if status.available and not local:
        return Plan(True)
    reason = LOCAL_REASON if local else OFF_REASON if status.mode == "off" else SERVER_REASON
    if status.mode == "required":
        raise IsolationError(f"BUILD_ISOLATION=required, and this build cannot be isolated: {reason}")
    return Plan(False, reason)


@contextlib.asynccontextmanager
async def sandbox(task_id: str, workspace: Path, project_id: int | None) -> AsyncIterator[Sandbox]:
    """An account, a home and the project's caches for one build, until it ends.

    One build at a time uses a project's caches. Another build of the project that runs
    meanwhile starts with empty ones, thrown away with it: sharing them would need both
    builds to be able to change each other's files.
    """
    uid = next(u for u in _uids() if u not in _uids_in_use)
    _uids_in_use.add(uid)
    try:
        project = str(project_id) if project_id is not None else ""
        with hold_cache(project) if project else contextlib.nullcontext(False) as own_cache:
            folder = _root() / _BUILDS / task_id
            box = Sandbox(uid, workspace, folder, cache_root() / project if own_cache else folder / "caches")

            def prepare() -> None:
                _kill_all(uid)
                for path in (box.home, folder / "tmp", *(box.caches / kind for kind in CACHE_KINDS)):
                    path.mkdir(parents=True, exist_ok=True)
                folder.chmod(0o700)
                workspace.chmod(0o700)
                if own_cache:
                    box.caches.chmod(0o700)
                    _chown(uid, uid, [box.caches])

            def close() -> None:
                box.take()
                if own_cache:
                    _chown(os.geteuid(), os.getegid(), [box.caches])
                    box.caches.chmod(0o700)
                    os.utime(box.caches)  # when it was last used, for the size cap
                shutil.rmtree(folder, ignore_errors=True)

            try:
                await asyncio.to_thread(prepare)
                # The commit can bring such links too.
                await log_removed(task_id, await asyncio.to_thread(box.scrub))
                _running[task_id] = box
                yield box
            finally:
                _running.pop(task_id, None)
                await asyncio.shield(asyncio.to_thread(close))
    finally:
        _uids_in_use.discard(uid)


# ---------- one step ----------


class Step:
    """How to start one command of a build, and how to signal what it started."""

    def __init__(self, command: list[str], cwd: str, env: dict[str, str] | None, uid: int | None) -> None:
        self.command, self.cwd, self.env, self.uid = command, cwd, env, uid

    def signal(self, pid: int, sig: int) -> None:
        """Signal the group ``pid`` leads; for an isolated build, all of its processes."""
        if self.uid is not None:
            _signal_all(self.uid, sig)
            return
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pid, sig)


def _without_launcher(command: list[str]) -> list[str]:
    """A build that runs as the service's account must not use the launcher in the image,
    or it could become any user: file capabilities do nothing after --no-new-privs."""
    if os.geteuid() == 0 or not IMAGE_LAUNCHER.exists():
        return command
    return ["setpriv", "--inh-caps=-all", "--ambient-caps=-all", "--no-new-privs", "--", *command]


@contextlib.asynccontextmanager
async def step(
    task_id: str, command: list[str], *, cwd: Path, env: Mapping[str, str] | None, terminal: str | None = None
) -> AsyncIterator[Step]:
    """Everything around running one command that executes a project's code.

    ``terminal`` is the terminal the command gets, which it must own to open /dev/stdout.
    """
    box = of(task_id)
    if box is None:
        yield Step(_without_launcher(command), str(cwd), None if env is None else dict(env), None)
        return
    environment = box.environment(env or {})
    # glibc drops these when it starts a program with file capabilities, as the image's
    # launcher is, so they are set after it. Only these: other accounts can read a
    # command line, and the rest of the environment can hold a secret.
    dropped = [f"{name}={value}" for name, value in environment.items() if _DROPPED_BY_GLIBC.fullmatch(name)]
    # env --chdir: the folder is the build's by then, and closed to the service. nice
    # changes nothing: env would take a program with "=" in its path for a variable.
    started = Step(
        [*_as_user(box.uid), "env", f"--chdir={cwd}", "--", *dropped, "nice", "-n", "0", *command],
        "/", environment, box.uid,
    )
    try:
        await asyncio.to_thread(box.give, *([terminal] if terminal else []))
        yield started
    finally:
        await log_removed(task_id, await asyncio.shield(asyncio.to_thread(box.take)))


async def log_removed(task_id: str, removed: list[str]) -> None:
    if removed:
        more = f" and {len(removed) - 10} more" if len(removed) > 10 else ""
        await task_manager.append_log(
            task_id, "⚠ Removed links that lead out of the build's folder, and pipes and sockets: "
            + ", ".join(removed[:10]) + more,
        )
