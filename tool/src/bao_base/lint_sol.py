"""Lint a project's Solidity with solhint and bao-base's rules: `src/`, or `test/` and `script/` with `--test`.

The rules are bao-base's `.solhint.json`, and `.solhint-test.json` for tests and scripts, wherever the command is
typed, and a single warning fails the run. Every other argument goes to solhint as typed. solhint is found on the
PATH, which yarn starts with the project's node_modules/.bin. A line naming solhint and its version comes before what
solhint says.
"""

import argparse
import subprocess

from bao_base import BAO_BASE, log, summary


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="lint-sol", description=summary(__doc__), allow_abbrev=False)
    parser.add_argument("--test", action="store_true", help="lint test/ and script/ with bao-base's rules for them")
    arguments, solhint_arguments = parser.parse_known_args(argv)
    if arguments.test:
        files, config = "{test,script}/**/*.sol", BAO_BASE / ".solhint-test.json"
    else:
        files, config = "src/**/*.sol", BAO_BASE / ".solhint.json"
    log.show_version("solhint")
    command = ["solhint", files, "--config", str(config), "--disc", "--max-warnings", "0", *solhint_arguments]
    return subprocess.run(command, check=False).returncode
