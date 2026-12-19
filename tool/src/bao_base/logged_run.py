"""Running a command with its output copied to the console and to a log file.

Shared by the long runs (CI-long, test-long), which are left going overnight and read the next morning; by CI for each
step it replays; and by the tools that read back what a program printed (regression-of, slither, validate's
upgrades-core): the console shows the run as it happens, and the log keeps it once the terminal is gone. A long run's
own messages reach the same log through `log.copy_to_file`.

The command prints as it does when run on its own. When the console is a terminal, the command gets a pseudo-terminal
of the same size: it sees a terminal, and prints its colours and progress lines. Otherwise it gets a pipe, and sees no
terminal. Either way its standard output and standard error are one stream, in the order printed. The command stays in
this process's group, so Ctrl-C reaches both: the command decides how to end, and is read and waited for to its end
(`bao_base.program`).

The console gets the output as printed. The log gets it as text: terminal codes removed, and of a line rewritten with
carriage returns, the text after the last. So a grep of the log finds what the console showed.
"""

import codecs
import errno
import os
import re
import subprocess
import termios
from datetime import datetime
from pathlib import Path
from typing import TextIO

from bao_base import program

# A terminal code, as ECMA-48 defines them: a control sequence (colours, cursor moves, erasing), an operating system
# command (a window title, a hyperlink) ended by BEL or ST, or a two-character escape.
TERMINAL_CODE = re.compile(r"\x1b(\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(\x07|\x1b\\)|[@-Z\\-_])")


def timestamped_log(name: str) -> Path:
    """Create tmp/<name>-<YYYYmmdd-HHMMSS>.log and return its path, so every run keeps its own record.

    A second run started in the same second finds the file already there and raises rather than
    writing over the first run's record.
    """
    log_file = Path("tmp") / f"{name}-{datetime.now():%Y%m%d-%H%M%S}.log"
    log_file.parent.mkdir(exist_ok=True)
    log_file.touch(exist_ok=False)
    return log_file


def run_logged(
    command: list[str],
    log_file: Path,
    console: TextIO,
    env: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> program.Ended:
    """Run `command`, copying its output to `console` as printed and appending it to `log_file` as text. Returns how
    the command ended: its exit status, and whether a Ctrl-C reached this process while it ran. Raises program.Stopped
    when a signal ended it. `env` and `cwd` are the command's environment and folder, by default this process's.

    Each line reaches the log as it arrives, so a run that is still going, or that died part-way, can be read from it.
    On Ctrl-C, which reaches the command too, the output it prints as it stops is copied.
    """
    # what the caller printed comes before the command's output
    console.flush()
    if console.isatty():
        reader, writer = os.openpty()
        termios.tcsetwinsize(writer, termios.tcgetwinsize(console.fileno()))
    else:
        reader, writer = os.pipe()
    try:
        process = subprocess.Popen(command, stdout=writer, stderr=writer, env=env, cwd=cwd)
    finally:
        os.close(writer)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    pending = ""
    interrupted = False
    with open(log_file, "a", encoding="utf-8") as out:
        while True:
            try:
                try:
                    data = os.read(reader, 65536)
                except OSError as error:
                    # Linux ends a pseudo-terminal's output with EIO once every process holding its other end has
                    # closed it; a pipe ends with no data
                    if error.errno != errno.EIO:
                        raise
                    data = b""
                console.buffer.write(data)
                console.buffer.flush()
                text = pending + decoder.decode(data, final=not data)
                # the output's last line need not end with a newline
                if not data and text:
                    text += "\n"
                *lines, pending = text.split("\n")
                for line in lines:
                    out.write(TERMINAL_CODE.sub("", line).rstrip("\r").rpartition("\r")[2] + "\n")
                out.flush()
                if not data:
                    break
            except KeyboardInterrupt:
                # the command has it too: what it prints as it stops is still to copy
                interrupted = True
    os.close(reader)
    return program.wait(process, interrupted)
