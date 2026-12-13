"""Tests for bao_base.log: Python's logging, configured to show a message as bin/run/logging shows it.

A message is its level's name, padded to five and coloured on a terminal, then the text. BAO_BASE_VERBOSITY sets
which levels show: INFO and above at 0, INFO1 to INFO4 as it rises to 4, only WARN and ERROR below 0. DEBUG names
the modules whose debug messages show. An error says where it was logged, and so does every message while DEBUG is
set. Only bao-base's own messages are shown: a library's keep Python's defaults.
"""

import io
import logging

import pytest

from bao_base import log

HERE = __file__
OLIVE = "\x1b[0;32m"
PLAIN = "\x1b[0m"


class Terminal(io.StringIO):
    """A stream that says it is a terminal."""

    def isatty(self) -> bool:
        return True


def written(environ: dict[str, str], *messages: tuple[int, str], logger: str = "bao_base.subject", stream=None) -> str:
    """What logging writes for each (level, text) of `messages`, logged to `logger`, once configured from `environ`."""
    stream = io.StringIO() if stream is None else stream
    log.configure(environ, stream)
    for level, text in messages:
        logging.getLogger(logger).log(level, text)
    return stream.getvalue()


def test_info_shows_at_the_default_verbosity():
    assert written({}, (logging.INFO, "hello")) == "INFO  hello\n"


@pytest.mark.parametrize("verbosity", [1, 2, 3, 4])
def test_each_info_level_shows_from_its_verbosity(verbosity):
    level = getattr(log, f"INFO{verbosity}")

    assert written({"BAO_BASE_VERBOSITY": str(verbosity)}, (level, "hello")) == f"INFO{verbosity} hello\n"
    assert written({"BAO_BASE_VERBOSITY": str(verbosity - 1)}, (level, "hello")) == ""


def test_below_zero_only_warn_and_error_show():
    messages = [(logging.INFO, "info"), (logging.WARNING, "warning"), (logging.ERROR, "error")]

    shown = written({"BAO_BASE_VERBOSITY": "-1"}, *messages).splitlines()

    assert shown[0] == "WARN  warning"
    assert shown[1].startswith("ERROR "), shown
    assert "info" not in "\n".join(shown)


def test_debug_shows_only_for_the_modules_DEBUG_names():
    assert written({"DEBUG": "other,subject"}, (logging.DEBUG, "hello")).endswith("      hello\n")
    assert written({"DEBUG": "other"}, (logging.DEBUG, "hello")) == ""


def test_DEBUG_names_a_tool_as_it_is_typed():
    # A tool's name has hyphens where its module's name has underscores: `regression-of`, `bao_base.regression_of`.
    assert "hello" in written({"DEBUG": "regression-of"}, (logging.DEBUG, "hello"), logger="bao_base.regression_of")


def test_DEBUG_all_shows_every_module():
    assert "hello" in written({"DEBUG": "all"}, (logging.DEBUG, "hello"), logger="bao_base.any_module")


def test_a_message_of_several_lines_is_indented_under_its_level():
    assert written({}, (logging.INFO, "one\ntwo")) == "INFO  one\n      two\n"


def test_an_error_says_where_it_was_logged():
    first, second = written({}, (logging.ERROR, "it failed")).splitlines()

    assert first.startswith(f"ERROR {HERE}:"), first
    assert second == "      it failed"


def test_with_DEBUG_set_every_message_says_where_it_was_logged():
    first, second = written({"DEBUG": "other"}, (logging.INFO, "hello")).splitlines()

    assert first.startswith("INFO  ") and first.endswith(":"), first
    assert second == "      hello"


def test_the_level_is_coloured_on_a_terminal():
    assert written({}, (logging.INFO, "hello"), stream=Terminal()) == f"{OLIVE}INFO  {PLAIN}hello\n"


def test_no_colour_off_a_terminal():
    assert "\x1b" not in written({}, (logging.INFO, "hello"), stream=io.StringIO())


def test_no_colour_with_NO_COLOR_set():
    assert "\x1b" not in written({"NO_COLOR": "1"}, (logging.INFO, "hello"), stream=Terminal())


def test_a_librarys_info_messages_are_not_shown():
    assert written({}, (logging.INFO, "hello"), logger="some_library") == ""


def test_configured_twice_each_message_is_written_once():
    stream = io.StringIO()
    log.configure({}, stream)

    assert written({}, (logging.INFO, "hello"), stream=stream) == "INFO  hello\n"
