"""bao-base's messages, through Python's logging, shown as bin/run/logging shows them.

`configure` gives the `bao_base` logger one handler, so only bao-base's own messages are shown this way; a library's
keep Python's defaults. It reads three variables:
- BAO_BASE_VERBOSITY sets which levels show: INFO and above at 0, INFO1 to INFO4 as it rises to 4, only WARN and
  ERROR below 0.
- DEBUG, a comma-separated list, names the modules whose debug messages show: a tool's name as it is typed, or its
  module's; `all` names every module. While DEBUG is set, every message says where it was logged.
- NO_COLOR, when set to anything but nothing, turns the colour off.

A message is its level's name padded to five, then the text, each further line indented under the first. On a
terminal the level's name is coloured. An error says where it was logged. `run` imports this module under the
system's python3, so it uses only the standard library.
"""

from __future__ import annotations

import logging
from typing import Mapping, TextIO

# The levels between INFO and DEBUG, each shown from the verbosity of its number.
INFO1 = logging.INFO - 2
INFO2 = logging.INFO - 4
INFO3 = logging.INFO - 6
INFO4 = logging.INFO - 8
for _level in (INFO1, INFO2, INFO3, INFO4):
    logging.addLevelName(_level, f"INFO{(logging.INFO - _level) // 2}")

_INDENT = " " * 6
_PLAIN = "\x1b[0m"
_OLIVE = "\x1b[0;32m"
_BLUE = "\x1b[0;34m"
_RED = "\x1b[0;31m"
_BOLD_RED = "\x1b[1m\x1b[0;31m"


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
                colour = _BOLD_RED
            elif record.levelno >= logging.WARNING:
                colour = _RED
            elif record.levelno > logging.DEBUG:
                colour = _OLIVE
            else:
                colour = _BLUE
            level = f"{colour}{level}{_PLAIN}"
        text = record.getMessage()
        if record.exc_info:
            text = f"{text}\n{self.formatException(record.exc_info)}"
        text = text.replace("\n", f"\n{_INDENT}")
        if self._located or record.levelno >= logging.ERROR:
            return f"{level}{record.pathname}:{record.lineno}:\n{_INDENT}{text}"
        return f"{level}{text}"


def configure(environ: Mapping[str, str], stream: TextIO) -> None:
    """Show bao-base's messages on `stream`, as `environ`'s BAO_BASE_VERBOSITY, DEBUG and NO_COLOR ask. Configuring
    again replaces what an earlier configuration set."""
    debug = [name for name in environ.get("DEBUG", "").split(",") if name]
    handler = logging.StreamHandler(stream)
    handler.setFormatter(_Formatter(coloured=stream.isatty() and not environ.get("NO_COLOR"), located="DEBUG" in environ))
    bao_base = logging.getLogger("bao_base")
    for earlier in list(bao_base.handlers):
        bao_base.removeHandler(earlier)
    bao_base.addHandler(handler)
    bao_base.propagate = False
    level = verbosity(environ)
    bao_base.setLevel(logging.WARNING if level < 0 else logging.INFO - 2 * min(level, 4))
    for name, logger in logging.root.manager.loggerDict.items():
        if name.startswith("bao_base.") and isinstance(logger, logging.Logger):
            logger.setLevel(logging.NOTSET)
    for name in debug:
        if name == "all":
            bao_base.setLevel(logging.DEBUG)
        else:
            logging.getLogger(f"bao_base.{name.replace('-', '_')}").setLevel(logging.DEBUG)
