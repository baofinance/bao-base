"""Find and run the bao-base project's ruff - the one resolver shared by the `fmt-python` /
`lint-python` wrappers, so "which ruff" lives in a single place.

Ruff comes from bao-base's environment (its pyproject.toml owns the version AND the `[tool.ruff]`
config): `run` starts the wrappers there, with that environment's commands first on the PATH, and the
editor's bin/ruff runs the same ruff. The `format`/`check` subcommand and any flags are the caller's;
this just hands them to ruff.
"""

import subprocess
from pathlib import Path

from bao_base import program

DEFAULT_PATHS = ("bin", "run", "script", "scripts", "test", "tests", "tool")


def default_paths() -> list[str]:
    """The conventional source folders and files (relative to the cwd) that exist - fmt-python / lint-python's
    default scan scope when no paths are given, so neither wrapper nor any consumer's package.json
    repeats them. The candidate list is the union across bao-base-style repos (bao-base has bin, run, tests and
    tool; consumers may add script/scripts/tests); each repo contributes only the paths it actually has."""
    return [path for path in DEFAULT_PATHS if Path(path).exists()]


def run(*args: str) -> int:
    """Run the ruff of the environment this runs in, bao-base's; return ruff's exit code."""
    return program.run(["ruff", *args])


def python_files(*paths: str) -> list[str]:
    """The Python source files `ruff check` checks under `paths`, each an absolute path. Ruff's settings decide which
    files are Python: its `extend-include` adds scripts without a .py ending, and its excludes leave folders such as
    lib out. Ruff also checks two kinds of file that are not Python source, and these are left out: a pyproject.toml,
    for ruff's own settings, and a notebook, a JSON file of cells."""
    listed = subprocess.run(["ruff", "check", "--show-files", *paths], stdout=subprocess.PIPE, text=True, check=True)
    return [
        file
        for file in listed.stdout.splitlines()
        if Path(file).name != "pyproject.toml" and Path(file).suffix != ".ipynb"
    ]
