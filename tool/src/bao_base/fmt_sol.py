"""Format a project's Solidity with prettier: the files in `src/`, `test/` and `script/`, less what the project's
.gitignore names, showing only prettier's warnings.

`--write` applies the format and `--check` reports the files that differ from it. Every argument goes to prettier as
typed. prettier is found on the PATH, which yarn starts with the project's node_modules/.bin. A line naming prettier
and its version comes before what prettier says.
"""

import subprocess
import sys

from bao_base import log


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    log.show_version("prettier")
    command = ["prettier", "--log-level", "warn", "--ignore-path", ".gitignore", "{src,test,script}/**/*.sol", *argv]
    return subprocess.run(command, check=False).returncode
