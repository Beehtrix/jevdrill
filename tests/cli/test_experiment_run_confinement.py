"""No other command reads the local file of `experiment-run` or reaches its runner.

The cases that start the installed command with a local file write the account's own place, so
they run in GitHub Actions only. They name a store under the test's own directory, refuse to run
if a file is already there, and remove theirs.
"""

import ast
import copy
import json
import os
import re
import shutil
import sqlite3
import subprocess
import time
from contextlib import closing, suppress
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.fernet import Fernet

from jevdrill import cli
from jevdrill.application import Application
from jevdrill.integrations.account_file import account_data_folder
from jevdrill.storage import SQLiteStorage
from tests.application.test_learning import analysis_request
from tests.cli.test_experiment_host_contract import INSTALLED
from tests.cli.test_experiment_run import outcome
from tests.cli.test_experiment_run import world as world  # noqa: PLC0414
from tests.experiments.test_runner_process import (
    python_program as python_program,  # noqa: PLC0414
)
from tests.maintenance.test_recovery import recovery
from tests.retention.test_retention import request as maintenance_request

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests/contracts/fixtures"
NAME = "experiment-run.json"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


@pytest.fixture(scope="session")
def account_folder():
    """The account's own folder, kept for this session by one lock file beside the place."""
    if os.environ.get("GITHUB_ACTIONS") != "true":
        pytest.skip("writes the account's own local file: GitHub Actions only")
    folder = account_data_folder(deadline=time.monotonic() + 5)
    made = not folder.exists()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = folder / f"{NAME}.lock"
    os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    try:
        yield folder
    finally:
        lock.unlink()
        if made:
            with suppress(OSError):
                folder.rmdir()


@pytest.fixture
def local_file(account_folder, world):
    """Put the world's local file in its real place, or take it away, as often as asked."""
    place = account_folder / NAME
    if os.path.lexists(place):
        pytest.fail("a local file is already there")
    written = False

    def switch(on):
        nonlocal written
        if written:
            place.unlink()
            written = False
        if on:
            world.write()
            descriptor = os.open(place, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            written = True
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump(world.local, stream)

    try:
        yield switch
    finally:
        switch(False)


def run(world, command, payload=None, *options):
    """One request to the installed command: its exit code, its one body and its errors."""
    result = subprocess.run(
        [str(INSTALLED), "--storage", str(world.path), command, *options],
        input=None if payload is None else json.dumps(payload),
        stdin=subprocess.DEVNULL if payload is None else None,
        text=True,
        capture_output=True,
        cwd=world.directory,
        timeout=30,
        check=False,
    )
    lines = result.stdout.splitlines()
    assert len(lines) == 1, (result.stdout, result.stderr)
    return result.returncode, json.loads(lines[0]), result.stderr


def names_of(parser_source):
    return re.findall(r'commands\.add_parser\("([^"]+)"\)', parser_source)


def source():
    return (ROOT / "src/jevdrill/cli.py").read_text(encoding="utf-8")


def test_the_command_gives_run_comparison_no_folder():
    calls = [
        node
        for node in ast.walk(ast.parse(source()))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "run_comparison"
    ]
    assert len(calls) == 1
    assert [ast.unparse(argument) for argument in calls[0].args] == [
        "args.storage",
        "deadline",
        "payload",
    ]
    assert calls[0].keywords == []
    assert source().count("run_comparison") == 2  # The import and the call.
    assert "folder" not in source() and "GITHUB_ACTIONS" not in source()


def test_sixteen_commands_and_the_twelve_that_read_standard_input():
    commands = names_of(source())
    assert len(commands) == len(set(commands)) == 16 and "experiment-run" in commands
    (read,) = [
        node
        for node in ast.walk(ast.parse(source()))
        if isinstance(node, ast.Set) and len(node.elts) > 1
    ]
    read = {element.value for element in read.elts}
    others = {"inspect", "delete", "inspect-discovery", "delete-discovery"}
    assert len(read) == 12 and read == set(commands) - others
    assert callable(cli.main)


def fixture_payload(name, identity):
    rows = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return copy.deepcopy(next(row["payload"] for row in rows if row["id"] == identity))


def deleted_elsewhere(world):
    """A bundle that carries the deletion of the world's task, made in a copy of its store."""
    path = world.directory / "copy" / "db.sqlite3"
    path.parent.mkdir()
    with closing(sqlite3.connect(world.path)) as origin, closing(sqlite3.connect(path)) as target:
        origin.backup(target)
    copied = Application(SQLiteStorage(path))
    copied.delete_task(world.scope, world.experiment["task_id"])
    key = Fernet.generate_key()
    bundle = copied.recover(recovery(world.scope, key))["encrypted_bundle"]
    return recovery(world.scope, key, "import", bundle)


def fifteen(world, discovery_inputs):
    """One request that each of the other commands handles, on a store that has what it names."""
    discovery_inputs["catalog"]["resources"] = []
    discovery_inputs["descriptions"] = []
    envelope = discovery_inputs["envelope"]
    discovery_scope = json.dumps(
        {
            "project_id": envelope["project_id"],
            "workspace_id": envelope["workspace_id"],
            "producer": envelope["harness_id"],
            "operation": "discover",
        }
    )
    earlier = copy.deepcopy(discovery_inputs)
    earlier["envelope"]["idempotency_key"] = str(uuid4())
    discovered = Application(world.store).discover(earlier)["details"]["discovery_id"]
    with closing(sqlite3.connect(world.path)) as connection:
        (routed,) = connection.execute("SELECT decision_id FROM decisions_v1").fetchone()
    scope = json.dumps(world.scope)
    execution = {
        "schema_version": "1",
        "scope": world.scope,
        "comparison_experiment_id": world.identity,
        "action": "advance",
        "background": True,
    }
    listing = fixture_payload("experiment", "experiment-inspect-valid") | {"scope": world.scope}
    lifecycle = {
        "schema_version": "1",
        "scope": world.scope,
        "action": "inspect",
        "policy_revision": "none",
        "definition": None,
    }
    return {
        "route": (fixture_payload("route-application", "route-application-valid"),),
        "discover": (discovery_inputs,),
        "report": (fixture_payload("boundary", "ReportRequest-0"),),
        "notices": ({"schema_version": "1", "scope": world.scope},),
        "analyze": (analysis_request(world.scope),),
        "maintenance": (maintenance_request(world.scope),),
        "recovery": (deleted_elsewhere(world),),
        "experiment": (listing,),
        "experiment-execution": (execution,),
        "policy": (fixture_payload("experiment", "policy-evaluation-valid"),),
        "policy-lifecycle": (lifecycle,),
        "inspect": (None, "--decision-id", routed, "--scope", scope),
        "delete": (None, "--task-id", world.experiment["task_id"], "--scope", scope),
        "inspect-discovery": (None, "--discovery-id", discovered, "--scope", discovery_scope),
        "delete-discovery": (
            None,
            "--work-objective-id",
            discovery_inputs["work_objective_id"],
            "--scope",
            discovery_scope,
        ),
    }


def steady(value, sent, key=""):
    """The answer without its times and without the ids that were not in the request."""
    if isinstance(value, dict):
        return {name: steady(item, sent, name) for name, item in value.items()}
    if isinstance(value, list):
        return [steady(item, sent, key) for item in value]
    if isinstance(value, str) and key != "trace_digest":
        return UUID.sub(lambda found: found[0] if found[0] in sent else "an id", value)
    if value is not None and key.endswith(("_ms", "_at", "_seconds")):
        return "a time"
    return "a digest over a fresh id" if key == "trace_digest" else value


def test_the_fifteen_commands_answer_as_without_the_local_file(world, local_file, discovery_inputs):
    world.put("running")
    requests = fifteen(world, discovery_inputs)
    assert set(requests) == set(names_of(source())) - {"experiment-run"} | {
        "inspect",
        "delete",
        "inspect-discovery",
        "delete-discovery",
    }
    assert len(requests) == 15
    with closing(sqlite3.connect(world.path)) as connection:
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    kept = shutil.copyfile(world.path, world.directory / "kept.sqlite3")
    without, beside = {}, {}
    for command, (payload, *options) in requests.items():
        sent = json.dumps([payload, options])
        for on, answers in ((False, without), (True, beside)):
            for end in ("-wal", "-shm"):
                world.path.with_name(world.path.name + end).unlink(missing_ok=True)
            shutil.copyfile(kept, world.path)
            local_file(on)
            code, body, errors = run(world, command, payload, *options)
            answers[command] = code, steady(body, sent), errors
    assert {command: code for command, (code, _, _) in without.items()} == dict.fromkeys(
        requests, 0
    )
    assert without == beside
    assert not world.marker.exists()


def test_the_installed_command_reads_the_accounts_own_file(world, local_file):
    """The file these cases put there is one that does reach the runner."""
    local_file(False)
    code, body, errors = run(world, "experiment-run", world.request("start"))
    assert (code, errors) == (0, "") and body["reasons"] == ["experiment_settings_disabled"]
    assert not world.marker.exists()
    local_file(True)
    code, body, errors = run(world, "experiment-run", world.request("start"))
    assert (code, errors) == (0, "") and outcome(body) == ("recorded", [], "running")
    assert world.steps() == ["prepare", "prepare", "start"]


def test_delete_reaches_no_runner(world, local_file):
    record = world.put("running")
    local_file(True)
    options = ("--task-id", record["task_id"], "--scope", json.dumps(world.scope))
    code, body, _ = run(world, "delete", None, *options)
    assert (code, body["status"]) == (0, "deleted")
    assert world.status() == "cancel_pending" and not world.marker.exists()


def test_recovery_import_reaches_no_runner(world, local_file):
    world.put("running")
    payload = deleted_elsewhere(world)
    local_file(True)
    code, body, _ = run(world, "recovery", payload)
    assert (code, body["status"]) == (0, "imported")
    assert world.status() == "cancel_pending" and not world.marker.exists()


def test_experiment_cancel_reaches_no_runner(world, local_file):
    world.put("running")
    local_file(True)
    payload = fixture_payload("experiment", "experiment-cancel-valid") | {
        "scope": world.scope,
        "comparison_experiment_id": world.identity,
    }
    code, body, _ = run(world, "experiment", payload)
    assert (code, body["status"]) == (0, "canceled")
    assert world.status() == "cancel_pending" and not world.marker.exists()


def test_experiment_execution_advance_and_cancel_reach_no_runner(world, local_file):
    world.put("running")
    local_file(True)
    for action in ("advance", "cancel"):
        payload = {
            "schema_version": "1",
            "scope": world.scope,
            "comparison_experiment_id": world.identity,
            "action": action,
            "background": True,
        }
        code, body, _ = run(world, "experiment-execution", payload)
        assert (code, body["reasons"]) == (0, ["experiment_runner_unavailable"])
    assert world.status() == "cancel_pending" and not world.marker.exists()


@pytest.mark.parametrize("status", ["accepted", "running", "cancel_pending", "completed"])
def test_show_changes_nothing_and_asks_no_runner(world, status):
    """In this process, with a switched-on local file in a folder of the test."""
    record = world.put(status)
    before = world.dump()
    assert world.send("show")["record"] == record
    assert world.dump() == before
    assert not world.marker.exists()
