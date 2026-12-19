"""Tests for bao_base.program, which runs a program to its end: Ctrl-C reaches the program, the program decides how to
end, and a tool ends the same way, through log.entry_point.

A tool here is a small Python file of the test's own, whose main log.entry_point wraps, run under this interpreter.
"""

import signal
import subprocess
import sys

import pytest

from bao_base import program

# Python that ends its own process by the signal named
_ENDS_BY = "import os, signal; os.kill(os.getpid(), signal.{name})"

_TOOL = """import sys

from bao_base import log, program


@log.entry_point
def main():
{body}


sys.exit(main())
"""


def _run_tool(tmp_path, body: str) -> subprocess.CompletedProcess:
    """Run a tool whose main is `body`, indented as a function's body."""
    tool = tmp_path / "tool.py"
    tool.write_text(_TOOL.format(body=body))
    return subprocess.run([sys.executable, str(tool)], capture_output=True, text=True)


def test_a_programs_exit_status_is_returned():
    assert program.run([sys.executable, "-c", "raise SystemExit(7)"]) == 7


def test_a_program_a_signal_ended_raises_stopped_naming_the_signal():
    with pytest.raises(program.Stopped) as stopped:
        program.run([sys.executable, "-c", _ENDS_BY.format(name="SIGTERM")])
    assert stopped.value.signal == signal.SIGTERM


def test_a_tool_ends_by_the_signal_that_ended_its_program(tmp_path):
    # whatever started the tool learns how its program ended, as a shell learns how a program it waits for ended; the
    # tool says nothing of it, as the signal is the report
    ended = _run_tool(tmp_path, f"    return program.run([sys.executable, '-c', {_ENDS_BY.format(name='SIGTERM')!r}])")
    assert ended.returncode == -signal.SIGTERM, ended.stderr
    assert ended.stderr == ""


def test_a_ctrl_c_outside_any_program_ends_the_tool_by_sigint_without_a_traceback(tmp_path):
    ended = _run_tool(tmp_path, "    raise KeyboardInterrupt")
    assert ended.returncode == -signal.SIGINT, ended.stderr
    assert ended.stderr == ""


def test_what_a_tool_wrote_before_it_ended_by_a_signal_is_kept(tmp_path):
    # an end by a signal skips Python's own flush at its exit, and output to a pipe is held until a flush
    ended = _run_tool(tmp_path, "    print('written')\n    raise KeyboardInterrupt")
    assert ended.stdout == "written\n"
