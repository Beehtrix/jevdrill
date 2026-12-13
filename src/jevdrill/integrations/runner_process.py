"""Run an external program with bounded input, output collection and cleanup."""

from __future__ import annotations

import errno
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from threading import Condition, Thread, current_thread, main_thread
from time import monotonic, sleep
from types import FrameType
from typing import IO, TYPE_CHECKING, Any, Protocol

_WINDOWS_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
_POSIX_ENV = ("TMPDIR",)
_REAP_SECONDS = 0.5

# The Darwin killer is this file, run as a program, so this file loads nothing outside the
# standard library until a function needs it. It is started before the program, and the cleanup
# only writes to it. The killer repeats the kill for less than _REAP_SECONDS, which leaves time
# to collect the leader and to let the killer look for the group once more.
_KILLER = (sys.executable, "-I", "-S", os.path.abspath(__file__))
_KILL_SECONDS = 0.3
_KILLER_BYTE = b"."
_GROUP_LINE = re.compile(rb"[1-9][0-9]{0,9}\n")
# Exit statuses of the killer. Python's own statuses for a failed program are none of these.
_GROUP_GONE = 16
_GROUP_REFUSED = 17
_TIME_USED = 18
_CALLER_GONE = 19
_NEVER_DELIVERED = 4  # Added to one of the first three when every kill was refused.
_ENDINGS = (_GROUP_GONE, _GROUP_REFUSED, _TIME_USED)
_GONE_AT_LOOK = 24
_NO_GROUP_LINE = 25
_NOT_COLLECTED = 2**31

_ANSWER_BYTES = 1_000_000
_ANSWER_DEPTH = 64
# The answer of the command has room for the rest of its layout.
_RECORD_BYTES = 990_000
_REFUSAL = re.compile(r"runner_[a-z_]{1,57}")

if TYPE_CHECKING:

    class _Job(Protocol):
        assigned: bool

        def end(self) -> None: ...

    # The program, its Windows job and its Darwin killer.
    _Started = tuple[subprocess.Popen[bytes], _Job | None, subprocess.Popen[bytes] | None]


def run_program(
    program: str | os.PathLike[str],
    arguments: Sequence[str],
    cwd: str | os.PathLike[str],
    input_bytes: bytes,
    deadline: float,
    output_limit: int,
) -> tuple[int, bytes]:
    """Return the program's exit status and stdout before a monotonic deadline.

    On the main thread, with Python's own SIGINT handler, an interrupt during a call is raised
    after the cleanup.
    """
    with _deferred_interrupt():
        try:
            if sys.platform != "win32" and signal.getsignal(signal.SIGCHLD) is signal.SIG_IGN:
                raise OSError("external program status is unavailable when SIGCHLD is ignored")
            if not math.isfinite(deadline):
                raise ValueError("deadline must be finite")
            if not isinstance(output_limit, int) or output_limit < 0:
                raise ValueError("output limit must be a nonnegative integer")
            if not isinstance(input_bytes, bytes):
                raise TypeError("input must be bytes")
            process, job, killer = _start_program(program, arguments, cwd, deadline)
            return _exchange(process, job, killer, input_bytes, deadline, output_limit)
        except OSError, KeyboardInterrupt:
            raise
        except BaseException as error:
            raise OSError("external program call failed") from error


@contextmanager
def _deferred_interrupt() -> Iterator[None]:
    if (
        current_thread() is not main_thread()
        or signal.getsignal(signal.SIGINT) is not signal.default_int_handler
    ):
        yield
        return

    interrupted = False

    def note(_signal: int, _frame: FrameType | None) -> None:
        nonlocal interrupted
        interrupted = True

    signal.signal(signal.SIGINT, note)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        if interrupted:
            raise KeyboardInterrupt


def _environment() -> dict[str, str]:
    names = _WINDOWS_ENV if sys.platform == "win32" else _POSIX_ENV
    return {name: os.environ[name] for name in names if name in os.environ}


def _time_left(deadline: float) -> float:
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise TimeoutError("external program deadline expired")
    return remaining


def _start_program(
    program: str | os.PathLike[str],
    arguments: Sequence[str],
    cwd: str | os.PathLike[str],
    deadline: float,
) -> _Started:
    _time_left(deadline)
    handover = Condition()
    state = "waiting"
    outcome: _Started | BaseException | None = None

    def check_start_time() -> None:
        with handover:
            if state == "given up":
                raise TimeoutError("external program deadline expired")
            _time_left(deadline)

    def launch() -> None:
        nonlocal state, outcome
        process = None
        job = None
        killer = None
        try:
            executable = os.fspath(program)
            if not os.path.isabs(executable):
                raise OSError("program path must be absolute")
            command = [executable, *arguments]
            with _checked_program(executable):
                if sys.platform == "win32":
                    job = _WindowsJob()
                elif sys.platform == "darwin":
                    check_start_time()
                    killer = _start_killer()
                    _await_killer(killer, deadline)
                check_start_time()
                process = subprocess.Popen(
                    command,
                    executable=executable,
                    cwd=cwd,
                    env=_environment(),
                    shell=False,
                    close_fds=True,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    bufsize=0,
                    start_new_session=job is None,
                    creationflags=_CREATE_SUSPENDED if job is not None else 0,
                )
            if sys.platform == "win32":
                assert job is not None
                job.assign(process.pid)
                job.resume(process.pid, check_start_time)
            with handover:
                if state == "given up":
                    raise TimeoutError("external program deadline expired")
                _time_left(deadline)
                outcome = (process, job, killer)
                state = "handed over"
                handover.notify()
        except BaseException as error:  # noqa: BLE001 - Report failures from the start thread.
            failure = error
            try:
                _finish(process, job, killer, close_pipes=True)
            except Exception as cleanup_error:  # noqa: BLE001 - Report cleanup failures as well.
                failure = cleanup_error
            with handover:
                if state == "waiting":
                    outcome = failure
                    handover.notify()

    try:
        Thread(target=launch, daemon=True).start()
        with handover:
            while outcome is None:
                handover.wait(_time_left(deadline))
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
    except BaseException:
        with handover:
            state = "given up"
            abandoned = outcome if isinstance(outcome, tuple) else None
        if abandoned is not None:
            _finish(*abandoned, close_pipes=True)
        raise


def _exchange(
    process: subprocess.Popen[bytes],
    job: _Job | None,
    killer: subprocess.Popen[bytes] | None,
    input_bytes: bytes,
    deadline: float,
    limit: int,
) -> tuple[int, bytes]:
    writer_exceptions: list[Exception] = []
    output: list[bytes | BaseException] = []

    def write(stream: IO[bytes]) -> None:
        try:
            with stream:
                remaining = memoryview(input_bytes)
                while remaining:
                    written = stream.write(remaining)
                    remaining = remaining[written:]
        except BrokenPipeError:
            pass
        except OSError as error:
            if sys.platform != "win32" or error.errno != errno.EINVAL:
                writer_exceptions.append(error)
        except Exception as error:  # noqa: BLE001 - Report write failures to the caller.
            writer_exceptions.append(error)

    def read(stream: IO[bytes]) -> None:
        try:
            data = bytearray()
            with stream:
                while len(data) <= limit:
                    chunk = stream.read(min(65_536, limit + 1 - len(data)))
                    if not chunk:
                        break
                    data.extend(chunk)
            if len(data) > limit:
                raise OSError("external program exceeded its output limit")
            output.append(bytes(data))
        except BaseException as error:  # noqa: BLE001 - Report failures from the reader thread.
            output.append(error)

    writer = reader = None
    try:
        _time_left(deadline)
        writer = Thread(target=write, args=(process.stdin,), daemon=True)
        reader = Thread(target=read, args=(process.stdout,), daemon=True)
        writer.start()
        reader.start()
        reader.join(_time_left(deadline))
        if reader.is_alive():
            raise TimeoutError("external program deadline expired")
        data = output[0]
        if isinstance(data, BaseException):
            raise data
        status = _exit_status(process, deadline)
        if writer_exceptions:
            raise writer_exceptions[0]
        return status, data
    finally:
        try:
            _finish(process, job, killer)
        finally:
            if (writer is None or writer.ident is None) and process.stdin is not None:
                process.stdin.close()
            if (reader is None or reader.ident is None) and process.stdout is not None:
                process.stdout.close()


def _exit_status(process: subprocess.Popen[bytes], deadline: float) -> int:
    if sys.platform == "win32":
        try:
            return process.wait(timeout=_time_left(deadline))
        except subprocess.TimeoutExpired as error:
            raise TimeoutError("external program deadline expired") from error

    while True:
        _time_left(deadline)
        status = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT | os.WNOHANG)
        if status is not None:
            if status.si_code == os.CLD_EXITED:
                return status.si_status
            if status.si_code in (os.CLD_KILLED, os.CLD_DUMPED):
                return -status.si_status
        sleep(min(0.01, _time_left(deadline)))


def _kill_group(group: int, caller: int, seconds: float) -> int:
    """Repeat the kill of a Darwin process group and return how that ended."""
    if sys.platform != "darwin":
        raise OSError("only Darwin repeats the kill")

    group_gone = False
    refused = False
    never_delivered = 0
    if os.getppid() != caller:
        return _CALLER_GONE
    try:
        os.killpg(group, signal.SIGKILL)
    except ProcessLookupError:
        group_gone = True
    except PermissionError as error:
        if error.errno != errno.EPERM:
            raise
        refused = True
        never_delivered = _NEVER_DELIVERED
    if group_gone:
        return _GROUP_GONE

    ending = _TIME_USED
    kill_deadline = monotonic() + seconds
    # The repeats end when the group is gone, when two kills in a row are refused, or when
    # the time is used up. Darwin can refuse a kill while a member is still being created,
    # so one refusal does not end them.
    while monotonic() < kill_deadline:
        sleep(0.001)
        if monotonic() >= kill_deadline:
            break
        if os.getppid() != caller:
            return _CALLER_GONE
        try:
            os.killpg(group, signal.SIGKILL)
        except ProcessLookupError:
            ending = _GROUP_GONE
            break
        except PermissionError:
            if refused:
                ending = _GROUP_REFUSED
                break
            refused = True
        else:
            refused = False
            never_delivered = 0
    return ending + never_delivered


def _serve_killer(source: IO[bytes], output: IO[bytes], caller: int, seconds: float) -> int:
    """Be the Darwin killer: say ready, end the group that the caller names, return a status."""
    output.write(_KILLER_BYTE)
    line = source.readline(16)
    if not _GROUP_LINE.fullmatch(line):
        return _NO_GROUP_LINE
    group = int(line)
    status = _kill_group(group, caller, seconds)
    if status & _NEVER_DELIVERED:
        # Darwin can return EPERM when only zombies remain in the group. The caller collects the
        # leader and writes the line again. Then one look with signal 0 tells whether the group
        # is gone; it sends nothing, as the group ID may have been reused. The look can wait as
        # long as a kill can, so it is made here and not in the caller.
        output.write(_KILLER_BYTE)
        if sys.platform == "darwin" and source.readline(16) == line:
            try:
                os.killpg(group, 0)
            except ProcessLookupError:
                return _GONE_AT_LOOK
            except PermissionError:
                pass
    return status


def _start_killer() -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [*_KILLER, str(os.getpid()), str(_KILL_SECONDS)],
        cwd="/",
        env=_environment(),
        shell=False,
        close_fds=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        start_new_session=True,
    )


def _await_killer(killer: subprocess.Popen[bytes], deadline: float) -> None:
    """Let no read or write of the killer's pipes block, and wait until it says it is ready."""
    assert killer.stdin is not None and killer.stdout is not None
    os.set_blocking(killer.stdin.fileno(), False)
    os.set_blocking(killer.stdout.fileno(), False)
    if not _killer_byte(killer, deadline):
        raise OSError("external program's killer did not start")


def _killer_byte(killer: subprocess.Popen[bytes], deadline: float) -> bytes:
    """Return the killer's next byte, or nothing when its output has ended."""
    assert killer.stdout is not None
    while True:
        data: bytes | None = killer.stdout.read(1)
        if data is not None:
            return data
        sleep(min(0.001, _time_left(deadline)))


def _write_group(killer: subprocess.Popen[bytes], group: int) -> None:
    assert killer.stdin is not None
    line = b"%d\n" % group
    if killer.stdin.write(line) != len(line):
        raise OSError("external program's killer did not take the group")


def _killer_status(killer: subprocess.Popen[bytes], deadline: float) -> int:
    assert killer.stdin is not None
    killer.stdin.close()
    return killer.wait(timeout=max(0.0, deadline - monotonic()))


def _end_group(killer: subprocess.Popen[bytes], group: int, deadline: float) -> bool:
    """Let the killer end the group, and tell whether every kill was refused."""
    try:
        _write_group(killer, group)
        if _killer_byte(killer, deadline):
            return True
        status = _killer_status(killer, deadline)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise OSError("external program group was not ended in time") from error
    if status not in _ENDINGS:
        raise OSError("external program group was not ended in time")
    return False


def _finish_with_killer(
    process: subprocess.Popen[bytes] | None, killer: subprocess.Popen[bytes], close_pipes: bool
) -> None:
    """Clean up on Darwin without a new process or thread, and within _REAP_SECONDS."""
    deadline = monotonic() + _REAP_SECONDS
    collect = False
    try:
        if process is None:
            return
        try:
            # On Darwin the kill itself can wait without limit. While a member is at the last
            # step of starting a program, the system makes each look-up of that member wait
            # until the step is over, and the step first waits until everyone else who uses that
            # process has let go of it. No clock ends either wait, and a process cannot end while
            # one of its threads waits so. A look with signal 0 waits in the same way. So only
            # the killer calls killpg, and it runs already, as a new process may be refused by
            # now.
            every_kill_refused = _end_group(killer, process.pid, deadline)
            collect = True
        finally:
            if not collect:
                # A late killer may still send its kill, so the group's number must stay taken.
                # Popen neither waits for nor polls a process that has a status, also when it
                # is deleted, so nothing collects this one while the calling process lives.
                process.returncode = _NOT_COLLECTED
                # After an exchange its threads may still use the pipes, so they are left open
                # here: a close could wait, or free a descriptor that a thread is about to use.
            try:
                if close_pipes and process.stdin is not None and process.stdout is not None:
                    try:
                        process.stdin.close()
                    finally:
                        process.stdout.close()
            finally:
                if collect:
                    with suppress(subprocess.TimeoutExpired):
                        process.wait(timeout=max(0.0, deadline - monotonic()))
        if not every_kill_refused:
            return
        refusal = PermissionError(errno.EPERM, "external program group refused the kill")
        if process.returncode is None:
            raise refusal
        # The kills are over and the leader is collected, so the killer may look for the group.
        try:
            _write_group(killer, process.pid)
            status = _killer_status(killer, deadline)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise OSError("external program group was not looked for in time") from error
        if status == _GONE_AT_LOOK:
            return
        if status & _NEVER_DELIVERED and status & ~_NEVER_DELIVERED in _ENDINGS:
            raise refusal
        raise OSError("external program group was not looked for in time")
    finally:
        _release_killer(killer, deadline)


def _release_killer(killer: subprocess.Popen[bytes], deadline: float) -> None:
    """Close the killer's pipes, and collect it if it ends before the deadline."""
    assert killer.stdin is not None and killer.stdout is not None
    try:
        killer.stdin.close()
        with suppress(subprocess.TimeoutExpired):
            killer.wait(timeout=max(0.0, deadline - monotonic()))
    finally:
        killer.stdout.close()


def _finish(
    process: subprocess.Popen[bytes] | None,
    job: _Job | None,
    killer: subprocess.Popen[bytes] | None = None,
    *,
    close_pipes: bool = False,
) -> None:
    if sys.platform == "darwin":
        # No program is started before its killer is ready.
        assert process is None or killer is not None
        if killer is not None:
            _finish_with_killer(process, killer, close_pipes)
        return

    try:
        if job is not None:
            try:
                job.end()
            finally:
                if process is not None and not job.assigned:
                    process.kill()
        elif sys.platform != "win32" and process is not None:
            with suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
    finally:
        if process is not None:
            try:
                if close_pipes and process.stdin is not None and process.stdout is not None:
                    try:
                        process.stdin.close()
                    finally:
                        process.stdout.close()
            finally:
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=_REAP_SECONDS)


if sys.platform != "win32":

    def _trusted(entry: os.stat_result) -> bool:
        return entry.st_uid in (0, os.geteuid()) and not entry.st_mode & 0o022

    @contextmanager
    def _checked_program(program: str) -> Iterator[None]:
        folder, name = os.path.split(program)
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not _trusted(os.fstat(directory)):
                raise OSError("untrusted program directory")
            handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            try:
                entry = os.fstat(handle)
                if not stat.S_ISREG(entry.st_mode) or not _trusted(entry):
                    raise OSError("untrusted program file")
                yield
            finally:
                os.close(handle)
        finally:
            os.close(directory)


_CREATE_SUSPENDED = 0x0004

if sys.platform == "win32":
    import ctypes as c
    from ctypes import wintypes as w
    from typing import Any

    _FILE_READ_ATTRIBUTES = 0x0080
    _FILE_SHARE_READ = 0x0001
    _OPEN_EXISTING = 3
    _FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    _FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    _FILE_ATTRIBUTE_REPARSE_POINT = 0x0400
    _FILE_ATTRIBUTE_DIRECTORY = 0x0010
    _FILE_ATTRIBUTE_TAG_INFO = 9
    _INVALID_HANDLE = c.c_void_p(-1).value
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
    _JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x0800
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    _PROCESS_TERMINATE = 0x0001
    _PROCESS_SET_QUOTA = 0x0100
    _TH32CS_SNAPTHREAD = 0x0004
    _THREAD_SUSPEND_RESUME = 0x0002

    class _FileAttributeTagInfo(c.Structure):
        _fields_ = [("FileAttributes", w.DWORD), ("ReparseTag", w.DWORD)]

    class _BasicLimits(c.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", c.c_int64),
            ("PerJobUserTimeLimit", c.c_int64),
            ("LimitFlags", w.DWORD),
            ("MinimumWorkingSetSize", c.c_size_t),
            ("MaximumWorkingSetSize", c.c_size_t),
            ("ActiveProcessLimit", w.DWORD),
            ("Affinity", c.c_size_t),
            ("PriorityClass", w.DWORD),
            ("SchedulingClass", w.DWORD),
        ]

    class _IoCounters(c.Structure):
        _fields_ = [
            ("ReadOperationCount", c.c_uint64),
            ("WriteOperationCount", c.c_uint64),
            ("OtherOperationCount", c.c_uint64),
            ("ReadTransferCount", c.c_uint64),
            ("WriteTransferCount", c.c_uint64),
            ("OtherTransferCount", c.c_uint64),
        ]

    class _ExtendedLimits(c.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", _IoCounters),
            ("ProcessMemoryLimit", c.c_size_t),
            ("JobMemoryLimit", c.c_size_t),
            ("PeakProcessMemoryUsed", c.c_size_t),
            ("PeakJobMemoryUsed", c.c_size_t),
        ]

    class _ThreadEntry(c.Structure):
        _fields_ = [
            ("dwSize", w.DWORD),
            ("cntUsage", w.DWORD),
            ("th32ThreadID", w.DWORD),
            ("th32OwnerProcessID", w.DWORD),
            ("tpBasePri", w.LONG),
            ("tpDeltaPri", w.LONG),
            ("dwFlags", w.DWORD),
        ]

    _kernel = c.WinDLL("kernel32", use_last_error=True)

    def _api(name: str, result: Any, *arguments: Any) -> Any:
        function = getattr(_kernel, name)
        function.restype = result
        function.argtypes = arguments
        return function

    _create_file = _api(
        "CreateFileW", w.HANDLE, w.LPCWSTR, w.DWORD, w.DWORD, w.LPVOID, w.DWORD, w.DWORD, w.HANDLE
    )
    _file_info = _api("GetFileInformationByHandleEx", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    _final_path = _api("GetFinalPathNameByHandleW", w.DWORD, w.HANDLE, w.LPWSTR, w.DWORD, w.DWORD)
    _close = _api("CloseHandle", w.BOOL, w.HANDLE)
    _create_job = _api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
    _set_job_info = _api("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
    _end_job = _api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
    _open_process = _api("OpenProcess", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    _assign = _api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
    _snapshot = _api("CreateToolhelp32Snapshot", w.HANDLE, w.DWORD, w.DWORD)
    _first_thread = _api("Thread32First", w.BOOL, w.HANDLE, c.POINTER(_ThreadEntry))
    _next_thread = _api("Thread32Next", w.BOOL, w.HANDLE, c.POINTER(_ThreadEntry))
    _open_thread = _api("OpenThread", w.HANDLE, w.DWORD, w.BOOL, w.DWORD)
    _resume_thread = _api("ResumeThread", w.DWORD, w.HANDLE)

    def _check(result: int | None) -> None:
        if not result:
            raise c.WinError(c.get_last_error())

    @contextmanager
    def _checked_program(program: str) -> Iterator[None]:
        handle = _create_file(
            program,
            _FILE_READ_ATTRIBUTES,
            _FILE_SHARE_READ,
            None,
            _OPEN_EXISTING,
            _FILE_FLAG_OPEN_REPARSE_POINT | _FILE_FLAG_BACKUP_SEMANTICS,
            None,
        )
        if handle == _INVALID_HANDLE:
            raise c.WinError(c.get_last_error())
        try:
            attributes = _FileAttributeTagInfo()
            _check(
                _file_info(
                    handle, _FILE_ATTRIBUTE_TAG_INFO, c.byref(attributes), c.sizeof(attributes)
                )
            )
            if attributes.FileAttributes & (
                _FILE_ATTRIBUTE_REPARSE_POINT | _FILE_ATTRIBUTE_DIRECTORY
            ):
                raise OSError("program is a reparse point or directory")
            size = _final_path(handle, None, 0, 0)
            _check(size)
            path = c.create_unicode_buffer(size)
            written = _final_path(handle, path, size, 0)
            _check(written)
            if written >= size or not path.value.casefold().endswith(".exe"):
                raise OSError("final program path must end in .exe")
            yield
        finally:
            _check(_close(handle))

    class _WindowsJob:
        def __init__(self) -> None:
            self.handle = _create_job(None, None)
            _check(self.handle)
            self.assigned = False
            try:
                limits = _ExtendedLimits()
                limits.BasicLimitInformation.LimitFlags = (
                    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_BREAKAWAY_OK
                )
                _check(
                    _set_job_info(
                        self.handle,
                        _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                        c.byref(limits),
                        c.sizeof(limits),
                    )
                )
            except BaseException:
                self.end()
                raise

        def assign(self, pid: int) -> None:
            process_handle = _open_process(_PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid)
            _check(process_handle)
            try:
                _check(_assign(self.handle, process_handle))
                self.assigned = True
            finally:
                _check(_close(process_handle))

        def resume(self, pid: int, check_start_time: Callable[[], None]) -> None:
            check_start_time()
            snapshot = _snapshot(_TH32CS_SNAPTHREAD, 0)
            if snapshot == _INVALID_HANDLE:
                raise c.WinError(c.get_last_error())
            try:
                entry = _ThreadEntry()
                entry.dwSize = c.sizeof(entry)
                _check(_first_thread(snapshot, c.byref(entry)))
                while entry.th32OwnerProcessID != pid:
                    _check(_next_thread(snapshot, c.byref(entry)))
                thread = _open_thread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                _check(thread)
                try:
                    check_start_time()
                    if _resume_thread(thread) == 0xFFFFFFFF:
                        raise c.WinError(c.get_last_error())
                finally:
                    _check(_close(thread))
            finally:
                _check(_close(snapshot))

        def end(self) -> None:
            try:
                _check(_end_job(self.handle, 1))
            finally:
                _check(_close(self.handle))


def _answer_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _finite(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("nonfinite JSON number")
    return value


def _decode_answer(data: bytes) -> dict[str, Any]:
    """Decode one JSON object; the outermost object is depth 1."""
    answer = json.loads(
        data.decode("utf-8"),
        object_pairs_hook=_answer_object,
        parse_constant=_finite,
        parse_float=_finite,
    )
    if not isinstance(answer, dict):
        raise TypeError("JSON object required")
    level: list[Any] = [answer]
    depth = 0
    while level:
        depth += 1
        if depth > _ANSWER_DEPTH:
            raise ValueError("JSON nested too deep")
        level = [
            item
            for value in level
            for item in (value.values() if isinstance(value, dict) else value)
            if isinstance(item, dict | list)
        ]
    return answer


class ProcessRunner:
    """Ask a separate program for each step of a comparison run."""

    def __init__(
        self, program: str, arguments: Sequence[str], command_version: int, deadline: float
    ) -> None:
        self.program = program
        self.arguments = arguments
        self.command_version = command_version
        self.deadline = deadline
        self.asked = False  # True from just before the first start of the program is tried.

    def prepare(self, experiment: Mapping[str, Any], deadline_ms: int) -> Mapping[str, Any]:
        return self._ask("prepare", deadline_ms, experiment, None)

    def start(self, experiment: Mapping[str, Any], record: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._ask("start", record["deadline_ms"], experiment, record)

    def poll(self, record: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._ask("poll", record["deadline_ms"], None, record)

    def cancel(self, record: Mapping[str, Any]) -> Mapping[str, Any]:
        return self._ask("cancel", record["deadline_ms"], None, record)

    def _ask(
        self,
        step: str,
        run_deadline_ms: int,
        experiment: Mapping[str, Any] | None,
        record: Mapping[str, Any] | None,
    ) -> Mapping[str, Any]:
        """Return the answer, or raise ContractError for a refusal and OSError for no answer."""
        from ..contracts import ContractError, parse_contract

        answer_within_ms = math.floor((self.deadline - monotonic()) * 1000)
        if answer_within_ms < 1:
            raise TimeoutError("no time is left to ask the runner")
        call = parse_contract(
            "ExperimentRunnerCall",
            {
                "schema_version": "1",
                "command_version": self.command_version,
                "step": step,
                "answer_within_ms": answer_within_ms,
                "run_deadline_ms": run_deadline_ms,
                "experiment": experiment,
                "record": record,
            },
        ).payload()
        input_bytes = json.dumps(call, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.asked = True
        status, data = run_program(
            self.program,
            self.arguments,
            os.path.dirname(self.program),
            input_bytes,
            self.deadline,
            _ANSWER_BYTES,
        )
        reason: str | None = None
        try:
            answer = _decode_answer(data)
            if status == 2:
                reason = parse_contract("ExperimentRunnerRefusal", answer).payload()["reason"]
                if reason is None or not _REFUSAL.fullmatch(reason):
                    raise ValueError("unknown form of refusal")
            elif status != 0:
                raise ValueError("unknown exit status")
            elif record is not None:
                # ASCII with escapes, as the command writes its answer.
                written = json.dumps({**record, "receipt": answer}, separators=(",", ":"))
                if len(written) > _RECORD_BYTES:
                    raise ValueError("receipt too large")
        except KeyboardInterrupt:
            raise
        except BaseException as error:
            raise OSError("the runner gave no answer") from error
        if reason is not None:
            raise ContractError(reason)
        return answer


if __name__ == "__main__":
    with (
        open(0, "rb", buffering=0, closefd=False) as _source,
        open(1, "wb", buffering=0, closefd=False) as _output,
    ):
        sys.exit(_serve_killer(_source, _output, int(sys.argv[1]), float(sys.argv[2])))
