"""lint-python: ruff, then Pyright, over the paths given, and what fails a run.

lint-python takes paths and flags. Flags are ruff's, and reach only ruff. No path checks the conventional source
folders. Both tools report, and a finding of either fails the run, a Pyright warning included. Pyright is the version
bao-base's environment pins, run from that environment. It resolves imports in that environment and makes no network
request.

Each test runs lint-python through `./run` on files written for it, with the real ruff and Pyright. A test that changes
the PATH or the environment runs lint-python's entry point instead: uv puts bao-base's environment, which holds the
pinned tools, before the PATH it is given.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE

RUN = BAO_BASE / "run"
# the folder of the environment's commands, which holds lint-python's entry point and the tools it runs
ENVIRONMENT = Path(sys.executable).parent
ENTRY_POINT = ENVIRONMENT / "bao-lint-python"

CLEAN = "count: int = 1\n"
# a type error, and the Pyright rule that reports it
TYPE_ERROR = 'count: int = "one"\n'
TYPE_ERROR_RULE = "reportAssignmentType"


def run_lint_python(cwd, *arguments, env=None, command=(str(RUN), "lint-python")):
    """Run lint-python with these arguments in `cwd`, started by `command`; return its exit status and its output, both
    streams in the order written."""
    done = subprocess.run(
        [*command, *map(str, arguments)],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
        env={
            **os.environ,
            # lint-python's own lines are logged at the default verbosity; a quiet run of the suite exports a lower one
            "BAO_BASE_VERBOSITY": "0",
            **(env or {}),
        },
    )
    return done.returncode, done.stdout


# --- what fails a run ------------------------------------------------------------------------------------------


def test_a_type_error_fails_the_lint(tmp_path):
    # Pyright checks the file, and its finding fails the run
    (tmp_path / "subject.py").write_text(TYPE_ERROR)
    status, output = run_lint_python(tmp_path, "subject.py")
    assert status != 0
    assert TYPE_ERROR_RULE in output, output


def test_code_without_findings_passes_the_lint(tmp_path):
    # the control: without it, a lint that fails every file would pass the test above
    (tmp_path / "subject.py").write_text(CLEAN)
    status, output = run_lint_python(tmp_path, "subject.py")
    assert status == 0, output


def test_a_pyright_warning_fails_the_lint(tmp_path):
    # a warning is dealt with, as a compiler's is. An expression whose value is unused is a warning at the standard level.
    (tmp_path / "subject.py").write_text(CLEAN + "count + 1\n")
    status, output = run_lint_python(tmp_path, "subject.py")
    assert status != 0
    assert "reportUnusedExpression" in output, output


def test_both_tools_report_when_both_find_something(tmp_path):
    # a ruff finding does not stop Pyright, and both findings are shown
    (tmp_path / "subject.py").write_text("import os\n" + TYPE_ERROR)
    status, output = run_lint_python(tmp_path, "subject.py")
    assert status != 0
    assert "F401" in output, output
    assert TYPE_ERROR_RULE in output, output


def test_a_flag_given_to_lint_python_reaches_ruff_only(tmp_path):
    # ruff removes the unused import. Pyright takes no `--fix`, and passes the file.
    subject = tmp_path / "subject.py"
    subject.write_text("import os\n" + CLEAN)
    status, output = run_lint_python(tmp_path, "--fix", "subject.py")
    assert status == 0, output
    assert subject.read_text() == CLEAN


def test_without_a_path_the_conventional_folders_are_checked(tmp_path):
    # Pyright checks the folders ruff checks when no path is given
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / "subject.py").write_text(TYPE_ERROR)
    status, output = run_lint_python(tmp_path)
    assert status != 0
    assert TYPE_ERROR_RULE in output, output


# --- which files Pyright checks: those ruff checks ---------------------------------------------------------------


def test_a_file_without_py_that_ruff_includes_is_type_checked(tmp_path):
    # ruff's settings name a Python script that has no .py ending, inside a folder. Pyright checks it too.
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nextend-include = ["bin/tool"]\n')
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "tool").write_text(TYPE_ERROR)
    status, output = run_lint_python(tmp_path)
    assert status != 0
    assert TYPE_ERROR_RULE in output, output


def test_a_file_ruff_excludes_is_not_type_checked(tmp_path):
    # ruff's settings leave out a folder, such as a repository's lib. Pyright leaves it out too.
    (tmp_path / "pyproject.toml").write_text('[tool.ruff]\nextend-exclude = ["generated"]\n')
    (tmp_path / "tool" / "generated").mkdir(parents=True)
    (tmp_path / "tool" / "generated" / "subject.py").write_text(TYPE_ERROR)
    (tmp_path / "tool" / "clean.py").write_text(CLEAN)
    status, output = run_lint_python(tmp_path)
    assert status == 0, output


def test_a_pyproject_toml_ruff_checks_is_not_type_checked(tmp_path):
    # ruff lists a pyproject.toml under the paths given, as it checks its own settings there. It is not Python source,
    # and Pyright, which reads any file it is given as Python, is not given it.
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "subject"\nversion = "0"\n')
    (tmp_path / "clean.py").write_text(CLEAN)
    status, output = run_lint_python(tmp_path, ".")
    assert status == 0, output


def test_a_notebook_ruff_checks_is_not_type_checked(tmp_path):
    # ruff checks a notebook's code cells. Pyright's command line reads the notebook's JSON as Python source, so it is
    # not given one: notebooks are left to the editor's Pylance.
    cell = {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [], "source": [CLEAN]}
    notebook = {"cells": [cell], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}
    (tmp_path / "subject.ipynb").write_text(json.dumps(notebook))
    status, output = run_lint_python(tmp_path, ".")
    assert status == 0, output


def test_with_no_python_file_pyright_checks_nothing(tmp_path):
    # The conventional folder holds no Python file. Pyright, given no file, would check the whole working folder and
    # find the type error outside the folders lint-python checks.
    (tmp_path / "tool").mkdir()
    (tmp_path / "tool" / "notes.txt").write_text("no Python here\n")
    (tmp_path / "subject.py").write_text(TYPE_ERROR)
    status, output = run_lint_python(tmp_path)
    assert status == 0, output


# --- what a run shows ------------------------------------------------------------------------------------------


def test_each_tool_is_named_before_its_report(tmp_path):
    # ruff's report and Pyright's follow one another, so a line naming each tool and its version comes before what the
    # tool says. The names and versions are as each tool reports them.
    (tmp_path / "subject.py").write_text(CLEAN)
    ruff = subprocess.run([str(ENVIRONMENT / "ruff"), "--version"], capture_output=True, text=True, check=True)
    pyright = subprocess.run(
        [str(ENVIRONMENT / "pyright"), "--version"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "PYRIGHT_PYTHON_IGNORE_WARNINGS": "1"},
    )
    status, output = run_lint_python(tmp_path, "subject.py")
    assert status == 0, output
    # each tool's line, then the tool's own summary of a file without findings
    shown = [ruff.stdout.strip(), "All checks passed!", pyright.stdout.strip(), "0 errors"]
    positions = [output.find(text) for text in shown]
    assert -1 not in positions, output
    assert positions == sorted(positions), output


# --- Pyright: the version bao-base's environment pins, in that environment ----------------------------------------


def test_the_pinned_pyright_runs_not_one_on_the_path(tmp_path, recording_stub):
    # every computer and CI check with the one version bao-base's environment pins, the version inside Pylance
    (tmp_path / "subject.py").write_text(CLEAN)
    pyright = recording_stub("pyright", exit_code=3)
    status, output = run_lint_python(
        tmp_path, "subject.py", env={"PATH": pyright.environ["PATH"]}, command=(str(ENTRY_POINT),)
    )
    assert status == 0, output
    assert pyright.calls() == [], output


def test_imports_resolve_in_bao_base_environment(tmp_path, monkeypatch):
    # codetiming is installed in bao-base's environment. The PATH given holds ruff but no Python of that environment,
    # and no VIRTUAL_ENV names it, so the import resolves only through the environment lint-python runs in.
    (tmp_path / "subject.py").write_text("from codetiming import Timer\n\nprint(Timer)\n")
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "ruff").symlink_to(ENVIRONMENT / "ruff")
    path = [
        folder for folder in os.environ["PATH"].split(os.pathsep) if Path(folder).resolve() != ENVIRONMENT.resolve()
    ]
    monkeypatch.delenv("VIRTUAL_ENV", raising=False)
    status, output = run_lint_python(
        tmp_path, "subject.py", env={"PATH": os.pathsep.join([str(tools), *path])}, command=(str(ENTRY_POINT),)
    )
    assert status == 0, output


# Python imports `sitecustomize` from the PYTHONPATH as it starts. This one makes each Python process of the run record
# every connection it attempts, and refuses it.
_NO_CONNECTIONS = """import socket


def _refuse(address, *arguments, **keywords):
    with open({record!r}, "a") as record:
        record.write(f"{{address}}\\n")
    raise OSError("this test refuses every connection")


socket.create_connection = _refuse
"""


def test_pyright_makes_no_network_request(tmp_path):
    # Pyright's Python package asks PyPI for a newer release on each run, unless told not to
    record = tmp_path / "connections.txt"
    site = tmp_path / "site"
    site.mkdir()
    (site / "sitecustomize.py").write_text(_NO_CONNECTIONS.format(record=str(record)))
    (tmp_path / "subject.py").write_text(CLEAN)
    status, output = run_lint_python(tmp_path, "subject.py", env={"PYTHONPATH": str(site)}, command=(str(ENTRY_POINT),))
    assert status == 0, output
    assert not record.exists(), record.read_text()
