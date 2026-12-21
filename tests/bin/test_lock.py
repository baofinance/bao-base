"""`yarn lock`: bao-base's bin/install-node, then each lock written to match its version file, then `yarn setup`. `yarn
lock --upgrade` also moves every package to the newest version its range allows.

`yarn lock` goes through `run`, which starts lock's module, `bao_base.lock`, under its own python3. yarn, uv, node and
npm are stood in for: the real ones would download, write the locks, and change the computer's global packages."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from environment_commands import NOTHING_TO_INSTALL, called, environment_calls, environment_command, yarn_at_the_pin

from bao_base import BAO_BASE

# lock's module, which `run` starts: here under the Python the tests run in, whose site-packages hold bao_base
LOCK = [sys.executable, "-m", "bao_base.lock"]
PINNED = json.loads((BAO_BASE / "package.json").read_text())["packageManager"].removeprefix("yarn@")
PYPROJECT = '[project]\nname = "scratch"\nversion = "0"\n'


@pytest.fixture
def repository(tmp_path) -> Path:
    """A repository that uses bao-base, with node packages, and a folder src below its top folder. Returns its top
    folder."""
    top = tmp_path / "repository"
    (top / "src").mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    (top / "package.json").write_text("{}\n")
    return top


def lock(typed_in: Path, *arguments: str) -> subprocess.CompletedProcess:
    return subprocess.run([*LOCK, *arguments], cwd=typed_in, capture_output=True, text=True)


def install_node_logged(typed_in: Path) -> str:
    """The line lock logs as it runs bao-base's bin/install-node, typed in `typed_in`: the script's path from there."""
    return f"INFO  $ {os.path.relpath(BAO_BASE / 'bin' / 'install-node', typed_in)}"


def a_yarn_that_runs(stand_ins: Path, version: str) -> None:
    """Makes the yarn stand-in answer `--version` with `version`, as a release other than packageManager's does."""
    environment_command(stand_ins, "yarn", f"if sys.argv[1:] == ['--version']:\n    print({version!r})")


def test_lock_writes_each_lock_for_its_version_file_then_runs_yarn_setup(repository, stand_ins):
    # After an edit of a version file: `yarn install --no-immutable` writes yarn.lock for package.json, and `uv lock`
    # writes uv.lock for pyproject.toml, each changing only what the edit needs; then `yarn setup` installs what the
    # locks name. Before them, bao-base's bin/install-node, and yarn is asked its version. Each runs in the top folder,
    # wherever lock is typed, and uv is given no `VIRTUAL_ENV`: the one `run` started lock in is another project's.
    (repository / "pyproject.toml").write_text(PYPROJECT)

    done = lock(repository / "src")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(repository)),
        ("yarn", ["install", "--no-immutable"], str(repository)),
        ("uv", ["lock"], str(repository)),
        ("yarn", ["setup"], str(repository)),
    ]
    assert environment_calls(stand_ins)[4]["environment"]["VIRTUAL_ENV"] is None
    assert done.stderr.splitlines() == [
        install_node_logged(repository / "src"),
        "INFO  $ yarn install --no-immutable",
        "INFO  $ uv lock",
        "INFO  $ yarn setup",
    ]


def test_lock_upgrade_moves_every_package_within_its_range_then_runs_yarn_setup(repository, stand_ins):
    # With --upgrade, uv's flag: every node package, direct or not, to the newest version its range in package.json
    # allows (`yarn up -R`), and every Python package to the newest its range in pyproject.toml allows
    # (`uv lock --upgrade`). Then `yarn setup`.
    (repository / "pyproject.toml").write_text(PYPROJECT)

    done = lock(repository, "--upgrade")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(repository)),
        ("yarn", ["up", "-R", "*"], str(repository)),
        ("uv", ["lock", "--upgrade"], str(repository)),
        ("yarn", ["setup"], str(repository)),
    ]
    assert done.stderr.splitlines() == [
        install_node_logged(repository),
        "INFO  $ yarn up -R '*'",
        "INFO  $ uv lock --upgrade",
        "INFO  $ yarn setup",
    ]


def test_lock_locks_no_python_package_where_the_repository_has_no_pyproject(repository, stand_ins):
    # No pyproject.toml in the top folder: the repository has no Python packages of its own.
    done = lock(repository)

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(repository)),
        ("yarn", ["install", "--no-immutable"], str(repository)),
        ("yarn", ["setup"], str(repository)),
    ]


def test_lock_runs_install_node_before_its_first_yarn_command(repository, stand_ins):
    # lock's first step needs yarn, and yarn's launcher is in the Node bin/install-node brings to bao-base's pin. So
    # lock runs bao-base's bin/install-node first, as setup does, logged as typed: a Node at the pin with no launcher,
    # as a hand-typed `nvm install` leaves one, has one before yarn is asked its version.
    done = lock(repository / "src")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins)[:3] == [*NOTHING_TO_INSTALL, ("yarn", ["--version"], str(repository))]
    assert done.stderr.splitlines()[0] == install_node_logged(repository / "src")


def test_lock_names_install_node_where_there_is_no_yarn(repository, stand_ins, tmp_path, monkeypatch):
    # Where there is no yarn on the PATH once install-node has run, as in a terminal whose Node is not bao-base's and
    # has none, lock stops at its first yarn step: it says so, and names what installs yarn's launcher. It writes no
    # lock, and prints no traceback.
    without_yarn = tmp_path / "without-yarn"
    without_yarn.mkdir()
    for name in ("node", "npm"):
        (without_yarn / name).symlink_to(stand_ins / "bin" / name)
    elsewhere = [entry for entry in os.environ["PATH"].split(os.pathsep) if shutil.which("yarn", path=entry) is None]
    monkeypatch.setenv("PATH", os.pathsep.join([str(without_yarn), *elsewhere]))

    done = lock(repository)

    assert done.returncode == 1, done.stdout + done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    assert done.stderr.splitlines()[-1] == (
        "      There is no yarn on the PATH. bao-base's bin/install-node installs yarn's launcher in the Node "
        "bao-base's .nvmrc pins, so yarn is on the PATH wherever that Node is."
    )
    assert called(stand_ins) == NOTHING_TO_INSTALL


def test_lock_moves_yarn_to_the_version_package_json_names(stand_ins):
    # In bao-base, where the yarn that runs is not the version packageManager names: `yarn set version` installs that
    # release in .yarn/releases and names it in .yarnrc.yml, before yarn.lock is written. `--yarn-path` keeps the
    # release in bao-base, where git tracks it, and where a repository that uses bao-base finds it through links.
    a_yarn_that_runs(stand_ins, "4.0.0")

    done = lock(BAO_BASE)

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(BAO_BASE)),
        ("yarn", ["set", "version", PINNED, "--yarn-path"], str(BAO_BASE)),
        ("yarn", ["install", "--no-immutable"], str(BAO_BASE)),
        ("uv", ["lock"], str(BAO_BASE)),
        ("yarn", ["setup"], str(BAO_BASE)),
    ]
    assert done.stderr.splitlines()[:2] == [
        install_node_logged(BAO_BASE),
        f"INFO  $ yarn set version {PINNED} --yarn-path",
    ]


def test_lock_leaves_the_yarn_package_json_names_alone(stand_ins):
    # In bao-base, where the yarn that runs is the version packageManager names, the release stays as it is.
    done = lock(BAO_BASE)

    assert done.returncode == 0, done.stdout + done.stderr
    assert ("yarn", ["set", "version", PINNED, "--yarn-path"], str(BAO_BASE)) not in called(stand_ins)
    assert called(stand_ins)[:4] == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(BAO_BASE)),
        ("yarn", ["install", "--no-immutable"], str(BAO_BASE)),
    ]


def test_lock_refuses_a_yarn_other_than_package_json_names_outside_bao_base(repository, stand_ins):
    # A repository that uses bao-base runs bao-base's release, through links: a yarn other than packageManager names is
    # bao-base's to move. lock stops before a lock is written with that yarn, naming both versions.
    a_yarn_that_runs(stand_ins, "4.0.0")

    done = lock(repository)

    assert done.returncode == 1, done.stdout + done.stderr
    assert called(stand_ins) == [*NOTHING_TO_INSTALL, ("yarn", ["--version"], str(repository))]
    assert done.stderr.splitlines()[-1] == (
        f"      yarn 4.0.0 runs in {repository}, and packageManager in {BAO_BASE / 'package.json'} names "
        f"yarn@{PINNED}. yarn lock, typed in bao-base, installs that release."
    )


@pytest.mark.parametrize(
    ("command", "failing", "status", "steps_run"),
    [("npm", "prefix", 6, 2), ("yarn", "install", 3, 4), ("uv", "lock", 4, 5), ("yarn", "setup", 5, 6)],
)
def test_lock_ends_with_the_status_of_the_step_that_failed(repository, stand_ins, command, failing, status, steps_run):
    # Each step waits for the one before: a step that fails ends the run with its status, and nothing after it runs.
    # install-node, the first, fails where npm cannot name its global folder.
    (repository / "pyproject.toml").write_text(PYPROJECT)
    if command == "yarn":
        yarn_at_the_pin(stand_ins, f"sys.exit({status} if sys.argv[1] == {failing!r} else 0)")
    else:
        environment_command(stand_ins, command, f"sys.exit({status} if sys.argv[1] == {failing!r} else 0)")

    done = lock(repository)

    assert done.returncode == status, done.stdout + done.stderr
    assert len(called(stand_ins)) == steps_run


def test_lock_says_so_where_no_uv_was_handed_to_it(repository, stand_ins, monkeypatch):
    # `run` hands lock the path of the uv it ran, in `UV`. Started by its path, lock has none: where the repository has
    # Python packages, it says so, after the node packages' step, and names the command that goes through `run`.
    (repository / "pyproject.toml").write_text(PYPROJECT)
    monkeypatch.delenv("UV")

    done = lock(repository)

    assert done.returncode == 1, done.stdout + done.stderr
    assert done.stderr.splitlines()[-1] == (
        "      UV is not set, so there is no uv to run `uv lock` with. `run` sets it for the tool it starts."
    )
    assert called(stand_ins)[-1] == ("yarn", ["install", "--no-immutable"], str(repository))


@pytest.mark.parametrize(("typed", "status"), [("--help", 0), ("is-number", 2)])
def test_lock_writes_nothing_where_an_argument_it_does_not_take_is_typed(repository, stand_ins, typed, status):
    # lock takes --upgrade alone. `--help` is answered with what lock does, and any other argument is refused, each
    # before install-node runs or yarn is asked anything.
    done = lock(repository, typed)

    assert done.returncode == status, done.stdout + done.stderr
    assert called(stand_ins) == []


def test_yarn_lock_goes_through_run_and_no_other_script_moves_a_version():
    # bao-base's package.json gives `yarn lock` the line `./run lock`: every yarn script goes through `run`. No other
    # script moves a package or yarn: `yarn lock` is typed after each edit of a version file.
    scripts = json.loads((BAO_BASE / "package.json").read_text())["scripts"]

    assert scripts.get("lock") == "./run lock"
    assert [name for name in ("update", "upgrade", "upgrade:yarn") if name in scripts] == []
