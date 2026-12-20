"""Tests for the `terminal` fixture, which runs a command on a pseudo-terminal of its own, in a session of its own."""

import os
import signal
import threading
import time

import pytest


def test_ctrl_c_at_pytest_stops_the_command_on_the_terminal(tmp_path, terminal):
    # A Ctrl-C typed at pytest's terminal does not reach a session of the command's own: the fixture passes it on,
    # reads the command to its end, then stops pytest. Here the Ctrl-C comes from another thread of pytest, once the
    # command has started; the command answers it by writing a file. Python raises the KeyboardInterrupt in the
    # process's main thread alone, so the test runs there, or fails naming the thread it ran on.
    current = threading.current_thread()
    assert current is threading.main_thread(), f"the test ran on {current.name}, not the process's main thread"
    started = tmp_path / "started"
    answered = tmp_path / "answered"
    command = ["bash", "-c", f'trap \': >"{answered}"; exit 3\' INT; : >"{started}"; while :; do sleep 0.1; done']

    def type_ctrl_c() -> None:
        while not started.exists():
            time.sleep(0.05)
        os.kill(os.getpid(), signal.SIGINT)

    threading.Thread(target=type_ctrl_c, daemon=True).start()
    with pytest.raises(KeyboardInterrupt):
        terminal.run(command, tmp_path, dict(os.environ))
    assert answered.exists()
