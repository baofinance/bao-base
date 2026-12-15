"""Lint the Python tools and tests: ruff, then Pyright, the type checker inside Pylance.

`run lint-python [paths...] [ruff flags...]` runs `ruff check`, then Pyright, over the given paths (default: the
conventional source folders that exist here, ruff_runner.default_paths). Both report, and a finding of either fails
the run. A Pyright warning fails it too, as a compiler's warning does. The flags, `--fix` and any other argument
starting with `-`, are ruff's, and reach only ruff.

Both tools are the versions bao-base's environment pins, the ones the editor uses. Pyright reads its level from
`[tool.pyright]` in the folder it runs in, as Pylance does. It resolves imports in bao-base's environment, the one
this runs in, and runs the copy its package holds, so it asks the network for nothing.
"""

import os
import subprocess
import sys
from pathlib import Path

from bao_base import log, ruff_runner

# The environment's own bin folder, beside its Python, which holds the Pyright pyproject.toml pins
_TOOLS = Path(sys.executable).parent


@log.entry_point
def main():
    args = sys.argv[1:]
    paths = [arg for arg in args if not arg.startswith("-")] or ruff_runner.default_paths()
    flags = [arg for arg in args if arg.startswith("-")]
    problems = []
    status = ruff_runner.run("check", *paths, *flags)
    if status != 0:
        problems.append(f"ruff check exited {status}")
    status = subprocess.run(
        [str(_TOOLS / "pyright"), "--warnings", "--pythonpath", sys.executable, *paths],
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
