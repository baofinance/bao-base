"""Lint the Python tools and tests: ruff, then Pyright, the type checker inside Pylance.

`run lint-python [paths...] [ruff flags...]` runs `ruff check` over the given paths (default: the conventional source
folders that exist here, ruff_runner.default_paths), then Pyright over the Python source files ruff checks there, so
ruff's settings decide for both which files are Python. A notebook is left to the editor: Pyright's command line reads
its JSON as Python source. A line naming each tool and its version comes before the tool's report. Both report, and a finding of either fails the run. A Pyright warning fails it too, as a
compiler's warning does. The flags, `--fix` and any other argument starting with `-`, are ruff's, and reach only ruff.

Both tools are the versions bao-base's environment pins, the ones the editor uses. Pyright reads its level from
`[tool.pyright]` in the folder it runs in, as Pylance does. It resolves imports in bao-base's environment, the one
this runs in, and runs the copy its package holds, so it asks the network for nothing.
"""

import logging
import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

from bao_base import log, ruff_runner

LOGGER = logging.getLogger(__name__)

# The environment's own bin folder, beside its Python, which holds the Pyright pyproject.toml pins
_TOOLS = Path(sys.executable).parent


@log.entry_point
def main():
    args = sys.argv[1:]
    paths = [arg for arg in args if not arg.startswith("-")] or ruff_runner.default_paths()
    flags = [arg for arg in args if arg.startswith("-")]
    problems = []
    LOGGER.info(f"ruff {version('ruff')}")
    status = ruff_runner.run("check", *paths, *flags)
    if status != 0:
        problems.append(f"ruff check exited {status}")
    LOGGER.info(f"pyright {version('pyright')}")
    files = ruff_runner.python_files(*paths)
    # Pyright given no file checks the whole working folder
    if not files:
        LOGGER.info("no Python file to check")
    else:
        status = subprocess.run(
            [str(_TOOLS / "pyright"), "--warnings", "--pythonpath", sys.executable, *files],
            # Pyright's package asks PyPI for a newer release on each run, to print a warning, unless this is set
            env={**os.environ, "PYRIGHT_PYTHON_IGNORE_WARNINGS": "1"},
        ).returncode
        if status != 0:
            problems.append(f"pyright exited {status}")
    if problems:
        raise log.Failure("; ".join(problems))
    return 0


if __name__ == "__main__":
    sys.exit(main())
