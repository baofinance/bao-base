"""Which uv runs, which projects have a Python environment, where uv keeps each, and what a program started in one is
given.

bao-base's uv is the version `required-version` in bao-base's uv.toml names, kept in bao-base's folder, at
.uv/<version>/uv, which git ignores. Where it is missing, uv's installer for that version puts it there, unmanaged
(UV_UNMANAGED_INSTALL): no shell profile is changed and no install receipt is written, and `uv self update` refuses it.
The folders of other versions are then removed. A computer needs no uv of its own, and each bao-base folder runs the uv
its own uv.toml pins. `run` hands that uv to the tool it starts, in UV, as `uv run` hands its own.

A repository's Python environments are bao-base's, which every bao-base tool runs in, and the repository's own, where
its top folder has a pyproject.toml. uv keeps a project's environment in the folder UV_PROJECT_ENVIRONMENT names,
`.venv` when it names none, and reads a relative one from the project's folder. A program started in the environment
is given what `uv run` gives one: the environment in VIRTUAL_ENV, and its commands first on the PATH.

bao-base's starters import this before bao-base's environment exists, so it uses only the standard library, with
bao_base.log and bao_base.program, which do too.
"""

import errno
import os
import re
import shutil
import sys
import tempfile
import tomllib
from pathlib import Path

from bao_base import log, program


def uv(bao_base: Path) -> Path:
    """bao-base's uv: the version `required-version` in `bao_base`'s uv.toml names, at `bao_base`/.uv/<version>/uv,
    installed there by uv's installer where it is missing."""
    pin = bao_base / "uv.toml"
    with pin.open("rb") as settings:
        required = tomllib.load(settings).get("required-version")
    if required is None:
        raise log.Failure(f"{pin} names no required-version, so there is no uv version to install.")
    exact = re.fullmatch(r"==(\d+(?:\.\d+)*)", required)
    if exact is None:
        raise log.Failure(
            f"required-version in {pin} is {required}, not one version (==<version>): bao-base installs the one "
            "version it names."
        )
    version = exact.group(1)
    versions = bao_base / ".uv"
    installed = versions / version / "uv"
    if installed.exists():
        return installed
    versions.mkdir(exist_ok=True)
    # Installed in a folder of its own, then moved into place, so a uv that is there is whole, though another process
    # installs it at the same time. The folder's name starts with a dot: it is not a version.
    work = Path(tempfile.mkdtemp(prefix=".installing-", dir=versions))
    try:
        url = f"https://astral.sh/uv/{version}/install.sh"
        installer = work / "install.sh"
        # What curl and the installer print goes to standard error: bin/ruff's standard output is the editor's.
        downloaded = program.run(["curl", "-LsSf", "-o", str(installer), url], stdout=sys.stderr)
        if downloaded != 0:
            raise log.Failure(f"curl exited {downloaded} downloading uv's installer from {url}")
        target = work / version
        ran = program.run(
            ["sh", str(installer)], env={**os.environ, "UV_UNMANAGED_INSTALL": str(target)}, stdout=sys.stderr
        )
        if ran != 0:
            raise log.Failure(f"uv's installer, from {url}, exited {ran}")
        try:
            os.rename(target, versions / version)
        except OSError as taken:
            # Another process moved its install into place first: that one is used.
            if taken.errno not in (errno.EEXIST, errno.ENOTEMPTY) or not installed.exists():
                raise
    finally:
        shutil.rmtree(work)
    for other in versions.iterdir():
        if other.name != version and not other.name.startswith("."):
            shutil.rmtree(other)
    return installed


def handed(command: str) -> str:
    """The uv `run` hands the tool it starts, in UV, as `uv run` does: bao-base's. `command` is what the tool runs with
    it, which the failure names where UV is not set."""
    given = os.environ.get("UV")
    if given is None:
        raise log.Failure(
            f"UV is not set, so there is no uv to run `{command}` with. `run` sets it for the tool it starts."
        )
    return given


def projects(top: Path, bao_base: Path) -> list[Path]:
    """The projects whose environments the repository with the top folder `top` works with: `bao_base`'s first, as its
    tools run whatever comes after, then the repository's, where `top` has a pyproject.toml and is not `bao_base`."""
    if (top / "pyproject.toml").exists() and top.resolve() != bao_base.resolve():
        return [bao_base, top]
    return [bao_base]


def folder(project: Path) -> Path:
    """The environment of the uv project in the folder `project`."""
    return project / os.environ.get("UV_PROJECT_ENVIRONMENT", ".venv")


def given_to_a_program(environment: Path) -> dict[str, str]:
    """The variables a program started in `environment` runs with: this process's, with what `uv run` sets."""
    return {
        **os.environ,
        "VIRTUAL_ENV": str(environment),
        "PATH": f"{environment / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
    }
