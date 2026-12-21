"""Copies of bao-base's starters, for a test that gives them a uv of its own: `run`, bin/ruff, bin/uv, and the
bin/git-dep and bin/install-node that `run setup` runs, with the package they use and bao-base's pins: uv.toml, .nvmrc
and .python-version.
Each copy takes the folder it is in for bao-base's, and finds bao-base's uv in that folder's .uv, as the starters do
(bao_base.uv_environment.uv)."""

import shutil
import tomllib
from pathlib import Path

from bao_base import BAO_BASE

# The uv version bao-base's uv.toml pins, which a copy pins too, as it holds that uv.toml.
PIN = tomllib.loads((BAO_BASE / "uv.toml").read_text())["required-version"].removeprefix("==")


def copy_of_run(root: Path, uv: Path, pyproject: str | None = None) -> Path:
    """The folder `root`, made a copy of bao-base's starters with `uv` as bao-base's uv: .uv/<pin>/uv links to it.
    `pyproject` is its pyproject.toml when given. Returns the folder, resolved."""
    shutil.copytree(BAO_BASE / "tool" / "src" / "bao_base", root / "tool" / "src" / "bao_base")
    shutil.copy2(BAO_BASE / "run", root / "run")
    (root / "bin").mkdir()
    for starter in ("ruff", "uv", "git-dep", "install-node"):
        shutil.copy2(BAO_BASE / "bin" / starter, root / "bin" / starter)
    for pin in ("uv.toml", ".nvmrc", ".python-version"):
        shutil.copy2(BAO_BASE / pin, root / pin)
    (root / ".uv" / PIN).mkdir(parents=True)
    (root / ".uv" / PIN / "uv").symlink_to(uv)
    if pyproject is not None:
        (root / "pyproject.toml").write_text(pyproject)
    return root.resolve()
