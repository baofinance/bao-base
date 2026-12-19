"""bao-base's messages, through Python's logging.

Each module logs to `logging.getLogger(__name__)`, as Python's logging HOWTO has a library do. `configure` gives the
root logger the one handler, as the HOWTO has an application do, so a library's messages show the same way. It reads
three variables:
- BAO_BASE_VERBOSITY sets which levels show: INFO and above at 0, INFO1 to INFO4 as it rises to 4, only WARN and
  ERROR below 0.
- DEBUG, a comma-separated list, names the modules of bao_base whose debug messages show: a tool's name as it is
  typed, or its module's; `all` shows every debug message. While DEBUG is set, every message says where it was logged.
- NO_COLOR, when set to anything but nothing, turns the colour off.

A message is its level's name padded to five, then the text, each further line indented under the first. On a
terminal the level's name is coloured. An error says where it was logged. A run that keeps a log file copies its
messages there too, with `copy_to_file`. `run` imports this module under the system's python3, so it uses only the
standard library.

Every tool's output shares one palette and one pair of marks, held here: a level's name shows in its style, and a
result prints in the same styles through `bao_base.checks.THEME`, rich's form of the palette. So an error and a
failed check look the same, and so do an info line and a passed check.

A tool's main wears `entry_point`. It configures this module from the environment, and reports a `Failure`, raised
wherever a tool finds a problem it cannot go on from, as one error naming where it was raised, with exit status 1. A
tool whose program a signal ended ends by the same signal (`bao_base.program`), as does a tool a Ctrl-C reaches while
it waits for no program.

A tool that runs a program of another package calls `show_version` first, so a line naming the program and its
version comes before what the program says.
"""

from __future__ import annotations

import functools
import logging
import os
import re
import signal
import subprocess
import sys
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Mapping, Protocol

from bao_base import program

LOGGER = logging.getLogger(__name__)

# The levels between INFO and DEBUG, each shown from the verbosity of its number.
INFO1 = logging.INFO - 2
INFO2 = logging.INFO - 4
INFO3 = logging.INFO - 6
INFO4 = logging.INFO - 8
for _level in (INFO1, INFO2, INFO3, INFO4):
    logging.addLevelName(_level, f"INFO{(logging.INFO - _level) // 2}")

# Each style of bao-base's output, by what it means, written as rich reads a style, its attributes before its colour.
# The levels' names first, then a result's.
STYLES = {
    "error": "bold red",
    "warning": "red",
    "info": "green",
    "debug": "blue",
    "passed": "green",
    "passed.detail": "dim",
    "failed": "bold red",
    "failed.detail": "red",
}
# The mark a result carries.
PASSED_MARK = "✓"
FAILED_MARK = "✗"

# The terminal code of each word STYLES uses, joined as rich joins them, worked out once for each level's style: a
# word with no code fails the import.
_CODES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "blue": "34"}
_LEVEL_CODES = {
    style: ";".join(_CODES[word] for word in STYLES[style].split()) for style in ("error", "warning", "info", "debug")
}
_INDENT = " " * 6
_PLAIN = "\x1b[0m"


def verbosity(environ: Mapping[str, str]) -> int:
    """BAO_BASE_VERBOSITY, 0 when it is unset or empty."""
    return int(environ.get("BAO_BASE_VERBOSITY") or 0)


class _Formatter(logging.Formatter):
    def __init__(self, coloured: bool, located: bool) -> None:
        super().__init__()
        self._coloured = coloured
        self._located = located

    def format(self, record: logging.LogRecord) -> str:
        name = "WARN" if record.levelno == logging.WARNING else record.levelname
        level = f"{name:<5} "
        if self._coloured:
            if record.levelno >= logging.ERROR:
                style = "error"
            elif record.levelno >= logging.WARNING:
                style = "warning"
            elif record.levelno > logging.DEBUG:
                style = "info"
            else:
                style = "debug"
            level = f"\x1b[{_LEVEL_CODES[style]}m{level}{_PLAIN}"
        text = record.getMessage()
        if record.exc_info:
            text = f"{text}\n{self.formatException(record.exc_info)}"
        text = text.replace("\n", f"\n{_INDENT}")
        if self._located or record.levelno >= logging.ERROR:
            return f"{level}{record.pathname}:{record.lineno}:\n{_INDENT}{text}"
        return f"{level}{text}"


class Stream(Protocol):
    """What `configure` uses of the stream it shows messages on: whether it is a terminal, a write and a flush."""

    def isatty(self) -> bool: ...

    def write(self, text: str, /) -> int: ...

    def flush(self) -> None: ...


def configure(environ: Mapping[str, str], stream: Stream) -> None:
    """Show every message on `stream`, as `environ`'s BAO_BASE_VERBOSITY, DEBUG and NO_COLOR ask. Configuring again
    replaces what an earlier configuration set: its handlers, known by their formatter, and its levels. A handler
    another put on the root logger, such as pytest's log capture, stays."""
    debug = [name for name in environ.get("DEBUG", "").split(",") if name]
    root = logging.getLogger()
    for earlier in list(root.handlers):
        if isinstance(earlier.formatter, _Formatter):
            root.removeHandler(earlier)
            earlier.close()
    handler = logging.StreamHandler(stream)
    coloured = stream.isatty() and not environ.get("NO_COLOR")
    handler.setFormatter(_Formatter(coloured=coloured, located="DEBUG" in environ))
    root.addHandler(handler)
    level = verbosity(environ)
    root.setLevel(logging.WARNING if level < 0 else logging.INFO - 2 * min(level, 4))
    for name, logger in logging.root.manager.loggerDict.items():
        if name.startswith("bao_base.") and isinstance(logger, logging.Logger):
            logger.setLevel(logging.NOTSET)
    for name in debug:
        if name == "all":
            root.setLevel(logging.DEBUG)
        else:
            logging.getLogger(f"bao_base.{name.replace('-', '_')}").setLevel(logging.DEBUG)


def copy_to_file(environ: Mapping[str, str], path: Path) -> None:
    """Copy each message shown from here on to the end of the file at `path`, as `configure` shows it from `environ`,
    without colour. Configuring again ends the copy."""
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(_Formatter(coloured=False, located="DEBUG" in environ))
    logging.getLogger().addHandler(handler)


class Failure(Exception):
    """A problem a tool cannot go on from, said as what was observed. Its further lines, such as the output of the
    command that failed, are part of the one error its entry point reports."""


def show_version(program: str | Path, environment: Mapping[str, str] | None = None) -> None:
    """Log a line naming `program`, a program of another package, and its version: its file name, then the first three
    dotted numbers `program --version` prints, run in `environment`, or in this process's environment when that is
    None. The line says where the caller called this. A `--version` that fails, or prints no version, stops the run,
    with what it printed."""
    name = Path(program).name
    said = subprocess.run([str(program), "--version"], env=environment, capture_output=True, text=True, check=False)
    if said.returncode != 0:
        printed = [*said.stdout.splitlines(), *said.stderr.splitlines()]
        raise Failure("\n".join([f"{name} --version exited {said.returncode}", *printed]))
    version = re.search(r"\d+\.\d+\.\d+", said.stdout)
    if version is None:
        raise Failure(f"{name} --version said {said.stdout!r}, which holds no version")
    LOGGER.info(f"{name} {version.group()}", stacklevel=2)


def entry_point(main: Callable[..., int | None]) -> Callable[..., int | None]:
    """`main`, the function a `[project.scripts]` entry names, run with bao-base's messages configured from the
    environment onto standard error. A Failure it raises is logged as one error, under its module's logger and at
    the line that raised it, and the exit status is 1. A program.Stopped it raises ends the process by the signal that
    ended its program, and a KeyboardInterrupt by SIGINT, each with nothing said: the signal is the report. Any other
    exception passes through unchanged."""

    @functools.wraps(main)
    def started(*arguments, **keywords) -> int | None:
        configure(os.environ, sys.stderr)
        try:
            return main(*arguments, **keywords)
        except Failure as failure:
            raised = traceback.extract_tb(failure.__traceback__)[-1]
            logger = logging.getLogger(main.__module__)
            logger.handle(
                logger.makeRecord(
                    logger.name,
                    logging.ERROR,
                    raised.filename,
                    raised.lineno or 0,
                    str(failure),
                    (),
                    None,
                    raised.name,
                )
            )
            return 1
        except program.Stopped as stopped:
            program.end_by(stopped.signal)
        except KeyboardInterrupt:
            # a Ctrl-C that reached the tool while it waited for no program
            program.end_by(signal.SIGINT)

    return started
