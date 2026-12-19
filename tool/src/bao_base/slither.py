"""`yarn slither`: slither's analysis of the repository it is run in, with bao-base's settings.

`run slither` starts this in bao-base's environment, so the `slither` it calls is that environment's. slither prints as
it does run on its own, on a terminal of its own when the console is one (`logged_run`). Its output is kept as text in
tmp/slither.log, replaced each run.
"""

import logging
import os
import shutil
import sys
from pathlib import Path

from bao_base import BAO_BASE, log, logged_run

LOGGER = logging.getLogger(__name__)

# where slither's output is kept
LOG = Path("tmp") / "slither.log"

# slither builds into folders of its own, emptied first, so a slither run leaves the developer's build alone.
# crytic_compile runs `forge clean` before building, and `forge clean` removes BOTH the out and the cache
# folder - so redirecting out alone still destroys the incremental build, because the cache is what makes it
# incremental. Each sits UNDER a folder the repository already ignores (`out/`, `cache/`), so no consuming
# repository needs a .gitignore change.
FOUNDRY_OUT = "out/_slither"
FOUNDRY_CACHE_PATH = "cache/_slither"


@log.entry_point
def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    for folder in (FOUNDRY_OUT, FOUNDRY_CACHE_PATH):
        if Path(folder).exists():
            shutil.rmtree(folder)
    environment = {
        **os.environ,
        # a fixed hash seed, so slither's analysis is the same on every platform
        "PYTHONHASHSEED": "0",
        "FOUNDRY_OUT": FOUNDRY_OUT,
        "FOUNDRY_CACHE_PATH": FOUNDRY_CACHE_PATH,
    }
    log.show_version("slither", environment)

    # crytic_compile's is_dependency() checks "lib" in Path(absolute_path).parts, which suppresses every finding
    # when the project root is itself under a folder named "lib", as a git submodule is. An anchored
    # --filter-paths stands in for --exclude-dependencies.
    #
    # --foundry-out-directory names the folder FOUNDRY_OUT names. crytic_compile builds with `forge build`, which
    # honours FOUNDRY_OUT, but then reads the artifacts back from `kwargs.get("foundry_out_directory", "out")`
    # (crytic_compile/platform/foundry.py): it never asks forge where the build went. Given the variable alone, it
    # builds into one folder and reads from another, and slither dies with "out/build-info is not a directory".
    command = [
        "slither",
        ".",
        "--config",
        str(BAO_BASE / "slither.config.json"),
        "--foundry-out-directory",
        FOUNDRY_OUT,
        "--filter-paths",
        f"BaoFixedOwnable,{Path.cwd().resolve()}/lib",
        "--fail-pedantic",
        *arguments,
    ]
    LOG.parent.mkdir(exist_ok=True)
    LOG.unlink(missing_ok=True)
    status = logged_run.run_logged(command, LOG, sys.stdout, environment).status
    lines = LOG.read_text(encoding="utf-8").splitlines(keepends=True)

    # A source slither cannot parse is reported as an ERROR line and then SKIPPED: the contract is carried
    # forward with the unresolved part missing, so every detector runs against a program that is not the one
    # that compiles, finds nothing in it, and the run exits 0. `--fail-pedantic` does not cover this: it grades
    # findings, and a contract emptied by a parse failure produces none. A check which passes having looked at
    # nothing is worse than no check, because it is believed. So an ERROR from slither fails the run, whatever
    # its status said.
    parse_errors = [line for line in lines if line.startswith("ERROR:")]
    if parse_errors:
        LOGGER.error(
            "slither could not parse everything it was given, so it analysed a program other than the one that\n"
            "compiles. Its findings, finding nothing included, say nothing about the contracts named below until\n"
            "this is resolved.\n" + "".join(parse_errors).rstrip("\n")
        )

    # Both are reported, and the run fails with the first that failed: a repository with findings learns of
    # its parse error too.
    if status != 0:
        return status
    if parse_errors:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
