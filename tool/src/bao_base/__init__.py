"""bao-base's tools. Each tool is an entry point of bao-base's pyproject.toml, `bao-<name>`, which `run <name>` starts.

`run` imports from this package under the system's python3, and `bin/git-dep` under the Python uv starts it on. Both
run before bao-base's environment exists, so this file uses only the standard library.
"""

from __future__ import annotations

from pathlib import Path

# bao-base's top folder: this file is tool/src/bao_base/__init__.py in it.
BAO_BASE = Path(__file__).resolve().parents[3]


def summary(docstring: str | None) -> str:
    """A tool's one-line description, which its `--help` shows: the first line of its module's docstring, given as
    `summary(__doc__)`. Every tool has a docstring, so one without fails."""
    if docstring is None:
        raise ValueError("the module has no docstring, so its tool has no description")
    return docstring.strip().splitlines()[0]
