from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Sequence
from pathlib import Path, PurePath
from typing import Any, cast

import json5

from bao_base import BAO_BASE, check_approval, columns, log, uv_environment, workflow_copy
from bao_base.checks import Check, report, unreadable
from bao_base.deployment_baselines import (
    RECORD,
    OriginUnanswered,
    compare_with_origin,
    off_default_branch,
    old_names,
    origin_heads,
    origin_tags,
    read_baselines,
)
from bao_base.dependency_folders import (
    checked_out,
    declared_submodules,
    git,
    staged_gitlink,
    submodule_levels,
    submodules_at_every_depth,
)
from bao_base.forge_config import forge_config
from bao_base.submodule_state import (
    COOKBOOK_MOVE_TO_A_VERSION,
    Condition,
    Facts,
    Here,
    at_record,
    condition,
    dated,
    dated_log,
    followed_branch_problems,
    keep_command,
    litter_condition,
    own_bao_base,
    pointed_back_problems,
    read_facts,
    remapping_target,
    remote_holds,
    repair,
    stray_clones,
    typed_in,
)


def load_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file with the stdlib tomllib. bao-base runs on its pinned Python (3.13, see
    .python-version), so tomllib is always present — no third-party fallback needed."""
    with path.open("rb") as stream:
        return tomllib.load(stream)


def load_remappings(repo_root: Path) -> tuple[list[str], list[str]]:
    """Load and validate the remapping lists from foundry.toml (profile.default.remappings) and
    wake.toml (compiler.solc.remappings). Raises a Failure naming the file or key that is missing or the
    list that is malformed. Returns (foundry_remappings, wake_remappings)."""
    foundry_path = repo_root / "foundry.toml"
    wake_path = repo_root / "wake.toml"

    missing = [path for path in (foundry_path, wake_path) if not path.is_file()]
    if missing:
        readable = ", ".join(path.name for path in missing)
        raise log.Failure(f"Missing config file(s): {readable}.")

    foundry_data = load_toml(foundry_path)
    wake_data = load_toml(wake_path)

    try:
        foundry_remappings = foundry_data["profile"]["default"]["remappings"]
    except KeyError as exc:
        raise log.Failure("foundry.toml does not define profile.default.remappings.") from exc

    try:
        wake_remappings = wake_data["compiler"]["solc"]["remappings"]
    except KeyError as exc:
        raise log.Failure("wake.toml does not define compiler.solc.remappings.") from exc

    if not isinstance(foundry_remappings, list):
        raise log.Failure("profile.default.remappings in foundry.toml is not a list.")
    if not isinstance(wake_remappings, list):
        raise log.Failure("compiler.solc.remappings in wake.toml is not a list.")

    foundry_items = cast(list[Any], foundry_remappings)
    for item in foundry_items:
        if not isinstance(item, str):
            raise log.Failure("profile.default.remappings in foundry.toml must contain only strings.")
    wake_items = cast(list[Any], wake_remappings)
    for item in wake_items:
        if not isinstance(item, str):
            raise log.Failure("compiler.solc.remappings in wake.toml must contain only strings.")

    return cast(list[str], foundry_items), cast(list[str], wake_items)


def strip_context_prefix(entry: str) -> str:
    """Foundry supports context-specific remappings ('ctx/:key=val'); Wake does not.
    Strip the context prefix so both sides can be compared on equal footing."""
    eq = entry.find("=")
    colon = entry.find(":", 0, eq if eq != -1 else len(entry))
    if colon != -1:
        return entry[colon + 1 :]
    return entry


def submodule_url_drift(repo_dir: Path) -> list[tuple[str, str, str]]:
    """Find this repository's submodules whose initialized URL in the repository's config disagrees with the
    committed .gitmodules. `git submodule update` trusts the repository's config (written once at init/sync)
    and never reconciles it when .gitmodules changes, so a stale URL there silently clones the wrong one.
    The repository's config is .git/config in a clone's top folder, and in the outer clone's git folder in a
    dependency's folder. Read-only: compares the two configs. A dependency's own nested submodules are its
    business, so they are not read. Returns (path, .gitmodules url, the repository's config url)."""
    drift: list[tuple[str, str, str]] = []
    for entry in declared_submodules(repo_dir):
        # --local is the .git/config that `submodule update` reads. A non-zero return means
        # this submodule isn't initialized in this clone, so there is no stored URL to drift.
        local = git(repo_dir, "config", "--local", "--get", f"submodule.{entry.name}.url")
        if entry.url is not None and local.returncode == 0 and local.stdout.strip() != entry.url:
            drift.append((entry.path, entry.url, local.stdout.strip()))
    return drift


def _finding(
    facts: Facts,
    found: Condition,
    repository: str,
    here: Here,
    weigh: Sequence[str] = (),
    keep: str = "",
) -> str:
    """One finding as doctor prints it: what is wrong, the facts behind it, anything a reader must
    weigh before acting, and the one command that fixes it - in plain words, naming the repository that
    points to the folder. The folder is named as the project `here` acts on names it, at any depth, and
    the command is typed where `here` says.

    Shared by the version findings and the leftovers, so the two checks cannot come to look like
    different tools reporting on the same tree."""
    folder = PurePath(os.path.relpath(facts.directory, here.project)).as_posix()
    lines = [f"{folder}: {found.describe(repository)}"]
    # A comparison arrives as rows and is aligned; every other condition is one fact in words. Same
    # alignment as the cross-repo table in `dependency-conflicts.py`, from the same code, so a reader
    # meets one column discipline rather than one per report. The rows carry which side each commit is
    # from; the reader is told it in words.
    sides = {"working tree": f"in the {folder} folder", "index": f"{repository} points to"}
    rows = [(commit, sides.get(side, side)) for commit, side in found.rows]
    lines.extend(columns.rows(rows, indent="  ") if rows else [f"  {found.detail}"])
    if found.relation:
        lines.append(f"  {Condition.RELATIONS.get(found.relation, found.relation)}")
    lines.extend(f"  {item}" for item in weigh)
    if fix := repair(facts, found, keep, repository, here):
        lines.append(f"  Repair: {fix}")
    return "\n".join(lines)


def submodule_problems(repo_root: Path, remappings: list[str], here: Here | None = None) -> tuple[list[str], list[str]]:
    """What is wrong with the submodule folders, at every depth, from submodule_state, split into
    (versions, leftovers).

    Split by what the reader must DO, which is what a check title has to be true of: a version is
    moved or staged, and a leftover is deleted. Three findings reading "has leftover directories from
    an older version" under a check titled "each dependency is at one version" made the title false of
    half its contents.

    Every submodule is checked out at every depth (doc/dependencies.md), so every folder is judged, in the
    repository that points to it, whatever `remappings` read. The folders with nothing checked out share one
    finding, because one update checks them all out. `remappings` only add, to an empty folder's line, each
    remapping whose path goes through it: an import through one finds no file.

    The leftovers are those of this repository's own dependencies.

    Every reading and every repair comes from `submodule_state`, so no two checks read one state in two
    ways. States that are normal are not reported at all: a dependency carrying local commits is
    what working in one looks like."""
    here = here or Here(repo_root, repo_root)
    versions: list[str] = []
    leftovers: list[str] = []
    for stray in stray_clones(repo_root):
        # Where git would keep a repository for a submodule at that path: in a dependency's folder, that is in the
        # outer clone's git folder. Both folders are named so that a command typed where `here` says reaches them.
        kept = Path(git(repo_root, "rev-parse", "--absolute-git-dir").stdout.strip()) / "modules" / stray
        leftovers.append(
            f"{stray}: a git repository inside {repo_root.name} that is not a submodule\n"
            f"  Nobody else can see what is in it, because .gitmodules does not name it.\n"
            f"  Repair: delete {here.file(stray)}, and the "
            f"{PurePath(os.path.relpath(kept, here.typed)).as_posix()} folder if there is one"
        )
    not_checked_out: list[str] = []
    for path, directory, level in submodules_at_every_depth(repo_root):
        # The repository that points to the folder, as the project names it: itself, or a dependency.
        repository = repo_root.name if directory == repo_root else directory.relative_to(repo_root).as_posix()
        facts = read_facts(directory, level.path)
        found = condition(facts)
        # Leftovers are read on their own rather than through `condition`, which names one thing and
        # ranks a version disagreement above them. A dependency can be at the wrong version AND have
        # stranded directories - two faults, two commands - and a check titled "no dependency has
        # leftovers" that could only see them when nothing outranked them would report all-clear
        # beside a version finding that named one.
        if directory == repo_root and (stranded := litter_condition(facts)):
            leftovers.append(_finding(facts, stranded, repository, here))
        if found.name == "uninitialised":
            not_checked_out.append(path)
            continue
        if not found.is_fault or found.name == "litter-present":
            continue
        # Facts a reader must weigh before acting, which `condition` did not name because something
        # more urgent outranked it. Without these a repair can look safe when it is not.
        weigh = []
        if facts.unpushed:
            count = len(facts.unpushed)
            weigh.append(
                f"{count} commit{'s' if count > 1 else ''} in the folder {'are' if count > 1 else 'is'} not pushed."
            )
        versions.append(_finding(facts, found, repository, here, weigh, keep_command(directory, level.path, here)))
    if not_checked_out:
        lines = [
            f"Nothing is checked out in {_counted(len(not_checked_out), 'submodule folder', 'submodule folders')}:"
        ]
        for path in not_checked_out:
            lines.append(f"  {path}")
            lines.extend(
                f"    the remapping {remapping} reads it: an import through it finds no file"
                for remapping in remappings
                if PurePath(remapping_target(remapping)).is_relative_to(path)
            )
        # git dep's update checks out every empty folder, at every depth, and writes the settings in each, so it leaves
        # nothing to report in the settings check below.
        lines.append(f"  Repair: {here.dep(repo_root, 'update')}")
        versions.insert(0, "\n".join(lines))
    return versions, leftovers


def unpublished_commit_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """Commits a submodule is pointed to that no remote holds, as each clone knew its remote at its last
    fetch: for every submodule at every depth, judged in the repository that points to it. The version check
    passes when the folder has the commit pointed to, even when only this computer has that commit, and every
    other clone then fails to fetch it. The index's commit and HEAD's are judged: HEAD's is what a clone gets
    now, the index's what it gets after the next commit. So is each commit that an unpushed commit of the branch
    points to, where that commit changed it: git's push check judges exactly those, and refuses the push of the
    whole branch for one. Returns one finding per such commit, or []. Its commands are typed where `here` says,
    in the project when it says nothing.

    A commit on a branch of the folder is sent by a push of the folder. One on no branch, as a commit amended after
    the repository recorded it is, is not, and no push will send it. Its record in the index or in the last commit,
    what a clone gets, is replaced by the folder's commit, or by a version a remote holds where the folder is at that
    commit. Its record in an earlier commit is history: git's push check lets the branch through, and only a
    rewrite of the branch would change it, so it is not reported."""
    here = here or Here(repo_root, repo_root)
    repository = repo_root.name
    problems: list[str] = []
    for path, directory, level in submodules_at_every_depth(repo_root):
        folder = directory / level.path
        parent = repository if directory == repo_root else directory.relative_to(repo_root).as_posix()
        committed = git(directory, "rev-parse", "--verify", "--quiet", f"HEAD:{level.path}").stdout.strip()
        staged = staged_gitlink(directory, level.path)
        # Keyed by commit, so one pointed to by several is judged once, named as the index names it, then as HEAD
        # does, then by the newest commit of the branch that points to it. Moving the folder mends the first two.
        pointed = {
            committed: (f"the commit {parent}'s last commit points to", True),
            staged: (f"the commit {parent} points to", True),
        }
        unpushed = git(directory, "rev-list", "HEAD", "--not", "--remotes").stdout.split()
        for sent in unpushed:
            before = git(directory, "rev-parse", "--verify", "--quiet", f"{sent}^:{level.path}").stdout.strip()
            after = git(directory, "rev-parse", "--verify", "--quiet", f"{sent}:{level.path}").stdout.strip()
            if after and after != before:
                pointed.setdefault(after, (f"the commit {parent}'s commit {sent[:10]} points to", False))
        at = checked_out(folder)
        moving = f"move to a version a remote holds: {here.cookbook(COOKBOOK_MOVE_TO_A_VERSION)}"
        # A nested path's commit is its dependency's to choose, so only pushing or recording it is offered there.
        or_moving = f", or {moving}" if directory == repo_root else ""
        for commit, (side, movable) in pointed.items():
            if not commit or remote_holds(folder, commit) is not False:
                continue
            on_a_branch = git(folder, "for-each-ref", "--count=1", "--contains", commit, "refs/heads").stdout.strip()
            if not movable and not on_a_branch:
                continue
            finding = [
                f"{path}: no remote holds {dated(commit, folder)}, {side}",
                f"  Only this computer has it, so any other clone fails to check {path} out.",
            ]
            if on_a_branch:
                finding.append(f"  Repair: push it ({here.git(folder)} push){or_moving if movable else ''}")
            elif at is not None and at != commit:
                if commit != committed:
                    recording = f"({here.git(directory)} add {level.path})"
                elif unpushed:
                    recording = f"({here.git(directory)} commit --amend --no-edit -- {level.path})"
                else:
                    recording = f"({here.git(directory)} add {level.path}), then {here.git(directory)} commit"
                finding.append(
                    f"  It is on no branch of {path}, so a push of the folder does not send it. "
                    f"The folder is at {dated(at, folder)}."
                )
                finding.append(f"  Repair: record the folder's commit in its place {recording}{or_moving}")
            else:
                finding.append(
                    f"  It is on no branch of {path}, and the folder is at it, so a push of the folder does not send it."
                )
                finding.append(f"  Repair: {moving}")
            problems.append("\n".join(finding))
    return problems


def _config_entries(checkout: Path, pattern: str, *options: str) -> list[tuple[str, str, str, str]]:
    """Each setting git reads in `checkout` whose key matches `pattern`, in the order git reads them, as
    (scope, origin, key, value). `--show-origin` gives the origin as `file:<path>`, or `command line:` for
    one set by the environment. None set is an empty list, which git reports as exit 1."""
    listed = subprocess.run(
        ["git", "config", "-z", "--show-scope", "--show-origin", *options, "--get-regexp", pattern],
        cwd=checkout,
        capture_output=True,
        text=True,
    )
    # Each entry is `scope\0origin\0key\nvalue\0`.
    fields = listed.stdout.split("\0")[:-1]
    entries: list[tuple[str, str, str, str]] = []
    for scope, origin, setting in zip(fields[0::3], fields[1::3], fields[2::3], strict=True):
        key, _, value = setting.partition("\n")
        entries.append((scope, origin, key, value))
    return entries


def _where_set(here: Here, checkout: Path, scope: str, origin: str) -> tuple[str, str | None]:
    """Where git read a setting that `_config_entries` found in `checkout`: in words, and the file that holds it.
    A config that git keeps for the clone, of scope local or worktree, is named from the folder `here` says
    doctor was typed in, as `git dep` names it: git gives it by its absolute path in a dependency's folder. The
    person's own config and the system's are named as git names them. A setting from the environment has no
    file."""
    if not origin.startswith("file:"):
        return "the environment, by GIT_CONFIG_COUNT or GIT_CONFIG_PARAMETERS, not a file", None
    scopes = {
        "local": "the clone's own config",
        "worktree": "the worktree's config",
        "global": "your global config",
        "system": "the system config",
    }
    held = Path(origin.removeprefix("file:"))
    held = (held if held.is_absolute() else checkout / held).resolve()
    named = (
        PurePath(os.path.relpath(held, here.typed.resolve())).as_posix()
        if scope in ("local", "worktree")
        else held.as_posix()
    )
    return f"{named}, {scopes.get(scope, f'the {scope} config')}", named


def _config_repair(file: str | None, *arguments: str) -> str:
    """The command that changes a setting in the file `_where_set` named. git reads a config named by `--file` in
    whatever folder the command is typed, so it runs where doctor was typed. One that no file holds is changed
    where the environment is made."""
    if file is None:
        return "remove it from the environment git runs in"
    return f"git {shlex.join(['config', '--file', file, *arguments])}"


def _in_each_dependency_folder(repo_root: Path, command: str) -> list[str]:
    """The lines `command` prints, run by git in every dependency folder that is checked out, at every depth:
    `git submodule foreach` enters exactly those. In `command`, `$displaypath` is the folder's path from the
    repository's top folder. A run that fails is not read as a run that found nothing."""
    ran = git(repo_root, "submodule", "foreach", "--quiet", "--recursive", command)
    if ran.returncode != 0:
        raise RuntimeError(f"git submodule foreach ended with status {ran.returncode} in {repo_root}: {ran.stderr}")
    return ran.stdout.splitlines()


def _dependency_folders(repo_root: Path) -> list[tuple[str, Path]]:
    """Every dependency folder that is checked out, at every depth, as (its path from the repository's top
    folder, the folder). Each is a repository with its own config."""
    return [(path, repo_root / path) for path in _in_each_dependency_folder(repo_root, 'echo "$displaypath"')]


# The settings every clone holds, in the repository and in each dependency folder, and the copies of the script a
# repository's alias for `git dep` runs. The script that writes them, `git dep setup`, defines them. It has no .py
# ending, so it is loaded by its path.
_GIT_DEP = importlib.machinery.SourceFileLoader("git_dep", str(BAO_BASE / "bin" / "git-dep"))
_git_dep = importlib.util.module_from_spec(
    cast(importlib.machinery.ModuleSpec, importlib.util.spec_from_loader("git_dep", _GIT_DEP))
)
_GIT_DEP.exec_module(_git_dep)
SUBMODULE_SETTINGS: tuple[tuple[str, str], ...] = _git_dep.SETTINGS


def _counted(count: int, singular: str, plural: str) -> str:
    """`count` of a thing, as a person says it: "1 submodule folder", "53 submodule folders"."""
    return f"{count} {singular if count == 1 else plural}"


def _and_joined(names: Sequence[str]) -> str:
    """`names` as a person lists them: "a", "a and b", "a, b and c"."""
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _naming(headline: str, names: Sequence[str], *details: str) -> str:
    """A finding that names folders: `headline`, a line for each of `names`, then `details`, each a line of its own
    (where a setting is set, the repair). A name is a path, which the report breaks at each hyphen when its line is
    too long, so a name is never joined with others into one line."""
    return "\n".join([f"{headline}:", *(f"  {name}" for name in names), *details])


def _read_in(what: str, reached: Sequence[str], where: str, repair: str) -> str:
    """A finding about a setting that git reads in each repository of `reached`: what is wrong, those repositories
    a line each, where the setting is set, and the repair."""
    reading = _counted(len(reached), "repository", "repositories")
    return _naming(f"{what}, read in {reading}", reached, f"  Set in {where}", f"  Repair: {repair}")


def submodule_setting_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """The three git settings for dependencies that the cookbook (doc/dependencies.md) gives, judged as the
    value git uses, in this repository and in every dependency folder that is checked out, at every depth; and in
    each of them that holds a copy of the script `git dep` runs, the alias git finds it through. One set in a config
    that several folders read, such as the person's own, counts for each of them.

    What git reads nowhere is a finding with the command that writes it: for the repository `yarn setup`, which a
    clone needs once, and for the folders git dep's setup, which writes them in every folder, and which the folders
    that lack the same settings share. A setting with another value than the cookbook's is a finding naming the file
    that gives git that value, and each folder that value reaches. The alias's value is not judged. Each finding
    names its folders a line each."""
    here = here or Here(repo_root, repo_root)
    wanted = {key.lower(): (key, value) for key, value in SUBMODULE_SETTINGS}
    pattern = "^(" + "|".join(re.escape(key) for key in wanted) + ")$"
    problems: list[str] = []
    # The settings that are missing to the folders missing exactly those, and (what is wrong, where it is set,
    # the repair) to the checkouts it reaches, both in the order met.
    lacking: dict[tuple[str, ...], list[str]] = {}
    other_value: dict[tuple[str, str, str], list[str]] = {}
    for shown, checkout in [(repo_root.name, repo_root), *_dependency_folders(repo_root)]:
        # git uses the last value it reads.
        in_force = {key: (scope, origin, value) for scope, origin, key, value in _config_entries(checkout, pattern)}
        missing = tuple(written for key, (written, _) in wanted.items() if key not in in_force)
        if any((checkout / copy).exists() for copy in _git_dep.COPIES) and not _config_entries(
            checkout, r"^alias\.dep$"
        ):
            missing = (*missing, "alias.dep")
        if missing and checkout == repo_root:
            problems.append(
                f"{shown}: {_and_joined(missing)} {'is' if len(missing) == 1 else 'are'} not set\n  Repair: yarn setup"
            )
        elif missing:
            lacking.setdefault(missing, []).append(shown)
        for key, (scope, origin, value) in in_force.items():
            written, cookbook_value = wanted[key]
            if value == cookbook_value:
                continue
            where, file = _where_set(here, checkout, scope, origin)
            what = f"{written} is {value}, where the cookbook has {cookbook_value}"
            repair = _config_repair(file, written, cookbook_value)
            other_value.setdefault((what, where, repair), []).append(shown)
    for missing, folders in lacking.items():
        headline = f"{_and_joined(missing)} {'is' if len(missing) == 1 else 'are'} not set in "
        headline += _counted(len(folders), "submodule folder", "submodule folders")
        problems.append(_naming(headline, folders, f"  Repair: {here.dep(repo_root, 'setup')}"))
    problems.extend(_read_in(what, shown, where, repair) for (what, where, repair), shown in other_value.items())
    return problems


def submodule_recurse_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """Each place that sets `submodule.recurse`, whatever its value, in this repository and in every dependency
    folder that is checked out, at every depth. With true, a branch switch moves the dependency folders too,
    and discards an uncommitted edit in one. With false, git can stop making the push check. One setting that
    several folders read, such as one in the person's own config, is one finding naming them all. Each repair
    names the file git reports, as `_where_set` names it."""
    here = here or Here(repo_root, repo_root)
    # (what is set, where, the repair) to the checkouts it reaches, in the order met.
    found: dict[tuple[str, str, str], list[str]] = {}
    for shown, checkout in [(repo_root.name, repo_root), *_dependency_folders(repo_root)]:
        for scope, origin, _, value in _config_entries(checkout, r"^submodule\.recurse$"):
            where, file = _where_set(here, checkout, scope, origin)
            repair = _config_repair(file, "--unset", "submodule.recurse")
            reached = found.setdefault((f"submodule.recurse is set to {value}", where, repair), [])
            if shown not in reached:
                reached.append(shown)
    return [_read_in(what, shown, where, repair) for (what, where, repair), shown in found.items()]


def unreached_commit_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """Each dependency folder, at every depth, at a commit that no branch, no tag and no remote holds, with each such
    commit the folder holds. A folder that follows no branch is on none after a clone or an update, and a commit made
    there is on none. So is a commit fetched from another clone and checked out. git dep refuses to move such a
    folder, since the move would leave those commits for git's reflog alone to find. A folder on a branch is never
    one: the branch holds its commits. The repair, typed where `here` says, puts them on a branch."""
    here = here or Here(repo_root, repo_root)
    problems: list[str] = []
    for path, directory, level in submodules_at_every_depth(repo_root):
        folder = directory / level.path
        if checked_out(folder) is None:
            continue
        unreached = dated_log(folder, "HEAD", "--not", "--branches", "--tags", "--remotes")
        if not unreached:
            continue
        problems.append(
            "\n".join(
                [
                    f"{path}: {_counted(len(unreached), 'commit is', 'commits are')} on no branch, no tag and no "
                    "remote:",
                    *(f"    {line}" for line in unreached),
                    f"  Repair: put {'it' if len(unreached) == 1 else 'them'} on a branch: {here.git(folder)} switch "
                    "-c <branch>",
                ]
            )
        )
    return problems


def tag_push_setting_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """Settings that make `git push` send tags nobody named, in this repository and in each dependency
    checkout: each is a clone with its own config, and a push can be made from any of them.
    `verify-audit --push` sends each deployment tag by name; these send other tags with it:

    - `push.followTags`: every annotated tag on the commits pushed, deployment tag or not.
    - `remote.<name>.mirror`: every ref, and each tag there that this clone lacks is deleted.
    - a `remote.<name>.push` refspec whose source covers `refs/tags/`.

    A true-or-false setting counts as git reads it: the last value wins, so one turned off later is no
    finding, and when it is on, every place setting it on is named, since each must go. One setting that
    several checkouts read, a global one, is one finding naming them all. Each repair names the file git
    reports, as `_where_set` names it."""
    checkouts = [(repo_root.name, repo_root)] + [
        (dependency.path, repo_root / dependency.path)
        for dependency in declared_submodules(repo_root)
        if (repo_root / dependency.path / ".git").exists()
    ]
    here = here or Here(repo_root, repo_root)
    # (what is wrong, where it is set, the repair) to the checkouts it reaches, in the order met.
    found: dict[tuple[str, str, str], list[str]] = {}
    for shown, checkout in checkouts:
        switches = _config_entries(checkout, r"^(push\.followtags|remote\..*\.mirror)$", "--type=bool")
        last = {key: value for _, _, key, value in switches}
        refspecs = _config_entries(checkout, r"^remote\..*\.push$")
        for scope, origin, key, value in [*switches, *refspecs]:
            # A refspec's source side is what it pushes: a tag name, or a glob whose fixed part a tag's name
            # starts with. A negative refspec (`^…`) and `:`, which pushes matching branches, cover no tag.
            source = value.removeprefix("+").partition(":")[0]
            covers_tags = source.startswith("refs/tags/") or (
                "*" in source and "refs/tags/".startswith(source.partition("*")[0])
            )
            if key == "push.followtags" and value == "true" and last[key] == "true":
                what = (
                    "push.followTags is true, so git push also sends every annotated tag on the commits it pushes, "
                    "deployment tag or not"
                )
                unset = ["--unset", "push.followTags"]
            elif key.endswith(".mirror") and value == "true" and last[key] == "true":
                remote = key.removeprefix("remote.").removesuffix(".mirror")
                what = (
                    f"remote {remote} mirrors, so git push {remote} sends every ref, tags included, and deletes "
                    "each tag there that this clone lacks"
                )
                unset = ["--unset", key]
            elif key.endswith(".push") and covers_tags:
                remote = key.removeprefix("remote.").removesuffix(".push")
                what = f"remote {remote} pushes {value}, so git push {remote} sends every tag that refspec covers"
                unset = ["--fixed-value", "--unset", key, value]
            else:
                continue
            where, file = _where_set(here, checkout, scope, origin)
            reached = found.setdefault((what, where, _config_repair(file, *unset)), [])
            if shown not in reached:
                reached.append(shown)
    return [_read_in(what, shown, where, repair) for (what, where, repair), shown in found.items()]


def deployment_tag_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """How origin's deployment tags stand against the record and this clone, in a repository with a
    deployed.json: each tag the record derives that origin lacks, or holds as another object than this
    clone's, and each tag this clone or origin holds under a name the record does not derive (`old_names`).
    Returns one finding per tag, or [].

    The tags are the default branch's (`off_default_branch`): in any other checkout the record says nothing of
    origin's tags, and no tag is a finding.

    git keeps none of origin's tags, and its copy of origin's branches is as old as the last fetch, so this
    asks origin for both. A check that could not ask fails, in git's words: passing would say origin was
    looked at when it was not."""
    if not (repo_root / RECORD).is_file():
        return []
    here = here or Here(repo_root, repo_root)
    record = list(read_baselines(repo_root).values())
    try:
        if off_default_branch(repo_root):
            return []
        origin, heads = origin_tags(repo_root), origin_heads(repo_root)
    except OriginUnanswered as unanswered:
        return [
            f"origin could not be asked for its tags, so none was checked:\n  {unanswered}\n"
            "  Repair: reach origin, then run yarn doctor again"
        ]
    found = compare_with_origin(repo_root, record, origin)
    problems = [
        f"{tag}: origin does not hold it\n"
        "  Repair: yarn verify-audit --write if this clone lacks it too, then yarn verify-audit --push"
        for tag in found.lacking
    ]
    problems += [
        f"{tag}: origin holds another copy than this clone's\n  Repair: yarn verify-audit --pull --write --push"
        for tag in found.differing
    ]
    problems += [
        f"{' '.join(old.said)}\n  Repair: {', then '.join(old.steps)}"
        for old in old_names(repo_root, record, origin, heads, here)
    ]
    return problems


def remapping_target_problems(repo_root: Path, remappings: list[str]) -> list[str]:
    """Remappings that lead to no path, though every submodule on the way is checked out at its record -
    so no submodule provides the path, rather than one not yet being checked out (which the dependency
    check reports, with its own repair). Such a remapping resolves no import, misstates what the build
    reads, and names a nested path nothing declares. Returns one block listing each, or
    []."""
    dead = [
        remapping
        for remapping in remappings
        if not (repo_root / remapping_target(remapping)).exists()
        and all(
            at_record(directory, level) for directory, level in submodule_levels(repo_root, remapping_target(remapping))
        )
    ]
    if not dead:
        return []
    lines = ["These remappings point to folders that do not exist, and no submodule provides them:"]
    lines.extend(f"  {remapping}" for remapping in dead)
    lines.append(
        "  Repair: remove each one from foundry.toml and from wake.toml (the two files list the same remappings)"
    )
    return ["\n".join(lines)]


def remapping_problems(foundry_remappings: list[str], wake_remappings: list[str]) -> list[str]:
    """Compare foundry.toml's remappings (foundry context prefixes stripped, since Wake doesn't
    support them) against wake.toml's. Returns problem lines, or [] when they are consistent."""
    normalized_foundry = [strip_context_prefix(r) for r in foundry_remappings]
    if normalized_foundry == wake_remappings:
        return []

    foundry_only = [item for item in normalized_foundry if item not in wake_remappings]
    wake_only = [item for item in wake_remappings if item not in normalized_foundry]

    # A wake entry that still carries foundry's context syntax (`context:prefix=target`) is the common
    # mistake (copying foundry's remapping verbatim): Wake doesn't support contexts, so it needs the
    # bare form. If stripping the context yields an entry foundry has, report that specifically rather
    # than as an opaque two-sided diff.
    mismatch_details: list[str] = []
    for entry in list(wake_only):
        bare = strip_context_prefix(entry)
        if bare != entry and bare in foundry_only:
            mismatch_details.append(
                f"wake.toml has `{entry}`. Wake does not support forge's context remappings (the part "
                f"before `:`). Use `{bare}` instead."
            )
            wake_only.remove(entry)
            foundry_only.remove(bare)

    if foundry_only:
        mismatch_details.append("Entries only in foundry.toml:\n  " + "\n  ".join(foundry_only))
    if wake_only:
        mismatch_details.append("Entries only in wake.toml:\n  " + "\n  ".join(wake_only))

    if not mismatch_details:
        for index, pair in enumerate(zip(normalized_foundry, wake_remappings)):
            if pair[0] != pair[1]:
                mismatch_details.append(
                    f"The lists are in a different order. At position {index}, foundry.toml has {pair[0]!r} "
                    f"and wake.toml has {pair[1]!r}."
                )
                break
        if len(normalized_foundry) != len(wake_remappings):
            mismatch_details.append(
                f"The lists have different lengths: {len(normalized_foundry)} in foundry.toml, "
                f"{len(wake_remappings)} in wake.toml."
            )

    if not mismatch_details:
        mismatch_details.append("The lists are different, but doctor cannot say where.")

    return ["The remappings in foundry.toml and wake.toml are different:\n" + "\n".join(mismatch_details)]


def forge_source_directories(repo_root: Path) -> tuple[str, ...]:
    """The directories forge builds every Solidity file in - source, test and script - as `forge config`
    resolves them, relative to the repo root."""
    config = forge_config(repo_root)
    return tuple(config[key] for key in ("src", "test", "script"))


def forge_setting_findings(
    repo_root: Path, section: str | None, key: str, wanted: Any, consequence: str, repair: str
) -> list[str]:
    """One finding when forge does not resolve the setting `key` to `wanted` - in the table `section` of
    foundry.toml, or in the profile when `section` is None. Read from `forge config` rather than foundry.toml,
    because an environment variable or the active profile overrides the file, and forge builds and tests with
    what it resolves. A key forge does not report is a finding too: the question is then unanswered, and a
    pass would say it was looked at. `consequence` is what the setting's other value does, as the finding
    states it; `repair` is the change to foundry.toml. Returns [] when forge resolves the setting to
    `wanted`."""
    resolved = forge_config(repo_root)
    settings: dict[str, Any] = resolved if section is None else resolved.get(section, {})
    name = key if section is None else f"{section}.{key}"
    if key in settings and settings[key] == wanted:
        return []
    found = (
        f"forge config gives {name} = {json.dumps(settings[key])}, so {consequence}"
        if key in settings
        else f"forge config does not give {name}, so doctor cannot tell whether {consequence}"
    )
    return [
        f"{found}\n  Repair: {repair}. If foundry.toml already says so, an environment variable changes it:"
        " FOUNDRY_PROFILE, or another FOUNDRY_* variable."
    ]


def remapping_detection_problems(repo_root: Path) -> list[str]:
    """Whether forge adds remappings of its own. Unless `auto_detect_remappings` is false, forge derives
    remappings from the library directories it finds - nested ones inside dependencies included - and uses
    them beside the ones foundry.toml writes. Returns one finding, or [] when forge resolves it to false."""
    return forge_setting_findings(
        repo_root,
        None,
        "auto_detect_remappings",
        False,
        "forge adds remappings of its own",
        "set auto_detect_remappings = false in [profile.default] in foundry.toml",
    )


def bare_remapping_problems(foundry_remappings: list[str], wake_remappings: list[str]) -> list[str]:
    """Each remapping foundry.toml or wake.toml lists that gives a bare `src/`, `script/` or `test/` path, with a
    context in front of it or without. A file that imports through one names a different file in each repository
    that compiles it: its own repository's when that builds alone, the consumer's when another repository builds
    it. Read from the files, because `forge config` leaves a bare remapping out of what it reports. Returns one
    finding listing them, each with its file, or [] when there is none."""
    bare = [
        f"{file}: {remapping}"
        for file, remappings in (("foundry.toml", foundry_remappings), ("wake.toml", wake_remappings))
        for remapping in remappings
        if strip_context_prefix(remapping).partition("=")[0] in ("src/", "script/", "test/")
    ]
    if not bare:
        return []
    lines = ["These remappings give a bare path:"]
    lines.extend(f"  {remapping}" for remapping in bare)
    lines.append(
        "  Repair: remove each one from the file that lists it, and import through the prefix of the repository "
        "the imported file is in"
    )
    return ["\n".join(lines)]


def block_gas_limit_problems(repo_root: Path) -> list[str]:
    """Whether a script's simulation keeps the block gas limit check. `disable_block_gas_limit` in
    foundry.toml reaches every forge run, `forge script` included, whose simulation then no longer checks
    that each transaction fits a block before it is sent. The test runs, which need the lift - one call
    running a whole deploy or upgrade exceeds a forked block's gas limit - ask for it on their command line
    (forge_test_runs), where no script sees it. Returns one finding, or [] when forge resolves it to
    false."""
    return forge_setting_findings(
        repo_root,
        None,
        "disable_block_gas_limit",
        False,
        "a script's simulation does not check that each transaction fits a block",
        "remove disable_block_gas_limit from foundry.toml",
    )


def deny_warnings_problems(repo_root: Path) -> list[str]:
    """Whether a build fails on a compiler warning. The test runs pass their own `--deny`
    (forge_test_runs), so foundry.toml's `deny` reaches only the builds they do not make: one made by
    hand, and the one a script makes before it runs, where a warning would otherwise pass unseen. Returns one
    finding, or [] when forge resolves it to "warnings"."""
    return forge_setting_findings(
        repo_root,
        None,
        "deny",
        "warnings",
        "a build made by hand, or for a script, passes with compiler warnings",
        'set deny = "warnings" in [profile.default] in foundry.toml',
    )


def _compiler_caps_for_every_file(root: Path) -> list[str]:
    """The compiler versions `forge config` at `root` allows every file: the `version` of each `compilation_restrictions`
    entry whose `paths` is `**/*.sol`, sorted."""
    return sorted(
        entry["version"]
        for entry in forge_config(root).get("compilation_restrictions", [])
        if entry.get("paths") == "**/*.sol" and entry.get("version")
    )


def compiler_cap_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """Whether the project caps the compiler for every file as its bao-base does. The pragmas alone do not decide the
    compiler: where no single version satisfies every file, forge splits a build and gives part of it the newest
    compiler installed. bao-base caps the compiler with a `compilation_restrictions` entry whose `paths` is
    `**/*.sol`, and its sources are tested with the version that cap allows. The project builds those sources too.
    Read from `forge config`, in the project and in `bao_base_root`, the bao-base it has. Returns one finding, or []
    when the two caps are the same."""
    if bao_base_root is None:
        return [
            "doctor finds no bao-base in this project, so it cannot tell which compiler bao-base's sources are tested with"
        ]
    wanted = _compiler_caps_for_every_file(bao_base_root)
    if not wanted and bao_base_root.resolve() == repo_root.resolve():
        return [
            "forge config gives no compiler cap for every file, so a build can give part of bao-base the newest "
            "compiler installed\n"
            "  Repair: in foundry.toml, after [profile.default]'s keys, add:\n"
            '    [[profile.default.compilation_restrictions]]\n    paths = "**/*.sol"\n'
            '    version = "<=" and the compiler version the tests run'
        ]
    if not wanted:
        where = bao_base_root.relative_to(repo_root)
        return [
            f"forge config in bao-base ({where}) gives no compiler cap for every file, so doctor cannot tell which "
            "compiler bao-base's sources are tested with\n"
            f"  Repair: move {where} to a bao-base commit whose foundry.toml caps the compiler for every file"
        ]
    caps = _compiler_caps_for_every_file(repo_root)
    if caps == wanted:
        return []
    found = (
        f"forge config caps the compiler for every file at {' and '.join(caps)}"
        if caps
        else "forge config gives no compiler cap for every file"
    )
    entries = "\n".join(
        f'    [[profile.default.compilation_restrictions]]\n    paths = "**/*.sol"\n    version = "{version}"'
        for version in wanted
    )
    return [
        f"{found}, where bao-base caps it at {' and '.join(wanted)}, so bao-base's sources are built with a compiler "
        "they were not tested with\n"
        f"  Repair: in foundry.toml, after [profile.default]'s keys, make the entry for every file bao-base's:\n{entries}\n"
        "  If foundry.toml already says so, FOUNDRY_PROFILE selects another profile."
    ]


def foundry_lock_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """A foundry.lock in the index or the working tree. forge writes one whenever it installs: on `forge
    install` and `forge update`, recording which branch or tag each dependency came from, and when build, test,
    coverage or script finds a dependency with nothing checked out in its folder, which it then installs with
    every nested submodule, unbidden. git, which moves the dependencies here, records versions in
    .gitmodules and in the commit this repository points to, and leaves the lock as it was - so a lock names
    versions the dependencies left, and forge reads it as current when told to (`--locked`). Presence is the
    finding, whatever the lock says; the removal depends on what git knows of it, and git dep's update follows,
    to put back any folder forge moved. Returns [] when there is none."""
    tracked = (
        subprocess.run(
            ["git", "ls-files", "--error-unmatch", "foundry.lock"], cwd=repo_root, capture_output=True, text=True
        ).returncode
        == 0
    )
    present = (repo_root / "foundry.lock").is_file()
    here = here or Here(repo_root, repo_root)
    update = here.dep(repo_root, "update")
    if tracked and present:
        return [f"git tracks foundry.lock\n  Repair: {here.git(repo_root)} rm foundry.lock, then {update}"]
    if tracked:
        return [
            "git tracks foundry.lock, and the working tree does not have it, so the next checkout brings it back\n"
            f"  Repair: {here.git(repo_root)} rm foundry.lock (this records the deletion), then {update}"
        ]
    if present:
        return [
            "foundry.lock is in the working tree, and git does not track it\n"
            f"  Repair: rm {here.file('foundry.lock')}, then {update}"
        ]
    return []


# a forge-config comment, `// forge-config: <profile>.<key> = <value>`, in either comment form
_INLINE_CONFIG = re.compile(r"^\s*//+\s*forge-config:\s*(?P<setting>[\w-]+\.(?P<key>[\w.-]+?)\s*=\s*.*?)\s*$")
# the settings a test may set for itself: a property of the test, not the runs' to choose
_TEST_OWN_SETTINGS = ("allow_internal_expect_revert",)


def inline_config_problems(repo_root: Path) -> list[str]:
    """`forge-config:` comments in the source, test and script directories that set a fuzz or invariant
    parameter for one test. Such a line is applied last, for that test alone, over foundry.toml, the
    environment and the command line - verified on forge 1.8.7 for the environment and for a command-line
    flag - so it replaces what yarn test, gas and coverage chose: the fuzz seed and runs, and the invariant
    settings (forge_test_runs). A setting that is the test's own, allow_internal_expect_revert, is
    left alone. Returns one block listing each line, or [] when no test sets a run's parameter."""
    found: list[str] = []
    for directory in forge_source_directories(repo_root):
        for path in sorted((repo_root / directory).rglob("*.sol")):
            for number, line in enumerate(path.read_text().splitlines(), 1):
                matched = _INLINE_CONFIG.match(line)
                if matched and matched["key"] not in _TEST_OWN_SETTINGS:
                    found.append(f"{path.relative_to(repo_root).as_posix()}:{number}  {matched['setting']}")
    if not found:
        return []
    lines = ["These tests set a fuzz or invariant parameter for themselves, replacing what the run chose:"]
    lines.extend(f"  {entry}" for entry in found)
    lines.append("  Repair: delete each line. yarn test, gas and coverage set these for every test.")
    return ["\n".join(lines)]


# a fork cheatcode, or ForkBlockRegistry's wrapper over it, given the endpoint's name as a literal
_FORK_ENDPOINT = re.compile(r'\b(?:(?:createSelectFork|createFork)(?:AtTransaction)?|rpcUrl)\(\s*"(?P<name>[^"]*)"')
# bao-base's fork helpers that name an endpoint, compiled into a project's tests and checks, by their paths inside
# bao-base: BaoForkTest.forkMainnetWithBaoFactory names its own, and NodeCheck its reference block's
_INHERITED_FORK_HELPERS = (PurePath("test/BaoForkTest.sol"), PurePath("script/snap/NodeCheck.sol"))
# the most blocks and transactions a repo adds to the fork-block registry before doctor complains: each is a cache of
# its own, fetched from the provider on every machine's first run, and a burst of requests from every suite forking at it
_FORK_POSITIONS_LIMIT = 8
# an entry of the fork-block registry, as a repo's blocks contract writes each one: ForkBlock("<name>", ...)
_FORK_BLOCK_ENTRY = re.compile(r'\bForkBlock\(\s*"')
# a fork taken by the cheatcode, at a block the registry need not hold
_FORK_CHEATCODE = re.compile(r"\b(?P<call>_?vm\.(?:createSelectFork|createFork|rollFork))\s*\(")


def _inherited_fork_helpers(bao_base_root: Path | None) -> list[Path]:
    """bao-base's fork helpers in the bao-base the project has. None from a project with no bao-base, and none from
    a bao-base folder that does not hold them: one not checked out, which the submodule check reports."""
    if bao_base_root is None:
        return []
    return [bao_base_root / helper for helper in _INHERITED_FORK_HELPERS if (bao_base_root / helper).is_file()]


def fork_endpoint_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """Forks naming an endpoint that `forge config`'s [rpc_endpoints] does not have. A test or script names the
    endpoint of a fork it creates by an entry's alias - the form that gives the fork that entry's retries, where
    the URL `vm.rpcUrl` returns keeps them only when every entry at that URL agrees
    (tests/toolchain/test_forge_fork_retry_settings.py) - and forge fails the test at the fork's creation when no
    entry has the alias. The aliases are read where they
    are named: the source, test and script directories, and the fork helpers a project's tests inherit from
    `bao_base_root`, the bao-base it has. A literal URL names no entry and is left alone. Returns one block
    listing each line, or [] when every alias named has an entry."""
    entries = forge_config(repo_root).get("rpc_endpoints", {})
    root = repo_root.resolve()
    files: dict[Path, None] = {}
    for directory in forge_source_directories(repo_root):
        for path in sorted((repo_root / directory).rglob("*.sol")):
            files.setdefault(path.resolve())
    for helper in _inherited_fork_helpers(bao_base_root):
        files.setdefault(helper.resolve())
    found: list[str] = []
    for path in files:
        shown = path.relative_to(root).as_posix() if path.is_relative_to(root) else path.as_posix()
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for matched in _FORK_ENDPOINT.finditer(line):
                if "://" not in matched["name"] and matched["name"] not in entries:
                    found.append(f'{shown}:{number}  "{matched["name"]}"')
    if not found:
        return []
    lines = ["These forks name an endpoint that foundry.toml's [rpc_endpoints] does not have:"]
    lines.extend(f"  {entry}" for entry in found)
    lines.append("  Repair: add an entry for each alias to [rpc_endpoints] in foundry.toml, or name one that is there.")
    return ["\n".join(lines)]


def fork_cheatcode_problems(repo_root: Path) -> list[str]:
    """Forks taken by a cheatcode in the test directory forge resolves: `vm.createSelectFork`, `vm.createFork` and
    `vm.rollFork`, `_vm.` included. A fork in test code goes through ForkBlockRegistry's createFork or
    createSelectFork, which take it at a block or transaction the repo's fork-block registry holds and refuse any
    other; the cheatcode takes it at any block, registered or not. script/ is not read: the registry's wrappers end in
    the cheatcode there, and a script and the checks of its deploy and batch, NodeCheck's forks of the node among
    them, meet the chain's head, or a capture's block, by the cheatcode. Returns one block listing each line, or []
    when every fork in the test directory goes through the registry."""
    found: list[str] = []
    directory = repo_root / forge_config(repo_root)["test"]
    for path in sorted(directory.rglob("*.sol")):
        shown = path.relative_to(repo_root).as_posix()
        for number, line in enumerate(path.read_text().splitlines(), 1):
            for matched in _FORK_CHEATCODE.finditer(line):
                found.append(f"{shown}:{number}  {matched['call']}")
    if not found:
        return []
    lines = ["These tests fork by a cheatcode, at a block the fork-block registry need not hold:"]
    lines.extend(f"  {entry}" for entry in found)
    lines.append(
        "  Repair: take the fork through ForkBlockRegistry's createFork or createSelectFork, at a registered block or "
        "transaction; in place of rollFork, a second fork at a registered block."
    )
    return ["\n".join(lines)]


def fork_blocks_count_problems(repo_root: Path) -> list[str]:
    """The blocks and transactions a repo adds to the fork-block registry, at most 8: each is a cache of its own,
    fetched from the provider on every machine's first run, and a burst of requests from every suite forking at it.
    A repo adds one with each `ForkBlock("<name>", ...)` entry its blocks contract writes, in the Solidity under
    forge's script directory, comment lines aside. The entries a repo's registry takes from its parent's are the
    parent's to count. Returns one problem naming each file and its entries, or [] when the repo adds at most 8."""
    directory = repo_root / forge_config(repo_root)["script"]
    added: dict[str, int] = {}
    for path in sorted(directory.rglob("*.sol")):
        code = [line for line in path.read_text().splitlines() if not line.lstrip().startswith(("//", "*", "/*"))]
        entries = sum(len(_FORK_BLOCK_ENTRY.findall(line)) for line in code)
        if entries:
            added[path.relative_to(repo_root).as_posix()] = entries
    count = sum(added.values())
    if count <= _FORK_POSITIONS_LIMIT:
        return []
    files = ", ".join(f"{name} ({entries})" for name, entries in added.items())
    return [
        f"The repo adds {count} blocks and transactions to the fork-block registry, in {files}; doctor's limit is "
        f"{_FORK_POSITIONS_LIMIT}. Each is a cache of its own and a burst of requests from every suite forking at it.\n"
        f"  Repair: fork at a block already registered where the block does not matter, and drop the entries no test "
        f"names."
    ]


def wake_scope_problems(repo_root: Path) -> list[str]:
    """Solidity files wake compiles that forge does not build. Wake compiles every `*.sol` in the project
    that `compiler.solc.exclude_paths` does not cover, found by a recursive glob: directories and files
    whose names start with a dot are skipped, symlinked directories are followed, and an exclusion covers
    whole path components, so `lib` covers lib/ and not library/. Forge builds its source, test and script
    directories and what they import. Excluding a path never hides code forge builds, because wake still
    compiles an excluded file that a compiled one imports.

    Each finding names the path to exclude: the shallowest one holding none of forge's directories, so
    the file itself when it sits directly beside one. A wake.toml whose exclusions cannot be read is this
    check's finding, the key's absence included: wake then applies a built-in default that is wake's to
    change. Returns one block listing each path with the number of files under it; [] when wake compiles
    only what forge builds."""
    wake_path = repo_root / "wake.toml"
    if not wake_path.is_file():
        return [f"{wake_path} is missing, so doctor cannot tell which files wake compiles."]
    exclude_paths = load_toml(wake_path).get("compiler", {}).get("solc", {}).get("exclude_paths")
    if exclude_paths is None:
        return ["wake.toml does not set compiler.solc.exclude_paths, so doctor cannot tell which files wake compiles."]
    if not isinstance(exclude_paths, list) or not all(isinstance(path, str) for path in cast(list[Any], exclude_paths)):
        return [
            f"compiler.solc.exclude_paths in wake.toml is {exclude_paths!r}, not a list of paths, so doctor "
            f"cannot tell which files wake compiles."
        ]

    # wake resolves each exclusion and compares the paths its glob finds, unresolved, against them
    excluded = [(repo_root / path).resolve() for path in cast(list[str], exclude_paths)]
    directories = forge_source_directories(repo_root)
    built = [repo_root / directory for directory in directories]
    unbuilt: Counter[PurePath] = Counter()
    for directory, subdirectories, files in os.walk(repo_root, followlinks=True):
        here = Path(directory)
        subdirectories[:] = [
            name
            for name in subdirectories
            if not name.startswith(".") and not any((here / name).is_relative_to(path) for path in excluded + built)
        ]
        for name in files:
            if name.startswith(".") or not name.endswith(".sol"):
                continue
            if any((here / name).is_relative_to(path) for path in excluded + built):
                continue
            parts = (here / name).relative_to(repo_root).parts
            unbuilt[
                next(
                    PurePath(*parts[:depth])
                    for depth in range(1, len(parts) + 1)
                    if not any(path.is_relative_to(repo_root.joinpath(*parts[:depth])) for path in built)
                )
            ] += 1
    if not unbuilt:
        return []

    lines = ["wake compiles these Solidity files, but forge does not build them:"]
    lines += columns.rows(
        [[path.as_posix(), f"{count} file{'' if count == 1 else 's'}"] for path, count in sorted(unbuilt.items())],
        indent="  ",
    )
    lines.append(
        "  Repair: add each path above to compiler.solc.exclude_paths in wake.toml. If the code should be "
        f"built, move it under {', '.join(directories[:-1])} or {directories[-1]} instead."
    )
    return ["\n".join(lines)]


def submodule_url_drift_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """`submodule_url_drift` formatted as a problem block. Returns [] when URLs agree."""
    drift = submodule_url_drift(repo_root)
    if not drift:
        return []
    lines = ["These submodules have a different URL in the repository's config than in .gitmodules:"]
    for display, gitmodules_url, gitconfig_url in drift:
        lines.append(f"  {display}")
        lines.append(f"    the repository's config: {gitconfig_url}")
        lines.append(f"    .gitmodules:             {gitmodules_url}")
    sync = f"{(here or Here(repo_root, repo_root)).git(repo_root)} submodule sync --recursive"
    lines.append(f"Repair: {sync} (this copies the URLs from .gitmodules to the repository's config)")
    return ["\n".join(lines)]


def tracked_but_ignored_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """Files the exclude rules match that git nonetheless tracks. Ignore rules apply only to untracked
    paths, so once a file is in the index the rule does nothing: edits keep appearing in `git status`
    and keep being committed, while the rule reads as a protection it is not providing. This is the
    state a file lands in whenever it was committed before the rule was written. Top-level repo only —
    recursing would report third-party submodules, whose tracking is not ours to change. Read-only:
    `git ls-files -i -c` lists the tracked paths the exclude rules match, and `git check-ignore` names
    the rule matching each — it needs `--no-index`, which is what makes it answer for tracked paths at
    all. Returns one block naming each file and its rule; [] when nothing tracked is ignored."""
    listing = subprocess.run(
        ["git", "ls-files", "-i", "-c", "--exclude-standard", "-z"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    paths = [path for path in listing.stdout.split("\0") if path]
    if not paths:
        return []

    matches = subprocess.run(
        ["git", "check-ignore", "--no-index", "-v", "-z", "--stdin"],
        cwd=repo_root,
        input="\0".join(paths) + "\0",
        capture_output=True,
        text=True,
    )
    # `-v -z` emits four NUL-separated fields per match: source file, line number, pattern, pathname.
    fields = matches.stdout.split("\0")
    rule_for: dict[str, str] = {}
    for index in range(0, len(fields) - 3, 4):
        source, line_number, pattern, path = fields[index : index + 4]
        rule_for[path] = f"{source}:{line_number}  {pattern}"

    # Group by rule: one wildcard usually catches a whole set, and the decision (untrack the files, or
    # narrow the rule) is made per rule — so listing the rule once above its files is both shorter and
    # the shape the reader acts on.
    by_rule: dict[str, list[str]] = {}
    for path in paths:
        by_rule.setdefault(rule_for.get(path, "(no rule reported by git check-ignore)"), []).append(path)

    lines = [
        "git tracks these files, but an ignore rule matches them. The rule does nothing while git tracks the file:"
    ]
    for rule, matched in by_rule.items():
        lines.append(f"  {rule}")
        for path in matched:
            lines.append(f"    {path}")
    # Which side is wrong — the tracking or the rule — is intent the doctor cannot know, so offer both.
    in_project = (here or Here(repo_root, repo_root)).git(repo_root)
    lines.append(
        "  Repair: to stop git tracking them, run "
        f"`{in_project} ls-files -i -c --exclude-standard -z | xargs -0 {in_project} rm --cached`, then commit. "
        "Your copies stay "
        "on this computer. Other clones DELETE their copies when they pull that commit: the ignore rule does "
        "not keep them. To keep the files in the repository instead, change the ignore rule so it no longer "
        "matches them."
    )
    return ["\n".join(lines)]


# an upgrade annotation names a predecessor that validate compiles: a use of that file no import shows
_UPGRADE_REFERENCE = re.compile(r"@custom:(?:oz|bao)-upgrades-from\s+(\S+\.sol):")
# directories a tool builds by path: `run sizes` builds test/_sizes, the Python tests build test/fixtures
_TOOL_BUILT_DIRECTORIES = ("test/_sizes/", "test/fixtures/")
# one line of `forge tree --charset ascii`: four characters of indent per level below the first, a branch on
# every line below the top level, the source, then its version requirement when it has a pragma (and " (*)"
# on a file already expanded above, not needed here: its imports are read where it was expanded)
_TREE_LINE = re.compile(r"^(?P<indent>(?:\|   |    )*)(?P<branch>[|`]-- )?(?P<path>\S+\.(?:sol|vy|vyi))(?: .*)?$")


def unused_file_problems(repo_root: Path) -> list[str]:
    """Solidity files in the source, test and script directories that nothing reaches. Reached means
    used, transitively, by an entry point: a test (`*.t.sol`), a script (`*.s.sol`), or a file in a
    directory a tool builds by path. A file is used by the files that import it, and by any whose
    `@custom:oz-upgrades-from` / `@custom:bao-upgrades-from` names it. Reachability rather than "imported
    by nothing" lists a chain of unused files in one run, rather than one layer per removal.

    The imports are forge's own, from `forge tree`, already resolved through the remappings, without
    compiling: about 2 s on harbor. A build cache is no substitute, because under `deny = "warnings"`
    forge keeps none (foundry-rs/foundry#17202). `forge tree` does not validate sources — an import that
    does not resolve is left out rather than reported — which the build and the remapping check catch.
    Its top level lists every project source; that list must match the disk, since a source it omits
    would be judged on no data. A failure of `forge tree`, a line it prints that is not understood, or a
    disagreement with the disk is this check's finding: the import graph is then unknown. Returns one
    block listing each unused file; [] when every file is reached."""
    tree = subprocess.run(["forge", "tree", "--charset", "ascii"], cwd=repo_root, capture_output=True, text=True)
    if tree.returncode != 0:
        output = "\n".join(f"  {line}" for line in (tree.stdout + tree.stderr).strip().splitlines())
        return [f"forge tree failed, so doctor cannot tell which files are unused:\n{output}"]
    uses: dict[str, set[str]] = {}
    listed: set[str] = set()
    ancestors: list[str] = []  # the path at each depth above the current line
    for line in tree.stdout.splitlines():
        parsed = _TREE_LINE.match(line)
        depth = 0 if parsed is None or parsed["branch"] is None else len(parsed["indent"]) // 4 + 1
        if parsed is None or (parsed["branch"] is None and parsed["indent"]) or depth > len(ancestors):
            return [
                f"forge tree printed a line doctor does not understand, so doctor cannot tell which files are unused:\n  {line}"
            ]
        if depth == 0:
            listed.add(parsed["path"])
        else:
            uses.setdefault(ancestors[depth - 1], set()).add(parsed["path"])
        del ancestors[depth:]
        ancestors.append(parsed["path"])

    source_directories = tuple(f"{directory}/" for directory in forge_source_directories(repo_root))
    on_disk = {
        path.relative_to(repo_root).as_posix()
        for directory in source_directories
        for path in (repo_root / directory).rglob("*.sol")
    }
    in_tree = {path for path in listed if path.startswith(source_directories)}
    if on_disk != in_tree:
        lines = [
            "forge tree lists different source files from the ones on disk, so doctor cannot tell which files are unused:"
        ]
        lines += [f"  on disk but not in forge tree: {path}" for path in sorted(on_disk - in_tree)]
        lines += [f"  in forge tree but not on disk: {path}" for path in sorted(in_tree - on_disk)]
        return ["\n".join(lines)]

    own = sorted(on_disk)
    for path in own:
        uses.setdefault(path, set()).update(_UPGRADE_REFERENCE.findall((repo_root / path).read_text()))

    reached = {path for path in own if path.endswith((".t.sol", ".s.sol")) or path.startswith(_TOOL_BUILT_DIRECTORIES)}
    pending = list(reached)
    while pending:
        for used in uses.get(pending.pop(), ()):
            if used not in reached:
                reached.add(used)
                pending.append(used)
    unused = [path for path in own if path not in reached]
    if not unused:
        return []

    lines = ["No test, script, test/_sizes/ or test/fixtures/ file uses these, directly or through other files:"]
    for path in unused:
        # every user of an unused file is itself unused, else the file would have been reached
        users = [user for user in unused if path in uses[user]]
        lines.append(f"  {path}" + (f"  (used only by {', '.join(users)})" if users else ""))
    lines.append(
        "  Repair: first check that no other repository uses the file. A repository that depends on this one "
        "may import it, or use it from Python through wake's pytypes, and doctor cannot see either. Then "
        "delete the file, or move it to deprecated/<its path> and record what replaced it. The owner of the "
        "code decides which. A file that only other files in this list use goes with them."
    )
    return ["\n".join(lines)]


# The editor setting that gives Even Better TOML bao-base's taplo rules: an approved file keeps an entry a line
TOML_RULES = "evenBetterToml.rules"

# The editor setting that names the Python environment the editor reads: bao-base's, where bao-base's scripts run
INTERPRETER = "python.defaultInterpreterPath"

# How `INTERPRETER` starts: VS Code's variable for the folder it has open. VS Code's Python Environments extension reads
# the setting for the folder and once more for no folder. For no folder it skips a path holding this variable, and
# shows an error for a relative path without it.
WORKSPACE_FOLDER = "${workspaceFolder}/"


def _setting_paths(root: Path, key: str, value: str | list[str]) -> list[str]:
    """The absolute paths an editor setting gives, each read from `root`. `ruff.path` lists paths, each followed through
    every symlink, to the ruff that runs. `INTERPRETER` is one environment's python, a link to the uv Python that every
    environment on the computer shares: only its folders are followed, so one environment's python does not pass for
    another's. Its `WORKSPACE_FOLDER` is `root`."""
    if key == INTERPRETER:
        assert isinstance(value, str), f"{INTERPRETER} is one path, not {value!r}"
        path = root / value.removeprefix(WORKSPACE_FOLDER)
        return [str(path.parent.resolve() / path.name)]
    return [str((root / entry).resolve()) for entry in value]


def vscode_settings_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """Check .vscode/settings.json wires the editor to bao-base's Python environment, shared ruff and taplo rules,
    matching bao-base's own canonical settings. ruff.path and `INTERPRETER` are per-workspace paths (a consumer's under
    `lib/bao-base/` vs bao-base's own) that must lead to the same file; the [python] block, the other checked ruff.*
    settings (e.g. ruff.configuration) and `TOML_RULES` are shared literals matched verbatim. The .vscode/settings.json
    of `bao_base_root`, the bao-base the project has, is the source of truth: run inside bao-base the two are one file,
    so it compares against itself and passes. Returns the mismatches, or [] when the settings are present and agree."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there are no bao-base editor "
            "settings to compare its settings with."
        ]
    canonical_file = bao_base_root / ".vscode" / "settings.json"
    repo_file = repo_root / ".vscode" / "settings.json"

    if not canonical_file.is_file():
        return [f"bao-base has no {canonical_file} to compare against."]
    if not repo_file.is_file():
        return [f"{repo_file} is missing. The editor needs it to use bao-base's ruff."]

    try:
        repo = json5.loads(repo_file.read_text())
    except ValueError as exc:
        return [str(unreadable(str(repo_file), "JSON5", exc))]
    canonical = json5.loads(canonical_file.read_text())

    absent: list[str] = []
    if "[python]" not in repo:
        absent.append('"[python]" block')
    if not any(key.startswith("ruff.") for key in repo):
        absent.append('"ruff.*" settings')
    if absent:
        return [f"{repo_file} is missing " + " and ".join(absent) + "."]

    problems: list[str] = []
    if repo.get("[python]") != canonical.get("[python]"):
        problems.append(f'"[python]" is {repo.get("[python]")!r}, but bao-base has {canonical.get("[python]")!r}')

    # ruff.path and the interpreter are per-workspace paths, so compare the absolute paths they lead to (a consumer
    # reaches bao-base's through lib/bao-base/); the other checked ruff.* keys and the taplo rules are shared literals,
    # compared verbatim.
    path_keys = ("ruff.path", INTERPRETER)
    checked = [name for name in canonical if name.startswith("ruff.") or name in (TOML_RULES, INTERPRETER)]
    for key in sorted(checked):
        canonical_value = canonical.get(key)
        repo_value = repo.get(key)
        if repo_value is None:
            problems.append(f'"{key}" is not set, but bao-base has {canonical_value!r}')
        elif key in path_keys:
            canonical_paths = _setting_paths(bao_base_root, key, canonical_value)
            repo_paths = _setting_paths(repo_root, key, repo_value)
            if repo_paths != canonical_paths:
                problems.append(
                    f'"{key}" is {repo_value!r}, which leads to {repo_paths}. bao-base has '
                    f"{canonical_value!r}, which leads to {canonical_paths}"
                )
            if key == INTERPRETER and not repo_value.startswith(WORKSPACE_FOLDER):
                problems.append(f'"{key}" is {repo_value!r}, which does not start with {WORKSPACE_FOLDER!r}')
        elif repo_value != canonical_value:
            problems.append(f'"{key}" is {repo_value!r}, but bao-base has {canonical_value!r}')

    return problems


def ruff_settings_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """Check this repository's ruff settings extend those of `bao_base_root`, the bao-base it has, so ruff - in the
    editor and on the command line - checks and formats by bao-base's rules and stays out of lib. ruff reads the
    first of .ruff.toml, ruff.toml and a pyproject.toml holding [tool.ruff] in a folder, so that is the one
    checked. `extend` is compared RESOLVED, as `ruff.path` is: a consumer reaches bao-base through lib/bao-base/.
    Inside bao-base the shared settings are the repository's own, so there is nothing to extend. Returns the
    problem, or [] when the settings extend bao-base's."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there are no bao-base ruff settings "
            "for its settings to extend."
        ]
    bao_base = bao_base_root.resolve()
    shared = bao_base / "pyproject.toml"
    root = repo_root.resolve()
    if root == bao_base:
        return []
    wanted = f'extend = "{_declared_folder(root, bao_base)}/pyproject.toml"'

    settings: dict[str, Any] | None = None
    where = ""
    for name in (".ruff.toml", "ruff.toml"):
        if (root / name).is_file():
            settings, where = load_toml(root / name), name
            break
    else:
        pyproject = root / "pyproject.toml"
        settings = load_toml(pyproject).get("tool", {}).get("ruff") if pyproject.is_file() else None
        where = "[tool.ruff] in pyproject.toml"
    if settings is None:
        return [
            "This repository has no ruff settings: no .ruff.toml, no ruff.toml and no [tool.ruff] in pyproject.toml.\n"
            f"  Repair: add [tool.ruff] to pyproject.toml, with {wanted}"
        ]
    extend = settings.get("extend")
    if extend is None:
        return [f"{where} does not extend bao-base's ruff settings.\n  Repair: add {wanted} to {where}"]
    leads_to = (root / extend).resolve()
    if leads_to != shared:
        return [
            f'{where} extends "{extend}", which leads to {leads_to}, not to bao-base\'s {shared}.\n'
            f"  Repair: set {wanted} in {where}"
        ]
    return []


def _declared_folder(root: Path, bao_base: Path) -> str:
    """bao-base's folder as the repository at `root` names it: the path its .gitmodules declares for the folder that
    is `bao_base`, so a repair names the folder every clone has. Both paths are resolved. A folder no entry declares is
    named by its path from `root`."""
    return next(
        (entry.path for entry in declared_submodules(root) if (root / entry.path).resolve() == bao_base),
        os.path.relpath(bao_base, root),
    )


def _bao_base_link_problems(
    repo_root: Path, bao_base_root: Path, link: str, target: str, lost: str, here: Here
) -> list[str]:
    """Check `link`, a path in this repository, links to `target`, a path in `bao_base_root`, the bao-base this
    repository has, and git tracks it as a link. The link's text is judged, not where it leads: the text is what git
    commits, and an absolute link leads there on one computer only. `lost` says what the repository lacks without the
    link. bao-base itself needs no link. Returns the problem with its repair, or [] when git tracks the link."""
    bao_base = bao_base_root.resolve()
    root = repo_root.resolve()
    if root == bao_base:
        return []
    folder = _declared_folder(root, bao_base)
    if not (bao_base / target).exists():
        return [f"{folder} has no {target} for {link} to link to."]

    path = repo_root / link
    parent = os.path.dirname(link)
    # The link's text, read from the folder that holds the link
    wanted = os.path.relpath(os.path.join(folder, target), parent or ".")
    shown = here.file(link)
    add = f"{here.git(repo_root)} add {link}"
    if not path.is_symlink() and not path.exists():
        made = f"mkdir -p {here.file(parent)} && " if parent else ""
        return [f"There is no {link}, so {lost}.\n  Repair: {made}ln -s {wanted} {shown} && {add}"]
    if not path.is_symlink():
        kind = "folder" if path.is_dir() else "file"
        return [
            f"{link} is a {kind}, not a link, so it does not change with bao-base's {target}.\n"
            f"  Repair: rm -r {shown} && ln -s {wanted} {shown} && {add}"
        ]
    text = os.readlink(path)
    if text != wanted:
        return [f"{link} links to {text}, not to {wanted}.\n  Repair: ln -sfn {wanted} {shown} && {add}"]

    staged = subprocess.run(
        ["git", "ls-files", "--stage", "--", link], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout
    # git's mode for a link is 120000; a tracked folder in its place is listed by the paths beneath it
    if not any(line.startswith("120000 ") and line.endswith(f"\t{link}") for line in staged.splitlines()):
        return [f"git does not track {link}, so no other clone has it.\n  Repair: {add}"]
    return []


# The link that gives a project's files bao-base's rules for Claude Code, as the project names it
CLAUDE_RULES_LINK = ".claude/rules/bao-base"


def claude_rules_link_problems(repo_root: Path, bao_base_root: Path | None, here: Here | None = None) -> list[str]:
    """Check `CLAUDE_RULES_LINK` links to the .claude/rules folder of `bao_base_root`, the bao-base this repository
    has, as _bao_base_link_problems judges a link. Claude Code measures a rule's `paths` from the folder that holds the
    rule's .claude folder, so bao-base's rules match this repository's files only through a link in this repository's
    own .claude/rules. Inside bao-base the rules are the repository's own. Returns the problem with its repair, or []
    when git tracks the link."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there are no bao-base rules for "
            f"{CLAUDE_RULES_LINK} to link to."
        ]
    return _bao_base_link_problems(
        repo_root,
        bao_base_root,
        CLAUDE_RULES_LINK,
        ".claude/rules",
        "Claude Code gives this repository's files none of bao-base's rules",
        here or Here(repo_root, repo_root),
    )


_CLAUDE_LOCAL_SETTINGS = ".claude/settings.local.json"

# CLAUDE.md *requires* committing to the plan repo after every plan update, so a rule reaching it is
# the documented working mode rather than an over-grant. Hardcoded rather than left to an ignore
# file: a check that flags its own instructions is one a developer switches off wholesale, and then
# it catches nothing at all.
_CLAUDE_PERMITTED_OUTSIDE_PATHS = (Path.home() / ".claude" / "plans",)

# Commands that change state outside the working tree, or reach the network. A wildcard on one of
# these grants far more than any single task needs; name them explicitly rather than guessing at
# "dangerous", so the check stays predictable and argues its case when it fires.
_STATE_CHANGING_COMMANDS = ("chmod", "chown", "rm", "mv", "dd", "curl", "wget", "sudo", "git push")


def claude_local_settings_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """`.claude/settings.local.json` is a per-machine override, so it must be untracked AND ignored.
    Committing it publishes one developer's permission grants to everyone and turns them into source
    that outlives the session that needed them. Both halves are checked because each alone is
    insufficient: untracking without ignoring lets the next `git add .` bring it back, and ignoring a
    file already in the index does nothing to it. Returns [] when the file is absent, or present and
    both untracked and ignored."""
    path = repo_root / _CLAUDE_LOCAL_SETTINGS
    problems: list[str] = []

    tracked = (
        subprocess.run(
            ["git", "ls-files", "--error-unmatch", _CLAUDE_LOCAL_SETTINGS],
            cwd=repo_root,
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )
    if tracked:
        problems.append(
            f"git tracks {_CLAUDE_LOCAL_SETTINGS}. It holds this computer's own settings, so it should not "
            f"be in the repository.\n"
            f"  Repair: {(here or Here(repo_root, repo_root)).git(repo_root)} rm --cached {_CLAUDE_LOCAL_SETTINGS}  "
            "(this removes the file from the repository "
            f"and keeps your copy)"
        )

    if path.is_file():
        # The rule has to live in a .gitignore INSIDE the repo, because that is the only kind that
        # travels with a clone. A personal ~/.gitignore_global covers the author's machine and
        # nobody else's, so `git check-ignore` alone would report the repo protected while every
        # teammate can still commit the file — which is how one gets committed in the first place.
        rule = _last_ignore_rules(repo_root, [_CLAUDE_LOCAL_SETTINGS]).get(_CLAUDE_LOCAL_SETTINGS)
        if not _ignores_in_every_clone(repo_root, rule):
            matched_only_by = (
                f" The last rule that matches it, `{rule[1]}` in {rule[0]}, does not ignore it in every clone."
                if rule
                else ""
            )
            problems.append(
                f"{_CLAUDE_LOCAL_SETTINGS} exists, but no ignore rule in this repository matches it."
                f"{matched_only_by} So anyone who clones the repository can commit the file by mistake.\n"
                f"  Repair: echo '{_CLAUDE_LOCAL_SETTINGS}' >> {(here or Here(repo_root, repo_root)).file('.gitignore')}"
            )

    return problems


def _last_ignore_rules(repo_root: Path, paths: Sequence[str]) -> dict[str, tuple[str, str]]:
    """The last ignore rule each of `paths` matches, as the file it is in and its pattern, whether git tracks the path
    or not: `--no-index` keeps a check of the rules apart from a check of the tracking. A path no rule matches is left
    out; a pattern that starts `!` takes its path back out of the ignored set."""
    matched = subprocess.run(
        ["git", "check-ignore", "--no-index", "-v", "-z", "--stdin"],
        cwd=repo_root,
        input="".join(f"{path}\0" for path in paths),
        capture_output=True,
        text=True,
    )
    # 0: a path matched a rule; 1: none did; any other status is git failing
    if matched.returncode not in (0, 1):
        raise subprocess.CalledProcessError(matched.returncode, matched.args, matched.stdout, matched.stderr)
    # `-v -z` emits four NUL-separated fields per match: source file, line number, pattern, pathname.
    fields = matched.stdout.split("\0")
    return {fields[index + 3]: (fields[index], fields[index + 2]) for index in range(0, len(fields) - 3, 4)}


def _ignores_in_every_clone(repo_root: Path, rule: tuple[str, str] | None) -> bool:
    """Whether `rule`, a file and a pattern from `_last_ignore_rules`, ignores its path in every clone of `repo_root`:
    a pattern that does not start `!`, in an ignore file of the repository's working tree. A personal excludes file and
    the git folder's `info/exclude` cover one computer: every other clone can still commit the file."""
    if rule is None:
        return False
    source, pattern = rule
    root = repo_root.resolve()
    where = (repo_root / source).resolve()
    return not pattern.startswith("!") and where.is_relative_to(root) and where.relative_to(root).parts[0] != ".git"


def received_file_ignore_problems(repo_root: Path, here: Here | None = None) -> list[str]:
    """The received file beside each approved file git tracks or would add (`check_approval.received_path`) that no
    rule of the repository ignores. A check's run leaves its received file whenever the run differs from the approved
    file, so every clone must ignore it. A received file git tracks under such a rule is `tracked_but_ignored_problems`'
    finding. Returns one block naming each; [] when each is ignored."""
    listing = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", "*.approved.*"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    received = [check_approval.received_path(Path(path)).as_posix() for path in listing.stdout.split("\0") if path]
    rules = _last_ignore_rules(repo_root, received)
    unignored = [path for path in received if not _ignores_in_every_clone(repo_root, rules.get(path))]
    if not unignored:
        return []
    lines = [
        "A check's run leaves a received file beside its approved file whenever the two differ. No rule of this "
        "repository ignores these:"
    ]
    lines.extend(f"  {path}" for path in unignored)
    lines.append(f"  Repair: echo '*.received.*' >> {(here or Here(repo_root, repo_root)).file('.gitignore')}")
    return ["\n".join(lines)]


def _permission_rule_reasons(rule: str, repo_root: Path) -> list[str]:
    """Every reason `rule` grants more than work in this repository needs — a rule can fail on more
    than one count, and reporting only the first sends the reader round the loop again after they fix
    it. Scope and portability are independent: a path can be correctly scoped yet still spelled in a
    way that works on one machine only, so the plan-repo exemption suppresses the scope reason alone.
    Returns [] for an adequately scoped rule."""
    parsed = re.fullmatch(r"(\w+)\((.*)\)", rule, re.S)
    if not parsed:
        return []  # a bare tool grant (e.g. `WebSearch`) carries no path or command to over-scope
    tool, argument = parsed.group(1), parsed.group(2)
    reasons: list[str] = []

    if tool in ("Read", "Edit", "Write"):
        # Claude writes an absolute path as `//abs/path`; anything relative is repo-scoped already.
        if not argument.startswith(("//", "/", "~")):
            return []
        # The fixed prefix, before any wildcard. `~` must stay leading for expanduser() to expand it,
        # so only the `//abs/path` form gets its single leading slash restored.
        normalised = argument if argument.startswith("~") else "/" + argument.lstrip("/")
        target = Path(re.split(r"[*?]", normalised)[0]).expanduser()

        permitted = any(target.is_relative_to(allowed) for allowed in _CLAUDE_PERMITTED_OUTSIDE_PATHS)
        if not permitted and not target.is_relative_to(repo_root):
            reasons.append(
                f"reaches {target}, which is outside this repository. Work in this repository does not "
                f"need it, and the rule applies to every future session."
            )
        # A literal /home/<user>/… names one machine and one account, so the file cannot be shared,
        # copied to another checkout, or used by anyone else. `~` is the portable spelling and
        # resolves to the same place. Independent of scope: it applies to permitted paths too.
        if not argument.startswith("~") and target.is_relative_to(Path.home()):
            portable = "~/" + str(target.relative_to(Path.home()))
            reasons.append(
                f"writes out the home folder in full, which exists only for one user on one computer. "
                f"Write it as `{portable}…` instead."
            )

    if tool == "Bash":
        if argument.rstrip().endswith(" *"):
            reasons.append(
                "ends in a space and `*`, so it matches any text after the command, including "
                "`&& rm -rf ~`. Limit the arguments, or name the exact command."
            )
        for command in _STATE_CHANGING_COMMANDS:
            if re.match(rf"^{re.escape(command)}\b.*[:\s]\*", argument):
                reasons.append(
                    f"uses `*` with `{command}`, which can change files outside the repository or use "
                    f"the network. Allow only the exact command you need."
                )

    return reasons


def claude_permission_scope_problems(repo_root: Path) -> list[str]:
    """Allow-rules in `.claude/settings.json` / `.claude/settings.local.json` that grant more than
    work in this repository needs. Four shapes are flagged: a path outside the repo, a path
    hardcoding `/home/<user>/…` where `~` would be portable, a Bash rule ending in ` *` (which
    matches any shell continuation), and a wildcard on a state-changing command. A rule failing on
    several counts reports all of them. Rules reaching the plan repo are exempt from the scope
    check — CLAUDE.md requires them — but not from the others. Returns [] when no settings file
    exists or every rule is adequately scoped."""
    problems: list[str] = []
    for name in ("settings.json", _CLAUDE_LOCAL_SETTINGS.rsplit("/", 1)[1]):
        settings_file = repo_root / ".claude" / name
        if not settings_file.is_file():
            continue
        # Only a TRACKED settings file is this repository's business. The reason to police these
        # grants is that they reach everyone who clones and outlive the session that needed them —
        # true of a file in the index, and of nothing else. Untracked, it is one developer's own
        # machine, and doctor reports on repositories. Checking it anyway would also set the two
        # `.claude` checks against each other: untracking is the fix its sibling asks for, and it
        # would leave this one red for good, which is how a check stops being read.
        tracked = (
            subprocess.run(
                ["git", "ls-files", "--error-unmatch", f".claude/{name}"],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,  # a non-zero return IS the answer: the file is untracked
            ).returncode
            == 0
        )
        if not tracked:
            continue
        try:
            settings = json5.loads(settings_file.read_text())
        except ValueError as exc:
            problems.append(str(unreadable(f".claude/{name}", "JSON", exc)))
            continue
        allow = settings.get("permissions", {}).get("allow", [])
        found = [
            f"{rule}\n" + "\n".join(f"    {reason}" for reason in reasons)
            for rule in allow
            if (reasons := _permission_rule_reasons(rule, repo_root))
        ]
        if found:
            problems.append(
                f".claude/{name}: {len(found)} of the {len(allow)} rules in permissions.allow give more access "
                f"than work in this repository needs:\n  " + "\n  ".join(found)
            )
    return problems


# Each tool is read through its documented interface: the file the tool itself reads for a pin, and otherwise a command.

# Each file a tool reads its version from, in the repository's top folder, with what a repository lacks without it:
# Node's version in .nvmrc, Python's in .python-version, uv's in uv.toml, and yarn's settings in .yarnrc.yml, whose
# yarnPath names yarn's release in .yarn/releases
TOOL_PIN_LINKS = {
    ".nvmrc": "nothing names the Node that nvm and CI install",
    ".python-version": "uv builds this repository's environments with any Python that requires-python allows",
    "uv.toml": "uv runs here at any version",
    ".yarnrc.yml": "yarn runs here with none of bao-base's settings, at whatever version the PATH finds",
    ".yarn/releases": "yarn does not start: the yarnPath of .yarnrc.yml names a release in it",
}


def tool_pin_link_problems(repo_root: Path, bao_base_root: Path | None, here: Here | None = None) -> list[str]:
    """Check each of `TOOL_PIN_LINKS` links to the same path in `bao_base_root`, the bao-base this repository has, as
    _bao_base_link_problems judges a link, so a tool's version moves in bao-base alone. Returns each problem with its
    repair, or [] when git tracks every link."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there are no bao-base pins for its "
            "tools' files to link to."
        ]
    here = here or Here(repo_root, repo_root)
    return [
        problem
        for link, lost in TOOL_PIN_LINKS.items()
        for problem in _bao_base_link_problems(repo_root, bao_base_root, link, link, lost, here)
    ]


def _asked(
    folder: Path, command: list[str], environment: dict[str, str] | None = None
) -> subprocess.CompletedProcess | None:
    """`command` run in `folder`, what it printed captured, or None where its program is not on the PATH."""
    if shutil.which(command[0]) is None:
        return None
    return subprocess.run(command, cwd=folder, capture_output=True, text=True, env=environment)


def node_version_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """The Node that runs in this repository, asked for its version, compared with the .nvmrc of `bao_base_root`, the
    bao-base it has, as nvm and setup-node read it. Returns the problem, or [] where it is bao-base's. A pin bao-base
    lacks is tool_pin_link_problems' to name."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there is no bao-base Node version to "
            "compare the Node that runs here with."
        ]
    nvmrc = bao_base_root / ".nvmrc"
    if not nvmrc.is_file():
        return []
    node = nvmrc.read_text().strip()
    running = _asked(repo_root, ["node", "--version"])
    repair = (
        "  Repair: yarn setup, or bao-base's bin/install-node, installs it with nvm; it runs in each terminal opened "
        "after, and here after nvm use"
    )
    if running is None:
        return [f"No node is on the PATH here, and bao-base's .nvmrc pins {node}.\n{repair}"]
    if running.returncode != 0:
        return [f"`node --version` exited {running.returncode} here: {running.stderr.strip()}"]
    version = running.stdout.strip().removeprefix("v")
    if version != node:
        return [f"Node {version} runs here, and bao-base's .nvmrc pins {node}.\n{repair}"]
    return []


def python_environment_problems(repo_root: Path, bao_base_root: Path | None) -> list[str]:
    """Each Python environment this repository works with, bao-base's and its own (uv_environment.projects), compared
    by uv with its lock and its Python pin: `uv sync --locked --check`, which changes nothing. Returns what uv said of
    each that differs, or [] when each matches."""
    if bao_base_root is None:
        return [
            "This repository is not bao-base and has no bao-base submodule, so there is no bao-base environment "
            "to check."
        ]
    uv = uv_environment.handed("uv sync --locked --check")
    # Without `VIRTUAL_ENV`: doctor runs in bao-base's environment, which `run` names there, and uv warns of an
    # environment that is not the project's
    environment = {name: value for name, value in os.environ.items() if name != "VIRTUAL_ENV"}
    problems: list[str] = []
    for project in uv_environment.projects(repo_root, bao_base_root):
        checked = subprocess.run(
            [uv, "sync", "--locked", "--check", "--project", str(project)],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env=environment,
        )
        if checked.returncode != 0:
            said = [f"    {line}" for line in checked.stdout.splitlines() + checked.stderr.splitlines() if line.strip()]
            problems.append(
                f"{project}: `uv sync --locked --check` exited {checked.returncode}:\n"
                + "\n".join(said)
                + "\n  Repair: yarn setup. Where uv says above that the lockfile needs to be updated, yarn lock first."
            )
    return problems


def immutable_install_problems(repo_root: Path) -> list[str]:
    """Whether `yarn install` here refuses to change yarn.lock, as yarn says: `yarn config get
    enableImmutableInstalls`. A repository with no package.json installs no node packages, and has nothing to check.
    Returns the problem, or [] when installs are immutable."""
    if not (repo_root / "package.json").is_file():
        return []
    asked = _asked(repo_root, ["yarn", "config", "get", "enableImmutableInstalls"])
    if asked is None:
        return [
            "No yarn is on the PATH here to ask whether yarn install can change yarn.lock.\n"
            "  Repair: bao-base's bin/install-node installs yarn's launcher, which starts the release .yarnrc.yml names"
        ]
    said = asked.stdout.strip()
    if asked.returncode != 0:
        return [
            f"`yarn config get enableImmutableInstalls` exited {asked.returncode} here: {(said + asked.stderr).strip()}"
        ]
    if said != "true":
        return [
            f"yarn install here can change yarn.lock: `yarn config get enableImmutableInstalls` says {said}.\n"
            "  Repair: yarn config set enableImmutableInstalls true"
        ]
    return []


def build_checks(
    repo_root: Path,
    foundry_remappings: list[str],
    wake_remappings: list[str],
    unused_files: bool,
    here: Here | None = None,
) -> list[Check]:
    """Every check doctor runs, in report order. Separate from `main` so the list is a value that can
    be asserted on: a check function that is written but never added here silently never runs, and
    reads as covered — which is exactly what happened to `tracked_but_ignored_problems`.

    Each check names what it verifies, why that matters, what a failure costs, and its problems; it
    passes when there are none. `why` and `cost` are read on the failing path, and `yarn doctor -v`
    puts `why` back on every check — see `checks.report`.

    The unused-file check runs only when `unused_files` asks for it (`yarn doctor --unused-files`): it
    sees uses within this repo only, so a file another repo imports, or Python reaches through wake's
    pytypes, is listed as unused, and a plain run would fail on files that are in use.

    The submodule traversal runs once and its findings are split, because it walks every submodule
    and runs git in each; calling it per check would double that to say the same things."""
    # What forge resolves, read once here. The remapping checks judge it, and the folder check names each
    # remapping that reads an empty folder. It decides nothing about which folders are judged.
    remappings: list[str] = forge_config(repo_root)["remappings"]
    # Where the commands the findings print are typed: in the project, unless `-C` named it from elsewhere.
    here = here or Here(repo_root, repo_root)
    version_problems, leftover_problems = submodule_problems(repo_root, remappings, here)
    # The bao-base this project has, for every check that compares the project with bao-base's files: with -C, the
    # project is another copy's, and its own bao-base can be another version at another path.
    bao_base_root = own_bao_base(repo_root)
    checks = [
        Check(
            "forge uses only the remappings in foundry.toml",
            "When auto_detect_remappings is on, forge adds remappings of its own. It makes them from the "
            "library folders it finds, including folders inside submodules. So an import can use a different "
            "library on each computer, depending on what is checked out there. Also, the wake check below "
            "compares only the remappings that foundry.toml lists",
            "a build can use a library version that this project did not choose, it can differ between "
            "computers, and wake checks a different program from the one forge builds",
            remapping_detection_problems(repo_root),
        ),
        Check(
            "no remapping gives a bare src/, script/ or test/ path",
            "A file that imports through a bare path names a different file in each repository that compiles it. "
            "Every import goes through a prefix that one repository owns, so it names the same file everywhere",
            "another repository that builds these sources gets two identities for one contract, or has to carry "
            "remappings for this repository's bare paths",
            bare_remapping_problems(foundry_remappings, wake_remappings),
        ),
        Check(
            "a script's simulation keeps the block gas limit check",
            "disable_block_gas_limit in foundry.toml reaches every forge run, forge script included. A script's "
            "simulation then no longer checks that each transaction fits a block. The test runs need the lift, "
            "one call running a whole deploy or upgrade exceeding a forked block's gas limit, and ask for it on "
            "their command line, where no script sees it",
            "a transaction too large for a block passes simulation and fails when it is sent",
            block_gas_limit_problems(repo_root),
        ),
        Check(
            "a build fails on a compiler warning",
            "yarn test passes --deny never to keep its build cache, and yarn gas passes --deny warnings and is the "
            "run that fails on one. foundry.toml's deny reaches the builds those runs do not make: forge build by "
            "hand, and the build a script makes before it runs",
            "a warning the gas run would fail on passes unseen in a build by hand or in a deploy",
            deny_warnings_problems(repo_root),
        ),
        Check(
            "the compiler cap is bao-base's",
            "The pragmas alone do not decide the compiler. Where no single version satisfies every file, forge splits "
            "a build and gives part of it the newest compiler installed. bao-base caps the compiler for every file, "
            "and its sources are tested with the version that cap allows. This project builds those sources too",
            "a build, a deploy's included, can compile part of the project, bao-base's sources among it, with a "
            "compiler nothing was tested with, and which compiler depends on the computer",
            compiler_cap_problems(repo_root, bao_base_root),
        ),
        Check(
            "wake.toml has the same remappings as foundry.toml",
            "wake must find each import in the same file as forge. Otherwise wake checks a different program "
            "from the one forge builds",
            "until they agree, any wake finding may be about code that is not built, or may miss code that is",
            remapping_problems(foundry_remappings, wake_remappings),
        ),
        Check(
            "every remapping points to a folder that exists",
            "A remapping to a folder that no submodule provides cannot work for any import. But it looks like "
            "something the build needs. No update checks the folder out, because no .gitmodules lists it",
            "people and tools believe the build uses code that does not exist, and the remapping stays to "
            "confuse the next person who reads it",
            remapping_target_problems(repo_root, remappings),
        ),
        Check(
            "wake compiles only what forge builds",
            "wake compiles every Solidity file in the project unless exclude_paths in wake.toml lists it. forge "
            "builds only its source, test and script folders and the files they import. So wake also checks "
            "files that nothing builds, such as an old file kept in deprecated/, a scratch copy, or a tool's output",
            "the editor shows errors and findings for code that is never built, mixed with those for code that is",
            wake_scope_problems(repo_root),
        ),
        Check(
            "submodule URLs in the repository's config match .gitmodules",
            "git fetches a submodule from the URL in the repository's config, not from the URL in .gitmodules. If they are "
            "different, your copy comes from a place that other people do not use",
            "your builds work and other people's fail, although the code looks the same",
            submodule_url_drift_problems(repo_root, here),
        ),
        Check(
            "every submodule folder is checked out, at the commit its repository points to",
            "Every submodule folder is checked out, at every depth, whether or not a remapping reads it: the "
            "files are then in place for every import, now and after a remapping is added. Each folder should "
            "have the commit that the repository holding it points to. git dep update checks a folder out "
            "and moves it to that commit, and refuses a move that would lose a commit; git add and git commit "
            "record the commit a folder has. A folder that is checked out for the first time has none of the three "
            "git settings for submodules, and git dep update writes them too. Doctor does not need you to commit "
            "first",
            "an import that a remapping sends into an empty folder finds no file. Where the commits are "
            "different, you build one version but save another, and everyone who clones the repository gets the "
            "saved one",
            version_problems,
        ),
        Check(
            "no submodule is pointed back to an older commit than the last commit points to",
            "git add records the commit a submodule folder has as the one this repository points to. Added while the "
            "folder is behind the last commit, as after a pull that moved the commit and not the folder, it points "
            "the repository backwards. The check above passes, since the "
            "folder has the commit this repository points to",
            "the build uses the older version, and the next commit takes everyone who pulls back to it",
            pointed_back_problems(repo_root, here, itself=True),
        ),
        Check(
            "every submodule folder that follows a branch is on a branch",
            "A submodule whose entry in .gitmodules names a branch follows it: work in its folder goes on that "
            "branch, and git dep update moves the folder with it. git submodule update, which a recursive clone and "
            "the editor's Discard on a submodule also run, checks out the commit this repository points to and leaves "
            "the folder on no branch. git dep update puts it on its branch, at that commit",
            "a commit made in the folder goes on no branch, and the branch it follows does not move with the folder",
            followed_branch_problems(repo_root, here, itself=True),
        ),
        Check(
            "every commit a submodule is pointed to is on a remote",
            "A commit that only this computer has cannot be fetched by anyone else. The folder check above passes "
            "when the folder has the commit its repository points to, even when no remote holds that commit. "
            "Every folder is judged, at every depth, in the repository that points to it",
            "once this repository is pushed, CI and every other clone fail to check the submodule out, and only "
            "this computer can repair it",
            unpublished_commit_problems(repo_root, here),
        ),
        Check(
            "no submodule folder is at a commit on no branch, no tag and no remote",
            "A submodule folder that follows no branch is on none after a clone or an update, and a commit made there "
            "is on none. So is a commit fetched from another clone and checked out. git dep refuses to move the "
            "folder until the commit is on a branch, since the move would leave it for git reflog alone to find. "
            "Every folder is read, at every depth",
            "git dep update stops at the folder, and git submodule update moves it anyway and leaves the work behind, "
            "which git removes for good when it expires from the reflog",
            unreached_commit_problems(repo_root, here),
        ),
        Check(
            "this repository and every submodule folder have the three git settings for submodules, and the alias "
            "for git dep where they hold the script",
            "push.recurseSubmodules check makes git refuse a push that records a submodule commit no remote has. "
            "diff.submodule log and status.submoduleSummary true show a folder that is at another commit as the "
            "commits between the two. Each submodule folder is a repository with its own config, so each needs "
            "them, at every depth, and a folder checked out after they were written has none. doc/dependencies.md "
            "in bao-base gives them. git finds git dep through the alias alias.dep, which yarn setup writes in each "
            "repository that holds a copy of the script",
            "a push made from a folder without the check can record a commit that only this computer has, and "
            "every other clone then fails to check that submodule out. Without the alias, git dep does not run",
            submodule_setting_problems(repo_root, here),
        ),
        Check(
            "no config that git reads sets submodule.recurse",
            "Set to true, submodule.recurse makes a branch switch move the submodule folders too, and an "
            "uncommitted edit in one is discarded without a message. Set to false, it can switch off the push "
            "check above: for a push, git lets the last of submodule.recurse and push.recurseSubmodules that it "
            "reads decide. Every folder's config is read, at every depth",
            "an edit in a submodule folder is lost at a branch switch, or a push records a commit that only this "
            "computer has",
            submodule_recurse_problems(repo_root, here),
        ),
        Check(
            "no git setting makes a push send tags that were not named",
            "verify-audit --push sends only the deployment tags the record derives, each by name. push.followTags "
            "makes git push also send every annotated tag on the commits it pushes. A remote set to mirror is sent "
            "every tag, and loses each tag this clone lacks. A push refspec that covers refs/tags sends every tag it "
            "covers. Each dependency checkout has its own config, so each is read too",
            "a tag made for a moment on one computer is published to everyone, and a mirror push deletes "
            "published tags that this clone does not hold",
            tag_push_setting_problems(repo_root, here),
        ),
        Check(
            "every deployment tag the record derives is on origin, as it is here, and neither holds an old name",
            "verify-audit judges the tags this clone holds, and CI reads only what was pushed. So a deployment tag "
            "made here and not pushed passes here and fails in CI. git keeps no copy of origin's tags, so doctor asks "
            "origin. A tag under a name the record no longer derives fails verify-audit in every clone that holds it, "
            "and while origin holds it, every fetch brings it back. A fetch never deletes a tag that origin deleted",
            "CI fails on the next push, verify-audit fails in each clone that holds an old name, and every clone that "
            "fetches gets origin's old names back",
            deployment_tag_problems(repo_root, here),
        ),
        Check(
            "no submodule contains old git repositories",
            "When a submodule moves to a version that no longer uses one of its own submodules, git leaves "
            "that folder behind. Nothing removes it",
            "forge and git use the files that are there, not the files that should be there, so an old folder "
            "can still be used by imports",
            leftover_problems,
        ),
        Check(
            "no foundry.lock",
            "forge writes foundry.lock whenever it installs: on forge install and forge update, to record which "
            "branch or tag each dependency came from, and when build, test, coverage or script finds a dependency "
            "with nothing checked out in its folder, which it then installs with every nested submodule. "
            "Dependencies here are moved with git, which records that in .gitmodules and in the commit this "
            "repository points to, and leaves the lock as it was. forge reads the lock only when told to, with "
            "--locked",
            "the lock names versions the dependencies left long ago, and forge --locked, or anyone who reads it, "
            "takes them for the current ones",
            foundry_lock_problems(repo_root, here),
        ),
        Check(
            "no test sets its own fuzz or invariant parameters",
            "yarn test, gas and coverage each choose the fuzz seed and runs and the invariant settings: gas "
            "measures the same calls each time, coverage compares its baseline exactly, and every run fails on a "
            "handler call that reverts. A forge-config comment in a test is applied last and replaces the run's "
            "choice for that test alone, whatever the run passed",
            "a baseline moves with no change to the code, one test's long run slows every run, and a handler "
            "whose calls revert can be made to pass",
            inline_config_problems(repo_root),
        ),
        Check(
            "every endpoint a fork names is in foundry.toml",
            "a test or script names the endpoint of a fork it creates by an alias in [rpc_endpoints], the form that "
            "gives the fork the entry's retries; forge resolves the alias when the fork is created, and fails the "
            "test when no entry has it",
            "every test creating that fork fails at its creation, on every machine without the entry",
            fork_endpoint_problems(repo_root, bao_base_root),
        ),
        Check(
            "every fork in test code is at a block the registry holds",
            "a fork in test code goes through ForkBlockRegistry's createFork or createSelectFork, which take it only "
            "at a block or transaction the repo's fork-block registry holds. A cheatcode fork is taken at any block, "
            "and the registry does not see it: "
            "each block is a cache of its own, fetched from the provider on every machine's first run and a burst "
            "of requests from every suite forking at it",
            "the fork's block is not counted by the registry, and at the chain's head is fetched from the provider "
            "on every run, on every machine",
            fork_cheatcode_problems(repo_root),
        ),
        Check(
            "the repo adds few blocks to the fork-block registry",
            "each block and transaction a repo's blocks contract adds to the registry is a cache of its own and a "
            "burst of requests from every suite forking at it",
            "the provider's quota goes on blocks that could have been one",
            fork_blocks_count_problems(repo_root),
        ),
        workflow_copy.check(repo_root, bao_base_root),
        Check(
            ".vscode/settings.json uses bao-base's Python environment, ruff and taplo rules",
            "with a different ruff, or none, the editor formats and checks Python by different rules from CI. "
            "Then the editor says a file is clean and CI says it is not. With another Python environment, the editor "
            "reads other packages from the ones bao-base's scripts run with. Without bao-base's taplo rules, the "
            "editor puts each value of a check's approved file on a line of its own when it saves the file",
            "CI fails on formatting in files the editor said were clean, and you find each one only after a push; "
            "the editor reports imports as missing that the scripts find; "
            "a check refuses an approved file the editor saved",
            vscode_settings_problems(repo_root, bao_base_root),
        ),
        Check(
            "ruff's settings extend bao-base's",
            "ruff takes its settings from this repository: .ruff.toml, ruff.toml or [tool.ruff] in pyproject.toml. "
            "Extending bao-base's settings gives it bao-base's rules and keeps it out of lib, where a dependency's "
            "own settings can extend a file that is not there",
            "the editor checks Python by rules other than bao-base's, and logs an error for each dependency whose "
            "settings it cannot load",
            ruff_settings_problems(repo_root, bao_base_root),
        ),
        Check(
            "Node, Python, uv and yarn take bao-base's versions, through links",
            "Each tool reads its version from a file in the repository's top folder: Node from .nvmrc, Python from "
            ".python-version, uv from required-version in uv.toml, and yarn from .yarnrc.yml, whose yarnPath names "
            "the release in .yarn/releases. A repository that uses bao-base links each to bao-base's, so a version "
            "moves in bao-base, and git dep update carries it here. CI installs the versions these files name. git "
            "commits each link, so every clone has it",
            "a version moved in bao-base does not reach this repository, which runs, on CI too, a tool that "
            "bao-base's tools were not tested with",
            tool_pin_link_problems(repo_root, bao_base_root, here),
        ),
        Check(
            "the Node that runs here is bao-base's",
            "yarn setup installs the Node .nvmrc names with nvm, as nvm's default, which runs in each terminal opened "
            "after: no program can change the Node of a terminal already open. yarn and uv need no such check: yarn "
            "runs the release .yarnrc.yml names, which yarn setup compares with packageManager in bao-base's "
            "package.json, bao-base's tools run the uv required-version in bao-base's uv.toml names, which run "
            "installs in bao-base's folder, and uv builds each environment with the pinned Python",
            "a script, an install or a test runs here on a Node that CI does not run, and fails, or passes, only here",
            node_version_problems(repo_root, bao_base_root),
        ),
        Check(
            "bao-base's Python environment, and the repository's own, match their locks",
            "uv sync --locked --check compares each environment with its uv.lock and its Python pin, and changes "
            "nothing. yarn setup brings each to exactly what its lock names. A package installed by hand, which "
            "run leaves where it is, is named here",
            "a tool runs with packages other than those the lock names, which CI does not install",
            python_environment_problems(repo_root, bao_base_root),
        ),
        Check(
            "yarn install cannot change yarn.lock",
            "With enableImmutableInstalls, yarn install fails where package.json and yarn.lock disagree, as it does "
            "on CI, where yarn sets it itself. yarn setup installs with --immutable. yarn lock, typed after an edit of "
            "package.json, writes the lock",
            "a yarn install here writes a lock that differs from the one committed, and installs packages that CI "
            "does not",
            immutable_install_problems(repo_root),
        ),
        Check(
            ".claude/rules/bao-base links to bao-base's rules",
            "Claude Code gives Claude each rule in a repository's .claude/rules when Claude works on a file the rule's "
            "paths match, measured from that repository. bao-base's Solidity and test rules match this repository's "
            "files only through a link there to bao-base's .claude/rules: from bao-base's own folder they match "
            "bao-base's files alone. git commits the link, so every clone has it",
            "Claude writes this repository's contracts, scripts and tests without bao-base's rules for them, and "
            "nothing says the rules are missing",
            claude_rules_link_problems(repo_root, bao_base_root, here),
        ),
        Check(
            "git does not track .claude/settings.local.json, and an ignore rule matches it",
            "the file holds the permissions one developer gave Claude on one computer. If it is committed, "
            "everyone who clones the repository gets those permissions, and they stay after the task that "
            "needed them is finished",
            "every clone gets one developer's permissions, and reviewers read them as code instead of asking "
            "whether each one is still needed",
            claude_local_settings_problems(repo_root, here),
        ),
        Check(
            "committed .claude allow rules give no more access than this repository needs",
            "a committed rule applies to everyone who clones the repository, and it stays after the task that "
            "needed it is finished. A rule that reaches outside the repository, ends in ` *`, or uses `*` with a "
            "command that changes files allows much more than any one task needs. A rule with a full "
            "/home/<user>/ path also works for only one user on one computer. doctor does not read a settings "
            "file that git does not track, because it belongs to one developer",
            "each rule below was approved once, for one task, and now applies to every session. Delete the rules "
            "whose task is finished. Change the others to allow only the path or command that is needed",
            claude_permission_scope_problems(repo_root),
        ),
        Check(
            "no file that git tracks matches an ignore rule",
            "an ignore rule applies only to files that git does not track. When git tracks a file, the rule "
            "does nothing: the file still shows in git status and is still committed. But the rule looks as "
            "if it keeps the file out of the repository",
            "someone wrote the rule to keep the file out of the repository, and it is still committed. Either "
            "the rule or the tracking is wrong, and the file is committed against someone's intention",
            tracked_but_ignored_problems(repo_root, here),
        ),
        Check(
            "git ignores the received file beside each approved file",
            "a check's run leaves a received file beside its approved file whenever the two differ, for the "
            "reviewer's diff tool. It changes with every run and is never approved. Only a rule in an ignore file of "
            "the repository ignores it in every clone",
            "the received file shows in git status after each check that fails, and can be committed beside the "
            "approved file, where a reader takes it for approved",
            received_file_ignore_problems(repo_root, here),
        ),
    ]
    if unused_files:
        checks.append(
            Check(
                "no unused Solidity files",
                "nothing tests or uses a file that no test, script, test/_sizes/ or test/fixtures/ file reaches. "
                "It is still compiled and still read as part of the code, so it gets more out of date with every "
                "change around it. doctor sees only the uses in this repository. It does not see imports from "
                "other repositories, or uses from Python through wake's pytypes",
                "once you find that no other repository uses a file, delete it or move it to deprecated/. Until "
                "then it costs build time and review time, and offers code that nothing has checked to anyone "
                "who reuses it",
                unused_file_problems(repo_root),
            )
        )
    return checks


@log.entry_point
def main() -> None:
    parser = argparse.ArgumentParser(description="Check this repository for settings and files that are always wrong.")
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="say what every check is for, not only the ones that failed",
    )
    parser.add_argument(
        "--unused-files",
        action="store_true",
        help="also list Solidity files that nothing in this repository uses; doctor does not see uses from other "
        "repositories or from Python",
    )
    parser.add_argument(
        "-C",
        "--root",
        dest="root",
        metavar="<path>",
        help="check as if typed in <path>, which is read from the folder typed in, as git's -C reads it: the project "
        "there is checked with this repository's copy of doctor, and the commands printed are for typing there",
    )
    arguments = parser.parse_args()
    typed = typed_in(Path.cwd(), os.environ)
    # The project is the repository around the folder doctor runs in, or, under -C, around the folder -C names. As
    # git does, a folder not checked out is in the repository around it.
    looked_in = Path.cwd()
    if arguments.root is not None:
        typed = looked_in = (typed / arguments.root).resolve()
        if not typed.is_dir():
            raise log.Failure(f"-C {arguments.root}: there is no folder {typed}")
        print(f"Checked as if typed in {arguments.root}: type the commands below there.")
    top = git(looked_in, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise log.Failure(top.stderr.strip())
    repo_root = Path(top.stdout.strip())
    foundry_remappings, wake_remappings = load_remappings(repo_root)
    report(
        build_checks(
            repo_root,
            foundry_remappings,
            wake_remappings,
            arguments.unused_files,
            Here(typed, repo_root),
        ),
        verbose=arguments.verbose,
    )


if __name__ == "__main__":
    sys.exit(main())
