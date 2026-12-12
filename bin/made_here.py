#!/usr/bin/env python3
"""Whether a dependency folder made the commits of its own that no branch and no remote reach, read from the
folder's reflog.

A folder on no branch can be at a commit that no branch and no remote has. git's update moves a folder whatever
it holds, and such a commit is then reachable from git's reflog alone. That loses work when the folder made the
commit: a commit made on no branch, against the cookbook's rule to work on a branch. It loses nothing when the
folder checked the commit out: the work is where it was made, and the folder held a copy. `git dep upgrade
--from` leaves a folder so, at a clone's commit.

The folder's reflog of HEAD tells the two apart. git writes an entry for each move of HEAD, and the entry's
subject says what moved it:

    made here         commit: …   commit (amend): …   merge x: Merge made by …   rebase (pick): …
    checked out       checkout: moving from a to b   reset: moving to x   clone: from <url>   pull: Fast-forward
    never HEAD here   no entry: fetched, and reached only through a commit that descends from it

A commit the folder made has an entry whose subject is of no checkout kind. An unknown subject counts as made
here.

The reflog expires. git drops an entry after `gc.reflogExpire`, 90 days by default, so an expired `commit:`
entry would make work look like a copy. The reflog vouches for a commit only when its oldest entry is no younger
than the commit: an entry for the commit's making would then have survived, as every entry older than it has.
Where the reflog is younger than the commit, or empty, the commit may have been made here.

It uses the standard library only and runs on Python 3.9 and later, as bin/git-dep does, which loads it from
beside itself.
"""

from __future__ import annotations

from typing import Callable, NamedTuple, Sequence

# What a line says of a commit, after "is on no branch and on no remote, and".
MADE_HERE = "was made here"
NOT_MADE_HERE = "was not made here"
OLDER_THAN_THE_REFLOG = "is older than the folder's reflog, so it may have been made here"

# The subjects of the reflog entries that move HEAD to a commit that already existed.
CHECKED_OUT = ("checkout: ", "reset: ", "clone: ")
FAST_FORWARD = ": Fast-forward"


class Unreached(NamedTuple):
    """A commit of the folder's that no branch and no remote reach, with how it got here: one of the three above."""

    commit: str
    how: str


def unreached_commits(read: Callable[..., str], kept_by: Sequence[str] = ()) -> list[Unreached]:
    """The folder's commits that no branch and no remote reach, and that none of `kept_by` reaches, newest first,
    each with how it got here. `read` runs a reading git command in the folder, with the arguments given, and gives
    what it prints."""
    commits = read("rev-list", "HEAD", "--not", "--branches", "--remotes", *kept_by).split()
    if not commits:
        return []
    # Each entry: the commit HEAD moved to, the selector HEAD@{<seconds>}, and the subject. The last is the oldest.
    entries = [
        line.split("\t", 2)
        for line in read("reflog", "show", "--date=unix", "--format=%H%x09%gd%x09%gs", "HEAD").splitlines()
    ]
    oldest = int(entries[-1][1].partition("{")[2].rstrip("}")) if entries else None
    found = []
    for commit in commits:
        subjects = [subject for moved_to, _, subject in entries if moved_to == commit]
        if any(not (subject.startswith(CHECKED_OUT) or subject.endswith(FAST_FORWARD)) for subject in subjects):
            how = MADE_HERE
        elif oldest is None or oldest > int(read("show", "-s", "--format=%ct", commit)):
            how = OLDER_THAN_THE_REFLOG
        else:
            how = NOT_MADE_HERE
        found.append(Unreached(commit, how))
    return found
