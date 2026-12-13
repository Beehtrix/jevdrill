"""The sha256 digests of six schema files, listed by version number, against the files."""

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "tests/contracts/experiment-run-version.json"
NAMES = [
    "ExperimentHostReceipt.json",
    "ExperimentReadiness.json",
    "ExperimentRunRequest.json",
    "ExperimentRunResult.json",
    "ExperimentRunnerCall.json",
    "ExperimentRunnerRefusal.json",
]


def lf_bytes(path):
    """A file's bytes with CRLF line endings read as LF, so CRLF and LF give one digest."""
    return path.read_bytes().replace(b"\r\n", b"\n")


def versions():
    return json.loads(lf_bytes(VERSIONS))


def test_file_is_written_in_one_form():
    text = lf_bytes(VERSIONS).decode("ascii")
    assert text == json.dumps(versions(), indent=2, sort_keys=True) + "\n"


def test_versions_are_counted_from_one():
    listed = versions()
    assert listed
    assert set(listed) == {str(number) for number in range(1, len(listed) + 1)}


def test_newest_version_lists_the_six_schema_files_with_their_digests():
    listed = versions()
    newest = listed[max(listed, key=int)]
    assert sorted(newest) == NAMES
    for name in NAMES:
        assert newest[name] == hashlib.sha256(lf_bytes(ROOT / "schemas" / name)).hexdigest(), name
