import ast
import errno
import gc
import io
import json
import os
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
from contextlib import contextmanager
from itertools import count
from pathlib import Path
from queue import Queue
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from jevdrill.integrations import runner_process
from jevdrill.integrations.runner_process import run_program

_STAND_IN = Path(__file__).resolve().parents[1] / "cli/experiment_runner_stand_in.py"
_PYTHON = Path(sys.executable).resolve()
_MARGIN = 1.0
_DARWIN = pytest.mark.skipif(sys.platform != "darwin", reason="a Darwin program group")
_NO_LEASES = pytest.mark.skipif(sys.platform != "linux", reason="no file leases")


@pytest.fixture(scope="session")
def python_program(tmp_path_factory):
    if sys.platform == "win32" or all(
        entry.stat().st_uid in (0, os.geteuid())
        and not entry.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH)
        for entry in (_PYTHON, _PYTHON.parent)
    ):
        return _PYTHON

    prefix = tmp_path_factory.mktemp("interpreter")
    folder = prefix / "bin"
    folder.mkdir(mode=0o700)
    executable = folder / _PYTHON.name
    shutil.copyfile(_PYTHON, executable)
    executable.chmod(0o700)
    (prefix / "pyvenv.cfg").write_text(f"home = {_PYTHON.parent}\n", encoding="utf-8")
    libraries = Path(sys.base_prefix) / "lib"
    if libraries.is_dir():
        (prefix / "lib").symlink_to(libraries, target_is_directory=True)
    return executable


def _instructions(folder, name="program", **actions):
    config = folder / f"{name}.json"
    marker = folder / f"{name}.started"
    config.write_text(json.dumps({"marker": str(marker), **actions}), encoding="utf-8")
    return config, marker


def _arguments(config):
    return ["-I", "-S", "-B", str(_STAND_IN), str(config)]


def _measure(capsys, label, started, budget, margin=_MARGIN, *, ended=None):
    elapsed = (monotonic() if ended is None else ended) - started
    with capsys.disabled():
        print(f"\n{label}: {elapsed:.3f}s (deadline {budget}s, reap 0.5s, margin {margin}s)")
    assert elapsed <= budget + 0.5 + margin
    return elapsed


def _until(predicate, timeout=2.0):
    end = monotonic() + timeout
    while not predicate():
        if monotonic() >= end:
            pytest.fail("condition did not become true in time")
        sleep(0.01)


def _unlocked(path):
    with path.open("r+b", buffering=0) as stream:
        try:
            if sys.platform == "win32":
                import msvcrt

                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as error:
            if error.errno in (errno.EACCES, errno.EAGAIN):
                return False
            raise
    return True


def test_grandchild_ends_at_cutoff(tmp_path, capsys, python_program):
    lock = tmp_path / "live"
    lock.write_bytes(b"0")
    release = tmp_path / "release"
    child, child_marker = _instructions(
        tmp_path, "child", lock_file=str(lock), exit_when=str(release), sleep=10
    )
    config, _ = _instructions(tmp_path, child=str(child))
    budget = 2.0
    started = monotonic()
    try:
        with pytest.raises(TimeoutError):
            run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 64)
        _measure(capsys, "grandchild cutoff", started, budget)
        assert child_marker.exists()
        _until(lambda: _unlocked(lock), timeout=0.5)
    finally:
        release.touch()
        _until(lambda: _unlocked(lock))


_CALLER = 7


class _StandInKiller:
    """A ready killer for cases without one: `answer` gives its output and status for a line."""

    def __init__(self, answer):
        self.lines = []
        self.output = []
        self.status = None
        self.stdin = Mock()
        self.stdin.write.side_effect = self._write
        self.stdout = Mock()
        self.stdout.read.side_effect = lambda _: self.output.pop(0)
        self.wait = Mock(side_effect=self._wait)
        self._answer = answer

    def _write(self, line):
        assert not self.stdin.close.called
        self.lines.append(bytes(line))
        output, self.status = self._answer(len(self.lines))
        self.output.extend(output)
        return len(line)

    def _wait(self, *, timeout):
        assert self.stdin.close.called
        assert 0 <= timeout <= 0.5
        if self.status is None:
            raise subprocess.TimeoutExpired("killer", timeout)
        return self.status


def _stand_in_darwin(monkeypatch, killpg, *, getppid=lambda: _CALLER):
    """Let the module's Darwin code run on any system, with stand-ins for what it calls."""
    pause = Mock()
    monkeypatch.setattr(runner_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runner_process, "signal", SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(runner_process, "os", SimpleNamespace(killpg=killpg, getppid=getppid))
    monkeypatch.setattr(runner_process, "sleep", pause)
    return pause


def _no_start(monkeypatch):
    """Fail the case when the code under test starts a process or a thread."""
    start = Mock(side_effect=AssertionError("unexpected start"))
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(runner_process, "Thread", start)
    return start


@pytest.mark.parametrize("group_exists", [False, True], ids=["gone", "present"])
def test_darwin_group_permission_error_after_reaping(monkeypatch, group_exists):
    process = SimpleNamespace(pid=42, returncode=None, wait=Mock())
    refused = runner_process._GROUP_REFUSED + runner_process._NEVER_DELIVERED
    killpg = Mock()

    def reap(*, timeout):
        assert 0 < timeout <= 0.5
        assert killer.lines == [b"42\n"]
        process.returncode = 0
        return 0

    def answer(line):
        if line == 1:
            return [None, b"."], None
        assert process.returncode == 0
        return [], refused if group_exists else runner_process._GONE_AT_LOOK

    process.wait.side_effect = reap
    killer = _StandInKiller(answer)
    _stand_in_darwin(monkeypatch, killpg)
    start = _no_start(monkeypatch)
    if group_exists:
        with pytest.raises(PermissionError) as raised:
            runner_process._finish(process, None, killer)
        assert raised.value.errno == errno.EPERM
    else:
        runner_process._finish(process, None, killer)
    process.wait.assert_called_once()
    assert killer.lines == [b"42\n", b"42\n"]
    killer.stdout.close.assert_called_once_with()
    killpg.assert_not_called()
    start.assert_not_called()


def test_darwin_leader_not_collected_gets_no_look(monkeypatch):
    wait = Mock(side_effect=subprocess.TimeoutExpired("leader", 0))
    process = SimpleNamespace(pid=42, returncode=None, wait=wait)
    killer = _StandInKiller(lambda _: ([b"."], runner_process._GROUP_REFUSED + 4))
    killpg = Mock()
    _stand_in_darwin(monkeypatch, killpg)
    start = _no_start(monkeypatch)

    with pytest.raises(PermissionError) as raised:
        runner_process._finish(process, None, killer)

    assert raised.value.errno == errno.EPERM
    wait.assert_called_once()
    assert killer.lines == [b"42\n"]
    killer.stdin.close.assert_called()
    killer.stdout.close.assert_called_once_with()
    killpg.assert_not_called()
    start.assert_not_called()


@pytest.mark.parametrize("outcome", ["refused", "refused-once", "gone", "limit"])
def test_darwin_group_kill_repeats_before_reaping(monkeypatch, capsys, outcome):
    process = SimpleNamespace(pid=42, returncode=None)
    calls = Mock()
    if outcome == "refused":
        calls.killpg.side_effect = [
            None,
            None,
            PermissionError(errno.EPERM, "group remains"),
            PermissionError(errno.EPERM, "group remains"),
        ]
    elif outcome == "refused-once":
        calls.killpg.side_effect = [
            PermissionError(errno.EPERM, "group remains"),
            None,
            PermissionError(errno.EPERM, "group remains"),
            PermissionError(errno.EPERM, "group remains"),
        ]
    elif outcome == "gone":
        calls.killpg.side_effect = [None, ProcessLookupError(errno.ESRCH, "group is gone")]

    def reap(*, timeout):
        process.returncode = 0
        return 0

    calls.wait.side_effect = reap
    process.wait = calls.wait
    pause = _stand_in_darwin(monkeypatch, calls.killpg)

    def answer(_):
        return [b""], runner_process._kill_group(42, _CALLER, runner_process._KILL_SECONDS)

    killer = _StandInKiller(answer)
    step = 0.1 if outcome == "limit" else 0.02
    monkeypatch.setattr(runner_process, "monotonic", count(step=step).__next__)

    runner_process._finish(process, None, killer)

    assert killer.lines == [b"42\n"]
    kills = calls.killpg.call_count
    calls.wait.assert_called_once()
    timeout = calls.wait.call_args.kwargs["timeout"]
    with capsys.disabled():
        print(f"\nDarwin group kill ({outcome}): {kills} kills, {timeout:.3f}s left to reap")
    if outcome == "limit":
        assert 2 <= kills <= 10
        assert timeout == 0
    else:
        assert kills == {"refused": 4, "refused-once": 4, "gone": 2}[outcome]
        assert 0 <= timeout <= 0.5
    assert calls.mock_calls == [call.killpg(42, 9)] * kills + [call.wait(timeout=timeout)]
    assert pause.call_args_list[: kills - 1] == [call(0.001)] * (kills - 1)


def test_darwin_group_gone_at_the_first_kill_gets_no_second(monkeypatch):
    killpg = Mock(side_effect=ProcessLookupError(errno.ESRCH, "group is gone"))
    pause = _stand_in_darwin(monkeypatch, killpg)

    assert runner_process._kill_group(42, _CALLER, 0.5) == runner_process._GROUP_GONE

    assert killpg.mock_calls == [call(42, 9)]
    pause.assert_not_called()


def test_darwin_time_used_up_during_the_sleep_sends_no_kill(monkeypatch):
    killpg = Mock()
    pause = _stand_in_darwin(monkeypatch, killpg)
    now = 0.0

    def oversleep(_):
        nonlocal now
        now = 0.6

    pause.side_effect = oversleep
    monkeypatch.setattr(runner_process, "monotonic", lambda: now)

    assert runner_process._kill_group(42, _CALLER, 0.5) == runner_process._TIME_USED

    assert killpg.mock_calls == [call(42, 9)]
    pause.assert_called_once_with(0.001)


@pytest.mark.parametrize("kills", [0, 1], ids=["first", "repeat"])
def test_darwin_kill_stops_when_the_caller_is_gone(monkeypatch, kills):
    killpg = Mock()
    parents = iter([_CALLER] * kills + [1])
    _stand_in_darwin(monkeypatch, killpg, getppid=lambda: next(parents))

    status = runner_process._kill_group(42, _CALLER, 0.5)

    assert status not in runner_process._ENDINGS
    assert killpg.mock_calls == [call(42, 9)] * kills


@pytest.mark.parametrize("failure", ["status", "write", "late"])
def test_darwin_unknown_ending_leaves_the_leader(monkeypatch, failure):
    process = SimpleNamespace(pid=42, returncode=None, stdin=Mock(), stdout=Mock(), wait=Mock())
    killer = _StandInKiller(lambda _: ([b""], 1))
    if failure == "write":
        killer.status = 1
        killer.stdin.write.side_effect = BrokenPipeError(errno.EPIPE, "no reader")
    elif failure == "late":
        killer.stdout.read.side_effect = lambda _: None
        killer.wait.side_effect = subprocess.TimeoutExpired("killer", 0)
    killpg = Mock()
    monkeypatch.setattr(runner_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(os, "killpg", killpg, raising=False)
    start = _no_start(monkeypatch)

    with pytest.raises(OSError, match="external program group was not ended in time"):
        runner_process._finish(process, None, killer)

    start.assert_not_called()
    killpg.assert_not_called()
    process.wait.assert_not_called()
    assert process.returncode is not None
    process.stdin.close.assert_not_called()
    process.stdout.close.assert_not_called()
    killer.stdin.write.assert_called_once_with(b"42\n")
    killer.stdin.close.assert_called()
    killer.stdout.close.assert_called_once_with()


@pytest.mark.parametrize("close_pipes", [False, True], ids=["after-exchange", "at-start"])
def test_darwin_late_killer_leaves_the_pipes_to_their_threads(monkeypatch, close_pipes):
    process = SimpleNamespace(pid=42, returncode=None, stdin=Mock(), stdout=Mock(), wait=Mock())
    killer = _StandInKiller(lambda _: ([], None))
    killer.stdout.read.side_effect = lambda _: None
    killpg = Mock()
    _stand_in_darwin(monkeypatch, killpg)
    start = _no_start(monkeypatch)
    options = {"close_pipes": True} if close_pipes else {}

    with pytest.raises(OSError, match="external program group was not ended in time"):
        runner_process._finish(process, None, killer, **options)

    assert process.stdin.close.call_count == close_pipes
    assert process.stdout.close.call_count == close_pipes
    process.wait.assert_not_called()
    assert process.returncode == runner_process._NOT_COLLECTED
    assert killer.lines == [b"42\n"]
    start.assert_not_called()
    killpg.assert_not_called()


def test_darwin_killer_command(monkeypatch):
    monkeypatch.setenv("UNRELATED_CALL_VARIABLE", "absent")
    popen = Mock()
    monkeypatch.setattr(subprocess, "Popen", popen)

    assert runner_process._start_killer() is popen.return_value

    popen.assert_called_once()
    (command,), options = popen.call_args
    assert command[:4] == [sys.executable, "-I", "-S", runner_process.__file__]
    assert command[4] == str(os.getpid())
    assert 0 < float(command[5]) < 0.5
    assert len(command) == 6
    names = runner_process._WINDOWS_ENV if sys.platform == "win32" else runner_process._POSIX_ENV
    assert options == {
        "cwd": "/",
        "env": {name: os.environ[name] for name in names if name in os.environ},
        "shell": False,
        "close_fds": True,
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "bufsize": 0,
        "start_new_session": True,
    }


def test_killer_file_loads_the_standard_library_only():
    # No process has the parent 0, so the file sends no kill on Darwin either.
    result = subprocess.run(
        [sys.executable, "-I", "-S", runner_process.__file__, "0", "0"],
        input=b"2147483647\n",
        capture_output=True,
        timeout=20,
        check=False,
    )
    assert result.stdout == b"."
    if sys.platform == "darwin":
        assert result.returncode == runner_process._CALLER_GONE
    else:
        assert result.returncode == 1
        assert b"only Darwin repeats the kill" in result.stderr


def _stand_in_start(monkeypatch, popen):
    """Let a start take the Darwin way on any system, with `popen` in place of every start."""
    monkeypatch.setattr(runner_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(
        runner_process,
        "signal",
        SimpleNamespace(
            SIGCHLD=20,
            SIGINT=2,
            SIG_IGN=object(),
            default_int_handler=object(),
            getsignal=lambda _: None,
        ),
    )
    monkeypatch.setattr(os, "set_blocking", Mock())
    monkeypatch.setattr(subprocess, "Popen", popen)


def test_darwin_killer_is_started_before_the_program(tmp_path, monkeypatch, python_program):
    steps = []
    killer = _StandInKiller(lambda _: ([], None))
    killer.output = [None, None, b"."]
    process = SimpleNamespace(pid=42)

    def read(_):
        steps.append(killer.output[0])
        return killer.output.pop(0)

    def start(command, **_):
        if command[:4] == [*runner_process._KILLER]:
            steps.append("killer")
            return killer
        steps.append("program")
        assert command == [str(python_program), "argument"]
        return process

    killer.stdout.read.side_effect = read
    _stand_in_start(monkeypatch, start)

    started = runner_process._start_program(
        str(python_program), ["argument"], tmp_path, monotonic() + 5
    )

    assert started == (process, None, killer)
    assert steps == ["killer", None, None, b".", "program"]
    assert os.set_blocking.mock_calls == [
        call(killer.stdin.fileno(), False),
        call(killer.stdout.fileno(), False),
    ]
    assert killer.lines == []


def test_darwin_killer_that_cannot_start_starts_no_program(tmp_path, monkeypatch, python_program):
    popen = Mock(side_effect=BlockingIOError(errno.EAGAIN, "no more processes"))
    _stand_in_start(monkeypatch, popen)

    with pytest.raises(OSError) as raised:
        run_program(python_program, [], tmp_path, b"", monotonic() + 5, 64)

    assert raised.value.errno == errno.EAGAIN
    popen.assert_called_once()
    assert popen.call_args.args[0][:4] == [*runner_process._KILLER]


@pytest.mark.parametrize("failure", ["killer", "program"])
def test_darwin_killer_without_a_program_gets_no_line(
    tmp_path, monkeypatch, python_program, failure
):
    """The killer's output ends before it is ready, or the program cannot be started."""
    killer = _StandInKiller(lambda _: ([], None))
    killer.output = [b"" if failure == "killer" else b"."]
    killer.status = 1 if failure == "killer" else runner_process._NO_GROUP_LINE
    popen = Mock(side_effect=[killer, FileNotFoundError(errno.ENOENT, "no program")])
    _stand_in_start(monkeypatch, popen)

    with pytest.raises(OSError, match="did not start" if failure == "killer" else "no program"):
        run_program(python_program, [], tmp_path, b"", monotonic() + 5, 64)

    assert popen.call_count == (1 if failure == "killer" else 2)
    assert killer.lines == []
    killer.stdin.close.assert_called_once_with()
    killer.wait.assert_called_once()
    killer.stdout.close.assert_called_once_with()


@pytest.mark.parametrize("line", [b"", b"42", b"0\n", b"-1\n", b"x\n"])
def test_darwin_killer_without_a_line_sends_no_kill(monkeypatch, line):
    killpg = Mock()
    _stand_in_darwin(monkeypatch, killpg)
    output = io.BytesIO()

    status = runner_process._serve_killer(io.BytesIO(line), output, _CALLER, 0.3)

    assert status == runner_process._NO_GROUP_LINE
    assert status not in runner_process._ENDINGS
    assert output.getvalue() == b"."
    killpg.assert_not_called()


@pytest.mark.parametrize("case", ["ended", "gone", "refused", "other"])
def test_darwin_killer_looks_only_after_the_second_line(monkeypatch, case):
    refusal = PermissionError(errno.EPERM, "operation not permitted")
    gone = ProcessLookupError(errno.ESRCH, "no such process group")
    killpg = Mock(side_effect=[refusal, refusal, gone if case == "gone" else refusal])
    _stand_in_darwin(monkeypatch, killpg)
    second = {"ended": b"", "other": b"43\n"}.get(case, b"42\n")
    output = io.BytesIO()

    status = runner_process._serve_killer(io.BytesIO(b"42\n" + second), output, _CALLER, 0.3)

    kills = runner_process._GROUP_REFUSED + runner_process._NEVER_DELIVERED
    assert status == (runner_process._GONE_AT_LOOK if case == "gone" else kills)
    look = [call(42, 0)] if case in ("gone", "refused") else []
    assert killpg.mock_calls == [call(42, 9), call(42, 9), *look]
    assert output.getvalue() == b".."


def test_no_own_reason_begins_runner_():
    package = Path(runner_process.__file__).resolve().parents[1]
    files = sorted(package.rglob("*.py"))
    assert package / "experiments.py" in files
    reasons = {
        node.value
        for file in files
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }
    assert "experiment_host_unavailable" in reasons
    assert [reason for reason in reasons if runner_process._REFUSAL.fullmatch(reason)] == []


def _group_gone(group):
    try:
        os.killpg(group, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


def _ended(pid):
    """Tell whether a child has ended, without collecting it."""
    options = os.WEXITED | os.WNOWAIT | os.WNOHANG
    return os.waitid(os.P_PID, pid, options) is not None


@_DARWIN
def test_darwin_calling_process_sends_no_group_kill(tmp_path, monkeypatch, capsys, python_program):
    sent = []
    times = []
    start_killer = runner_process._start_killer
    await_killer = runner_process._await_killer

    def start():
        times.append(monotonic())
        return start_killer()

    def ready(*arguments):
        await_killer(*arguments)
        times.append(monotonic())

    monkeypatch.setattr(runner_process, "_start_killer", start)
    monkeypatch.setattr(runner_process, "_await_killer", ready)
    lock = tmp_path / "live"
    lock.write_bytes(b"0")
    child, child_marker = _instructions(tmp_path, "child", lock_file=str(lock), sleep=10)
    config, marker = _instructions(tmp_path, child=str(child), sleep=10)
    budget = 2.0
    with monkeypatch.context() as patch:
        patch.setattr(os, "killpg", lambda *arguments: sent.append(arguments))
        with pytest.raises(TimeoutError):
            run_program(python_program, _arguments(config), tmp_path, b"", monotonic() + budget, 64)
    assert sent == []
    began, ended = times
    _measure(capsys, "Darwin killer ready", began, budget, ended=ended)
    assert child_marker.exists()
    _until(lambda: _unlocked(lock), timeout=0.5)
    _until(lambda: _group_gone(int(marker.read_text(encoding="ascii"))))


@_DARWIN
def test_darwin_group_is_ended_when_no_process_can_be_started(
    tmp_path, monkeypatch, python_program
):
    lock = tmp_path / "live"
    lock.write_bytes(b"0")
    child, child_marker = _instructions(tmp_path, "child", lock_file=str(lock), sleep=10)
    config, marker = _instructions(tmp_path, child=str(child), sleep=10)
    exchange = runner_process._exchange
    popen = Mock(side_effect=BlockingIOError(errno.EAGAIN, "no more processes"))

    def without_starts(*arguments):
        _until(child_marker.exists)
        with monkeypatch.context() as patch:
            patch.setattr(subprocess, "Popen", popen)
            return exchange(*arguments)

    monkeypatch.setattr(runner_process, "_exchange", without_starts)
    with pytest.raises(TimeoutError):
        run_program(python_program, _arguments(config), tmp_path, b"", monotonic() + 3.0, 64)
    popen.assert_not_called()
    _until(lambda: _unlocked(lock), timeout=0.5)
    _until(lambda: _group_gone(int(marker.read_text(encoding="ascii"))))


@_DARWIN
def test_darwin_look_ends_the_cleanup_of_a_program_that_ended(
    tmp_path, monkeypatch, capsys, python_program
):
    finish = runner_process._finish
    cleanups = []

    def timed(process, job, killer):
        began = monotonic()
        finish(process, job, killer)
        cleanups.append((began, monotonic(), killer))

    monkeypatch.setattr(runner_process, "_finish", timed)
    config, _ = _instructions(tmp_path, output="ok")
    assert run_program(
        python_program, _arguments(config), tmp_path, b"", monotonic() + 5.0, 64
    ) == (0, b"ok")
    ((began, ended, killer),) = cleanups
    _measure(capsys, "Darwin cleanup with look", began, 0, ended=ended)
    assert killer.returncode == runner_process._GONE_AT_LOOK


@_DARWIN
def test_darwin_late_helper_fails_the_call_in_time(tmp_path, monkeypatch, capsys, python_program):
    sleeper = "import os, time; os.write(1, b'.'); time.sleep(3)"
    monkeypatch.setattr(runner_process, "_KILLER", (sys.executable, "-I", "-S", "-c", sleeper))
    config, marker = _instructions(tmp_path, sleep=10)
    budget = 2.0
    started = monotonic()
    with pytest.raises(OSError, match="not ended in time"):
        run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 64)
    leader = int(marker.read_text(encoding="ascii"))
    try:
        _measure(capsys, "late Darwin killer", started, budget)
        assert not _ended(leader)
    finally:
        os.killpg(leader, signal.SIGKILL)
    _until(lambda: _ended(leader))
    # A later start makes the standard library collect the children it was left with.
    gc.collect()
    subprocess.run([sys.executable, "-I", "-S", "-c", ""], check=True, timeout=5)
    assert _ended(leader)
    os.waitpid(leader, 0)


_LATE_LOOK_SCRIPT = """
import os, sys, time
os.write(1, b".")
sys.stdin.readline()
os.write(1, b".")
time.sleep(3)
"""


@_DARWIN
def test_darwin_late_look_fails_the_call_in_time(tmp_path, monkeypatch, capsys, python_program):
    killer = (sys.executable, "-I", "-S", "-c", _LATE_LOOK_SCRIPT)
    monkeypatch.setattr(runner_process, "_KILLER", killer)
    config, marker = _instructions(tmp_path, output="ok")
    budget = 2.0
    started = monotonic()
    with pytest.raises(OSError, match="not looked for in time"):
        run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 64)
    _measure(capsys, "late Darwin look", started, budget)
    with pytest.raises(ChildProcessError):
        os.waitpid(int(marker.read_text(encoding="ascii")), os.WNOHANG)


_LATE_KILLER_SCRIPT = """
import sys
from time import monotonic

from jevdrill.integrations import runner_process

sleeper = "import os, time; os.write(1, b'.'); time.sleep(3)"
runner_process._KILLER = (sys.executable, "-I", "-S", "-c", sleeper)
program, folder, budget, *arguments = sys.argv[1:]
try:
    runner_process.run_program(program, arguments, folder, b"", monotonic() + float(budget), 64)
except OSError as error:
    sys.exit(0 if "not ended in time" in str(error) else 2)
sys.exit(1)
"""


@_DARWIN
def test_darwin_process_ends_after_a_late_helper(tmp_path, capsys, python_program):
    config, marker = _instructions(tmp_path, sleep=10)
    budget = 2.0
    command = [sys.executable, "-I", "-B", "-c", _LATE_KILLER_SCRIPT]
    started = monotonic()
    try:
        subprocess.run(
            [*command, str(python_program), str(tmp_path), str(budget), *_arguments(config)],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=True,
            timeout=budget + 0.5 + _MARGIN,
        )
        _measure(capsys, "caller exit after a late Darwin killer", started, budget)
    finally:
        if marker.exists():
            os.killpg(int(marker.read_text(encoding="ascii")), signal.SIGKILL)


@pytest.fixture
def interrupt_handler():
    """Put Python's own handler in place for the test, and the earlier one back after it."""
    earlier = signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, earlier)


@pytest.mark.usefixtures("interrupt_handler")
@pytest.mark.parametrize("outcome", ["result", "error"])
def test_interrupt_after_handover_ends_the_group(tmp_path, monkeypatch, outcome, python_program):
    lock = tmp_path / "live"
    lock.write_bytes(b"0")
    config, marker = _instructions(
        tmp_path, lock_file=str(lock), output="ok", sleep=10 if outcome == "error" else 0
    )
    exchange = runner_process._exchange
    started = []
    results = []

    def interrupted(process, *arguments):
        started.append(process)
        signal.raise_signal(signal.SIGINT)
        results.append(exchange(process, *arguments))
        return results[0]

    monkeypatch.setattr(runner_process, "_exchange", interrupted)
    with pytest.raises(KeyboardInterrupt):
        run_program(python_program, _arguments(config), tmp_path, b"", monotonic() + 2.0, 64)

    assert started[0].returncode is not None
    if sys.platform != "win32":
        assert _group_gone(started[0].pid)
    assert signal.getsignal(signal.SIGINT) is signal.default_int_handler
    assert marker.exists()
    assert _unlocked(lock)
    assert results == ([(0, b"ok")] if outcome == "result" else [])


def _no_handler_change(monkeypatch):
    change = Mock(side_effect=AssertionError("unexpected handler change"))
    monkeypatch.setattr(signal, "signal", change)
    return change


@pytest.mark.usefixtures("interrupt_handler")
def test_another_thread_changes_no_handler(tmp_path, monkeypatch, python_program):
    config, _ = _instructions(tmp_path, output="ok")
    results = []
    with monkeypatch.context() as patch:
        change = _no_handler_change(patch)
        thread = Thread(
            target=lambda: results.append(
                run_program(
                    python_program, _arguments(config), tmp_path, b"", monotonic() + 5.0, 64
                )
            )
        )
        thread.start()
        thread.join()
    assert results == [(0, b"ok")]
    change.assert_not_called()


@pytest.mark.usefixtures("interrupt_handler")
@pytest.mark.parametrize("handler", [signal.SIG_IGN, lambda *_: None], ids=["ignored", "other"])
def test_ignored_or_other_interrupt_changes_no_handler(
    tmp_path, monkeypatch, handler, python_program
):
    signal.signal(signal.SIGINT, handler)
    config, _ = _instructions(tmp_path, output="ok")
    with monkeypatch.context() as patch:
        change = _no_handler_change(patch)
        assert run_program(
            python_program, _arguments(config), tmp_path, b"", monotonic() + 5.0, 64
        ) == (0, b"ok")
        change.assert_not_called()
    assert signal.getsignal(signal.SIGINT) is handler


def test_program_that_leaves_the_group_survives_the_call(tmp_path, python_program):
    lock = tmp_path / "live"
    lock.write_bytes(b"0")
    release = tmp_path / "release"
    finished = tmp_path / "finished"
    child, child_marker = _instructions(
        tmp_path,
        "child",
        lock_file=str(lock),
        exit_when=str(release),
        sleep=30,
        finished=str(finished),
    )
    config, _ = _instructions(tmp_path, leaving_child=str(child), output="ok")
    try:
        assert run_program(
            python_program, _arguments(config), tmp_path, b"", monotonic() + 5.0, 64
        ) == (0, b"ok")
        _until(child_marker.exists)
        assert not _unlocked(lock)
        assert not finished.exists()
        # The child ends by itself only after this, so the call did not end it.
        release.touch()
        _until(finished.exists)
    finally:
        release.touch()
        _until(lambda: _unlocked(lock))


def test_program_never_reads_input(tmp_path, capsys, python_program):
    config, marker = _instructions(tmp_path, output="ok", sleep=5)
    budget = 1.0
    started = monotonic()
    with pytest.raises(TimeoutError):
        run_program(
            python_program, _arguments(config), tmp_path, b"x" * (2**20), started + budget, 2
        )
    _measure(capsys, "unread input", started, budget)
    assert marker.exists()


def test_program_exits_without_reading_input(tmp_path, capsys, python_program):
    config, _ = _instructions(tmp_path, output="ok", status=0)
    budget = 5.0
    started = monotonic()
    assert run_program(
        python_program, _arguments(config), tmp_path, b"x" * (2**20), started + budget, 2
    ) == (0, b"ok")
    _measure(capsys, "exit without reading input", started, budget)


def test_program_reads_all_input(tmp_path, capsys, python_program):
    received = tmp_path / "count"
    config, _ = _instructions(tmp_path, read_count=str(received), output="ok")
    budget = 5.0
    started = monotonic()
    assert run_program(
        python_program, _arguments(config), tmp_path, b"x" * 200_000, started + budget, 2
    ) == (0, b"ok")
    _measure(capsys, "read all input", started, budget)
    assert received.read_text(encoding="ascii") == "200000"


def test_output_flood(tmp_path, capsys, python_program):
    config, marker = _instructions(tmp_path, flood=True)
    budget = 2.0
    started = monotonic()
    with pytest.raises(OSError, match="output limit"):
        run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 1024)
    _measure(capsys, "output flood", started, budget)
    assert marker.exists()


def test_exit_after_closing_output(tmp_path, capsys, python_program):
    config, _ = _instructions(tmp_path, output="ok", close_output=True, sleep=0.15, status=2)
    budget = 2.0
    started = monotonic()
    assert run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 2) == (
        2,
        b"ok",
    )
    _measure(capsys, "exit after stdout closes", started, budget)


def test_exact_output_limit_and_one_more(tmp_path, capsys, python_program):
    config, _ = _instructions(tmp_path, output="1234")
    budget = 2.0
    started = monotonic()
    assert run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 4) == (
        0,
        b"1234",
    )
    _measure(capsys, "exact output limit", started, budget)
    started = monotonic()
    with pytest.raises(OSError, match="output limit"):
        run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 3)
    _measure(capsys, "one byte beyond limit", started, budget)


def test_fixed_environment(tmp_path, monkeypatch, capsys, python_program):
    if sys.platform == "win32":
        monkeypatch.setenv("TEMP", str(tmp_path))
        monkeypatch.delenv("TMP", raising=False)
        names = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
    else:
        monkeypatch.setenv("TMPDIR", str(tmp_path))
        names = ("TMPDIR",)
    monkeypatch.setenv("UNRELATED_CALL_VARIABLE", "absent")
    expected = {name: os.environ[name] for name in names if name in os.environ}
    popen = Mock(wraps=subprocess.Popen)
    monkeypatch.setattr(subprocess, "Popen", popen)
    config, _ = _instructions(tmp_path, environment=True)
    budget = 2.0
    started = monotonic()
    status, output = run_program(
        python_program, _arguments(config), tmp_path, b"", started + budget, 8192
    )
    _measure(capsys, "environment", started, budget)
    assert status == 0
    assert popen.call_count == (2 if sys.platform == "darwin" else 1)
    assert all(start.kwargs["env"] == expected for start in popen.call_args_list)
    observed = json.loads(output)
    assert {name: observed[name] for name in names if name in observed} == expected
    assert "UNRELATED_CALL_VARIABLE" not in observed


def test_expired_deadline_starts_nothing(tmp_path, monkeypatch, capsys, python_program):
    popen = Mock(side_effect=AssertionError("unexpected start"))
    monkeypatch.setattr(subprocess, "Popen", popen)
    config, marker = _instructions(tmp_path)
    started = monotonic()
    with pytest.raises(TimeoutError):
        run_program(python_program, _arguments(config), tmp_path, b"", started, 64)
    _measure(capsys, "already expired", started, 0)
    popen.assert_not_called()
    assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGCHLD")
def test_ignored_sigchld_starts_nothing(tmp_path, monkeypatch, capsys, python_program):
    monkeypatch.setattr(signal, "getsignal", lambda _: signal.SIG_IGN)
    popen = Mock(side_effect=AssertionError("unexpected program start"))
    thread = Mock(side_effect=AssertionError("unexpected thread start"))
    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(runner_process, "Thread", thread)
    config, marker = _instructions(tmp_path)
    budget = 5.0
    started = monotonic()
    with pytest.raises(OSError, match="SIGCHLD"):
        run_program(python_program, _arguments(config), tmp_path, b"", started + budget, 64)
    assert _measure(capsys, "ignored SIGCHLD", started, budget) < 1.0
    thread.assert_not_called()
    popen.assert_not_called()
    assert not marker.exists()


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired("start", 0),
        ValueError(),
        UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
        RecursionError(),
        MemoryError(),
        TypeError(),
    ],
    ids=["timeout-expired", "value", "unicode-decode", "recursion", "memory", "type"],
)
def test_start_errors_become_oserror(tmp_path, monkeypatch, error, capsys, python_program):
    monkeypatch.setattr(subprocess, "Popen", Mock(side_effect=error))
    budget = 2.0
    started = monotonic()
    with pytest.raises(OSError) as raised:
        run_program(python_program, [], tmp_path, b"", started + budget, 64)
    _measure(capsys, f"startup {type(error).__name__}", started, budget)
    assert raised.value.__cause__ is error


def _watch_start(monkeypatch, before_start=lambda: None):
    popen = subprocess.Popen
    started = Queue()

    def spawn(*args, **kwargs):
        if args[0][: len(runner_process._KILLER)] == [*runner_process._KILLER]:
            return popen(*args, **kwargs)  # The Darwin killer, not the program.
        before_start()
        process = popen(*args, **kwargs)
        write = Mock(wraps=process.stdin.write)
        process.stdin.write = write
        started.put((process, write))
        return process

    monkeypatch.setattr(subprocess, "Popen", spawn)
    return started


def _late_process(started):
    process, write = started.get(timeout=2)
    try:
        _until(lambda: process.returncode is not None)
        assert process.returncode != 0
        assert process.stdin.closed
        assert process.stdout.closed
        write.assert_not_called()
    finally:
        if process.returncode is None:
            process.kill()
            process.wait(timeout=2)


def test_start_returning_after_deadline_is_ended(tmp_path, monkeypatch, capsys, python_program):
    entered = Event()
    release = Event()

    def delay():
        entered.set()
        assert release.wait(4)

    launched = _watch_start(monkeypatch, delay)
    config, _ = _instructions(tmp_path, sleep=5)
    budget = 0.75
    started = monotonic()
    try:
        with pytest.raises(TimeoutError):
            run_program(
                python_program, _arguments(config), tmp_path, b"unsent", started + budget, 64
            )
        elapsed = _measure(capsys, "delayed Popen", started, budget)
        assert elapsed >= budget
        assert entered.is_set()
    finally:
        release.set()
        if entered.is_set():
            _late_process(launched)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no filesystem FIFO")
def test_fifo_program_is_refused(tmp_path, monkeypatch, capsys):
    program = tmp_path / "fifo"
    os.mkfifo(program)
    popen = Mock(side_effect=AssertionError("unexpected start"))
    monkeypatch.setattr(subprocess, "Popen", popen)
    budget = 2.0
    started = monotonic()
    with pytest.raises(OSError, match="untrusted program file"):
        run_program(program, [], tmp_path, b"", started + budget, 64)
    assert _measure(capsys, "FIFO refusal", started, budget) < _MARGIN
    popen.assert_not_called()


_LEASE_SCRIPT = r"""
import fcntl
import os
import signal
import sys

signal.signal(signal.SIGIO, lambda *_: os.write(1, b"break\n"))
with open(sys.argv[1], "rb") as program:
    fcntl.fcntl(program, fcntl.F_SETLEASE, fcntl.F_WRLCK)
    try:
        os.write(1, b"ready\n")
        sys.stdin.buffer.read(1)
    finally:
        fcntl.fcntl(program, fcntl.F_SETLEASE, fcntl.F_UNLCK)
"""


def _lease_message(holder, message):
    assert select.select([holder.stdout], [], [], 2)[0], f"lease did not send {message!r}"
    assert holder.stdout.readline() == message + b"\n"


@contextmanager
def _write_lease(path):
    holder = subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", "-c", _LEASE_SCRIPT, str(path)],
        cwd=path.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
    )
    try:
        _lease_message(holder, b"ready")
        yield holder
    finally:
        holder.stdin.close()
        try:
            assert holder.wait(timeout=2) == 0
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=2)
            raise
        finally:
            holder.stdout.close()


def _script(folder, interpreter, config):
    program = folder / "program"
    command = shlex.join([str(_PYTHON), *_arguments(config)])
    program.write_text(f"#!{interpreter}\nexec {command}\n", encoding="utf-8")
    program.chmod(0o700)
    return program


def _leased_interpreter(folder, config):
    shell = folder / "sh"
    shutil.copyfile("/bin/sh", shell)
    shell.chmod(0o700)
    return shell, _script(folder, "./sh", config)


@_NO_LEASES
def test_write_lease_on_program_is_refused(tmp_path, capsys):
    config, marker = _instructions(tmp_path)
    program = _script(tmp_path, "/bin/sh", config)
    with _write_lease(program) as holder:
        budget = 2.0
        started = monotonic()
        with pytest.raises(OSError) as raised:
            run_program(program, [], tmp_path, b"", started + budget, 64)
        assert _measure(capsys, "leased program refusal", started, budget) < _MARGIN
        assert raised.value.errno == errno.EAGAIN
        _lease_message(holder, b"break")
        assert not marker.exists()
    assert not marker.exists()


@_NO_LEASES
def test_delayed_interpreter_is_ended_after_release(tmp_path, monkeypatch, capsys):
    marker = tmp_path / "finished"
    config, _ = _instructions(tmp_path, sleep=1, finished=str(marker))
    shell, program = _leased_interpreter(tmp_path, config)
    with _write_lease(shell) as holder:
        launched = _watch_start(monkeypatch)
        budget = 0.75
        started = monotonic()
        with pytest.raises(TimeoutError):
            run_program(program, [], tmp_path, b"unsent", started + budget, 64)
        elapsed = _measure(capsys, "leased interpreter", started, budget)
        assert elapsed >= budget
        _lease_message(holder, b"break")
        assert launched.empty()
    _late_process(launched)
    assert not marker.exists()


_CALL_SCRIPT = """
import sys
from time import monotonic

from jevdrill.integrations.runner_process import run_program

try:
    run_program(sys.argv[1], [], sys.argv[2], b"unsent", monotonic() + float(sys.argv[3]), 64)
except TimeoutError:
    sys.exit(0)
sys.exit(1)
"""


@_NO_LEASES
def test_delayed_interpreter_after_caller_exits_reads_no_input(tmp_path, capsys):
    count = tmp_path / "count"
    config, marker = _instructions(tmp_path, read_count=str(count))
    shell, program = _leased_interpreter(tmp_path, config)
    budget = 0.75
    with _write_lease(shell) as holder:
        started = monotonic()
        subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                "-c",
                _CALL_SCRIPT,
                str(program),
                str(tmp_path),
                str(budget),
            ],
            cwd=tmp_path,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=budget + 0.5 + _MARGIN,
        )
        assert _measure(capsys, "caller exit with leased interpreter", started, budget) >= budget
        _lease_message(holder, b"break")
        assert not marker.exists()
    _until(count.exists)
    pid = int(marker.read_text(encoding="ascii"))
    try:
        descriptor = os.pidfd_open(pid)
    except ProcessLookupError:
        pass
    else:
        try:
            assert select.select([descriptor], [], [], 2)[0], "late program did not exit"
        finally:
            os.close(descriptor)
    assert count.read_text(encoding="ascii") == "0"
