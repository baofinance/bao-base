"""The yarn version bao-base pins, the yarn that runs in a folder, and bao-base's bin/install-node, which installs the
yarn found on the PATH.

bao-base's package.json names yarn's version in packageManager, `yarn@<version>`. yarn runs the release the yarnPath of
.yarnrc.yml names, whatever packageManager says. `yarn lock`, in bao-base, installs the release packageManager names
with `yarn set version`, and `yarn setup` refuses a yarn other than packageManager names. A repository that uses
bao-base links .yarnrc.yml and .yarn/releases to bao-base's, so it runs bao-base's release. The yarn on the PATH is a
launcher, which starts that release: bin/install-node installs it in the Node bao-base's .nvmrc pins, as Node 25 and
later ship none.
"""

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

from bao_base import log, program, tool_pins

LOGGER = logging.getLogger(__name__)

ONE_VERSION = re.compile(r"yarn@(\d+\.\d+\.\d+)")


def install_node(bao_base: Path) -> int:
    """Runs bao-base's bin/install-node, logged as it would be typed here: the Node bao-base's .nvmrc pins, with yarn's
    launcher in it. Returns its exit status."""
    script = bao_base / "bin" / "install-node"
    LOGGER.info(f"$ {os.path.relpath(script)}")
    return program.run([script])


def pinned(bao_base: Path) -> str:
    """The version packageManager in bao-base's package.json names, which must be one yarn version, `yarn@<version>`."""
    package_json = bao_base / "package.json"
    named = json.loads(package_json.read_text()).get("packageManager")
    if named is None:
        raise log.Failure(f"{package_json} names no packageManager, so there is no yarn version to run.")
    version = ONE_VERSION.fullmatch(named)
    if version is None:
        raise log.Failure(
            f"packageManager in {package_json} is {named}, not one yarn version (yarn@<version>): bao-base runs the "
            "one release it names."
        )
    return version.group(1)


def running(folder: Path) -> str:
    """The version of the yarn on the PATH, as `yarn --version` in `folder` says it."""
    yarn = shutil.which("yarn")
    if yarn is None:
        raise log.Failure(
            "There is no yarn on the PATH. bao-base's bin/install-node installs yarn's launcher in the Node bao-base's "
            ".nvmrc pins, so yarn is on the PATH wherever that Node is."
        )
    said = subprocess.run([yarn, "--version"], cwd=folder, capture_output=True, text=True, check=False)
    if said.returncode != 0:
        printed = [*said.stdout.splitlines(), *said.stderr.splitlines()]
        raise log.Failure("\n".join([f"yarn --version exited {said.returncode} in {folder}", *printed]))
    return said.stdout.strip()


def refused(bao_base: Path, folder: Path, running: str, pinned: str) -> log.Failure:
    """The failure where `running`, the yarn that runs in `folder`, a repository's top folder, is not `pinned`, the
    version bao-base pins. A repository that uses bao-base runs bao-base's release through links (tool_pins.YARN_LINKS).
    Where it lacks one, `run lock` there makes it. Where it has both, the release moves in bao-base."""
    observed = (
        f"yarn {running} runs in {folder}, and packageManager in {bao_base / 'package.json'} names yarn@{pinned}."
    )
    missing = tool_pins.unlinked(folder, bao_base, tool_pins.YARN_LINKS)
    if missing:
        run = f"{tool_pins.bao_base_folder(folder.resolve(), bao_base.resolve())}/run"
        return log.Failure(
            f"{observed} Not linked to bao-base's: {', '.join(missing)}. {run} lock, typed in {folder}, makes each link."
        )
    return log.Failure(f"{observed} yarn lock, typed in bao-base, installs that release.")
