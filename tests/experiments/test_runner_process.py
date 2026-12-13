import errno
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
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

from jevdrill.integrations import runner_process
from jevdrill.integrations.runner_process import run_program

_STAND_IN = Path(__file__).resolve().parents[1] / "cli/experiment_runner_stand_in.py"
_PYTHON = Path(sys.executable).resolve()
_MARGIN = 1.0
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


def _measure(capsys, label, started, budget, margin=_MARGIN):
    elapsed = monotonic() - started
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


@pytest.mark.parametrize("group_exists", [False, True], ids=["gone", "present"])
def test_darwin_group_permission_error_after_reaping(monkeypatch, group_exists):
    process = SimpleNamespace(pid=42, returncode=None)
    denied = PermissionError(errno.EPERM, "operation not permitted")
    probe_error = (
        PermissionError(errno.EPERM, "process group remains")
        if group_exists
        else ProcessLookupError(errno.ESRCH, "no such process group")
    )
    calls = Mock()
    calls.killpg.side_effect = [
        denied,
        PermissionError(errno.EPERM, "operation not permitted"),
        probe_error,
    ]

    def reap(*, timeout):
        process.returncode = 0
        return 0

    calls.wait.side_effect = reap
    process.wait = calls.wait
    pause = Mock()
    monkeypatch.setattr(runner_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runner_process, "signal", SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(runner_process, "os", SimpleNamespace(killpg=calls.killpg))
    monkeypatch.setattr(runner_process, "sleep", pause)
    if group_exists:
        with pytest.raises(PermissionError) as raised:
            runner_process._finish(process, None)
        assert raised.value is denied
    else:
        runner_process._finish(process, None)
    timeout = calls.wait.call_args.kwargs["timeout"]
    assert 0 < timeout <= 0.5
    assert calls.mock_calls == [
        call.killpg(42, 9),
        call.killpg(42, 9),
        call.wait(timeout=timeout),
        call.killpg(42, 0),
    ]
    pause.assert_called_once_with(0.001)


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
    pause = Mock()
    monkeypatch.setattr(runner_process, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(runner_process, "signal", SimpleNamespace(SIGKILL=9))
    monkeypatch.setattr(runner_process, "os", SimpleNamespace(killpg=calls.killpg))
    monkeypatch.setattr(runner_process, "sleep", pause)
    step = 0.1 if outcome == "limit" else 0.05
    monkeypatch.setattr(runner_process, "monotonic", count(step=step).__next__)

    runner_process._finish(process, None)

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
    assert popen.call_args.kwargs["env"] == expected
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
