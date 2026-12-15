"""Tests for bao_base.log: Python's logging, configured to show bao-base's messages.

A message is its level's name, padded to five and coloured on a terminal, then the text. BAO_BASE_VERBOSITY sets
which levels show: INFO and above at 0, INFO1 to INFO4 as it rises to 4, only WARN and ERROR below 0. DEBUG names
the modules whose debug messages show. An error says where it was logged, and so does every message while DEBUG is
set. The handler is the root logger's, as Python's logging HOWTO configures an application: every module's logger is
`logging.getLogger(__name__)`, and a library's messages show the same way.

A level's colour is its style in the palette every tool's output shares, shown as rich shows a result in that style.
A tool's main wears `entry_point`, which configures the logging and reports a Failure as one error, with exit status 1.
"""

import ast
import io
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest
from rich.color import ColorSystem
from rich.style import Style

from bao_base import log

HERE = __file__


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


@pytest.mark.parametrize(
    "level, name, style",
    [
        (logging.ERROR, "ERROR", "error"),
        (logging.WARNING, "WARN", "warning"),
        (logging.INFO, "INFO", "info"),
        (log.INFO1, "INFO1", "info"),
        (logging.DEBUG, "DEBUG", "debug"),
    ],
)
def test_each_level_takes_its_colour_from_the_theme(level, name, style):
    # On a terminal a level's name shows as rich shows a result in the same style, so a message and a result of
    # one meaning look the same: an error and a failed check, an info line and a passed one.
    shown = written({"BAO_BASE_VERBOSITY": "1", "DEBUG": "subject"}, (level, "hello"), stream=Terminal())

    expected = Style.parse(log.STYLES[style]).render(f"{name:<5} ", color_system=ColorSystem.STANDARD)
    assert shown.startswith(expected), shown


def test_no_colour_off_a_terminal():
    assert "\x1b" not in written({}, (logging.INFO, "hello"), stream=io.StringIO())


def test_no_colour_with_NO_COLOR_set():
    assert "\x1b" not in written({"NO_COLOR": "1"}, (logging.INFO, "hello"), stream=Terminal())


def test_a_librarys_warning_shows_as_bao_bases():
    # The handler is the root logger's, so a library's message takes the form a tool's does.
    assert written({}, (logging.WARNING, "hello"), logger="some_library") == "WARN  hello\n"


def test_a_handler_another_put_on_the_root_stays_and_receives_bao_bases_messages():
    # pytest's log capture keeps a handler of its own on the root logger: configuring replaces only bao-base's.
    received = []

    class Recording(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            received.append(record.getMessage())

    other = Recording()
    logging.getLogger().addHandler(other)
    try:
        written({}, (logging.INFO, "first"))
        written({}, (logging.INFO, "second"))
    finally:
        logging.getLogger().removeHandler(other)

    assert received == ["first", "second"]


def test_every_module_names_its_logger_after_itself():
    # Each module's logger is the HOWTO's `logging.getLogger(__name__)`: no module types a logger's name, so none can
    # name one the configuration does not reach.
    package = Path(log.__file__).parent
    named = [
        f"{path.name}:{node.lineno}: {ast.unparse(node)}"
        for path in sorted(package.glob("*.py"))
        if path.name != "log.py"
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Call)
        and ast.unparse(node.func).endswith("getLogger")
        and ast.unparse(node) != "logging.getLogger(__name__)"
    ]

    assert named == []


def test_a_tool_run_by_python_m_reports_a_failure_as_one_error_record(tmp_path):
    # Run by `python -m`, a tool's module is `__main__`, and its error shows as it does when `run` starts the tool.
    missing = tmp_path / "Missing.sol"

    done = subprocess.run(
        [sys.executable, "-m", "bao_base.solidity_functions", str(missing)], capture_output=True, text=True
    )

    lines = done.stderr.splitlines()
    assert done.returncode == 1, done.stderr
    assert lines[0].startswith("ERROR ") and lines[0].endswith(":"), done.stderr
    assert lines[1:] == [f"      not a file: {missing}"], done.stderr


def test_configured_twice_each_message_is_written_once():
    stream = io.StringIO()
    log.configure({}, stream)

    assert written({}, (logging.INFO, "hello"), stream=stream) == "INFO  hello\n"


def test_a_copy_to_a_file_holds_each_message_uncoloured_until_configured_again(tmp_path):
    # A long run's log file holds the run's messages after what it held before, as the terminal shows them without
    # the colour. Configuring again ends the copy.
    copy = tmp_path / "run.log"
    copy.write_text("written before\n")
    stream = Terminal()
    log.configure({}, stream)
    log.copy_to_file({}, copy)

    logging.getLogger("bao_base.subject").info("hello")
    log.configure({}, io.StringIO())
    logging.getLogger("bao_base.subject").info("after")

    assert "\x1b" in stream.getvalue()
    assert copy.read_text() == "written before\nINFO  hello\n"


def _fails() -> None:
    raise log.Failure("the thing is broken\nwhat was seen")


def _calls_what_fails() -> None:
    _fails()


def _tool(main):
    """`main` as a tool's main: a function of a module of bao_base, wearing `entry_point`."""
    main.__module__ = "bao_base.subject"
    return log.entry_point(main)


def test_a_failure_is_one_error_record_naming_where_it_was_raised(monkeypatch, capsys):
    # A tool raises Failure where it finds a problem it cannot go on from, however deep; its main reports it once,
    # at the line that raised it, and exits 1.
    monkeypatch.delenv("DEBUG", raising=False)

    def main():
        _calls_what_fails()
        return 0

    status = _tool(main)()

    raised_at = _fails.__code__.co_firstlineno + 1
    assert status == 1
    assert capsys.readouterr().err == f"ERROR {HERE}:{raised_at}:\n      the thing is broken\n      what was seen\n"


def test_the_entry_point_configures_logging_from_the_environment(monkeypatch, capsys):
    # A tool's main configures nothing itself: its messages show as the environment asks.
    monkeypatch.setenv("BAO_BASE_VERBOSITY", "1")
    monkeypatch.delenv("DEBUG", raising=False)

    def main():
        logging.getLogger("bao_base.subject").log(log.INFO1, "detail")

    _tool(main)()

    assert capsys.readouterr().err == "INFO1 detail\n"


def test_a_main_that_ends_gives_its_own_status():
    # Only a Failure changes the status: a main's own return is its exit status.
    def main():
        return 3

    assert _tool(main)() == 3


def test_any_other_exception_passes_through():
    # Only the error a tool expects is caught: a defect surfaces with its traceback.
    def main():
        raise ValueError("not a failure")

    with pytest.raises(ValueError, match="not a failure"):
        _tool(main)()


# --- show_version: the line naming a program of another package, and its version --------------------------------


def _program(folder: Path, name: str, script: str) -> Path:
    """A program called `name` in `folder` that runs the bash `script`."""
    program = folder / name
    program.write_text(f"#!/usr/bin/env bash\n{script}")
    program.chmod(0o755)
    return program


def test_a_programs_name_and_version_are_logged(tmp_path, logged):
    # The line names the program by its file name, and its version by the first three dotted numbers its --version
    # prints: a leading v and the text around them are left out.
    script = '[[ "$*" == --version ]] || exit 9\necho "Subject, the checker"\necho "version: v1.2.3 (build 4.5.6.7)"\n'
    program = _program(tmp_path, "subject", script)

    log.show_version(program)

    assert logged.readouterr().err == "INFO  subject 1.2.3\n"


def test_the_version_is_asked_in_the_environment_given(tmp_path, logged):
    # A program whose runs need settings of their own is asked its version with the same settings.
    program = _program(tmp_path, "subject", 'echo "subject ${SUBJECT_VERSION}"\n')

    log.show_version(program, {**os.environ, "SUBJECT_VERSION": "7.8.9"})

    assert logged.readouterr().err == "INFO  subject 7.8.9\n"


def _asks_for_the_version(program: Path) -> None:
    log.show_version(program)


def test_with_DEBUG_set_the_version_line_says_where_it_was_asked(tmp_path):
    # The place the line names is the tool's line that asked for the version, not a line of the log module.
    program = _program(tmp_path, "subject", 'echo "subject 1.2.3"\n')
    stream = io.StringIO()
    log.configure({"DEBUG": "other"}, stream)

    _asks_for_the_version(program)

    asked_at = _asks_for_the_version.__code__.co_firstlineno + 1
    assert stream.getvalue() == f"INFO  {HERE}:{asked_at}:\n      subject 1.2.3\n"


def test_a_version_output_holding_no_version_stops_the_run(tmp_path):
    # Output holding no version stops the run, quoting the output.
    program = _program(tmp_path, "subject", "echo 'subject, a build without a version'\n")

    with pytest.raises(log.Failure) as raised:
        log.show_version(program)

    said = "'subject, a build without a version\\n'"
    assert str(raised.value) == f"subject --version said {said}, which holds no version"


def test_a_version_request_that_fails_stops_the_run(tmp_path):
    # A --version that fails stops the run, with its exit status and all it printed.
    program = _program(tmp_path, "subject", "echo 'on standard output'\necho 'on standard error' >&2\nexit 4\n")

    with pytest.raises(log.Failure) as raised:
        log.show_version(program)

    assert str(raised.value) == "subject --version exited 4\non standard output\non standard error"
