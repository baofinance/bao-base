"""Tests for bin/install-node: the Node bao-base's .nvmrc pins, installed through nvm where the Node that runs is another,
with yarn's launcher in it. `yarn setup` and `yarn lock` run it, and it is typed by its path on a computer without Node.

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
# The folder, in a test's own, of the Node nvm installs, bao-base's
BAO_BASES_NODE = "bao-bases-node"

# A stand-in for nvm.sh, which defines the shell function `nvm`: it records each call's arguments and the folder it
# ran in, in the order made, and returns the status the test gives it. `nvm which` prints the path of the node of
# bao-base's Node, as the real one does for the version .nvmrc names. It changes no PATH.
_NVM = """nvm() {{
    printf '%s|%s\\n' "$*" "$PWD" >> "$NVM_DIR/calls"
    if [ "$1" = which ]; then
        printf '%s\\n' '{node}'
    fi
    return {status}
}}
"""
# A stand-in for npm, which takes its global folder as the real one does: from the Node it runs under, the first node
# on its PATH, which its first line, `#!/usr/bin/env node`, runs. `npm prefix --global` prints that folder, and
# `npm install --global yarn` puts yarn's launcher in its bin.
_NPM = """from pathlib import Path
import shutil
prefix = Path(shutil.which("node")).parent.parent
if sys.argv[1:] == ["prefix", "--global"]:
    print(prefix)
if sys.argv[1:] == ["install", "--global", "yarn"]:
    (prefix / "bin" / "yarn").touch()
"""


def a_node(folder: Path, version: str, launcher: bool) -> Path:
    """A Node's folder as nvm lays one out: in its bin, node answers `--version` with `version`, npm beside it is the
    stand-in above, and yarn's launcher is there where `launcher` is set. Returns the folder, whose calls `called`
    reads."""
    environment_command(folder, "node", f"print('v{version}')")
    environment_command(folder, "npm", _NPM)
    if launcher:
        (folder / "bin" / "yarn").touch()
    return folder


def bao_bases_node(tmp_path: Path, launcher: bool = False) -> Path:
    """The folder of the Node bao-base pins, where nvm installs it: the stand-in `nvm which` names its node."""
    return a_node(tmp_path / BAO_BASES_NODE, PINNED, launcher)


def another_node(tmp_path: Path, launcher: bool) -> Path:
    """The folder of a Node other than bao-base's."""
    return a_node(tmp_path / "another-node", "22.12.0", launcher)


def first_on_the_path(*folders: Path) -> dict[str, str]:
    """The variables to run install-node with: the bin of each of `folders`, in order, first on a PATH that holds no
    other node."""
    elsewhere = [entry for entry in os.environ["PATH"].split(os.pathsep) if shutil.which("node", path=entry) is None]
    return {**os.environ, "PATH": os.pathsep.join([*(str(folder / "bin") for folder in folders), *elsewhere])}


def nvm_in(tmp_path: Path, status: int = 0) -> Path:
    """An nvm folder whose nvm.sh is the stand-in, returning `status`. Returns the folder, for NVM_DIR."""
    folder = tmp_path / "nvm"
    folder.mkdir()
    node = tmp_path / BAO_BASES_NODE / "bin" / "node"
    (folder / "nvm.sh").write_text(_NVM.format(node=node, status=status))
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
    # Then `nvm which --silent`, there too, names the node it installed, and nothing more.
    bao_bases_node(tmp_path)
    on_the_path = [] if running is None else [another_node(tmp_path, launcher=True)]
    nvm = nvm_in(tmp_path)

    done = install_node({**first_on_the_path(*on_the_path), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert nvm_calls(nvm) == [("install --default", str(BAO_BASE)), ("which --silent", str(BAO_BASE))]


def test_install_node_says_the_node_it_installed_runs_in_a_new_terminal(tmp_path):
    # A program cannot change the Node of the terminal that started it. install-node says which Node this terminal
    # runs, and where bao-base's runs.
    bao_bases_node(tmp_path)
    nvm = nvm_in(tmp_path)

    done = install_node({**first_on_the_path(another_node(tmp_path, launcher=True)), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert (
        f"Node {PINNED} is installed, and is nvm's default. This terminal runs Node 22.12.0: Node {PINNED} runs in "
        "each terminal opened from now, and in this one after `nvm use`." in done.stderr
    ), done.stderr


def test_install_node_leaves_bao_bases_node_with_yarns_launcher_alone(tmp_path):
    # The Node on the PATH is bao-base's, and its global folder holds yarn's launcher: nothing is installed, and nvm is
    # not needed.
    node = bao_bases_node(tmp_path, launcher=True)
    nvm = nvm_in(tmp_path)

    done = install_node({**first_on_the_path(node), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert nvm_calls(nvm) == []
    assert [(command, arguments) for command, arguments, _ in called(node)] == [
        ("node", ["--version"]),
        ("npm", ["prefix", "--global"]),
    ]
    assert done.stderr == ""


@pytest.mark.parametrize("running", [PINNED, "22.12.0"], ids=["bao-base's node", "the node nvm installs"])
def test_install_node_installs_yarns_launcher_where_the_node_has_none(tmp_path, running):
    # nvm keeps each Node's global packages apart. Where the global folder of bao-base's Node holds no yarn, npm
    # installs yarn's launcher there: it starts the yarn release .yarnrc.yml names. Where the Node on the PATH is
    # another, the launcher goes in bao-base's, the one nvm installed, and the other is left as it is.
    node = bao_bases_node(tmp_path)
    on_the_path = node if running == PINNED else another_node(tmp_path, launcher=False)
    nvm = nvm_in(tmp_path)

    done = install_node({**first_on_the_path(on_the_path), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert [arguments for command, arguments, _ in called(node) if command == "npm"] == [
        ["prefix", "--global"],
        ["install", "--global", "yarn"],
    ]
    assert (node / "bin" / "yarn").exists()
    assert not (tmp_path / "another-node" / "bin" / "yarn").exists()


def test_install_node_installs_yarns_launcher_in_the_node_nvm_installed_where_yarns_node_comes_first(tmp_path):
    # yarn runs a script with a folder of its own first on the PATH, which holds a node that runs the Node yarn runs
    # under. nvm puts the Node it installs where the Node before it was on the PATH, behind that folder. npm runs under
    # the first node on its PATH, and takes its global folder from it. Here the folder stands for that other Node's,
    # and holds a yarn, as Node 22's holds Corepack's. yarn's launcher still goes in bao-base's Node.
    node = bao_bases_node(tmp_path)
    yarns = tmp_path / "yarns-folder"
    environment_command(yarns, "node", "print('v22.12.0')")
    (yarns / "bin" / "yarn").touch()
    nvm = nvm_in(tmp_path)

    done = install_node({**first_on_the_path(yarns, node), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 0, done.stdout + done.stderr
    assert [arguments for command, arguments, _ in called(node) if command == "npm"] == [
        ["prefix", "--global"],
        ["install", "--global", "yarn"],
    ]
    assert (node / "bin" / "yarn").exists()


@pytest.mark.parametrize("nvm_dir", ["unset", "without nvm.sh"])
def test_install_node_names_nvms_installer_where_there_is_no_nvm(tmp_path, nvm_dir):
    # The Node on the PATH is another, and there is no nvm to install bao-base's: NVM_DIR, which nvm's installer sets,
    # is unset, or names a folder without nvm.sh. install-node fails, and names nvm's installer. Nothing is installed.
    other = another_node(tmp_path, launcher=False)
    environment = first_on_the_path(other)
    environment.pop("NVM_DIR", None)
    if nvm_dir == "without nvm.sh":
        (tmp_path / "nvm").mkdir()
        environment["NVM_DIR"] = str(tmp_path / "nvm")

    done = install_node(environment, tmp_path)

    assert done.returncode == 1, done.stdout + done.stderr
    assert f"Node 22.12.0 runs here, and bao-base's .nvmrc pins {PINNED}" in done.stderr, done.stderr
    assert NVMS_INSTALLER in done.stderr, done.stderr
    assert [command for command, _, _ in called(other)] == ["node"]


def test_a_failing_nvm_ends_install_node_with_its_status(tmp_path):
    # nvm could not install the Node: its status is install-node's, and the launcher is not installed.
    node = bao_bases_node(tmp_path)
    other = another_node(tmp_path, launcher=False)
    nvm = nvm_in(tmp_path, status=3)

    done = install_node({**first_on_the_path(other), "NVM_DIR": str(nvm)}, tmp_path)

    assert done.returncode == 3, done.stdout + done.stderr
    assert [command for command, _, _ in called(other)] == ["node"]
    assert called(node) == []
