"""test-setenv: no test calls `vm.setEnv`.

forge runs tests in parallel in one process, so `vm.setEnv` changes the variable for every test running at the time,
and a test passes or fails by the order the tests run in. A test reads the variable through a `virtual` function, and
overrides it. The tests are the files in `test/` and the `.t.sol` files in `script/`. Each call is named at its line,
which a `bao-validate` directive naming `test-setenv` exempts. validate runs the check; it has no command of its own.
"""

from __future__ import annotations

import re
from pathlib import Path

from bao_base.checks import Check
from bao_base.solidity_source import lines_matching, solidity_files
from bao_base.validate_directives import CheckId

# A call of the cheat code.
_SET_ENV = re.compile(r"vm\.setEnv\s*\(")


def check(root: Path) -> Check:
    """The check of each test of the repository at `root`, with each call of `vm.setEnv` as a problem at its line."""
    files = [*solidity_files(root, "test"), *solidity_files(root, "script", "*.t.sol")]
    return Check(name="no test calls vm.setEnv", problems=lines_matching(root, files, _SET_ENV), id=CheckId.TEST_SETENV)
