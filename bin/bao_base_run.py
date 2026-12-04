"""bao-base's command runner, `run`, and a command through it as a person types it from the folder they are in: the
form in which run-script, run-batch and run-and-verify print the next command to run."""

from __future__ import annotations

import os
import shlex
from collections.abc import Sequence
from pathlib import Path

# bao-base's command runner
RUN = Path(__file__).resolve().parent.parent / "run"


def typed(arguments: Sequence[str]) -> str:
    """The command line that runs `arguments` through bao-base's runner from here: the runner's path from here, with `./`
    before it when that path names no folder, as the shell runs a file only by a path; then the arguments, each quoted
    as the shell needs."""
    run = os.path.relpath(RUN)
    run = run if os.sep in run else f".{os.sep}{run}"
    return f"{run} {shlex.join(arguments)}"
