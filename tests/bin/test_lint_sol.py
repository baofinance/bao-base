"""Tests for bao-lint-sol: solhint over a project's Solidity with bao-base's rules, which `yarn lint` and
`yarn lint:test` run in every repository that uses bao-base.

Each test runs the entry point in a project folder with a stub `solhint` first on PATH, so the arguments solhint is
given are read back exactly.
"""

import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE

LINT_SOL = Path(sys.executable).parent / "bao-lint-sol"


def lint_sol(folder: Path, solhint, *args: str) -> subprocess.CompletedProcess:
    """`bao-lint-sol <args>` typed in `folder`, with the stub `solhint` first on PATH. Its output is both streams, in
    the order written."""
    return subprocess.run(
        [str(LINT_SOL), *args],
        cwd=folder,
        # lint-sol's own line is logged at the default verbosity; a quiet run of the suite exports a lower one
        env={**solhint.environ, "BAO_BASE_VERBOSITY": "0"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_the_sources_are_linted_with_bao_bases_config(tmp_path, recording_stub):
    # src/ against bao-base's .solhint.json, wherever the command is typed; a single warning fails the run.
    solhint = recording_stub("solhint")
    config = BAO_BASE / ".solhint.json"
    assert config.is_file()

    completed = lint_sol(tmp_path, solhint)

    assert completed.returncode == 0, completed.stdout
    assert solhint.calls() == [
        ["--version"],
        ["src/**/*.sol", "--config", str(config), "--disc", "--max-warnings", "0"],
    ]


def test_test_lints_the_tests_and_scripts_with_bao_bases_test_config(tmp_path, recording_stub):
    solhint = recording_stub("solhint")
    config = BAO_BASE / ".solhint-test.json"
    assert config.is_file()

    completed = lint_sol(tmp_path, solhint, "--test")

    assert completed.returncode == 0, completed.stdout
    assert solhint.calls() == [
        ["--version"],
        ["{test,script}/**/*.sol", "--config", str(config), "--disc", "--max-warnings", "0"],
    ]


def test_other_arguments_reach_solhint_as_typed(tmp_path, recording_stub):
    # Every argument but --test is solhint's, an option's value and a path included, in the order typed.
    solhint = recording_stub("solhint")
    config = BAO_BASE / ".solhint-test.json"

    completed = lint_sol(tmp_path, solhint, "--formatter", "unix", "--test", "src/A.sol")

    assert completed.returncode == 0, completed.stdout
    assert solhint.calls() == [
        ["--version"],
        ["{test,script}/**/*.sol", "--config", str(config), "--disc", "--max-warnings", "0"]
        + ["--formatter", "unix", "src/A.sol"],
    ]


def test_the_exit_status_is_solhints(tmp_path, recording_stub):
    # solhint exits non-zero on an error or on a warning past --max-warnings, and `yarn lint` fails with it.
    solhint = recording_stub("solhint", exit_code=3)

    completed = lint_sol(tmp_path, solhint)

    # the call for solhint's version, then the one call that lints
    assert len(solhint.calls()) == 2, completed.stdout
    assert completed.returncode == 3


def test_solhint_is_named_before_its_report(tmp_path, recording_stub):
    # A line naming solhint and the version its --version prints comes before what solhint says.
    solhint = recording_stub("solhint", stdout="src/A.sol: a finding\n", version="5.2.0")

    completed = lint_sol(tmp_path, solhint)

    assert completed.stdout == "INFO  solhint 5.2.0\nsrc/A.sol: a finding\n"
