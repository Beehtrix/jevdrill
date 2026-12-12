# EXPERIMENT host interfaces

This page says what the `experiment` and `experiment-execution` commands of the installed `jevdrill` command line do on `main`, as a host is given them. It states what exists and adds nothing. Each statement names the test, the vector (a row of the contract fixtures, below) or the code that carries it; where only the code carries it, the statement says "read in the code". It is a summary, and the code is the authority. It does not show that any host has read this page or can meet it. The command table of [`docs/host-interfaces.md`](host-interfaces.md) lists neither command.

Two test files are named often. "The host test" is [`tests/cli/test_experiment_host_contract.py`](../tests/cli/test_experiment_host_contract.py). "The stand-in test" is [`tests/cli/test_experiment_stand_in.py`](../tests/cli/test_experiment_stand_in.py). Both start the installed `jevdrill` script as a process, and the unit workflow runs both on Linux, macOS and Windows. A test said to run "in its own process" calls the code directly and starts no command.

## The two commands

| Command | Request | Response | Actions |
| --- | --- | --- | --- |
| `experiment` | `ExperimentRequest` | `ExperimentResult` | `propose`, `inspect`, `cancel` |
| `experiment-execution` | `ExperimentExecutionRequest` | `ExperimentExecutionResult` | `admit`, `inspect`, `advance`, `cancel` |

- **Schemas.** The four are in [`schemas/`](../schemas/), generated from `baml_src/contracts.baml`, and each has `schema_version` `"1"`. [`tests/contracts/experiment-schema-digests.json`](../tests/contracts/experiment-schema-digests.json) lists the sha256 of each of the eight schema files whose name holds `Experiment`, and `tests/contracts/test_experiment_schema_digests.py` fails when a schema file and the list differ. Nothing shows that a host holds or checks those digests.
- **Vectors.** [`tests/contracts/fixtures/experiment.json`](../tests/contracts/fixtures/experiment.json) holds accepted and refused rows of the four contracts. In a row, `accepted` is what the contract does with the payload. It is not what a command does.
- **`experiment`** records, lists and cancels proposals of a comparison. Every answer has `execution_authorized` false (`Experiments._ranked` in `src/jevdrill/experiments.py`; the contract allows no other value; `test_real_cli_lists_experiments_without_enabling_execution` in `tests/cli/test_experiments.py`).
- **`experiment-execution`** reads and changes the stored record of a run. Through the installed command it admits no run and runs none ("No provider through these two commands", below).
- **Not messages of either command:** `ExperimentAuthorization` and `ExperimentReadiness`. They are what an authority and a runner return to a Python program that attaches them (`Experiments._authorization`, `Experiments._readiness`). An `ExperimentHostReceipt` is what such a runner returns; a stored one is printed inside a record.
- **The command's own rules, beyond the contract** (read in the code, `Experiments._checked`). A `propose` carries a proposal and names no experiment; its experiment has `experiment_state` `proposed`, `authorization_revision` null and `host_accepted` false; its two ranks, `uncertainty_rank` and `benefit_rank`, are whole numbers written as integers, and so is its cost, `estimated_cost_microusd`, when it is not null. A `cancel` names an experiment, an `inspect` names none, and neither carries a proposal. A request that breaks one of these gets exit 2. The contract accepts some such requests, so a vector cannot show these rules. The rules on the state, the authorization revision, `host_accepted` and whole numbers are tested in the code's own process (`test_proposal_cannot_self_authorize` and `test_a_rank_or_cost_written_as_a_float_is_refused_and_nothing_stored` in `tests/application/test_experiments.py`).

## How a request is sent

- **The request** is one JSON object on standard input: UTF-8, at most 1,000,000 bytes, no key given twice. Anything else gets exit 2 (`_input` in `src/jevdrill/cli.py`; five inputs in the stand-in test, `test_input_that_is_not_one_object_exits_2_as_the_installed_command_does`).
- **The answer** is one line of JSON on standard output. The host test requires one line from every start of the command. An answer over 1,000,000 bytes is not printed and the command exits 4 (read in the code).
- **Two options** come before the command's name: `--storage PATH` and `--remaining-budget-ms N`. `--request-file` with either of these two commands gets exit 2 (read in the code).
- **`--storage`** names the store, one SQLite file. Without it the command uses `jevdrill/route.sqlite3` under the user's data folder for the platform (`_default_storage`). The command creates the folder and the file when they are absent (read in the code, `open_application` and `SQLiteStorage.__init__`). A store that cannot be opened gets exit 4 (`test_a_store_that_cannot_be_opened_is_exit_4`, both commands).

## The one time budget

- **One budget for every command** of the command line: `--remaining-budget-ms`, 5000 when it is not given, and never more than 5000. A larger value is read as 5000 (read in the code, `main` in `src/jevdrill/cli.py`). No command has a budget of its own.
- **It is counted from the command's own start,** not from the moment the host started the process (read in the code: the timer is set when the command's module is loaded, before its other imports).
- **A value that is not a whole number above zero** gets exit 2 before a request is read (read in the code).
- **Where it is checked** (read in the code): while standard input is read; before the store is opened; each time the store is opened for a read or a write; while a statement of the store runs; before a write is committed; and once more after the request has been carried out, before the answer is printed. The store holds the deadline. `Experiments`, the code that carries out these two commands, is not given it.
- **So a budget that runs out after the write gives exit 4, and the write stays.** `test_an_advance_whose_budget_runs_out_after_the_write_in_this_process` shows it for an `advance`, with the command's `main` called in the test's process and a stand-in clock. Exit 4 does not say that nothing was written. A budget that runs out while a statement of a write runs, or before the write is committed, undoes that write (read in the code). The command then exits 4, unless it refuses the request before it next checks the budget: an `experiment` request refused there keeps the refusal's own exit, 2 or 3, and its write is undone all the same. So exit 4 does not say that something was written either.
- **A budget of one millisecond** gets exit 4, names `TimeoutError` on standard error and writes nothing (`test_a_time_budget_that_has_run_out_is_exit_4_and_nothing_is_written`, both commands).
- No test here shows how long either command takes.

## Exit codes

The entry function returns 0, 2, 3 or 4 (read in the code). The printed status is the answer; the exit code is the coarser signal ([`docs/contract-decisions.md`](contract-decisions.md): "JSON status is authoritative").

| Exit | Printed | When |
| --- | --- | --- |
| 0 | The command's response | A request that was handled. That includes `duplicate`, `not_found` and `denied`: exit 0 does not say that anything was done, and `denied` does not say that nothing was written (the `advance` row, below) |
| 2 | `{"schema_version": "1", "status": "invalid", "code": "invalid_input"}` | Arguments in another form. Input that is not one object. A request the contract refuses, or that breaks the command's own rules. A proposal for a task the store does not hold. A proposal equal to a canceled one, under a new key |
| 3 | `{"schema_version": "1", "status": "conflict", "durable": false}` | `experiment` only: a key used again with another body, or a new key with the same experiment id and another comparison |
| 4 | `{"schema_version": "1", "status": "storage_failure", "code": "infrastructure_failure"}` | The store cannot be opened or fails. The budget has run out. The answer is over 1,000,000 bytes. An interrupt also exits 4, with another body (below). A write made before the exit may stay ("The one time budget", above) |

- **The exit 3 body is not an `ExperimentResult`.** That contract has no `conflict` status, so the body does not pass the command's response schema. It is the general body the command line prints for every command (read in the code). The bodies printed with exit 2 and exit 4 are not the command's response either: neither response contract has the status `invalid` or `storage_failure`, and an interrupt's body has none of the other fields that both contracts require (`baml_src/contracts.baml`). `test_a_proposal_sent_again_with_its_key_and_what_a_changed_one_gets` requires the body and that the list is then as it was.
- **`experiment-execution` has no exit 3 that the code shows.** A refused admission is the status `denied` with its reasons, and exit 0. So is `experiment_concurrent_update` (`test_an_advance_with_another_write_between_in_this_process`).
- **On exit 4** the command writes one line on standard error, `jevdrill: <exception class> after <n> ms`, with no path, key or message text (read in the code; the host test reads the class). An interrupt prints `{"schema_version": "1", "status": "canceled"}` and also exits 4 (read in the code).
- **Tests of exit 2:** an unknown action (`test_an_execution_request_with_an_unknown_action_is_exit_2`); five refused rows of the vectors, in the stand-in test; a proposal sent to a store that holds nothing, in the stand-in test; a proposal equal to a canceled one (`test_a_cancel_sent_again_and_a_proposal_after_it`).

## What a repeated request gets

### `experiment`

The request carries an `idempotency_key`. For a `propose` and a `cancel` the store keeps the key with a digest of the request, by scope and producer (read in the code, `_experiment_queue` in `src/jevdrill/storage.py`). Two proposals are the same comparison when they are equal once the experiment id, the experiment's task id, each plan's id and the task id of each guidance row are left out, and each key of `assignment_probabilities`, which is a plan's id, is replaced by that plan's place in the list of plans (read in the code, the same function).

| Request | What it gets | Carried by |
| --- | --- | --- |
| `inspect`, any key | Always `listed`, with the list as it is now. Its key is not looked up and not kept | `test_a_read_stores_no_request_row`, `test_a_read_under_a_key_already_used_answers_listed` in `tests/application/test_experiment_reads.py`, in its own process |
| `propose`, sent again with its key and its body | `duplicate`. Nothing is written | The host test, `test_a_proposal_sent_again_with_its_key_and_what_a_changed_one_gets` |
| `propose`, its key with another body | Exit 3. The list is as it was | The same test |
| `propose`, a new key, the same experiment id, another comparison | Exit 3. The list is as it was | The same test |
| `propose`, a new key, an equal comparison from another task | `duplicate`, and the count rises by one for a task not counted before | The count by `test_queue_survives_restart_deduplicates_and_counts_distinct_tasks` in `tests/application/test_experiments.py`, in its own process. The status `duplicate` is read in the code (`_experiment_queue`) |
| `cancel`, sent again with its key | `duplicate`. Nothing is done | The host test, `test_a_cancel_sent_again_and_a_proposal_after_it` |
| `cancel`, a new key | `canceled` again | The same test |
| `cancel` of an experiment the store does not hold | `not_found`. The key is kept all the same | The stand-in test, on a store that holds nothing; the kept key by `test_a_cancel_that_names_an_unknown_experiment_still_stores_its_row`, in its own process |
| `propose` equal to a canceled one | Under a new key, exit 2. Under its first key, `duplicate` | The host test, `test_a_cancel_sent_again_and_a_proposal_after_it` |

### `experiment-execution`

The request carries no key. The record is found by the scope and the `comparison_experiment_id`, and no other field of the request is compared with what is stored (read in the code, `Experiments.execute`).

| Request | What it gets through the installed command | Carried by |
| --- | --- | --- |
| `inspect` | The stored record as `recorded`, or `not_found`. It writes nothing | The host test |
| `admit`, no proposal stored | `not_found` | `test_an_admission_through_the_command_has_no_authority` |
| `admit`, a proposal stored and no run | `denied`, and nothing is stored. Where neither of two earlier checks refuses, the reason is `experiment_authority_unavailable` alone, each time it is sent. The two earlier checks refuse with a reason of their own: `experiment_not_proposed`, for a proposal that is not `proposed`, and `experiment_recovery_authority_unreconciled` (read in the code, `Experiments.execute`) | The same test, for a proposal that is `proposed` |
| `admit`, a run stored | The stored record as `recorded`, unchanged. An `admit` that asks for a background run where the stored one did not gets the same record, and no refusal says so | `test_an_admission_and_an_inspection_of_a_run_another_process_admitted` |
| `advance` or `cancel`, no run stored | `not_found` | `test_an_admission_through_the_command_has_no_authority` |
| `advance` or `cancel`, a run that is `accepted` or `running` | **The record is changed.** The answer is `denied` with `experiment_runner_unavailable` alone, and the record is written as `cancel_pending`. Sent again, it gets the same answer and only the time observed changes | `test_an_advance_or_a_cancel_of_a_run_another_process_admitted`, four cases; Consiliency/jevdrill#273 |
| `advance` or `cancel`, a run that is `canceled` | The stored record as `recorded`, unchanged | The same test, its last step |

**The `advance` row is the one to read twice.** An `advance` sent through the installed command to a run that a Python program admitted does not look at the run and report. It marks the run to be canceled.

- The command has no authority and no runner. The check of authority fails, the record is set to `cancel_pending` and written, and the answer then names the missing runner alone. The answer does not say which check refused (read in the code, `Experiments._advance`).
- No runner's cancel is called in that process. The record waits for a process that has a runner. In the host test, the next call of the process that admitted the run cancels at its stand-in runner, and the record is then `canceled`.
- Where another write comes between the command's read of the record and its own write, the answer is `denied` with `experiment_concurrent_update` alone, and the record is as the other writer left it (`test_an_advance_with_another_write_between_in_this_process`, with a stand-in for the other writer).
- Not tested: an `advance` after the run's deadline, or after the task's deletion. Nothing here says whether this behaviour is kept.

**In a Python program that has an authority and a runner,** an `admit` sent again returns the stored record, and an `advance` sent again does not start the run a second time (`test_admission_reserves_whole_run_without_dispatch_and_retries_reuse` and `test_lost_ack_restart_polls_without_redispatch` in `tests/experiments/test_execution.py`, in their own process, with a stand-in runner). A `cancel` of a run that is `completed` or `incomplete` leaves the run and its receipt as they are (`test_cancel_leaves_a_finished_execution_and_its_receipt` in `tests/experiments/test_cancel_terminal.py`, in its own process).

## Cancel, a task's deletion and an opt-out

- **`experiment` `cancel`** sets the proposal's state to `canceled`, and the list then shows it so (the host test). The proposal is not removed. A run of that experiment that has not finished is set to `cancel_pending`, and a finished run keeps its receipt (read in the code, `_cancel_experiment` in `src/jevdrill/storage.py`; the finished run by `test_cancel_leaves_a_finished_execution_and_its_receipt`, in its own process). No test sends a `cancel` of a proposal that has a run through the installed command.
- **`experiment-execution` `cancel`** sets a run that has not finished to `cancel_pending` and then goes on as an `advance` does. Through the installed command no runner is called, so the run stays `cancel_pending` (the row above). A run becomes `canceled` only when a runner returns a receipt with `cleanup_verified` true (read in the code, `Experiments._receipt` in `src/jevdrill/experiments.py`, which `Experiments._advance` calls).
- **A task's deletion.** There is no command that deletes an experiment. The `delete` command of [`docs/host-interfaces.md`](host-interfaces.md) deletes a task, and with it every proposal that the task proposed or was counted toward, with its counts, the stored requests that name it and its lineage (read in the code, `src/jevdrill/storage.py`). In the host test a run of the deleted task's proposal, `accepted` or `running`, is left as `cancel_pending`, with no receipt and none of the experiment's content, and `experiment` then lists nothing (`test_an_inspection_after_the_tasks_deletion`). The run's record itself is not removed. No runner is reached by the installed command: what a runner in another process holds stays until that process next advances or cancels the run ([`docs/experiment-interfaces.md`](experiment-interfaces.md)).
- **An opt-out.** Neither command has an opt-out action. An opt-out from learning arrives another way: a route, a learning context with analysis off, or an import. When the task that first proposed a comparison opts out, the proposal, every task's count for it and the stored requests that name it are removed, and a request sent again under an earlier key is answered as a new one. A run already admitted is not canceled by the opt-out: one that has not finished is stopped when it is next advanced. [`docs/experiment-interfaces.md`](experiment-interfaces.md) states this, and `tests/experiments/test_opt_out_withdrawal.py` tests it in its own process. No test sends an opt-out and then one of these two commands through the installed command.

## No retention period for experiment rows

- **The store sets no period.** Proposals, their counts, the stored requests with their keys, and run records have no rule that removes them after a time. The time rules of `src/jevdrill/maintenance.py` apply to kept task text, output and context, and that file does not name an experiment table (read in the code; no test asserts that a period is absent).
- **What removes a row:** a task's deletion and an opt-out, as above. A `cancel` removes none. No statement in `src/jevdrill/storage.py` deletes a run's record (read in the code).
- **Not the same thing:** `DevelopmentRunner` keeps its runs in a file of its own. Once 30 days have passed since a finished run's deadline it removes that run's experiment, frozen case, model profiles and outputs from the file, and the run's record and each candidate's result stay ([`docs/experiment-interfaces.md`](experiment-interfaces.md)). That file is not the store, and the installed command does not open it.

## No provider through these two commands

- **The installed command opens the store and attaches nothing else:** no authority, no runner and no settings (read in the code, `open_application` in `src/jevdrill/application.py`; `test_default_has_no_authority_or_runner` in `tests/experiments/test_execution.py` for the same defaults, in its own process).
- **So, by reading,** neither command reaches a runner, a container or a provider. An `admit` asks readiness of no runner: it gets `not_found`, a `denied` that comes before readiness, or the stored record (the table above). An `advance` or a `cancel` calls no runner: it gets `not_found`, the stored record, or a `denied` with `experiment_runner_unavailable` or with `experiment_concurrent_update` (the table above and the list under it).
- **What the tests saw.** In every start of the installed script made by the two test files, one interpreter ran and the test's look wrote no event of a process start or a connection. The look is a Python audit hook. What it cannot see is listed at the head of the host test: among other things, anything done by code that is not Python.
- **Where a runner calls a provider.** `src/` holds one runner, `DevelopmentRunner` (`src/jevdrill/integrations/development.py`), and it calls a provider when it runs a comparison's candidates. No file under `src/` builds a `DevelopmentRunner`; two scripts under `scripts/` and the tests do (read in the code). Where one is attached, it is attached to an `Experiments` object that the program builds itself (`run_authorized_study` in `scripts/verify_discovery_calibration.py`, and the fixture `development` in `tests/experiments/test_development.py`). `Application` takes an experiment authority, an experiment runner and experiment settings (its parameters `experiment_authority`, `experiment_runner` and `experiment_settings`), and no call under `src/`, `scripts/` or `tests/` passes it any of the three. One test helper builds an `Application` and then sets its `experiments` to such an object (`attached` in `tests/experiments/test_deleted_run_reach.py`) (read in the code). As the tree stands neither script can call a provider: `scripts/verify_development_runtime.py` gives its runner a credential callback that returns nothing and an `authorize` that always refuses, and `run_authorized_study` raises before it builds its runner, because `trusted_authority` in the same file accepts no authority (read in the code). `DevelopmentRunner` takes a credential callback and a base URL, which is `https://api.openai.com/v1` when none is given.
- **In its `immediate` mode,** `start` runs the candidates in the same call, and the provider is called from the Python program's own process. That call is made outside the container. The container is started with no network and runs generated code only (read in the code, `DevelopmentRunner.start` and `_complete`, and `src/jevdrill/integrations/experiments.py`). In its `deferred` mode, `start` records the run and runs nothing in that call.
- The tests of that runner in `tests/experiments/test_development.py` use a listener on 127.0.0.1 in place of a provider.
- **Outside these two commands.** The installed `route` and `discover` commands are not described on this page, and they can reach a provider. When it is given no judgment port, `Application` builds a `JevAdapter` in `route` and a `DiscoveryJevAdapter` in `discover` (`src/jevdrill/integrations/jev.py`). The installed command gives it none. So those two commands can reach the adapters when the request's judgment policy and constraints allow it, and each adapter calls a BAML function that makes a `typesafe_patch` client (read in the code, `open_application`, `Application.route` and `Application.discover`; `baml_src/jev.baml` and `baml_src/discovery.baml`). [`docs/route-interfaces.md`](route-interfaces.md) says that task suitability dispatch is bound to the `typesafeai` provider. A third class under `src/`, `DevelopmentJudge` (`src/jevdrill/integrations/development.py`), can send a request to a provider when a Python program builds it and passes it to `Application` as a judgment port. No file under `src/` builds one; one script under `scripts/` and the tests do (read in the code). None of the three is a runner.

## What `isolation_ref` is

- **A string.** `ComparisonExperiment.isolation_ref` is a string, and the contract gives it no form and no list of values (`baml_src/contracts.baml`).
- **Through the installed command it is stored and listed.** The contract requires a string, and no other check is made of it there (read in the code).
- **In a Python program with an authority and a runner** it is compared for equality, twice. It must be one of the authority's `allowed_isolation_refs`, or the admission is `denied` with `experiment_isolation_not_authorized`. It must equal the `isolation_ref` of the runner's readiness, or the reason is `experiment_isolation_mismatch` (read in the code, `Experiments._authorization` and `Experiments._readiness`).
- **What the runner must declare beside it.** Its readiness must name, as declared and as present at run time: `bounded_execution`, `durable_dispatch`, `cancel_before_start`, `verified_cleanup` and `shadow_side_effects_disabled`. For an experiment on the `internal` path, also `restricted_container` and `network_disabled`. And every capability a candidate plan requires (read in the code, `Experiments._readiness`).
- **For `DevelopmentRunner`** it must equal the id of the runner's container image, in both modes (read in the code).
- **For a `harness_assisted` experiment run by a host's own runner, `main` does not say what the string names.** The host chooses it, and `main` only compares it.

## The replay stand-in

[`tests/cli/experiment_stand_in.py`](../tests/cli/experiment_stand_in.py) is a test aid. It is not in the installed package and it is not the command. It is started by its path:

```text
python -P tests/cli/experiment_stand_in.py [--storage PATH] [--remaining-budget-ms N] COMMAND
```

Five things are to be read with it. The stand-in test carries the first three and the stand-in's part of the fifth.

1. **It replays three pairs, all of `experiment`.** A request equal to the vectors' proposal row, `inspect` row or `cancel` row gets the result row written as its answer. The installed command gives those three answers when the three requests are sent in that order to a store that holds the proposal's task and no proposal. The stand-in has no store and gives them whatever was sent before. On a store that holds nothing the installed command gives none of the three.
2. **Its exit 2 and its exit 64.** It has no validator. It exits 2 for a request equal to a row the contract refuses, and for input that is not one object. The command's own refusals, in "The two commands" above, are not replayed. For every other request it exits 64, a code of its own, which does not say what the installed command would do with the request.
3. **For `experiment-execution` it replays nothing.** The vectors' accepted request row for that command is an `admit`, and their accepted result row is a recorded run. The host test has the installed command answer an `admit` with `not_found`, with `denied`, or with a run another process admitted. So the two rows are not a request and its answer, and the stand-in gives that request exit 64.
4. **It is not given as `JEVDRILL_TEST_CLI`.** That variable names the installed command ([`docs/host-interfaces.md`](host-interfaces.md)). The stand-in is a Python source file, it answers none of the seven commands of that page, and no test or workflow of this repository starts it by a variable. The stand-in test names it by its path.
5. **It does not read the values of `--storage` and `--remaining-budget-ms`.** The stand-in test gives it a budget of 0 and a store path, gets the result row, and finds no file at the path. The installed command reads both: a budget that is not a whole number above zero is exit 2, and a store that cannot be opened is exit 4. So exit 0 from the stand-in does not show that the installed command would take those two values.

A test that passes with the stand-in is not thereby shown to pass with the installed command.

## What `main` does not have

Each of these is named here because it is absent. None is built, and this page does not say that any will be.

- **A key on `experiment-execution` requests.** `ExperimentExecutionRequest` has no `idempotency_key`. A repeat is answered by the experiment's own id, as the table above has it. For an `admit` sent again, and for an `advance` sent again in a program that has a runner, that is a key's effect and not its form.
- **A retention period for experiment rows.** The store sets none ("No retention period for experiment rows", above).
- **A command that runs a comparison.** Neither command runs one. On `main` a comparison is run only by a Python program that attaches an authority and a runner. The stand-in's answers do not show that one can be run by command.
- **A signature on any record.** No field of the experiment contracts carries one (`baml_src/contracts.baml`). An `ExperimentHostReceipt` is checked against the run's dispatch token and the experiment's digest, and neither is a signature (read in the code).
- **A way to set `host_accepted`.** No command sets it, and a proposal that has it true is refused (`test_proposal_cannot_self_authorize`). This page says no more about that field.

## What this page does not show

- That a host has read this page, or can meet it. That any host sends either command.
- That a host can run a comparison. No command runs one.
- Anything of a runner, a container or a provider beyond what is marked "read in the code".
- That a statement marked "read in the code" is tested.
- That any behaviour stated here is kept in a later version. The `advance` row in particular is recorded as it is, and Consiliency/jevdrill#273 is open.
- That any clause of any criterion is covered.
