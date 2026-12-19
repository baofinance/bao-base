"""Where uv keeps a project's environment, and what a program started in it is given.

uv keeps a project's environment in the folder UV_PROJECT_ENVIRONMENT names, `.venv` when it names none, and reads a
relative one from the project's folder. A program started in the environment is given what `uv run` gives one: the
environment in VIRTUAL_ENV, and its commands first on the PATH.

`run` imports this before bao-base's environment exists, so it uses only the standard library.
"""

import os
from pathlib import Path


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
