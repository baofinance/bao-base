"""`git dep push <folder>`: the commit a clone is at, sent to a dependency folder on this computer. The folder is moved
to it, the folders beneath are moved to the commits it records, and the repository that lists the folder stages it.

It is typed in the clone that has the commit, so the script that runs is that clone's copy. `<folder>` is read from
the folder typed in, and every path it prints is for typing there. It sends only what is committed, and only a commit
that shares history with the folder."""

from __future__ import annotations

import os
import shlex

import pytest
from environment_commands import called
from git_dep_world import (
    BY_PATH,
    a_clone_of,
    a_clone_with_the_script,
    a_commit_in,
    a_run_stood_in_for,
    branch,
    git,
    head,
    printed,
    recorded,
    settings_written_from,
    state,
    typed,
    went,
)


def test_push_takes_this_clones_commit_into_the_folder_and_stages_it(ready):
    # lib/dep/lib/bao-base, the copy of bao-base that lib/dep holds, has a commit no remote has. Typed there, push sends
    # it to the project's lib/bao-base, which follows no branch: the folder goes to the commit on no branch, and the
    # project stages it and writes its settings. Each command is for typing where push was typed.
    project = ready.project
    target, copy = project / "lib" / "bao-base", project / "lib" / "dep" / "lib" / "bao-base"
    start = head(target)
    work = a_commit_in(copy, "base work")

    done = typed(copy, "git dep push ../../../bao-base")

    assert done.returncode == 0, done.stderr
    assert (head(target), recorded(project, "lib/bao-base"), branch(target)) == (work, work, None)
    assert went("../../../../lib/bao-base", start, work, None, back=1, forward=1) in done.stdout.splitlines()
    assert printed(done) == [
        "$ git -C ../../../../lib/bao-base fetch ../dep/lib/bao-base HEAD",
        f"$ git -C ../../../../lib/bao-base checkout --detach {work}",
        "$ git -C ../../../.. add lib/bao-base",
        *settings_written_from("../../../.."),
    ]
    assert done.stdout.splitlines()[-1] == (
        f"../../../../lib/bao-base is at {work[:10]}, and staged. Left to do: git -C ../../../.. commit."
    )


def test_push_moves_a_followed_folder_forward_on_its_branch(ready):
    # The person's other clone of dep, outside the tree, has a commit no remote has. Typed there, push moves the
    # project's lib/dep, on main, forward to it on main, as `git pull --ff-only` from that clone would.
    project = ready.project
    dep = project / "lib" / "dep"
    git(dep, "switch", "-q", "main")
    start = head(dep)
    clone = a_clone_with_the_script(ready, "dep", "work-dep")
    work = a_commit_in(clone, "dep work")

    done = typed(clone, f"{BY_PATH} push {shlex.quote(str(dep))}")

    shown = os.path.relpath(dep, clone)
    assert done.returncode == 0, done.stderr
    assert (branch(dep), head(dep), recorded(project, "lib/dep")) == ("main", work, work)
    assert went(shown, start, work, "main", forward=1) in done.stdout.splitlines()
    assert printed(done)[:2] == [
        f"$ git -C {shown} fetch {os.path.relpath(clone, dep)} HEAD",
        f"$ git -C {shown} merge --ff-only {work}",
    ]


def test_push_moves_the_folders_beneath_to_the_commits_it_records(ready):
    # The other clone's commit records a newer bao-base. After the move of lib/dep, its lib/bao-base goes to that one.
    project = ready.project
    dep, nested = project / "lib" / "dep", project / "lib" / "dep" / "lib" / "bao-base"
    git(dep, "switch", "-q", "main")
    clone = a_clone_with_the_script(ready, "dep", "work-dep")
    git(clone / "lib" / "bao-base", "checkout", "-q", "origin/main")
    newer = head(clone / "lib" / "bao-base")
    assert head(nested) != newer
    a_commit_in(clone, "dep records a newer bao-base")

    done = typed(clone, f"{BY_PATH} push {shlex.quote(str(dep))}")

    assert done.returncode == 0, done.stderr
    assert head(nested) == newer


@pytest.mark.parametrize("change", ["an edit", "a file git does not track", "an edit in a folder beneath"])
def test_push_with_anything_not_committed_moves_nothing(ready, change):
    # push sends commits only, so a change in the clone that is not committed, at any depth, would not come with the
    # commit. It stops first, with the command that lists the changes. Nothing is fetched, moved or staged.
    project = ready.project
    dep = project / "lib" / "dep"
    clone = a_clone_with_the_script(ready, "dep", "work-dep")
    edited = {
        "an edit": clone / "dep.txt",
        "a file git does not track": clone / "a-file-git-does-not-track.txt",
        "an edit in a folder beneath": clone / "lib" / "bao-base" / "doc" / "dependencies.md",
    }[change]
    with edited.open("a") as file:
        file.write("not committed\n")
    before = state(project)

    stopped = typed(clone, f"{BY_PATH} push {shlex.quote(str(dep))}")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines() == [
        "This clone has uncommitted changes. To list: git status --short",
        f"{dep} is not moved: push sends only what is committed.",
    ]
    assert printed(stopped) == []
    assert state(project) == before


@pytest.mark.parametrize("folder", ["a folder of the project's own", "a clone that no .gitmodules lists"])
def test_push_to_a_folder_that_is_not_a_dependency_folder_moves_nothing(ready, folder):
    # The project's src is in the project, and is no dependency. Another clone of bao-base, outside the tree, is a
    # repository of its own that nothing lists. Either way the run ends with status 2, and nothing changes.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "bao-base"
    named = "../../../../src" if folder == "a folder of the project's own" else str(a_clone_of(ready, "base", "other"))
    before = state(project)

    refused = typed(copy, f"git dep push {shlex.quote(named)}")

    assert refused.returncode == 2
    assert refused.stderr.strip() == f"git dep: {named} is not a dependency folder: no .gitmodules lists it"
    assert printed(refused) == []
    assert state(project) == before


def test_push_to_a_folder_not_checked_out_moves_nothing(ready):
    # A git command typed for an empty folder acts on the repository around it. So the run stops, with the command that
    # checks the folder out, typed where push was typed.
    project = ready.project
    copy = project / "lib" / "dep" / "lib" / "bao-base"
    a_commit_in(copy, "base work")
    git(project, "submodule", "deinit", "-q", "-f", "lib/bao-base")
    before = state(project)

    stopped = typed(copy, "git dep push ../../../bao-base")

    assert stopped.returncode == 1
    assert stopped.stderr.strip() == (
        "../../../../lib/bao-base: not checked out. "
        "To check it out: git -C ../../../.. submodule update --init --recursive -- lib/bao-base"
    )
    assert printed(stopped) == []
    assert state(project) == before


def test_push_of_a_commit_with_no_history_in_common_moves_nothing(ready):
    # Typed in the project, `push lib/dep` would send the project's own commit into lib/dep: a commit of another
    # repository. The fetch takes it, then the run stops before the move. lib/dep stays where it is.
    project = ready.project
    dep = project / "lib" / "dep"
    start, sent = head(dep), head(project)
    before = state(project)

    stopped = typed(project, "git dep push lib/dep")

    assert stopped.returncode == 1
    assert stopped.stderr.splitlines()[-1] == (
        f"lib/dep: not moved. Its commit, {start[:10]}, and this clone's, {sent[:10]}, have no history in common."
    )
    assert printed(stopped) == ["$ git -C lib/dep fetch ../.. HEAD"]
    assert (head(dep), state(project)) == (start, before)


@pytest.mark.parametrize(
    ("typed_in", "command", "shown"),
    [
        ("lib/dep/lib/bao-base/bin", "git dep push ../../../../bao-base", "../../../../../lib/bao-base"),
        (".", "git -C lib/dep/lib/bao-base dep push ../../../bao-base", "../../../../lib/bao-base"),
    ],
    ids=["in a subfolder of the clone", "under git -C"],
)
def test_push_reads_the_folder_from_where_it_is_typed(ready, typed_in, command, shown):
    # In a subfolder of the clone, the folder is read from that subfolder. Under `git -C <path>`, it is read from
    # <path>, as git reads every path after its -C. Each printed command is for typing in that same folder.
    project = ready.project
    work = a_commit_in(project / "lib" / "dep" / "lib" / "bao-base", "base work")

    done = typed(project / typed_in, command)

    assert done.returncode == 0, done.stderr
    assert printed(done)[0] == f"$ git -C {shown} fetch ../dep/lib/bao-base HEAD"
    assert head(project / "lib" / "bao-base") == work


def test_push_ends_with_bao_bases_run_lock_in_the_receiving_repository(ready):
    # push does what update does with a name: in the repository that lists the folder, whose top folder has a
    # package.json, it ends with lock, started by the path of that repository's lib/bao-base/run, in place of writing
    # the settings. The folder's new commit brings its own version files, which that repository's locks are written
    # for. lock runs in that repository's top folder, which the line printed goes to first, from the folder push was
    # typed in.
    project = ready.project
    (project / "package.json").write_text("{}\n")
    copy = project / "lib" / "dep" / "lib" / "bao-base"
    a_commit_in(copy, "base work")
    stand_ins = ready.root / "stand-ins"
    a_run_stood_in_for(project / "lib" / "bao-base", stand_ins)

    done = typed(copy, "git dep push ../../../bao-base")

    assert done.returncode == 0, done.stdout + done.stderr
    assert called(stand_ins) == [("run", ["lock"], str(project))]
    assert printed(done)[-2:] == [
        "$ git -C ../../../.. add lib/bao-base",
        "$ (cd ../../../.. && lib/bao-base/run lock)",
    ]
