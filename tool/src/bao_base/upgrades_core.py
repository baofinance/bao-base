"""upgrades-core: OpenZeppelin's upgrades-core validates each upgradeable contract of a build.

It checks that a contract is safe behind a proxy, and that its storage stays compatible with the predecessor it names
by `@custom:oz-upgrades-from`. It runs on a build-info folder, with `lib/` and `test/` excluded, and the arguments the
caller gives after its own. It prints as it does run on its own, on a terminal of its own when the console is one
(`logged_run`). npx runs it with npm's progress spinner off: on a terminal, npm would draw the spinner's frames into
the lines of the report. Its report is shown as it comes, and kept as text, for the checks that read it. The check's
one problem says that it failed, and where its report is: the findings are the report's. No `bao-validate` directive
exempts one: OpenZeppelin's own annotations, such as `@custom:oz-upgrades-unsafe-allow`, do. validate runs the check;
it has no command of its own.
"""

from __future__ import annotations

import logging
import shlex
import sys
from pathlib import Path

from bao_base import logged_run
from bao_base.checks import Check
from bao_base.validate_directives import CheckId

LOGGER = logging.getLogger(__name__)


def check(root: Path, build_info: str, report: str, arguments: list[str]) -> Check:
    """Run upgrades-core in the repository at `root` on its build-info folder `build_info`, with `arguments` after its
    own. Its report is printed as it comes, and kept at `report` as text, with what it prints on standard error. Both
    paths are `root`-relative."""
    command = [
        "npx",
        "--no-progress",
        "@openzeppelin/upgrades-core",
        "validate",
        build_info,
        "--exclude",
        "lib/**",
        "--exclude",
        "test/**",
        *arguments,
    ]
    LOGGER.info("+ " + shlex.join(command))
    (root / report).unlink(missing_ok=True)
    status = logged_run.run_logged(command, root / report, sys.stdout, cwd=root).status
    return Check(
        name="OpenZeppelin upgrades-core validates each upgradeable contract",
        problems=[f"upgrades-core exited {status}; its report is {report}"] if status else [],
        id=CheckId.UPGRADES_CORE,
    )
