"""Tests for bao-fmt-sol: prettier over a project's Solidity, which `yarn fmt` and `yarn fmt:check` run in every
repository that uses bao-base.

Each test runs the entry point in a project folder with a stub `prettier` first on PATH, so the arguments prettier is
given are read back exactly.
"""

import subprocess
import sys
from pathlib import Path

FMT_SOL = Path(sys.executable).parent / "bao-fmt-sol"


def fmt_sol(folder: Path, prettier, *args: str) -> subprocess.CompletedProcess:
    """`bao-fmt-sol <args>` typed in `folder`, with the stub `prettier` first on PATH. Its output is both streams, in
    the order written."""
    return subprocess.run(
        [str(FMT_SOL), *args],
        cwd=folder,
        # fmt-sol's own line is logged at the default verbosity; a quiet run of the suite exports a lower one
        env={**prettier.environ, "BAO_BASE_VERBOSITY": "0"},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def test_the_solidity_is_formatted_with_the_arguments_as_typed(tmp_path, recording_stub):
    # The project's src/, test/ and script/, less what its .gitignore names, with only prettier's warnings shown.
    # `--write` or `--check`, and anything else typed, follow in the order typed.
    prettier = recording_stub("prettier")

    completed = fmt_sol(tmp_path, prettier, "--check", "src/A.sol")

    assert completed.returncode == 0, completed.stdout
    assert prettier.calls() == [
        ["--version"],
        ["--log-level", "warn", "--ignore-path", ".gitignore", "{src,test,script}/**/*.sol", "--check", "src/A.sol"],
    ]


def test_the_exit_status_is_prettiers(tmp_path, recording_stub):
    # prettier --check exits 1 when a file is not formatted and 2 on an error, and `yarn fmt:check` fails with it.
    prettier = recording_stub("prettier", exit_code=2)

    completed = fmt_sol(tmp_path, prettier, "--check")

    # the call for prettier's version, then the one call that formats
    assert len(prettier.calls()) == 2, completed.stdout
    assert completed.returncode == 2


def test_prettier_is_named_before_its_report(tmp_path, recording_stub):
    # A line naming prettier and the version its --version prints comes before what prettier says.
    prettier = recording_stub("prettier", stdout="src/A.sol\n", version="3.6.2")

    completed = fmt_sol(tmp_path, prettier, "--check")

    assert completed.stdout == "INFO  prettier 3.6.2\nsrc/A.sol\n"
