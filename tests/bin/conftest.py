"""Pytest configuration, the shared temp-git-repo harness for the bin regression-system tests, and the
stand-in `run` the long-run scripts are driven through."""

import errno
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
from pathlib import Path

import pytest
from environment_commands import environment_command, node_stand_ins, yarn_at_the_pin

from bao_base import BAO_BASE, log

# The folder of the environment's commands, which holds each tool's entry point, `bao-<name>`.
_ENTRY_POINTS = Path(sys.executable).parent


class _StandardError:
    """The standard error current at each write. pytest's capsys gives each phase of a test a stream of its own, and
    closes the one a fixture saw in the setup phase before the test runs."""

    def write(self, text: str) -> int:
        return sys.stderr.write(text)

    def flush(self) -> None:
        sys.stderr.flush()

    def isatty(self) -> bool:
        return sys.stderr.isatty()


@pytest.fixture
def logged(capsys):
    """`capsys`, with bao-base's messages shown on the standard error it reads as an entry point shows them at the
    default verbosity: for a test that calls a function below a tool's entry point and reads what it said."""
    log.configure({}, _StandardError())
    return capsys


@pytest.fixture
def see():
    """The end of each problem's line of a check: `see(folder, check_id)` is `, see <path>`, the path of the file in
    bao-base that explains the check `check_id`, relative to `folder`, the one the command runs in."""

    def end(folder: Path, check_id: str) -> str:
        return f", see {os.path.relpath(BAO_BASE / 'doc' / 'checks' / f'{check_id}.md', folder)}"

    return end


# A stand-in for a command a tool runs. It runs under this interpreter by its absolute path, so it never finds itself
# on PATH. It appends each call's arguments to its record as one JSON line, writes the text it was made with on each
# stream, and exits with the status it was made with. A call of `--version` alone prints the version it was made with
# and exits 0, as a real program answers it whatever its report's status. Made to report its terminal, it first prints
# whether its standard output and standard error are terminals, and the terminal's width when its standard output is
# one.
_RECORDING_STUB = """#!{python}
import json, os, sys
with open({record!r}, "a") as record:
    record.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["--version"]:
    print({version!r})
    sys.exit(0)
if {reports_its_terminal}:
    print("stdout is a terminal:", os.isatty(1))
    print("stderr is a terminal:", os.isatty(2))
    if os.isatty(1):
        print("columns:", os.get_terminal_size(1).columns)
sys.stdout.write({stdout!r})
sys.stderr.write({stderr!r})
sys.exit({exit_code})
"""


class RecordingStub:
    """A command first on `environ`'s PATH that records the arguments of each call to it. It is in `folder` with every
    other stub the test made, so each stub's `environ` finds them all."""

    def __init__(self, environ: dict[str, str], folder: Path, record: Path):
        self.environ = environ
        self.folder = folder
        self._record = record

    def calls(self) -> list[list[str]]:
        """The arguments of each call, in order; none when it was not called."""
        if not self._record.exists():
            return []
        return [json.loads(line) for line in self._record.read_text().splitlines()]


@pytest.fixture
def recording_stub(tmp_path):
    """Makes a stub of the command `name` that writes `stdout` and `stderr` and exits with `exit_code`, and answers
    `--version` with `version`: `recording_stub("solhint", exit_code=1)`. With `reports_its_terminal`, it first prints
    whether it writes to a terminal: `stdout is a terminal: True`, `stderr is a terminal: True`, `columns: 123`."""
    folder = tmp_path / "recording-stubs"
    folder.mkdir()

    def make(
        name: str,
        exit_code: int = 0,
        stdout: str = "",
        stderr: str = "",
        version: str = "1.2.3",
        reports_its_terminal: bool = False,
    ) -> RecordingStub:
        record = folder / f"{name}.jsonl"
        command = folder / name
        command.write_text(
            _RECORDING_STUB.format(
                python=sys.executable,
                record=str(record),
                stdout=stdout,
                stderr=stderr,
                exit_code=exit_code,
                version=version,
                reports_its_terminal=reports_its_terminal,
            )
        )
        command.chmod(0o755)
        return RecordingStub({**os.environ, "PATH": f"{folder}{os.pathsep}{os.environ['PATH']}"}, folder, record)

    return make


@pytest.fixture(autouse=True)
def no_nvm(tmp_path, monkeypatch) -> None:
    """NVM_DIR names a folder without nvm.sh in every test: bin/install-node, which `yarn setup` runs, finds no nvm to
    install a Node with, and fails, where a test reaches it with a Node on the PATH other than bao-base's."""
    monkeypatch.setenv("NVM_DIR", str(tmp_path / "no-nvm"))


@pytest.fixture
def stand_ins(tmp_path, monkeypatch) -> Path:
    """Stand-ins for yarn, uv, node and npm, for a tool that starts them, in one folder: each records its calls, in
    order (`environment_commands.called`), and ends with 0. yarn, node and npm are found on the PATH; yarn is
    `yarn_at_the_pin`, and node and npm are those of `node_stand_ins`. The uv stand-in is found as `run` hands bao-base's
    uv over, by its path in `UV`, and is not on the PATH. `VIRTUAL_ENV` names the environment of another project, as it
    does where `run` starts a tool. A test makes one end otherwise with `environment_command`. Returns the folder."""
    folder = tmp_path / "stand-ins"
    yarn_at_the_pin(folder)
    environment_command(folder, "uv")
    node_stand_ins(folder)
    on_the_path = tmp_path / "on-the-path"
    on_the_path.mkdir()
    for name in ("yarn", "node", "npm"):
        (on_the_path / name).symlink_to(folder / "bin" / name)
    monkeypatch.setenv("PATH", f"{on_the_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("UV", str(folder / "bin" / "uv"))
    monkeypatch.setenv("VIRTUAL_ENV", str(tmp_path / "the-environment-of-another-project"))
    return folder


class Terminal:
    """A pseudo-terminal `columns` wide, on which a command runs as it does when typed at a terminal."""

    # not a width any terminal starts with
    columns = 123

    def run(
        self, command: list[str], cwd: Path, env: dict[str, str], interrupt_once: Path | None = None
    ) -> tuple[int, str]:
        """Run `command` in `cwd` with `env`, writing to the terminal: its exit status and what the terminal received.
        With `interrupt_once`, a path: Ctrl-C reaches the command's process group once a file is there.

        The command alone decides when the run ends, and how: there is no time limit. The terminal is read while the
        command runs, as a terminal is: one left unread fills, and stops whatever writes to it. The command runs in a
        session of its own, so the Ctrl-C reaches no process of pytest's. A Ctrl-C at pytest is passed on to the
        command's process group; the command is read and waited for to its end, then pytest stops."""
        controller, terminal = os.openpty()
        termios.tcsetwinsize(terminal, (24, self.columns))
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=terminal,
            stderr=terminal,
            start_new_session=True,
        )
        os.close(terminal)
        received = bytearray()
        interrupted = False
        while True:
            try:
                # the wait for output is cut short only to look for `interrupt_once`'s file
                if interrupt_once is not None and interrupt_once.exists():
                    self._ctrl_c(process)
                    interrupt_once = None
                ready, _, _ = select.select([controller], [], [], 0.05)
                if not ready:
                    continue
                try:
                    data = os.read(controller, 65536)
                except OSError as error:
                    # Linux ends a pseudo-terminal's output with EIO once every process that writes to it has closed it
                    assert error.errno == errno.EIO, error
                    break
                if not data:
                    break
                received += data
            except KeyboardInterrupt:
                self._ctrl_c(process)
                interrupted = True
        os.close(controller)
        while True:
            try:
                status = process.wait()
                break
            except KeyboardInterrupt:
                self._ctrl_c(process)
                interrupted = True
        if interrupted:
            raise KeyboardInterrupt
        return status, received.decode()

    @staticmethod
    def _ctrl_c(process: subprocess.Popen) -> None:
        """Send SIGINT to the process group `process` leads, as Ctrl-C at its terminal does. A group with no process
        left has ended, and is sent nothing."""
        try:
            os.killpg(process.pid, signal.SIGINT)
        except ProcessLookupError:
            pass


@pytest.fixture
def terminal():
    """A pseudo-terminal to run a command on: `terminal.run(command, cwd, env)`."""
    return Terminal()


class GitRepo:
    """A throwaway git repo for driving a regression file into each state the ratchet distinguishes.

    `file` is the regression file's repo-relative path. The state is set by the combination of HEAD,
    the index (`git show :file`), and the working-tree copy - which is what the tools read to tell a
    present baseline from a working-copy deletion, a staged deletion, or a never-tracked file.
    """

    def __init__(self, root: Path, file: str = "regression/f.txt"):
        self.root = root
        self.file = file
        self._path = root / file

    def _git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def init(self):
        self._git("init", "-q")

    def write(self, text: str):
        """Write the working-tree copy (an unstaged edit); the index is untouched."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(text)

    def commit(self, text: str):
        """Commit `text` as the baseline: present in HEAD, the index, and the working tree."""
        self.write(text)
        self._git("add", "-A")
        self._git("commit", "-qm", "baseline")

    def stage(self, text: str):
        """Stage `text` without committing: it becomes the index (`git show :file`) baseline."""
        self.write(text)
        self._git("add", self.file)

    def stage_deletion(self):
        """Delete the working copy AND stage the deletion: the index has no version, HEAD still does."""
        self._path.unlink()
        self._git("add", self.file)

    def delete_worktree(self):
        """Delete only the working copy; the index still holds it (an unstaged deletion)."""
        self._path.unlink()

    def read(self) -> str:
        return self._path.read_text()

    def exists(self) -> bool:
        return self._path.exists()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """An initialised throwaway git repo with the process CWD moved into it.

    The tools resolve the baseline and the working-tree file relative to the CWD (they run from the
    repo root in production), so the fixture chdirs there and tests address the file by its
    repo-relative path. `regression/` is pre-created because the wrappers `mkdir -p` it before the
    ratchet runs.
    """
    repo = GitRepo(tmp_path)
    repo.init()
    (tmp_path / "regression").mkdir()
    monkeypatch.chdir(tmp_path)
    return repo


# The stand-in for bao-base's `run`. It records every call, prints a line naming it, and fails, or ends by SIGTERM,
# when told to. `test-long` is the exception: it runs the REAL test-long, and ends as it ended, as `run` does. So
# CI-long is exercised against the real test-long, which in turn calls back into this stand-in for each `run test`.
_FAKE_RUN = """#!{python}
import json, os, signal, subprocess, sys

argv = sys.argv[1:]
with open({record!r}, "a") as record:
    record.write(json.dumps({{"argv": argv, "fuzz_runs": os.environ.get("FOUNDRY_FUZZ_RUNS")}}) + "\\n")

if argv[0] == "test-long":
    status = subprocess.run([{test_long!r}, *argv[1:]]).returncode
    if status < 0:
        os.kill(os.getpid(), -status)
    sys.exit(status)

if argv[0] in os.environ.get("FAKE_RUN_SIGNAL_COMMANDS", "").split():
    os.kill(os.getpid(), signal.SIGTERM)

print("output of run " + " ".join(argv), flush=True)
fail_commands = os.environ.get("FAKE_RUN_FAIL_COMMANDS", "").split()
# "1" fails the run with --fuzz-seed 1; "random" fails every other seed
fail_seeds = os.environ.get("FAKE_RUN_FAIL_SEEDS", "").split()
seed = argv[argv.index("--fuzz-seed") + 1] if "--fuzz-seed" in argv else None
failing_seed = seed is not None and (seed in fail_seeds or (seed != "1" and "random" in fail_seeds))
sys.exit(1 if argv[0] in fail_commands or failing_seed else 0)
"""


class FakeBaoBase:
    """A bao-base directory holding only the stand-in `run`, and a working directory to run from.

    The long-run scripts reach every other command through `$BAO_BASE_DIR/run`, so pointing
    BAO_BASE_DIR here drives the real scripts end to end with nothing real run underneath.
    """

    def __init__(self, root: Path):
        self.work = root / "work"
        self.work.mkdir()
        self._base = root / "bao-base"
        self._base.mkdir()
        self._record = root / "calls.jsonl"
        self._record.touch()
        run = self._base / "run"
        run.write_text(
            _FAKE_RUN.format(
                python=sys.executable, record=str(self._record), test_long=str(_ENTRY_POINTS / "bao-test-long")
            )
        )
        run.chmod(0o755)
        # yarn puts a `run` of its own (`yarn run`) on PATH inside every script, so a bare `run` reaches
        # yarn instead of bao-base; this stands in for it
        self._decoy_path = root / "decoy-path"
        self._decoy_path.mkdir()
        decoy = self._decoy_path / "run"
        decoy.write_text('#!/bin/sh\necho "decoy run on PATH: $*"\nexit 1\n')
        decoy.chmod(0o755)
        self._env = {**os.environ, "BAO_BASE_DIR": str(self._base)}
        self._env.pop("FOUNDRY_FUZZ_RUNS", None)

    def run_script(
        self, script, *args, fail_commands=(), fail_seeds=(), signal_commands=(), env=None, in_bao_base=False
    ):
        """Run the real tool `script`, by its entry point, from the working directory; the completed process. Each of
        `signal_commands` ends by SIGTERM when the stand-in `run` is given it.

        `in_bao_base` runs it the way `yarn` does inside bao-base itself: from the bao-base directory,
        where `run` sets BAO_BASE_DIR to ".", with yarn's own `run` on PATH.
        """
        process_env = {
            **self._env,
            "FAKE_RUN_FAIL_COMMANDS": " ".join(fail_commands),
            "FAKE_RUN_FAIL_SEEDS": " ".join(fail_seeds),
            "FAKE_RUN_SIGNAL_COMMANDS": " ".join(signal_commands),
            **(env or {}),
        }
        if in_bao_base:
            process_env["BAO_BASE_DIR"] = "."
            process_env["PATH"] = f"{self._decoy_path}{os.pathsep}{process_env['PATH']}"
        return subprocess.run(
            [str(_ENTRY_POINTS / f"bao-{script}"), *args],
            cwd=self._base if in_bao_base else self.work,
            env=process_env,
            capture_output=True,
            text=True,
            check=False,
        )

    def calls(self, command=None):
        """Every call the stand-in `run` received, in order, optionally only those of one command."""
        calls = [json.loads(line) for line in self._record.read_text().splitlines()]
        return [call for call in calls if command is None or call["argv"][0] == command]

    def seeds(self):
        """The --fuzz-seed of each `run test` call, in order."""
        return [call["argv"][call["argv"].index("--fuzz-seed") + 1] for call in self.calls("test")]

    def logs(self):
        """The log files in the working directory's tmp/, by name."""
        return sorted(path.name for path in (self.work / "tmp").glob("*.log"))


@pytest.fixture
def bao_base(tmp_path):
    return FakeBaoBase(tmp_path)


@pytest.fixture(scope="session")
def bao_base_dependencies() -> Path:
    """bao-base's lib folder, holding its own dependencies: every submodule its .gitmodules lists. Skips the test
    where one of them is not checked out, which `git dep update` checks out."""
    listed = subprocess.run(
        ["git", "config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"],
        cwd=BAO_BASE,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    for line in listed:
        folder = BAO_BASE / line.split(" ", 1)[1]
        if not folder.is_dir() or not any(folder.iterdir()):
            pytest.skip("bao-base's own dependencies are not checked out")
    return BAO_BASE / "lib"


@pytest.fixture(scope="session")
def forge_project(tmp_path_factory, bao_base_dependencies):
    """A project to build bao-base's sources in that is not the repository itself, so that a test's build leaves
    the checkout as it found it. forge, run in the repository root, installs every submodule whose folder is empty
    and writes foundry.lock as it does so, and leaves its artefacts under out/. A project that is no git
    repository can do neither. It holds a copy of foundry.toml and symlinks to src, test, script and lib, through
    which forge reads sources; its out/ and cache/ are its own. Skipped where bao-base's own dependencies are not
    checked out, since a build there cannot resolve their imports."""
    project = tmp_path_factory.mktemp("bao-base-project")
    shutil.copy(BAO_BASE / "foundry.toml", project / "foundry.toml")
    for name in ("src", "test", "script", "lib"):
        (project / name).symlink_to(BAO_BASE / name, target_is_directory=True)
    return project
