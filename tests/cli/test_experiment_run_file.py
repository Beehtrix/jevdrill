"""The local file of `experiment-run`: what is refused, before any store is opened.

`run_comparison` runs in this process with a folder under the test's own directory.
"""

import json
import os
import sys
import time
from pathlib import Path

import pytest

from jevdrill import application
from jevdrill.application import run_comparison
from jevdrill.integrations.account_file import AccountFileMissing, AccountFileRefused
from tests.cli.test_experiment_run import ACTIONS, OTHER_TIMES, POSIX, TIMES
from tests.cli.test_experiment_run import world as world  # noqa: PLC0414
from tests.experiments.test_runner_process import (
    python_program as python_program,  # noqa: PLC0414
)

REFUSED = "experiment_run_file_refused"


def denied(world, action, reason, *, prepared=None):
    """The whole answer, with no store opened, no run changed and no program started."""
    record = world.put("running")
    world.write()
    if prepared is not None:
        prepared()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(application, "SQLiteStorage", lambda *_: pytest.fail("a store was opened"))
        result = world.send(action, write=False)
    assert (result["status"], result["reasons"], result["record"]) == ("denied", [reason], None)
    assert world.job()["record"] == record
    assert not world.marker.exists()


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("missing", ["file", "folder"])
def test_a_missing_file(world, action, missing):
    def remove():
        (world.folder / "experiment-run.json").unlink()
        if missing == "folder":
            world.folder.rmdir()

    denied(world, action, "experiment_settings_disabled", prepared=remove)


CONTENTS = {
    "too-large": lambda local: json.dumps(local).encode().ljust(65_537),
    "malformed": lambda local: json.dumps(local).encode()[:-1],
    "not-utf-8": lambda local: b"\xff",
    "not-an-object": lambda local: b"[]",
    "key-twice": lambda local: json.dumps(local).encode()[:-1] + b', "settings": {}}',
    "nested": lambda local: b'{"store": ' + b"[" * 30_000 + b"]" * 30_000 + b"}",
    "unknown-field": lambda local: json.dumps(local | {"undeclared": 1}).encode(),
    "no-settings": lambda local: json.dumps(
        {key: value for key, value in local.items() if key != "settings"}
    ).encode(),
    "later-form": lambda local: json.dumps(local | {"schema_version": "2"}).encode(),
}


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("content", CONTENTS)
def test_a_file_in_another_form(world, action, content):
    data = CONTENTS[content](world.local)
    denied(world, action, REFUSED, prepared=lambda: world.write_file(data))


def test_a_file_at_the_size_limit_is_read(world):
    world.write()
    world.write_file(json.dumps(world.local).encode().ljust(65_536))
    assert world.send("start", write=False)["status"] == "recorded"


@POSIX
@pytest.mark.parametrize("kind", ["link", "pipe"])
def test_a_file_of_another_kind(world, kind):
    def replace():
        file = world.folder / "experiment-run.json"
        file.rename(world.directory / "moved.json")
        if kind == "link":
            file.symlink_to(world.directory / "moved.json")
        else:
            os.mkfifo(file, 0o600)

    started = time.monotonic()
    denied(world, "start", REFUSED, prepared=replace)
    assert time.monotonic() - started < 4


@POSIX
@pytest.mark.parametrize("mode", [0o620, 0o602])
@pytest.mark.parametrize("place", ["file", "folder"])
def test_a_file_or_folder_that_others_may_write(world, place, mode):
    path = world.folder if place == "folder" else world.folder / "experiment-run.json"
    extra = 0o100 if place == "folder" else 0
    denied(world, "check", REFUSED, prepared=lambda: path.chmod(mode | extra))


def change_runner(world, **changes):
    world.local["runner"].update(changes)


RULES = {
    "store-nul": lambda world: world.local.update(store=world.local["store"] + "\0"),
    "program-nul": lambda world: change_runner(
        world, program=world.local["runner"]["program"] + "\0"
    ),
    "argument-nul": lambda world: change_runner(world, arguments=["a", "b\0"]),
    "store-relative": lambda world: world.local.update(store="store/db.sqlite3"),
    "program-relative": lambda world: change_runner(world, program="runner.exe"),
    "time-not-real": lambda world: world.local["permission"].update(
        expires_at="2099-02-30T00:00:00Z"
    ),
    "time-no-time": lambda world: world.local["permission"].update(expires_at="laterZ"),
    "program-beside-the-file": lambda world: change_runner(
        world, program=str(world.folder / "runner.exe")
    ),
    "program-beside-the-store": lambda world: change_runner(
        world, program=str(world.path.parent / "runner.exe")
    ),
    "program-beside-the-store-other-spelling": lambda world: change_runner(
        world,
        program=os.path.join(world.path.parent, "..", world.path.parent.name, "runner.exe"),
    ),
}


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("rule", RULES)
def test_a_rule_that_no_layout_has(world, action, rule):
    world.put("running")
    RULES[rule](world)
    file = json.dumps(world.local).encode()
    world.local["permission"]["expires_at"] = "2099-01-01T00:00:00Z"
    denied(world, action, REFUSED, prepared=lambda: world.write_file(file))


@pytest.mark.parametrize("text", OTHER_TIMES)
def test_a_permission_with_a_time_in_another_form(world, text):
    file = json.loads(json.dumps(world.local))
    file["permission"]["expires_at"] = text
    denied(world, "check", REFUSED, prepared=lambda: world.write_file(json.dumps(file).encode()))


@pytest.mark.parametrize("text", TIMES)
def test_a_permission_with_a_time_in_the_one_form(world, text):
    world.local["permission"]["expires_at"] = text
    assert world.send("start")["status"] == "recorded"


@POSIX
@pytest.mark.parametrize("linked", ["program-folder", "store"])
def test_a_program_beside_the_store_through_a_link(world, linked):
    if linked == "program-folder":
        (world.directory / "bin").symlink_to(world.path.parent, target_is_directory=True)
        change_runner(world, program=str(world.directory / "bin" / "runner"))
    else:
        (world.directory / "other").mkdir(mode=0o700)
        link = world.directory / "other" / "db.sqlite3"
        link.symlink_to(world.path)
        world.local["store"] = str(link)
        change_runner(world, program=str(world.path.parent / "runner"))
    denied(world, "start", REFUSED)


ERRORS = [
    (AccountFileMissing("synthetic"), "experiment_settings_disabled"),
    (AccountFileRefused("synthetic"), REFUSED),
    (OSError("synthetic"), REFUSED),
    (PermissionError("synthetic"), REFUSED),
]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    ("error", "reason"), ERRORS, ids=["missing", "refused", "other", "other-subclass"]
)
def test_each_kind_of_error_of_the_read(world, monkeypatch, action, error, reason):
    def fail(name, *, deadline, folder):
        assert name == "experiment-run.json" and deadline < time.monotonic() + 6
        raise error

    monkeypatch.setattr(application, "read_account_json", fail)
    denied(world, action, reason)


@pytest.mark.parametrize("action", ACTIONS)
def test_a_read_that_is_not_done_in_time_is_not_a_refusal(world, monkeypatch, action):
    def fail(*_, **__):
        raise TimeoutError("synthetic")

    monkeypatch.setattr(application, "read_account_json", fail)
    with pytest.raises(TimeoutError):
        world.send(action)
    assert not world.marker.exists()


def test_the_file_is_read_before_the_store_is_compared(world):
    world.local["schema_version"] = "2"
    world.write()
    result = world.send("start", path=world.directory / "absent", write=False)
    assert result["reasons"] == [REFUSED]


def test_show_reads_no_local_file(world, monkeypatch):
    record = world.put("running")
    monkeypatch.setattr(
        application, "read_account_json", lambda *_, **__: pytest.fail("the file was read")
    )
    assert world.send("show")["record"] == record


def test_the_place_is_the_accounts_own_whatever_the_environment_says(world, monkeypatch):
    """Without a folder the module is asked for the account's place, and no file is written."""
    asked = []

    def missing(name, *, deadline, folder):
        asked.append((name, folder))
        raise AccountFileMissing("synthetic")

    for name in ("HOME", "USERPROFILE", "LOCALAPPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(name, str(world.folder))
    monkeypatch.setattr(application, "read_account_json", missing)
    result = run_comparison(world.path, time.monotonic() + 5, world.request("start"))
    assert result["reasons"] == ["experiment_settings_disabled"]
    assert asked == [("experiment-run.json", None)]
    if sys.platform != "win32":
        from jevdrill.integrations.account_file import account_data_folder

        place = account_data_folder(deadline=time.monotonic() + 5)
        assert not place.is_relative_to(Path(world.folder))
