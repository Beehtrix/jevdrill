# `experiment-run` interfaces

This page says how the installed `jevdrill` command `experiment-run` is called, and how it talks to the program that does the work. The code is the authority. "The commands page" is [`docs/experiment-host-interfaces.md`](experiment-host-interfaces.md).

What carries a statement is named beside it or at the end of its section: a test, a vector, or "read in the code", which is not a test. "Must" says what a host or a runner has to do. The word does not say that anything checks it: the command checks some, and for many nothing does.

## The parts

- **The host** starts the command.
- **The runner** is a separate program that carries out the comparison. None comes with JEV Drill; whoever runs the host supplies it.
- **The local file** names the store, the runner, the permission and the settings. The command reads it and never writes it.

Read in the code.

## Calling the command

`jevdrill [--storage PATH] [--remaining-budget-ms N] experiment-run`

- The request is one JSON object on standard input: UTF-8, at most 1,000,000 bytes, no key twice. It ends where standard input ends, so a host must close it: a request within that size whose input stays open gets exit 4 at the end of the budget. The answer is one JSON line. `--request-file` gets exit 2.
- The budget, runner calls included, is 5000 ms when not given and never more, counted from the command's own start. `N` is a whole number of milliseconds: zero, a number below zero and a fraction get exit 2, and a number above 5000 counts as 5000 (`test_exit_2_for_arguments_in_another_form`, for zero).
- The whole request passes the credential check of [`docs/sanitization-contract.md`](sanitization-contract.md). It refuses text with `authorization`, `api key`, `access token`, `password` or `secret` followed in the same paragraph by `:`, `=`, `<-` or `->`; `Bearer` or `Basic` and a token at the start of a line or after a quotation mark; or the first line of a PEM private key. It misses some secrets.

Read in the code: `main` and `_input` in `src/jevdrill/cli.py`, `_sanitize` in `src/jevdrill/application.py`.

## Which comparison to name

- **The task first.** The store must have the task with a `RoutingDecision`. `route` ([its page](route-interfaces.md)) stores both, the task under its request's `task_id`. Every `route` for that task must carry `settings_layers`, in a `RouteInputs`, that set `local_analysis_enabled` true in at least one layer and false in none, and must name no attachment under an excluded path: one that `excluded_paths` matches, or for a `route` linked to a discovery the excluded paths stored with that discovery, or one with a folder or file named `.env`, `.ssh`, `.gnupg`, `credentials`, `id_rsa` or `id_ed25519`, or with a name that begins `.env.`, in any case of letters (`excluded_reference` in `src/jevdrill/context.py`). Any other `route`, a bare `RouteRequest` among them, opts the task out of learning for good: the setting is false when not given, and no later request undoes it. The opt-out is written just before the `RoutingDecision` is stored, so a `route` that is refused or cut off before that opts nothing out. `propose` for such a task gets exit 2, unless the store still has its key: then the same body is answered `duplicate`, and another body gets exit 3. The commands page, "An opt-out", names the other ways a task opts out.
- **Then the comparison.** `experiment` with `propose` stores it (the commands page), with that `task_id`, project and workspace. Every `route` for that task and every reported event of it must be finished before the `propose`. A further one makes the comparison unusable, also with the right settings: a first `start` is refused, and the next `check` cancels an `accepted` or `running` run, both with `experiment_context_changed`; after a `route` that opts the task out, the comparison is gone, and a first `start` gets `experiment_not_found`. A request sent again under its key with the same body adds nothing. After `duplicate`, the task meant here is the one whose `task_id` the stored comparison has.
- **The id.** `experiment` with `inspect` lists the stored comparisons, each with its id at `proposal.experiment.comparison_experiment_id` in `experiments`. A host must send an id from that list, and must keep the id of every run it starts: a comparison leaves the list, and can no longer be started, when its task is deleted or opts out, or when a later task that proposed an equal comparison is deleted, and `check`, `stop` and `show` of its run still take that id. After `recorded` it is the id proposed. After `duplicate` it may be that of an equal comparison stored first. No field of the answer says which: a host must look in `experiments` for the one that is equal to its own by the rule on the commands page, "What a repeated request gets".
- **The permission** must name the stored comparison's `task_id`, that of its first proposer. Its `scope` must equal the run request's in all four fields. The comparison and a stored run of it are found by its id with `project_id` and `workspace_id` alone. So `show` and `stop` with another `producer` or `operation` find the run and do their work. A `check` with another one finds it too, and cancels an `accepted` or `running` run with `experiment_authority_scope_mismatch`. A host must send the same four fields in every call for a run.

Read in the code: `commit_decision`, `restrict_learning`, `_experiment_queue`, `_experiment_source`, `experiment_context_current`, `admit_experiment`, `experiment_execution`, `_purge_task` in `src/jevdrill/storage.py`; `Application.route` in `src/jevdrill/application.py`; `resolve_settings` in `src/jevdrill/settings.py`; `Experiments._authorization` and `_advance` in `src/jevdrill/experiments.py`.

## New layouts

The schema files in [`schemas/`](../schemas/) are the authority, with the rules under "Rules that no schema file has" and the checks under "Every reason". In every layout on this page an unknown field is refused. A field must be there, unless its row says "may be left out". It must not be null, unless its row names null: a field that may be null must still be there. "Id" is a UUID in lower-case letters. "Digest" is 64 lower-case hexadecimal digits. A list or a string may be empty, and a list may repeat an item, unless its row says otherwise. Every number is a whole number, and a fraction fails the layout, except the values of `assignment_probabilities` and a measurement's `value`. A whole number may also be written `1.0` or `1e0` (read in the code, `parse_contract` in `src/jevdrill/contracts.py`).

**`ExperimentRunRequest`**, host to command:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`scope`|`CommandScope`: `project_id`, `workspace_id` (ids), `producer` (string), `operation` (`"route"` or `"report"`)|
|`comparison_experiment_id`|Id of a stored comparison, or of a stored run whose comparison is gone|
|`action`|`"start"`, `"check"`, `"stop"` or `"show"`|
|`expected_command_version`|Whole number, or null for no expectation|

The layout accepts an empty `producer`. A host must not send one: the store's code refuses it (exit 2; `SQLiteStorage._scope`).

**`ExperimentRunResult`**, command to host:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`command_version`|Whole number; 1 now|
|`status`|`"recorded"` or `"denied"`|
|`reasons`|List of strings: empty when `recorded`, at least one when `denied`|
|`record`|`ExperimentExecutionRecord`, or null when no run was read|

**`ExperimentRunnerCall`**, command to runner:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`command_version`|Whole number; 1 now|
|`step`|`"prepare"`, `"start"`, `"poll"` or `"cancel"`|
|`answer_within_ms`|Whole number, 1 to 5000: the whole milliseconds left of the budget when the call is made, before the program is started, rounded down|
|`run_deadline_ms`|Whole number: the latest end of the run, in milliseconds since 1970|
|`experiment`|The whole stored `ComparisonExperiment` for `prepare` and `start`; null for `poll` and `cancel`|
|`record`|`ExperimentExecutionRecord` for `start`, `poll` and `cancel`; null for `prepare`|

**`run_deadline_ms`**, at the first `prepare`, when no record exists, is the start of the admission plus the comparison's `max_duration_ms`. After that it is the record's `deadline_ms`. When that sum is past 2^53 - 1, no runner is asked: no `expires_at` can be so late, so a first `start` answers `denied` with `experiment_authority_expired`, `record` null and exit 0, unless an earlier check gives its own reason (`test_a_run_deadline_past_the_portable_range_asks_no_runner`; the exit: read in the code, `main`).

**The `record`** has `execution_status` `accepted` at `start` and `running` at `poll`. At a `cancel` it has `cancel_pending` when a `stop` asks, and when a `check` or a `start` of a `cancel_pending` run does; a `start` does so when another call stored the run meanwhile and it was then set to `cancel_pending`. It has `accepted` after a failed check of an `accepted` run and after every refused start, and `running` after a failed check of a `running` run. A runner must not act on `execution_status`: `step` says what is asked.

Read in the code: `Experiments.execute` and `_advance`, and `run_comparison`.

**`ExperimentRunnerRefusal`**, runner to command:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`status`|`"refused"`|
|`reason`|String, all of it matching `runner_[a-z_]{1,57}`|

**`ExperimentLocalFile`**:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`store`|String: absolute path of the one store for `start`, `check` and `stop`. No NUL character|
|`runner`|Null, or an object: `program` (string, an absolute path) and `arguments` (list of strings, may be empty). Neither may contain a NUL character|
|`permission`|`ExperimentAuthorization`, or null|
|`settings`|`SettingsOverride`|

**Two rules that no layout checks.** The command keeps both in what it writes, and the schema files accept a body that breaks them.

- In an `ExperimentRunResult`, `reasons` is empty when `status` is `recorded` and has at least one item when it is `denied` (`test_the_state_of_a_run`, `test_a_refusal`).
- In an `ExperimentRunnerCall`, `experiment` is null for `poll` and `cancel`, and `record` is null for `prepare`; neither is null otherwise (`test_the_call_sent_at_each_step`).

Rows for the five are in `tests/contracts/fixtures/experiment.json`. The rows show what each layout accepts and refuses, and are not examples of what is sent at a step: the row `runner-call-poll` has a record that is `accepted`.

## Existing layouts

Each is in the file of its name in `schemas/`, with the layouts inside it under `$defs`. `ExperimentExecutionRecord` is in `ExperimentExecutionResult.json`, `SettingsOverride` in `SettingsLayer.json`.

**`ComparisonExperiment`**:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`comparison_experiment_id`, `task_id`|Ids|
|`context_ref`, `context_hash`|Strings that name the task's material. The material is not handed over|
|`candidate_plans`|Two or more `ExecutionPlan`, at most `max_candidates`, no id twice|
|`optimization_objectives`|List of `OptimizationObjective`|
|`evaluator_ref`, `rubric_revision`, `assignment_policy`, `isolation_ref`|Strings|
|`assignment_probabilities`|Object: empty, or one number from 0 to 1 under every plan id. The layout checks each number; the code checks the ids and the sum ("Rules that no schema file has")|
|`execution_path`|`internal` or `harness_assisted`|
|`limits`|`ExperimentLimits`: `max_candidates` (2 or more), `max_concurrency`, `max_duration_ms`, `cpu_limit` (CPUs), `memory_limit_bytes` (each 1 or more); `per_experiment_spend`, `daily_spend` (`Money` or null; null is refused at admission)|
|`experiment_state`|`proposed` in a stored comparison that can run. The layout also allows `accepted`, `queued`, `running`, `completed`, `incomplete`, `canceled`, `blocked`|
|`authorization_revision`|String or null; null in a stored comparison that can run|
|`host_accepted`|Boolean; false in a stored comparison that can run|

**`ExecutionPlan`**: `execution_plan_id` (id); `model_id`, `provider`, `access_route`, `harness_id`, `execution_target_id` (strings); `resolved_model_revision` (string or null; null or empty is refused at admission); `native_effort` (below); `required_guidance`, `optional_guidance` (lists of `GuidanceRevision`, the second with at most two items); `guidance_action` (`none` or `inject`); `required_capabilities` (strings); `predecessor_plan_id` (id or null).

**Inside them:**

|Layout|Fields|
|---|---|
|`native_effort`|One of three objects: `kind` `explicit` with `native_value` (string); `kind` `provider_default` alone; `kind` `unsupported` alone|
|`GuidanceRevision`|`resource_id`, `revision`, `content_hash`, `role`, `authority`, `task_id` (strings of any form); `admission` (`policy_admitted` or `explicitly_enabled`); `token_count` (whole number or null)|
|`OptimizationObjective`|`objective_id`, `version`, `metric_id` (strings); `direction` (`minimize` or `maximize`); `routing_cost_basis` (`raw` or `adjusted`); `acceptance_requirements` (list of objects: `requirement_id`, `description`, `evaluator_ref`, strings; `source`, one of `user`, `task_family`, `inferred`)|
|`Money`|`amount`: digits, with or without a point and more digits, no sign, exponent or extra leading zero, such as `"1.50"`; `currency`: three letters A to Z|

**`ExperimentAuthorization`**, the permission:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`authorization_revision`|String, 1 to 200 characters|
|`scope`|`CommandScope`|
|`enabled`, `background_allowed`, `local_only`|Booleans|
|`task_ids`|List of UUIDs, none twice. Upper case passes and never matches: a host must send lower case|
|`allowed_providers`, `allowed_harnesses`, `allowed_isolation_refs`|Lists of strings|
|`allowed_execution_paths`|List from `internal`, `harness_assisted`, none twice|
|`expires_at`|Time|
|`limits`|`ExperimentLimits`|
|`total_spend_microusd`|0 to 1,000,000,000,000|

**`ExperimentReadiness`**:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`harness_id`, `execution_target_id`, `context_hash`, `isolation_ref`|Strings|
|`context_available`, `local_execution`, `spend_bound_verified`|Booleans|
|`declared_capabilities`, `runtime_capabilities`|Lists of strings|
|`candidate_plan_digests`|Two or more digests, none twice, in the order of `candidate_plans`|
|`upper_cost_microusd`|0 to 1,000,000,000,000: the top cost of the whole run|
|`available_cpu`, `available_memory_bytes`, `max_concurrency`|0 or more; CPUs, bytes, runs at once|
|`expires_at`|Time|

**`ExperimentHostReceipt`**:

|Field|Value|
|---|---|
|`schema_version`|`"1"`|
|`dispatch_token`, `experiment_digest`|Copied from `record`|
|`host_status`|`absent`, `running`, `completed`, `failed` or `canceled`|
|`cleanup_verified`|Boolean|
|`candidates`|List of `ExperimentCandidateResult`|
|`preferred_plan_id`, `preference_reason`|Id and string, or both null|

An `ExperimentCandidateResult` has `execution_plan_id` (id), `status` (`completed`, `failed`, `canceled` or `timeout`), `measurements` (list of `Measurement`), `acceptance_checks` (object: boolean by name, may be empty), `evaluator_ref` and `rubric_revision` (strings).

**`Measurement`**:

|Field|Value|
|---|---|
|`metric_id`, `metric_version`, `method`|Strings|
|`measurement_value`|`kind` `known` with `value` (number) and `unit` (string), or `kind` `unknown` with `reason`: `unsupported`, `not_reported`, `not_applicable`, `redacted`, `expired` or `incomplete`|
|`source`|`direct`, `provider`, `host`, `evaluator` or `estimate`|
|`scope`|`call`, `run`, `task` or `experiment`|
|`counting_semantics`|`disjoint`, `subset` or `not_applicable`|
|`parent_metric_id`|String or null; null is refused when `counting_semantics` is `subset`|

**`ExperimentExecutionRecord`**:

|Field|Value|
|---|---|
|`comparison_experiment_id`, `task_id`|Ids|
|`experiment_digest`|Digest of the stored comparison; 64 zeros once a deleted task's run is `canceled` ("After the task is deleted")|
|`authorization_revision`, `authorization_digest`|The permission's revision and its digest|
|`dispatch_token`|Id made for this run; its name to the runner|
|`harness_id`|From the readiness|
|`reserved_microusd`|The readiness's `upper_cost_microusd` at admission|
|`admitted_at_ms`, `observed_at_ms`|Admission; last look|
|`deadline_ms`|`admitted_at_ms` plus the comparison's `max_duration_ms`|
|`execution_status`|`accepted`, `running`, `completed`, `incomplete`, `cancel_pending` or `canceled`|
|`receipt`|The last stored `ExperimentHostReceipt`, or null|

**`SettingsOverride`**: every field may be left out or null. Only `experiment_enabled` (boolean) matters here: comparisons are off unless it is true. The others: `retain_raw_tasks`, `retain_raw_outputs`, `local_analysis_enabled`, `model_analysis_enabled` (booleans); `routing_cost_basis` (`raw` or `adjusted`); `default_plan_id` (string); `routing_deadline_ms` (a length in milliseconds, 1 or more); `excluded_paths` (list of strings); `max_description_utf8_bytes` (1 to 2048).

Read in `schemas/` and `src/jevdrill/settings.py`.

### Rules that no schema file has

|Rule|The code's own text|
|---|---|
|A whole number is from -(2^53 - 1) to 2^53 - 1|`integer exceeds portable exact range`|
|Text has no half of a surrogate pair|`invalid Unicode scalar`|
|In a comparison: no plan id twice; no more plans than `max_candidates`; `assignment_probabilities` is empty, or has every plan id and no other, with a sum within 1e-12 of 1|`experiment_authority`|
|In a comparison that is not `proposed`, `canceled` or `blocked`: `authorization_revision` is given, and `host_accepted` is true if `harness_assisted`|`experiment_authority`|
|In a plan: no pair of `resource_id` and `revision` twice across its two guidance lists; no `role` twice in `optional_guidance`; `guidance_action` is `none` exactly when `optional_guidance` is empty|`guidance_consistency`|
|A `subset` measurement names its `parent_metric_id`|`measurement_subset`|

A comparison that breaks one gets exit 2 from `experiment`, without the text. A receipt that does gets `experiment_receipt_invalid`. For a readiness, the first two give their text as the whole reason.

Read in the code: `_walk` and `_semantic_rules` in `src/jevdrill/contracts.py`.

## Units

- A time ending in `_ms` is milliseconds since 1970 UTC, except `answer_within_ms`, `max_duration_ms` and `routing_deadline_ms`, which are lengths in milliseconds.
- `expires_at` is a time in one form only: `YYYY-MM-DDTHH:MM:SS`, with or without `.` and digits after the seconds, then `Z`, with a year from 0001 to 9999 and a date and a time of day that exist, such as `2026-12-31T18:00:00Z`. Refused are, for example, another ISO 8601 form (`20261231T18Z`), an hour 24 (`2026-12-31T24:00:00Z`), a second 60 (`2026-12-31T23:59:60Z`), a small `t` or `z` (`2026-12-31t18:00:00Z`) and a space in place of the `T` (`2026-12-31 18:00:00Z`). In the permission such a time gets `experiment_run_file_refused` when the file is checked. In a readiness it gets the reason with `<rule>` under "Every reason".
- A field ending in `_microusd` is millionths of a US dollar. `Money` in a currency other than `USD` is refused at admission. It is rounded down to a whole millionth; an amount of more than 28 significant digits is before that rounded to the nearest of 28 digits.

The form of `expires_at`: `test_a_readiness_with_a_time_in_another_form`, `test_a_readiness_with_a_time_in_the_one_form`, `test_a_permission_with_a_time_in_another_form`, `test_a_permission_with_a_time_in_the_one_form`. The small letters, the space and the years: read in the code, `_RUN_TIME` and `_run_time` in `src/jevdrill/application.py`. The rest: read in the code, `_expires` and `_money` in `src/jevdrill/experiments.py`.

## Digests

A runner must compute each `candidate_plan_digests` entry from the plan it will run, as JEV Drill does (`canonical_digest` in `src/jevdrill/contracts.py`):

1. Turn each value into a tagged list. Null: `["null"]`. Boolean: `["boolean",true]` or `["boolean",false]`. String: `["string",s]`. List: `["array",[...]]` with each item tagged. Object: `["object",[[key,tagged value],...]]` with keys sorted by Unicode code point.
2. Any number, whole or not: `["number",h]`, where `h` is its big-endian IEEE 754 double in 16 lower-case hexadecimal digits. Minus zero is written as zero.
3. Write the result as JSON with no spaces. Escape only `"`, `\` and characters below U+0020: `\b`, `\t`, `\n`, `\f`, `\r`, the rest as `\u` with four lower-case digits.
4. Take the sha256 of its UTF-8 bytes, in lower-case hexadecimal.

Example: `{"b":[1,true,null],"a":"é"}` becomes

`["object",[["a",["string","é"]],["b",["array",[["number","3ff0000000000000"],["boolean",true],["null"]]]]]]`

Its letter U+00E9 is the two bytes C3 A9 in UTF-8. The digest is `bf707544db191f0bfb72c6f9eb8f075329a73fc8930b0067e0531bbf2fcdc52f`. A whole plan with its digest is the vector `ExecutionPlan-0` in `tests/contracts/fixtures/boundary.json`.

**`context_hash`.** The contract gives it no form, and the code does not say what it is a hash of. JEV Drill compares the proposal's with the runner's, as strings. `DevelopmentRunner` in `src/` takes the digest above of its stored case (read in the code).

## What JEV Drill does not define

The host and the runner must agree on these. JEV Drill only stores or compares them (read in the code).

- It does not define what `context_ref` and `context_hash` name.
- It does not define what `evaluator_ref`, `rubric_revision`, `assignment_policy` or `isolation_ref` means.
- It does not define what guidance means. `guidance_action` `none` says only that `optional_guidance` is empty; it does not say that `required_guidance` is.
- It does not define what a capability name means beyond the "must" sentences of this page.
- It does not define what a runner's refusal code means, beyond its form.
- It does not define how often a host sends `check`.
- It does not define what a plan's `model_id`, `provider`, `access_route`, `harness_id`, `execution_target_id`, `resolved_model_revision` or `native_effort` names, beyond the general words of [`docs/vocabulary.md`](vocabulary.md).
- It does not define a measurement's `metric_id`, `method` or `unit`, the names in `acceptance_checks`, or how a preference is reached.
- It does not define whether `cpu_limit` and `memory_limit_bytes` bind each plan or the whole run. It only compares them with the permission's and the readiness's figures.
- It does not define what a runner erases when it cleans up.
- The call names no project and no workspace. No output of a plan comes back through JEV Drill: a receipt has measurements, checks and a preference.

## The version

- `command_version` is the number of the six layouts `ExperimentRunRequest`, `ExperimentRunResult`, `ExperimentRunnerCall`, `ExperimentRunnerRefusal`, `ExperimentReadiness` and `ExperimentHostReceipt`. It is not the program's edition number.
- The rule for whoever changes one of the six: a changed field, allowed value or meaning gets a new number, and the entries of earlier numbers in `tests/contracts/experiment-run-version.json` are never altered. No test checks that rule. `tests/contracts/test_experiment_run_version.py` shows that the newest entry has the digests of the six schema files as they are, so none of the six files changes without the list changing.
- If `expected_command_version` differs, zero and below included, the answer is `denied`, `command_version_mismatch`, `record` null. Nothing is opened or started. The request is checked against this version's own layout before the version is compared, so a request that the layout refuses gets exit 2 and no version.
- `schema_version`, `command_version`, `status` and `reasons` keep their names and meaning in every version. That too is a rule for whoever changes the layouts, and no test carries it.
- The local file is outside the version. An unknown `schema_version` in it is refused.

`test_a_different_expected_version_opens_nothing`. That the command's number is the newest in the list: `test_the_version_in_the_code_is_the_newest_one_listed`. The rest: read in the code, `run_comparison` in `src/jevdrill/application.py`.

## Setting up

**Where the local file goes:**

|System|Place|
|---|---|
|Linux|`<home>/.local/share/jevdrill/experiment-run.json`|
|macOS|`<home>/Library/Application Support/jevdrill/experiment-run.json`|
|Windows|`<profile>\AppData\Local\jevdrill\experiment-run.json`|

`<home>` is from the account database. `<profile>` is the folder the system records for the account. For the system's own service accounts Windows may build that folder's path from a variable of the process's environment. JEV Drill does not defend against whoever sets it. Otherwise the place is not read from the environment, and no option and no field of a request names it.

**The file** is JSON in UTF-8 with no byte order mark, at most 65,536 bytes, no key twice, no NaN or infinity, a regular file, not a link, in a folder that is not a link (on Windows, not a reparse point). It is refused with `experiment_run_file_refused` if it fails that or its layout; if the file or its folder fails the check of the account and the mode below; if `store`, `program` or `arguments` has a NUL character; if `store` or `program` is not an absolute path; if `expires_at` is not in the form under "Units"; if its place cannot be worked out, or it cannot be read for a reason other than that it is missing, before the budget ends; or if the program's folder is, links followed, the local file's folder, the folder of the path that names the store, or the folder of the file that this path leads to.

**On Linux and macOS:**

- The file, its folder, the store and the store's folder must belong to the account and must not be writable by group or others.
- So must the program and its folder, which may also belong to the administrator. The program's folder must not be a link, or the start fails.
- Under a umask that leaves group write on, such as 002, a folder made by a plain `mkdir` and a file made in the usual way are both refused. `chmod 700` the folder and `chmod 600` the file. The same goes for the store's folder, also when JEV Drill made it, and for a store file that was made in another way. A store file that a `jevdrill` command creates as it opens it is made with mode 0600, whatever the umask (read in the code, `SQLiteStorage`).

**On Windows** none of that is checked. The program must be an `.exe`, by its final path.

**On every system** the program must be a regular file, not a link, in a folder other than the local file's and the store's.

**The program itself is checked at each step,** before the start. A failed check, or a failed start, gives `experiment_host_unavailable`. Its folder is compared with the local file's and the store's when the file is checked, not at the step. A folder that cannot be looked at then counts as another one.

**The store given** is the path of `--storage`. Without that option it is the default path that every command uses, `jevdrill/route.sqlite3` in the user's data folder, which depends on the environment (`_default_storage` in `src/jevdrill/cli.py`).

**The store** given and the one the file names must exist and be the same file, followed through links (`experiment_store_not_named`). Then the account and the mode of the store and of its folder are checked, as the file's and its folder's are (`experiment_store_refused`). The local file may not be a link.

**Which path opens the store.** `start`, `check` and `stop` open the path that the local file names, also when the path given is another spelling of that path (`test_the_store_is_opened_at_the_path_the_file_names`) or a link to the file (read in the code, `_experiment_run_store` in `src/jevdrill/application.py`). A second hard-link name of the file is opened by no command (below). `show` opens the path given. Every command that opens a store resolves that path once, as it opens the store, with every link in it followed, and uses the resolved path from then on. A relative path is so tied to the working folder of that moment, and the name `:memory:` is taken as the name of a file in that folder and not as SQLite's database in memory (read in the code, `SQLiteStorage.__init__` in `src/jevdrill/storage.py`).

**One name for the store.** A host must give `--storage` to every `jevdrill` command that uses this store, `show` among them, and must write there the path that the local file names, letter for letter. That path must be the store's own name: not a link, and of a file that has no second name. Two things are checked, when the store is opened: a second name, and a file of SQLite beside a link (both below). A link to the store passes as the same file (`test_a_link_to_the_named_store`). It is still not to be used: the folder in which the link stands is not checked ("Not checked" under "What JEV Drill cannot tell"), and `show` and the other commands check no account and no mode and compare nothing with the local file, so they open whatever store the path they are given leads to (read in the code, `run_comparison` and `open_application` in `src/jevdrill/application.py`).

- **A symbolic link and the store's own path open one store.** Every connection is made by the resolved path, and the folder `artifacts` is taken beside it, so there is one folder of kept material and one log of SQLite (`test_delete_through_symlink_removes_target_material` and `test_pending_recovery_through_symlink_uses_target`; both are skipped where the system cannot make a symbolic link, and they were run on Linux). For a store that an earlier version was given through a link, that is so only once nothing of that version is left beside the link (the three points below). The lock file of `maintenance` and the folder `schedules` are taken beside the resolved path too (read in the code, `Maintenance.run` and `Maintenance.schedule` in `src/jevdrill/maintenance.py`). A last part of the path that does not exist is kept, so a command that makes a store where none was makes it also through a link that names a file not yet there (read in the code, `SQLiteStorage.__init__`).
- **Material that an earlier version left beside a link.** An earlier version wrote and looked for kept material beside the link. Where the link stands in the store's own folder, that is the folder still in use, and nothing was left behind. Where it stands in another folder, those files stay where they are: nothing moves, copies or deletes them, and no command that opens the store through the link looks there (read in the code, `SQLiteStorage.__init__` and `_artifact_directory`). The store can still have rows that name them. A deletion that is answered `deleted` removes the rows and leaves such a file on disk (read in the code, `delete_task` and `recover_artifacts`). An export, a restore or an archiving that needs such a file fails (read in the code, `export_recovery` and `archive_artifact` in `src/jevdrill/storage.py`, `Maintenance.restore` and `_verified_archive` in `src/jevdrill/maintenance.py`). An export of a project and workspace in which such a file is needed fails as a whole (read in the code, `export_recovery`). A maintenance run that has the archive key and reaches such an item when it is due for archiving ends there with the error and does not reach the items after it. It has noted each item it finished and not that one, so a later run comes to the same item again and, with the key, ends there again. A run without the key reads no file of the item, counts it as pending and goes on past it (read in the code, `Maintenance.run`, `_key` and `_verified_archive`). Storing the same text again does not bring the file back: the row is there, so nothing is written (read in the code, `stage_artifact`). This page gives no way to bring such files back to the store: none was tried.
- **A link beside which a file of SQLite stands is not opened.** Where SQLite itself follows no link, an earlier version that was given a link to the store file had SQLite's second file beside the link, and a store that is opened by the real path does not see that file: writes that are only in it would be missing, with no error (that SQLite follows no link there: read in SQLite's source for Windows and for a Unix build without link resolution, and not run; that a `-wal` file beside a link is passed over: tried with the SQLite of Python's standard library, 3.46.1, on Linux, outside this repository, and no test here shows it). So when the path given is itself a symbolic link, and an entry ending `-wal` or `-journal` stands beside the link and is not the same file as the one beside the real path, no store object is made: `SQLiteStorage.__init__` raises `StoreLogBesideLink`, a kind of `sqlite3.OperationalError`, before the store file is opened and before any connection, and the file that is found is not read, moved or deleted (`test_a_log_beside_a_link_is_refused`, skipped where the system cannot make a symbolic link; that the file is not read: read in the code). The command line prints the storage-failure body, exits 4 and writes `jevdrill: StoreLogBesideLink after <n> ms` on standard error (`test_the_error_line_names_a_log_beside_a_link`, through `delete`; for `experiment-run` read in the code, `run_comparison` and `main`). A file of no bytes is refused like any other, since the file is not read. A store given by its own path, or through a linked folder, is never refused for this, also while its own log stands beside it (`test_a_log_beside_the_store_itself_is_not_refused` and `test_a_log_seen_through_a_linked_folder_is_not_refused`). On Linux, with the SQLite of Python's standard library, SQLite's files stood beside the real file and never beside the link, in the mode the code asks for and in SQLite's default mode (tried outside this repository; no test here shows it, and nothing was tried on macOS or Windows).
- **What to do about a file beside a link.** First end every program that has the store open. The file can hold writes that are not in the store file, so do not delete it, and do not move it by hand: no step of that kind was tried here. SQLite's documentation names one safe way to be rid of a `-wal` file, which is to open the database and close it again in order ("Write-Ahead Logging", section 4: "The only safe way to remove a WAL file is to open the database file using one of the sqlite3_open() interfaces then immediately close the database using sqlite3_close()"). SQLite looks for the file only beside the name by which the database is opened, so it must be opened by the link's name, by a program whose SQLite follows no link. On the same computer, with the earlier version of JEV Drill or with another such program, open the store through the link once and let the program end; by that section the file is usually removed when the last connection closes. Look that it is gone. Then this version opens the store through the link (`test_a_log_beside_a_link_is_refused` shows that the store opens once the file is gone, and nothing more). Nothing here tests these steps, and this version cannot take them itself, since it refuses the link. A file of no bytes holds no write and can be removed. Opening the store by its own path is not refused while the file stands beside the link (the same test), and what is only in that file is then passed over with no error.
- **A store file that has a second hard-link name is not opened,** by either name. SQLite keeps its log beside the name it is given, so two such names could get two logs, and SQLite's documentation calls what follows undefined ("How To Corrupt An SQLite Database File", section 2.6). Before every connection the code looks at the file and raises `StoreHasSecondName`, a kind of `sqlite3.OperationalError`, when it is a regular file with a link count above one. A store object made earlier in a Python program is refused at its next connection, and no file of SQLite is made beside the second name (`test_hard_links_refused_before_connect`). `start`, `check`, `stop` and `show` are refused, and the runner is asked nothing (`test_a_store_with_a_second_name_is_refused`, in its own process). The command line prints the storage-failure body, exits 4 and writes `jevdrill: StoreHasSecondName after <n> ms` on standard error (`test_the_error_line_names_a_second_name`, through `delete`; for `experiment-run` read in the code, `run_comparison` and `main`). The tests are skipped where the system cannot make a hard link.
- **What to do then.** First end every program that has the store open, by either name. A program that still has the store open by a name that is then removed goes on with files that no later program finds, and what it commits after that can be lost with no error (tried with the SQLite of Python's standard library and not with JEV Drill's code; no test here shows it). Then look at what stands beside each name, before anything is removed. Two things stand beside the name by which the store was used. One is the folder `artifacts` with the kept material. It is taken in the folder in which the name stands, so two names in one folder have one such folder, which stays in use whichever name is removed, and two names in two folders can each have one (read in the code, `_artifact_directory` in `src/jevdrill/storage.py`). The other is a second file of SQLite. While it writes, SQLite keeps what it needs to finish or to undo the write in a second file, and it looks for that file only beside the name by which the store is opened. In the mode that the code asks for, that file has the name with `-wal` after it and holds writes that are not yet in the store file; where SQLite has not set that mode, it has the name with `-journal` after it. A program that was ended while it used the store by one name can have left such a file there (read in the code: `_initialize` in `src/jevdrill/storage.py` asks for the mode when a store is opened and does not read SQLite's answer; by SQLite's documentation the mode stays as it was where the change cannot be made, "Write-Ahead Logging", section 3, and both files are named in "How To Corrupt An SQLite Database File", section 1.3; no test here shows any of this). Where such a file stands beside one name only, keep that name and remove the other, and the store opens again (`test_hard_links_refused_before_connect` shows that the store opens once a name is removed, and nothing more). Where a file of SQLite stands beside both names, the store was written by both names and may be damaged already; that is the case the refusal is there to prevent, and nothing here mends it. Where none stands beside either name, keep the name beside which the folder `artifacts` stands; where that does not decide either, remove either. Where the names stand in two folders and a folder `artifacts` stands beside the name that is removed, the material in it is left as the point above says of material beside a link in another folder: it stays, and no command that opens the store looks there. That is so also where a file of SQLite stands beside one name and the only folder `artifacts` beside the other: the file of SQLite decides, since it can hold writes that are in no other place, and the material is left and not deleted. This page gives no way to bring such material to the name that is kept: none was tried. A copy of the file is another file and is not refused for that (read in the code, `_connect`). Make a copy only while no program has the store open, and take the folder `artifacts` with it, and a file ending `-wal` under the copy's name ("Write-Ahead Logging", section 4: the file "should be kept with the database if the database is copied or moved"). The error line names no path. The system's own tools can list the names: `find <folder> -samefile <store>` on Linux and macOS, `fsutil hardlink list <store>` on Windows. Nothing here tests those commands. A second name can stand in a folder that the user cannot read or cannot change; the way on is then a copy, made as said, and used in place of the store.
- **What the two refusals do not cover.** A folder given as the store fails, and not as a second name (`test_a_folder_is_not_refused_as_a_second_name`). The look for a second name is no lock: a name made after it is seen at the next connection. Where the file system reports a count of one for a file with two names, the file is not refused; where it reports a count above one for a file with one name, the file is refused though there is no name to remove, and a copy is then the way on. That look is made for the connections that `SQLiteStorage` makes (read in the code, `_connect` in `src/jevdrill/storage.py`). The look beside a link is made once, when the store object is made, only when the path given is itself a symbolic link, and only beside that name. It does not see a file beside another name of the store: a link in the middle of a chain of links, another link than the one given, or a Windows short name of the store file. It does not see a file that appears after it has looked, as from a program of an earlier version that is started later; so end every program of an earlier version before this version is first used on a store (read in the code, `SQLiteStorage.__init__`; no test shows these limits).

Name the store by a path in which no folder can be written by another account ("Not checked" under "What JEV Drill cannot tell").

**One file, one runner, one permission.** Nothing ties a stored run to the program that was asked to start it: of the runner the record has `harness_id` only. So a host must not change `runner`, its `arguments` or what the runner keeps while a run is unfinished, nor, for a run that finished `completed` or `incomplete`, while a task that proposed its comparison can still be deleted ("After the task is deleted"): a `cancel` would go to a runner that never saw the run. The one permission of the file is checked at every `check` of every `accepted` or `running` run. Any change of it, a later `expires_at` too, gives `experiment_authority_changed`, unless an earlier check fails with its own reason, `runner` is null, the `cancel` that follows fails or another call writes the run (`test_the_next_check_asks_cancel`). A run of another scope gives `experiment_authority_scope_mismatch`. In each case the `check` cancels the run. So a host must leave the permission as it is until every run admitted under it is finished (read in the code, `_advance` and `_authorization` in `src/jevdrill/experiments.py`).

`tests/integrations/test_account_file.py`, `tests/cli/test_experiment_run_file.py`, `tests/cli/test_experiment_run_store.py`, `tests/cli/test_store_second_name.py`, `tests/storage/test_store_names.py`, `tests/experiments/test_runner_process.py`. The service accounts, the place that cannot be worked out, the program's folder that is a link, the folder that cannot be looked at, the default path and the order for the store: read in the code.

## What each action does

The command checks the request, the version, then, except for `show`, the local file and the store. For `start`, `check` and `stop` the local file and its folder are opened and read. No store is opened, and nothing is made or written, before the local file and the store have passed these checks. The store is then opened, and one more look at it follows the opening ("Opening the store"). `show` checks the request and the version, looks whether a file is at the path given, and opens it.

- **`start`.** If a run is stored when the call begins, that is at the command's first read of the opened store, it answers that record and asks the runner nothing. Otherwise it admits the run and stores it as `accepted`, or finds the run that another call has stored meanwhile, and then takes one step as `check` does. So a first `start` asks the runner `prepare`, `prepare` and `start` within one budget.
- **`check`** takes one step of a stored run.
- **`stop`** first looks whether a run is stored. If none is, it answers `experiment_not_found`, writes no run and asks the runner nothing, also when another call stores the run in that moment (`test_a_stop_that_finds_no_run_starts_nothing_when_a_start_overlaps`). Otherwise, for a run that is not finished, it writes `cancel_pending` and asks the runner to cancel. A finished run is answered as stored: nothing is written and the runner is asked nothing.
- **`show`** answers the stored record. It reads no local file, changes no run and asks the runner nothing. It opens the path given, with no check of the account or the mode, and compares nothing with the store that the local file names. Given another store, or no `--storage`, it answers from that store, usually `experiment_not_found`, also when the run is in the named store. With no file at the path given, or one that cannot be looked at, it answers `experiment_not_found` too and makes no file or folder.

**Opening the store** can write, for `show` too.

- Every command that opens a store first finishes what an earlier command left undone for stored material: it can write or delete files in the folder `artifacts` beside the store file itself, also when the path given is a link to it ("One name for the store" under "Setting up").
- An empty file in the named place, of the right account and mode, becomes a store at the first call; for `show` the account and the mode do not matter. An SQLite file of another program there can get a store's tables too: the command looks only at SQLite's `user_version`, which is 0 in a file that never set it (read in the code, `_initialize` in `src/jevdrill/storage.py`).
- A store of an earlier version is upgraded in place, for `show` too, and there with no check of the account or the mode.
- A file that is taken away between the command's look at it and the opening is made anew, empty, and the answer is then `experiment_store_not_named` for `start`, `check` and `stop`, and `experiment_not_found` for `show`. The second look, after the opening, compares the device and the file number only. On a file system that gives the new file the number of the one removed, it passes, and the answer is then `experiment_not_found` for `start`, `check` and `stop` too.
- When `experiment_store_not_named` comes from the second look, it comes after the store was opened, and the opening may then have made the file, set SQLite's log, made or upgraded tables, and written or deleted files under `artifacts` (`test_a_store_that_is_another_file_once_opened`, for the answer).

Read in the code: `SQLiteStorage.__init__`, `_initialize`, `_initialize_discovery`, `_initialize_learning` and `recover_artifacts` in `src/jevdrill/storage.py`; `_file_identity`, `_experiment_run_store` and `run_comparison` in `src/jevdrill/application.py`.

No call waits for the comparison to finish. A host must send `check` until the run is finished, and in time for one of them to find it finished before `deadline_ms`. A run that no call begun before then finds finished can only end `canceled`, also when its work was done: the next `check` fails the first run check and asks `cancel`, and a receipt with `cleanup_verified` true at a `cancel` gives `canceled` (`test_the_next_check_asks_cancel`, `test_what_a_receipt_gives`).

**The start is asked at most once for a run,** by a `start` or by a later `check`, never by a `stop` and never by `show`. It can be never. When two `start` calls come at once, the one that does not store the run finds it stored and takes the step itself, so it can be the one that asks. Two calls at once cannot both ask (`test_the_start_is_asked_once_by_two_calls_at_once`).

**`running` is written before the runner is asked.** So `running` shows neither that the runner heard nor that it did not.

**One call at a time for a comparison.** A host must not send a call of `experiment-run` for a comparison while another call of `experiment-run` for it has not ended, whichever actions the two are, nor meanwhile another command that changes the comparison's run: among them `experiment` `cancel`, `experiment-execution` `advance` and `cancel`, `delete` of a task that proposed it, and `recovery` when it imports a bundle in which such a task is deleted. All hosts that use one store must keep to that together. Nothing checks it. What can follow otherwise, for example (read in the code, `run_comparison`, `Experiments._advance` and `_receipt`; no test shows the first two):

- A `check` that comes while the runner is being asked to start finds the run `running` and asks `poll`. So does a `start` that found no run at its first read and takes its step in that moment; a `start` that finds the run stored asks nothing. A runner that has not yet taken the `start` in answers `absent`, as it must. The run is then `cancel_pending`. A receipt that the first call gets for its `start` is then not stored: that call answers `experiment_concurrent_update` if the receipt passes its checks. The next `check` cancels the run.
- A second call that changes the stored run while a first one waits for the runner's answer to a `start`, a `poll` or a `cancel`: a receipt that the first then gets is not stored, and the first answers `experiment_concurrent_update` if the receipt passes its checks.
- A `stop` that finds no run while a `start` is admitting it answers `experiment_not_found` (`test_a_stop_that_finds_no_run_starts_nothing_when_a_start_overlaps`), and the run starts (read in the code).

A call has ended when its process has, also after exit 4 and when the command was ended from outside. The runner's program can go on after a command that was ended from outside on Linux and macOS, and after a call that did not end the runner's whole group, on macOS also because the helper was late ("Time"). A `check` sent before that program has taken the `start` in is answered `absent`, and the run is then `cancel_pending` though its start was good: the next `check` or `stop` asks the runner to cancel it (read in the code; no test shows it). A host that ends the command from outside while it asks the runner to start can so lose a run whose start was good.

### What is missing, and what each action then does

Every answer here is `denied` with the code shown. In the last three rows the `check` and `stop` columns are for a run that is `accepted` or `running`: a finished run is answered as stored, and a `cancel_pending` run is not checked.

|Missing|`start`, no run stored|`check`|`stop`|
|---|---|---|---|
|No file|`experiment_settings_disabled`|same|same|
|File refused|`experiment_run_file_refused`|same|same|
|Another store|`experiment_store_not_named`|same|same|
|Store or its folder refused|`experiment_store_refused`|same|same|
|No permission, or one that fails a check|Its code; nothing stored|Its code; writes `cancel_pending`, asks `cancel`|Not needed|
|Switch off|`experiment_settings_disabled`; nothing stored|Same code; writes `cancel_pending`, asks `cancel`|Not needed|
|`runner` null|`experiment_runner_unavailable`; nothing stored|Same code; `accepted` becomes `cancel_pending`, `running` stays|Same code; `cancel_pending` is written|

In the first four rows no run is changed and `record` is null, also for a `start` of a stored run. In the last three that `start` answers the record. A `check` of a `cancel_pending` run asks `cancel`, as `stop` does: a valid receipt is answered `recorded`, and with `runner` null the answer is `experiment_runner_unavailable`. With `runner` null a `check` of a stored, unfinished run answers `experiment_runner_unavailable` also when another check failed in the same call. `show` needs none of these.

**Deleting the file does not stop a run.** With no file, or a refused one, `check` and `stop` are refused before any store is opened. To have runs canceled, keep the file with its runner and set `experiment_enabled` false. The next `check` of each unfinished run then writes `cancel_pending` and asks `cancel`.

### The state of a run

|Stored status|`check`|`stop`|
|---|---|---|
|None|`denied`, `experiment_not_found`|same|
|`accepted`|Run checks, then readiness. Pass: writes `running`, asks `start`|Writes `cancel_pending`, asks `cancel`|
|`running`|Run checks. Pass: asks `poll`|Writes `cancel_pending`, asks `cancel`|
|`cancel_pending`|No check. Asks `cancel`, never progress|Asks `cancel`|
|`completed`, `incomplete`, `canceled`|Answers the record; writes and asks nothing|same|

When a check fails, the command writes `cancel_pending`, asks `cancel` in the same call, and answers `denied` with the reason, even if the run ends `canceled`. When the write fails, another call wrote first, `runner` is null or no time is left, no `cancel` is asked in that call. A later `check` or `stop` asks, if the run then still needs it: after another call's write there may be nothing left to cancel.

What a valid receipt gives. The answer is `recorded`, unless a check failed or a `start` was refused in this call: then it is `denied` with that reason, also when the `cancel` succeeds.

|`host_status`|`cleanup_verified`|After `start` or `poll`|After `cancel`|
|---|---|---|---|
|`running`|false|`running`|`cancel_pending`|
|`absent`|false|`cancel_pending`|`cancel_pending`|
|`completed`|true|`completed`|`canceled`|
|`failed`, `canceled`|true|`incomplete`|`canceled`|
|`completed`, `failed`, `canceled`|false|`cancel_pending`|`cancel_pending`|
|`absent`, `running`|true|Receipt refused|Receipt refused|

So a runner whose work has finished and whose cleanup is not done must answer `running` until it is, or the run ends `canceled`.

After `completed`, `failed` or `canceled` with `cleanup_verified` false, the run is `cancel_pending`. It keeps its place among the runs at once, also when its task is deleted, until a `cancel` is answered with `cleanup_verified` true.

What another answer gives:

|Answer|`prepare`, no run stored|`prepare`, run `accepted`|`start`|`poll`, `cancel`|
|---|---|---|---|---|
|Refusal|Its code; nothing stored|Its code; `cancel_pending`, asks `cancel`|Its code; `cancel_pending`, asks `cancel`|Its code; status stays|
|Text fails the credential check|`experiment_runner_text_refused`, else as a refusal|same|same|same|
|Fails its layout or checks|Its reason; nothing stored|Its reason; `cancel_pending`, asks `cancel`|`experiment_receipt_invalid`; stays `running`|`experiment_receipt_invalid`; status stays|
|None, unreadable, too large, or the program is refused|`experiment_host_unavailable`; nothing stored|Same code; `cancel_pending`, asks `cancel`|Same code; stays `running`|Same code; status stays|

If the `cancel` that follows a failed check also fails, the answer has the cancel's reason alone. If the `cancel` that follows a refused `start` fails, the answer has the start's reason alone. If another call writes the run while the receipt of either `cancel` is being stored, the answer has `experiment_concurrent_update` alone.

**After the task is deleted.** For a run, "the task is deleted" means on this page that any task that proposed the comparison was deleted, the first proposer or a later one (read in the code, `_purge_task` in `src/jevdrill/storage.py`). Once the proposal was withdrawn, because its first proposer opted out of learning, only the deletion of the task in the run's `task_id` is sure to find the run. After that, a run that was `accepted`, `running`, `completed` or `incomplete` is `cancel_pending` with no receipt, and the next `check` or `stop` asks `cancel`. So a runner must answer a `cancel` for a run that had finished. Neither `delete` nor a recovery import tells a runner of the deletion (`test_delete_reaches_no_runner`, `test_recovery_import_reaches_no_runner`). So a host must itself send `check` or `stop` for each run of a comparison that the task proposed, a finished run too, with the id it kept and with the local file and the run's own runner in place. A `canceled` run stays so, and nothing is asked. From then on a receipt is checked, but neither stored nor answered. Once `canceled`, the run has `task_id` `00000000-0000-0000-0000-000000000000` and `experiment_digest` `0000000000000000000000000000000000000000000000000000000000000000`.

Read in the code: `Experiments.execute`, `_advance`, `_receipt`; `_cancel_experiment` in `src/jevdrill/storage.py`. Tests: `tests/cli/test_experiment_run.py`; `tests/experiments/test_execution.py`, in its own process.

## Every reason

In order: the first check that fails is the reason, unless `runner` is null ("What is missing, and what each action then does"), the `cancel` that follows fails, or another call writes the run (both under "The state of a run").

**Before the run is read** (for `show`, the first and the last alone):

|Reason|When|
|---|---|
|`command_version_mismatch`|The number sent is not the command's version|
|`experiment_settings_disabled`|The local file or its folder is missing|
|`experiment_run_file_refused`|The file is there and is refused, or its place cannot be worked out. An unsafe folder is refused also when no file is in it|
|`experiment_store_not_named`|The store given is not the one named; one does not exist or cannot be looked at; or the file was replaced while it was opened|
|`experiment_store_refused`|The store or its folder does not belong to the account, or is writable by group or others (Linux, macOS), or can no longer be looked at|
|`experiment_not_found`|No run is stored and, for `start`, no comparison either. For `show`, also when the store does not exist or cannot be looked at|

**Admission, first part:** `experiment_not_proposed` (comparison canceled), `experiment_recovery_authority_unreconciled` (project restored from a bundle).

**Permission checks,** at admission and at each `check`:

|Reason|When|
|---|---|
|`experiment_authority_unavailable`|No permission|
|`experiment_settings_disabled`|The switch is off|
|`experiment_disabled`|`enabled` is false|
|`experiment_authority_scope_mismatch`|A scope field differs from the request's|
|`experiment_authority_expired`|`expires_at` is before the run's deadline|
|`experiment_task_not_authorized`|The task is not in `task_ids`|
|`experiment_background_not_authorized`|`background_allowed` is false. A run that this command admits always needs it. A stored run is checked with the `background` value that was stored with it|
|`experiment_execution_path_not_authorized`|The path is not allowed|
|`experiment_isolation_not_authorized`|The `isolation_ref` is not allowed|
|`experiment_candidate_not_authorized`|Plan by plan: the provider or harness is not allowed|
|`experiment_model_revision_required`|In the same pass: no `resolved_model_revision`|
|`experiment_limit_exceeds_authority`|The comparison's `max_candidates`, `max_concurrency`, `max_duration_ms`, `cpu_limit` or `memory_limit_bytes` is above the permission's|

**Then, at admission,** `experiment_context_deleted_or_opted_out`: the task was deleted or opted out of learning after this call had read the comparison, or the store, written by an earlier version, still has the comparison of a task that opted out. Otherwise the comparison is gone with the deletion or the opt-out, and the answer is `experiment_not_found` (read in the code, `Experiments.execute`).

**Readiness checks,** at admission and again before the start:

|Reason|When|
|---|---|
|`experiment_runner_unavailable`|`runner` is null|
|`ExperimentReadiness: schema violation (<rule>)`|The layout fails. `<rule>` is the name of a JSON Schema rule, and a host must not match on it. A time that is not in the form under "Units" gives `format`, or `pattern` when it does not end in `Z`. For an unsafe number the whole reason is `integer exceeds portable exact range`, and for half of a surrogate pair it is `invalid Unicode scalar` (`test_the_reason_of_a_readiness_that_is_refused`)|
|`experiment_readiness_expired`|`expires_at` is before `run_deadline_ms`|
|`experiment_context_unavailable`|`context_available` is false, or `context_hash` differs|
|`experiment_local_execution_required`|`local_only` is true and `local_execution` false|
|`experiment_isolation_mismatch`|`isolation_ref` differs|
|`experiment_plan_binding_mismatch`|A digest, or a plan's `harness_id` or `execution_target_id`, differs|
|`experiment_capability_mismatch`|A needed capability is not in both lists (below)|
|`experiment_resources_unavailable`|CPU or memory is below the comparison's limit, or `max_concurrency` is 0|
|`experiment_spend_bound_unverified`|`spend_bound_verified` is false|
|`experiment_raw_usd_cap_required`|A per-run limit is null or not in USD|
|`experiment_cost_exceeds_limit`|`upper_cost_microusd` is above the smaller per-run limit|

Always needed: `bounded_execution`, `durable_dispatch`, `cancel_before_start`, `verified_cleanup`, `shadow_side_effects_disabled`. On `internal` also `restricted_container` and `network_disabled`. And each plan's `required_capabilities`. The command checks only that the runner declares these names in both lists, `network_disabled` too. It does not check that the runner does what a name says.

**Admission, last part:**

|Reason|When|
|---|---|
|`experiment_raw_usd_cap_required`|A `daily_spend`, the permission's or the comparison's, is null or not in USD|
|`experiment_recovery_authority_unreconciled`|The project was restored since the first part|
|`experiment_clock_regression`|The clock is behind the project and workspace's last admission|
|`experiment_changed_before_admission`|The stored comparison is gone or changed|
|`discovery objective deleted`|The objective of a discovery that a `route` for the task was linked to was deleted|
|`experiment_context_changed`|The task's routes or events are not as at the proposal|
|`experiment_concurrency_exhausted`|The unfinished runs, in one count, have reached the limit ("How the limits are counted")|
|`experiment_budget_exhausted`|The total or the day's sum would pass its limit. The reason does not say which|

The code has five more reasons at this place that a store written by this version does not give: `task_deleted`, `experiment_context_deleted_or_opted_out`, `experiment_authoritative_task_required`, `linked discovery unavailable` and `linked discovery invalid` (read in the code).

**Run checks,** at each `check` of an `accepted` or `running` run:

|Reason|When|
|---|---|
|`experiment_deadline_or_clock_invalid`|The deadline has come, or the clock went back|
|`experiment_context_changed`|The comparison is gone; or, since the proposal, the task opted out or got a new route or reported event, or a discovery it is linked to was deleted|
|The permission checks|As above|
|`experiment_authority_changed`|Any field of the permission changed|
|For `accepted`, the readiness checks|As above|
|`experiment_cost_bound_increased`|The top cost is above `reserved_microusd`|

The code has one more reason at this place that a store written by this version does not give, `experiment_context_deleted`: a deletion makes the run `cancel_pending` in its own step (read in the code).

**Receipt checks,** all `experiment_receipt_invalid`: the layout; the token and the digest equal the record's; `absent` and `running` have `cleanup_verified` false, no candidates and no preference; the two preference fields are both given or both null. Unless the task was deleted: each result and the preference name one of its plans, no plan twice; `evaluator_ref` and `rubric_revision` equal the comparison's; `completed` has one result for every plan, each `completed`. Some names in `acceptance_checks` are checked as if each were the field of that name (read in the code, `_semantic_rules`). `envelope`, `optional_guidance`, `minimum_batch`, `experiment_state` and `guidance_refs` fail the receipt. `share_user_wide` fails it when it is true, unless `local_analysis_enabled` is there and true too. `supersedes_event_id` fails it when `event_id` is there with the same value. `code`, `counting_semantics`, `schema_version` and `details` are checked so and pass. A runner must use none of these names there.

**At any step:** `experiment_concurrent_update` (this call's own write of the run lost to another call's; `record` is the stored one, read again after that write), `experiment_host_unavailable` (no answer, or the program fails a check or does not start), `experiment_runner_text_refused`, and the runner's own code. No code of JEV Drill's begins `runner_`. JEV Drill's own reasons contain no path and nothing of the file.

Read in the code: `src/jevdrill/experiments.py`, `src/jevdrill/storage.py`, `src/jevdrill/contracts.py`, `src/jevdrill/integrations/account_file.py`. For part: `tests/experiments/test_execution.py`, `tests/experiments/test_experiment_limits.py`, `tests/cli/test_experiment_run.py`. `test_no_own_reason_begins_runner_`.

## Talking to the runner

- **Start.** One process per step: `program` with `arguments` as a list, no shell, no search of `PATH`. The working folder is the program's. The environment has only `TMPDIR` (Linux, macOS) or `SYSTEMROOT`, `WINDIR`, `TEMP`, `TMP` (Windows), where set. A runner must find its credentials itself, for example in a file whose path is in `arguments`.
- **`SIGCHLD`.** On Linux and macOS a host must not start the command with the signal for an ended child, `SIGCHLD`, ignored: no runner is then started, and the runner's answer counts as none (`test_a_caller_that_ignores_the_end_of_its_children_gets_no_answer`).
- **Call.** One `ExperimentRunnerCall`, JSON in UTF-8, on standard input, which the command always closes after the call. It has no size limit. A runner must accept any JSON spelling of it, such as any order of keys and `\u` escapes, and must not depend on a newline at the end. A runner that closes its standard input early does not fail the call for that, and the command does not wait until the whole call is written (`test_program_exits_without_reading_input`). A runner must read its input to the end before it acts on a call.
- **`answer_within_ms`** is taken before the program is checked and started, so less is left when a runner reads it, and less than 1 ms can be left when the program starts. With less than 1 ms left when it is taken, no call is made.
- **Answer.** On standard output: UTF-8 JSON, one object, no key twice, nested at most 64 deep, no NaN or infinity, at most 1,000,000 bytes. An output that breaks one of these, such as a key twice, too deep or not an object, is no answer (`experiment_host_unavailable`), and so is a refusal that fails its layout. Any other object that fails its layout is in the row "Fails its layout or checks" under "What another answer gives" (`test_no_answer`, `test_an_answer_that_fails_its_layout_or_its_checks`). The answer is complete at end of output, so no process may keep standard output open. The runner's program must itself have ended before the time is over too. Closing standard output is not enough: a program that wrote its answer and works on past the time loses it, and the command exits 4 (read in the code, `_exchange` and `_exit_status`; `test_exit_after_closing_output` for a program that ends in time).
- **Depth.** The outermost object is depth 1. An object or a list directly inside depth n is depth n + 1. Other values add none.
- **A receipt is no answer if it is too large:** if the record that was sent in the call, with that receipt in it, written as the command writes its answer, would be over 990,000 bytes. The size is counted before the receipt changes the record's status and time. The command writes compact JSON with every character outside ASCII as `\u` escapes, so such a character takes 6 bytes, or 12 above U+FFFF (`main` in `src/jevdrill/cli.py`). A runner cannot compute that size exactly, so it must keep a receipt well under it. See the last row under "What another answer gives".
- **Long strings.** That size counts the record's `harness_id`, which is that of the readiness and of the candidate plans, and the comparison's `evaluator_ref` and `rubric_revision`, which every result repeats. With a record near 990,000 bytes no receipt is small enough, and when the answer with the record would be over 1,000,000 bytes every action on the run exits 4, `show` too. So a host and a runner must keep these strings short (read in the code, `ProcessRunner._ask`, `_experiment_run_result` and `main`).
- **Exit 0:** `ExperimentReadiness` for `prepare`, else `ExperimentHostReceipt`. **Exit 2:** `ExperimentRunnerRefusal`. **Anything else** is no answer.
- **Standard error** goes to the null device.
- **After every call** what is left in its group is sent a kill: a new session on Linux and macOS, a job on Windows. Work that goes on must run in a program already running, or in a process that left the group (its own session; on Windows, created to break away from the job) and closed its standard streams. JEV Drill sends that work nothing. `test_program_that_leaves_the_group_survives_the_call` shows it for one program with its standard streams on the null device, after a call that was answered: on Linux and macOS a program in a session of its own, on Windows one that broke away from the job.
- **Runner text** is `preference_reason`, the names in `acceptance_checks`, the `measurements`, the `harness_id` of a readiness, which the record keeps, and the refusal code. A receipt that passes the credential check, its own checks and the size limit is returned as given and stored in the record, unless the task was deleted, another call wrote first or the store failed. A refusal's code is never stored. It is the answer's reason, unless a later failure in the same call takes its place: a `cancel` that fails after a refused `prepare` of an `accepted` run, or another call's write.
- **A record that another program stored.** The command checks what a runner answers in the command's own calls; a Python program that uses `Experiments` with a runner of its own can store a receipt that never passed the credential check, and every action, `show` too, answers that record as it is stored.

`tests/experiments/test_runner_process.py`, `tests/cli/test_experiment_run.py`: `test_no_answer`, `test_an_answer_at_depth_64_is_read`, `test_a_receipt_too_large_for_the_answer_is_no_answer`, `test_without_a_millisecond_left_no_call_is_made`. The time of the call, what is left out of the size and the record of another program: read in the code, `ProcessRunner._ask` in `src/jevdrill/integrations/runner_process.py`, `_CheckedRunner` and `_experiment_run_result` in `src/jevdrill/application.py`, `Experiments._receipt`.

## What a runner must and must not do

**At every step** a runner must:

- answer within `answer_within_ms`, counted from its own start at the latest. That is an upper bound: the time began before the program was started, so an answer that uses all of it comes too late;
- refuse a `command_version` or `schema_version` it does not know, with exit 2 and a `runner_` code, doing nothing;
- when it reads no complete call, start no work, spend nothing, and exit with neither 0 nor 2;
- write no text of a call to a log it does not control: JEV Drill does not check the stored comparison's text for secrets again;
- put no secret in a readiness, a receipt or a refusal: the credential check misses some, and the text is answered;
- trust no file named in `arguments`: JEV Drill checks none of them.

**`prepare`** is a question. A runner must:

- start, upload and spend nothing, each time, and expect it any number of times: at admission, and at every `check` of an `accepted` run;
- compute `context_hash` and the plan digests over what it has, and never copy them from the call;
- declare only capabilities it enforces;
- state `local_execution` true only if the run sends nothing off this computer. The call does not carry the permission's `local_only`;
- keep the run to what it states here, such as sending nothing off the computer, and check it again at `start` from what it has: the `start` call carries no readiness, and nothing ties a `prepare` to a `start`.

**At `start`** a runner must:

- keep the `dispatch_token` before it begins, and begin nothing for a token it has already seen started or canceled;
- keep which tokens it has started and canceled so that they outlast its own restart, and decide a `start` and a `cancel` for the same token one after the other, also when two of its processes run at once;
- keep the whole run, all plans together, to `reserved_microusd`, and keep it to `deadline_ms` and to the comparison's `limits`, because JEV Drill does not.

**At `poll` and `cancel`** a runner must:

- never start work;
- answer `absent` to a `poll` for a run it never saw. That is a run whose `start` it has not taken in, also when it has kept a `cancel` for it. The command sends no `poll` for a run after it has asked a `cancel` for it, unless two calls for the run overlap;
- keep a `cancel` for a run it never saw, so that a late `start` does nothing, whatever it answers. It answers `canceled` with `cleanup_verified` true only if it can tell such a run from one it has forgotten. If it cannot, it must answer `absent`;
- not wait for a cancel past its time: it answers `running`, and is asked again only when the host next sends `check` or `stop`;
- report `cleanup_verified` false until nothing of the run is running or spending and nothing can still start;
- keep what it needs until it has answered `cleanup_verified` true, and keep the token and that answer after it: a `cancel` can come again, also for a run that had finished. JEV Drill never tells it to forget. At a `cancel` it may erase what the run made: an answer `canceled` with `cleanup_verified` true, no candidates and no preference passes the receipt checks;
- at a `cancel`, stop the run's work wherever it runs, also work it moved out of the call's group: JEV Drill reaches that work through `cancel` alone.

**`absent` to a `cancel`** is accepted and never ends the run: it stays `cancel_pending` and keeps the place it has among the runs at once, until a `cancel` is answered with `cleanup_verified` true. No command ends it without the runner.

**`arguments` must contain no key and no other secret:** on many systems other accounts can read a process's arguments.

What the command does: read in the code, `Experiments._advance` and `_receipt`.

## Time

- **The budget.** The command does not wait past its budget for the local file, the system to start the program, or the runner, except as this section says. A local file not read by the end of the budget gives exit 4, not `experiment_run_file_refused` (`test_a_read_that_is_not_done_in_time_is_not_a_refusal`).
- **The command's own steps in the system.** The command looks at its clock between steps, and a step inside the system is not cut off. Some can last longer than the budget, among them: looking up the home folder for the default store, which is done for every call, also when `--storage` is given; loading the command's own modules after the request is read; opening, reading or writing the store on storage that does not answer; and writing the answer or the line on standard error to a host that does not read them. The last look at the clock comes before the answer is written. All of this is so for every command of JEV Drill (read in the code: `_connect` in `src/jevdrill/storage.py`, `_default_storage`, `_write_line` and `main` in `src/jevdrill/cli.py`).
- **Making a process on macOS.** On macOS the making of a new process is one step during which the command cannot give up, for the helper process below and for the runner's program alike; everything after that step it gives up on in time (read in the code, `_start_killer` and `_start_program`).
- **Closing the pipes.** On every system, when the command closes its pipes to a program that was started late, and when the command itself ends and the system closes what is open, the system can make that wait while a program of the runner's group is in the middle of a copy to or from the pipe and cannot finish it. No test shows this.
- **The end of a call.** The kill is sent, and the command waits up to 500 ms after each call, also when that goes past the budget. It does not promise what the system does after that. When the system refuses to end the group, the call fails, also after the runner has answered: the answer is then as for no answer. On macOS one refusal is not enough for that (below). A program in the group that runs under another account is not ended, and the command may not notice it (read in the code, `_finish`).

**On macOS a helper process sends the kill,** never the command itself (`test_darwin_calling_process_sends_no_group_kill`).

- **Its start.** It is started before each runner, and the runner is started only when the helper has said that it is ready (`test_darwin_killer_is_started_before_the_program`). Its start counts inside the call's time, so a runner on macOS has that much less of it. When the helper cannot be started, the runner is not started and the call fails (`test_darwin_killer_that_cannot_start_starts_no_program`).
- **The kill.** At the end of a call the command starts nothing. It tells the helper the group and waits for it within the 500 ms. The helper sends the kill several times, a millisecond apart, until the system has refused twice in a row, says that the group is gone, or 300 ms are used (`test_darwin_group_kill_repeats_before_reaping`, with stand-ins for the system's answers).
- **The check after the kill.** When the system refuses every kill, the command has the runner's program collected, and then the helper asks once whether anything of the group is left (`test_darwin_killer_looks_only_after_the_second_line`). If the group is gone, the call does not fail. If something is left, or the program is not collected in time, the call fails (`test_darwin_group_permission_error_after_reaping`, `test_darwin_leader_not_collected_gets_no_look`; all three with stand-ins).
- **A program that nobody has collected.** A call also fails, as for a group that the system refuses to end, when the system refused every kill and a program of the group that has ended is not yet collected. That lasts longer when that program's parent has left the group and never collects it. When one kill of the series was delivered, the helper reports an ordinary ending, and the call does not fail for such a program (read in the code, `_kill_group` and `_serve_killer`; `test_darwin_group_kill_repeats_before_reaping`, with stand-ins).
- **A late helper.** When the helper is late with the kill or with its question, the call fails within its time, also after the runner has answered, and the command does not say that the group is gone (`test_darwin_late_helper_fails_the_call_in_time`, `test_darwin_late_look_fails_the_call_in_time`). The runner's group may then go on, and the helper may still be in the system after the command has ended (read in the code, `_finish_with_killer`).
- **A gap.** On macOS a program whose creation is in flight at the kill, inside a program of the group that is itself ending, can survive, and the command does not notice; a program that keeps starting copies of itself and exiting can do the same and can outlast the 500 ms. No test shows this, and JEV Drill's code cannot: it is read in the system's published source.

**Starts and ends out of time, on every system:**

- If the program has not started when the budget ends, the call fails and the program is sent nothing. If it starts later and the command still runs, the command tries to end it at once (`test_start_returning_after_deadline_is_ended`). The command can end before it has sent that kill. The program then finds an empty standard input (`test_delayed_interpreter_after_caller_exits_reads_no_input`, on Linux).
- On Linux a program on which another process has a write lease is refused (`test_write_lease_on_program_is_refused`).
- An interrupt during a call is acted on when the call has ended, at the latest at the end of the budget plus 500 ms, apart from the steps that this section says are not cut off. The command then prints the interrupt's body and exits 4, also when the runner had answered in time, and that answer is not used (`test_interrupt_after_handover_ends_the_group`, `test_exit_4_for_an_interrupt_during_a_call`). On Windows the command asks the system, when the program is made, only that it does not run yet: no process group and no console of its own (read in the code, `_start_program`). No test shows what an interrupt at the host's console then does to the runner's program.
- If a signal ends the command outright during a call, on Linux and macOS the runner's group may go on. On Windows the job is set to end with the command, except work that broke away (read in the code).
- On Windows the program is made in a state in which it does not run, then put into the job, then let run; if the command ends between the making and the putting, because its budget ran out while the system was making the program, the program is outside the job, has run nothing, is sent nothing and stays until someone ends it (read in the code: `_start_program` in `src/jevdrill/integrations/runner_process.py`, with the function `launch` inside it).

The tests are in `tests/experiments/test_runner_process.py`, `tests/cli/test_experiment_run.py` and `tests/cli/test_experiment_run_file.py`.

## Exits

When `experiment-run` ends by itself it exits 0, 2 or 4, and nothing else, once its name is read and apart from what stands under the table. A host must read standard output and standard error as they come, or the command can wait on a full pipe past its budget ("Time"). The exit code then says how the body is read: only exit 0 prints an `ExperimentRunResult`.

|Exit|Printed|When|
|---|---|---|
|0|`ExperimentRunResult`|The request was handled. A failed or unreadable runner answer within the budget is here: `denied`, `experiment_host_unavailable`, with the stored record if any|
|2|`{"schema_version": "1", "status": "invalid", "code": "invalid_input"}`|Arguments or a request in another form, or refused by the credential check. A store of a later version, or another fault of the kind that the code reports as an invalid value. Never after a runner was asked|
|4|`{"schema_version": "1", "status": "storage_failure", "code": "infrastructure_failure"}`|The budget ended, also during a runner's call. The store failed. The answer is over 1,000,000 bytes. Any fault inside the command after a runner was asked, and any other fault before|
|4|`{"schema_version": "1", "status": "canceled"}`|An interrupt|

Of what the command prints, only `ExperimentRunResult` has `command_version`. The first exit 4 also writes `jevdrill: <exception class> after <n> ms` on standard error.

Exit 4 does not say whether the runner got the call or something was written. `show` gives what was written.

- **A call refused before the command's name is read,** such as one with a budget that is no number written before the name, a short form of an option that fits two options, or an option with no value, is no command's: it gets the body and exit 2 of the table when the answer can be written, and what Python gives when it cannot, as every command's refused call does (`test_a_refused_call_that_is_not_the_commands_is_answered_as_before`).
- **An answer that cannot be written,** because standard output is closed or its reader is gone, is exit 4 with nothing more on standard output or standard error (`test_an_answer_that_cannot_be_written_is_exit_4_and_nothing_more`, `test_without_standard_output_the_exit_is_4`).
- **The help.** `experiment-run -h` and `--help` print the parser's help, not a result, and exit 0.
- **A help that cannot be written.** The exit code can then be the interpreter's own, 120.
- **No standard input at all.** When the command is started without one, Python writes a traceback of a thread on standard error, and the command exits 4 at the end of its budget.
- **An interrupt while the answer is being written** can leave a part of a line; nothing follows it, and the exit is 4.

`tests/cli/test_experiment_run.py`. The last four, and what is said of standard error: read in the code, `main`, `_input` and `_write_line` in `src/jevdrill/cli.py`.

## How the limits are counted

- A run's `reserved_microusd` is counted from admission. A canceled run, and one whose task was deleted, still count.
- The total may not pass `total_spend_microusd`, nor the day's sum the smaller `daily_spend` of the comparison and the permission. The day's sum starts again at the UTC day. Both are per project and workspace.
- Runs at once are one count of the unfinished runs that are of the project and workspace or have the same `harness_id`: those that are `accepted`, `running` or `cancel_pending`. The limit is the smaller `max_concurrency` of the comparison and the readiness. The deletion of its task frees the place of a run that was `accepted`, and a run that was `completed` or `incomplete` takes none. A run that was `running` or `cancel_pending` keeps its place until it is `canceled`.
- The counts are kept in the one store the file names. They count top costs the runner states, not money spent.

Read in the code: `admit_experiment` and `_cancel_experiment` in `src/jevdrill/storage.py`. `test_spend_reservations_survive_deletion_and_daily_rollover`, in its own process.

## What JEV Drill cannot tell

- **Whether the runner's statements are true.** A receipt's `measurements` and `acceptance_checks` are the runner's word, and nothing checks that a plan was carried out.
- **Who wrote the local file.** Whoever starts the command with an environment of their choosing can still run their own code inside it, as any program on the same account can. JEV Drill does not defend against that.
- **What the same account changes.** Its programs, the runner too, may be able to rewrite the file, the program and the store, and so reset the counts.
- **Who delayed a start.** A program on the same account, or the administrator, can delay the start of the runner's program.
- **Not checked:**
  - the folders above the local file's, the store's and the program's folders, which are followed, links among them, so another account that can write one of them can hide the file or point the place at another folder of the same account;
  - the folder in which a link to the store stands: only the folder of the file that the link leads to is checked;
  - the store after the check: its path is resolved once, at the opening, which comes after the check, and every connection after that is made by the resolved path again. So an account that can write the folder in which a link to the store stands can still make the opening lead to a file that nobody checked, but a link changed after the opening no longer moves a later connection. An account that can write a folder above the store can make a later step of the same command work in such a file, also after the opening;
  - on macOS, a permission given by an access list, because only the account and the mode are read;
  - other names of the local file (hard links), and files named in `arguments`;
  - on Windows, which account the file, the program, the store and their folders belong to, and who can write them.
- **Whether data stays on the computer.** On both execution paths a runner may send plans and material to outside services, unless `local_only` is true.

Read in the code: for "Not checked", `_same_file` in `src/jevdrill/integrations/account_file.py`, `_experiment_run_store` in `src/jevdrill/application.py`, and `SQLiteStorage.__init__` and `_connect` in `src/jevdrill/storage.py`.

## What this page does not show

That any host or runner meets it. The tests use a stand-in runner that is not in the installed package, and reach no outside AI service, network or money. Tests that write the local file in its real place run only in GitHub Actions. Read in the tests.
