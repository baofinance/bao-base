"""Tests for `run pytest`: pytest's own command, in bao-base's Python environment.

Each test runs `run pytest` from a project folder outside bao-base, as harbor's `yarn test:python` does, on one test
file of two tests: one passes, one fails. pytest reads its paths and its configuration from the folder it is typed
in, so what it reports is what it was given.
"""

import re
import subprocess
from pathlib import Path

from bao_base import BAO_BASE

TWO_TESTS = """
def test_passes():
    pass


def test_fails():
    assert False
"""


def run_pytest(tmp_path: Path, *args: str) -> subprocess.CompletedProcess:
    """`run pytest <args>` typed in a project folder whose tests/test_two.py holds TWO_TESTS."""
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_two.py").write_text(TWO_TESTS)
    return subprocess.run([str(BAO_BASE / "run"), "pytest", *args], cwd=tmp_path, capture_output=True, text=True)


def test_the_arguments_reach_pytest_as_typed_and_nothing_is_added(tmp_path):
    # `-k passes` reaching pytest deselects one test. Without `-v` pytest shows the file's results as one dot per
    # test, so a verbosity added on the way would show the test's name instead.
    completed = run_pytest(tmp_path, "tests/test_two.py", "-k", "passes")

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "1 passed, 1 deselected" in completed.stdout, completed.stdout
    assert re.search(r"^tests/test_two\.py \.", completed.stdout, re.MULTILINE), completed.stdout


def test_the_exit_status_is_pytests(tmp_path):
    # pytest exits 1 when a test fails, so `yarn test:python` fails exactly when pytest does.
    completed = run_pytest(tmp_path, "tests/test_two.py")

    assert "1 failed, 1 passed" in completed.stdout, completed.stdout
    assert completed.returncode == 1
