"""`yarn lock`: the repository's links to bao-base's pins, Node and yarn's launcher at bao-base's pin, then each lock
written for its version file, then `yarn setup`. `--upgrade` moves every package too.

It is the command typed after an edit of a version file: package.json, pyproject.toml, or packageManager in bao-base's
package.json, which names yarn's version. `git dep update <name>` and `git dep push` end with it, as a dependency moved
brings its own version files. `yarn setup` installs exactly what the locks name, and writes nothing. A move of bao-base
can leave its environment behind its lock, so `run` starts this module under its own python3, without that
environment, and its last step brings the environment to its lock. It, and each module it imports, use only the
standard library.

It is also the command typed where a repository first takes bao-base's versions. It writes what the repository then
commits, the links with the locks. `yarn setup` makes no link, so on CI a link that is not committed is not hidden.

Each step but the second runs in the repository's top folder. Each waits for the one before. The run ends with the
status of the step that failed, and nothing after it runs.

1. In a repository that uses bao-base, each link to bao-base's pins that is missing is made (bao_base.tool_pins): the
   tools the next steps start then run at bao-base's versions. A file in a link's place is replaced where git has
   committed it, and otherwise stops the run.
2. bao-base's bin/install-node (bao_base.yarn_release): the Node bao-base's .nvmrc pins, installed with nvm where
   another runs, and yarn's launcher in it. Each step after it needs yarn, and a Node can lack the launcher: Node 25
   and later ship none, and nvm installs a Node without it.
3. yarn's version (bao_base.yarn_release). In bao-base, where the yarn that runs is not the version packageManager
   names, `yarn set version <version> --yarn-path` installs that release in .yarn/releases, and names it in the
   yarnPath of .yarnrc.yml. A repository that uses bao-base runs bao-base's release, through links: there a yarn other
   than packageManager names stops the run, before a lock is written.
4. `yarn install --no-immutable` writes yarn.lock for package.json. With `--upgrade`, `yarn up -R '*'` moves every node
   package, direct or not, to the newest version its range in package.json allows, and writes yarn.lock.
5. Where the top folder has a pyproject.toml, `uv lock` writes uv.lock for it. With `--upgrade`, `uv lock --upgrade`
   moves every Python package to the newest version its range allows.
6. `yarn setup` installs what the locks now name.

The locks of a dependency, bao-base's included, are written by `yarn lock` in that dependency's own repository.
"""

import argparse
import logging
import os
import shlex
import subprocess
import sys
from pathlib import Path

from bao_base import BAO_BASE, log, program, tool_pins, uv_environment, yarn_release

LOGGER = logging.getLogger(__name__)


@log.entry_point
def main() -> int:
    # An argument it does not take, and `--help`, are answered before a link is made or a command runs.
    parser = argparse.ArgumentParser(
        prog="yarn lock",
        description="link the tools' version files to bao-base's, write each lock for its version file, then install "
        "with yarn setup",
    )
    parser.add_argument(
        "--upgrade",
        action="store_true",
        help="also move every package to the newest version its range allows",
    )
    upgrade = parser.parse_args().upgrade
    found = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True)
    top = Path(found.stdout.strip())
    tool_pins.link(top, BAO_BASE)
    node = yarn_release.install_node(BAO_BASE)
    if node != 0:
        return node
    steps = []
    pinned = yarn_release.pinned(BAO_BASE)
    running = yarn_release.running(top)
    if running != pinned:
        if top.resolve() != BAO_BASE:
            raise yarn_release.refused(BAO_BASE, top, running, pinned)
        steps.append(["yarn", "set", "version", pinned, "--yarn-path"])
    steps.append(["yarn", "up", "-R", "*"] if upgrade else ["yarn", "install", "--no-immutable"])
    if (top / "pyproject.toml").exists():
        steps.append(["uv", "lock", "--upgrade"] if upgrade else ["uv", "lock"])
    steps.append(["yarn", "setup"])
    for step in steps:
        environment = None
        if step[0] == "uv":
            uv = uv_environment.handed(shlex.join(step))
            # VIRTUAL_ENV can name another project's environment, such as one activated in the shell. uv warns about
            # an environment that is not the project's.
            environment = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
            command = [uv, *step[1:]]
        else:
            command = step
        LOGGER.info(f"$ {shlex.join(step)}")
        status = program.run(command, cwd=top, env=environment)
        if status != 0:
            return status
    return 0


if __name__ == "__main__":
    sys.exit(main())
