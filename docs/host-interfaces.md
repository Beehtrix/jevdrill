# HOST interfaces

This page describes the host integration at Consiliency/agent-harness source commit `99259486185ef57ca20acecfea20135fbdc42ba2` (in-tree version 0.7.48), the commit [`evidence/HOST/adapter-handoff.json`](../evidence/HOST/adapter-handoff.json) pins. It draws on [`jevdrill_adapter.py`](https://github.com/Consiliency/agent-harness/blob/99259486185ef57ca20acecfea20135fbdc42ba2/phase-loop-runtime/src/phase_loop_runtime/jevdrill_adapter.py) and [`jevdrill_queue.py`](https://github.com/Consiliency/agent-harness/blob/99259486185ef57ca20acecfea20135fbdc42ba2/phase-loop-runtime/src/phase_loop_runtime/jevdrill_queue.py); that repository's [`docs/jevdrill-integration.md`](https://github.com/Consiliency/agent-harness/blob/99259486185ef57ca20acecfea20135fbdc42ba2/docs/jevdrill-integration.md) also describes the explicit-reports hook. It describes code at that commit, not behaviour a run has shown; a sentence that states what a run recorded names the receipt. It is a summary: it does not list every refusal or failure path, and the code at that commit is the authority.

## Commands

`JevDrillTransport.call` spawns the JEV Drill CLI at most once per call. Before the spawn it checks the request against its schema, the 1,000,000-byte limit and the deadline, any of which can refuse the call; after the CLI exits it validates the response.

| Command | Request | Response |
| --- | --- | --- |
| `discover` | `DiscoveryInputs` | `DiscoveryResult` |
| `route` | `RouteInputs`, or `DiscoveryRouteInputs` when `schema_version` is `"2"` | `RoutingDecision` |
| `inspect-discovery` | `DiscoveryInspectRequest` | `DiscoveryResult`, or exactly `{"schema_version": "1", "status": "not_found"}` |
| `delete-discovery` | `DiscoveryDeleteRequest` | exactly `{"schema_version": "1", "status": "deleted", "work_objective_id": …}` |
| `report` | `ReportRequest` | `ReportAcknowledgment` |
| `notices` | `NoticeRequest` | `NoticeInbox` |
| `delete` | `DeleteRequest` | exactly `{"schema_version": "1", "status": "deleted", "task_id": …}` |

The schemas are in [`schemas/`](../schemas/); the host integration carries copies, which the collector compares with jevdrill's files.

- `discover`, `route`, `report` and `notices` send the request on standard input; `inspect-discovery`, `delete-discovery` and `delete` give it as command-line arguments. `inspect-discovery` refuses a replay request.
- A request and a response are each limited to 1,000,000 bytes. Standard error is discarded. When the command answers `storage_failure` it writes one line there, `jevdrill: <exception class> after <n> ms`, with the time counted from the command's own start; the line holds no path, key or message text. For a store file that has a second hard-link name the class is `StoreHasSecondName` (`test_the_error_line_names_a_second_name` in `tests/cli/test_store_second_name.py`, through `delete`). For a symbolic link to the store beside which a separate SQLite log stands it is `StoreLogBesideLink` (`test_the_error_line_names_a_log_beside_a_link`, in the same file).
- Output over the limit, or a stream that did not finish in time, is refused whatever the exit code; only after exit code 0 or 3 is the response examined, and it can still be refused: invalid JSON, a duplicate key, a `NaN`, `Infinity` or `-Infinity` constant, a response outside its contract, or an expired deadline. After validation, exit code 3 raises unless the command is `report` and the acknowledgment's status is `conflict`. Any other exit code, or a failed write of the request, raises.
- Every command but `delete` is given `--remaining-budget-ms` (below).

## The 5-second allowance

A call's deadline is 5 seconds after the `started_at` it is given, or after the call begins when it is given none. The transport refuses an expired allowance before the spawn and raises `TimeoutError` on deadline expiry. Cleanup kills any still-running child and can extend past the deadline. Calls given one `started_at` share one allowance:

| Logical operation | Calls that share one allowance |
| --- | --- |
| Discovery (`discover_objective`) | `notices`, `discover` |
| Routing a task (`prepare`) | `notices`; for a task linked to a discovery, `inspect-discovery`; `route` |
| Delivering one queued report (`flush`) | `notices`, `report` |
| Deleting an objective (`delete_objective`) | `notices`, `delete-discovery` |

At launch, a linked task's `inspect-discovery` recheck has an allowance of its own, and so does `delete` for a task. For discovery and routing, the allowance starts before the objective lifecycle lock is taken, so time spent waiting for that lock counts against it. The wait for the lock is itself bounded at 5 seconds. The hosted run publishes no measurement of the full allowance.

**The spawn reserve.** `--remaining-budget-ms` is the allowance left when the command line is built, less 250 ms; if nothing remains, the call is refused before the spawn. The child measures its budget from its own start; the transport keeps its original deadline, and when the call outlives it, kills the child and waits for it to exit. **Limit:** if the child takes longer than 250 ms to start, it is told it has more time than it has; the transport's deadline still ends the call.

## Notices

Before each `discover`, each `route`, each `delete-discovery` and each queued report's delivery, the adapter calls `notices` for the project, workspace and producer, with operation `report` for a report and `route` otherwise. It hands each notice to the host's `notice_sink` callback, during a delivery only after the queue's transaction ends. If the sink raises, the adapter records a `notice_delivery_failed` warning and goes on. A failed `notices` call raises before the command it precedes is called: no `discover`, `route` or `delete-discovery` call follows, and in a delivery the report is not sent and the delivery rules below apply. In an objective deletion the local tombstone is written by then.

The same sink receives the adapter's own notices:

- **Disconnects.** A call outside a delivery that fails with `OSError` or `TimeoutError` gains `resolution_advice`, and the sink receives a `disconnected` notice for `route` carrying it. A delivery that fails that way and is retried sends one for `report`. `delete-discovery` and `delete` are called on the transport directly and carry no advice.
- **The queue's dispositions:** a report that was not queued, the disposition counts after a delivery, an invalid usage receipt and a failed delivery.

## The queue

`ReportQueue` is one SQLite file, and each adapter opens one. For a routed launch the adapter offers the run's lifecycle and usage reports to the queue, and enqueue can refuse them (below); a launch that was not routed makes no report.

- **Limits:** 16 MiB of stored reports, 10,000 reports, 1 MiB per report, and seven days' retention. `sanitize_report` refuses a report over the transport's 1,000,000-byte limit, with a `ValueError`, before it is stored, so through the adapter no report reaches the queue's 1 MiB limit. A report seven days old or older is removed and counted when a queue operation (enqueue, delivery or a status read) runs and its transaction commits, not on a timer.
- **File:** on Linux and macOS it is created with mode 0600 in a directory created with mode 0700; on Windows the code opens it, whenever it creates the queue or opens a transaction, through a private bound directory, with a persistent journal. The host integration's tests of its Windows storage module, `tests/test_windows_storage.py` at that commit, are not among the companion's tests, and no receipt holds their outcome.
- **Before any write,** each report goes through the adapter's `sanitize_report`.
- **Enqueue** returns `queued`, `duplicate` (same event, same content), `conflict` (same event, different content), `deleted` (the task has a tombstone) or `overflow`. Conflicts, deletions, overflows and expiries are counted. Enqueue can also raise.
- **Delivery** takes the oldest pending report whose retry time has come. A delivery removes the report only when the acknowledgment names the same event, has status `accepted` or `duplicate`, and has `durable` true. An acknowledgment that names the same event with status `conflict` or `rejected` and `durable` false marks the report and is counted. Any other acknowledgment, or an `OSError`, `TimeoutError` or `ValueError` from the call, schedules a retry after min(300, 2^min(attempts, 9)) seconds; any other exception, such as a response that fails its schema, leaves the queue unchanged and propagates. Expiry and task deletion also remove reports.
- **`flush`** attempts at most one delivery per call, of the oldest eligible report, which need not be the current run's. The routed launch path calls it once, after offering the run's terminal, usage and any deactivation reports; if an exception escapes that step before it, `flush` is not called; an invalid usage receipt is handled inside the step and does not stop it.
- **Deletion:** deleting a task writes a tombstone and removes the task's queued reports, before JEV Drill is called. Deleting an objective writes an objective tombstone and removes its discovery bindings, before JEV Drill is called; task-binding rows stay.
- **Corruption:** a failed integrity check or a corrupt database writes a marker file, and the marker blocks every later use of the queue. Nothing in the module removes it.

## Explicit reports

A host can add its own reports to a routed run's stream, through the adapter's sanitizer and queue.

- **The run's id.** During a run, `active_execution_run_ids(task_id)` returns a snapshot of that task's retained active run ids. A run leaves that set when its executor returns, before its terminal, usage and deactivation reports are offered. After `launch` returns, the id is `LaunchResult.jevdrill_execution_run["execution_run_id"]`.
- **The handle.** The adapter keeps the handles of its 256 most recently launched runs in memory; they do not survive a restart. The three methods below raise `KeyError` for a run it does not hold.
- **`run_event_identity(execution_run_id)`** returns `task_id`, `routing_decision_id`, `execution_run_id`, `source_id` (hashed before storage), and `next_source_sequence`.
- **`enqueue_run_event(execution_run_id, payload)`** assigns the envelope, the event id, `source_id` and the next `source_sequence`, and enqueues under the same lock as the adapter's lifecycle reports, so on one run its reports and the adapter's enter the queue in sequence order. It raises `ValueError` for a lifecycle payload or one that is not a `dict`; a payload the report schema refuses also raises. It returns the queue's disposition, as under "Enqueue" above. A storage error propagates to the caller after the sequence number is spent; the report may have been stored all the same, and may be delivered.
- **`run_report_counts(execution_run_id)`** returns the run's `queued` count and its `losses` by disposition, as returned at enqueue. A raised exception changes neither.
- **`queue.status()`** counts later losses (expiry, a delivered `conflict` or `rejected`) for the whole queue, not by run. Delivery can be out of order: a report waiting for a retry can be delivered after a later one.

## The companion's environment

- **Sync:** `uv sync --project .host/companion/phase-loop-runtime --group test --extra visual --locked --python 3.12`, in `host.yml`. The host integration's own workflow at that commit uses the same options.
- **Python:** the receipts of [run 46588521013](https://github.com/Consiliency/jevdrill/actions/runs/46588521013) record JEV Drill on 3.14.10 on all three platforms, and the host integration on 3.12.16 on Linux and 3.12.10 on macOS and Windows.
- **The interpreter** reaches the collector as `JEVDRILL_AGENT_HARNESS_PYTHON`, and the collector refuses to collect without it.
- **Variables (the HOST verifier's test configuration):** the host integration's test command is given only these. `PATH`, `LANG`, `LC_ALL`, `LC_CTYPE`, `TMPDIR`, `TEMP`, `TMP`, `SYSTEMROOT`, `SystemRoot`, `WINDIR`, `COMSPEC` and `PATHEXT`, where set. `HOME` and `USERPROFILE`, pointing at an empty temporary home. `NO_PROXY` and `no_proxy`, set to `127.0.0.1,localhost`. `PYTHONPATH`, the checkout's `src` and `tests`. `JEVDRILL_TEST_CLI` and `JEVDRILL_TEST_PYTHON`, the installed JEV Drill command and its Python. `PHASE_LOOP_TDD_EXPECT_SCHED=1`.
- **Command (the HOST verifier's test configuration):** pytest with `-m "not dotfiles_integration"` over the ten test files `COMPANION_FILES` names in `scripts/verify_host_phase.py` on Linux. On macOS and Windows, `test_jevdrill_input.py`, `test_jevdrill_usage.py` and `test_jevdrill_diagnostics.py` are left out. The receipts of run 46588521013 record this command on each platform.

## Dry runs

- A decision made for a dry-run request carries a diagnostic with the code `dry_run_decision`. The learning-observation builder skips any decision that carries it; a test checks this in the store that took the decision and in a fresh store after an export and an import. The adapter at that commit sends no dry-run route.
- A cached decision is reused only for a request of the same mode. The cache lookup returns the lowest-numbered matching decision, so a dry-run request whose lowest-numbered cached decision predates the diagnostic is decided afresh each time.
- A dry run decided before the diagnostic existed is not excluded.
- An import does not detect a bundle that misstates a decision's mode: a dry run whose diagnostic was removed is counted, and a real decision given the diagnostic is not.
- Analysis evidence saved before the diagnostic existed, and any policy promoted on it, keeps its counts until it is replaced.

## Limits the plan states

- **A decline is not visible to learning.** When the host declines a recommendation, no routed run starts, and learning sees a host preference only as a choice among runs that happened.
- **Usage capture is exercised on Linux only.** The usage, input and diagnostics test files run only in the Linux command.
- **The deselected tests are not exercised.** The marker deselects the 53 tests of `PhaseLoopLauncherTest` in `test_phase_loop_launcher.py` (launcher skill and adoption bundle building, and the execute path that resolves a dotfiles skill source and profile overlay) and `test_acceptance_verdicts_reach_the_observer_reduction_blocker_reports_nothing` in `test_host_integration_runner.py`.
