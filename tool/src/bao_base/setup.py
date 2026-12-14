"""`yarn setup`: what a clone needs once, before it is worked in. It is safe at any time.

bao-base's own environment, every bao-base script's and tool's, is built before this starts: `run` starts it
through `uv run`, in that environment.

1. `git dep setup`, run by the script's path, for the repository it is typed in. That writes the settings
   every clone holds, which the cookbook (doc/dependencies.md) gives, and the alias that lets git run
   `git dep`. It moves no folder.
2. Where the repository's top folder has a `pyproject.toml`, the repository has a Python environment of its
   own: `uv sync --locked`, run there, builds it from `uv.lock`. A lock that does not match `pyproject.toml`
   is reported, and not written again.

The second step waits for the first, so a download that fails does not keep `git dep` from a clone. The run
ends with the status of the step that failed.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE, log

LOGGER = logging.getLogger("bao_base.setup")


@log.entry_point
def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    set_up = subprocess.run([BAO_BASE / "bin" / "git-dep", "setup", *arguments]).returncode
    if set_up != 0:
        return set_up
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    top = Path(found.stdout.strip())
    if not (top / "pyproject.toml").exists():
        return 0
    # `run` starts this script through uv, and uv hands its own path to what it starts, in `UV`.
    uv = os.environ.get("UV")
    if uv is None:
        raise log.Failure(
            "UV is not set, so there is no uv to run `uv sync --locked` with. "
            "`yarn setup` starts this script through `run`, which sets it."
        )
    LOGGER.info("$ uv sync --locked")
    # uv also names the environment it started this script in, which is the one of bao-base's own scripts. It
    # is taken out: uv warns about an environment that is not the project's.
    environment = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    return subprocess.run([uv, "sync", "--locked"], cwd=top, env=environment).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
