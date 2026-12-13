"""The store of `experiment-run`: the one the local file names and no other.

`run_comparison` runs in this process with a folder under the test's own directory.
"""

import os
import time

import pytest

from jevdrill import application
from jevdrill.storage import SQLiteStorage
from tests.cli.test_experiment_run import ACTIONS, POSIX, outcome
from tests.cli.test_experiment_run import world as world  # noqa: PLC0414
from tests.experiments.test_runner_process import (
    python_program as python_program,  # noqa: PLC0414
)

NOT_NAMED = "experiment_store_not_named"
REFUSED = "experiment_store_refused"


def entries(world):
    return sorted(str(path) for path in world.directory.rglob("*"))


def denied(world, action, reason, *, path=None):
    """The whole answer, with no store opened, nothing created and no program started."""
    world.write()
    before = entries(world)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(application, "SQLiteStorage", lambda *_: pytest.fail("a store was opened"))
        result = world.send(action, path=path, write=False)
    assert (result["status"], result["reasons"], result["record"]) == ("denied", [reason], None)
    assert entries(world) == before


@pytest.mark.parametrize("action", ACTIONS)
def test_another_store(world, action):
    other = world.directory / "other.sqlite3"
    SQLiteStorage(other)
    denied(world, action, NOT_NAMED, path=other)


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("missing", ["given", "named", "both", "both-alike"])
def test_a_missing_store(world, action, missing):
    absent = world.directory / "absent" / "db.sqlite3"
    if missing != "given":
        world.local["store"] = str(absent)
    path = {
        "given": absent,
        "named": None,
        "both": world.directory / "absent.sqlite3",
        "both-alike": absent,
    }[missing]
    denied(world, action, NOT_NAMED, path=path)


@pytest.mark.parametrize("place", ["absent.sqlite3", "absent/db.sqlite3"])
def test_show_of_a_missing_store_creates_nothing(world, place):
    world.write()
    before = entries(world)
    result = world.send("show", path=world.directory / place, write=False)
    assert outcome(result) == ("denied", ["experiment_not_found"], None)
    assert entries(world) == before


@POSIX
@pytest.mark.parametrize("linked", ["given", "named"])
def test_a_link_to_the_named_store(world, linked):
    (world.directory / "links").mkdir(mode=0o700)
    link = world.directory / "links" / "db.sqlite3"
    link.symlink_to(world.path)
    if linked == "named":
        world.local["store"] = str(link)
    result = world.send("start", path=link if linked == "given" else None)
    assert outcome(result) == ("recorded", [], "running")
    assert world.job()["record"] == result["record"]


def test_another_spelling_of_the_named_store(world):
    folder = world.path.parent
    path = folder / ".." / folder.name / world.path.name
    assert outcome(world.send("start", path=path)) == ("recorded", [], "running")


@POSIX
@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("mode", [0o720, 0o702])
@pytest.mark.parametrize("place", ["store", "folder"])
def test_a_store_or_folder_that_others_may_write(world, action, place, mode):
    (world.path.parent if place == "folder" else world.path).chmod(mode)
    denied(world, action, REFUSED)


@POSIX
def test_the_folder_of_a_link_is_checked_where_the_store_is(world):
    (world.directory / "links").mkdir(mode=0o700)
    link = world.directory / "links" / "db.sqlite3"
    link.symlink_to(world.path)
    world.path.parent.chmod(0o770)
    denied(world, "start", REFUSED, path=link)


def test_show_needs_no_check_of_the_mode(world):
    record = world.put("running")
    if os.name == "posix":
        world.path.chmod(0o660)
    assert world.send("show")["record"] == record


def test_a_store_that_is_another_file_once_opened(world, monkeypatch):
    other = world.directory / "other.sqlite3"
    SQLiteStorage(other)

    def opened(path, deadline):
        for name in ("-wal", "-shm"):
            path.with_name(path.name + name).unlink(missing_ok=True)
        path.replace(world.directory / "moved.sqlite3")
        other.replace(path)
        return SQLiteStorage(path, deadline)

    monkeypatch.setattr(application, "SQLiteStorage", opened)
    result = world.send("start")
    assert (result["status"], result["reasons"], result["record"]) == ("denied", [NOT_NAMED], None)
    assert not world.marker.exists()


def test_the_store_is_opened_at_the_path_the_file_names(world, monkeypatch):
    opened = []

    def watch(path, deadline):
        opened.append(path)
        assert deadline < time.monotonic() + 6
        return SQLiteStorage(path, deadline)

    monkeypatch.setattr(application, "SQLiteStorage", watch)
    folder = world.path.parent
    world.send("check", path=folder / ".." / folder.name / world.path.name)
    assert opened == [world.path]
