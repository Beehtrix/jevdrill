"""The `experiment-run` command: its steps, its answers and its exits.

Most cases call `run_comparison` in this process and give it the folder of the local file, so
nothing is written in the account's own folder. The runner is a real program, the stand-in
`experiment_runner_stand_in.py`, which keeps every call and answers from a script of the test.
It starts no comparison. Every task, store and text is synthetic.
"""

import copy
import functools
import io
import json
import os
import signal
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from jevdrill import application, cli
from jevdrill.application import EXPERIMENT_RUN_VERSION, Application, run_comparison
from jevdrill.contracts import ContractError, parse_contract
from jevdrill.experiments import Experiments
from jevdrill.integrations.runner_process import ProcessRunner
from jevdrill.settings import resolve_settings
from jevdrill.storage import NIL_EXPERIMENT_DIGEST, NIL_TASK_ID, SQLiteStorage
from tests.cli.test_cli import STORAGE_FAILURE, failure_class
from tests.cli.test_experiment_host_contract import new_experiment, new_scope, proposal_request
from tests.experiments.test_execution import Host, seed_task
from tests.experiments.test_runner_process import (
    python_program as python_program,  # noqa: PLC0414
)

ROOT = Path(__file__).resolve().parents[2]
STAND_IN = Path(__file__).with_name("experiment_runner_stand_in.py")
INVALID = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
CANCELED = {"schema_version": "1", "status": "canceled"}
POSIX = pytest.mark.skipif(sys.platform == "win32", reason="Linux and macOS only")
ACTIONS = ("start", "check", "stop")
BUSY = {"schema_version": "1", "status": "refused", "reason": "runner_busy"}


class World:
    """One store with one proposed comparison, a local file and a scripted runner."""

    def __init__(self, directory, program):
        self.directory = directory
        self.folder = directory / "account"
        self.folder.mkdir(mode=0o700)
        (directory / "store").mkdir(mode=0o700)
        self.path = directory / "store" / "db.sqlite3"
        self.store = SQLiteStorage(self.path)
        self.scope, self.experiment = new_scope(), new_experiment()
        self.identity = self.experiment["comparison_experiment_id"]
        seed_task(self.store, self.scope, self.experiment["task_id"])
        Experiments(self.store).handle(proposal_request(self.scope, self.experiment))
        self.marker = directory / "runner.started"
        self.log = directory / "runner.calls"
        self.script = directory / "runner.json"
        self.answers = {
            "prepare": [{"body": Host().prepare(self.experiment, 0)}],
            "start": [self.receipt("running", False)],
            "poll": [self.receipt("running", False)],
            "cancel": [self.receipt("canceled", True)],
        }
        self.local = {
            "schema_version": "1",
            "store": str(self.path),
            "runner": {
                "program": str(program),
                "arguments": ["-I", "-S", "-B", str(STAND_IN), str(self.script)],
            },
            "permission": {
                "schema_version": "1",
                "authorization_revision": "v1",
                "scope": self.scope,
                "enabled": True,
                "task_ids": [self.experiment["task_id"]],
                "allowed_providers": ["fixture"],
                "allowed_harnesses": ["fixture"],
                "allowed_execution_paths": ["internal"],
                "allowed_isolation_refs": ["fixture"],
                "background_allowed": True,
                "local_only": True,
                "expires_at": "2099-01-01T00:00:00Z",
                "limits": copy.deepcopy(self.experiment["limits"]),
                "total_spend_microusd": 5_000_000,
            },
            "settings": {"experiment_enabled": True},
        }

    def receipt(self, status, verified, **changes):
        """The script's answer for a receipt; the stand-in fills in the run's two names."""
        finished = status == "completed"
        body = {
            "schema_version": "1",
            "host_status": status,
            "cleanup_verified": verified,
            "candidates": [
                {
                    "execution_plan_id": candidate["execution_plan_id"],
                    "status": "completed",
                    "measurements": [],
                    "acceptance_checks": {"passes": True},
                    "evaluator_ref": self.experiment["evaluator_ref"],
                    "rubric_revision": self.experiment["rubric_revision"],
                }
                for candidate in self.experiment["candidate_plans"]
                if finished
            ],
            "preferred_plan_id": None,
            "preference_reason": None,
        }
        return {"body": body | changes, "bind": True}

    def write(self):
        script = {"marker": str(self.marker), "calls": str(self.log), "answers": self.answers}
        self.script.write_text(json.dumps(script), encoding="utf-8")
        self.write_file(json.dumps(self.local).encode())

    def write_file(self, data):
        file = self.folder / "experiment-run.json"
        file.write_bytes(data)
        file.chmod(0o600)
        return file

    def request(self, action, **changes):
        return {
            "schema_version": "1",
            "scope": self.scope,
            "comparison_experiment_id": self.identity,
            "action": action,
            "expected_command_version": EXPERIMENT_RUN_VERSION,
        } | changes

    def send(self, action, *, path=None, budget=5.0, write=True, **changes):
        if write:
            self.write()
        deadline = time.monotonic() + budget
        result = run_comparison(
            path or self.path, deadline, self.request(action, **changes), folder=self.folder
        )
        assert parse_contract("ExperimentRunResult", result).payload() == result
        assert result["command_version"] == EXPERIMENT_RUN_VERSION
        assert (result["status"] == "recorded") == (result["reasons"] == [])
        return result

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def steps(self):
        return [call["step"] for call in self.calls()]

    def job(self):
        return self.store.experiment_execution(self.scope, self.identity)

    def status(self):
        job = self.job()
        return job and job["record"]["execution_status"]

    def put(self, status, **changes):
        """Store the run in `status`, with no call of the command and none of its runner."""
        writer = Experiments(
            self.store,
            lambda _: self.local["permission"],
            Host(),
            settings=lambda _: resolve_settings([("user", self.local["settings"])]),
        )
        admitted = writer.execute(
            {
                "schema_version": "1",
                "scope": self.scope,
                "comparison_experiment_id": self.identity,
                "action": "admit",
                "background": True,
            }
        )
        assert admitted["status"] == "recorded", admitted
        job = self.job()
        following = copy.deepcopy(job)
        following["record"].update(execution_status=status, **changes)
        assert self.store.update_experiment_execution(self.scope, self.identity, job, following)
        return following["record"]

    def dump(self):
        with closing(sqlite3.connect(self.path)) as connection:
            return list(connection.iterdump())


@pytest.fixture
def world(tmp_path, python_program):
    return World(tmp_path, python_program)


def outcome(result):
    record = result["record"]
    return result["status"], result["reasons"], record and record["execution_status"]


# What each action does.


def test_a_first_start_asks_prepare_twice_and_start(world):
    result = world.send("start")
    assert outcome(result) == ("recorded", [], "running")
    assert world.steps() == ["prepare", "prepare", "start"]
    assert world.job()["record"] == result["record"]
    assert world.job()["background"] is True


def test_the_call_sent_at_each_step(world):
    world.send("start")
    world.send("check")
    world.send("stop")
    calls = world.calls()
    assert [call["step"] for call in calls] == ["prepare", "prepare", "start", "poll", "cancel"]
    record = world.job()["record"]
    within = [call["answer_within_ms"] for call in calls]
    assert within[0] > within[1] > within[2]
    for call in calls:
        assert parse_contract("ExperimentRunnerCall", call).payload() == call
        assert call["command_version"] == EXPERIMENT_RUN_VERSION
        assert call["run_deadline_ms"] == record["deadline_ms"]
        experiment = world.experiment if call["step"] in ("prepare", "start") else None
        assert call["experiment"] == experiment
        assert (call["record"] is None) == (call["step"] == "prepare")
    assert [call["record"]["execution_status"] for call in calls[2:]] == [
        "accepted",
        "running",
        "cancel_pending",
    ]


def test_the_version_in_the_code_is_the_newest_one_listed():
    listed = json.loads((ROOT / "tests/contracts/experiment-run-version.json").read_text())
    assert EXPERIMENT_RUN_VERSION == max(map(int, listed))


@pytest.mark.parametrize("version", [EXPERIMENT_RUN_VERSION + 1, 0, -1])
@pytest.mark.parametrize("action", [*ACTIONS, "show"])
def test_a_different_expected_version_opens_nothing(world, monkeypatch, action, version):
    for name in ("read_account_json", "same_file", "SQLiteStorage", "ProcessRunner"):
        monkeypatch.setattr(application, name, lambda *_, **__: pytest.fail("opened something"))
    result = world.send(action, path=world.directory / "absent", expected_command_version=version)
    assert (result["status"], result["reasons"], result["record"]) == (
        "denied",
        ["command_version_mismatch"],
        None,
    )
    assert not (world.directory / "absent").exists()


def test_no_expected_version_is_no_mismatch(world):
    assert world.send("show", expected_command_version=None)["reasons"] == ["experiment_not_found"]


@pytest.mark.parametrize(
    "status", ["accepted", "running", "cancel_pending", "completed", "incomplete", "canceled"]
)
@pytest.mark.parametrize("change", [{}, {"permission": None}, {"settings": {}}, {"runner": None}])
def test_a_start_of_a_stored_run_answers_it_and_asks_nothing(world, status, change):
    record = world.put(status)
    world.local.update(change)
    result = world.send("start")
    assert (result["status"], result["record"]) == ("recorded", record)
    assert world.steps() == [] and world.job()["record"] == record


MISSING = {
    "permission": ({"permission": None}, "experiment_authority_unavailable"),
    "switch": ({"settings": {"experiment_enabled": False}}, "experiment_settings_disabled"),
    "switch-not-given": ({"settings": {}}, "experiment_settings_disabled"),
    "runner": ({"runner": None}, "experiment_runner_unavailable"),
}


@pytest.mark.parametrize("missing", MISSING)
def test_a_first_start_with_something_missing_stores_nothing(world, missing):
    change, reason = MISSING[missing]
    world.local.update(change)
    result = world.send("start")
    assert (result["status"], result["reasons"], result["record"]) == ("denied", [reason], None)
    assert world.job() is None and not world.marker.exists()


@pytest.mark.parametrize("missing", ["permission", "switch"])
@pytest.mark.parametrize("status", ["accepted", "running"])
def test_a_check_with_something_missing_asks_cancel_and_a_stop_does_not_need_it(
    world, missing, status
):
    change, reason = MISSING[missing]
    world.put(status)
    world.local.update(change)
    world.answers["cancel"] = [world.receipt("running", False), world.receipt("canceled", True)]
    assert outcome(world.send("check")) == ("denied", [reason], "cancel_pending")
    assert outcome(world.send("stop")) == ("recorded", [], "canceled")
    assert world.steps() == ["cancel", "cancel"]


@pytest.mark.parametrize(
    ("status", "action", "left"),
    [
        ("accepted", "check", "cancel_pending"),
        ("running", "check", "running"),
        ("cancel_pending", "check", "cancel_pending"),
        ("accepted", "stop", "cancel_pending"),
        ("running", "stop", "cancel_pending"),
        ("cancel_pending", "stop", "cancel_pending"),
    ],
)
def test_without_a_runner(world, status, action, left):
    world.put(status)
    world.local["runner"] = None
    result = world.send(action)
    assert outcome(result) == ("denied", ["experiment_runner_unavailable"], left)
    assert world.status() == left and not world.marker.exists()


def test_the_start_is_asked_once_by_two_calls_at_once(world):
    world.write()
    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(world.send, "start", write=False) for _ in range(2)]
        results = [result.result() for result in results]
    assert world.steps().count("start") == 1
    for result in results:
        assert result["reasons"] in ([], ["experiment_concurrent_update"])
    assert world.status() == "running"


def test_a_start_whose_answer_is_lost_is_not_asked_again(world):
    world.answers["start"] = [{"raw": "", "status": 1}]
    result = world.send("start")
    assert outcome(result) == ("denied", ["experiment_host_unavailable"], "running")
    assert outcome(world.send("check")) == ("recorded", [], "running")
    assert outcome(world.send("start")) == ("recorded", [], "running")
    assert world.steps() == ["prepare", "prepare", "start", "poll"]


def test_a_run_deadline_past_the_portable_range_asks_no_runner(world):
    """The permission's time is refused first: no time that it can name is that late."""
    experiment = copy.deepcopy(world.experiment) | {"comparison_experiment_id": str(uuid4())}
    experiment["limits"]["max_duration_ms"] = 2**53 - 1
    Experiments(world.store).handle(proposal_request(world.scope, experiment))
    world.local["permission"]["limits"]["max_duration_ms"] = 2**53 - 1
    world.local["permission"]["expires_at"] = "9999-12-31T23:59:59Z"
    result = world.send("start", comparison_experiment_id=experiment["comparison_experiment_id"])
    assert (result["status"], result["reasons"], result["record"]) == (
        "denied",
        ["experiment_authority_expired"],
        None,
    )
    assert not world.marker.exists()


def runner_of(world, deadline):
    world.write()
    local = world.local["runner"]
    return ProcessRunner(local["program"], local["arguments"], EXPERIMENT_RUN_VERSION, deadline)


def test_a_call_that_fails_its_layout_is_not_sent(world):
    runner = runner_of(world, time.monotonic() + 5)
    with pytest.raises(ContractError, match="portable exact range"):
        runner.prepare(world.experiment, 2**53)
    assert runner.asked is False and not world.marker.exists()


def test_without_a_millisecond_left_no_call_is_made(world):
    runner = runner_of(world, time.monotonic() + 0.0005)
    with pytest.raises(TimeoutError):
        runner.prepare(world.experiment, 1)
    assert runner.asked is False and not world.marker.exists()


# The state of a run.


@pytest.mark.parametrize("action", ["check", "stop", "show"])
def test_no_stored_run(world, action):
    result = world.send(action)
    assert outcome(result) == ("denied", ["experiment_not_found"], None)
    assert world.steps() == []


def test_a_stop_that_finds_no_run_starts_nothing_when_a_start_overlaps(world, monkeypatch):
    """Another call stores the run right after the stop has found none.

    That is after a look that gives `not_found`, or after a cancel that had no run to change.
    """
    stored = []
    execute = Experiments.execute
    cancel = SQLiteStorage.cancel_experiment_execution

    def store_the_run():
        if not stored:
            stored.append(None)
            stored[0] = world.put("accepted")

    def look(experiments, payload):
        result = execute(experiments, payload)
        if payload["action"] == "inspect":
            assert result["status"] == "not_found"
            store_the_run()
        return result

    def cancel_nothing(storage, scope, identity):
        cancel(storage, scope, identity)
        store_the_run()

    monkeypatch.setattr(Experiments, "execute", look)
    monkeypatch.setattr(SQLiteStorage, "cancel_experiment_execution", cancel_nothing)

    result = world.send("stop")

    assert world.steps() == []
    assert outcome(result) == ("denied", ["experiment_not_found"], None)
    assert len(stored) == 1
    assert world.job()["record"] == stored[0]


def test_a_start_without_a_comparison(world):
    result = world.send("start", comparison_experiment_id=str(uuid4()))
    assert outcome(result) == ("denied", ["experiment_not_found"], None)
    assert world.steps() == []


@pytest.mark.parametrize(
    ("status", "action", "steps", "left"),
    [
        ("accepted", "check", ["prepare", "start"], "running"),
        ("accepted", "stop", ["cancel"], "canceled"),
        ("running", "check", ["poll"], "running"),
        ("running", "stop", ["cancel"], "canceled"),
        ("cancel_pending", "check", ["cancel"], "canceled"),
        ("cancel_pending", "stop", ["cancel"], "canceled"),
        *[
            (status, action, [], status)
            for status in ("completed", "incomplete", "canceled")
            for action in ("check", "stop")
        ],
    ],
)
def test_the_state_of_a_run(world, status, action, steps, left):
    record = world.put(status)
    result = world.send(action)
    assert outcome(result) == ("recorded", [], left)
    assert world.steps() == steps
    assert world.job()["record"] == result["record"]
    if not steps:
        assert result["record"] == record


RECEIPTS = [
    ("running", False, "running", "cancel_pending"),
    ("absent", False, "cancel_pending", "cancel_pending"),
    ("completed", True, "completed", "canceled"),
    ("failed", True, "incomplete", "canceled"),
    ("canceled", True, "incomplete", "canceled"),
    ("completed", False, "cancel_pending", "cancel_pending"),
    ("failed", False, "cancel_pending", "cancel_pending"),
    ("canceled", False, "cancel_pending", "cancel_pending"),
    ("absent", True, None, None),
    ("running", True, None, None),
]


@pytest.mark.parametrize("step", ["start", "poll", "cancel"])
@pytest.mark.parametrize(("host", "verified", "progressed", "canceled"), RECEIPTS)
def test_what_a_receipt_gives(world, step, host, verified, progressed, canceled):
    world.put("accepted" if step == "start" else "running")
    world.answers[step] = [world.receipt(host, verified)]
    result = world.send("stop" if step == "cancel" else "check")
    assert world.steps()[-1] == step
    left = canceled if step == "cancel" else progressed
    if left is None:
        stays = "cancel_pending" if step == "cancel" else "running"
        assert outcome(result) == ("denied", ["experiment_receipt_invalid"], stays)
        assert result["record"]["receipt"] is None
    else:
        assert outcome(result) == ("recorded", [], left)
        assert result["record"]["receipt"]["host_status"] == host


def nested(depth):
    """An object at depth 1 with lists inside it down to `depth`."""
    return '{"note":' + "[" * (depth - 1) + "]" * (depth - 1) + "}"


NO_ANSWER = {
    "nothing": {"raw": ""},
    "malformed": {"raw": "{"},
    "not-an-object": {"raw": "[]"},
    "not-utf-8-json": {"raw": "﻿{}"},
    "key-twice": {"raw": '{"a":1,"a":1}'},
    "nan": {"raw": '{"a":NaN}'},
    "infinity": {"raw": '{"a":1e999}'},
    "two-objects": {"raw": "{}{}"},
    "too-large": {"raw": '{"a":"' + "x" * 1_000_000 + '"}'},
    "depth-65": {"raw": nested(65)},
    "depth-10000": {"raw": nested(10_000)},
    "depth-400000": {"raw": nested(400_000)},
    "exit-1": {"raw": json.dumps(BUSY), "status": 1},
    "refusal-exit-0-raw": {"raw": json.dumps(BUSY) + "x", "status": 2},
    "refusal-unknown-field": {"body": BUSY | {"note": ""}, "status": 2},
    "refusal-line-end": {"body": BUSY | {"reason": "runner_busy\n"}, "status": 2},
    "refusal-other-prefix": {
        "body": BUSY | {"reason": "experiment_host_unavailable"},
        "status": 2,
    },
}
UNAVAILABLE = "experiment_host_unavailable"
NOT_A_TIME = "ExperimentReadiness: schema violation (format)"
COLUMNS = {
    "first-prepare": (None, "start", "prepare"),
    "prepare": ("accepted", "check", "prepare"),
    "start": ("accepted", "check", "start"),
    "poll": ("running", "check", "poll"),
    "cancel": ("running", "stop", "cancel"),
}


def answered(world, column, answer):
    """Send the action whose call of that step gets `answer`; a later cancel succeeds."""
    status, action, step = COLUMNS[column]
    if status is not None:
        world.put(status)
    world.answers[step] = [answer]
    return world.send(action)


def expect(world, column, result, reason, *, cancels_start):
    """What the page's table gives for `reason` in that column."""
    if column == "first-prepare":
        assert outcome(result) == ("denied", [reason], None)
        assert world.job() is None and world.steps() == ["prepare"]
    elif column == "prepare":
        assert outcome(result) == ("denied", [reason], "canceled")
        assert world.steps() == ["prepare", "cancel"]
    elif column == "start":
        assert outcome(result) == ("denied", [reason], "canceled" if cancels_start else "running")
        assert world.steps() == ["prepare", "start", *(["cancel"] if cancels_start else [])]
    elif column == "poll":
        assert outcome(result) == ("denied", [reason], "running")
        assert world.steps() == ["poll"]
    else:
        assert outcome(result) == ("denied", [reason], "cancel_pending")
        assert world.steps() == ["cancel"]


@pytest.mark.parametrize("column", COLUMNS)
def test_a_refusal(world, column):
    result = answered(world, column, {"body": BUSY, "status": 2})
    expect(world, column, result, "runner_busy", cancels_start=True)


@pytest.mark.parametrize("column", COLUMNS)
@pytest.mark.parametrize("place", ["value", "key"])
def test_text_that_fails_the_credential_check(world, column, place):
    text = "password: synthetic"
    if COLUMNS[column][2] == "prepare":
        body = world.answers["prepare"][0]["body"]
        answer = {"body": body | ({"harness_id": text} if place == "value" else {text: 1})}
    else:
        answer = world.receipt("completed", True)
        if place == "value":
            preferred = world.experiment["candidate_plans"][0]["execution_plan_id"]
            answer["body"].update(preferred_plan_id=preferred, preference_reason=text)
        else:
            answer["body"]["candidates"][0]["acceptance_checks"] = {text: True}
    result = answered(world, column, answer)
    expect(world, column, result, "experiment_runner_text_refused", cancels_start=True)
    assert "synthetic" not in json.dumps(result)


@pytest.mark.parametrize("column", COLUMNS)
def test_an_answer_that_fails_its_layout_or_its_checks(world, column):
    if COLUMNS[column][2] == "prepare":
        result = answered(world, column, {"body": {}})
        reason = "ExperimentReadiness: schema violation (required)"
    else:
        result = answered(world, column, world.receipt("running", False, undeclared=1))
        reason = "experiment_receipt_invalid"
    expect(world, column, result, reason, cancels_start=False)


@pytest.mark.parametrize(
    ("column", "change", "reason"),
    [
        ("first-prepare", {"available_cpu": 2**53}, "integer exceeds portable exact range"),
        ("first-prepare", {"harness_id": "\ud800"}, "invalid Unicode scalar"),
        ("first-prepare", {"expires_at": "2099-13-01T00:00:00Z"}, NOT_A_TIME),
        ("prepare", {"expires_at": "2099-13-01T00:00:00Z"}, NOT_A_TIME),
        ("prepare", {"spend_bound_verified": False}, "experiment_spend_bound_unverified"),
        ("prepare", {"upper_cost_microusd": 600_001}, "experiment_cost_bound_increased"),
    ],
)
def test_the_reason_of_a_readiness_that_is_refused(world, column, change, reason):
    body = world.answers["prepare"][0]["body"] | change
    result = answered(world, column, {"body": body})
    expect(world, column, result, reason, cancels_start=False)


OTHER_TIMES = [
    "2099-01-00T24:00:00Z",
    "2099-01-01T24:00:00Z",
    "20990101T00Z",
    "2099-W01-1T00:00:00Z",
    "2099-01-01 00:00Z",
    "2099-01-01T00:00Z",
    "2099-01-01T00:00:00.Z",
    "2099-01-01T00:00:00,5Z",
    "2099-01-01T00:00:60Z",
    "2099-01-01T00:00:00Z\n",
]
TIMES = ["2099-01-01T00:00:00Z", "2099-01-01T00:00:00.5Z", "2099-12-31T23:59:59.123456789Z"]


@pytest.mark.parametrize("text", OTHER_TIMES)
def test_a_readiness_with_a_time_in_another_form(world, text):
    body = world.answers["prepare"][0]["body"] | {"expires_at": text}
    result = answered(world, "first-prepare", {"body": body})
    # The layout asks for a `Z` at the very end; every other text reaches the command's check.
    reason = NOT_A_TIME if text.endswith("Z") else "ExperimentReadiness: schema violation (pattern)"
    expect(world, "first-prepare", result, reason, cancels_start=False)


@pytest.mark.parametrize("text", TIMES)
def test_a_readiness_with_a_time_in_the_one_form(world, text):
    world.answers["prepare"][0]["body"]["expires_at"] = text
    assert outcome(world.send("start")) == ("recorded", [], "running")


@pytest.mark.parametrize("column", COLUMNS)
@pytest.mark.parametrize("kind", NO_ANSWER)
def test_no_answer(world, column, kind):
    result = answered(world, column, NO_ANSWER[kind])
    expect(world, column, result, UNAVAILABLE, cancels_start=False)


@pytest.mark.parametrize("column", ["first-prepare", "start"])
def test_an_answer_at_depth_64_is_read(world, column):
    result = answered(world, column, {"raw": nested(64)})
    (reason,) = result["reasons"]
    if column == "start":
        assert reason == "experiment_receipt_invalid"
    else:
        assert reason.startswith("ExperimentReadiness: schema violation (")


@pytest.mark.parametrize("column", ["start", "poll", "cancel"])
@pytest.mark.parametrize("character", ["x", "é", "\U0001f600"])
def test_a_receipt_too_large_for_the_answer_is_no_answer(world, column, character):
    written = len(json.dumps(character)) - 2
    preferred = world.experiment["candidate_plans"][0]["execution_plan_id"]

    def sized(count):
        text = character * count
        return world.receipt("completed", True, preferred_plan_id=preferred, preference_reason=text)

    result = answered(world, column, sized(989_999 // written))
    expect(world, column, result, UNAVAILABLE, cancels_start=False)
    if column == "cancel":
        world.answers["cancel"] = [sized(980_000 // written)]
        result = world.send("stop")
        assert outcome(result) == ("recorded", [], "canceled")
        assert 980_000 < len(json.dumps(result)) < 1_000_000


def test_a_program_that_is_refused_is_no_answer(world):
    world.put("running")
    world.local["runner"]["program"] = str(world.directory / "none" / "runner.exe")
    result = world.send("check")
    assert outcome(result) == ("denied", [UNAVAILABLE], "running")


@pytest.mark.parametrize("failure", [{"body": BUSY, "status": 2}, {"raw": ""}])
def test_a_refused_start_followed_by_a_failed_cancel_answers_the_start(world, failure):
    refusal = BUSY | {"reason": "runner_start_refused"}
    world.answers["start"] = [{"body": refusal, "status": 2}]
    world.answers["cancel"] = [failure, world.receipt("canceled", True)]
    result = world.send("start")
    assert outcome(result) == ("denied", ["runner_start_refused"], "cancel_pending")
    assert world.steps() == ["prepare", "prepare", "start", "cancel"]
    assert outcome(world.send("check")) == ("recorded", [], "canceled")


def test_a_failed_check_followed_by_a_failed_cancel_answers_the_cancel(world):
    world.put("running")
    world.local["permission"] = None
    world.answers["cancel"] = [{"body": BUSY, "status": 2}]
    assert outcome(world.send("check")) == ("denied", ["runner_busy"], "cancel_pending")


# What the next check cancels.


@pytest.mark.parametrize("status", ["accepted", "running"])
@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("deadline", "experiment_deadline_or_clock_invalid"),
        ("permission", "experiment_authority_changed"),
        ("switch", "experiment_settings_disabled"),
    ],
)
def test_the_next_check_asks_cancel(world, status, change, reason):
    late = {"admitted_at_ms": 1, "observed_at_ms": 1, "deadline_ms": 2}
    world.put(status, **(late if change == "deadline" else {}))
    if change == "permission":
        world.local["permission"]["total_spend_microusd"] -= 1
    elif change == "switch":
        world.local["settings"]["experiment_enabled"] = False
    result = world.send("check")
    assert outcome(result) == ("denied", [reason], "canceled")
    assert world.steps() == ["cancel"]


@pytest.mark.parametrize("status", ["accepted", "running", "completed", "incomplete"])
@pytest.mark.parametrize("action", ["check", "stop"])
def test_a_run_whose_comparison_is_gone(world, status, action):
    record = world.put(status)
    Application(world.store).delete_task(world.scope, record["task_id"])
    assert world.store.experiment_proposal(world.scope, world.identity) is None
    shown = world.send("show")
    assert outcome(shown) == ("recorded", [], "cancel_pending")
    world.answers["cancel"] = [world.receipt("completed", True)]
    result = world.send(action)
    assert outcome(result) == ("recorded", [], "canceled")
    assert result["record"]["receipt"] is None
    assert result["record"]["task_id"] == NIL_TASK_ID
    assert result["record"]["experiment_digest"] == NIL_EXPERIMENT_DIGEST
    assert [call["experiment"] for call in world.calls()] == [None]
    assert outcome(world.send(action)) == ("recorded", [], "canceled")
    assert world.steps() == ["cancel"]


@POSIX
def test_a_caller_that_ignores_the_end_of_its_children_gets_no_answer(world):
    """The exit status of a program is lost then, so none is started."""
    earlier = signal.signal(signal.SIGCHLD, signal.SIG_IGN)
    try:
        result = world.send("start")
    finally:
        signal.signal(signal.SIGCHLD, earlier)
    assert outcome(result) == ("denied", [UNAVAILABLE], None)
    assert not world.marker.exists() and world.job() is None


# Exits.


@pytest.fixture
def command(world, monkeypatch, capfd):
    """The command's `main` in this process, on the world's local file."""
    monkeypatch.setattr(
        application, "run_comparison", functools.partial(run_comparison, folder=world.folder)
    )

    def run(payload, *options, storage=None):
        world.write()
        monkeypatch.setattr(cli, "_STARTED", time.monotonic())
        monkeypatch.setattr(cli, "_input", lambda deadline: copy.deepcopy(payload))
        capfd.readouterr()
        code = cli.main(["--storage", str(storage or world.path), *options, "experiment-run"])
        output = capfd.readouterr()
        lines = output.out.splitlines()
        assert len(lines) == 1, output.out
        return code, json.loads(lines[0]), output.err

    return run


def test_exit_0_for_a_request_that_was_handled(world, command):
    code, body, errors = command(world.request("start"))
    assert (code, errors) == (0, "")
    assert body["status"] == "recorded" and body["record"] == world.job()["record"]
    world.answers["poll"] = [NO_ANSWER["depth-10000"]]
    code, body, errors = command(world.request("check"))
    assert (code, body["reasons"], errors) == (0, [UNAVAILABLE], "")


@pytest.mark.parametrize(
    "change",
    [
        {"action": "advance"},
        {"undeclared": 1},
        {"expected_command_version": 1.5},
        {"comparison_experiment_id": "password: synthetic"},
        {"undeclared": "conflict"},
    ],
)
def test_exit_2_for_a_request_in_another_form(world, command, change):
    assert command(world.request("start") | change) == (2, INVALID, "")
    assert not world.marker.exists()


def test_exit_2_for_an_empty_producer(world, command):
    payload = world.request("start", scope=world.scope | {"producer": ""})
    assert command(payload) == (2, INVALID, "")


def test_exit_2_for_arguments_in_another_form(world, command):
    assert command(world.request("show"), "--remaining-budget-ms", "0") == (2, INVALID, "")
    assert command(world.request("show"), "--remaining-budget-ms", "x") == (2, INVALID, "")
    assert command(world.request("show"), "--request-file", str(world.script)) == (2, INVALID, "")


def test_exit_2_for_a_store_of_a_later_version(world, command):
    with closing(sqlite3.connect(world.path)) as connection:
        connection.execute("PRAGMA user_version = 99")
    for action in (*ACTIONS, "show"):
        assert command(world.request(action)) == (2, INVALID, "")
    assert not world.marker.exists()


@pytest.mark.parametrize("step", ["prepare", "poll"])
def test_exit_4_when_the_budget_ends_during_a_call(world, command, step):
    if step == "poll":
        world.put("running")
    world.answers[step] = [{"raw": "", "sleep": 10}]
    started = time.monotonic()
    code, body, errors = command(
        world.request("start" if step == "prepare" else "check"), "--remaining-budget-ms", "1500"
    )
    assert time.monotonic() - started < 4
    assert (code, body) == (4, STORAGE_FAILURE)
    assert failure_class(errors) == "TimeoutError"
    assert world.steps() == [step]
    assert world.status() == (None if step == "prepare" else "running")


def test_exit_4_for_an_answer_that_is_too_large(world, command, monkeypatch):
    monkeypatch.setattr(cli, "MAX_OUTPUT_BYTES", 10)
    code, body, errors = command(world.request("show"))
    assert (code, body, failure_class(errors)) == (4, STORAGE_FAILURE, "OSError")


FAULTS = [ValueError, ContractError, RecursionError, AssertionError, KeyError, MemoryError]


@pytest.mark.parametrize("fault", [*FAULTS, SystemExit])
def test_exit_4_for_a_fault_after_a_runner_was_asked(world, command, monkeypatch, fault):
    def fail(self, *_):
        raise fault("conflict")

    monkeypatch.setattr(SQLiteStorage, "experiment_execution", fail)
    monkeypatch.setattr(
        Experiments,
        "execute",
        lambda self, _: (
            self.runner.prepare(world.experiment, 1),
            self.storage.experiment_execution({}, ""),
        ),
    )
    code, body, errors = command(world.request("check"))
    assert world.steps() == ["prepare"]
    assert (code, body, failure_class(errors)) == (4, STORAGE_FAILURE, "OSError")


@pytest.mark.parametrize("fault", [sqlite3.OperationalError, OSError, TimeoutError])
def test_exit_4_keeps_the_class_of_a_failed_store(world, command, monkeypatch, fault):
    monkeypatch.setattr(
        Experiments, "execute", lambda *_: (_ for _ in ()).throw(fault("synthetic"))
    )
    code, body, errors = command(world.request("check"))
    assert (code, body, failure_class(errors)) == (4, STORAGE_FAILURE, fault.__name__)


@pytest.mark.parametrize("fault", [AssertionError, KeyError, MemoryError, SystemExit])
def test_exit_4_for_any_other_fault_before_a_runner_was_asked(world, command, monkeypatch, fault):
    monkeypatch.setattr(
        Experiments, "execute", lambda *_: (_ for _ in ()).throw(fault("synthetic"))
    )
    code, body, errors = command(world.request("check"))
    assert (code, body, failure_class(errors)) == (4, STORAGE_FAILURE, fault.__name__)
    assert not world.marker.exists()


def test_exit_4_for_an_interrupt_during_a_call(world, command, monkeypatch):
    from jevdrill.integrations import runner_process

    exchange = runner_process._exchange

    def interrupted(*arguments):
        signal.raise_signal(signal.SIGINT)
        return exchange(*arguments)

    earlier = signal.signal(signal.SIGINT, signal.default_int_handler)
    monkeypatch.setattr(runner_process, "_exchange", interrupted)
    try:
        assert command(world.request("start")) == (4, CANCELED, "")
    finally:
        signal.signal(signal.SIGINT, earlier)
    assert world.steps() == ["prepare"] and world.job() is None


@pytest.mark.parametrize("kind", ["result", "invalid", "arguments", "failure"])
def test_an_answer_that_cannot_be_written_is_exit_4_and_nothing_more(world, kind):
    """Run as a process. `show` reads no local file, so none is needed here."""
    storage = world.path
    if kind == "failure":
        storage = world.directory / "store"
    refused = ["x"] if kind == "arguments" else []
    payload = {} if kind == "invalid" else world.request("show")
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "jevdrill.cli", "--storage", str(storage)]
            + ["experiment-run", *refused],
            input=json.dumps(payload).encode(),
            stdout=writer,
            stderr=subprocess.PIPE,
            cwd=world.directory,
            timeout=30,
            check=False,
        )
    finally:
        os.close(writer)
    assert (result.returncode, result.stderr) == (4, b"")


@pytest.mark.parametrize(
    "arguments",
    [
        ["inspect", "--decision-id", "experiment-run"],
        ["route", "experiment-run"],
        ["--storage", "experiment-run"],
        ["--remaining-budget-ms", "x", "experiment-run"],
    ],
    ids=" ".join,
)
def test_a_refused_call_that_is_not_the_commands_is_answered_as_before(monkeypatch, arguments):
    """The stream has no file descriptor, so only `print` can write to it."""
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    assert cli.main(arguments) == 2
    assert output.getvalue() == (
        '{"schema_version": "1", "status": "invalid", "code": "invalid_input"}\n'
    )


@pytest.mark.parametrize(
    "arguments",
    [["experiment-run", "x"], ["--no-such-option", "experiment-run"]],
    ids=" ".join,
)
def test_a_refused_call_of_the_command_is_answered_by_the_command(monkeypatch, arguments):
    """The command writes to the file descriptor, and this stream has none."""
    output = io.StringIO()
    monkeypatch.setattr(sys, "stdout", output)
    assert cli.main(arguments) == 4
    assert output.getvalue() == ""


def test_without_standard_output_the_exit_is_4(world, command, monkeypatch, capfd):
    world.write()
    monkeypatch.setattr(cli, "_STARTED", time.monotonic())
    monkeypatch.setattr(cli, "_input", lambda deadline: world.request("show"))
    capfd.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(cli, "sys", SimpleNamespace(stdout=None, stderr=sys.stderr, platform="none"))
        code = cli.main(["--storage", str(world.path), "experiment-run"])
    output = capfd.readouterr()
    assert (code, output.out, output.err) == (4, "", "")


def test_show_as_the_installed_module(world):
    record = world.put("running")
    result = subprocess.run(
        [sys.executable, "-m", "jevdrill.cli", "--storage", str(world.path), "experiment-run"],
        input=json.dumps(world.request("show")),
        text=True,
        capture_output=True,
        cwd=world.directory,
        timeout=30,
        check=False,
    )
    assert (result.returncode, result.stderr) == (0, "")
    assert json.loads(result.stdout) == {
        "schema_version": "1",
        "command_version": EXPERIMENT_RUN_VERSION,
        "status": "recorded",
        "reasons": [],
        "record": record,
    }
