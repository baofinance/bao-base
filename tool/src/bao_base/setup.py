"""`yarn setup`: the one command that installs what a repository's locks name, and writes the settings `git dep` needs.
It is safe at any time, and a second run changes nothing. It writes no lock, and runs the same on CI: after an edit of a
version file, `yarn lock` writes the locks (bao_base.lock), then runs it.

yarn runs no script in a clone it has not installed. So the first time in a clone, as on CI, setup is typed by the path
of bao-base's `run`: `lib/bao-base/run setup`, and in bao-base `./run setup`. git dep starts it by that path too.

`run` installs bao-base's uv where it is missing, at the version bao-base's uv.toml pins, then starts this module under
its own python3, with that uv in UV, whatever state bao-base's environment is in: missing, or behind its lock. The
module brings the environment to its lock with the rest, so it, and each module it imports, use only the standard
library.

1. `git dep setup`, run by the script's path, for the repository it is typed in. That writes the settings
   every clone holds, which the cookbook (doc/dependencies.md) gives, and the alias that lets git run
   `git dep`. It moves no folder.
2. bao-base's bin/install-node: the Node bao-base's .nvmrc pins, installed with nvm where another runs, and yarn's
   launcher in it.
3. Where the repository's top folder has a `package.json`, in that folder: the yarn that runs is compared with the
   version packageManager in bao-base's package.json names (bao_base.yarn_release), and one that differs stops the
   run. Then `yarn install --immutable` installs the node packages `yarn.lock` names. A lock that does not match
   `package.json` is reported, and not written again.
4. `uv sync --locked`, run in the top folder, for bao-base's environment and, where the top folder has a
   `pyproject.toml`, for the repository's own (bao_base.uv_environment.projects). Each is brought to exactly what its
   `uv.lock` names. A lock that does not match its `pyproject.toml` is reported, and not written again.

Each step waits for the one before, so a download that fails does not keep `git dep` from a clone. The run ends with
the status of the step that failed, and nothing after it runs.
"""

import logging
import os
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE, log, program, uv_environment, yarn_release

LOGGER = logging.getLogger(__name__)


@log.entry_point
def main(arguments: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if arguments is None else arguments
    set_up = program.run([BAO_BASE / "bin" / "git-dep", "setup", *arguments])
    if set_up != 0:
        return set_up
    uv = uv_environment.handed("uv sync --locked")
    install_node = BAO_BASE / "bin" / "install-node"
    LOGGER.info(f"$ {os.path.relpath(install_node)}")
    node = program.run([install_node])
    if node != 0:
        return node
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    top = Path(found.stdout.strip())
    if (top / "package.json").exists():
        pinned = yarn_release.pinned(BAO_BASE)
        running = yarn_release.running(top)
        if running != pinned:
            raise yarn_release.refused(BAO_BASE, top, running, pinned)
        LOGGER.info("$ yarn install --immutable")
        installed = program.run(["yarn", "install", "--immutable"], cwd=top)
        if installed != 0:
            return installed
    # VIRTUAL_ENV can name another project's environment, such as one activated in the shell. It is taken out: uv
    # warns about an environment that is not the project's.
    environment = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    for project in uv_environment.projects(top, BAO_BASE):
        LOGGER.info(f"$ uv sync --locked --project {os.path.relpath(project)}")
        synced = program.run([uv, "sync", "--locked", "--project", str(project)], cwd=top, env=environment)
        if synced != 0:
            return synced
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
