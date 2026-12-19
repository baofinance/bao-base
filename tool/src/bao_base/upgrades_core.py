"""upgrades-core: OpenZeppelin's upgrades-core validates each upgradeable contract of a build.

It checks that a contract is safe behind a proxy, and that its storage stays compatible with the predecessor it names
by `@custom:oz-upgrades-from`. It runs on a build-info folder, with `lib/` and `test/` excluded, and the arguments the
caller gives after its own. Its report is shown as it comes, and kept, for the checks that read it. The check's one
problem says that it failed, and where its report is: the findings are the report's. No `bao-validate` directive
exempts one: OpenZeppelin's own annotations, such as `@custom:oz-upgrades-unsafe-allow`, do. validate runs the check;
it has no command of its own.
"""

from __future__ import annotations

import logging
import shlex
import subprocess
import sys
from pathlib import Path

from bao_base.checks import Check
from bao_base.validate_directives import CheckId

LOGGER = logging.getLogger(__name__)


def check(root: Path, build_info: str, report: str, arguments: list[str]) -> Check:
    """Run upgrades-core in the repository at `root` on its build-info folder `build_info`, with `arguments` after its
    own. Its report is printed as it comes, and kept at `report`, as `tee` would. Both paths are `root`-relative."""
    command = [
        "npx",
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
    with (
        open(root / report, "w", encoding="utf-8") as kept,
        subprocess.Popen(command, cwd=root, stdout=subprocess.PIPE, text=True, encoding="utf-8") as process,
    ):
        assert process.stdout is not None, "Popen was given stdout=PIPE"
        for line in process.stdout:
            sys.stdout.write(line)
            kept.write(line)
    return Check(
        name="OpenZeppelin upgrades-core validates each upgradeable contract",
        problems=[f"upgrades-core exited {process.returncode}; its report is {report}"] if process.returncode else [],
        id=CheckId.UPGRADES_CORE,
    )
