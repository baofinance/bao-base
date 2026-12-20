"""`git dep update`: every folder at the commit recorded for it, at every depth, top down.

It is the cookbook's procedure for after a pull, a merge or a branch switch. A folder on a branch moves forward with
its branch, and is left where the recorded commit is not ahead of it. A folder on no branch that follows a branch is
put on it. A move that would leave commits on no branch, no tag and no remote is refused, with the git command that
makes it anyway. It ends by writing the settings, because a folder it checked out for the first time holds none."""

from __future__ import annotations

import pytest
from environment_commands import called
from git_dep_world import (
    BY_PATH,
    FOLDERS,
    THE_THREE,
    a_commit_in,
    a_run_stood_in_for,
    at,
    branch,
    commit,
    git,
    head,
    left_on,
    made_elsewhere,
    own_setting,
    point,
    printed,
    refused,
    setting,
    subject,
    typed,
    went,
)


def a_teammate_moves_shared(world) -> str:
    """A teammate commits in shared, makes the project record it, and pushes. Returns shared's new commit."""
    newer = commit(world.seed("shared"), "shared s2")
    point(world.seed("proj"), "lib/shared", newer)
    commit(world.seed("proj"), "proj p2")
    return newer


def a_teammate_moves_dep(world) -> str:
    """A teammate commits in dep, makes the project record it, and pushes. Returns dep's new commit."""
    newer = commit(world.seed("dep"), "dep c2")
    point(world.seed("proj"), "lib/dep", newer)
    commit(world.seed("proj"), "proj p2")
    return newer


def test_update_checks_out_every_folder_that_is_missing(world):
    # A clone made without its dependencies, with only lib/bao-base checked out so that the script is there:
    # every other folder is checked out, at every depth, at the commit recorded for it. lib/dep, which follows
    # main, is on main.
    second = world.root / "second"
    git(world.root, "clone", "-q", str(world.remote("proj")), str(second))
    git(second, "submodule", "--quiet", "update", "--init", "lib/bao-base")

    done = typed(second, f"{BY_PATH} update")

    assert done.returncode == 0, done.stderr
    assert {folder: subject(second / folder) for folder in FOLDERS if (second / folder / ".git").exists()} == {
        folder: subject(world.project / folder) for folder in FOLDERS
    }
    assert branch(second / "lib" / "dep") == "main"
    # Each folder it checked out holds the settings: they are written last.
    assert {folder: {key: setting(second / folder, key) for key in THE_THREE} for folder in FOLDERS} == {
        folder: THE_THREE for folder in FOLDERS
    }


def test_update_in_a_repository_with_no_dependency_succeeds(world):
    # Nothing to move: git's update is not run, and the repository's own settings are written.
    alone = world.root / "base-alone"
    git(world.root, "clone", "-q", str(world.remote("base")), str(alone))

    done = typed(alone, "bin/git-dep update")

    assert done.returncode == 0, done.stderr
    assert not [line for line in printed(done) if "submodule update" in line]
    assert {key: own_setting(alone, key) for key in THE_THREE} == THE_THREE


def test_update_puts_a_followed_folder_on_its_branch_at_the_recorded_commit(ready):
    # A clone leaves lib/dep on no branch. It follows main, so it is put on main, at the recorded commit. The
    # folders that follow no branch stay on no branch.
    project = ready.project
    dep = project / "lib" / "dep"
    record = head(dep)

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep)) == ("main", record)
    assert f"$ git -C lib/dep switch -C main {record}" in printed(done)
    assert at("lib/dep", record, "main") in done.stdout.splitlines()
    assert branch(project / "lib" / "tool") is None


def test_update_puts_a_followed_folder_back_at_the_record_when_its_branch_is_ahead_and_pushed(ready):
    # The folder's main is ahead of the recorded commit, at a commit the remote has: as a clone made after the
    # remote moved on leaves it. main is put at the recorded commit: nothing is lost.
    project = ready.project
    dep = project / "lib" / "dep"
    record = head(dep)
    commit(ready.seed("dep"), "dep c2")
    git(dep, "fetch", "-q")
    git(dep, "branch", "-f", "main", "origin/main")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), git(dep, "rev-parse", "main")) == ("main", record, record)


def test_update_moves_a_folder_to_the_commit_its_parent_records_and_says_which_way(ready):
    # After a pull that moved a record at the top, and one beneath a dependency. Each folder that moves says which
    # way. lib/dep, which follows main, ends on main.
    project = ready.project
    dep, shared = project / "lib" / "dep", project / "lib" / "shared"
    nested = dep / "lib" / "shared"
    start_dep, start_shared = head(dep), head(shared)
    newer = commit(ready.seed("shared"), "shared s2")
    point(ready.seed("dep"), "lib/shared", newer)
    moved_dep = commit(ready.seed("dep"), "dep c2")
    point(ready.seed("proj"), "lib/dep", moved_dep)
    point(ready.seed("proj"), "lib/shared", newer)
    commit(ready.seed("proj"), "proj p2")
    git(project, "pull", "-q")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert [subject(folder) for folder in (dep, nested, shared)] == ["dep c2", "shared s2", "shared s2"]
    assert branch(dep) == "main"
    lines = done.stdout.splitlines()
    assert went("lib/dep", start_dep, moved_dep, "main", forward=1) in lines
    assert went("lib/dep/lib/shared", start_shared, newer, None, forward=1) in lines
    assert went("lib/shared", start_shared, newer, None, forward=1) in lines


def test_update_moves_a_followed_folder_forward_on_its_branch(ready):
    # lib/dep is on main. The project now records a newer commit of it: main moves forward with git's fast-forward.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    moved = a_teammate_moves_dep(ready)
    git(project, "pull", "-q")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep)) == ("main", moved)
    assert f"$ git -C lib/dep merge --ff-only {moved}" in printed(done)
    assert went("lib/dep", start, moved, "main", forward=1) in done.stdout.splitlines()


def test_update_leaves_a_folder_on_a_branch_whose_record_is_not_ahead_and_names_it(ready):
    # At the top, and beneath a dependency: each folder is on a branch with a commit of its own, which the recorded
    # commit is not ahead of. Each is left on its branch, at its commit, and named. The other folders still move.
    project = ready.project
    tool, nested = project / "lib" / "tool", project / "lib" / "dep" / "lib" / "shared"
    tool_record, nested_record = head(tool), head(nested)
    git(tool, "switch", "-q", "-c", "work")
    git(nested, "switch", "-q", "-c", "side")
    work, side = a_commit_in(tool, "tool work"), a_commit_in(nested, "shared side")
    a_teammate_moves_shared(ready)
    git(project, "pull", "-q")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert (branch(tool), head(tool)) == ("work", work)
    assert (branch(nested), head(nested)) == ("side", side)
    assert subject(project / "lib" / "shared") == "shared s2"
    lines = done.stdout.splitlines()
    assert left_on("lib/tool", "work", work, tool_record) in lines
    assert left_on("lib/dep/lib/shared", "side", side, nested_record) in lines


def test_update_leaves_a_followed_folder_on_its_branch_when_the_parent_goes_back(ready):
    # lib/dep is on main at the commit the project records. The project is then put at its commit before, which
    # records an older commit of lib/dep. main is not moved back: the folder is left, and named.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    older = head(dep)
    moved = a_teammate_moves_dep(ready)
    git(project, "pull", "-q")
    assert typed(project, "git dep update").returncode == 0
    git(project, "checkout", "-q", "HEAD~1")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep)) == ("main", moved)
    assert left_on("lib/dep", "main", moved, older) in done.stdout.splitlines()


def test_update_moves_the_folders_beneath_a_folder_that_is_on_a_branch(ready):
    # lib/tool stays on its branch. The folder beneath it is put at the commit that branch records.
    project = ready.project
    tool, deep = project / "lib" / "tool", project / "lib" / "tool" / "lib" / "deep"
    older = head(deep)
    git(tool, "switch", "-q", "-c", "work")
    git(deep, "checkout", "-q", "origin/main")
    git(tool, "add", "lib/deep")
    git(tool, "commit", "-qm", "tool: deep moved on")
    git(deep, "checkout", "-q", older)

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert branch(tool) == "work"
    assert subject(deep) == "deep d2"


@pytest.mark.parametrize("where", ["lib/shared", "lib/dep/lib/shared"])
def test_update_refuses_to_lose_a_commit_made_on_no_branch(ready, where):
    # At the top, and beneath a dependency. The folder is on no branch, at a commit made there that no branch, tag
    # or remote has. Moving it to the recorded commit would leave that commit for the reflog alone: the run refuses,
    # and the folder keeps it. Typed as given, the command makes the move, and the next run goes through.
    project = ready.project
    folder = project / where
    record = head(folder)
    made = a_commit_in(folder, "made on no branch")

    stopped = typed(project, "git dep update")

    forced = f"git -C {where} checkout --detach {record}"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused(where, made, record, [made], forced).splitlines()
    assert head(folder) == made
    assert typed(project, forced).returncode == 0
    again = typed(project, "git dep update")
    assert again.returncode == 0, again.stderr
    assert head(folder) == record


def test_update_refuses_to_lose_a_commit_taken_from_another_clone(ready):
    # The folder is at a commit fetched from a clone outside the tree, which no remote has. git dep does not tell a
    # commit made in the folder from one fetched there: this one is protected like any other.
    project = ready.project
    shared = project / "lib" / "shared"
    record = head(shared)
    arrived = made_elsewhere(ready, "shared", shared, "made elsewhere")

    stopped = typed(project, "git dep update")

    forced = f"git -C lib/shared checkout --detach {record}"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/shared", arrived, record, [arrived], forced).splitlines()
    assert head(shared) == arrived


def test_update_leaves_a_folder_at_the_recorded_commit_that_no_remote_has(ready):
    # The repository records a commit that was made in the folder and that no remote has. The folder is at it, so
    # it does not move, and nothing is said of it.
    project = ready.project
    made = a_commit_in(project / "lib" / "shared", "made on no branch")
    git(project, "add", "lib/shared")
    git(project, "commit", "-qm", "records the work")

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == made
    assert not [line for line in done.stdout.splitlines() if line.startswith("lib/shared:")]


def test_update_stops_with_gits_error_when_a_move_would_overwrite_an_edit(ready):
    # git refuses the move, and its own message and status are what the run ends with. The edit is intact.
    project = ready.project
    edited = project / "lib" / "shared" / "shared.txt"
    with edited.open("a") as file:
        file.write("an edit\n")
    a_teammate_moves_shared(ready)
    git(project, "pull", "-q")

    stopped = typed(project, "git dep update")

    assert stopped.returncode == 1
    assert "would be overwritten by checkout" in stopped.stderr, stopped.stderr
    assert edited.read_text().endswith("an edit\n")
    assert subject(project / "lib" / "shared") == "shared s1"


def test_update_stops_with_gits_error_when_a_move_would_overwrite_an_untracked_file(ready):
    # lib/dep is on main. The newer commit the project records adds a file that is in the folder already,
    # untracked. git's fast-forward refuses, and the file is intact.
    project = ready.project
    dep, seed = project / "lib" / "dep", ready.seed("dep")
    git(dep, "switch", "-q", "main")
    start = head(dep)
    (seed / "new.txt").write_text("from the remote\n")
    a_teammate_moves_dep(ready)
    git(project, "pull", "-q")
    (dep / "new.txt").write_text("not tracked here\n")

    stopped = typed(project, "git dep update")

    assert stopped.returncode == 1
    assert "untracked working tree files would be overwritten by merge" in stopped.stderr, stopped.stderr
    assert (dep / "new.txt").read_text() == "not tracked here\n"
    assert head(dep) == start


def test_update_fetches_a_recorded_commit_the_folder_lacks(ready):
    # A pull that fetched nothing into the folders leaves lib/shared without the commit the project now records. The
    # run fetches that commit from the folder's remote, then moves the folder to it.
    project = ready.project
    shared = project / "lib" / "shared"
    newer = a_teammate_moves_shared(ready)
    git(project, "pull", "-q", "--no-recurse-submodules")
    assert typed(shared, f"git cat-file -e {newer}^{{commit}}").returncode != 0

    done = typed(project, "git dep update")

    assert done.returncode == 0, done.stderr
    assert f"$ git -C lib/shared fetch origin {newer}" in printed(done)
    assert subject(shared) == "shared s2"


def test_update_stops_at_a_folder_that_gits_update_leaves_not_checked_out(ready):
    # git's update skips a folder whose update setting is none, and leaves it empty. A git command typed for an empty
    # folder acts on the repository around it, so the run stops at that folder, and names it.
    project = ready.project
    git(project, "submodule", "deinit", "-q", "--", "lib/shared")
    git(project, "config", "submodule.lib/shared.update", "none")
    before = (head(project), branch(project))

    stopped = typed(project, "git dep update")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-1] == "lib/shared: not checked out, after git's update of it."
    assert (head(project), branch(project)) == before
    assert not (project / "lib" / "shared" / ".git").exists()


@pytest.mark.parametrize(
    ("typed_in", "shown"), [(".", "lib/bao-base/run setup"), ("src", "(cd .. && lib/bao-base/run setup)")]
)
def test_update_ends_with_bao_bases_run_setup_where_the_repository_has_a_package_json(ready, typed_in, shown):
    # The folders update moves can hold other locks than before, bao-base's among them. Where the top folder has a
    # package.json, update ends with setup, which writes the settings and installs what the locks name, in place of
    # writing the settings itself. setup is started by the path of the repository's lib/bao-base/run, as yarn runs no
    # script in a clone it has not installed. It runs in the top folder: typed in a folder below it, the line printed
    # goes there first.
    project = ready.project
    (project / "package.json").write_text("{}\n")
    stand_ins = ready.root / "stand-ins"
    a_run_stood_in_for(project / "lib" / "bao-base", stand_ins)

    done = typed(project / typed_in, "git dep update")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [("run", ["setup"], str(project))]
    assert printed(done)[-1] == f"$ {shown}"
    assert not [line for line in printed(done) if line.startswith("$ git config")]


def test_update_in_bao_base_ends_with_its_own_run_setup(world):
    # bao-base holds no lib/bao-base: its package.json scripts name its own `run`, which update starts by its path.
    alone = world.root / "base-alone"
    git(world.root, "clone", "-q", str(world.remote("base")), str(alone))
    (alone / "package.json").write_text("{}\n")
    stand_ins = world.root / "stand-ins"
    a_run_stood_in_for(alone, stand_ins)

    done = typed(alone, "bin/git-dep update")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [("run", ["setup"], str(alone))]
    assert printed(done)[-1] == "$ ./run setup"


def test_update_ends_with_setups_status(ready):
    # A setup that fails ends update with its status: the folders are moved, and what they need is not installed.
    project = ready.project
    (project / "package.json").write_text("{}\n")
    stand_ins = ready.root / "stand-ins"
    a_run_stood_in_for(project / "lib" / "bao-base", stand_ins, "sys.exit(3)")

    done = typed(project, "git dep update")

    assert done.returncode == 3, done.stdout + done.stderr
    assert called(stand_ins) == [("run", ["setup"], str(project))]
