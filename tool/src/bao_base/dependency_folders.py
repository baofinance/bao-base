"""The dependency folders a repository declares, at every depth: the one reading of them, for `git dep`, doctor and
the recovery of deployments.

A repository declares its dependencies in its `.gitmodules`, and its index records the commit each is at. A
dependency's folder declares its own dependencies, once it is checked out.

`bin/git-dep` imports this module under the Python uv starts it on, before bao-base's environment exists, so it uses
only the standard library.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


def git(where: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run git and hand back the result. Never raises: a non-zero return is usually an answer here
    (no such ref, not a submodule, no remote), and the caller knows which."""
    return subprocess.run(["git", *arguments], cwd=where, capture_output=True, text=True)


class UnreadableGitmodules(Exception):
    """A `.gitmodules` exists and git will not read it. Raised rather than read as declaring nothing,
    because the two mean opposite things: a repository with no `.gitmodules` declares nothing, while one
    somebody wrote and that git cannot read is a defect in the file - and reading the defect as the
    absence makes every check over the dependencies agree that there is nothing wrong. It carries git's status, for
    a command that ends with it."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Declared:
    """One submodule as a `.gitmodules` declares it. `branch` is the branch it follows, when it names one."""

    name: str
    path: str
    url: str | None
    branch: str | None


def repository_identity(url: str) -> str:
    """What a repository's URL names, however it is written: the host and the path, in lower case, without the
    scheme, a user, or a trailing `.git` or `/`. `git@github.com:Owner/repo.git`, `https://github.com/owner/repo`
    and `ssh://git@github.com/owner/repo/` name one repository, as `/home/me/repo` and `file:///home/me/repo` do.

    Two checkouts of one dependency can be cloned by two spellings, and one dependency can sit at two folder names,
    so this, not the text or the folder, says which repository a checkout holds."""
    text = url.rstrip("/").removesuffix(".git")
    text = text.split("://", 1)[-1]
    text = text.split("@", 1)[-1]
    return "/".join(part for part in text.replace(":", "/").split("/") if part).lower()


def declared_submodules(repo_dir: Path, revision: str | None = None) -> list[Declared]:
    """Every submodule a `.gitmodules` in `repo_dir` declares, in the order of their paths, which is the order git
    lists them in: the working tree's file, or the one `revision` records - "HEAD", or "" for the index.

    No `.gitmodules` declares nothing. One git will not read raises `UnreadableGitmodules` in git's words.
    Read NUL-separated, because a submodule's name is free text and may hold a space. git ignores an entry whose
    name is empty or holds `..`: the repository it would keep under that name, in its modules folder, would lie
    outside that folder. Such an entry is no dependency, and is not listed."""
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
    # git refuses a file it cannot read with its status. A file in a commit or the index it reads up to the line it
    # cannot read, says so, and ends with status 0.
    if listing.returncode != 0 or listing.stderr.strip():
        raise UnreadableGitmodules(f"{named}: {listing.stderr.strip()}", listing.returncode)
    fields: dict[str, dict[str, str]] = {}
    for item in listing.stdout.split("\0"):
        if not item:
            continue
        key, _, value = item.partition("\n")
        name, _, field_name = key.removeprefix("submodule.").rpartition(".")
        fields.setdefault(name, {})[field_name] = value
    declared = [
        Declared(name, entry["path"], entry.get("url"), entry.get("branch"))
        for name, entry in fields.items()
        if "path" in entry and name and ".." not in re.split(r"[/\\]", name)
    ]
    return sorted(declared, key=lambda entry: entry.path)


def staged_gitlink(repo_dir: Path, path: str) -> str | None:
    """The commit a repository STAGES for a submodule.

    The index rather than HEAD, following `ratchet.resolve`: what is staged is what you mean to depend
    on, and a bump on its way to a commit should read as the bump. Whether the index, HEAD and the
    checkout agree is a separate question, and `submodule_state.condition()` already answers it - this must
    not re-litigate it, or one fact grows two verdicts again."""
    fields = git(repo_dir, "ls-files", "-s", path).stdout.split()
    return fields[1] if len(fields) > 1 else None


def checked_out(checkout: Path) -> str | None:
    """The commit a checkout is on, or None when there is no checkout git can read."""
    if not (checkout / ".git").exists():
        return None
    head = git(checkout, "rev-parse", "HEAD")
    return head.stdout.strip() if head.returncode == 0 else None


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
