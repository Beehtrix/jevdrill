"""Where the class that starts a runner's program is named and built."""

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
NAME = "ProcessRunner"
MODULE = ROOT / "src/jevdrill/integrations/runner_process.py"
APPLICATION = ROOT / "src/jevdrill/application.py"
COMMAND = ROOT / "src/jevdrill/cli.py"


def files():
    return sorted(path for folder in ("src", "scripts") for path in (ROOT / folder).rglob("*.py"))


def named(tree):
    return [node for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id == NAME]


def test_only_run_comparison_builds_the_process_runner():
    assert {MODULE, APPLICATION, ROOT / "scripts/check_import_boundaries.py"} <= set(files())
    assert [path for path in files() if NAME in path.read_text(encoding="utf-8")] == [
        APPLICATION,
        MODULE,
    ]
    module = ast.parse(MODULE.read_text(encoding="utf-8"))
    assert named(module) == []

    tree = ast.parse(APPLICATION.read_text(encoding="utf-8"))
    (function,) = [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef) and node.name == "run_comparison"
    ]
    assert {id(node) for node in named(tree)} == {id(node) for node in named(function)}
    built = [
        node
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == NAME
    ]
    assert len(built) == 1


def test_only_the_application_names_the_module_and_only_the_command_the_function():
    texts = {path: path.read_text(encoding="utf-8") for path in files()}
    others = [path for path in texts if path != MODULE]
    assert [path for path in others if "runner_process" in texts[path]] == [APPLICATION]
    assert [path for path in texts if "run_comparison" in texts[path]] == [APPLICATION, COMMAND]
