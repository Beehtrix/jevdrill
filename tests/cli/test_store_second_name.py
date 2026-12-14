"""The command line and a store that is refused for its names.

The store file has a second hard-link name, or a log stands beside a link to it.
"""

import json
from uuid import uuid4

import pytest

from jevdrill.storage import SQLiteStorage
from tests.cli.test_cli import STORAGE_FAILURE, failure_class, invoke
from tests.cli.test_experiment_host_contract import new_scope
from tests.cli.test_experiment_run import ACTIONS
from tests.cli.test_experiment_run import world as world  # noqa: PLC0414
from tests.experiments.test_runner_process import (
    python_program as python_program,  # noqa: PLC0414
)
from tests.storage.test_store_names import second_name


@pytest.mark.parametrize("action", [*ACTIONS, "show"])
def test_a_store_with_a_second_name_is_refused(world, action):
    from jevdrill.storage import StoreHasSecondName

    if action in ("check", "stop"):
        world.put("running")  # A run that the action would ask the runner about.
    second_name(world.directory / "second", world.path)
    with pytest.raises(StoreHasSecondName):
        world.send(action)
    if action != "show":
        assert not world.marker.exists()
        assert world.steps() == []


def test_the_error_line_names_a_second_name(tmp_path):
    path = tmp_path / "route.db"
    SQLiteStorage(path)
    second_name(tmp_path / "second", path)
    arguments = ("--task-id", str(uuid4()), "--scope", json.dumps(new_scope()))
    result = invoke(tmp_path, "delete", {}, *arguments)
    assert result.returncode == 4
    assert result.stdout.splitlines() == [json.dumps(STORAGE_FAILURE)]
    assert failure_class(result.stderr) == "StoreHasSecondName"


def test_the_error_line_names_a_log_beside_a_link(tmp_path):
    real = tmp_path / "real" / "route.db"
    real.parent.mkdir()
    SQLiteStorage(real)
    try:
        (tmp_path / "route.db").symlink_to(real)
    except OSError as error:
        pytest.skip(f"no symbolic link to a file can be made here: {error}")
    (tmp_path / "route.db-wal").write_bytes(b"synthetic")
    arguments = ("--task-id", str(uuid4()), "--scope", json.dumps(new_scope()))
    result = invoke(tmp_path, "delete", {}, *arguments)
    assert result.returncode == 4
    assert result.stdout.splitlines() == [json.dumps(STORAGE_FAILURE)]
    assert failure_class(result.stderr) == "StoreLogBesideLink"
