"""The yarn version bao-base pins, and the yarn that runs in a folder.

bao-base's package.json names yarn's version in packageManager, `yarn@<version>`. yarn runs the release the yarnPath of
.yarnrc.yml names, whatever packageManager says. `yarn lock`, in bao-base, installs the release packageManager names
with `yarn set version`, and `yarn setup` refuses a yarn other than packageManager names. A repository that uses
bao-base links .yarnrc.yml and .yarn/releases to bao-base's, so it runs bao-base's release.
"""

import json
import re
import subprocess
from pathlib import Path

from bao_base import log

ONE_VERSION = re.compile(r"yarn@(\d+\.\d+\.\d+)")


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
    """The version of the yarn that runs in `folder`, as `yarn --version` there says it."""
    said = subprocess.run(["yarn", "--version"], cwd=folder, capture_output=True, text=True, check=False)
    if said.returncode != 0:
        printed = [*said.stdout.splitlines(), *said.stderr.splitlines()]
        raise log.Failure("\n".join([f"yarn --version exited {said.returncode} in {folder}", *printed]))
    return said.stdout.strip()


def refused(bao_base: Path, folder: Path, running: str, pinned: str) -> log.Failure:
    """The failure where `running`, the yarn that runs in `folder`, is not `pinned`, the version bao-base pins. A
    repository that uses bao-base runs bao-base's release, so the release moves in bao-base."""
    return log.Failure(
        f"yarn {running} runs in {folder}, and packageManager in {bao_base / 'package.json'} names yarn@{pinned}. "
        "yarn lock, typed in bao-base, installs that release."
    )
