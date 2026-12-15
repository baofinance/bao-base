"""`git dep status`: each thing it names about a dependency folder, and that it changes nothing.

Each test starts where the cookbook has a new clone after `git dep update`: every folder at the commit recorded for
it, a folder whose dependency follows a branch on that branch, and every other folder on no branch."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from git_dep_world import (
    BY_PATH,
    World,
    a_commit_in,
    branch,
    commit,
    commits,
    git,
    head,
    made_elsewhere,
    point,
    typed,
)


@pytest.fixture
def updated(ready) -> World:
    """The clone after `git dep update`, as the cookbook has a new clone."""
    done = typed(ready.project, "git dep update")
    assert done.returncode == 0, done.stdout + done.stderr
    return ready


def report(where: Path, command: str = "git dep status") -> list[str]:
    """The lines `status` prints, which must end with status 0: it is a report, not a check."""
    done = typed(where, command)
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


def every_file(top: Path) -> dict[str, tuple[int, int]]:
    """Each file under `top`, git's own included, with its size and the time it was last written."""
    found = {}
    for folder, _, names in os.walk(top):
        for name in names:
            path = Path(folder) / name
            stat = path.lstat()
            found[str(path)] = (stat.st_size, stat.st_mtime_ns)
    return found


def on_no_branch(where: str, lost: list[str]) -> str:
    """The line `status` prints for the commits in `where` on no branch, no tag and no remote, newest first, with the
    command that keeps them."""
    them = "it" if len(lost) == 1 else "them"
    return (
        f"{where}: {commits(len(lost))} on no branch, no tag and no remote: "
        f"{', '.join(commit_id[:10] for commit_id in lost)}. "
        f"To keep {them}, put {them} on a branch: git -C {where} switch -c <branch>"
    )


def test_status_counts_the_folders_and_names_none_when_all_is_as_recorded(updated):
    # A repository with no dependency, with one, and with several at two depths: each folder at the commit recorded
    # for it, holding nothing of this computer's alone. lib/dep follows main and is on it; every other folder follows
    # no branch and is on none. tool has one dependency at v1.
    project = updated.project
    with_none, with_one = updated.root / "base-alone", updated.root / "tool-alone"
    git(updated.root, "clone", "-q", str(updated.remote("base")), str(with_none))
    git(
        updated.root,
        "clone",
        "-q",
        "--recurse-submodules",
        "--branch",
        "v1",
        str(updated.remote("tool")),
        str(with_one),
    )

    assert branch(project / "lib" / "dep") == "main"
    assert report(with_none, "bin/git-dep status") == ["no dependency folders"]
    assert report(with_one, f"{project / BY_PATH} status") == ["1 dependency folder: nothing to report"]
    assert report(project) == ["7 dependency folders: nothing to report"]


def test_status_names_a_folder_that_is_not_checked_out(updated):
    project = updated.project
    git(project, "submodule", "deinit", "-q", "--force", "--", "lib/shared")

    assert report(project) == ["lib/shared: not checked out", "7 dependency folders: 1 named above"]


def test_status_names_a_folder_off_its_recorded_commit_and_which_way(updated):
    # Each line gives both commits, the repository that records one, and how far apart they are: the folder ahead of
    # the recorded commit, behind it, or both, at the top and beneath a dependency.
    project = updated.project
    shared, copy = project / "lib" / "shared", project / "lib" / "dep" / "lib" / "shared"
    seed = updated.seed("shared")
    first = head(shared)
    second = commit(seed, "shared s2")
    git(seed, "switch", "-q", "-c", "side", first)
    aside = commit(seed, "shared aside")
    for folder in (shared, copy):
        git(folder, "fetch", "-q", "origin")
        git(folder, "checkout", "-q", second)

    ahead = report(project)
    git(project, "add", "lib/shared")
    git(shared, "checkout", "-q", first)
    behind = report(project)
    git(shared, "checkout", "-q", aside)
    both = report(project)

    beneath = f"lib/dep/lib/shared: at {second[:10]}, 1 commit ahead of the commit lib/dep records, {first[:10]}"
    assert ahead == [
        beneath,
        f"lib/shared: at {second[:10]}, 1 commit ahead of the commit this repository records, {first[:10]}",
        "7 dependency folders: 2 named above",
    ]
    assert behind == [
        beneath,
        f"lib/shared: at {first[:10]}, 1 commit behind the commit this repository records, {second[:10]}",
        "7 dependency folders: 2 named above",
    ]
    assert both == [
        beneath,
        f"lib/shared: at {aside[:10]}, 1 commit ahead of and 1 commit behind the commit this repository records, "
        f"{second[:10]}",
        "7 dependency folders: 2 named above",
    ]


def test_status_names_a_recorded_commit_the_folder_does_not_have(updated):
    # A pull that fetched nothing into the folders leaves lib/shared without the commit the project now records.
    # status fetches nothing, so it cannot count the commits between the two: it says that the folder lacks one.
    project = updated.project
    first = head(project / "lib" / "shared")
    newer = commit(updated.seed("shared"), "shared s2")
    point(updated.seed("proj"), "lib/shared", newer)
    commit(updated.seed("proj"), "proj p2")
    git(project, "pull", "-q", "--no-recurse-submodules")

    assert report(project) == [
        f"lib/shared: at {first[:10]}, and this repository records {newer[:10]}, a commit the folder does not have",
        "7 dependency folders: 1 named above",
    ]


@pytest.mark.parametrize(
    ("where", "how", "line"),
    [
        ("lib/dep", ["switch", "-q", "--detach"], "lib/dep: on no branch, and follows main"),
        ("lib/dep", ["switch", "-q", "-c", "work"], "lib/dep: on branch work, and follows main"),
        ("lib/shared", ["switch", "-q", "-c", "work"], "lib/shared: on branch work, and follows no branch"),
    ],
    ids=["followed-on-no-branch", "followed-on-another-branch", "pinned-on-a-branch"],
)
def test_status_names_a_folder_whose_branch_is_not_the_one_it_follows(updated, where, how, line):
    # A folder on the branch its dependency follows, or on no branch when it follows none, is where `git dep update`
    # leaves it, and is not named. Any other is: a followed folder taken off its branch or put on another, and a
    # folder put on a branch when its dependency follows none.
    project = updated.project
    git(project / where, *how)

    assert report(project) == [line, "7 dependency folders: 1 named above"]


@pytest.mark.parametrize("arrived", ["made in the folder", "fetched from another clone"])
def test_status_names_commits_on_no_branch_no_tag_and_no_remote(updated, arrived):
    # An update that moved the folder would leave such commits for git's reflog alone to find, so `git dep update`
    # refuses to move past them. status names them, newest first, whether the folder made them or fetched them, with
    # the command that keeps them. Typed as printed, that command puts them on a branch, and then they are counted
    # as commits that no remote has.
    project = updated.project
    shared = project / "lib" / "shared"
    recorded = head(shared)
    if arrived == "made in the folder":
        older = a_commit_in(shared, "made one")
        lost = [a_commit_in(shared, "made two"), older]
    else:
        lost = [made_elsewhere(updated, "shared", shared, "made elsewhere")]

    found = report(project)
    typed(project, "git -C lib/shared switch -c kept")
    afterwards = report(project)

    at_line = (
        f"lib/shared: at {lost[0][:10]}, {commits(len(lost))} ahead of the commit this repository records, "
        f"{recorded[:10]}"
    )
    assert found == [at_line, on_no_branch("lib/shared", lost), "7 dependency folders: 1 named above"]
    assert afterwards == [
        "lib/shared: on branch kept, and follows no branch",
        at_line,
        f"lib/shared: {commits(len(lost))} on its branches that no remote has",
        "7 dependency folders: 1 named above",
    ]


def test_status_says_nothing_of_a_commit_a_tag_holds(updated):
    # A commit on no branch that a tag of the folder holds is not left for git's reflog alone, and the move does not
    # refuse to go past it. status does not name it with the commits on no branch, no tag and no remote.
    project = updated.project
    shared = project / "lib" / "shared"
    recorded = head(shared)
    made = a_commit_in(shared, "tagged")
    git(shared, "tag", "kept")

    assert report(project) == [
        f"lib/shared: at {made[:10]}, 1 commit ahead of the commit this repository records, {recorded[:10]}",
        "7 dependency folders: 1 named above",
    ]


def test_status_counts_the_commits_only_this_computer_has(updated):
    # Counted over every branch of the folder, not only the one checked out. A commit on no branch is not counted
    # here: the line for commits on no branch, no tag and no remote names it.
    project = updated.project
    dep = project / "lib" / "dep"
    recorded = head(dep)
    git(dep, "switch", "-q", "-c", "work")
    a_commit_in(dep, "work one")
    a_commit_in(dep, "work two")
    git(dep, "switch", "-q", "-c", "other", recorded)
    a_commit_in(dep, "other one")
    git(dep, "switch", "-q", "--detach")
    loose = a_commit_in(dep, "on no branch")

    assert report(project) == [
        "lib/dep: on no branch, and follows main",
        f"lib/dep: at {loose[:10]}, 2 commits ahead of the commit this repository records, {recorded[:10]}",
        on_no_branch("lib/dep", [loose]),
        "lib/dep: 3 commits on its branches that no remote has",
        "7 dependency folders: 1 named above",
    ]


def test_status_names_uncommitted_changes_in_the_folder_that_holds_them(updated):
    # Named once, for the folder that holds the change, and not again for the folder above it.
    project = updated.project
    with (project / "lib" / "dep" / "lib" / "shared" / "shared.txt").open("a") as file:
        file.write("an edit\n")

    assert report(project) == [
        "lib/dep/lib/shared: uncommitted changes",
        "7 dependency folders: 1 named above",
    ]


def test_status_changes_nothing_and_fetches_nothing(updated):
    # A report never fetches, and never writes: a remote that has moved on is not consulted, and no file of
    # the clone, git's own included, is written.
    project = updated.project
    commit(updated.seed("shared"), "shared s2")
    known_of_the_remote = git(project / "lib" / "shared", "rev-parse", "origin/main")
    before = every_file(project)

    found = report(project)

    assert found == ["7 dependency folders: nothing to report"]
    assert git(project / "lib" / "shared", "rev-parse", "origin/main") == known_of_the_remote
    assert every_file(project) == before
