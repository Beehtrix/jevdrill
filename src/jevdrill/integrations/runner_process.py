"""Run an external program with bounded input, output collection and cleanup."""

from __future__ import annotations

import errno
import math
import os
import signal
import stat
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from threading import Condition, Thread
from time import monotonic, sleep
from typing import IO, TYPE_CHECKING, Protocol

_WINDOWS_ENV = ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
_POSIX_ENV = ("TMPDIR",)
_REAP_SECONDS = 0.5

if TYPE_CHECKING:

    class _Job(Protocol):
        assigned: bool

        def end(self) -> None: ...


def run_program(
    program: str | os.PathLike[str],
    arguments: Sequence[str],
    cwd: str | os.PathLike[str],
    input_bytes: bytes,
    deadline: float,
    output_limit: int,
) -> tuple[int, bytes]:
    """Return the program's exit status and stdout before a monotonic deadline."""
    try:
        if sys.platform != "win32" and signal.getsignal(signal.SIGCHLD) is signal.SIG_IGN:
            raise OSError("external program status is unavailable when SIGCHLD is ignored")
        if not math.isfinite(deadline):
            raise ValueError("deadline must be finite")
        if not isinstance(output_limit, int) or output_limit < 0:
            raise ValueError("output limit must be a nonnegative integer")
        if not isinstance(input_bytes, bytes):
            raise TypeError("input must be bytes")
        process, job = _start_program(program, arguments, cwd, deadline)
        return _exchange(process, job, input_bytes, deadline, output_limit)
    except OSError, KeyboardInterrupt:
        raise
    except BaseException as error:
        raise OSError("external program call failed") from error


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
) -> tuple[subprocess.Popen[bytes], _Job | None]:
    _time_left(deadline)
    handover = Condition()
    state = "waiting"
    outcome: tuple[subprocess.Popen[bytes], _Job | None] | BaseException | None = None

    def check_start_time() -> None:
        with handover:
            if state == "given up":
                raise TimeoutError("external program deadline expired")
            _time_left(deadline)

    def launch() -> None:
        nonlocal state, outcome
        process = None
        job = None
        try:
            executable = os.fspath(program)
            if not os.path.isabs(executable):
                raise OSError("program path must be absolute")
            command = [executable, *arguments]
            names = _WINDOWS_ENV if sys.platform == "win32" else _POSIX_ENV
            env = {name: os.environ[name] for name in names if name in os.environ}
            with _checked_program(executable):
                if sys.platform == "win32":
                    job = _WindowsJob()
                check_start_time()
                process = subprocess.Popen(
                    command,
                    executable=executable,
                    cwd=cwd,
                    env=env,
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
                outcome = (process, job)
                state = "handed over"
                handover.notify()
        except BaseException as error:  # noqa: BLE001 - Report failures from the start thread.
            failure = error
            try:
                _finish(process, job, close_pipes=True)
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
            _finish(process, job)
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


def _finish(
    process: subprocess.Popen[bytes] | None, job: _Job | None, *, close_pipes: bool = False
) -> None:
    group_error: PermissionError | None = None
    reap_deadline = None
    try:
        if job is not None:
            try:
                job.end()
            finally:
                if process is not None and not job.assigned:
                    process.kill()
        elif sys.platform != "win32" and process is not None:
            group_gone = False
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                group_gone = True
            except PermissionError as error:
                if sys.platform != "darwin" or error.errno != errno.EPERM:
                    raise
                group_error = error
            if sys.platform == "darwin" and not group_gone:
                reap_deadline = monotonic() + _REAP_SECONDS
                refused = group_error is not None
                # Darwin can refuse a kill while a member is still being created,
                # so only two refusals in a row end the repeats.
                while monotonic() < reap_deadline:
                    sleep(0.001)
                    if monotonic() >= reap_deadline:
                        break
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        break
                    except PermissionError:
                        if refused:
                            break
                        refused = True
                    else:
                        refused = False
                        group_error = None
    finally:
        if process is not None:
            try:
                if close_pipes and process.stdin is not None and process.stdout is not None:
                    with process.stdin, process.stdout:
                        pass
            finally:
                reap_timeout = _REAP_SECONDS
                if reap_deadline is not None:
                    reap_timeout = max(0.0, reap_deadline - monotonic())
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=reap_timeout)

    if sys.platform == "darwin" and group_error is not None:
        assert process is not None
        # Darwin can return EPERM when only zombies remain in the group.
        # After reaping, use signal 0 in case the group ID has been reused.
        if process.returncode is not None:
            try:
                os.killpg(process.pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                pass
        raise group_error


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
