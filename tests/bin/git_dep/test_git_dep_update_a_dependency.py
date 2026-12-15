"""`git dep update <name> [<version>]`: a dependency moved to a version, back or forward, or to the newest commit of
the branch it follows, then staged. With `--from`, the commit is fetched from a clone on this computer.

A folder on a branch moves with its branch. A folder on no branch that follows a branch is put on it. A move that
would leave commits on no branch, no tag and no remote is refused, with the git command that makes it anyway."""

from __future__ import annotations

import shlex

import pytest
from git_dep_world import (
    THE_THREE,
    WRITING_THE_SETTINGS,
    a_clone_of,
    a_commit_in,
    at,
    branch,
    commit,
    git,
    head,
    left_on,
    own_setting,
    printed,
    recorded,
    refused,
    state,
    subject,
    typed,
    went,
)


def test_update_to_a_tag_moves_a_folder_on_no_branch_forward_and_stages_it(ready):
    # lib/tool follows no branch: it stays on no branch. The run says which way it moved, stages the new commit,
    # makes no commit, and its last line says that the commit is left to do.
    project = ready.project
    tool = project / "lib" / "tool"
    start, before = head(tool), head(project)

    done = typed(project, "git dep update tool v2")

    assert done.returncode == 0, done.stderr
    end = head(tool)
    assert (subject(tool), branch(tool), recorded(project, "lib/tool")) == ("tool t2", None, end)
    assert git(project, "status", "--porcelain") == "M  lib/tool"
    assert head(project) == before
    assert went("lib/tool", start, end, None, forward=1) in done.stdout.splitlines()
    assert printed(done)[:2] == ["$ git -C lib/tool fetch --tags", "$ git -C lib/tool checkout --detach v2"]
    assert printed(done)[-len(WRITING_THE_SETTINGS) - 1] == "$ git add lib/tool"
    assert done.stdout.splitlines()[-1] == f"lib/tool is at {end[:10]}, and staged. Left to do: commit."


def test_update_to_an_older_tag_moves_back_and_says_so(ready):
    # The same command moves a dependency back: the line says back.
    project = ready.project
    tool = project / "lib" / "tool"
    older = head(tool)
    assert typed(project, "git dep update tool v2").returncode == 0
    newer = head(tool)

    done = typed(project, "git dep update tool v1")

    assert done.returncode == 0, done.stderr
    assert (head(tool), recorded(project, "lib/tool")) == (older, older)
    assert went("lib/tool", newer, older, None, back=1) in done.stdout.splitlines()
    assert "$ git -C lib/tool checkout --detach v1" in printed(done)


def test_update_to_the_commit_already_recorded_says_so_and_stages_nothing(ready):
    # Nothing moves: the line says where the folder is, no git command moves it, and the last line says that
    # nothing is left to do.
    project = ready.project
    tool = project / "lib" / "tool"

    done = typed(project, "git dep update tool v1")

    assert done.returncode == 0, done.stderr
    assert git(project, "status", "--porcelain") == ""
    assert at("lib/tool", head(tool), None) in done.stdout.splitlines()
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == ["$ git -C lib/tool fetch --tags", "$ git add lib/tool"]
    assert done.stdout.splitlines()[-1] == (
        f"lib/tool is at {head(tool)[:10]}, the commit already recorded. Nothing is left to do."
    )


def test_update_with_no_version_puts_a_followed_folder_on_its_branch_at_the_newest_commit(ready):
    # lib/dep follows main, and is on no branch, as a clone leaves it. A teammate's newer commit is pushed. The
    # folder ends on main at that commit, staged: git's switch puts the branch there.
    project = ready.project
    dep = project / "lib" / "dep"
    start = head(dep)
    tip = commit(ready.seed("dep"), "dep c2")

    done = typed(project, "git dep update dep")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", tip, tip)
    assert went("lib/dep", start, tip, "main", forward=1) in done.stdout.splitlines()
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/dep fetch --tags",
        "$ git -C lib/dep switch -C main origin/main",
        "$ git add lib/dep",
    ]


def test_update_with_no_version_moves_a_followed_folder_forward_on_its_branch(ready):
    # The folder is on main already: the branch moves forward with git's fast-forward.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    tip = commit(ready.seed("dep"), "dep c2")

    done = typed(project, "git dep update dep")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", tip, tip)
    assert went("lib/dep", start, tip, "main", forward=1) in done.stdout.splitlines()
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/dep fetch --tags",
        "$ git -C lib/dep merge --ff-only origin/main",
        "$ git add lib/dep",
    ]


def test_update_moves_a_followed_folder_back_on_its_branch(ready):
    # main is at a pushed commit. Moved back to the one before, it stays on main, and the line says back.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    older = head(dep)
    tip = commit(ready.seed("dep"), "dep c2")
    git(dep, "fetch", "-q")
    git(dep, "merge", "-q", "--ff-only", "origin/main")

    done = typed(project, f"git dep update dep {older}")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", older, older)
    assert went("lib/dep", tip, older, "main", back=1) in done.stdout.splitlines()
    assert f"$ git -C lib/dep reset --keep {older}" in printed(done)


def test_update_to_a_diverged_commit_says_both_ways(ready):
    # The remote's branch `other` left main before main's newest commit. Moving main there drops one commit, which
    # the remote's main has, and gains another: the line says both.
    project = ready.project
    dep, seed = project / "lib" / "dep", ready.seed("dep")
    git(seed, "switch", "-q", "-c", "other")
    side = commit(seed, "dep other")
    git(seed, "switch", "-q", "main")
    tip = commit(seed, "dep c2")
    git(dep, "switch", "-q", "main")
    git(dep, "fetch", "-q")
    git(dep, "merge", "-q", "--ff-only", "origin/main")

    done = typed(project, "git dep update dep origin/other")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep)) == ("main", side)
    assert went("lib/dep", tip, side, "main", back=1, forward=1) in done.stdout.splitlines()
    assert "$ git -C lib/dep reset --keep origin/other" in printed(done)


def test_update_refuses_a_move_that_would_lose_commits_on_its_branch(ready):
    # Two commits on main that no remote has. Moving main back would leave both on no branch: the run refuses,
    # names them newest first, and moves nothing. The command it gives makes the move anyway, and the next run
    # then goes through.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    first = a_commit_in(dep, "dep work 1")
    second = a_commit_in(dep, "dep work 2")
    before = state(project)

    stopped = typed(project, f"git dep update dep {start}")

    forced = f"git -C lib/dep reset --keep {start}"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/dep", second, start, [second, first], forced).splitlines()
    assert printed(stopped) == ["$ git -C lib/dep fetch --tags"]
    assert state(project) == before
    assert (branch(dep), head(dep)) == ("main", second)
    assert typed(project, forced).returncode == 0
    again = typed(project, f"git dep update dep {start}")
    assert again.returncode == 0, again.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", start, start)


def test_update_refuses_a_move_that_would_lose_a_commit_made_on_no_branch(ready):
    # lib/tool is on no branch, at a commit made there. Moving it would leave that commit on no branch.
    project = ready.project
    tool = project / "lib" / "tool"
    made = a_commit_in(tool, "made on no branch")

    stopped = typed(project, "git dep update tool v2")

    version = git(tool, "rev-parse", "v2^{commit}")
    forced = "git -C lib/tool checkout --detach v2"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/tool", made, version, [made], forced).splitlines()
    assert printed(stopped) == ["$ git -C lib/tool fetch --tags"]
    assert head(tool) == made


def test_update_refuses_to_reset_a_followed_branch_that_holds_a_commit_no_remote_has(ready):
    # lib/dep is on no branch, and its main holds a commit that no remote has. Putting the folder on main at the
    # newest commit would leave that commit on no branch.
    project = ready.project
    dep = project / "lib" / "dep"
    start = head(dep)
    git(dep, "switch", "-q", "main")
    work = a_commit_in(dep, "dep work")
    git(dep, "checkout", "-q", "--detach", start)
    tip = commit(ready.seed("dep"), "dep c2")

    stopped = typed(project, "git dep update dep")

    forced = "git -C lib/dep switch -C main origin/main"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/dep", start, tip, [work], forced).splitlines()
    assert (branch(dep), head(dep), git(dep, "rev-parse", "main")) == (None, start, work)


def test_update_moves_where_another_branch_holds_the_commits_left(ready):
    # The commit main leaves is on the branch `kept` too: nothing is lost, and main moves back.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    work = a_commit_in(dep, "dep work")
    git(dep, "branch", "kept")

    done = typed(project, f"git dep update dep {start}")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), git(dep, "rev-parse", "kept")) == ("main", start, work)
    assert went("lib/dep", work, start, "main", back=1) in done.stdout.splitlines()


def test_update_goes_through_with_a_commit_on_no_branch_in_another_dependency(ready):
    # The check is on the folders the update moves. Another dependency is not moved, and keeps its commit.
    project = ready.project
    made = a_commit_in(project / "lib" / "shared", "made on no branch")

    done = typed(project, "git dep update tool v2")

    assert done.returncode == 0, done.stderr
    assert subject(project / "lib" / "tool") == "tool t2"
    assert head(project / "lib" / "shared") == made


def test_update_stops_with_gits_error_when_a_move_would_overwrite_an_edit(ready):
    # git refuses the move, and its own message and status end the run. The edit is intact.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    commit(ready.seed("dep"), "dep c2")
    edited = dep / "dep.txt"
    with edited.open("a") as file:
        file.write("an edit\n")

    stopped = typed(project, "git dep update dep")

    assert stopped.returncode == 1
    assert "would be overwritten by merge" in stopped.stderr, stopped.stderr
    assert edited.read_text().endswith("an edit\n")
    assert head(dep) == start


def test_update_stops_with_gits_error_when_a_move_would_overwrite_an_untracked_file(ready):
    # The newer commit adds a file that is in the folder already, untracked. git refuses, and the file is intact.
    project = ready.project
    dep, seed = project / "lib" / "dep", ready.seed("dep")
    git(dep, "switch", "-q", "main")
    start = head(dep)
    (seed / "new.txt").write_text("from the remote\n")
    commit(seed, "dep c2")
    (dep / "new.txt").write_text("not tracked here\n")

    stopped = typed(project, "git dep update dep")

    assert stopped.returncode == 1
    assert "untracked working tree files would be overwritten by merge" in stopped.stderr, stopped.stderr
    assert (dep / "new.txt").read_text() == "not tracked here\n"
    assert head(dep) == start


def test_update_brings_the_folders_beneath_to_the_new_versions_records(ready):
    # The new version records a newer commit of one folder beneath it, which moves and says so, and has a
    # dependency that the old one lacks, which is checked out and gets the settings a new folder lacks.
    project = ready.project
    tool = project / "lib" / "tool"
    deep = tool / "lib" / "deep"
    start = head(deep)

    done = typed(project, "git dep update tool v2")

    assert done.returncode == 0, done.stderr
    assert subject(deep) == "deep d2"
    assert went("lib/tool/lib/deep", start, head(deep), None, forward=1) in done.stdout.splitlines()
    assert subject(tool / "lib" / "shared") == "shared s1"
    assert {key: own_setting(tool / "lib" / "shared", key) for key in THE_THREE} == THE_THREE


def test_update_leaves_a_folder_beneath_on_a_branch_and_names_it(ready):
    # A folder beneath on a branch of its own, which the new version's record is not ahead of, is left on its
    # branch, at its commit, and named. The other folder beneath is still checked out, and the update is staged.
    project = ready.project
    tool = project / "lib" / "tool"
    deep = tool / "lib" / "deep"
    git(deep, "switch", "-q", "-c", "side")
    work = a_commit_in(deep, "deep side")

    done = typed(project, "git dep update tool v2")

    assert done.returncode == 0, done.stderr
    assert (branch(deep), head(deep)) == ("side", work)
    record = git(tool, "rev-parse", "HEAD:lib/deep")
    assert left_on("lib/tool/lib/deep", "side", work, record) in done.stdout.splitlines()
    assert subject(tool / "lib" / "shared") == "shared s1"
    assert (subject(tool), recorded(project, "lib/tool")) == ("tool t2", head(tool))


def test_update_refuses_a_move_beneath_that_would_lose_a_commit(ready):
    # The folder beneath is at a commit made on no branch. The dependency moves; the folder beneath does not, and
    # the run ends before the dependency is staged. The command given, then the update again, finish it.
    project = ready.project
    tool = project / "lib" / "tool"
    deep = tool / "lib" / "deep"
    older = head(tool)
    made = a_commit_in(deep, "made on no branch")

    stopped = typed(project, "git dep update tool v2")

    record = git(tool, "rev-parse", "HEAD:lib/deep")
    forced = f"git -C lib/tool/lib/deep checkout --detach {record}"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/tool/lib/deep", made, record, [made], forced).splitlines()
    assert (subject(tool), recorded(project, "lib/tool"), head(deep)) == ("tool t2", older, made)
    assert typed(project, forced).returncode == 0
    again = typed(project, "git dep update tool v2")
    assert again.returncode == 0, again.stderr
    assert (subject(deep), recorded(project, "lib/tool")) == ("deep d2", head(tool))


def test_update_with_no_version_refuses_a_dependency_that_follows_no_branch(ready):
    # With no branch line there is no newest commit to go to. Nothing is fetched and nothing is moved.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep update tool")

    assert stopped.returncode == 1
    assert stopped.stderr.strip() == (
        "lib/tool follows no branch: .gitmodules has no branch line for it. "
        "To move it to a version: git dep update lib/tool <version>"
    )
    assert printed(stopped) == []
    assert state(project) == before


def test_update_typed_inside_a_dependency_moves_the_folder_beneath_it_and_stages_it_there(ready):
    # Typed inside lib/dep, the command acts on lib/dep: it moves lib/dep/lib/shared and stages it in lib/dep.
    # Nothing is staged in the repository around it, and its own lib/shared is where it was.
    project = ready.project
    dep = project / "lib" / "dep"
    own_shared = head(project / "lib" / "shared")
    newer = commit(ready.seed("shared"), "shared s2")

    done = typed(dep, f"git dep update shared {newer}")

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


def test_update_stops_for_a_version_the_remote_does_not_have(ready):
    # After the fetch the folder has no tag and no commit of that name: the run says so, and nothing moves.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep update tool v9")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-1] == "lib/tool has no tag or commit named v9, after the fetch from its remote."
    assert printed(stopped) == ["$ git -C lib/tool fetch --tags"]
    assert state(project) == before


def test_update_refuses_a_folder_that_is_not_checked_out(ready):
    # A git command typed for an empty folder acts on the repository around it. So none is typed: the run names
    # the command that checks the folder out, and typed as printed, it lets the next run through.
    project = ready.project
    git(project, "submodule", "deinit", "-q", "--", "lib/tool")
    before = state(project)

    stopped = typed(project, "git dep update tool v2")

    checking_it_out = "git submodule update --init --recursive -- lib/tool"
    assert stopped.returncode == 1
    assert stopped.stderr.strip() == f"lib/tool: not checked out. To check it out: {checking_it_out}"
    assert printed(stopped) == []
    assert state(project) == before
    assert typed(project, checking_it_out).returncode == 0
    assert typed(project, "git dep update tool v2").returncode == 0
    assert subject(project / "lib" / "tool") == "tool t2"


def test_update_of_bao_base_itself_finishes_with_the_copy_that_started(ready):
    # The update replaces the script's own file while it runs. The run goes on with the copy it started with, to
    # its last command. The file in the folder is then the new version's: the next `git dep` runs it.
    project = ready.project
    base = ready.seed("base")
    (base / "bin" / "git-dep").write_text("#!/bin/sh\necho the newer copy ran\nexit 3\n")
    newer = commit(base, "base b3")
    git(base, "tag", "b3")
    git(base, "push", "-q", "origin", "--tags")

    done = typed(project, "git dep update bao-base b3")

    assert done.returncode == 0, done.stderr
    assert (head(project / "lib" / "bao-base"), recorded(project, "lib/bao-base")) == (newer, newer)
    assert printed(done)[-len(WRITING_THE_SETTINGS) :] == WRITING_THE_SETTINGS
    assert "the newer copy ran" not in done.stdout
    the_next = typed(project, "git dep help")
    assert (the_next.returncode, the_next.stdout.strip()) == (3, "the newer copy ran")


def test_update_from_a_clone_takes_its_commit_and_stages_it(ready):
    # lib/dep/lib/shared, the copy of shared that lib/dep holds, has a commit no remote has. --from with no version
    # fetches the commit that copy is at, moves lib/shared to it, and stages it: git's push check holds the
    # project's push until a remote has the commit.
    project = ready.project
    shared, copy = project / "lib" / "shared", project / "lib" / "dep" / "lib" / "shared"
    start = head(shared)
    git(copy, "switch", "-q", "-c", "work")
    work = a_commit_in(copy, "shared work")

    done = typed(project, "git dep update shared --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert (head(shared), recorded(project, "lib/shared")) == (work, work)
    assert went("lib/shared", start, work, None, forward=1) in done.stdout.splitlines()
    assert printed(done)[: -len(WRITING_THE_SETTINGS)] == [
        "$ git -C lib/shared fetch ../dep/lib/shared HEAD",
        f"$ git -C lib/shared checkout --detach {work}",
        "$ git add lib/shared",
    ]
    assert done.stdout.splitlines()[-1] == f"lib/shared is at {work[:10]}, and staged. Left to do: commit."


def test_update_from_a_clone_moves_a_followed_folder_forward_on_its_branch(ready):
    # The person's other clone of dep, outside the tree, has a commit no remote has. lib/dep, on main, moves
    # forward to it on main, as `git pull --ff-only` from that clone would move it.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    clone = a_clone_of(ready, "dep", "work-dep")
    work = a_commit_in(clone, "dep work")

    done = typed(project, f"git dep update dep --from {shlex.quote(str(clone))}")

    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", work, work)
    assert went("lib/dep", start, work, "main", forward=1) in done.stdout.splitlines()
    assert printed(done)[:2] == [
        f"$ git -C lib/dep fetch {shlex.quote(str(clone))} HEAD",
        f"$ git -C lib/dep merge --ff-only {work}",
    ]


def test_update_from_a_clone_reads_a_branch_name_in_that_clone(ready):
    # The version names the copy's branch main, which holds a commit of work, and not lib/shared's own main.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "shared"
    git(copy, "switch", "-q", "main")
    work = a_commit_in(copy, "shared work")

    done = typed(project, "git dep update shared main --from lib/dep/lib/shared")

    assert done.returncode == 0, done.stderr
    assert head(project / "lib" / "shared") == work
    assert "$ git -C lib/shared fetch ../dep/lib/shared main" in printed(done)


def test_update_with_no_version_refuses_to_move_back_past_a_commit_taken_from_a_clone(ready):
    # lib/dep took a commit from the other clone, which no remote has. With no version, the newest commit of the
    # remote's main is older: moving there would leave the commit taken on no branch, so the run refuses.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    clone = a_clone_of(ready, "dep", "work-dep")
    work = a_commit_in(clone, "dep work")
    assert typed(project, f"git dep update dep --from {shlex.quote(str(clone))}").returncode == 0

    stopped = typed(project, "git dep update dep")

    tip = git(dep, "rev-parse", "origin/main")
    forced = "git -C lib/dep reset --keep origin/main"
    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == refused("lib/dep", work, tip, [work], forced).splitlines()
    assert (branch(dep), head(dep)) == ("main", work)


def test_update_from_a_folder_that_is_not_a_clone_ends_with_gits_error(ready):
    # src is a folder of the project's own, not a clone. git's fetch says so, and its status ends the run. Nothing
    # moves.
    project = ready.project
    before = state(project)

    stopped = typed(project, "git dep update shared --from src")

    assert stopped.returncode == 128
    assert "does not appear to be a git repository" in stopped.stderr, stopped.stderr
    assert printed(stopped) == ["$ git -C lib/shared fetch ../../src HEAD"]
    assert state(project) == before


@pytest.mark.parametrize("change", ["an edit", "a file git does not track", "an edit in a folder beneath"])
def test_update_from_a_clone_with_anything_not_committed_moves_nothing(ready, change):
    # --from takes commits only, so a change in the clone that is not committed, at any depth, would not come with
    # the commit. The run stops after git's fetch, which judges whether the folder is a clone, and names the clone with
    # the command that lists its changes. Nothing moves, and nothing is staged.
    project = ready.project
    if change == "an edit in a folder beneath":
        clone = a_clone_of(ready, "dep", "work-dep")
        git(clone, "submodule", "update", "-q", "--init", "--", "lib/shared")
        edited, name, source, there = clone / "lib" / "shared" / "shared.txt", "dep", str(clone), str(clone)
    else:
        copy = project / "lib" / "dep" / "lib" / "shared"
        edited = copy / ("shared.txt" if change == "an edit" else "a-file-git-does-not-track.txt")
        name, source, there = "shared", "lib/dep/lib/shared", "../dep/lib/shared"
    with edited.open("a") as file:
        file.write("not committed\n")
    before = state(project)

    stopped = typed(project, f"git dep update {name} --from {shlex.quote(source)}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-2:] == [
        f"{source}: uncommitted changes. To list: git -C {shlex.quote(source)} status --short",
        f"lib/{name} is not moved: --from takes only what is committed.",
    ]
    assert printed(stopped) == [f"$ git -C lib/{name} fetch {shlex.quote(there)} HEAD"]
    assert state(project) == before
