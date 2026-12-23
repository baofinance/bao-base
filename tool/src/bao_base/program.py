"""Running a program to its end, Ctrl-C included, and ending as it ended.

A program a tool runs is in the tool's process group, so a Ctrl-C typed at the terminal reaches both. The program
decides how to end, and the tool waits for it however long that takes: Python's own `subprocess.run` and
`subprocess.call` kill the program 0.25 s after a Ctrl-C, and its last output and its status with it.

A program a signal ended raises `Stopped`, which unwinds the tool as any exception does, its `finally` blocks run.
`log.entry_point` then ends the tool by the same signal, as Martin Cracauer's "Proper handling of SIGINT/SIGQUIT"
(https://www.cons.org/cracauer/sigint.html) sets out and bash follows. So whatever started the tool learns how its
program ended, and a shell script stops at a Ctrl-C. A program that exits with a status, after a Ctrl-C or not, has its
status returned.

`run` imports this module under the system's python3, so it uses only the standard library.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from types import FrameType
from typing import NamedTuple, NoReturn


class Ended(NamedTuple):
    """How a program ended with an exit status: `status`, and `interrupted`, whether a Ctrl-C reached this process
    while it ran."""

    status: int
    interrupted: bool


class Stopped(BaseException):
    """A program this process waited for was ended by a signal. Uncaught, it ends the tool by the same signal
    (`log.entry_point`). A BaseException, as KeyboardInterrupt is, so a handler of the tool's own errors lets it
    through."""

    def __init__(self, ended: Ended):
        self.ended = ended
        # Popen gives the status of a program a signal ended as minus the signal's number
        self.signal = signal.Signals(-ended.status)
        super().__init__(f"ended by {self.signal.name}")


def wait(process: subprocess.Popen, interrupted: bool = False) -> Ended:
    """Wait for `process` to end, through every Ctrl-C, each of which reaches it too. `interrupted` says whether a
    Ctrl-C reached this process before the wait. Raises Stopped when a signal ended it.

    During the wait a SIGINT is recorded and raises nothing, as Python's `signal` documentation advises a program that
    must be reliable, and as bash and POSIX's `system()` set SIGINT aside while they wait. The system gives a program's
    end once: a KeyboardInterrupt raised after it gave it, and before Popen kept it, would lose it, and Popen would then
    answer 0. A SIGINT this process ignores stays ignored. Python sets a signal's handler only on a process's main
    thread: a wait on another thread raises ValueError."""

    def record(number: int, frame: FrameType | None) -> None:
        nonlocal interrupted
        interrupted = True

    found = signal.getsignal(signal.SIGINT)
    if found is not signal.SIG_IGN:
        signal.signal(signal.SIGINT, record)
    try:
        status = process.wait()
    finally:
        signal.signal(signal.SIGINT, found)
    ended = Ended(status, interrupted)
    if status < 0:
        raise Stopped(ended)
    return ended


def run(command: Sequence[str | os.PathLike[str]], **popen) -> int:
    """Run `command`, with `popen` as Popen's arguments, to its end; its exit status. Raises Stopped when a signal
    ended it."""
    return wait(subprocess.Popen(command, **popen)).status


def end_by(number: int) -> NoReturn:
    """End this process by the signal `number`, what it wrote flushed first: an end by a signal skips Python's own
    flush at its exit."""
    sys.stdout.flush()
    sys.stderr.flush()
    # SIGKILL's action cannot be changed, and is always to end the process
    if number != signal.SIGKILL:
        signal.signal(number, signal.SIG_DFL)
    os.kill(os.getpid(), number)
    raise RuntimeError(f"this process outlived {signal.Signals(number).name}, sent to itself")
