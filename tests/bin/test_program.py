"""Tests for bao_base.program, which runs a program to its end: Ctrl-C reaches the program, the program decides how to
end, and a tool ends the same way, through log.entry_point.

A tool here is a small Python file of the test's own, whose main log.entry_point wraps, run under this interpreter.
"""

import os
import signal
import subprocess
import sys

import pytest

from bao_base import program

# Python that ends its own process by the signal named, whatever the signal's action was at its start
_ENDS_BY = "import os, signal; signal.signal(signal.{name}, signal.SIG_DFL); os.kill(os.getpid(), signal.{name})"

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


# ── a Ctrl-C reaches the tool and its program alike, and can reach the tool at any point of its wait: the wait ends as
# the program ended wherever the Ctrl-C lands ──


@pytest.fixture
def sigint_restored():
    """Put back, after the test, the SIGINT handler this process had before it."""
    found = signal.getsignal(signal.SIGINT)
    yield
    signal.signal(signal.SIGINT, found)


@pytest.fixture
def sigint_as_the_wait_returns(monkeypatch) -> list[int]:
    """Have a SIGINT reach this process the moment the system hands it a program's end, which it hands over once: on
    return from the first `os.waitpid` that gives an end. The process ids of the programs it was raised for."""
    waitpid = os.waitpid
    raised_for: list[int] = []

    def waitpid_then_sigint(pid: int, options: int) -> tuple[int, int]:
        ended = waitpid(pid, options)
        if ended[0] == pid and not raised_for:
            raised_for.append(pid)
            signal.raise_signal(signal.SIGINT)
        return ended

    monkeypatch.setattr(os, "waitpid", waitpid_then_sigint)
    return raised_for


def test_a_ctrl_c_as_the_wait_returns_keeps_the_signal_that_ended_the_program(
    sigint_restored, sigint_as_the_wait_returns
):
    # SIGINT handled as Python handles it in a tool started at a terminal
    signal.signal(signal.SIGINT, signal.default_int_handler)
    process = subprocess.Popen([sys.executable, "-c", _ENDS_BY.format(name="SIGINT")])
    with pytest.raises(program.Stopped) as stopped:
        program.wait(process)
    assert sigint_as_the_wait_returns == [process.pid]
    assert stopped.value.signal == signal.SIGINT
    assert stopped.value.ended.interrupted


def test_a_ctrl_c_as_the_wait_returns_keeps_the_programs_exit_status(sigint_restored, sigint_as_the_wait_returns):
    signal.signal(signal.SIGINT, signal.default_int_handler)
    process = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    assert program.wait(process) == program.Ended(7, True)
    assert sigint_as_the_wait_returns == [process.pid]


def test_the_wait_leaves_sigint_handled_as_it_found_it(sigint_restored):
    # after a wait that returns, and after one that raises Stopped
    def the_tests_own(number, frame):
        raise AssertionError("no SIGINT is sent in this test")

    signal.signal(signal.SIGINT, the_tests_own)
    assert program.run([sys.executable, "-c", "raise SystemExit(7)"]) == 7
    assert signal.getsignal(signal.SIGINT) is the_tests_own
    with pytest.raises(program.Stopped):
        program.run([sys.executable, "-c", _ENDS_BY.format(name="SIGTERM")])
    assert signal.getsignal(signal.SIGINT) is the_tests_own


def test_a_sigint_the_tool_ignores_stays_ignored_through_the_wait(sigint_restored, sigint_as_the_wait_returns):
    # a tool started with SIGINT ignored, as a shell starts a command it does not wait for
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    process = subprocess.Popen([sys.executable, "-c", "raise SystemExit(7)"])
    assert program.wait(process) == program.Ended(7, False)
    assert sigint_as_the_wait_returns == [process.pid]
    assert signal.getsignal(signal.SIGINT) is signal.SIG_IGN
