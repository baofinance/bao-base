"""bao-base's tools. Each tool is an entry point of bao-base's pyproject.toml, `bao-<name>`, which `run <name>` starts,
but those of STARTED_WITHOUT_THE_ENVIRONMENT.

bao-base's starters, `run` and the scripts in bin/, import from this package under the python3 on the PATH, before
bao-base's environment exists, so this file uses only the standard library. They read uv.toml with tomllib, which
Python 3.11 brought: an older python3 is refused here, as each starter imports this package first.
"""

from __future__ import annotations

import sys
from pathlib import Path

if sys.version_info < (3, 11):
    sys.exit(
        f"bao-base's starters need Python 3.11 or later as python3: {sys.executable} is "
        f"{'.'.join(str(part) for part in sys.version_info[:3])}."
    )

# bao-base's top folder: this file is tool/src/bao_base/__init__.py in it.
BAO_BASE = Path(__file__).resolve().parents[3]

# The tools that bring bao-base's environment to its lock, so cannot need it to start. `run <name>` starts each as the
# module bao_base.<name>, under its own python3, without site-packages: each, and every module it imports, use only the
# standard library.
STARTED_WITHOUT_THE_ENVIRONMENT = ("lock", "setup")


def summary(docstring: str | None) -> str:
    """A tool's one-line description, which its `--help` shows: the first line of its module's docstring, given as
    `summary(__doc__)`. Every tool has a docstring, so one without fails."""
    if docstring is None:
        raise ValueError("the module has no docstring, so its tool has no description")
    return docstring.strip().splitlines()[0]
