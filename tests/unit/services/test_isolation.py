"""
Tests for running builds as accounts of their own.
Source: app/services/isolation (and the steps that go through it)

The classes marked `switching` start real processes as other uids, which needs root
(or the image's launcher). CI's test job runs unprivileged and skips them; there the
same promises are checked in the real image by scripts/docker_smoke.sh.
"""

import asyncio
import os
import shutil
import socket
import stat
import tempfile
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.schemas.task import SourceType
from app.services import isolation
from app.services.ports import Listener, user_listeners

# Not the default, in case a Packwright runs on this machine, and apart for runs side by side.
FIRST_UID = 53000 + os.getpid() % 500 * 2

# A launcher with the image's file capabilities, to run these as an unprivileged user too.
if launcher := os.environ.get("PACKWRIGHT_TEST_LAUNCHER"):
    isolation.IMAGE_LAUNCHER = Path(launcher)
switching = pytest.mark.skipif(
    not isolation.IMAGE_LAUNCHER.exists() and (os.geteuid() != 0 or shutil.which("setpriv") is None),
    reason="needs root and setpriv, or the image's launcher, to start other users' processes",
)


@pytest.fixture
def log(mocker):
    lines: list[str] = []

    async def append_log(_task_id, line):
        lines.append(line)

    mocker.patch.object(isolation.task_manager, "append_log", append_log)
    return lines


@pytest.fixture
def server(mocker):
    """A service with its own files, in a folder other accounts may enter (tmp_path is not one)."""
    base = Path(tempfile.mkdtemp(prefix="pw-isolation-"))
    base.chmod(0o755)
    (base / ".env").write_text("JWT_SECRET_KEY=service-secret\n")
    (base / "packwright.db").write_text("users")
    for name in ("images", "records"):
        (base / name).mkdir()
    settings = Settings(
        _env_file=None, database_url=f"sqlite:///{base}/packwright.db", git_workspace_dir=str(base / "ws"),
        docker_images_dir=str(base / "images"), build_records_dir=str(base / "records"), bootstrap_uv_cache_dir="",
        frontend_cache_dir="", nuitka_cache_dir="", build_uid_start=FIRST_UID, max_concurrent_builds=2,
    )
    mocker.patch.object(isolation.config, "get_settings", return_value=settings)
    mocker.patch.object(isolation.config, "APP_ENV_FILE", base / ".env")
    mocker.patch.object(isolation, "_tools", return_value=["/bin/sh"])
    yield base, settings
    for uid in range(FIRST_UID, FIRST_UID + 2):
        isolation._kill_all(uid)
    shutil.rmtree(base, ignore_errors=True)


def _workspace(base: Path, task_id: str) -> Path:
    folder = base / "ws" / task_id
    folder.mkdir(parents=True)
    (folder / "main.py").write_text("print('hi')\n")
    return folder


async def _step(task_id: str, script: str, cwd: Path) -> tuple[int, str]:
    async with isolation.step(task_id, ["sh", "-c", script], cwd=cwd, env={"PATH": os.environ["PATH"]}) as step:
        proc = await asyncio.create_subprocess_exec(
            *step.command, cwd=step.cwd, env=step.env, start_new_session=True,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        out, _ = await proc.communicate()
    return proc.returncode, out.decode()


@switching
@pytest.mark.unit
@pytest.mark.asyncio
class TestRealAccounts:
    async def test_tc_iso_001_a_build_cannot_read_the_service_or_another_build(self, server, log):
        """TC-ISO-001: the service's .env, database and environment, and another running
        build's workspace, home and caches, are all closed; its own folder is not."""
        base, _ = server
        assert (await isolation.plan(SourceType.GIT)).isolated
        one, two = _workspace(base, "one"), _workspace(base, "two")
        async with isolation.sandbox("one", one, 1), isolation.sandbox("two", two, 2) as other:
            assert isolation.of("one").uid != other.uid
            for path in (base / ".env", base / "packwright.db", f"/proc/{os.getpid()}/environ", two / "main.py"):
                code, out = await _step("one", f"cat {path}", one)
                assert code != 0 and "Permission denied" in out, path
            for folder in (base / "images", base / "ws", two, other.home, other.caches):
                code, _ = await _step("one", f"ls {folder}", one)
                assert code != 0, folder
            code, out = await _step("one", "cat main.py && echo x > made && id -u && echo $HOME && touch $TMPDIR/t", one)
            assert code == 0 and str(isolation.of("one").uid) in out and str(isolation.of("one").home) in out

    async def test_tc_iso_002_the_service_gets_every_file_back(self, server, log):
        """TC-ISO-002: after a step the workspace is the service's again, private files included."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None):
            await _step("one", "mkdir -p out/deep; echo x > out/deep/f; chmod 600 out/deep/f; chmod 777 .", ws)
            assert (ws / "out/deep/f").stat().st_uid == os.geteuid()
            assert stat.S_IMODE(ws.stat().st_mode) == 0o700
        assert not (base / "ws" / ".builds" / "one").exists()

    async def test_tc_iso_003_nothing_of_a_step_outlives_it(self, server, log):
        """TC-ISO-003: a process that left the step's session is stopped with it."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None) as box:
            await _step("one", "setsid sh -c 'while :; do touch still-here; sleep 0.05; done' >/dev/null 2>&1 & sleep 0.3", ws)
            assert (ws / "still-here").exists()
            assert isolation._processes_of(box.uid) == []
            (ws / "still-here").unlink()
            await asyncio.sleep(0.3)
            assert not (ws / "still-here").exists()

    async def test_tc_iso_004_links_out_of_the_folder_are_removed(self, server, log):
        """TC-ISO-004: the service never finds a link to a file of its own, a pipe that would
        block it, or a relative way out; links inside stay. The log names what was removed."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None):
            await _step("one", f"mkdir dist; ln -s {base}/.env dist/logo.png; ln -s ../../../.env dist/up; "
                               f"ln -s {base}/ws dist/all; mkfifo dist/pipe; ln -s main.py ok; ln -s {base}/new dist/new; "
                               f"mkdir ro; ln -s /etc/passwd ro/p; chmod 555 ro; mkdir -p bin; ln -s {base}/.env bin/python3",
                        ws)
        assert list((ws / "dist").iterdir()) == []
        assert (ws / "ok").is_symlink() and not list((ws / "ro").iterdir()) and not list((ws / "bin").iterdir())
        assert any("dist/logo.png" in line for line in log)

    async def test_tc_iso_005_links_in_the_commit_are_removed_before_the_service_reads(self, server, log):
        """TC-ISO-005: a repository can bring such a link too."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        (ws / "packwright.toml").symlink_to(base / ".env")
        async with isolation.sandbox("one", ws, None):
            assert not (ws / "packwright.toml").is_symlink()

    async def test_tc_iso_015_a_virtualenv_keeps_its_interpreter(self, server, log):
        """TC-ISO-015: .venv/bin/python leads out of the folder and has to stay, or no
        dependency of the project would be found; it may lead to an interpreter only."""
        import sys

        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        real = os.path.realpath(sys.executable)
        async with isolation.sandbox("one", ws, None):
            await _step("one", f"mkdir -p .venv/bin; ln -s {real} .venv/bin/python; ln -s python .venv/bin/python3; "
                               f"ln -s {real} python3; ln -s {Path(real).parent} .venv/bin/python3.99", ws)
            assert os.path.realpath(ws / ".venv/bin/python3") == real
            assert not (ws / "python3").is_symlink() and not (ws / ".venv/bin/python3.99").is_symlink()

    async def test_tc_iso_016_the_environment_arrives_whole(self, server, log):
        """TC-ISO-016: also what glibc drops behind the image's launcher (TMPDIR, LD_*); and no
        other variable is on the command line, which every account can read."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        env = {"PATH": os.environ["PATH"], "LD_LIBRARY_PATH": "/opt/x", "NPM_CONFIG__AUTH": "secret"}
        async with isolation.sandbox("one", ws, None) as box:
            async with isolation.step("one", ["env"], cwd=ws, env=env) as step:
                assert not any("secret" in part for part in step.command)
                assert f"TMPDIR={box.folder}/tmp" in step.command
                proc = await asyncio.create_subprocess_exec(
                    *step.command, cwd=step.cwd, env=step.env, stdout=asyncio.subprocess.PIPE)
                seen = (await proc.communicate())[0].decode().splitlines()
            assert {f"TMPDIR={box.folder}/tmp", "LD_LIBRARY_PATH=/opt/x", "NPM_CONFIG__AUTH=secret"} <= set(seen)

    async def test_tc_iso_017_any_program_name_runs(self, server, log):
        """TC-ISO-017: a program called a=b is started, not taken for a variable: that would end
        with exit code 0, which the smoke test reads as a program that works."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        (ws / "a=b").write_text("#!/bin/sh\nexit 7\n")
        (ws / "a=b").chmod(0o755)
        async with isolation.sandbox("one", ws, None):
            async with isolation.step("one", [str(ws / "a=b")], cwd=ws, env={"PATH": os.environ["PATH"]}) as step:
                proc = await asyncio.create_subprocess_exec(*step.command, cwd=step.cwd, env=step.env)
                assert await proc.wait() == 7

    async def test_tc_iso_006_no_way_to_more_rights(self, server, log):
        """TC-ISO-006: no groups, no capabilities, and setuid programs give none."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None) as box:
            _, out = await _step("one", "id -G; grep -E 'CapPrm|CapEff|CapInh|CapAmb|NoNewPrivs' /proc/self/status", ws)
        lines = out.split()
        assert lines[0] == str(box.uid)
        assert lines[lines.index("NoNewPrivs:") + 1] == "1"
        assert all(lines[lines.index(f"Cap{c}:") + 1].strip("0") == "" for c in ("Prm", "Eff", "Inh", "Amb"))

    async def test_tc_iso_007_a_projects_cache_is_its_own(self, server, log):
        """TC-ISO-007: a project's next build finds what the last one cached, with whatever uid
        it gets; another project's build cannot open it, and one of the same project that runs
        at the same time gets empty caches of its own."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = {name: _workspace(base, name) for name in ("a", "b", "c", "d")}
        async with isolation.sandbox("a", ws["a"], 7) as first:
            await _step("a", f"echo wheel > {first.caches}/uv/w; chmod 600 {first.caches}/uv/w", ws["a"])
            async with isolation.sandbox("b", ws["b"], 7) as twin:
                assert twin.caches != first.caches
                assert (await _step("b", f"cat {first.caches}/uv/w", ws["b"]))[0] != 0
        async with isolation.sandbox("c", ws["c"], 8):  # takes the uid the first build had
            assert (await _step("c", f"cat {first.caches}/uv/w", ws["c"]))[0] != 0
            async with isolation.sandbox("d", ws["d"], 7) as later:
                assert later.uid != first.uid
                assert (await _step("d", f"cat {later.caches}/uv/w", ws["d"])) == (0, "wheel\n")

    async def test_tc_iso_008_a_crash_is_cleaned_up_at_the_next_start(self, server, log):
        """TC-ISO-008: a service that died in the middle of a step takes the workspace and the
        cache back, stops what still runs, and leaves no link for the restore that follows."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        room = isolation.sandbox("one", ws, 7)
        box = await room.__aenter__()
        box.give()
        proc = await asyncio.create_subprocess_exec(
            *isolation._as_user(box.uid), "env", f"--chdir={ws}", "sh", "-c",
            f"ln -sf {base}/.env main.py; echo up; exec sleep 60", stdout=asyncio.subprocess.PIPE)
        assert await proc.stdout.readline() == b"up\n"
        isolation._running.clear(), isolation._uids_in_use.clear(), isolation._caches_in_use.clear()

        await asyncio.to_thread(isolation.recover)
        assert await proc.wait() == -9
        assert ws.stat().st_uid == os.geteuid() and not (ws / "main.py").is_symlink()
        assert (base / "ws/.caches/7").stat().st_uid == os.geteuid()
        assert not (base / "ws/.builds/one").exists()

    async def test_tc_iso_009_a_server_whose_files_stay_open_is_not_called_isolated(self, server, mocker):
        """TC-ISO-009: what a build account can open is a problem, not a detail: with the
        permissions left as they are, .env is readable and isolation is not available."""
        base, _ = server
        assert isolation.check().available  # tightened: 0644 became 0640
        assert stat.S_IMODE((base / ".env").stat().st_mode) & 0o007 == 0
        (base / ".env").chmod(0o644)
        mocker.patch.object(isolation, "_tighten")
        status = isolation.check()
        assert not status.available and str(base / ".env") in status.problems[0]

    async def test_tc_iso_010_tools_a_build_account_cannot_run_are_a_problem(self, server, mocker):
        """TC-ISO-010: a uv or node in a private home would fail every isolated build."""
        base, _ = server
        private = base / "home"
        private.mkdir(mode=0o700)
        shutil.copy("/bin/true", private / "uv")
        mocker.patch.object(isolation, "_tools", return_value=["/bin/sh", str(private / "uv")])
        status = isolation.check()
        assert not status.available and status.problems == [f"A build account cannot run {private / 'uv'}"]

    async def test_tc_iso_014_a_server_that_may_not_hand_files_over_cannot_isolate(self, server, mocker):
        """TC-ISO-014: a container without the CHOWN capability can switch users, and would
        still fail every build."""
        real = isolation._run
        mocker.patch.object(isolation, "_run", side_effect=lambda command: real(
            ["sh", "-c", "echo not permitted >&2; exit 1"] if "chown" in command else command))
        status = isolation.check()
        assert not status.available and "not permitted" in status.problems[0]

    async def test_tc_iso_011_cancel_reaches_every_process(self, server, log):
        """TC-ISO-011: signalling the step stops the build's processes, also outside its group."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None) as box:
            async with isolation.step("one", ["sh", "-c", "setsid sleep 60 & echo up; wait"], cwd=ws,
                                      env={"PATH": os.environ["PATH"]}) as step:
                proc = await asyncio.create_subprocess_exec(
                    *step.command, cwd=step.cwd, env=step.env, start_new_session=True, stdout=asyncio.subprocess.PIPE)
                assert await proc.stdout.readline() == b"up\n"
                step.signal(proc.pid, 15)
                await asyncio.wait_for(proc.wait(), 5)
                assert await asyncio.to_thread(_gone, box.uid)

    async def test_tc_iso_012_the_terminal_is_the_builds(self, server, log, mocker):
        """TC-ISO-012: a script may open /dev/stdout, which on a terminal takes owning it."""
        from app.services import process_runner

        base, _ = server
        await isolation.plan(SourceType.GIT)
        mocker.patch.object(process_runner, "is_cancelled", mocker.AsyncMock(return_value=False))
        mocker.patch.object(process_runner.task_manager, "set_process", mocker.AsyncMock())
        ws = _workspace(base, "one")
        async with isolation.sandbox("one", ws, None) as box:
            result = await process_runner.run_step(
                "one", ["sh", "-c", "echo to-stdout > /dev/stdout; id -u"], cwd=ws,
                env={"PATH": os.environ["PATH"]}, project_code=True)
            assert result.ok and "to-stdout" in log and str(box.uid) in log
            await process_runner.run_step("one", ["id", "-u"], cwd=ws)  # the service's own tool
            assert log[-1] == str(os.geteuid())

    async def test_tc_iso_013_ports_are_found_by_account(self, server, log):
        """TC-ISO-013: the smoke test still sees which port an isolated program listens on."""
        base, _ = server
        await isolation.plan(SourceType.GIT)
        with socket.create_server(("127.0.0.1", 0)) as mine:
            taken = mine.getsockname()[1]
            code = "import socket,time; s=socket.create_server(('127.0.0.1',0)); print(s.getsockname()[1],flush=True); time.sleep(60)"
            proc = await asyncio.create_subprocess_exec(
                *isolation._as_user(FIRST_UID), "python3", "-c", code, stdout=asyncio.subprocess.PIPE, cwd="/")
            port = int(await proc.stdout.readline())
            found = user_listeners(FIRST_UID)
            assert found == {Listener(port, "127.0.0.1")} and taken != port
            isolation._kill_all(FIRST_UID)
            await proc.wait()


def _gone(uid: int, within: float = 5.0) -> bool:
    end = time.monotonic() + within
    while isolation._processes_of(uid):
        if time.monotonic() > end:
            return False
        time.sleep(0.02)
    return True


@pytest.mark.unit
@pytest.mark.asyncio
class TestPlan:
    """What a build gets, from the mode, the server and the source."""

    @pytest.mark.parametrize("mode, available, source, isolated", [
        ("auto", True, SourceType.GIT, True),
        ("auto", False, SourceType.GIT, False),
        ("auto", True, SourceType.LOCAL, False),
        ("required", True, SourceType.GIT, True),
        ("off", False, SourceType.GIT, False),
    ])
    async def test_tc_iso_020_what_builds_get(self, mocker, mode, available, source, isolated):
        """TC-ISO-020: isolated where possible, else built as before with the reason."""
        mocker.patch.object(isolation, "check", return_value=isolation.Status(mode, available, ["/srv/x is open"]))
        plan = await isolation.plan(source)
        assert plan.isolated is isolated
        assert bool(plan.reason) is not isolated
        assert "/srv/x" not in (plan.reason or "")  # anyone who may see the build reads it

    @pytest.mark.parametrize("available, source", [(False, SourceType.GIT), (True, SourceType.LOCAL)])
    async def test_tc_iso_021_required_refuses(self, mocker, available, source):
        """TC-ISO-021: with isolation required, a build that cannot have it does not start."""
        mocker.patch.object(isolation, "check", return_value=isolation.Status("required", available, ["no"]))
        with pytest.raises(isolation.IsolationError):
            await isolation.plan(source)


@pytest.mark.unit
class TestCheckWithoutRights:
    def test_tc_iso_022_an_unprivileged_service_says_so(self, server, mocker):
        """TC-ISO-022: a service that may not switch users reports that, and changes no file."""
        base, _ = server
        mocker.patch.object(isolation, "_as_root", return_value=["false"])
        before = (base / ".env").stat().st_mode
        status = isolation.check()
        assert not status.available and "may not switch users" in status.problems[0]
        assert (base / ".env").stat().st_mode == before

    def test_tc_iso_023_off_touches_nothing(self, server, mocker):
        """TC-ISO-023: BUILD_ISOLATION=off runs no probe."""
        _, settings = server
        settings.build_isolation = "off"
        run = mocker.patch.object(isolation, "_run")
        assert isolation.check().problems == [isolation.OFF_REASON]
        run.assert_not_called()

    @pytest.mark.parametrize("start", [0, os.geteuid() or 0])
    def test_tc_iso_024_never_root_or_the_service(self, server, start, mocker):
        """TC-ISO-024: a uid range that covers root or the service itself is refused: every
        process of a build's uid is killed when the build ends."""
        _, settings = server
        settings.build_uid_start = start
        run = mocker.patch.object(isolation, "_run")
        assert not isolation.check().available
        run.assert_not_called()

    @pytest.mark.asyncio
    async def test_tc_iso_025_a_build_as_the_service_cannot_use_the_launcher(self, mocker, tmp_path):
        """TC-ISO-025: in the image, a build that is not isolated is started so that the
        launcher's file capabilities give it nothing."""
        launcher = tmp_path / "setpriv"
        launcher.touch()
        mocker.patch.object(isolation, "IMAGE_LAUNCHER", launcher)
        mocker.patch.object(isolation.os, "geteuid", return_value=1000)
        async with isolation.step("none", ["npm", "ci"], cwd=tmp_path, env=None) as step:
            assert "--no-new-privs" in step.command and step.command[-2:] == ["npm", "ci"]


@pytest.mark.unit
@pytest.mark.asyncio
class TestInTheDispatcher:
    """What start_build_task does with the plan."""

    @pytest.fixture
    def build(self, mocker, tmp_path):
        import contextlib
        from types import SimpleNamespace

        from app.schemas.task import BuildConfig, TaskStatus
        from app.services import build_dispatcher

        state = SimpleNamespace(updates={}, result={}, logs=[], sandboxes=[], isolated_dispatch=None, open=None)
        tm = build_dispatcher.task_manager

        async def update_task(_tid, key, value, _db=None):
            state.updates[key] = value

        async def merge_result(_tid, patch, _db=None):
            state.result.update(patch)

        async def append_log(_tid, line):
            state.logs.append(line)

        @contextlib.asynccontextmanager
        async def session():
            yield None

        @contextlib.asynccontextmanager
        async def sandbox(task_id, workspace, project_id):
            state.sandboxes.append((task_id, workspace, project_id))
            state.open = True
            try:
                yield SimpleNamespace(uid=1)
            finally:
                state.open = False

        async def dispatch(_tid, _config, _db):
            state.isolated_dispatch = state.open

        async def cleanup(_tid, _config):
            state.open_at_cleanup = state.open

        mocker.patch.object(build_dispatcher, "_build_semaphore", asyncio.Semaphore(1))
        for name, fake in (("update_task", update_task), ("merge_result", merge_result), ("append_log", append_log)):
            mocker.patch.object(tm, name, side_effect=fake)
        for name in ("set_commit", "set_stage", "set_effective"):
            mocker.patch.object(tm, name, mocker.AsyncMock())
        mocker.patch.object(tm, "get_logs", mocker.AsyncMock(return_value=[]))
        mocker.patch.object(tm, "get_task", mocker.AsyncMock(
            side_effect=lambda _tid: SimpleNamespace(status=TaskStatus.RUNNING, project_id=42)))
        mocker.patch("app.database.async_session", session)
        mocker.patch.object(build_dispatcher, "dispatch_build", side_effect=dispatch)
        mocker.patch.object(build_dispatcher, "_post_build_cleanup", side_effect=cleanup)
        for target in ("_record_duration", "_prepare_venv"):
            mocker.patch.object(build_dispatcher, target, mocker.AsyncMock())
        mocker.patch.object(build_dispatcher.notifications, "notify_build_soon")
        mocker.patch.object(build_dispatcher.releases, "publish_tag_build", mocker.AsyncMock())
        mocker.patch.object(build_dispatcher.image_push, "push_tag_build", mocker.AsyncMock())
        mocker.patch.object(isolation, "sandbox", sandbox)
        mocker.patch("app.services.git_credentials.resolve_for_url", mocker.AsyncMock(return_value=(None, "generic")))
        mocker.patch.object(isolation.config, "get_settings", return_value=Settings(
            _env_file=None, git_workspace_dir=str(tmp_path)))

        async def clone(**kw):
            kw["target_dir"].mkdir(parents=True)

        mocker.patch("app.services.git_service.clone_at_commit", side_effect=clone)
        config = BuildConfig(source_type="git", git_url="https://git.example.com/a.git", git_ref="main")
        state.run = lambda cfg=config: build_dispatcher.start_build_task("t1", cfg, "a" * 40)
        return state

    async def test_tc_iso_030_a_git_build_runs_in_its_sandbox(self, build, mocker, tmp_path):
        """TC-ISO-030: from the clone to the end of the build, with the project's caches; the
        clean-up comes after, and the build says it was isolated."""
        mocker.patch.object(isolation, "check", return_value=isolation.Status("auto", True))
        await build.run()
        assert build.sandboxes == [("t1", tmp_path / "t1", 42)]
        assert build.isolated_dispatch is True and build.open_at_cleanup is False
        assert build.result["isolation"] == {"isolated": True, "reason": None}

    async def test_tc_iso_031_without_isolation_it_builds_and_says_so(self, build, mocker):
        """TC-ISO-031: a server that cannot isolate builds as before, with a warning on the build."""
        mocker.patch.object(isolation, "check", return_value=isolation.Status("auto", False, ["no setpriv"]))
        await build.run()
        assert build.sandboxes == [] and build.isolated_dispatch is None and "status" not in build.updates
        assert build.result["isolation"] == {"isolated": False, "reason": isolation.SERVER_REASON}
        assert any("Not isolated" in line for line in build.logs)

    @pytest.mark.parametrize("source", ["git", "local"])
    async def test_tc_iso_032_required_fails_the_build_before_anything_runs(self, build, mocker, tmp_path, source):
        """TC-ISO-032: with BUILD_ISOLATION=required nothing is cloned or built."""
        from app.schemas.task import BuildConfig, TaskStatus
        from app.services import build_dispatcher, git_service

        mocker.patch.object(isolation, "check", return_value=isolation.Status("required", source == "local", ["no"]))
        config = BuildConfig(source_type=source, project_path=str(tmp_path), git_url="https://git.example.com/a.git",
                             git_ref="main")
        await build.run(config)
        assert build.updates["status"] == TaskStatus.FAILED
        assert "BUILD_ISOLATION=required" in build.result["error_lines"][0] and build.result["diagnosis"]
        git_service.clone_at_commit.assert_not_called()
        build_dispatcher.dispatch_build.assert_not_called()

    async def test_tc_iso_034_a_sandbox_that_cannot_be_made_is_not_a_failed_clone(self, build, mocker):
        """TC-ISO-034: the build fails for what it is, and does not run as the service instead."""
        from app.services import build_dispatcher

        mocker.patch.object(isolation, "sandbox", side_effect=isolation.IsolationError("Could not change the owner"))
        mocker.patch.object(isolation, "check", return_value=isolation.Status("auto", True))
        await build.run()
        assert build.updates["status_msg"] == "Could not change the owner"
        build_dispatcher.dispatch_build.assert_not_called()

    async def test_tc_iso_033_files_that_do_not_come_back_fail_the_build(self, build, mocker):
        """TC-ISO-033: when the folder cannot be taken back, the build is not reported as good."""
        import contextlib

        from app.schemas.task import TaskStatus

        @contextlib.asynccontextmanager
        async def sandbox(*_a):
            yield mocker.Mock(uid=1)
            raise isolation.IsolationError("Processes of the build could not be stopped")

        mocker.patch.object(isolation, "sandbox", sandbox)
        mocker.patch.object(isolation, "check", return_value=isolation.Status("auto", True))
        await build.run()
        assert build.updates["status"] == TaskStatus.FAILED
