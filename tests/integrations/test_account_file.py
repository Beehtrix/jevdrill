import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

import pytest

from jevdrill.integrations import account_file

_NAME = "entry.json"
_POSIX = pytest.mark.skipif(
    sys.platform not in {"linux", "darwin"}, reason="requires Linux or macOS filesystem semantics"
)
_WINDOWS = pytest.mark.skipif(sys.platform != "win32", reason="requires Windows reparse points")


def _deadline() -> float:
    return monotonic() + 5


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    path = tmp_path / "data"
    path.mkdir(mode=0o700)
    return path


def _write(path: Path, data: bytes = b"{}") -> None:
    path.write_bytes(data)
    path.chmod(0o600)


def _read(folder: Path, name: str = _NAME) -> dict[str, object]:
    return account_file.read_account_json(name, folder=folder, deadline=_deadline())


def test_reads_object_at_size_limit(folder: Path) -> None:
    value = "x" * (65_536 - len(b'{"value":""}'))
    _write(folder / _NAME, b'{"value":"' + value.encode() + b'"}')
    assert _read(folder) == {"value": value}


def test_missing_folder_and_file_are_distinct_from_refusal(folder: Path) -> None:
    with pytest.raises(account_file.AccountFileMissing, match="^account file missing$"):
        _read(folder / "absent")
    with pytest.raises(account_file.AccountFileMissing, match="^account file missing$"):
        _read(folder)
    (folder / _NAME).mkdir()
    with pytest.raises(account_file.AccountFileRefused, match="^account file refused$"):
        _read(folder)


def test_refuses_a_file_in_place_of_the_folder(folder: Path) -> None:
    file = folder / _NAME
    _write(file)
    with pytest.raises(account_file.AccountFileRefused):
        _read(file)


@pytest.mark.parametrize(
    "data",
    [
        pytest.param(b'{"message":"private marker"', id="malformed"),
        pytest.param(b'{"a":1,"a":2}', id="duplicate"),
        pytest.param(b'{"data":{"a":1,"a":2}}', id="nested-duplicate"),
        pytest.param(b"[]", id="array"),
        pytest.param(b"{} {}", id="multiple-values"),
        pytest.param(b'{"a":NaN}', id="non-json-constant"),
        pytest.param(b'{"a":"\xff"}', id="invalid-utf8"),
        pytest.param(b"{}" + b" " * 65_535, id="oversized"),
    ],
)
def test_refuses_invalid_content_without_reported_path_or_data(folder: Path, data: bytes) -> None:
    _write(folder / _NAME, data)
    with pytest.raises(account_file.AccountFileRefused, match="^account file refused$"):
        _read(folder)


@pytest.mark.parametrize(
    "name", ["", ".", "..", "../entry.json", "data/entry.json", "D:entry.json", "a\0b"]
)
def test_refuses_a_name_that_is_not_one_component(folder: Path, name: str) -> None:
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder, name)


def test_refuses_a_read_error(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = folder / _NAME
    _write(path)

    def unreadable(fd: int, length: int) -> bytes:
        raise PermissionError(13, "permission denied", str(path))

    monkeypatch.setattr(os, "read", unreadable)
    with pytest.raises(account_file.AccountFileRefused, match="^account file refused$"):
        _read(folder)


@_POSIX
def test_refuses_fifo(folder: Path) -> None:
    os.mkfifo(folder / _NAME, mode=0o600)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)


@_POSIX
@pytest.mark.parametrize("mode", [0o620, 0o602], ids=["group", "others"])
def test_refuses_a_writable_file(folder: Path, mode: int) -> None:
    path = folder / _NAME
    _write(path)
    path.chmod(mode)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)


@_POSIX
def test_refuses_a_folder_created_with_umask_002(folder: Path) -> None:
    data = folder / "writable"
    previous = os.umask(0o002)
    try:
        data.mkdir()
    finally:
        os.umask(previous)
    assert stat.S_IMODE(data.stat().st_mode) == 0o775
    _write(data / _NAME)
    with pytest.raises(account_file.AccountFileRefused):
        _read(data)


@_POSIX
@pytest.mark.parametrize("kind", [stat.S_IFDIR, stat.S_IFREG], ids=["folder", "file"])
def test_refuses_a_handle_belonging_to_another_account(
    folder: Path, monkeypatch: pytest.MonkeyPatch, kind: int
) -> None:
    _write(folder / _NAME)
    original_fstat = os.fstat

    def other_account(fd: int) -> os.stat_result:
        info = original_fstat(fd)
        if stat.S_IFMT(info.st_mode) != kind:
            return info
        fields = list(info)
        fields[4] = os.getuid() + 1
        return os.stat_result(fields)

    monkeypatch.setattr(os, "fstat", other_account)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)


@_POSIX
def test_refuses_file_and_folder_symlinks(folder: Path) -> None:
    target = folder / "target.json"
    _write(target)
    file_link = folder / _NAME
    file_link.symlink_to(target)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)
    target.unlink()
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)

    valid_folder = folder.parent / "valid-data"
    valid_folder.mkdir(mode=0o700)
    _write(valid_folder / _NAME)
    assert _read(valid_folder) == {}

    folder_link = folder.parent / "linked-data"
    folder_link.symlink_to(valid_folder, target_is_directory=True)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder_link)


@_WINDOWS
def test_refuses_a_windows_reparse_point(folder: Path) -> None:
    from _winapi import CreateJunction

    _write(folder / _NAME)
    junction = folder.parent / "junction"
    CreateJunction(str(folder), str(junction))
    with pytest.raises(account_file.AccountFileRefused):
        _read(junction)


@pytest.mark.skipif(sys.platform != "win32", reason="requires the Windows file ID comparison")
def test_refuses_windows_file_replaced_between_stat_and_open(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = folder / _NAME
    replacement = folder / "replacement.json"
    _write(path)
    _write(replacement)
    original_stat = os.stat
    replaced = False

    def stat_then_replace(target: Path, *, follow_symlinks: bool = True) -> os.stat_result:
        nonlocal replaced
        info = original_stat(target, follow_symlinks=follow_symlinks)
        if target == path and not follow_symlinks:
            replacement.replace(path)
            replaced = True
        return info

    monkeypatch.setattr(os, "stat", stat_then_replace)
    with pytest.raises(account_file.AccountFileRefused):
        _read(folder)
    assert replaced
    assert not replacement.exists()


def test_compares_files_through_a_link_and_handles_missing_paths(folder: Path) -> None:
    first = folder / _NAME
    other = folder / "other.json"
    missing = folder / "missing.json"
    _write(first)
    _write(other)

    if sys.platform == "win32":
        from _winapi import CreateJunction

        junction = folder.parent / "linked-data"
        CreateJunction(str(folder), str(junction))
        alias = junction / _NAME
    else:
        alias = folder / "linked.json"
        alias.symlink_to(first)

    assert account_file.same_file(first, alias, deadline=_deadline())
    assert not account_file.same_file(first, other, deadline=_deadline())
    assert not account_file.same_file(first, missing, deadline=_deadline())
    assert not account_file.same_file(missing, first, deadline=_deadline())


@_POSIX
def test_same_file_can_check_file_and_folder_permissions(folder: Path) -> None:
    path = folder / _NAME
    _write(path)
    alias = folder.parent / "alias.json"
    alias.symlink_to(path)
    assert account_file.same_file(path, alias, deadline=_deadline(), check_permissions=True)
    path.chmod(0o620)
    assert not account_file.same_file(path, alias, deadline=_deadline(), check_permissions=True)
    path.chmod(0o600)
    folder.chmod(0o770)
    assert account_file.same_file(path, alias, deadline=_deadline())
    assert not account_file.same_file(path, alias, deadline=_deadline(), check_permissions=True)


def test_read_deadline_returns_while_daemon_is_waiting(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(folder / _NAME)
    release = threading.Event()
    threads: list[threading.Thread] = []

    def blocked_read(fd: int, length: int) -> bytes:
        threads.append(threading.current_thread())
        release.wait(timeout=5)
        return b""

    monkeypatch.setattr(os, "read", blocked_read)
    try:
        with pytest.raises(TimeoutError, match="^account file deadline expired$"):
            account_file.read_account_json(_NAME, folder=folder, deadline=monotonic() + 0.5)
        assert len(threads) == 1
        assert threads[0].daemon and threads[0].is_alive()
    finally:
        release.set()
        for thread in threads:
            thread.join(timeout=5)


def test_thread_start_and_infinite_deadline_report_only_oserror(
    folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(folder / _NAME)

    def cannot_start(thread: threading.Thread) -> None:
        raise RuntimeError("thread could not start")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", cannot_start)
        with pytest.raises(OSError, match="^account file operation failed$") as raised:
            _read(folder)
        assert type(raised.value) is OSError
        assert raised.value.__context__ is None

    try:
        result = account_file.read_account_json(_NAME, folder=folder, deadline=float("inf"))
    except OSError:
        pass
    else:
        assert result == {}


@pytest.mark.skipif(sys.platform == "win32", reason="requires the POSIX account database")
def test_folder_lookup_refuses_an_empty_home(monkeypatch: pytest.MonkeyPatch) -> None:
    import pwd

    monkeypatch.setattr(pwd, "getpwuid", lambda uid: SimpleNamespace(pw_dir=""))
    with pytest.raises(OSError, match="^account data folder unavailable$"):
        account_file.account_data_folder(deadline=_deadline())


def _check_folder_lookup(tmp_path: Path, suffix: tuple[str, ...]) -> None:
    baseline = account_file.account_data_folder(deadline=_deadline())
    assert baseline.is_absolute()
    assert baseline.parts[-len(suffix) :] == suffix

    env = dict.fromkeys(("HOME", "XDG_DATA_HOME", "LOCALAPPDATA", "USERPROFILE"), str(tmp_path))
    child = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            """
import json
from time import monotonic
from jevdrill.integrations.account_file import account_data_folder
print(json.dumps(str(account_data_folder(deadline=monotonic() + 5))))
""",
        ],
        cwd=tmp_path,
        env=os.environ | env,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert Path(json.loads(child.stdout)) == baseline
    assert not baseline.is_relative_to(tmp_path)


@pytest.mark.skipif(sys.platform != "linux", reason="requires Linux account lookup")
def test_linux_folder_lookup_ignores_environment(tmp_path: Path) -> None:
    _check_folder_lookup(tmp_path, (".local", "share", "jevdrill"))


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS account lookup")
def test_macos_folder_lookup_ignores_environment(tmp_path: Path) -> None:
    _check_folder_lookup(tmp_path, ("Library", "Application Support", "jevdrill"))


@pytest.mark.skipif(sys.platform != "win32", reason="requires Windows token-based account lookup")
def test_windows_folder_lookup_ignores_environment(tmp_path: Path) -> None:
    _check_folder_lookup(tmp_path, ("AppData", "Local", "jevdrill"))
