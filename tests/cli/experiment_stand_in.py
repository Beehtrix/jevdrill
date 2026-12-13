"""A replay stand-in for the `experiment` and `experiment-execution` commands. Not the command.

A test aid. It is not in the installed package, and the installed `jevdrill` command does not
know it. Run it with one request on standard input:

    python -P tests/cli/experiment_stand_in.py [--storage PATH] [--remaining-budget-ms N] COMMAND

COMMAND is `experiment` or `experiment-execution`. The two options may come before it in either
order and more than once. Each takes the argument after it as its value, and no value is read.
The answers come from the rows of `tests/contracts/fixtures/experiment.json`. This file holds
the names of six rows and no copy of a row.

- A request equal to one of the three request rows named in PAIRS: the paired result row on
  standard output, as one line of JSON, and exit 0. All three are `experiment` requests. No
  pair is held for `experiment-execution`.
- A request equal to a row that the command's request contract refuses, or input that
  Python's `json` does not read as one object with no key given twice, from at most 1,000,000
  bytes of UTF-8: the `invalid_input` body and exit 2. In the test the installed command,
  with its default budget and a store it can open, prints that body and exits 2 for every
  refused row and for five inputs of that kind.
- Anything else, arguments other than the form above among them: nothing on standard output,
  one line on standard error, and exit 64. The installed command's entry function returns 0, 2,
  3 or 4, never 64. The stand-in has no validator, so 64 does not say whether the installed
  command would take the request or refuse it.

Equal means the same JSON value, with an object's keys in any order. `1`, `1.0` and `true` are
three values.

Where it differs from the installed command:

- It has no store. It gives the same answer whatever was sent before. The installed command's
  answer depends on what its store holds: the three results are its answers when the three
  requests are sent in the order of PAIRS to a store that holds the proposal's task and no
  proposal.
- It does not read the values of `--storage` and `--remaining-budget-ms`. It opens no store
  and keeps no time, and it never exits 3 or 4.
- The installed command reads both values. Given a budget that is not a whole number above
  zero, it prints the `invalid_input` body and exits 2 before it reads a request. Given a
  store it cannot open, it exits 4 for a request it has read. The stand-in gives the answers
  above whatever the two values are, so exit 0 from it does not show that the installed
  command would take those values.
- Its printed line is the same JSON object as the installed command's. The keys may be in
  another order.

It imports `json`, `sys` and `pathlib` and nothing else. It reads standard input and one file,
the rows, and writes to standard output and standard error only. It runs no comparison, and
neither of the two commands it stands in for runs one. The command `experiment-run` runs one
through a runner that the host supplies, and the answers here show nothing about it.
"""

import json
import sys
from pathlib import Path

ROWS = Path(__file__).resolve().parents[1] / "contracts" / "fixtures" / "experiment.json"
MAX_INPUT_BYTES = 1_000_000
INVALID = {"schema_version": "1", "status": "invalid", "code": "invalid_input"}
NO_STORED_ANSWER = 64
IGNORED = ("--storage", "--remaining-budget-ms")
# Each command's request contract, and its pairs: a request row's id, then a result row's id.
REQUESTS = {"experiment": "ExperimentRequest", "experiment-execution": "ExperimentExecutionRequest"}
PAIRS = {
    "experiment": (
        ("experiment-proposal-valid", "experiment-result-recorded"),
        ("experiment-inspect-valid", "experiment-result-listed"),
        ("experiment-cancel-valid", "experiment-result-canceled"),
    ),
    "experiment-execution": (),
}


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _form(value):
    """One text for one JSON value: keys sorted, and `1`, `1.0` and `true` kept apart."""
    return json.dumps(value, sort_keys=True)


def _command(arguments):
    rest = list(arguments)
    while len(rest) >= 2 and rest[0] in IGNORED:
        del rest[:2]
    return rest[0] if len(rest) == 1 and rest[0] in PAIRS else None


def main(arguments):
    command = _command(arguments)
    if command is not None:
        raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        try:
            if len(raw) > MAX_INPUT_BYTES:
                raise ValueError("input too large")
            request = json.loads(raw.decode("utf-8"), object_pairs_hook=_object)
            if not isinstance(request, dict):
                raise TypeError("JSON object required")
            sent = _form(request)
        except ValueError, TypeError, RecursionError:
            print(json.dumps(INVALID))
            return 2
        rows = json.loads(ROWS.read_text(encoding="utf-8"))
        payloads = {row["id"]: row["payload"] for row in rows}
        for asked, answered in PAIRS[command]:
            if _form(payloads[asked]) == sent:
                print(json.dumps(payloads[answered], separators=(",", ":"), allow_nan=False))
                return 0
        for row in rows:
            refused = row["contract"] == REQUESTS[command] and not row["accepted"]
            if refused and _form(row["payload"]) == sent:
                print(json.dumps(INVALID))
                return 2
    sys.stderr.write("experiment stand-in: no stored answer\n")
    return NO_STORED_ANSWER


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
