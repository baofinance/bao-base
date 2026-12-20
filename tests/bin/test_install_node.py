"""Tests for bin/install-node: the Node bao-base's .nvmrc pins, installed through nvm where the Node that runs is another,
with yarn's launcher in it. `yarn setup` runs it, and it is typed by its path on a computer without Node.

node, npm and nvm are stood in for: the real ones would install a Node and change the computer's global packages."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from environment_commands import called, environment_command

from bao_base import BAO_BASE

INSTALL_NODE = BAO_BASE / "bin" / "install-node"
# The Node bao-base pins, read as nvm reads it.
PINNED = (BAO_BASE / ".nvmrc").read_text().strip()
NVMS_INSTALLER = "https://github.com/nvm-sh/nvm#installing-and-updating"

# A stand-in for nvm.sh, which defines the shell function `nvm`: it records each call's arguments and the folder it
# ran in, in the order made, and returns the status the test gives it.
_NVM = """nvm() {{
    printf '%s|%s\\n' "$*" "$PWD" >> "$NVM_DIR/calls"
    return {status}
}}
"""


def stand_ins(tmp_path: Path, running: str | None, launcher: bool) -> tuple[Path, dict[str, str]]:
    """Stand-ins for node, answering `--version` with `running`, or no node where it is None, and for npm, whose global
    folder holds yarn's launcher where `launcher` is set. They are first on a PATH that holds no other node. Returns
    their folder, whose calls `called` reads, and the variables to run install-node with."""
    folder = tmp_path / "stand-ins"
    prefix = tmp_path / "global"
    (prefix / "bin").mkdir(parents=True)
    if launcher:
        (prefix / "bin" / "yarn").touch()
    environment_command(folder, "npm", f"if sys.argv[1:] == ['prefix', '--global']:\n    print({str(prefix)!r})")
    if running is not None:
        environment_command(folder, "node", f"print('v{running}')")
    elsewhere = [entry for entry in os.environ["PATH"].split(os.pathsep) if shutil.which("node", path=entry) is None]
    return folder, {**os.environ, "PATH": os.pathsep.join([str(folder / "bin"), *elsewhere])}


def nvm_in(tmp_path: Path, status: int = 0) -> Path:
    """An nvm folder whose nvm.sh is the stand-in, returning `status`. Returns the folder, for NVM_DIR."""
    folder = tmp_path / "nvm"
    folder.mkdir()
    (folder / "nvm.sh").write_text(_NVM.format(status=status))
    return folder


def nvm_calls(nvm: Path) -> list[tuple[str, str]]:
    """Each call of the stand-in `nvm`, in order: its arguments, and the folder it ran in."""
    calls = nvm / "calls"
    if not calls.exists():
        return []
    return [
        (arguments, folder) for arguments, _, folder in (line.partition("|") for line in calls.read_text().splitlines())
    ]


def install_node(environment: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    """bin/install-node, typed in `cwd`, with `environment`."""
    return subprocess.run(
        [str(INSTALL_NODE)], cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL, env=environment
    )


@pytest.mark.parametrize("running", ["22.12.0", None], ids=["another node", "no node"])
def test_install_node_installs_bao_bases_node_as_nvms_default(tmp_path, running):
    # Where the Node on the PATH is another, or there is none, nvm installs bao-base's and makes it its default, the
    # Node of each terminal opened after: `nvm install --default`, run in bao-base's folder, where nvm reads .nvmrc.
    folder, environment = stand_ins(tmp_path, running, launcher=True)
    nvm = nvm_in(tmp_path)

    done = install_node({**environment, "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert nvm_calls(nvm) == [("install --default", str(BAO_BASE))]


def test_install_node_says_the_node_it_installed_runs_in_a_new_terminal(tmp_path):
    # A program cannot change the Node of the terminal that started it. install-node says which Node this terminal
    # runs, and where bao-base's runs.
    folder, environment = stand_ins(tmp_path, "22.12.0", launcher=True)
    nvm = nvm_in(tmp_path)

    done = install_node({**environment, "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert (
        f"Node {PINNED} is installed, and is nvm's default. This terminal runs Node 22.12.0: Node {PINNED} runs in "
        "each terminal opened from now, and in this one after `nvm use`." in done.stderr
    ), done.stderr


def test_install_node_leaves_bao_bases_node_with_yarns_launcher_alone(tmp_path):
    # The Node on the PATH is bao-base's, and its global folder holds yarn's launcher: nothing is installed, and nvm is
    # not needed.
    folder, environment = stand_ins(tmp_path, PINNED, launcher=True)
    nvm = nvm_in(tmp_path)

    done = install_node({**environment, "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert nvm_calls(nvm) == []
    assert [(command, arguments) for command, arguments, _ in called(folder)] == [
        ("node", ["--version"]),
        ("npm", ["prefix", "--global"]),
    ]
    assert done.stderr == ""


@pytest.mark.parametrize("running", [PINNED, "22.12.0"], ids=["bao-base's node", "the node nvm installs"])
def test_install_node_installs_yarns_launcher_where_the_node_has_none(tmp_path, running):
    # nvm keeps each Node's global packages apart. Where the global folder of the Node npm runs in holds no yarn, npm
    # installs yarn's launcher there: it starts the yarn release .yarnrc.yml names.
    folder, environment = stand_ins(tmp_path, running, launcher=False)
    nvm = nvm_in(tmp_path)

    done = install_node({**environment, "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert [arguments for command, arguments, _ in called(folder) if command == "npm"] == [
        ["prefix", "--global"],
        ["install", "--global", "yarn"],
    ]


@pytest.mark.parametrize("nvm_dir", ["unset", "without nvm.sh"])
def test_install_node_names_nvms_installer_where_there_is_no_nvm(tmp_path, nvm_dir):
    # The Node on the PATH is another, and there is no nvm to install bao-base's: NVM_DIR, which nvm's installer sets,
    # is unset, or names a folder without nvm.sh. install-node fails, and names nvm's installer. Nothing is installed.
    folder, environment = stand_ins(tmp_path, "22.12.0", launcher=False)
    environment.pop("NVM_DIR", None)
    if nvm_dir == "without nvm.sh":
        (tmp_path / "nvm").mkdir()
        environment["NVM_DIR"] = str(tmp_path / "nvm")

    done = install_node(environment, tmp_path)

    assert done.returncode == 1, done.stdout + done.stderr
    assert f"Node 22.12.0 runs here, and bao-base's .nvmrc pins {PINNED}" in done.stderr, done.stderr
    assert NVMS_INSTALLER in done.stderr, done.stderr
    assert [command for command, _, _ in called(folder)] == ["node"]


def test_a_failing_nvm_ends_install_node_with_its_status(tmp_path):
    # nvm could not install the Node: its status is install-node's, and the launcher is not installed.
    folder, environment = stand_ins(tmp_path, "22.12.0", launcher=False)
    nvm = nvm_in(tmp_path, status=3)

    done = install_node({**environment, "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 3, done.stdout + done.stderr
    assert [command for command, _, _ in called(folder)] == ["node"]
