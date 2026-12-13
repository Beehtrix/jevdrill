"""Read a checked JSON object from the account's data folder."""

import json
import os
import queue
import stat
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from math import isfinite
from pathlib import Path
from time import monotonic
from typing import Any

_MAX_BYTES = 65_536


class AccountFileMissing(FileNotFoundError):
    """The folder or file is missing."""


class AccountFileRefused(OSError):
    """The folder or file could not be read safely."""


def _before_deadline[T](work: Callable[[], T], deadline: float) -> T:
    try:
        if not isfinite(deadline):
            raise ValueError("deadline must be finite")
        if monotonic() >= deadline:
            raise TimeoutError("account file deadline expired")

        result: queue.Queue[tuple[T] | BaseException] = queue.Queue()

        def run() -> None:
            try:
                result.put((work(),))
            except BaseException as error:  # noqa: BLE001 - relay to the caller.
                result.put(error)

        threading.Thread(target=run, daemon=True).start()
        try:
            outcome: tuple[T] | BaseException | None = result.get(
                timeout=max(0, deadline - monotonic())
            )
        except queue.Empty:
            outcome = TimeoutError("account file deadline expired")
        if monotonic() >= deadline:
            outcome = TimeoutError("account file deadline expired")
    except OSError, KeyboardInterrupt, SystemExit:
        raise
    except BaseException:  # noqa: BLE001 - discard details before reporting the error.
        outcome = None

    if isinstance(outcome, OSError):
        raise outcome
    if isinstance(outcome, tuple):
        return outcome[0]
    raise OSError("account file operation failed")


if sys.platform == "win32":
    import ctypes
    import msvcrt
    from ctypes import wintypes

    _LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
    _INVALID_HANDLE = ctypes.c_void_p(-1).value

    def _system_dll(name: str) -> ctypes.WinDLL:
        return ctypes.WinDLL(name, use_last_error=True, winmode=_LOAD_LIBRARY_SEARCH_SYSTEM32)

    def _close_handle(kernel: ctypes.WinDLL) -> Callable[[int | wintypes.HANDLE], int]:
        close = kernel.CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close.restype = wintypes.BOOL
        return close

    def _windows_profile() -> Path:
        token_query = 0x0008

        kernel = _system_dll("kernel32.dll")
        process = kernel.GetCurrentProcess
        process.argtypes = []
        process.restype = wintypes.HANDLE
        close = _close_handle(kernel)

        open_token = _system_dll("advapi32.dll").OpenProcessToken
        open_token.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        open_token.restype = wintypes.BOOL

        profile = _system_dll("userenv.dll").GetUserProfileDirectoryW
        profile.argtypes = [
            wintypes.HANDLE,
            wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD),
        ]
        profile.restype = wintypes.BOOL

        token = wintypes.HANDLE()
        if not open_token(process(), token_query, ctypes.byref(token)):
            raise OSError("account token unavailable")
        try:
            size = wintypes.DWORD()
            profile(token, None, ctypes.byref(size))
            if not size.value:
                raise OSError("account profile unavailable")
            buffer = ctypes.create_unicode_buffer(size.value)
            if not profile(token, buffer, ctypes.byref(size)):
                raise OSError("account profile unavailable")
            return Path(buffer.value)
        finally:
            close(token)

    @contextmanager
    def _windows_open(path: Path) -> Iterator[int]:
        generic_read = 0x80000000
        share_read_write = 0x00000003
        open_existing = 3
        backup_semantics = 0x02000000
        open_reparse_point = 0x00200000

        kernel = _system_dll("kernel32.dll")
        create = kernel.CreateFileW
        create.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPVOID,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.HANDLE,
        ]
        create.restype = wintypes.HANDLE

        # Keep the directory or file open without sharing delete access.
        handle = create(
            str(path),
            generic_read,
            share_read_write,
            None,
            open_existing,
            backup_semantics | open_reparse_point,
            None,
        )
        if handle == _INVALID_HANDLE:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except OSError:
            _close_handle(kernel)(handle)
            raise
        try:
            yield fd
        finally:
            os.close(fd)

    def _read_windows(folder: Path, name: str) -> bytes:
        reparse = stat.FILE_ATTRIBUTE_REPARSE_POINT
        with _windows_open(folder) as folder_fd:
            directory = os.fstat(folder_fd)
            if not stat.S_ISDIR(directory.st_mode) or directory.st_file_attributes & reparse:
                raise AccountFileRefused("account file refused")
            path = folder / name
            before = os.stat(path, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode) or before.st_file_attributes & reparse:
                raise AccountFileRefused("account file refused")
            with _windows_open(path) as fd:
                after = os.fstat(fd)
                if after.st_file_attributes & reparse or not _same_id(before, after):
                    raise AccountFileRefused("account file refused")
                return _read_regular(fd, after)


def _data_folder() -> Path:
    try:
        if sys.platform == "win32":
            home = _windows_profile()
            if home.is_absolute():
                return home / "AppData" / "Local" / "jevdrill"
        elif sys.platform in {"linux", "darwin"}:
            import pwd

            home = Path(pwd.getpwuid(os.getuid()).pw_dir)
            if home.is_absolute():
                if sys.platform == "darwin":
                    return home / "Library" / "Application Support" / "jevdrill"
                return home / ".local" / "share" / "jevdrill"
    except KeyError, OSError:
        pass
    raise OSError("account data folder unavailable")


def account_data_folder(*, deadline: float) -> Path:
    """Look up the account's data folder before a monotonic deadline."""
    return _before_deadline(_data_folder, deadline)


def _account_permissions(info: os.stat_result, uid: int) -> bool:
    return info.st_uid == uid and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)


def _read_regular(fd: int, info: os.stat_result) -> bytes:
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise AccountFileRefused("account file refused")

    chunks = bytearray()
    while len(chunks) <= _MAX_BYTES:
        chunk = os.read(fd, _MAX_BYTES + 1 - len(chunks))
        if not chunk:
            return bytes(chunks)
        chunks.extend(chunk)
    raise AccountFileRefused("account file refused")


if sys.platform != "win32":

    def _read_posix(folder: Path, name: str) -> bytes:
        uid = os.getuid()
        folder_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if not _account_permissions(os.fstat(folder_fd), uid):
                raise AccountFileRefused("account file refused")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder_fd)
            try:
                info = os.fstat(fd)
                if not _account_permissions(info, uid):
                    raise AccountFileRefused("account file refused")
                return _read_regular(fd, info)
            finally:
                os.close(fd)
        finally:
            os.close(folder_fd)


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _invalid_json_constant(value: str) -> Any:
    raise ValueError("invalid JSON constant")


def _read_json(name: str, folder: Path | None) -> dict[str, Any]:
    if name in {"", ".", ".."} or any(char in name for char in "/:\\\0"):
        raise AccountFileRefused("account file refused")
    if sys.platform == "win32" and os.path.isreserved(name):
        raise AccountFileRefused("account file refused")

    missing = False
    try:
        if folder is None:
            folder = _data_folder()
        if sys.platform == "win32":
            raw = _read_windows(folder, name)
        else:
            raw = _read_posix(folder, name)
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_json_object,
            parse_constant=_invalid_json_constant,
        )
        if isinstance(value, dict):
            return value
    except FileNotFoundError:
        missing = True
    except OSError, ValueError, RecursionError:
        pass
    if missing:
        raise AccountFileMissing("account file missing")
    raise AccountFileRefused("account file refused")


def read_account_json(name: str, *, deadline: float, folder: Path | None = None) -> dict[str, Any]:
    """Read a checked JSON object before a monotonic deadline."""
    return _before_deadline(lambda: _read_json(name, folder), deadline)


def _same_id(first: os.stat_result, second: os.stat_result) -> bool:
    return first.st_ino != 0 and (first.st_dev, first.st_ino) == (second.st_dev, second.st_ino)


def _same_file(first: Path, second: Path, check_permissions: bool) -> bool:
    try:
        first_info, second_info = os.stat(first), os.stat(second)
        if not _same_id(first_info, second_info):
            return False
        if sys.platform != "win32" and check_permissions:
            uid = os.getuid()
            return _account_permissions(first_info, uid) and all(
                _account_permissions(os.stat(path.resolve(strict=True).parent), uid)
                for path in (first, second)
            )
        return True
    except OSError, ValueError:
        return False


def same_file(
    first: Path, second: Path, *, deadline: float, check_permissions: bool = False
) -> bool:
    """Compare file IDs, optionally checking POSIX permissions on the file and its folders."""
    return _before_deadline(lambda: _same_file(first, second, check_permissions), deadline)
