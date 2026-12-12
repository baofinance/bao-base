"""Find and run the bao-base project's ruff - the one resolver shared by the `fmt-python` /
`lint-python` wrappers, so "which ruff" lives in a single place.

Ruff comes from bao-base's environment (its pyproject.toml owns the version AND the `[tool.ruff]`
config): `run` starts the wrappers there, with that environment's commands first on the PATH, and the
editor's bin/ruff runs the same ruff. The `format`/`check` subcommand and any flags are the caller's;
this just hands them to ruff.

Named `ruff_runner`, not `ruff`: `bin/` is on `sys.path`, so a `ruff.py` here would shadow the `ruff`
package in the venv's site-packages (the ruff distribution ships a Python launcher module alongside
its binary) on `import ruff` - the same file-shadows-package trap that broke a `slither.py` attempt.
"""

import subprocess
from pathlib import Path

DEFAULT_PATHS = ("bin", "script", "scripts", "test", "tests")


def default_paths() -> list[str]:
    """The conventional source dirs (relative to the cwd) that exist - fmt-python / lint-python's
    default scan scope when no paths are given, so neither wrapper nor any consumer's package.json
    repeats them. The candidate list is the union across bao-base-style repos (bao-base uses bin/test;
    consumers may add script/scripts/tests); each repo contributes only the dirs it actually has."""
    return [directory for directory in DEFAULT_PATHS if Path(directory).is_dir()]


def run(*args: str) -> int:
    """Run the ruff of the environment this runs in, bao-base's; return ruff's exit code."""
    return subprocess.run(["ruff", *args]).returncode
