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
    """`bao-fmt-sol <args>` typed in `folder`, with the stub `prettier` first on PATH."""
    return subprocess.run([str(FMT_SOL), *args], cwd=folder, env=prettier.environ, capture_output=True, text=True)


def test_the_solidity_is_formatted_with_the_arguments_as_typed(tmp_path, recording_stub):
    # The project's src/, test/ and script/, less what its .gitignore names, with only prettier's warnings shown.
    # `--write` or `--check`, and anything else typed, follow in the order typed.
    prettier = recording_stub("prettier")

    completed = fmt_sol(tmp_path, prettier, "--check", "src/A.sol")

    assert completed.returncode == 0, completed.stderr
    assert prettier.calls() == [
        ["--log-level", "warn", "--ignore-path", ".gitignore", "{src,test,script}/**/*.sol", "--check", "src/A.sol"]
    ]


def test_the_exit_status_is_prettiers(tmp_path, recording_stub):
    # prettier --check exits 1 when a file is not formatted and 2 on an error, and `yarn fmt:check` fails with it.
    prettier = recording_stub("prettier", exit_code=2)

    completed = fmt_sol(tmp_path, prettier, "--check")

    assert len(prettier.calls()) == 1, completed.stderr
    assert completed.returncode == 2
