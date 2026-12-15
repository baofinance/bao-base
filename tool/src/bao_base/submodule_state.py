"""Everything that claims to say which commit a submodule is, read once and answered from.

Three independent things make that claim, and any of them can disagree with the others:

  HEAD gitlink    the commit the parent's last commit records  - what CI builds, so the truth
  index gitlink   the commit the parent has staged
  working tree    the commit the submodule is actually on      - what YOU build

A different git command writes each one - commit, add, checkout - and a move that stops between them
is where every broken state comes from.

`condition()` names what is wrong, for doctor to report, and `repair()` gives the git command that
mends it. Every check reads the facts through this module, so no two of them read one state in two ways.

Everything here is READ-ONLY. Nothing in this module writes to a repository.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath

from bao_base import BAO_BASE

# The repository that is bao-base, by the last segment of its URL: what a project depends on to share our
# toolchain, and what a copy of it is wherever it is checked out.
TOOLCHAIN = "bao-base"

# The cookbook of git commands for each task, in the bao-base this module is part of, and the sections of it
# that a repair names. A repair that is one command prints the command. One that is a procedure names its
# section.
COOKBOOK = BAO_BASE / "doc" / "dependencies.md"
COOKBOOK_MOVE_TO_A_VERSION = "Move a dependency to a version"
COOKBOOK_SHARED = "A shared dependency, in every place that has it"
COOKBOOK_LEFT_BEHIND = "A nested folder that a new version no longer uses"


def git(where: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run git and hand back the result. Never raises: a non-zero return is usually an answer here
    (no such ref, not a submodule, no remote), and the caller knows which."""
    return subprocess.run(["git", *arguments], cwd=where, capture_output=True, text=True)


def _utc(seconds: str) -> str:
    """A commit time git gives in seconds, as messages show it: 2026-11-03 04:25 UTC."""
    return datetime.fromtimestamp(int(seconds), UTC).strftime("%Y-%m-%d %H:%M UTC")


def dated(commit: str, checkout: Path) -> str:
    """`commit` as a message shows it: shortened, with the time it was committed, read in `checkout`, so a reader
    can tell which of two is older without looking either up: 591f168169 (2026-11-03 04:25 UTC). One `checkout` does
    not hold is shown without a time, and says so. A command a message prints names the commit bare, to be copied."""
    made = git(checkout, "show", "-s", "--format=%ct", commit, "--")
    if made.returncode != 0 or not made.stdout.strip():
        return f"{commit[:10]} (not in the {checkout.name} folder)"
    return f"{commit[:10]} ({_utc(made.stdout.strip())})"


def dated_log(checkout: Path, *selection: str) -> list[str]:
    """The commits `git log <selection>` lists in `checkout`, a line each as messages show them: the short hash, the
    time it was committed, and the subject - eeb0910 2026-11-04 08:20 UTC added check for forge rpc retry bug fix.
    [] when git cannot list them."""
    listed = git(checkout, "log", "--format=%h%x00%ct%x00%s", *selection)
    if listed.returncode != 0:
        return []
    lines = (line.split("\x00", 2) for line in listed.stdout.splitlines())
    return [f"{short} {_utc(seconds)} {subject}" for short, seconds, subject in lines]


@dataclass(frozen=True)
class Facts:
    """Every claim about one submodule, gathered in a single read.

    `worktree` is None when the submodule is not checked out, and ALSO when it is checked out but git
    will not read it - `unreadable` is what separates those two, carrying git's own refusal. Only this
    submodule is read: what lies beneath it is read as a submodule of its own.
    """

    path: str
    directory: Path
    index_gitlink: str | None
    worktree: str | None
    # Git's refusal, when the checkout is present but cannot be read. None whenever git answered -
    # including for a checkout that is genuinely absent, which is a different fault with a different
    # repair.
    unreadable: str | None = None
    unpushed: list[str] = field(default_factory=list)
    litter: list[str] = field(default_factory=list)

    @property
    def initialised(self) -> bool:
        return self.worktree is not None


@dataclass(frozen=True)
class Pinned:
    """What one repository stages for a dependency: the commit, and enough about it to choose.

    `described` is the nearest tag and `when` the commit date, because several dependencies are pinned
    by bare commit - `lib/bao-factory` carries no tag at all - and a pair of hashes says nothing about
    which is ahead. The date does, and choosing is the reader's."""

    commit: str | None
    described: str | None
    when: str | None


@dataclass(frozen=True)
class Mismatch:
    """One dependency that this repository and a dependency of ours each stage at a different commit.

    `at` is where that other repository sits, so the fix is a `cd` away. Which SIDE moves is not the
    tool's to decide: the newer pin is sometimes ours and sometimes theirs, and only the reader knows
    whether they are catching up or waiting."""

    dependency: str
    at: str
    ours: Pinned
    theirs: Pinned
    relation: str | None


def _owner(url: str) -> str:
    """The segment before the repository name - `baofinance` in `github.com/baofinance/bao-base`.

    Read positionally rather than by host, so a file path stands in for a URL unchanged. That is what
    lets the tests build a tree without a forge, and what keeps a mirror or a fork readable."""
    parts = [part for part in url.rstrip("/").removesuffix(".git").replace(":", "/").split("/") if part]
    return parts[-2] if len(parts) >= 2 else ""


def _identity(url: str) -> str:
    """A dependency's identity is its URL, not its directory name: two dependencies can be checked out
    under one name, and one dependency under two.

    Normalised so that nothing which is merely how a URL was written can split a dependency from
    itself - the scheme, an ssh user, `:` against `/` as the host separator, a trailing `.git`. The
    two spellings of one GitHub repository both land on `github.com/owner/name`."""
    text = url.rstrip("/").removesuffix(".git")
    text = text.split("://", 1)[-1]
    text = text.split("@", 1)[-1]
    return "/".join(part for part in text.replace(":", "/").split("/") if part).lower()


def _declared(repo_dir: Path) -> list[tuple[str, str]]:
    """Every submodule this repository declares, as (path within it, url)."""
    listing = git(repo_dir, "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.(path|url)$")
    fields: dict[str, dict[str, str]] = {}
    for line in listing.stdout.splitlines():
        key, _, value = line.partition(" ")
        name, _, field = key.removeprefix("submodule.").rpartition(".")
        if name and field in ("path", "url"):
            fields.setdefault(name, {})[field] = value.strip()
    return [(entry["path"], entry["url"]) for entry in fields.values() if "path" in entry and "url" in entry]


class UnreadableGitmodules(Exception):
    """A `.gitmodules` exists and git will not read it. Raised rather than read as declaring nothing,
    because the two mean opposite things: a repository with no `.gitmodules` declares nothing, while one
    somebody wrote and that git cannot read is a defect in the file - and reading the defect as the
    absence makes every check over the dependencies agree that there is nothing wrong."""


@dataclass(frozen=True)
class Declared:
    """One submodule as a `.gitmodules` declares it. `branch` is the branch it follows, when it names one."""

    name: str
    path: str
    url: str | None
    branch: str | None


def declared_submodules(repo_dir: Path, revision: str | None = None) -> list[Declared]:
    """Every submodule a `.gitmodules` in `repo_dir` declares, in the order it lists them: the working
    tree's, or the one `revision` records - "HEAD", or "" for the index.

    No `.gitmodules` declares nothing. One git will not read raises `UnreadableGitmodules` in git's words.
    Read NUL-separated, because a submodule's name is free text and may hold a space."""
    if revision is None:
        if not (repo_dir / ".gitmodules").is_file():
            return []
        source, named = ["-f", ".gitmodules"], str(repo_dir / ".gitmodules")
    else:
        recorded = f"{revision}:.gitmodules"
        # quiet and non-zero exactly when no such object exists: none recorded there, or no HEAD yet
        if git(repo_dir, "rev-parse", "--verify", "--quiet", recorded).returncode != 0:
            return []
        source, named = ["--blob", recorded], f".gitmodules in {revision or 'the index'}"
    listing = git(repo_dir, "config", "-z", *source, "--get-regexp", r"^submodule\..*\.(path|url|branch)$")
    # git's answer for "no key matches" is exit 1 with nothing said - a file holding only comments gives it
    if listing.returncode == 1 and not listing.stderr.strip():
        return []
    if listing.returncode != 0:
        raise UnreadableGitmodules(f"{named}: {listing.stderr.strip()}")
    fields: dict[str, dict[str, str]] = {}
    for item in listing.stdout.split("\0"):
        if not item:
            continue
        key, _, value = item.partition("\n")
        name, _, field_name = key.removeprefix("submodule.").rpartition(".")
        fields.setdefault(name, {})[field_name] = value
    return [
        Declared(name, entry["path"], entry.get("url"), entry.get("branch"))
        for name, entry in fields.items()
        if "path" in entry
    ]


def remapping_target(remapping: str) -> str:
    """The path a remapping sends imports to, relative to the project. A remapping is
    `[context:]prefix=target`, and the context sits before the `=`, so the target is everything after it."""
    return remapping.partition("=")[2].rstrip("/")


def submodule_levels(repo_root: Path, path: str) -> Iterator[tuple[Path, Declared]]:
    """The submodules `path` (relative to `repo_root`) lies inside, outermost first, each with the directory
    that declares it.

    Lazy on purpose. Each level's `.gitmodules` is in that level's own checkout, so it is read only when the
    walk reaches it: a caller can check a level out before the next one is read, and a level that is not
    checked out declares nothing, which ends the walk there."""
    directory, remainder = repo_root, PurePosixPath(path)
    while (
        level := next((entry for entry in declared_submodules(directory) if remainder.is_relative_to(entry.path)), None)
    ) is not None:
        yield directory, level
        directory, remainder = directory / level.path, remainder.relative_to(level.path)


def submodules_at_every_depth(repo_root: Path, directory: Path | None = None) -> Iterator[tuple[str, Path, Declared]]:
    """Every submodule at every depth: its path from `repo_root`, the repository that points to it, and that
    repository's entry for it. Each comes before the ones beneath it, and each is to be judged in the repository that
    points to it. `directory` is the repository whose submodules are listed: `repo_root`, when none is given.

    Every submodule is checked out at every depth (doc/dependencies.md), so every one is listed. A folder that is
    not checked out, or that git cannot read, has no `.gitmodules` to read: the folder is listed, and nothing
    beneath it."""
    directory = directory or repo_root
    for level in declared_submodules(directory):
        folder = directory / level.path
        yield folder.relative_to(repo_root).as_posix(), directory, level
        if checked_out(folder) is not None:
            yield from submodules_at_every_depth(repo_root, folder)


def typed_in(run_in: Path, environment: Mapping[str, str]) -> Path:
    """The folder a command was typed in. yarn runs a script from the folder of the package.json it finds upward from
    where it was typed, and passes that folder as INIT_CWD, so INIT_CWD is it when the command runs in or above it.
    Otherwise - unset, or inherited from another yarn run - it is the folder the command runs in."""
    run_in = run_in.resolve()
    typed = environment.get("INIT_CWD")
    if typed and Path(typed).resolve().is_relative_to(run_in):
        return Path(typed).resolve()
    return run_in


def _superproject(repository: Path) -> Path | None:
    """The repository `repository` is a submodule of, or None when it is no submodule."""
    above = git(repository, "rev-parse", "--show-superproject-working-tree").stdout.strip()
    return Path(above) if above else None


@dataclass(frozen=True)
class Here:
    """Where the commands a message prints are typed, so that each runs as printed: the folder `typed`, and the
    project acted on. Typed in the project itself, commands name only the folders inside it; typed elsewhere, they
    carry the way from there, as git's -C does. A file a message names stays named as the project names it."""

    typed: Path
    project: Path

    def git(self, folder: Path) -> str:
        """`git`, run in `folder`, from the folder typed in."""
        located = PurePosixPath(os.path.relpath(folder, self.typed)).as_posix()
        return "git" if located == "." else f"git -C {located}"

    def dep(self, repository: Path, *words: str) -> str:
        """git dep's command `words`, run in `repository`, from the folder typed in. A path among `words` is read from
        `repository`, as git reads one after its -C."""
        return f"{self.git(repository)} dep {' '.join(words)}"

    def update(self, repository: Path, path: str | None = None) -> str:
        """git's update of the dependency folders of `repository`, at every depth, from the folder typed in: every
        folder, or the one at `path` with the folders beneath it. It puts each at the commit recorded for it."""
        command = f"{self.git(repository)} submodule update --init --recursive"
        return command if path is None else f"{command} -- {path}"

    def cookbook(self, section: str) -> str:
        """The cookbook's `section`, with the file as the folder typed in reaches it."""
        return f'{PurePosixPath(os.path.relpath(COOKBOOK, self.typed)).as_posix()}, "{section}"'

    def file(self, path: str) -> str:
        """`path`, a file of the project, as a command typed in the folder typed in reaches it."""
        return PurePosixPath(os.path.relpath(self.project / path, self.typed)).as_posix()


def _listing_of(project: Path) -> tuple[Path, Declared] | None:
    """The repository that lists `project` as a submodule, with its entry there, or None when none does."""
    containing = _superproject(project)
    if containing is None:
        return None
    here = project.relative_to(containing).as_posix()
    entry = next((entry for entry in declared_submodules(containing) if entry.path == here), None)
    return (containing, entry) if entry is not None else None


@dataclass(frozen=True)
class Recorded:
    """One dependency's `.gitmodules` entry as the working tree, the index and HEAD hold it - None where that
    version declares no submodule at its path."""

    working: Declared | None
    staged: Declared | None
    committed: Declared | None


def recorded_entry(repo_root: Path, path: str) -> Recorded:
    entries = [
        next((entry for entry in declared_submodules(repo_root, revision) if entry.path == path), None)
        for revision in (None, "", "HEAD")
    ]
    return Recorded(*entries)


def staged_gitlink(repo_dir: Path, path: str) -> str | None:
    """The commit a repository STAGES for a submodule.

    The index rather than HEAD, following `ratchet.resolve`: what is staged is what you mean to depend
    on, and a bump on its way to a commit should read as the bump. Whether the index, HEAD and the
    checkout agree is a separate question, and `condition()` already answers it - this must not
    re-litigate it, or one fact grows two verdicts again."""
    fields = git(repo_dir, "ls-files", "-s", path).stdout.split()
    return fields[1] if len(fields) > 1 else None


def checked_out(checkout: Path) -> str | None:
    """The commit a checkout is on, or None when there is no checkout git can read."""
    if not (checkout / ".git").exists():
        return None
    head = git(checkout, "rev-parse", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else None


def remote_holds(checkout: Path, commit: str) -> bool | None:
    """Whether a remote branch or a tag in `checkout` contains `commit`, as of its last fetch: whether anyone
    who clones can fetch it. None when git cannot tell - no readable checkout, or the commit is not in it.

    Read locally, so doctor can ask it without reaching the network. A tag counts because git fetches
    tags from the remote; one made on this computer and never pushed would count too."""
    if checked_out(checkout) is None or git(checkout, "cat-file", "-e", f"{commit}^{{commit}}").returncode != 0:
        return None
    holding = git(checkout, "for-each-ref", "--count=1", "--contains", commit, "refs/remotes", "refs/tags")
    return bool(holding.stdout.strip())


def at_record(directory: Path, level: Declared) -> bool:
    """Whether the submodule `directory` declares is checked out at the commit `directory` records."""
    have = checked_out(directory / level.path)
    return have is not None and have == staged_gitlink(directory, level.path)


def _about(commit: str | None, checkouts: list[Path]) -> Pinned:
    """Describe `commit` from whichever checkout holds the object.

    More than one is tried because a repository that has not fetched lately may not hold the commit
    another one stages, and every checkout of a dependency is a clone of the same upstream."""
    if commit is None:
        return Pinned(None, None, None)
    for checkout in checkouts:
        if not (checkout / ".git").exists():
            continue
        when = git(checkout, "show", "-s", "--format=%cI", commit).stdout.strip()
        if not when:
            continue
        described = git(checkout, "describe", "--tags", commit).stdout.strip()
        return Pinned(commit, described or None, when)
    return Pinned(commit, None, None)


def _relation(ours: str | None, theirs: str | None, checkouts: list[Path]) -> str | None:
    """Which pin is later, read from the graph rather than from a clock.

    Ancestry is the only structural answer - a rebase rewrites dates, a cherry-pick invents them - so
    it is asked first and its verdict stands. It cannot always answer, and the two ways it fails must
    stay apart:

      `diverged`             a common ancestor exists and neither pin reaches the other. Real, and
                             worth alarm.
      `unrelated histories`  no common ancestor at all. Ordinary for a generated repository -
                             openzeppelin-contracts-upgradeable is transpiled per release, so v5.6.1
                             and v5.7.0 share no commit - and reporting THAT as divergence would
                             alarm about every OpenZeppelin version gap there is.

    Both commits must be in one object store; a checkout that has not fetched holds only its own, and
    a read-only reader must not fetch to fill the gap. Each checkout of the dependency is tried, and
    `None` means none of them could answer - which is when the tag and the date have to carry it.
    """
    if not ours or not theirs:
        return None
    for checkout in checkouts:
        if not (checkout / ".git").exists():
            continue
        if any(git(checkout, "cat-file", "-e", commit).returncode != 0 for commit in (ours, theirs)):
            continue
        if git(checkout, "merge-base", "--is-ancestor", theirs, ours).returncode == 0:
            return "ours is later"
        if git(checkout, "merge-base", "--is-ancestor", ours, theirs).returncode == 0:
            return "theirs is later"
        return "diverged" if git(checkout, "merge-base", ours, theirs).stdout.strip() else "unrelated histories"
    return None


def _shares_our_toolchain(repo_dir: Path, path: str, url: str, toolchain: str) -> bool:
    """Whether a dependency shares bao-base with us, and so has to agree with us about versions.

    Not because bao-base dictates them - a version moves wherever it is first needed, and reaches the
    others by way of bao-base afterwards. Sharing bao-base is what makes two repositories subject to
    the same move, whichever of them starts it. Taking it as a submodule is what that looks like, so it
    is what this reads: no configuration, and a new sibling joins the day it adopts bao-base. bao-base
    itself counts without depending on itself, the one case the rule has to name outright.

    A repository standing alone is deliberately out: bao-factory pins its own solady and forge-std, is
    consumed without inheriting ours, and has no reason to move when we do. Requiring it to agree would
    report a disagreement neither side is wrong about."""
    if _repository_name(url) == toolchain:
        return True
    return any(_repository_name(u) == toolchain for _, u in _declared(repo_dir / path))


def _repository_name(url: str) -> str:
    """The repository a URL names, without its owner: `bao-base` for any spelling of bao-base's URL, a fork's
    and a path on disk included."""
    return _identity(url).rsplit("/", 1)[-1]


def own_bao_base(repo_dir: Path) -> Path | None:
    """The bao-base the project at `repo_dir` has: the project itself when it is bao-base, otherwise the submodule
    it declares from bao-base's repository, otherwise None.

    Read from the project, never from where the reading code runs. A copy of bao-base checking another project -
    harbor-yield's doctor run with `-C harbor` - compares it with the bao-base that project depends on, which can
    be another version at another path. Both are identified by URL: bao-base does not depend on itself, so its
    origin is what says it is bao-base."""
    origin = git(repo_dir, "config", "--get", "remote.origin.url").stdout.strip()
    if origin and _repository_name(origin) == TOOLCHAIN:
        return repo_dir
    return next((repo_dir / path for path, url in _declared(repo_dir) if _repository_name(url) == TOOLCHAIN), None)


def conflicting_dependencies(repo_root: Path, owner: str | None = None, toolchain: str = TOOLCHAIN) -> list[Mismatch]:
    """Dependencies this repository and a dependency of OURS each stage at a different commit.

    Only DIRECT against DIRECT, and only against submodules we own. That is what makes every finding
    the same thing as its repair: a mismatch here is one move of a dependency away, in this repository, by
    whoever is reading. A disagreement further down - bao-factory's forge-std beneath bao-base - is
    real but is not ours to settle, and bao-base's own run reports it where it can be fixed. The check
    decomposes across repositories rather than one run policing a whole tree, and nothing is lost.

    Scope is the whole difficulty. A tree can hold sixteen checkouts of forge-std at seven versions,
    most pinned by OpenZeppelin and openzeppelin-foundry-upgrades; requiring those to agree would be
    permanently red and unfixable, which is the failure this module exists to remove. `owner` names
    who counts as ours, defaulting to whoever owns this repository, so nothing needs configuring and a
    sibling is included without being listed.

    What a mismatch costs, when it is one: a dependency's guarantees are established against its OWN
    pins and spent against ours - bao-base verifies its sources against one OpenZeppelin while we
    compile them against another - and a config copied between repositories assumes a version we may
    not have.
    """
    if owner is None:
        origin = git(repo_root, "config", "--get", "remote.origin.url").stdout.strip()
        owner = _owner(origin) if origin else ""

    ours = {_identity(url): path for path, url in _declared(repo_root)}
    found: list[Mismatch] = []
    for path, url in _declared(repo_root):
        if _owner(url) != owner or not (repo_root / path / ".git").exists():
            continue
        if not _shares_our_toolchain(repo_root, path, url, toolchain):
            continue
        for their_path, their_url in _declared(repo_root / path):
            identity = _identity(their_url)
            our_path = ours.get(identity)
            if our_path is None:
                continue
            our_commit = staged_gitlink(repo_root, our_path)
            their_commit = staged_gitlink(repo_root / path, their_path)
            if our_commit == their_commit:
                continue
            checkouts = [repo_root / our_path, repo_root / path / their_path]
            found.append(
                Mismatch(
                    dependency=identity.rsplit("/", 1)[-1],
                    at=path,
                    ours=_about(our_commit, checkouts),
                    theirs=_about(their_commit, list(reversed(checkouts))),
                    relation=_relation(our_commit, their_commit, checkouts),
                )
            )
    return found


def stray_clones(repo_root: Path) -> list[str]:
    """Git repositories sitting untracked in OUR OWN tree - a `forge install` or clone run in the
    wrong directory. Distinct from the litter inside a dependency: this is ours to delete, and its
    contents are invisible to everyone else because nothing tracks them.

    Only the top repository, since anything inside a submodule is that dependency's own and is
    reported as its litter instead."""
    status = git(repo_root, "status", "--porcelain", "--untracked-files=all")
    found: list[str] = []
    for line in status.stdout.splitlines():
        if line.startswith("?? "):
            entry = line[3:].strip().strip('"').rstrip("/")
            if (repo_root / entry / ".git").exists():
                found.append(entry)
    return found


def read_facts(repo_root: Path, path: str, display: str | None = None) -> Facts:
    """Gather every claim about the submodule at `path`, which is relative to `repo_root` - its
    IMMEDIATE parent, so a nested submodule is read against the repository that records its gitlink.
    `display` is how to name it from the top of the tree."""
    submodule = repo_root / path

    staged = git(repo_root, "ls-files", "-s", path).stdout.split()
    checked_out = git(submodule, "rev-parse", "HEAD") if (submodule / ".git").exists() else None

    # A `.git` that is there but that git will not read is a different fault from a checkout that is
    # not there, and every reading below is gated on which. `checked_out` alone cannot carry that:
    # a CompletedProcess is truthy whether or not the command worked, and a failed read would arrive
    # indistinguishable from an absent one.
    readable = checked_out is not None and checked_out.returncode == 0
    refusal = checked_out.stderr.strip().splitlines() if checked_out is not None and not readable else []

    return Facts(
        path=display or path,
        directory=submodule,
        index_gitlink=staged[1] if len(staged) > 1 else None,
        worktree=checked_out.stdout.strip() if checked_out is not None and readable else None,
        # The first line only: git puts what it could not do there, and repeats itself afterwards
        # about which command it gave up on, which the reader already knows.
        unreadable=refusal[0] if refusal else None,
        unpushed=_unpushed(submodule) if readable else [],
        litter=_litter(submodule) if readable else [],
    )


def _unpushed(submodule: Path) -> list[str]:
    """Commits no remote holds. Committing inside a submodule is not safety - only pushing is - so
    these live in one clone, and every other checkout is missing what the gitlink names."""
    return dated_log(submodule, "HEAD", "--not", "--remotes")


def _litter(submodule: Path) -> list[str]:
    """Directories inside this dependency that are git repositories nothing tracks - what is left when
    a version stops declaring a submodule and git cannot delete the populated directory ("unable to
    rmdir"). It belongs to the dependency, not to us, so it must never be reported as work to commit.
    --untracked-files=all lists a nested one individually instead of collapsing it onto its parent."""
    status = git(submodule, "status", "--porcelain", "--untracked-files=all")
    found: list[str] = []
    for line in status.stdout.splitlines():
        if line.startswith("?? "):
            entry = line[3:].strip().strip('"').rstrip("/")
            if (submodule / entry / ".git").exists():
                found.append(entry)
    return found


@dataclass(frozen=True)
class Condition:
    """What is wrong with one submodule, named. The facts behind the name never speculate about how
    the state arose: a checkout ahead of its record looks identical whether someone moved it on purpose
    or a run stopped half-way, so claiming either would be invention.

    They arrive as `detail` OR as `rows`, never both - one representation per condition, so a sentence
    and a table cannot drift apart. `rows` is for the conditions that COMPARE the checkout with its
    record, where the two commits side by side are what a reader acts on; every other condition is a
    single fact and says it in words. `relation` says how the two commits relate when neither leads to
    the other, which the name alone cannot."""

    name: str
    detail: str
    relation: str | None = None
    # Cells for `columns.rows`, laid out by whoever renders them - the alignment is not this module's
    # business, and neither is the indent it will sit under.
    rows: tuple[tuple[str, ...], ...] = ()

    # What a READER is told. `name` stays the identifier this module and its tests branch on, but it
    # is shorthand for whoever wrote it - "litter-present" describes a data structure, not a thing
    # that happened to your checkout. Anything a person sees says what is wrong in plain words, one fact
    # at a time, naming the repository rather than using git's internal terms for where it points.
    SUMMARIES = {
        "uninitialised": "is in .gitmodules, but nothing is checked out in its folder",
        "unreadable": "has a folder that git cannot read",
        "litter-present": "contains old git repositories that nothing uses",
        "behind-record": "the folder has an older commit than the one {repository} points to",
        "ahead-of-record": "the folder has a newer commit than the one {repository} points to",
        "off-record": "the folder has a different commit from the one {repository} points to",
        "consistent": "the folder has the commit {repository} points to",
    }
    # How the two commits of an `off-record` relate, in the same plain words.
    RELATIONS = {
        "diverged": "Each of the two commits has history that the other does not have.",
        "unrelated histories": "The two commits have no history in common.",
        "not comparable": "Git cannot tell which is newer, because the folder does not have both commits.",
    }

    def describe(self, repository: str) -> str:
        return self.SUMMARIES.get(self.name, self.name).format(repository=repository)

    @property
    def is_fault(self) -> bool:
        """Whether doctor should report it: anything but agreement. Work in progress inside a dependency
        is not among the conditions at all - see `condition`. Doctor grades what has been DONE, and
        unfinished work is not a defect."""
        return self.name != "consistent"


def litter_condition(facts: Facts) -> Condition | None:
    """Directories a version change stranded, or None. ORTHOGONAL to everything else that can be wrong
    with a dependency: a checkout can be at the wrong version AND have leftovers, and they are fixed
    by different commands.

    So it is read on its own as well as through `condition`, which can only ever name one thing and
    ranks a version disagreement above this. Reading it separately is what lets a reader be told about
    leftovers that a more urgent fault would otherwise have buried - and it is why doctor's leftovers
    check cannot be built from `condition` alone, which would have it report all-clear while the
    version finding beside it named a stranded directory."""
    if not facts.litter:
        return None
    return Condition("litter-present", "old git repositories: " + ", ".join(facts.litter))


def condition(facts: Facts) -> Condition:
    """Name what is wrong with one submodule, read in the repository that points to it, most fundamental
    first: a submodule that is not checked out has no other meaningful state. The submodules beneath it are
    each judged the same way, on their own."""
    # Ahead of `uninitialised`, which it would otherwise be read as: both leave `worktree` unset, and
    # only this one means the checkout is sitting right there. Git's own words are the detail, per
    # "error messages report facts, not assumptions" - a dangling core.worktree, a gitdir that was
    # moved and a corrupt object store all arrive here, and naming one of them would be a guess.
    if facts.unreadable:
        return Condition("unreadable", facts.unreadable)
    if not facts.initialised:
        return Condition("uninitialised", "the folder is empty")

    # Work in progress inside a dependency - an uncommitted edit, a commit no remote holds - is deliberately
    # NOT a condition: it is what working in one looks like, and naming it every run says only that you have
    # not finished yet. So it never hides a real disagreement about the commit.

    # URL drift is deliberately NOT named here. doctor owns it in its own check, which compares
    # .git/config (what `git submodule update` actually reads) rather than the submodule's `origin`.
    # Two checks reporting one fault in two vocabularies is the thing this module exists to stop, so
    # there is exactly one owner.

    # HEAD is deliberately absent. doctor is what you run BEFORE committing, so a check that withholds
    # a pass until you commit demands the very thing it exists to prepare you for - and HEAD lagging is
    # only "not committed yet", which is what all work in progress looks like. What it judges is the
    # checkout against what you have STAGED: the same index-is-the-baseline rule as `ratchet.resolve`
    # and the dependency-version check.
    if facts.worktree != facts.index_gitlink:
        # The two commits side by side, the commit first because its width is fixed.
        rows = (
            (dated(facts.worktree, facts.directory) if facts.worktree else "", "working tree"),
            (dated(facts.index_gitlink, facts.directory) if facts.index_gitlink else "absent", "index"),
        )
        # Which is later decides the repair - a checkout behind its record is stale and goes forward to
        # it, one ahead is a move not yet recorded - and only the graph can say which.
        relation = _relation(facts.worktree, facts.index_gitlink, [facts.directory])
        if relation == "ours is later":
            return Condition("ahead-of-record", "", None, rows)
        if relation == "theirs is later":
            return Condition("behind-record", "", None, rows)
        return Condition(
            "off-record",
            "",
            relation or "not comparable",
            rows,
        )

    if leftovers := litter_condition(facts):
        return leftovers

    return Condition("consistent", f"agrees on {dated(facts.worktree, facts.directory) if facts.worktree else ''}")


def _project_of(facts: Facts) -> Path:
    """The project `facts` were read in: the folder `facts.path` names the submodule from."""
    return facts.directory.parents[len(PurePosixPath(facts.path).parts) - 1]


def repair(
    facts: Facts, found: Condition, keep: str = "", repository: str = "this repository", here: Here | None = None
) -> str:
    """The one action that reaches a consistent state, looked up rather than composed, in plain words, with its
    commands typed where `here` says - in the project, when it says nothing. Each is a git command, or the
    cookbook's section for a procedure.

    `keep` is the command that points the repository to the folder's commit, from `keep_command`."""
    project = _project_of(facts)
    here = here or Here(project, project)
    if found.name == "unreadable":
        # git's update writes the folder's repository its `core.worktree` afresh.
        return f"{here.update(project, facts.path)} (this repairs git's link to the folder)"
    if found.name in ("uninitialised", "behind-record"):
        # Each is a folder not at the commit the repository points to, and git dep's update of the project checks
        # that out, at every depth. A dependency that is not bao-base's has no alias for git dep, so git dep is typed
        # for the project. Never `git add` for an older commit: that points the repository backwards for everyone
        # who pulls.
        return f"{here.dep(here.project, 'update')} (this checks out the commits {repository} points to)"
    if found.name == "litter-present":
        # Not a version change: the directory outlived the move that stranded it, and clearing it touches
        # no gitlink. git removes nothing here by itself, and what is left can hold work, so the cookbook's
        # procedure looks first.
        return f"remove them as {here.cookbook(COOKBOOK_LEFT_BEHIND)} says"
    if found.name in ("ahead-of-record", "off-record"):
        # Only the person knows whether the folder's commit was meant, so both directions are named. git dep's move
        # back refuses to leave a commit on no branch, no tag and no remote, and names the command that would. It is
        # typed for the project, which names the folder by its path, at any depth.
        in_folder = here.git(project / facts.path)
        from_the_project = PurePosixPath(os.path.relpath(project / facts.path, here.project)).as_posix()
        go_back = here.dep(here.project, "update", from_the_project, facts.index_gitlink[:10])
        if facts.unpushed:
            # Pointing the repository at a commit no remote holds breaks every other clone, so keeping it means
            # pushing it first.
            return (
                f"To keep the folder's version: push it ({in_folder} push), then {keep}. "
                f"To go back to the version {repository} points to: {go_back}."
            )
        return (
            f"To keep the folder's version: {keep} ({repository} then points to it). "
            f"To go back to the version {repository} points to: {go_back}."
        )
    return ""


def keep_command(repo_root: Path, path: str, here: Here | None = None) -> str:
    """The command that points the repository at `repo_root` to the commit in the folder `path`: git add, typed
    where `here` says. It names .gitmodules beside the folder when the dependency's entry there is not added."""
    here = here or Here(repo_root, repo_root)
    entry = recorded_entry(repo_root, path)
    return " ".join([here.git(repo_root), "add", path, *([".gitmodules"] if entry.staged != entry.working else [])])


def _pointed_back(directory: Path, path: str) -> tuple[str, str] | None:
    """The commit `directory` points the submodule at `path` to and the one its last commit points it to, when the
    first is older; None otherwise - the same commit, a newer one, one from another line of history, or one the
    folder cannot compare."""
    added = staged_gitlink(directory, path)
    committed = git(directory, "rev-parse", "--verify", "--quiet", f"HEAD:{path}").stdout.strip()
    if not added or not committed or added == committed:
        return None
    if _relation(added, committed, [directory / path]) != "theirs is later":
        return None
    return added, committed


def _with_the_project_itself(repo_root: Path, itself: bool) -> list[tuple[str, Path, Declared]]:
    """Every submodule at every depth, as `submodules_at_every_depth` gives them, and first, when `itself` asks and
    some repository lists the project as a submodule, the project itself, as "this project", with that repository and
    its entry."""
    listing = _listing_of(repo_root) if itself else None
    return [
        *([("this project", *listing)] if listing is not None else []),
        *submodules_at_every_depth(repo_root),
    ]


def _updating(repo_root: Path, directory: Path, here: Here) -> str:
    """git dep's update of every folder, typed where `here` says, that moves a folder `directory` lists: the update of
    the project when `directory` is in it, and of `directory` when it is the repository that lists the project."""
    return here.dep(repo_root if directory.is_relative_to(repo_root) else directory, "update")


def followed_branch_problems(repo_root: Path, here: Here | None = None, itself: bool = False) -> list[str]:
    """Each submodule folder, at every depth, that follows a branch and is on no branch; with `itself`, the project
    too, when a repository lists it. Commands are typed where `here` says, in the project when it says nothing.

    git's update leaves a folder so, and a recursive clone and the editor's Discard on a submodule run it. A commit
    made there goes on no branch. git dep's update puts the folder on its branch, at the commit its repository points
    to. A folder on any branch is not one, nor is one whose parent names no branch for it. One fault is one finding: a
    folder off the commit its repository points to is the folder check's, and one pointed back is that check's, and
    the repair of each is git dep's update too. Returns one finding each."""
    here = here or Here(repo_root, repo_root)
    problems: list[str] = []
    for path, directory, level in _with_the_project_itself(repo_root, itself):
        folder = directory / level.path
        at = checked_out(folder)
        if level.branch is None or at is None or at != staged_gitlink(directory, level.path):
            continue
        if _pointed_back(directory, level.path) is not None:
            continue
        if git(folder, "symbolic-ref", "--quiet", "HEAD").returncode == 0:
            continue
        problems.append(
            f"{path}: the folder is on no branch, and follows the branch {level.branch}\n"
            f"  Repair: {_updating(repo_root, directory, here)}"
        )
    return problems


def pointed_back_problems(repo_root: Path, here: Here | None = None, itself: bool = False) -> list[str]:
    """Each submodule, at every depth, that its repository points to an older commit than that repository's last
    commit does, judged where it is recorded; with `itself`, the project too, when a repository lists it. Commands
    are typed where `here` says, in the project when it says nothing.

    `git add` on a folder behind the last commit makes this: after a pull that moved the commit and not the folder,
    the editor's Stage on the submodule is one. The folder then has the
    commit the repository points to, so the folder check passes, while the build uses the older version and the next
    commit moves everyone who pulls back to it. A newer commit added - a bump not yet committed - is not one, and
    neither is a commit from another line of history, or one the folder cannot compare with the last commit's.

    Returns one finding each, with the two ways out."""
    here = here or Here(repo_root, repo_root)
    problems: list[str] = []
    for path, directory, level in _with_the_project_itself(repo_root, itself):
        pointed = _pointed_back(directory, level.path)
        if pointed is None:
            continue
        added, committed = pointed
        # The repository recording it, as the project names it: itself, a dependency, or the one listing the project.
        if directory == repo_root:
            repository = repo_root.name
        elif directory.is_relative_to(repo_root):
            repository = directory.relative_to(repo_root).as_posix()
        else:
            repository = directory.name
        git_in, folder = here.git(directory), directory / level.path
        problems.append(
            f"{path}: {repository} points it to {dated(added, folder)}, older than {dated(committed, folder)}, which "
            f"{repository}'s last commit points to.\n"
            f"  Repair: To go back to the last commit's version: {git_in} restore --staged {level.path}, then "
            f"{_updating(repo_root, directory, here)}. If the older version is meant: {git_in} commit."
        )
    return problems
