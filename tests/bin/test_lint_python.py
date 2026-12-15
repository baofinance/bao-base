"""lint-python: ruff, then Pyright, over the paths given, and what fails a run.

lint-python takes paths and flags. Flags are ruff's, and reach only ruff. No path checks the conventional source
folders. Both tools report, and a finding of either fails the run, a Pyright warning included. Pyright is the version
bao-base's environment pins, run from that environment. It resolves imports in that environment and makes no network
request.

Each test runs lint-python through `./run` on files written for it, with the real ruff and Pyright. A test that changes
the PATH or the environment runs lint-python's entry point instead: uv puts bao-base's environment, which holds the
pinned tools, before the PATH it is given.
"""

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
    """Run lint-python with these arguments in `cwd`, started by `command`; return its exit status and combined
    output."""
    done = subprocess.run(
        [*command, *map(str, arguments)],
        cwd=cwd,
        capture_output=True,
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
    return done.returncode, done.stdout + done.stderr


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
