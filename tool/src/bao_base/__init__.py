"""bao-base's tools. Each tool is an entry point of bao-base's pyproject.toml, `bao-<name>`, which `run <name>` starts.

`run` and `bin/git-dep` import from this package under the system's python3, before bao-base's environment exists, so
this file uses only the standard library.
"""

from pathlib import Path

# bao-base's top folder: this file is tool/src/bao_base/__init__.py in it.
BAO_BASE = Path(__file__).resolve().parents[3]
