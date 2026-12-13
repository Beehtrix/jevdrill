"""The names of one store file.

Opened through a symbolic link, a store keeps its material beside the real file. A store file
with a second hard-link name is not opened.
"""

import os
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from jevdrill.storage import SQLiteStorage

SCOPE = {"project_id": "p", "workspace_id": "w", "producer": "host", "operation": "route"}


def _link_in_another_folder(tmp_path, target):
    folder = tmp_path / "links"
    folder.mkdir()
    link = folder / "route.db"
    try:
        link.symlink_to(target)
    except OSError as error:
        pytest.skip(f"no symbolic link to a file can be made here: {error}")
    return link


def second_name(folder, path):
    """Give the file a second hard-link name in another folder, or skip the test."""
    folder.mkdir()
    name = folder / "second.db"
    try:
        os.link(path, name)
    except (OSError, NotImplementedError) as error:
        pytest.skip(f"no hard link to a file can be made here: {error}")
    return name


def _material_beside(path):
    """Every file on disk under the folder artifacts that stands in the folder of path."""
    top = os.path.join(os.path.realpath(path.parent), "artifacts")
    if os.name == "nt":
        top = "\\\\?\\" + top  # The names below it can pass the usual length limit.
    if not os.path.lexists(top):
        return []

    def fail(error):
        raise error

    return [Path(parent, name) for parent, _, names in os.walk(top, onerror=fail) for name in names]


def _stage(store):
    return store.stage_artifact(
        SCOPE, "task", b"synthetic", kind="context", retention="active", encryption="none"
    )


def test_delete_through_symlink_removes_target_material(tmp_path, monkeypatch):
    real = tmp_path / "real" / "route.db"
    real.parent.mkdir()
    link = _link_in_another_folder(tmp_path, real)
    identity = _stage(SQLiteStorage(real))
    assert [file.read_bytes() for file in _material_beside(real)] == [b"synthetic"]

    opened = []
    connect = sqlite3.connect

    def watch(database, *args, **options):
        opened.append(os.fspath(database))
        return connect(database, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", watch)
        store = SQLiteStorage(link)
        assert store.delete_task(SCOPE, "task") == {"status": "deleted", "task_id": "task"}
        assert store.is_deleted(SCOPE, "task")

    with closing(sqlite3.connect(real)) as connection:
        for table in ("artifacts", "artifact_lifecycle"):
            assert connection.execute(
                f"SELECT count(*) FROM {table} WHERE artifact_id=?", (identity,)
            ).fetchone() == (0,)
    assert _material_beside(real) == []
    assert _material_beside(link) == []
    assert set(opened) == {os.path.realpath(real)}


def test_pending_recovery_through_symlink_uses_target(tmp_path, monkeypatch):
    real = tmp_path / "real" / "route.db"
    real.parent.mkdir()
    link = _link_in_another_folder(tmp_path, real)
    interrupted = SQLiteStorage(real)

    def crash():
        raise OSError("synthetic interrupted write")

    monkeypatch.setattr(interrupted, "recover_artifacts", crash)
    with pytest.raises(OSError, match="synthetic interrupted write"):
        _stage(interrupted)
    pending = "SELECT count(*) FROM artifacts WHERE pending IS NOT NULL"
    with closing(sqlite3.connect(real)) as connection:
        assert connection.execute(pending).fetchone() == (1,)
    assert _material_beside(real) == []

    SQLiteStorage(link)
    with closing(sqlite3.connect(real)) as connection:
        assert connection.execute(pending).fetchone() == (0,)
    assert [file.read_bytes() for file in _material_beside(real)] == [b"synthetic"]
    assert _material_beside(link) == []

    store = SQLiteStorage(real)
    assert [row["content"] for row in store.export_recovery(SCOPE)["artifacts"]] == [
        b"synthetic".hex()
    ]
    assert store.delete_task(SCOPE, "task") == {"status": "deleted", "task_id": "task"}
    assert _material_beside(real) == []
    assert _material_beside(link) == []


def test_hard_links_refused_before_connect(tmp_path, monkeypatch):
    from jevdrill.storage import StoreHasSecondName

    real = tmp_path / "route.db"
    earlier = SQLiteStorage(real)
    second = second_name(tmp_path / "second", real)
    opened = []
    connect = sqlite3.connect

    def watch(database, *args, **options):
        opened.append(database)
        return connect(database, *args, **options)

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", watch)
        for path in (real, second):
            with pytest.raises(StoreHasSecondName) as refused:
                SQLiteStorage(path)
            assert path.name not in str(refused.value)
        with pytest.raises(StoreHasSecondName):
            earlier.is_deleted(SCOPE, "task")
    assert opened == []
    for suffix in ("-wal", "-shm"):
        assert not second.with_name(second.name + suffix).exists()

    second.unlink()
    store = SQLiteStorage(real)
    _stage(store)
    assert store.delete_task(SCOPE, "task") == {"status": "deleted", "task_id": "task"}
    assert earlier.is_deleted(SCOPE, "task")


def test_a_folder_is_not_refused_as_a_second_name(tmp_path):
    from jevdrill.storage import StoreHasSecondName

    folder = tmp_path / "folder"
    (folder / "inner").mkdir(parents=True)  # Many file systems count a folder inside as a link.
    with pytest.raises(sqlite3.OperationalError) as failed:
        SQLiteStorage(folder)
    assert not isinstance(failed.value, StoreHasSecondName)
