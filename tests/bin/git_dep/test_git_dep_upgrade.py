"""`git dep upgrade`: a dependency moved to a version, or to the newest commit of the branch it follows, and staged.
With `--from`, moved to a clone's commit, which no remote need have, and not staged.

It is the cookbook's "Upgrade a dependency", with the checks that keep work. It leaves the commit to the person."""

from __future__ import annotations

import shlex

import pytest
from git_dep_world import (
    BY_PATH,
    THE_THREE,
    WRITING_THE_SETTINGS,
    a_commit_in,
    branch,
    commit,
    git,
    head,
    keep_or_leave,
    leave,
    made_elsewhere,
    moves_on,
    own_setting,
    point,
    printed,
    recorded,
    state,
    subject,
    typed,
)


def test_upgrade_to_a_tag_moves_the_folder_and_stages_it(ready):
    # The cookbook's commands for a release tag, in its order. The new commit is staged, no commit is made, and
    # the last line says that the commit is left to do.
    project = ready.project
    tool = project / "lib" / "tool"
    before = head(project)

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert subject(tool) == "tool t2"
    assert recorded(project, "lib/tool") == head(tool)
    assert git(project, "status", "--porcelain") == "M  lib/tool"
    assert head(project) == before
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/tool fetch --tags",
        "$ git -C lib/tool checkout --detach v2",
        "$ git -C lib/tool submodule update --init --recursive",
        "$ git add lib/tool",
    ]
    assert done.stdout.splitlines()[-1] == f"lib/tool is at {head(tool)[:10]}, and staged. Left to do: commit."


def test_upgrade_refuses_a_version_that_names_a_branch_of_the_folders_own(ready):
    # A folder from a clone has a branch `main` of its own, left at the remote's newest commit of the day of the
    # clone. Typed as the version, it would move the folder there, and not to the remote's newest commit. So
    # the run stops before it fetches, and names the command for the remote's branch. Typed as printed, that
    # command moves the folder to the remote's newest commit, and leaves it on no branch.
    project = ready.project
    tool = project / "lib" / "tool"
    stale = git(tool, "rev-parse", "main")
    newest = commit(ready.seed("tool"), "tool t3")
    before = state(project)

    stopped = typed(project, "git dep upgrade tool main")

    for_the_remotes = "git dep upgrade lib/tool origin/main"
    assert stopped.returncode == 1
    assert stopped.stderr.strip() == (
        f"lib/tool has a branch of its own named main, at {stale[:10]}. A version is a tag or a commit. "
        f"For the newest commit of the remote's branch: {for_the_remotes}"
    )
    assert printed(stopped) == []
    assert state(project) == before
    assert typed(project, for_the_remotes).returncode == 0
    assert (head(tool), branch(tool)) == (newest, None)


def test_upgrade_to_the_version_already_recorded_says_that_nothing_is_left_to_do(ready):
    # Nothing is staged, because the folder is at the commit the repository records. The last line says so.
    project = ready.project

    done = typed(project, "git dep upgrade tool v1")

    assert done.returncode == 0, done.stderr
    assert git(project, "status", "--porcelain") == ""
    assert done.stdout.splitlines()[-1] == (
        f"lib/tool is at {head(project / 'lib' / 'tool')[:10]}, the commit already recorded. Nothing is left to do."
    )


def test_upgrade_brings_the_folders_beneath_to_the_new_versions_records(ready):
    # The new version records a newer commit of one folder beneath it, and has a dependency that the old one
    # lacks. The first is moved. The second is checked out, and gets the settings a new folder lacks.
    project = ready.project
    tool = project / "lib" / "tool"

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert subject(tool / "lib" / "deep") == "deep d2"
    assert subject(tool / "lib" / "shared") == "shared s1"
    assert {key: own_setting(tool / "lib" / "shared", key) for key in THE_THREE} == THE_THREE


def test_upgrade_leaves_a_folder_beneath_that_is_on_a_branch_and_names_it(ready):
    # A folder on a branch is one somebody works in. git's own update would put it at the commit the new
    # version records, on no branch. It stays on its branch, at its commit, and the run names it. The other
    # folder beneath the dependency is still checked out.
    project = ready.project
    tool, deep = project / "lib" / "tool", project / "lib" / "tool" / "lib" / "deep"
    git(deep, "switch", "-q", "-c", "side")
    work = a_commit_in(deep, "deep side")

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert (branch(deep), head(deep)) == ("side", work)
    assert "lib/tool/lib/deep: left on its branch side" in done.stdout.splitlines()
    assert subject(tool / "lib" / "shared") == "shared s1"
    assert (subject(tool), recorded(project, "lib/tool")) == ("tool t2", head(tool))


def test_upgrade_with_no_version_moves_to_the_tip_of_the_branch_it_follows(ready):
    # lib/dep follows main. A teammate's newer commit there, which also records a newer commit of a folder
    # beneath it, is what the folder ends at, staged. The version is origin/main, so the commit is known before
    # anything moves, and the folders beneath are looked at first.
    project = ready.project
    newer_shared = commit(ready.seed("shared"), "shared s2")
    point(ready.seed("dep"), "lib/shared", newer_shared)
    tip = commit(ready.seed("dep"), "dep c2")

    done = typed(project, "git dep upgrade dep")

    assert done.returncode == 0, done.stderr
    assert (head(project / "lib" / "dep"), recorded(project, "lib/dep")) == (tip, tip)
    assert head(project / "lib" / "dep" / "lib" / "shared") == newer_shared
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/dep fetch --tags",
        "$ git -C lib/dep checkout --detach origin/main",
        "$ git -C lib/dep submodule update --init --recursive",
        "$ git add lib/dep",
    ]


def test_upgrade_with_no_version_leaves_a_folder_on_a_branch_already_at_that_tip_and_names_it(ready):
    # A folder somebody works in, on main, whose newest commit is pushed: it is the tip of the branch the dependency
    # follows. git's own update leaves such a folder where it is, on its branch. So does the upgrade: it checks out
    # nothing, names the folder, and stages its commit.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    work = a_commit_in(dep, "dep work")
    git(dep, "push", "-q", "origin", "main")

    done = typed(project, "git dep upgrade dep")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", work, work)
    assert "lib/dep: left on its branch main" in done.stdout.splitlines()
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/dep fetch --tags",
        "$ git -C lib/dep submodule update --init --recursive",
        "$ git add lib/dep",
    ]


def test_upgrade_from_a_clone_leaves_a_folder_on_a_branch_already_at_its_commit(ready):
    # With --from and no version, the version is the commit the clone is at. A folder on a branch at that commit is
    # left on its branch, as git's update leaves it, and named. Nothing is staged, as with every --from.
    project = ready.project
    shared, copy = project / "lib" / "shared", project / "lib" / "dep" / "lib" / "shared"
    recorded_before = recorded(project, "lib/shared")
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")
    git(shared, "fetch", "-q", str(copy), "work")
    git(shared, "switch", "-q", "-c", "work", work)

    done = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert (branch(shared), head(shared), recorded(project, "lib/shared")) == ("work", work, recorded_before)
    assert "lib/shared: left on its branch work" in done.stdout.splitlines()
    assert not [line for line in printed(done) if line.startswith("$ git -C lib/shared checkout")]


def test_upgrade_moves_a_folder_on_a_branch_behind_the_version_to_it_on_no_branch(ready):
    # A folder on main, at an older commit than the tip of the branch the dependency follows, is moved to that tip
    # on no branch, as git's update moves it. Its branch keeps its commit.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    older = head(dep)
    tip = commit(ready.seed("dep"), "dep c2")

    done = typed(project, "git dep upgrade dep")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == (None, tip, tip)
    assert git(dep, "rev-parse", "main") == older
    assert "$ git -C lib/dep checkout --detach origin/main" in printed(done)


def test_upgrade_typed_inside_a_dependency_moves_the_folder_beneath_it_and_stages_it_there(ready):
    # A dependency that this repository and one of its dependencies both have is brought to one commit in both
    # places by typing `upgrade` inside that dependency. Typed inside lib/dep, the command acts on lib/dep: it
    # moves lib/dep/lib/shared and stages it in lib/dep. Nothing is staged in the repository around it, and its
    # own lib/shared is where it was.
    project = ready.project
    dep = project / "lib" / "dep"
    own_shared = head(project / "lib" / "shared")
    newer = commit(ready.seed("shared"), "shared s2")

    done = typed(dep, f"git dep upgrade shared {newer}")

    assert done.returncode == 0, done.stderr
    assert head(dep / "lib" / "shared") == newer
    assert git(dep, "status", "--porcelain") == "M  lib/shared"
    assert printed(done)[:3] == [
        "$ git -C lib/shared fetch --tags",
        f"$ git -C lib/shared checkout --detach {newer}",
        "$ git add lib/shared",
    ]
    assert typed(project, "git diff --cached --quiet").returncode == 0
    assert head(project / "lib" / "shared") == own_shared


def test_upgrade_with_no_version_refuses_a_dependency_that_follows_no_branch(ready):
    # git alone would move such a dependency to the newest commit of its remote's default branch. Nothing is
    # fetched and nothing is moved.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep upgrade tool")

    assert stopped.returncode == 1
    assert stopped.stderr.strip() == (
        "lib/tool follows no branch: .gitmodules has no branch line for it. "
        "To move it to a version: git dep upgrade lib/tool <version>"
    )
    assert printed(stopped) == []
    assert state(project) == before


@pytest.mark.parametrize("where", ["lib/tool", "lib/tool/lib/deep"])
def test_upgrade_stops_at_a_commit_made_here(ready, where):
    # In the folder, and in a folder beneath it. The folder's reflog shows that the commit was made in it, and the
    # new version does not descend from it, so the upgrade would leave it reachable from git's reflog alone. The
    # run stops after the fetch, with both ways out, and nothing is moved. Typed as printed, the second way leaves
    # the commit behind on purpose, and the next run goes through.
    project = ready.project
    made = a_commit_in(project / where, "made on no branch")
    before = state(project)

    stopped = typed(project, "git dep upgrade tool v2")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        keep_or_leave(where, made),
        "lib/tool is not moved, and nothing is staged.",
    ]
    assert printed(stopped) == ["$ git -C lib/tool fetch --tags"]
    assert state(project) == before
    assert typed(project, leave(where)).returncode == 0
    assert typed(project, "git dep upgrade tool v2").returncode == 0
    assert subject(project / "lib" / "tool") == "tool t2"
    assert git(project / where, "branch", "--contains", made) == ""
    assert git(project / where, "cat-file", "-t", made) == "commit"


def test_upgrade_stops_at_a_commit_amended_here(ready):
    # An amend makes a commit here as a commit does. The amended commit is the one the folder is at, and the one
    # the stop names.
    project = ready.project
    tool = project / "lib" / "tool"
    a_commit_in(tool, "made on no branch")
    git(tool, "commit", "-q", "--amend", "-m", "amended on no branch")
    amended = head(tool)

    stopped = typed(project, "git dep upgrade tool v2")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2] == keep_or_leave("lib/tool", amended)


def test_upgrade_stops_at_a_merge_made_here(ready):
    # lib/tool at v1 merges v2 without a fast-forward: a merge commit made on no branch, which git does not warn
    # about. v2 is its parent, not its descendant, so the upgrade would leave it behind.
    project = ready.project
    tool = project / "lib" / "tool"
    git(tool, "merge", "-q", "--no-ff", "-m", "merged on no branch", "v2")
    merged = head(tool)

    stopped = typed(project, "git dep upgrade tool v2")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2] == keep_or_leave("lib/tool", merged)


def test_upgrade_stops_at_a_commit_made_here_then_checked_out_again(ready):
    # The reflog shows the commit made here, then left, then checked out again. Made here is what counts.
    project = ready.project
    tool = project / "lib" / "tool"
    made = a_commit_in(tool, "made on no branch")
    git(tool, "checkout", "-q", "v1")
    git(tool, "checkout", "-q", "--detach", made)

    stopped = typed(project, "git dep upgrade tool v2")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2] == keep_or_leave("lib/tool", made)


@pytest.mark.parametrize("where, remote", [("lib/tool", "tool"), ("lib/tool/lib/deep", "deep")])
def test_upgrade_moves_on_from_a_commit_checked_out_here_and_made_elsewhere(ready, where, remote):
    # In the folder, and in a folder beneath it. The folder is at a commit it fetched and checked out, as --from
    # leaves it, and no remote has it. Its reflog shows the checkout and no commit, so the folder did not make it:
    # a move loses nothing of the folder's. The upgrade moves on, and says so.
    project = ready.project
    arrived = made_elsewhere(ready, remote, project / where, "made elsewhere")

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert moves_on(where, arrived) in done.stdout.splitlines()
    assert subject(project / "lib" / "tool") == "tool t2"
    assert subject(project / "lib" / "tool" / "lib" / "deep") == "deep d2"


def test_upgrade_moves_on_from_fetched_commits_that_were_never_head(ready):
    # Three commits fetched together, the folder at the last: the first two have no entry in its reflog at all.
    # None was made here, and the line names them, newest first.
    project = ready.project
    tool = project / "lib" / "tool"
    clone = ready.root / "work-tool"
    git(ready.root, "clone", "-q", str(ready.remote("tool")), str(clone))
    first, second, third = (a_commit_in(clone, f"made elsewhere {n}") for n in ("one", "two", "three"))
    git(tool, "fetch", "-q", str(clone), third)
    git(tool, "checkout", "-q", "--detach", third)

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert moves_on("lib/tool", third, second, first) in done.stdout.splitlines()
    assert subject(tool) == "tool t2"


def test_upgrade_moves_on_from_a_fast_forward_to_a_commit_made_elsewhere(ready):
    # The folder reaches the commit by a fast-forward merge of what it fetched, which the reflog records as one: the
    # commit existed before the move, so the folder did not make it.
    project = ready.project
    tool = project / "lib" / "tool"
    clone = ready.root / "work-tool"
    git(ready.root, "clone", "-q", str(ready.remote("tool")), str(clone))
    git(clone, "checkout", "-q", "--detach", "v1")
    arrived = a_commit_in(clone, "made elsewhere")
    git(tool, "fetch", "-q", str(clone), arrived)
    git(tool, "merge", "-q", "--ff-only", arrived)

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert moves_on("lib/tool", arrived) in done.stdout.splitlines()


def test_upgrade_stops_where_the_reflog_is_younger_than_the_commit(ready):
    # The folder's reflog is emptied, as git's expiry empties it in time, and the folder then checks out a commit
    # made elsewhere years ago. No entry says the folder made it, and no entry is old enough to say that it did
    # not. The run stops as for work, and says why.
    project = ready.project
    tool = project / "lib" / "tool"
    git(tool, "reflog", "expire", "--expire=now", "--all")
    arrived = made_elsewhere(ready, "tool", tool, "made elsewhere long ago", dated="2020-01-01T00:00:00+0000")

    stopped = typed(project, "git dep upgrade tool v2")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2] == keep_or_leave(
        "lib/tool", arrived, "is older than the folder's reflog, so it may have been made here"
    )


def test_upgrade_after_the_clone_amended_its_commit_moves_on(ready):
    # The case --from is for, end to end. Work in the copy of shared that lib/dep holds is taken by --from, then
    # amended there and taken again: the first commit is one lib/shared checked out and did not make, so the second
    # upgrade moves on from it. Nothing is staged by either. The copy's work is then pushed, and an upgrade without
    # --from records it.
    project = ready.project
    copy, shared = project / "lib" / "dep" / "lib" / "shared", project / "lib" / "shared"
    recorded_before = recorded(project, "lib/shared")
    git(copy, "switch", "-q", "-c", "work")
    first = a_commit_in(copy, "shared work")
    assert typed(project, "git dep upgrade shared --from lib/dep/lib/shared").returncode == 0
    git(copy, "commit", "-q", "--amend", "-m", "shared work, amended")
    amended = head(copy)

    again = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert again.returncode == 0, again.stderr
    assert moves_on("lib/shared", first) in again.stdout.splitlines()
    assert (head(shared), recorded(project, "lib/shared")) == (amended, recorded_before)
    git(copy, "push", "-q", "origin", "work:main")
    pushed = typed(project, f"git dep upgrade shared {amended}")
    assert pushed.returncode == 0, pushed.stderr
    assert (head(shared), recorded(project, "lib/shared")) == (amended, amended)


def test_upgrade_from_a_clone_moves_the_folder_and_stages_nothing(ready):
    # A commit of this repository that records a commit no remote has cannot be pushed until that commit is, and
    # --from takes work before it is pushed. So it moves the folder, leaves the index alone, and its last line
    # says what records a version later.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    recorded_before = recorded(project, "lib/shared")
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")

    done = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert (head(project / "lib" / "shared"), recorded(project, "lib/shared")) == (work, recorded_before)
    assert " M lib/shared" in git(project, "status", "--porcelain").splitlines()
    assert not [line for line in printed(done) if line.startswith("$ git add ")]
    assert done.stdout.splitlines()[-1] == (
        f"lib/shared is at {work[:10]}, from lib/dep/lib/shared, and not staged: a commit that records it could "
        "not be pushed while no remote has it. Once a remote has it: git dep upgrade lib/shared [<version>]"
    )


def test_upgrade_goes_through_with_a_commit_on_no_branch_in_another_dependency(ready):
    # The check is on the folders the upgrade moves. Another dependency is not moved, and keeps its commit.
    project = ready.project
    made = a_commit_in(project / "lib" / "shared", "made on no branch")

    done = typed(project, "git dep upgrade tool v2")

    assert done.returncode == 0, done.stderr
    assert subject(project / "lib" / "tool") == "tool t2"
    assert head(project / "lib" / "shared") == made


def test_upgrade_stops_for_a_version_the_remote_does_not_have(ready):
    # After the fetch the folder has no tag and no commit of that name. git's own answer to the checkout is
    # `--detach does not take a path argument`, so the run stops before it, and says what is missing. The
    # folder is where it was, and nothing is staged.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep upgrade tool v9")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-1] == "lib/tool has no tag or commit named v9, after the fetch from its remote."
    assert printed(stopped) == ["$ git -C lib/tool fetch --tags"]
    assert state(project) == before


def test_upgrade_refuses_a_folder_that_is_not_checked_out(ready):
    # A git command typed for an empty folder acts on the repository around it. So none is typed for a folder
    # that is not checked out: the run names the command that checks it out. Typed as printed, that command
    # lets the next run through.
    project = ready.project
    git(project, "submodule", "deinit", "-q", "--", "lib/tool")
    before = state(project)

    stopped = typed(project, "git dep upgrade tool v2")

    checking_it_out = "git submodule update --init --recursive -- lib/tool"
    assert stopped.returncode == 1
    assert stopped.stderr.strip() == f"lib/tool: not checked out. To check it out: {checking_it_out}"
    assert printed(stopped) == []
    assert state(project) == before
    assert typed(project, checking_it_out).returncode == 0
    assert typed(project, "git dep upgrade tool v2").returncode == 0
    assert subject(project / "lib" / "tool") == "tool t2"


def test_upgrade_names_a_folder_beneath_that_git_skipped_for_an_update_none_setting(ready):
    # git skips a folder whose update setting is none, in a line that is easy to miss. The upgrade is done and
    # staged, and the run then names the folder beneath the dependency that is still not checked out, and the
    # cookbook's section that takes the setting out. A folder elsewhere that is not checked out is not its
    # concern.
    project = ready.project
    tool = project / "lib" / "tool"
    git(tool, "submodule", "deinit", "-q", "--", "lib/deep")
    git(tool, "config", "submodule.lib/deep.update", "none")
    git(project, "submodule", "deinit", "-q", "--", "lib/shared")

    left = typed(project, "git dep upgrade tool v2")

    assert left.returncode == 1
    assert left.stderr.splitlines()[-2:] == [
        "lib/tool/lib/deep: not checked out. git skips it, because its update setting is none.",
        'To take every such setting out, see "A clone that `yarn dep` managed" in the cookbook: git dep cookbook',
    ]
    assert not [line for line in left.stderr.splitlines() if line.startswith("lib/shared:")]
    assert (subject(tool), recorded(project, "lib/tool")) == ("tool t2", head(tool))


def test_upgrade_of_bao_base_itself_finishes_with_the_copy_that_started(ready):
    # The upgrade replaces the script's own file while it runs. The run goes on with the copy it started with,
    # to its last command. The file in the folder is then the new version's: the next `git dep` runs it.
    project = ready.project
    base = ready.seed("base")
    (base / "bin" / "git-dep").write_text("#!/bin/sh\necho the newer copy ran\nexit 3\n")
    newer = commit(base, "base b3")
    git(base, "tag", "b3")
    git(base, "push", "-q", "origin", "--tags")

    done = typed(project, "git dep upgrade bao-base b3")

    assert done.returncode == 0, done.stderr
    assert (head(project / "lib" / "bao-base"), recorded(project, "lib/bao-base")) == (newer, newer)
    assert printed(done)[-len(WRITING_THE_SETTINGS) :] == WRITING_THE_SETTINGS
    assert "the newer copy ran" not in done.stdout
    the_next = typed(project, "git dep help")
    assert (the_next.returncode, the_next.stdout.strip()) == (3, "the newer copy ran")


def test_upgrade_fetches_a_commit_beneath_that_the_folder_lacks_before_it_moves_anything(ready):
    # The new version is in the folder already: a fetch that did not look beneath brought it, as a fetch does
    # before git stops on a folder beneath. It records a commit that the folder beneath lacks and that folder's
    # remote has. The commit is fetched by its full hash before anything moves, and the upgrade goes on.
    project = ready.project
    newer_deep = commit(ready.seed("deep"), "deep d3")
    point(ready.seed("tool"), "lib/deep", newer_deep)
    version = commit(ready.seed("tool"), "tool t3")
    git(project / "lib" / "tool", "fetch", "-q", "--no-recurse-submodules", "origin")

    done = typed(project, f"git dep upgrade tool {version}")

    assert done.returncode == 0, done.stderr
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/tool fetch --tags",
        f"$ git -C lib/tool/lib/deep fetch --no-recurse-submodules origin {newer_deep}",
        f"$ git -C lib/tool checkout --detach {version}",
        "$ git -C lib/tool submodule update --init --recursive",
        "$ git add lib/tool",
    ]
    assert (head(project / "lib" / "tool" / "lib" / "deep"), recorded(project, "lib/tool")) == (newer_deep, version)


def test_upgrade_stops_with_nothing_moved_where_a_commit_beneath_is_on_no_remote(ready):
    # The new version records a commit beneath that only a teammate's computer has: it was pushed without the
    # push check. The folder beneath cannot fetch it, so the run stops before anything moves. It names the folder
    # and the commit, and nothing is moved or staged.
    project = ready.project
    stray = a_commit_in(ready.seed("tool") / "lib" / "deep", "deep on no remote")
    version = commit(ready.seed("tool"), "tool t3")
    git(project / "lib" / "tool", "fetch", "-q", "--no-recurse-submodules", "origin")
    before = state(project)

    stopped = typed(project, f"git dep upgrade tool {version}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        f"lib/tool/lib/deep has no commit {stray[:10]}, after the fetch from its remote. "
        f"lib/tool at {version[:10]} records it.",
        "lib/tool is not moved, and nothing is staged.",
    ]
    assert printed(stopped) == [
        "$ git -C lib/tool fetch --tags",
        f"$ git -C lib/tool/lib/deep fetch --no-recurse-submodules origin {stray}",
    ]
    assert state(project) == before


@pytest.mark.parametrize("world", ["in-a-dependency"], indirect=True)
def test_upgrade_stops_where_a_commit_two_folders_beneath_is_on_no_remote(ready):
    # Typed in the outer clone, whose dependency is the project. The project's new commit records a newer
    # lib/tool, which tool's remote has, and that records a commit of lib/deep that only a teammate's computer
    # has. The first is fetched, the second stops the run, and nothing is moved or staged.
    outer = ready.top
    stray = a_commit_in(ready.seed("tool") / "lib" / "deep", "deep on no remote")
    newer_tool = commit(ready.seed("tool"), "tool t3")
    point(ready.seed("proj"), "lib/tool", newer_tool)
    version = commit(ready.seed("proj"), "proj p2")
    git(ready.project, "fetch", "-q", "--no-recurse-submodules", "origin")
    before = state(outer)

    stopped = typed(outer, f"lib/proj/{BY_PATH} upgrade proj {version}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        f"lib/proj/lib/tool/lib/deep has no commit {stray[:10]}, after the fetch from its remote. "
        f"lib/proj/lib/tool at {newer_tool[:10]} records it.",
        "lib/proj is not moved, and nothing is staged.",
    ]
    assert printed(stopped) == [
        "$ git -C lib/proj fetch --tags",
        f"$ git -C lib/proj/lib/tool fetch --no-recurse-submodules origin {newer_tool}",
        f"$ git -C lib/proj/lib/tool/lib/deep fetch --no-recurse-submodules origin {stray}",
    ]
    assert state(outer) == before


def test_upgrade_moves_a_folder_on_from_a_commit_no_remote_has_to_a_commit_that_descends_from_it(ready):
    # Two upgrades in a row from one clone. The first leaves lib/shared at the clone's commit, which no remote has.
    # The clone's next commit descends from it, so the second upgrade leaves nothing behind, and moves the folder.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "-c", "work")
    a_commit_in(copy, "shared work")
    assert typed(project, "git dep upgrade shared --from lib/dep/lib/shared").returncode == 0
    newer = a_commit_in(copy, "shared more work")

    done = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == newer


def test_upgrade_moves_a_folder_beneath_on_from_a_commit_no_remote_has_to_a_commit_that_descends_from_it(ready):
    # lib/tool/lib/deep holds two commits that no remote has, the second made on the first, and is at the first.
    # Tool's new version records the second. The first stays reachable from it, so the upgrade moves both folders.
    project = ready.project
    deep = project / "lib" / "tool" / "lib" / "deep"
    held = a_commit_in(deep, "deep work")
    descendant = a_commit_in(deep, "deep more work")
    git(deep, "checkout", "-q", held)
    tool_seed = ready.seed("tool")
    git(tool_seed / "lib" / "deep", "fetch", "-q", str(deep), descendant)
    git(tool_seed / "lib" / "deep", "checkout", "-q", descendant)
    version = commit(tool_seed, "tool t3")

    done = typed(project, f"git dep upgrade tool {version}")

    assert done.returncode == 0, done.stderr
    assert (head(project / "lib" / "tool"), head(deep)) == (version, descendant)


def test_upgrade_names_a_commit_left_behind_and_a_commit_missing_in_the_same_folder_beneath(ready):
    # lib/tool/lib/deep is at a commit that no remote has, made in it. Tool's new version records another commit
    # that no remote has, which only a teammate's computer holds. The run names both, and nothing is moved.
    project = ready.project
    held = a_commit_in(project / "lib" / "tool" / "lib" / "deep", "deep work")
    stray = a_commit_in(ready.seed("tool") / "lib" / "deep", "deep on no remote")
    version = commit(ready.seed("tool"), "tool t3")
    git(project / "lib" / "tool", "fetch", "-q", "--no-recurse-submodules", "origin")
    before = state(project)

    stopped = typed(project, f"git dep upgrade tool {version}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-3:] == [
        keep_or_leave("lib/tool/lib/deep", held),
        f"lib/tool/lib/deep has no commit {stray[:10]}, after the fetch from its remote. "
        f"lib/tool at {version[:10]} records it.",
        "lib/tool is not moved, and nothing is staged.",
    ]
    assert state(project) == before


def test_upgrade_from_a_copy_in_the_tree_takes_a_commit_no_remote_has(ready):
    # Work in lib/dep/lib/shared, the copy of shared that lib/dep holds, is committed and not pushed. Typed with
    # the commit's short hash and that copy as --from, the upgrade finds the commit in the copy, fetches it from
    # there by its full hash, and moves lib/shared to it.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")

    done = typed(project, f"git dep upgrade shared {work[:10]} --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == work
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/shared fetch --tags",
        f"$ git -C lib/shared fetch --no-recurse-submodules ../dep/lib/shared {work}",
        f"$ git -C lib/shared checkout --detach {work}",
    ]


def test_upgrade_from_a_clone_reads_a_branch_name_in_that_clone(ready):
    # lib/shared and its copy in lib/dep each have a branch main of their own, from the clone. The copy's main
    # has a commit of work on it. Typed with --from, main is the copy's branch, so lib/shared moves to that
    # commit, and not to its own main.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "main")
    work = a_commit_in(copy, "shared work")

    done = typed(project, "git dep upgrade shared main --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == work


def test_upgrade_from_a_clone_with_no_version_takes_the_commit_that_clone_is_at(ready):
    # With --from and no version, the version is the commit the clone is at. lib/shared follows no branch,
    # which a run with neither a version nor --from refuses.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")

    done = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == work


def test_upgrade_from_a_clone_names_its_uncommitted_changes_which_are_not_taken(ready):
    # A fetch takes commits alone. With no version, the clone's uncommitted changes are named, with the command
    # that lists them, and the folder holds the clone's commit without them.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")
    (copy / "shared.txt").write_text("not committed\n")

    done = typed(project, "git dep upgrade shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert (
        "lib/dep/lib/shared: uncommitted changes, which are not taken. To list: git -C lib/dep/lib/shared status --short"
    ) in done.stdout.splitlines()
    assert head(project / "lib" / "shared") == work
    assert git(project / "lib" / "shared", "status", "--porcelain") == ""


def test_upgrade_from_a_clone_takes_a_commit_beneath_from_the_matching_folder_of_that_clone(ready):
    # A clone of tool outside the tree, with a commit in its lib/deep and a commit of tool that records it,
    # neither pushed. Each is fetched by its full hash from its own folder of the clone, the one beneath before
    # anything moves, and the upgrade goes on to both.
    project = ready.project
    clone = ready.root / "work-tool"
    git(ready.root, "clone", "-q", "--recurse-submodules", str(ready.remote("tool")), str(clone))
    beneath = a_commit_in(clone / "lib" / "deep", "deep work")
    version = a_commit_in(clone, "tool work")

    done = typed(project, f"git dep upgrade tool {version[:10]} --from {shlex.quote(str(clone))}")

    assert done.returncode == 0, done.stderr
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/tool fetch --tags",
        f"$ git -C lib/tool fetch --no-recurse-submodules {shlex.quote(str(clone))} {version}",
        f"$ git -C lib/tool/lib/deep fetch --no-recurse-submodules {shlex.quote(str(clone / 'lib' / 'deep'))} {beneath}",
        f"$ git -C lib/tool checkout --detach {version}",
        "$ git -C lib/tool submodule update --init --recursive",
    ]
    assert (head(project / "lib" / "tool"), head(project / "lib" / "tool" / "lib" / "deep")) == (version, beneath)


def test_upgrade_from_a_clone_takes_a_commit_beneath_that_clone_lacks_from_the_remote(ready):
    # The clone of tool has its lib/deep not checked out. Its commit of tool records a commit of deep that the
    # project's lib/tool/lib/deep lacks and deep's remote has. That commit comes from the remote.
    project = ready.project
    newer_deep = commit(ready.seed("deep"), "deep d3")
    clone = ready.root / "work-tool"
    git(ready.root, "clone", "-q", str(ready.remote("tool")), str(clone))
    git(clone, "update-index", "--cacheinfo", f"160000,{newer_deep},lib/deep")
    git(clone, "commit", "-qm", "tool work")
    version = head(clone)

    done = typed(project, f"git dep upgrade tool {version[:10]} --from {shlex.quote(str(clone))}")

    assert done.returncode == 0, done.stderr
    assert f"$ git -C lib/tool/lib/deep fetch --no-recurse-submodules origin {newer_deep}" in printed(done)
    assert head(project / "lib" / "tool" / "lib" / "deep") == newer_deep


def test_upgrade_from_a_clone_names_the_folder_of_that_clone_that_lacks_a_commit_beneath(ready):
    # The clone of tool records, for lib/deep, a commit that only a teammate's computer has. Neither the clone's
    # lib/deep, which is not checked out, nor deep's remote has it. The line names both places looked in.
    project = ready.project
    stray = a_commit_in(ready.seed("deep"), "deep on no remote")
    clone = ready.root / "work-tool"
    git(ready.root, "clone", "-q", str(ready.remote("tool")), str(clone))
    git(clone, "update-index", "--cacheinfo", f"160000,{stray},lib/deep")
    git(clone, "commit", "-qm", "tool work")
    version = head(clone)

    stopped = typed(project, f"git dep upgrade tool {version[:10]} --from {shlex.quote(str(clone))}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        f"lib/tool/lib/deep has no commit {stray[:10]}, after the fetch from its remote. "
        f"lib/tool at {version[:10]} records it. {clone / 'lib' / 'deep'} does not have it either.",
        "lib/tool is not moved, and nothing is staged.",
    ]


def test_upgrade_from_a_clone_that_lacks_the_version_stops_before_it_moves_anything(ready):
    # The version is looked for in the clone that --from names. Where the clone has no tag and no commit of that
    # name, the run stops after the fetch from the remote, says so, and moves nothing.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep upgrade shared v9 --from lib/dep/lib/shared")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-1] == "lib/dep/lib/shared has no tag or commit named v9."
    assert printed(stopped) == ["$ git -C lib/shared fetch --tags"]
    assert state(project) == before


def test_upgrade_names_each_copy_in_the_tree_that_has_a_version_the_remote_lacks(ready):
    # Without --from, a version that the folder lacks after the fetch is looked for in the other copies of the
    # dependency in the tree: the folders whose .gitmodules entry has the same url. The stop names
    # lib/dep/lib/shared, which has it, with the command that takes it from there. Typed as printed, that
    # command moves the folder.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")

    stopped = typed(project, f"git dep upgrade shared {work[:10]}")

    from_the_copy = f"git dep upgrade lib/shared {work[:10]} --from lib/dep/lib/shared"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        f"lib/shared has no tag or commit named {work[:10]}, after the fetch from its remote.",
        f"lib/dep/lib/shared has it. To take it from there: {from_the_copy}",
    ]
    assert typed(project, from_the_copy).returncode == 0
    assert head(project / "lib" / "shared") == work


def test_upgrade_names_no_folder_of_another_repository_that_has_the_version(ready):
    # A copy of the dependency is a folder whose clone fetches from the same URL. lib/tool has a tag v1, and it is
    # a clone of tool, not of shared, so the stop names no folder.
    project = ready.project
    assert git(project / "lib" / "tool", "rev-parse", "--verify", "--quiet", "v1^{commit}")

    stopped = typed(project, "git dep upgrade shared v1")

    assert stopped.returncode == 1
    assert (
        stopped.stderr.splitlines()[-1] == "lib/shared has no tag or commit named v1, after the fetch from its remote."
    )
    assert not [line for line in stopped.stderr.splitlines() if " has it. " in line]


def test_upgrade_from_a_folder_that_is_not_the_top_of_a_clone_is_refused(ready):
    # --from names the top folder of a clone. src is a folder of the project's own, so the run is refused with
    # status 2, before it fetches anything.
    project = ready.project
    before = state(project)

    refused = typed(project, "git dep upgrade shared --from src")

    assert refused.returncode == 2
    assert refused.stderr.strip() == "git dep upgrade: src is not the top folder of a clone."
    assert printed(refused) == []
    assert state(project) == before
