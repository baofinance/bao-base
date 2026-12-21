"""`yarn setup`: the one command that installs what a repository's locks name, and writes the settings `git dep` needs.

`yarn setup` goes through `run`, which starts setup's module, `bao_base.setup`, under its own python3. It runs `git dep
setup` by the script's path, then bin/install-node, which brings Node and yarn's launcher to bao-base's pin. Then, where
the repository has a package.json, it compares the yarn that runs with the version packageManager names, and runs `yarn
install --immutable`. Then `uv sync --locked` for bao-base's environment and, where the repository has a Python
environment of its own, for that one too. It writes no lock.

yarn, uv, node and npm are stood in for, but uv where a test goes through `run`: a real one would download what each
environment needs. There a copy of bao-base's starters is given a uv that hands each call to bao-base's real uv, but the
copy's own sync: the copy is no project uv could build."""

from __future__ import annotations

import json
import os
import shlex
import sys
from pathlib import Path

import pytest
from environment_commands import called, environment_calls, environment_command, node_stand_ins, yarn_at_the_pin
from run_copies import copy_of_run
from git_dep_world import (
    BAO_BASE,
    THE_THREE,
    WRITING_THE_SETTINGS,
    git,
    own_setting,
    printed,
    settings_written_from,
    typed,
)

# setup's module, which `run` starts, as a line typed in a shell: here under the Python the tests run in, whose
# site-packages hold bao_base
SETUP = shlex.join([sys.executable, "-m", "bao_base.setup"])
# A repository's own Python environment, as uv reads it: the smallest one, which needs nothing downloaded.
PYPROJECT = (
    '[project]\nname = "scratch"\nversion = "0.1.0"\nrequires-python = ">=3.12"\ndependencies = []\n\n'
    "[tool.uv]\npackage = false\n"
)


# The commands bin/install-node runs where Node and yarn's launcher are bao-base's: it asks node its version, and npm
# its global folder. Each runs in bao-base's folder.
NOTHING_TO_INSTALL = [("node", ["--version"], str(BAO_BASE)), ("npm", ["prefix", "--global"], str(BAO_BASE))]
PINNED = json.loads((BAO_BASE / "package.json").read_text())["packageManager"].removeprefix("yarn@")


@pytest.fixture
def sparing_bao_base(tmp_path, monkeypatch) -> tuple[Path, Path, list[str]]:
    """A copy of bao-base's starters, whose `run` starts setup from the copy's package, with a uv of the test's own as
    bao-base's uv: it records each call (`environment_calls`), and hands each to bao-base's real uv but the copy's own
    sync, which ends there with 0. It is also first on the PATH, with the stand-ins for node and npm
    (`node_stand_ins`). Returns the copy's `run`, the folder whose record holds the calls, and the arguments of the
    copy's own sync."""
    real_uv = os.environ["UV"]
    copy = (tmp_path / "copy-of-bao-base").resolve()
    own_sync = ["sync", "--locked", "--project", str(copy)]
    forwarding = tmp_path / "forwarding"
    environment_command(
        forwarding,
        "uv",
        f"if sys.argv[1:] != {own_sync!r}:\n    os.execv({real_uv!r}, [{real_uv!r}, *sys.argv[1:]])",
    )
    node_stand_ins(forwarding)
    monkeypatch.setenv("PATH", f"{forwarding / 'bin'}{os.pathsep}{os.environ['PATH']}")
    copy_of_run(copy, forwarding / "bin" / "uv")
    return copy / "run", forwarding, own_sync


def a_repository_with_packages(project: Path) -> None:
    """Gives the repository node packages and a Python environment of its own."""
    (project / "package.json").write_text("{}\n")
    (project / "pyproject.toml").write_text(PYPROJECT)


def test_the_setup_script_runs_git_dep_setup_in_the_clone_it_is_typed_in(world, stand_ins):
    # setup's module is what `yarn setup` runs. It runs `git dep setup` by the script's path, for the repository it is
    # typed in: a repository that uses bao-base, and bao-base itself. Each gets the alias for the copy of the script it
    # holds.
    project = world.project
    alone = world.root / "base-alone"
    git(world.root, "clone", "-q", str(world.remote("base")), str(alone))

    in_the_project = typed(project, SETUP)
    in_bao_base = typed(alone, SETUP)

    assert in_the_project.returncode == 0, in_the_project.stderr
    assert printed(in_the_project) == WRITING_THE_SETTINGS
    assert own_setting(project, "alias.dep") == "!lib/bao-base/bin/git-dep"
    assert typed(project, "git dep help").returncode == 0
    assert in_bao_base.returncode == 0, in_bao_base.stderr
    assert own_setting(alone, "alias.dep") == "!bin/git-dep"


def test_yarn_setup_reaches_the_setup_script_through_run(world, sparing_bao_base):
    # bao-base's package.json gives `yarn setup` the line `./run setup`: every yarn script goes through `run`.
    # Typed in a clone, `run setup` writes the settings and the alias there, and brings bao-base's environment to its
    # lock with the uv `run` hands on, bao-base's.
    project = world.project
    run, calls, own_sync = sparing_bao_base
    scripts = json.loads((BAO_BASE / "package.json").read_text())["scripts"]

    done = typed(project, f"{run} setup")

    assert scripts.get("setup") == "./run setup"
    assert done.returncode == 0, done.stdout + done.stderr
    assert own_setting(project, "alias.dep") == "!lib/bao-base/bin/git-dep"
    assert {key: own_setting(project, key) for key in THE_THREE} == THE_THREE
    assert own_sync in [call["arguments"] for call in environment_calls(calls)]


def test_setup_installs_node_then_the_node_packages_then_both_environments_from_their_locks(world, stand_ins):
    # After the `git dep` step: bin/install-node, which here finds Node and yarn's launcher at bao-base's pin; then, in
    # the top folder, which has a package.json, yarn is asked its version, and `yarn install --immutable` installs
    # what yarn.lock names; then `uv sync --locked`, exact, for bao-base's environment, whose tools run the rest, and
    # for the repository's own, whose top folder has a pyproject.toml. Each install writes no lock, and fails where the
    # lock is out of step with its version file. Each runs in the top folder, wherever setup is typed, and uv is given
    # no `VIRTUAL_ENV`: the one `run` started the script in is another project's, and uv would warn of it. The
    # `git dep` step prints its commands for typing in src, and each step after it is logged as it would be typed there.
    project = world.project
    a_repository_with_packages(project)

    done = typed(project / "src", SETUP)

    assert done.returncode == 0, done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("yarn", ["--version"], str(project)),
        ("yarn", ["install", "--immutable"], str(project)),
        ("uv", ["sync", "--locked", "--project", str(BAO_BASE)], str(project)),
        ("uv", ["sync", "--locked", "--project", str(project)], str(project)),
    ]
    assert [call["environment"]["VIRTUAL_ENV"] for call in environment_calls(stand_ins)[4:]] == [None, None]
    assert printed(done) == settings_written_from("..")
    assert done.stderr.splitlines() == [
        f"INFO  $ {os.path.relpath(BAO_BASE / 'bin' / 'install-node', project / 'src')}",
        "INFO  $ yarn install --immutable",
        f"INFO  $ uv sync --locked --project {os.path.relpath(BAO_BASE, project / 'src')}",
        "INFO  $ uv sync --locked --project ..",
    ]


def test_setup_brings_bao_bases_environment_alone_where_the_repository_has_none(world, stand_ins):
    # No package.json and no pyproject.toml in the top folder: after Node, bao-base's environment is all there is to
    # install.
    done = typed(world.project, SETUP)

    assert done.returncode == 0, done.stderr
    assert called(stand_ins) == [
        *NOTHING_TO_INSTALL,
        ("uv", ["sync", "--locked", "--project", str(BAO_BASE)], str(world.project)),
    ]
    assert printed(done) == WRITING_THE_SETTINGS


@pytest.mark.parametrize(
    ("failing", "status", "steps_run"),
    [("install-node", 6, 2), ("yarn", 3, 4), ("bao-base", 4, 5), ("repository", 5, 6)],
)
def test_setup_ends_with_the_status_of_the_step_that_failed(world, stand_ins, failing, status, steps_run):
    # Each step waits for the one before: a step that fails ends the run with its status, and nothing after it runs.
    # The `git dep` step is done by then: it does not wait for a download.
    project = world.project
    a_repository_with_packages(project)
    failing_sync = {"bao-base": str(BAO_BASE), "repository": str(project)}
    if failing == "install-node":
        environment_command(stand_ins, "npm", f"sys.exit({status})")
    elif failing == "yarn":
        yarn_at_the_pin(stand_ins, f"sys.exit({status})")
    else:
        environment_command(stand_ins, "uv", f"sys.exit({status} if {failing_sync[failing]!r} in sys.argv else 0)")

    done = typed(project, SETUP)

    assert done.returncode == status, done.stdout + done.stderr
    assert len(called(stand_ins)) == steps_run
    assert own_setting(project, "alias.dep") == "!lib/bao-base/bin/git-dep"


def test_setup_refuses_a_yarn_other_than_package_json_names(world, stand_ins):
    # yarn runs the release the yarnPath of .yarnrc.yml names, whatever packageManager in bao-base's package.json says.
    # Where the two differ, as after an edit of packageManager, setup stops before installing a node package, naming
    # both versions and `yarn lock`, which installs the release packageManager names.
    project = world.project
    a_repository_with_packages(project)
    environment_command(stand_ins, "yarn", "print('4.0.0')")

    stopped = typed(project, SETUP)

    assert stopped.returncode == 1, stopped.stdout + stopped.stderr
    assert called(stand_ins) == [*NOTHING_TO_INSTALL, ("yarn", ["--version"], str(project))]
    assert stopped.stderr.splitlines()[-1] == (
        f"      yarn 4.0.0 runs in {project}, and packageManager in {BAO_BASE / 'package.json'} names yarn@{PINNED}. "
        "yarn lock, typed in bao-base, installs that release."
    )


def test_setup_runs_nothing_more_when_the_git_dep_step_stops(world, stand_ins):
    # `git dep setup` stops where `submodule.recurse` is set. Its status is the run's, and nothing more is done in a
    # clone whose set-up did not go through.
    project = world.project
    a_repository_with_packages(project)
    git(project, "config", "submodule.recurse", "true")

    stopped = typed(project, SETUP)

    assert stopped.returncode == 1
    assert f"submodule.recurse is set to true in {world.git_folder}/config" in stopped.stderr, stopped.stderr
    assert called(stand_ins) == []


def test_setup_says_so_where_no_uv_was_handed_to_it(world, stand_ins, monkeypatch):
    # `run` hands the script the path of the uv it ran, in `UV`. Typed by its path, the script has none. It says so,
    # after the `git dep` step, and names the command that goes through `run`.
    project = world.project
    monkeypatch.delenv("UV")

    stopped = typed(project, SETUP)

    assert stopped.returncode == 1
    error = stopped.stderr.splitlines()
    assert error[0].startswith("ERROR "), stopped.stderr
    assert error[1:] == [
        "      UV is not set, so there is no uv to run `uv sync --locked` with. `run` sets it for the tool it starts."
    ]
    assert own_setting(project, "alias.dep") == "!lib/bao-base/bin/git-dep"


def test_run_setup_builds_the_environment_from_the_lock_with_the_real_uv(world, sparing_bao_base):
    # The whole chain: `run setup`, typed in a repository that has a pyproject.toml and the lock that matches it, builds
    # the environment in the top folder with bao-base's real uv. The lock is as it was, and uv has no warning about the
    # environment `VIRTUAL_ENV` names, another project's.
    project = world.project
    run, calls, own_sync = sparing_bao_base
    (project / "pyproject.toml").write_text(PYPROJECT)
    locked = typed(project, "uv lock --quiet")
    assert locked.returncode == 0, locked.stderr
    lock = (project / "uv.lock").read_text()

    done = typed(project, f"{run} setup")

    assert done.returncode == 0, done.stdout + done.stderr
    assert (project / ".venv" / "pyvenv.cfg").exists()
    assert (project / "uv.lock").read_text() == lock
    assert "does not match the project environment" not in done.stdout + done.stderr
    syncs = [call["arguments"] for call in environment_calls(calls) if call["arguments"][:1] == ["sync"]]
    assert syncs == [own_sync, ["sync", "--locked", "--project", str(project)]]
