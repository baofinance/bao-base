"""Usage: verify-audit [revision-or-pattern ...] | verify-audit [--pull] [--write] [--push]

Fails if a deployed contract's source is not accounted for. HOW it checks depends on whether the
repository holds a `deployed.json`: with one, every deployed contract must have a baseline naming the
commit whose source built it; without one, the older comparison against deployment tags applies -
defaulting to `audit*` and `deploy*`, and failing where creation bytecode has drifted since a resolved
revision (new files are OK). The record's presence is the switch, so repositories convert one at a time
and none is left unchecked in between.

`--write` is the fix, run when the check above fails, the way `fmt` answers `fmt --check`. It records a
baseline for every deployed contract that has none, proving each against the chain. That is minutes and
needs an RPC, which is why it is a switch and not part of every run. It is ADDITIVE and never replaces
an entry: delete `deployed.json` to rebuild the record from nothing, or delete one entry to correct it.
The record follows the state files in `deployments/`. An entry lists the state files that name its contract,
so after a state file is renamed it lists the file under its new name, and the deploy's tags take that name.
An entry no state file names is dropped: a deleted state file's, a moved one's, or one whose state file lost
its contract. A tag of the tool's that the record then derives no more is deleted where that loses nothing.
`deprecated/` is not read. First it takes each older state file, a deploy's `state.json` with no salt prefix,
into the one state file beside it, which then names its contracts: each entry lists that file, and keeps its
commit. Then
it makes, and corrects where they differ from what the record derives, the tag each recorded commit derives
- on this computer only, where they and the record can be checked before anything is published.

The deployment tags are the default branch's. Every branch shares them, and each branch has its own record, so
a deployment tag is made, corrected, deleted, pushed and judged only where origin's default branch is checked
out and holds origin's tip of it. In any other checkout `--write` writes the record and the labels file,
`--push` pushes the branch, and the check judges no deployment tag: each says why. The check names each tag it
does not judge: one its record derives that is not here, one here that differs from what its record derives, and
one here under a name its record does not derive. After the merge, on the default branch, `--write` and `--push`
change the tags and no file.

Until then a temporary tag, `deploy-pending/<commit>`, keeps each deployed commit on origin: a branch can be
rewritten, squashed or deleted before its deployment tags are made. In a checkout that is not the default
branch's, `--write` makes one on each deployed commit that no deployment tag of origin's is on, and `--push`
sends it with the branch. The check there fails on a deployed commit that has no deployment tag on it and no
temporary tag here. Once a deployment tag is on the commit, `--write` deletes the temporary tag here and
`--push` deletes it on origin. A temporary tag of a deploy that was dropped before its deployment tag was made
stays. The check lists each temporary tag held here, and `git push origin --delete <tag>` and `git tag -d
<tag>` remove one.

`--push` publishes the current branch and those tags: only from a clean checkout (`git status` lists
nothing), and only the names the record derives. One atomic push carries the branch, every tag origin
lacks or holds wrong, and the deletion of every tag a new name replaces, so the branch never reaches a CI
that lacks its tags. Origin takes all of it or none. Anything that stops one of them stops all of them,
and is named: a tag wrong here, a tag whose commit neither origin nor the branch holds, a label in error,
origin's branch holding commits this clone lacks, a submodule commit no remote of the submodule holds.
When origin holds a tag this clone should take first, it pushes nothing and says so, as git's push does.
Here it changes what `git push -u` changes: the `origin/<branch>` the push moves, and the upstream of a
branch that tracks nothing.

`--pull` takes origin's copy of each deployment tag, and origin's branches: the other way, as git's fetch.
Each switch changes one side - `--pull` this clone from origin, `--write` this clone from the record,
`--push` origin from this clone - and given together they run in that order.

The check itself fetches nothing and changes nothing. With the record, it asks origin only about what it has
found. For a recorded commit that is not here: whether a tag of origin's names it. For a tag here that is not
what the record derives: which branch is origin's default, and what origin holds of a tag the record does not
derive.

An argument holding a glob metacharacter is a PATTERN, expanded via `git tag -l` (so `deploy-*`
works - quote it to avoid shell globbing); matching no tags is information, not a failure. Any other
argument is an EXPLICIT name and must resolve, or the run fails: a tag, a branch, or a commit SHA -
so a repo that cuts no tags can still compare against the commit its deploy was built from. A name
that is both a tag and a branch resolves as the tag, and says so.

A changed file is auto-cleared when it is meaning-neutral: its version at that revision and in the
current tree compile to the same metadata-stripped creation bytecode. Both sides are compiled with
the current toolchain (FOUNDRY_BYTECODE_HASH=none, FOUNDRY_CBOR_METADATA=false) in a throwaway
export of a snapshot of the current tree - staged, unstaged and untracked content included
- so the revision compiles under the configuration and dependencies the tree actually has rather
than the last commit's; only the changed files and their import closure are built, and a guard fails
loudly if those switches stop disabling metadata. This clears renames, comment/NatSpec, and
formatting changes that do not alter bytecode. Rename detection is forced on (git -M -l0) so a
repo's diff.renames / diff.renameLimit config cannot mis-report a rename as drift. Deletions, and
any change that alters bytecode, are reported. Requires `forge` on PATH.

A `.verify-audit-ignore` file in the current directory controls what is skipped. Each non-comment,
non-blank line has the form:

  rev                          - ignore the whole revision
  rev file1 file2 ...          - ignore specific files within the revision only; other drifting
                                 files in it still fail
  rev {dir1 dir2} [file ...]   - restrict the revision's checks to those directories (the deploy
                                 only covered them); files outside the dirs are not checked, and any
                                 file entry outside them is an error
  rev {path.json:field} [file] - scope to the contracts a deployment manifest records: the named
                                 JSON field's values (read at that revision), each taken up to its
                                 ":" suffix. This is complete by construction. Dirs and manifests
                                 may be mixed inside { }.

`rev` is the argument as written on the command line - a tag, branch or commit. `#` begins a comment.
Ignored revisions/files are reported but do not contribute to the exit status - unless an entry is
stale: a file entry that matches no changed file, whose change would now clear
(bytecode-equivalent), or that lies outside the revision's declared scope. All are reported as
errors ("remove it") so the ignore file stays minimal.
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from rich.console import Console

from bao_base import log, program
from bao_base.checks import THEME
from bao_base.deployment_baselines import (
    DEPLOY_TAGS,
    LABELS,
    PENDING_TAGS,
    RECORD,
    OriginUnanswered,
    Review,
    Tag,
    held_tags,
    off_default_branch,
    old_names,
    origin_heads,
    origin_tags,
    pending_tags,
    read_baselines,
    review,
    unkept_commits,
)
from bao_base.deployment_recovery import export_commit, install_toolchain
from bao_base.recover_baselines import publish, pull, run
from bao_base.state_findings import incomplete
from bao_base.submodule_state import Here

LOGGER = logging.getLogger(__name__)

# Where audited source may live. Rename detection pairs only among the paths that survive the
# pathspec, so any location a source file can legitimately move TO must be listed here: otherwise
# the move looks like an unpaired deletion inside src, and git pairs it with whatever unrelated new
# file scores above its similarity threshold - reporting that new file as drift while hiding the
# real move.
_AUDIT_PATHSPEC = ["src", "deprecated/src"]

_MISSING = "__MISSING__"

# The metadata-disabling switches, applied to every compile so both sides of a comparison are built
# the same way.
_METADATA_OFF = {"FOUNDRY_BYTECODE_HASH": "none", "FOUNDRY_CBOR_METADATA": "false"}

# Where the toolchain is installed, as opposed to how it compiles. It survives the scrub below
# because dropping it would send forge looking for its own installation in the default location.
_FOUNDRY_INSTALL_VARS = {"FOUNDRY_DIR"}


def _forge_env(**overrides: str) -> dict[str, str]:
    """The environment every forge invocation runs in.

    Every FOUNDRY_* variable the caller had is dropped, apart from where the toolchain is installed:
    the rest steer the build - optimizer, via_ir, remappings, artefact and cache locations - so
    letting them through would make a verdict depend on the shell the run was started from, and would
    silently give a FOUNDRY_* variable added by some future Foundry the same power. Only what this
    function sets survives. Nothing outside that namespace is touched, because forge still needs PATH,
    HOME, and the solc store they lead to.

    FOUNDRY_PROFILE is not scrubbed here but refused outright at startup: selecting a profile changes
    which foundry.toml section applies, and there is no value that means "no profile", so it can be
    neither honoured nor neutralised.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_") or k in _FOUNDRY_INSTALL_VARS}
    env.update(_METADATA_OFF)
    env.update(overrides)
    return env


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    """Run git capturing both streams; the caller decides what a non-zero status means."""
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


# An identity for the snapshot commit, so taking it never depends on the caller having configured
# one. The commit is thrown away when the run ends and is never pushed anywhere.
_SNAPSHOT_IDENTITY = {
    "GIT_AUTHOR_NAME": "verify-audit",
    "GIT_AUTHOR_EMAIL": "verify-audit@localhost",
    "GIT_COMMITTER_NAME": "verify-audit",
    "GIT_COMMITTER_EMAIL": "verify-audit@localhost",
}


def _snapshot_commit() -> str:
    """A commit holding the current tree - staged, unstaged and untracked. A tree that cannot be snapshotted is a
    `log.Failure`, with git's account of why.

    This is what both sides of every comparison are built from, so the revision is compiled under the
    configuration and dependencies the tree actually HAS rather than the last commit's. Compiling the
    two sides under different configurations is not merely a build failure waiting to happen: a
    remapping that resolves a base contract elsewhere would silently manufacture or mask drift. It has
    to be a commit because that is what `git worktree add` and `git restore --source` accept.

    Built through a private index OUTSIDE the repository, so the repository's own index is neither
    locked nor rewritten: a concurrent git command can neither be disturbed by this nor make it fail.
    (`git stash create` does both, and when the index lock is held it exits 1 printing nothing at all
    - indistinguishable from the empty output it gives for a clean tree.) The index has to live
    outside the working tree or `git add -A` would snapshot the index file itself. Ignored files stay
    out, because `git add` leaves them out.
    """
    with tempfile.TemporaryDirectory(prefix="verify-audit-index-") as directory:
        env = {**os.environ, **_SNAPSHOT_IDENTITY, "GIT_INDEX_FILE": str(Path(directory) / "index")}

        def snapshot_git(*args: str) -> subprocess.CompletedProcess:
            return subprocess.run(["git", *args], capture_output=True, text=True, env=env)

        for args in (("read-tree", "HEAD"), ("add", "-A", "."), ("write-tree",)):
            done = snapshot_git(*args)
            if done.returncode != 0:
                raise log.Failure(
                    f"could not snapshot the current tree: `git {args[0]}` failed\n{done.stderr.rstrip()}"
                )
            tree = done.stdout.strip()

        done = snapshot_git("commit-tree", tree, "-p", "HEAD", "-m", "verify-audit snapshot of the current tree")
        if done.returncode != 0:
            raise log.Failure(f"could not snapshot the current tree: `git commit-tree` failed\n{done.stderr.rstrip()}")
        return done.stdout.strip()


def _git_lines(*args: str, cwd: Path | None = None) -> list[str]:
    """The command's stdout as lines, empty when it failed or printed nothing."""
    done = _git(*args, cwd=cwd)
    if done.returncode != 0:
        return []
    return done.stdout.splitlines()


def _git_value(*args: str) -> str | None:
    """The command's single-line stdout, or None when it failed - `rev-parse --verify --quiet`."""
    done = _git(*args)
    if done.returncode != 0:
        return None
    return done.stdout.strip()


def _submodules(base: str) -> dict[str, str]:
    """Every submodule the snapshot records, at any depth: path -> the commit recorded for it.

    Walked one level at a time because a nested submodule's commit is recorded in its parent's tree
    and `git ls-tree` cannot see through a gitlink. Each level is read from that submodule's own
    checkout in this working tree, which is where its objects already are.
    """
    found: dict[str, str] = {}
    frontier = [("", Path("."), base)]
    while frontier:
        prefix, repo, commit = frontier.pop()
        for line in _git_lines("ls-tree", "-r", commit, cwd=repo):
            info, _, path = line.partition("\t")
            fields = info.split()
            if len(fields) != 3 or fields[1] != "commit":
                continue
            full = f"{prefix}{path}"
            found[full] = fields[2]
            frontier.append((f"{full}/", Path(full), fields[2]))
    return found


def _needed_submodules(tree: Path, submodules: dict[str, str]) -> dict[str, str]:
    """The submodules the build can reach, from the remappings it will compile with.

    With auto_detect_remappings off, a remapping target is the only way a path inside a submodule can
    be reached, so one that no target points into is never read and need not be exported at all -
    harbor's 18 remappings reach 8 of its 29, leaving 21 out. With auto-detection on forge may
    resolve through any of them, so all are exported.

    The set is a superset of what the build imports rather than exactly it, which is the safe
    direction: a path that resolves outside every remapping fails as an unresolved import naming the
    file, which is actionable, where guessing too small a set silently changes what compiles.
    """
    done = subprocess.run(["forge", "config", "--json"], cwd=tree, capture_output=True, text=True, env=_forge_env())
    if done.returncode != 0:
        raise log.Failure(
            f"`forge config --json` failed, so the submodules to export cannot be worked out:\n{done.stderr.rstrip()}"
        )
    try:
        config = json.loads(done.stdout)
    except json.JSONDecodeError as unparsed:
        raise log.Failure(
            "`forge config --json` did not return JSON, so the submodules to export cannot be worked out"
        ) from unparsed
    if config.get("auto_detect_remappings"):
        return dict(submodules)
    targets = [remapping.partition("=")[2] for remapping in config.get("remappings") or []]
    return {
        path: commit
        for path, commit in submodules.items()
        if any(target == path or target.startswith(path + "/") for target in targets)
    }


def _locate_moved(rev: str, path: str) -> str:
    """Where a deleted file went, if it is still on disk.

    Git pairs a rename only among paths it tracks that survive the pathspec, so a move whose
    destination is untracked, or outside _AUDIT_PATHSPEC, reaches the report as a plain deletion.
    Matching is by exact blob identity, never similarity: an identical blob elsewhere IS the moved
    file. Returns a note, or "" when the deletion is genuine.
    """
    blob = _git_value("rev-parse", f"{rev}:{path}")
    if blob is None:
        return ""
    base = path.rsplit("/", 1)[-1]
    for candidate in _git_lines("ls-files", "--cached", "--others", "--exclude-standard"):
        if candidate.rsplit("/", 1)[-1] != base or not Path(candidate).is_file():
            continue
        if _git_value("hash-object", candidate) != blob:
            continue
        if _git("ls-files", "--error-unmatch", candidate).returncode == 0:
            return (
                f"identical content at {candidate} (tracked, outside the audit pathspec"
                " - add its directory to _AUDIT_PATHSPEC)"
            )
        return f"identical content at {candidate} (untracked - git add it so the move is seen as a rename)"
    return ""


def _assert_metadata_disabled() -> None:
    """Confirm the metadata-disabling env switches actually take effect; a `log.Failure` when they do not.

    Guards against a future Foundry renaming/ignoring these switches, which would otherwise leave
    metadata in the bytecode and produce false fails/clears.
    """
    done = subprocess.run(["forge", "config"], capture_output=True, text=True, env=_forge_env())
    cfg = done.stdout + done.stderr
    if done.returncode != 0:
        raise log.Failure(f"`forge config` failed; cannot verify metadata disabled:\n{cfg.rstrip()}")
    if 'bytecode_hash = "none"' not in cfg or "cbor_metadata = false" not in cfg:
        reported = "\n".join(line for line in cfg.splitlines() if "bytecode_hash" in line or "cbor_metadata" in line)
        raise log.Failure(f"metadata not disabled; forge config reports:\n{reported}")


def _forge_build(out: Path, cache: Path, paths: list[str], cwd: Path | None = None) -> tuple[bool, str]:
    """Compile the given source paths and their import closure into `out`, metadata off.

    Returns whether it succeeded and what forge said, because a failure here is reported to the
    reader: a build that stopped is the one thing a bytecode comparison cannot work around, and
    discarding forge's account of why leaves them nothing to act on.

    The cache is named explicitly, and never the project's. Sharing the project's cache damages it -
    its entries would point at an `out` this run deletes on exit, so the next ordinary build
    recompiles - and makes this run's result depend on state a concurrent forge command may be
    rewriting.
    """
    out.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    done = subprocess.run(
        ["forge", "build", "--deny=never", *paths],
        cwd=cwd,
        capture_output=True,
        text=True,
        env=_forge_env(FOUNDRY_OUT=str(out), FOUNDRY_CACHE_PATH=str(cache)),
    )
    return done.returncode == 0, done.stdout + done.stderr


def _artifacts_for(out_dir: Path, sol_path: str) -> list[dict[str, object]]:
    """Every artifact forge wrote for `sol_path`, and only for it.

    forge writes to <out>/<basename>.sol/<Contract>.json, and when two sources share a basename it
    NESTS the later one under enough of its parent path to keep the artifact path unique -
    `out/Dup.sol/` and `out/b/Dup.sol/`. Nothing is overwritten and nothing is lost, so the file asked
    for always has its own artifact somewhere; taking whatever sits at the top-level path would just
    return the other file's bytecode.

    The direct path is tried first because it is right in every project that has no basename clash,
    which is nearly all of them. `metadata.settings.compilationTarget` names an artifact's true
    source, so it decides whether what was found belongs to the file asked for; only when it says no
    is the nested form searched for.
    """

    def owns(data: dict[str, object]) -> bool | None:
        """True/False when the artifact declares its source, None when it does not say."""
        metadata = data.get("metadata")
        settings = metadata.get("settings") if isinstance(metadata, dict) else None
        targets = settings.get("compilationTarget") if isinstance(settings, dict) else None
        return (sol_path in targets) if isinstance(targets, dict) and targets else None

    def read(directory: Path) -> list[dict[str, object]]:
        found: list[dict[str, object]] = []
        for artifact in directory.glob("*.json"):
            try:
                found.append(json.loads(artifact.read_text()))
            except json.JSONDecodeError:
                # An unreadable artifact contributes nothing, as it did when this read it through jq.
                continue
        return found

    basename = sol_path.rsplit("/", 1)[-1]
    direct = read(out_dir / basename)
    # No metadata at all (a build with it switched off) leaves nothing to check against, so the
    # direct hit is taken at face value exactly as it always was.
    if direct and all(owns(d) is not False for d in direct):
        return direct
    for nested in sorted(out_dir.glob(f"**/{basename}")):
        if nested == out_dir / basename or not nested.is_dir():
            continue
        candidate = read(nested)
        if candidate and all(owns(d) is not False for d in candidate):
            return candidate
    return []


def _file_signature(out_dir: Path, sol_path: str) -> str:
    """Sorted concat of the creation bytecode of every contract compiled from one .sol file.

    Contract names are not used, so this is robust to renames; a multi-contract file compares its
    whole set. "__MISSING__" if the file produced no artifacts (e.g. deleted/uncompiled).
    """
    artifacts = _artifacts_for(out_dir, sol_path)
    if not artifacts:
        return _MISSING
    objects: list[str] = []
    for data in artifacts:
        bytecode = data.get("bytecode")
        obj = bytecode.get("object") if isinstance(bytecode, dict) else None
        objects.append(obj if isinstance(obj, str) else "")
    return "".join(sorted(objects))


def _signature_identifies(signature: str) -> bool:
    """Whether a signature identifies a file at all.

    A file holding only abstract contracts or interfaces compiles to an empty creation object, and
    EVERY such file shares that value - so pairing on it would match unrelated files to each other.
    "__MISSING__" means nothing compiled.
    """
    return signature != _MISSING and signature.replace("0x", "") != ""


def _signature_matches(signature: str, head_out: Path, candidates: list[str]) -> list[str]:
    """Every candidate whose signature in the current tree equals `signature`.

    Used both to find where a vanished file went and to detect a second claimant on a pairing git
    already made.
    """
    return [c for c in candidates if _file_signature(head_out, c) == signature]


class _Builds:
    """The throwaway build directories and exported tree a run compiles in.

    One export of `base` - the snapshot of the current tree, so its foundry.toml, lib and settings
    are the ones the tree actually has - with a persistent forge cache, so the import closure
    compiles once and is reused across every revision. Created lazily on the first revision that
    needs a build.

    FILES, with no `.git` in them. `forge build` settles the project's dependencies before it
    compiles: finding one it judges missing it installs recursively, unbidden. Where the tree is a
    linked worktree its submodules share THIS repository's `.git/modules`, so that install re-points
    every shared gitdir's `core.worktree` at a directory the run is about to delete - which is how
    harbor lost all 29 of its submodule gitdirs on 2026-09-13. Exporting gives forge nothing to
    install into and nothing shared to reach back through, and leaves cleanup as deleting a
    directory. Pinned in tests/toolchain/test_forge_build_dependency_install.py.
    """

    def __init__(self, base: str) -> None:
        self.base = base  # the snapshot commit every comparison is made against
        self.root: Path | None = None  # everything this run compiles into, created on first use
        self.head_out: Path | None = None  # reused build dir for the current tree
        self.head_cache: Path | None = None
        self.tree: Path | None = None  # shared export of the snapshot, the revision's source in it
        self.tree_out: Path | None = None
        self.tree_cache: Path | None = None  # persistent forge cache for the exported tree

    def _in_root(self, name: str) -> Path:
        """A path under this run's throwaway root, which is created on the first request."""
        if self.root is None:
            self.root = Path(tempfile.mkdtemp(prefix="verify-audit-"))
        return self.root / name

    def ensure_head_out(self) -> None:
        if self.head_out is not None:
            return
        _assert_metadata_disabled()
        self.head_out = self._in_root("current-out")
        self.head_cache = self._in_root("current-cache")

    def _write_blob(self, spec: str, into: Path) -> str | None:
        """One object's bytes at `into`; git's message when it cannot be read.

        Bytes rather than text, so nothing here can alter what the revision actually held."""
        done = subprocess.run(["git", "show", spec], capture_output=True)
        if done.returncode != 0:
            return done.stderr.decode(errors="replace")
        into.parent.mkdir(parents=True, exist_ok=True)
        into.write_bytes(done.stdout)
        return None

    def ensure_tree(self) -> None:
        if self.tree is not None:
            return
        tree = self._in_root("tree")
        try:
            export_commit(Path.cwd(), self.base, tree)
        except subprocess.CalledProcessError as failed:
            raise log.Failure(
                f"could not export {self.base}:\n{failed.stderr.decode(errors='replace').rstrip()}"
            ) from failed
        # Recorded before the dependencies go in, so that a failure there still leaves cleanup
        # something to remove.
        self.tree = tree

        # Each dependency is exported from its OWN checkout, not cloned from its remote. That is what
        # makes a run local: the objects are already in this clone, so a dependency sitting at an
        # unpushed commit - the normal state while one is being worked on - is readable, where a
        # clone would ask a remote that has never heard of it.
        needed = _needed_submodules(tree, _submodules(self.base))
        for path in sorted(needed, key=lambda p: p.count("/")):  # parents before their children
            repo = Path(path)
            if not (repo / ".git").exists():
                raise log.Failure(
                    f'submodule "{path}" is not checked out here, so it cannot be read\n'
                    f"run `git submodule update --init {path}` and try again"
                )
            try:
                export_commit(repo, needed[path], tree / path)
            except subprocess.CalledProcessError as failed:
                raise log.Failure(
                    f'could not export submodule "{path}":\n{failed.stderr.decode(errors="replace").rstrip()}'
                ) from failed
        # The export carries the snapshot's `uv.lock` but never its `.venv`, which is untracked - and
        # forge resolves a declared vyper compiler before it compiles anything, including a solidity
        # file that could never import vyper. A warning rather than a failure: a tree with no vyper in
        # it builds without this, so the build's own error is the verdict if one follows.
        if unavailable := install_toolchain(tree):
            LOGGER.warning(f"the pinned toolchain could not be installed:\n{unavailable}")
        self.tree_out = self._in_root("revision-out")
        self.tree_cache = self._in_root("revision-cache")

    def overlay_and_build_revision(self, rev: str, overlay: list[str], build: list[str]) -> tuple[bool, str]:
        """Overlay the revision's source into the shared export and build the requested contracts.

        The overlay set is the WHOLE changed cascade (so a built contract's renamed dependencies
        resolve to the files they had at that revision); only the build set is compiled and later
        compared. The files are written from the object store into the export, which is a plain
        directory - so this cannot reach the working tree or HEAD however it fails.
        """
        assert self.tree is not None and self.tree_out is not None and self.tree_cache is not None
        for path in overlay:
            failure = self._write_blob(f"{rev}:{path}", self.tree / path)
            if failure is not None:
                return False, failure
        return _forge_build(self.tree_out, self.tree_cache, build, cwd=self.tree)

    def restore_overlay(self, paths: list[str]) -> None:
        """Restore overlaid paths back to the snapshot so an overlaid dependency cannot leak into a
        later revision's build. A path absent from the snapshot (a rename's old path) is removed."""
        assert self.tree is not None
        for path in paths:
            if _git("cat-file", "-e", f"{self.base}:{path}").returncode != 0:
                (self.tree / path).unlink(missing_ok=True)
                continue
            failure = self._write_blob(f"{self.base}:{path}", self.tree / path)
            if failure is not None:
                # The snapshot holds it - `cat-file -e` just said so - so a read that fails here is
                # not the absent-path case, and going on would leave the previous revision's source
                # in place for the next build to read.
                raise log.Failure(f"could not restore {path} to the snapshot:\n{failure.rstrip()}")

    def cleanup(self) -> None:
        """Remove the exported tree and build dirs. Idempotent.

        Deleting the directory is the whole of it: the export holds no repository, so there is no
        registration in this one, or in any dependency's, left to clear."""
        if self.root is not None:
            shutil.rmtree(self.root, ignore_errors=True)
            self.root = None
        self.tree = None
        self.head_out = self.head_cache = self.tree_out = self.tree_cache = None


def _in_scope(path: str, scope_dirs: list[str], deployed: set[str], rename_src: dict[str, str]) -> bool:
    """Whether a (current-tree-layout) path is within the current revision's scope.

    Either under one of the scope directories, or - mapped to its path at that revision via the
    rename map - among its deployed contracts.
    """
    for directory in scope_dirs:
        if path == directory or path.startswith(directory + "/"):
            return True
    return rename_src.get(path, path) in deployed


def _manifest_paths(manifest: str, field: str) -> list[str]:
    """Every value of `field` anywhere in the JSON document, in document order.

    The deployment manifest records a contract per entry; the field is harvested wherever it occurs
    rather than at a fixed depth, because the manifest's shape is the deploy's business, not ours.
    """
    found: list[str] = []

    def walk(node) -> None:
        if isinstance(node, dict):
            if field in node and node[field] is not None:
                value = node[field]
                found.append(value if isinstance(value, str) else json.dumps(value, separators=(",", ":")))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    try:
        walk(json.loads(manifest))
    except json.JSONDecodeError:
        # An unparseable manifest yields no paths, which the caller reports as such.
        return []
    return found


def _parse_ignore_file() -> tuple[dict[str, str], dict[str, str]]:
    """Parse .verify-audit-ignore, keyed by the revision name as written on the command line.

    Returns (ignores, scopes). ignores[rev] is a space-separated file list, empty for a
    whole-revision ignore, and absent when the revision has no entry at all - the three states are
    distinct. scopes[rev] is the space-separated directory/manifest pathspecs the revision applies
    to; absent means all of src/.
    """
    ignores: dict[str, str] = {}
    scopes: dict[str, str] = {}
    path = Path(".verify-audit-ignore")
    if not path.is_file():
        return ignores, scopes
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split(None, 1)
        rev = parts[0]
        rest = parts[1] if len(parts) > 1 else ""
        if rest.startswith("{"):  # optional scope: rev {dir1 dir2} ...
            scope, _, rest = rest[1:].partition("}")
            scopes[rev] = " ".join(scope.split())  # normalise internal whitespace
            rest = rest.lstrip()
        if not rest:
            if rev not in scopes:
                ignores[rev] = ""  # whole-revision ignore
            # else: scope-only declaration; no file ignores
        elif rev in ignores and ignores[rev] == "":
            pass  # already whole-revision; file entries don't narrow it
        else:
            ignores[rev] = f"{ignores[rev]} {rest}" if ignores.get(rev) else rest
    return ignores, scopes


def _resolve_revisions(args: list[str]) -> tuple[list[str], dict[str, str], bool]:
    """Resolve each argument to the revision it names; returns (names, name -> sha, failed).

    An argument containing a glob metacharacter is a PATTERN: it is expanded with `git tag -l`, and
    matching nothing is a legitimate answer. Anything else is an EXPLICIT name and must resolve, or
    the run fails - a typo that exits 0 reports everything is fine having compared against nothing,
    the same silent pass as a repo with no tags.

    Every name is pinned to a commit SHA here, and only the SHA is used for git operations
    afterwards. Git does not resolve an ambiguous name consistently: with a tag and a branch both
    called `x`, `git diff x` takes the tag while `git restore --source=x` takes the branch - so the
    two sides of the comparison would come from different commits and their difference would
    silently clear. The tag wins, and the collision is reported so the caller can see which was used.
    """
    failed = False
    revisions: list[str] = []
    rev_sha: dict[str, str] = {}
    for arg in args:
        if any(metacharacter in arg for metacharacter in "*?["):
            matches = _git_lines("tag", "-l", arg)
            if not matches:
                LOGGER.info(f"No tags match '{arg}', here or on origin")
                continue
            LOGGER.info(f"pattern '{arg}' matched {len(matches)} tag{'' if len(matches) == 1 else 's'}")
            for tag in matches:
                revisions.append(tag)
                rev_sha[tag] = _git_value("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}") or ""
            continue
        sha = _git_value("rev-parse", "--verify", "--quiet", f"refs/tags/{arg}^{{commit}}")
        if sha:
            if _git("show-ref", "--verify", "--quiet", f"refs/heads/{arg}").returncode == 0:
                LOGGER.info(f'"{arg}" is both a tag and a branch; using the tag')
        else:
            sha = _git_value("rev-parse", "--verify", "--quiet", f"{arg}^{{commit}}")
            if not sha:
                LOGGER.error(
                    f'"{arg}" is not a tag, branch or commit in this repository\n'
                    "if it is a tag this clone has not seen, run `yarn verify-audit --pull` and try again"
                )
                failed = True
                continue
        revisions.append(arg)
        rev_sha[arg] = sha

    # Process revisions oldest-first: consecutive overlays then share the most source, so forge's
    # content-addressed cache rebuilds the least between them.
    if len(revisions) > 1:
        revisions.sort(key=lambda name: int(_git_value("log", "-1", "--format=%ct", rev_sha[name]) or "0"))
    return revisions, rev_sha, failed


def _resolve_scope(revision: str, sha: str, scope: str) -> tuple[list[str], set[str], bool]:
    """Resolve a revision's scope into directories and a deployed-contract set.

    A scope token of the form path.json:field is a deployment manifest read at that revision: the
    named JSON field is harvested wherever it occurs and each value is taken up to any ":" (so
    "src/X.sol:X" and "src/X.sol" both yield "src/X.sol") - the exact deployed contracts at the
    paths they had there. Other tokens are directories.
    """
    scope_dirs: list[str] = []
    deployed: set[str] = set()
    failed = False
    for token in scope.split():
        if ".json:" in token:
            manifest_path, _, field = token.rpartition(":")
            done = _git("show", f"{sha}:{manifest_path}")
            if done.returncode != 0:
                LOGGER.error(f'scope manifest "{manifest_path}" not found at revision "{revision}"')
                failed = True
                continue
            paths = [p for p in _manifest_paths(done.stdout, field) if p]
            for contract_path in paths:
                deployed.add(contract_path.split(":", 1)[0])
            if not paths:
                LOGGER.error(
                    f'scope manifest "{manifest_path}" field "{field}" for revision "{revision}" yielded no paths'
                )
                failed = True
        elif token.endswith(".json"):
            LOGGER.error(
                f'manifest scope "{token}" for revision "{revision}" needs a field, e.g. "{token}:contractPath"'
            )
            failed = True
        else:
            scope_dirs.append(token)
    return scope_dirs, deployed, failed


def _changed_since(sha: str) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """The rename map and the changed files, from two diffs over the same pathspec.

    Returns (rename_src: new -> old, status: path -> single-letter status, changed paths in order).
    -M -l0 forces rename detection regardless of repo diff.renames config. Both diffs MUST use the
    same pathspec: they are separate git invocations, and rename detection pairs only among the
    paths that survive the pathspec, so differing specs would produce disagreeing rename maps.
    Status is captured from THIS diff, not re-queried per file: a per-file diff has no partner in
    its pathspec, so rename detection cannot run and a rename would be misreported as a deletion.
    """
    rename_src: dict[str, str] = {}
    for line in _git_lines("diff", "-M", "-l0", "--name-status", "--diff-filter=R", sha, "--", *_AUDIT_PATHSPEC):
        _status, old, new = line.split("\t")
        rename_src[new] = old

    status: dict[str, str] = {}
    changed: list[str] = []
    for line in _git_lines("diff", "-M", "-l0", "--name-status", "--diff-filter=DMRT", sha, "--", *_AUDIT_PATHSPEC):
        fields = line.split("\t")
        if fields[0].startswith("R"):
            status[fields[2]] = "R"
            changed.append(fields[2])
        else:
            status[fields[1]] = fields[0][:1]
            changed.append(fields[1])
    return rename_src, status, changed


def _print_diff(console: Console, sha: str, path: str, rename_src: dict[str, str]) -> None:
    """The file's diff since the revision, truncated to 20 lines, in git's colours when `console` prints in colour.

    A renamed file needs BOTH paths in the pathspec and -M -l0: rename detection pairs only among
    the paths that survive the pathspec, so asking for the new path alone leaves the old one out,
    git sees an addition, --diff-filter=DMRT drops it, and the entry prints bare with no diff at all.
    """
    diff_paths = [path]
    old = rename_src.get(path)
    if old and old != path:
        diff_paths = [old, path]
    done = subprocess.run(
        [
            "git",
            "diff",
            "--minimal",
            "--color=always" if console.color_system and not console.no_color else "--color=never",
            "-M",
            "-l0",
            "--diff-filter=DMRT",
            sha,
            "--",
            *diff_paths,
        ],
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_PAGER": ""},
    )
    changes = done.stdout.rstrip("\n")
    lines = changes.split("\n")
    if len(lines) > 20:
        print("\n".join(lines[:20]))
        console.print("    ... (truncated to 20 lines)", style="failed.detail")
    else:
        print(changes)


def _check_baselines(found: Review) -> int:
    """The record check, which runs BESIDE the tag comparison rather than instead of it.

    Purely additive: no repository holds a record yet, so this is green everywhere on the day it lands
    and cannot break a repo by existing. What it fails on is a record that is not what the state files in
    `deployments/` say. A baseline for a contract no state file names is a deletion, which harbor did to
    eleven live `Minter_v2` implementations in one commit: the entry is put back, or `--write` drops the
    baseline. A baseline that lists other state files than name its contract is one `--write` brings up to
    date. Either STOPS the run, like a dependency disagreement: the tags are derived from the record, so
    every finding about them would be about a record `--write` changes.

    It also fails on a baseline naming a commit NO REMOTE HAS, which is the stricter of the two
    thresholds `commit_reach` serves. A local run tolerates a commit on a local branch, because writing
    the record before pushing is the ordinary flow; CI cannot, because the record it is checking is one
    everybody else will read, and a commit only one machine holds makes it unreadable. A commit on no
    branch at all, or one this repository has lost, is worse and is reported as what it is.
    """
    failures = 0
    if found.unnamed:
        failures = 1
        LOGGER.error(
            "\n".join(
                [
                    f"{len(found.unnamed)} recorded contract(s) are named by no state file in deployments/:",
                    *(
                        f"  {baseline.chain} {baseline.address} {baseline.contractType}: recorded for"
                        f" {', '.join(baseline.stateFiles)}"
                        for baseline in found.unnamed
                    ),
                    "run `yarn verify-audit --write`: it drops each from the record. A tag the record then derives"
                    " no more is deleted by that run, or listed with the commands that delete it.",
                    "To keep one, put its entry back in its state file",
                ]
            )
        )

    if found.moved:
        failures = 1
        LOGGER.error(
            "\n".join(
                [
                    f"{len(found.moved)} recorded contract(s) are named by other state files than the record lists:",
                    *(
                        f"  {baseline.chain} {baseline.address} {baseline.contractType}: the record lists"
                        f" {', '.join(baseline.stateFiles)}; named by {', '.join(files)}"
                        for baseline, files in found.moved
                    ),
                    "run `yarn verify-audit --write`: it lists for each the state files that name it, and the tags"
                    " follow",
                ]
            )
        )

    if found.unreachable:
        failures = 1
        # Origin is asked only once something is already wrong: if origin names the commit, the repair
        # is to fetch rather than to go hunting for something believed lost. A check with nothing to
        # report never needs the network; a check that is failing may improve its advice with it, and
        # degrades to saying less when nothing answers.
        try:
            on_origin = origin_tags(Path.cwd())
        except OriginUnanswered:
            on_origin = {}
        lines = [f"{len(found.unreachable)} baseline(s) name a commit this checkout cannot resolve:"]
        for baseline, reach in found.unreachable:
            says = {
                "none": "here, but no branch or tag reaches it — put it on one",
                "absent": "this repository does not have this commit at all — fetch it, or the baseline is dead",
            }[reach]
            lines.append(f"  {baseline.chain} {baseline.address} {baseline.contractType}")
            lines.append(f"    {baseline.commit[:10]}: {says}")
            if held := [tag for tag, at in on_origin.items() if at.commit == baseline.commit]:
                lines.append(
                    f"      origin has {', '.join(sorted(held))} naming it — `yarn verify-audit --pull` and run again"
                )
        LOGGER.error("\n".join(lines))

    if found.inputs_missing:
        failures = 1
        lines = [
            f"{len(found.inputs_missing)} baseline(s) name inputs this repository no longer holds, so nothing here"
            " rebuilds what they record:"
        ]
        for baseline, paths in found.inputs_missing:
            lines.append(f"  {baseline.chain} {baseline.address} {baseline.contractType}")
            lines.extend(f"    {path}" for path in paths)
        lines.append(
            "The record names the exact bytes each source had at its commit. Either history was rewritten under it,"
            " or a submodule pin went away."
        )
        LOGGER.error("\n".join(lines))

    if found.inputs_unchecked:
        # Info, not an error: it means no checkout of that dependency's repository is in this tree at
        # all - a clone without its submodules - and a clone that cannot look cannot answer. A mount
        # since removed from the tree is not this: it is read from any checkout of the same repository.
        LOGGER.info(
            f"{len(found.inputs_unchecked)} baseline(s) have inputs inside submodules this clone does not"
            " hold, so they were not checked"
        )

    if found.misnamed:
        failures = 1
        lines = [f"{len(found.misnamed)} deployment record(s) name a contract their own source does not declare:"]
        for baseline, declares in found.misnamed:
            lines.append(f"  {baseline.chain} {baseline.address}")
            lines.append(
                f"    the record says {baseline.contractType}, but {baseline.source} at {baseline.commit[:10]} declares"
                f" {declares or 'no single contract'}"
            )
        lines.append("A deployment record is a record of a DEPLOYMENT, so its name is the name at deploy time.")
        lines.append(
            "A disagreement means the record was rewritten afterwards — restore what it said when the deploy happened."
        )
        LOGGER.error("\n".join(lines))

    if found.unrecorded_libraries:
        failures = 1
        LOGGER.error(
            "\n".join(
                [
                    f"{len(found.unrecorded_libraries)} library link(s) of recorded contracts are not in the state file"
                    " that records the contract, so nothing proves those libraries:",
                    *(
                        f"  {state_file}: {baseline.contractType} {baseline.address} links {library} at {address},"
                        " which the file does not record"
                        for baseline, state_file, library, address in found.unrecorded_libraries
                    ),
                    "run `yarn verify-audit --write`, which records each, with the time of the block that created it",
                ]
            )
        )

    # What a state file says of what the record proves: the source and libraries of each implementation, the
    # libraries they link, an entry for each implementation its proxies run, and the newest schema.
    behind = incomplete(Path.cwd(), read_baselines(Path.cwd()))
    if behind:
        failures = 1
        LOGGER.error(
            "\n".join(
                [
                    f"{len(behind)} state file(s) do not say what the record proves, have no entry for an"
                    " implementation their proxies run, or are not in the newest schema:",
                    *(f"  {name}: {entries} entr(ies) to complete or add" for name, entries in behind),
                    "run `yarn verify-audit --write` to complete them",
                ]
            )
        )

    return failures


def _summarise_baselines(found: Review) -> None:
    """What is left to record in a repository with no record yet — info, never a warning.

    Everything here is a fact about a repository part-way through converting, not a fault: it starts
    with every contract unrecorded, and a check red until a long migration finishes is one people learn
    to skip. Harbor's `src/BaoPauser_v1.sol` names bao-base's file and predates this check, so a
    manifest path that cannot be normalised is in the same position.

    A repository that HAS a record is audited by it instead, and the same facts are errors there.

    Missing TAGS are not reported at all. They are derived from the record and never read as truth - if
    every one vanished, nothing would be lost but the view - so an absent tag is neither an error nor
    something to act on, and creating one is never the repair for anything."""
    for problem in found.unreadable:
        LOGGER.info(f"  {problem.entry.manifest}: {problem.entry.recorded_path} — {problem.reason}")
    for problem in found.conflicts:
        # The address here rather than in the reason: the reason is about the FIELDS in dispute, and the
        # row has to say which deployed contract they are disputing.
        LOGGER.info(f"  manifests disagree — {problem.entry.chain_id}/{problem.entry.address} {problem.reason}")
    if found.unrecovered:
        LOGGER.info(
            f"{len(found.recorded)} of {len(found.recorded) + len(found.unrecovered)} deployed contracts"
            " have a recorded source commit"
        )
    elif found.recorded:
        LOGGER.info(f"all {len(found.recorded)} deployed contracts have a recorded source commit")


@log.entry_point
def main() -> int:
    return _run(sys.argv[1:] or ["audit*", "deploy*"])


def _run(args: list[str]) -> int:
    # A profile selects which foundry.toml section applies - src, out, optimizer, via_ir - so
    # honouring it would audit under settings the deploy was never built with, while dropping it
    # would ignore something the caller deliberately asked for. There is no value meaning "no
    # profile", so it is refused rather than resolved either way.
    if os.environ.get("FOUNDRY_PROFILE"):
        raise log.Failure(
            f'FOUNDRY_PROFILE is set ("{os.environ["FOUNDRY_PROFILE"]}"), and it would decide which foundry.toml'
            " settings this audit compiles with\n"
            "unset it and run again; the audit compiles with the default profile"
        )

    # What this tree is built from, before anything is said about what is in it. A dependency's
    # guarantees were established against ITS pins and are spent against ours - bao-base verifies
    # its sources against one OpenZeppelin while a consumer compiles them against another - so a
    # verdict below is only as good as the versions named here, and a disagreement fails the run.
    #
    # Not `yarn doctor`, which admits only checks that can never be legitimately red: this one is
    # red for as long as the fleet is unconverged, and is read at the moment someone is about to
    # deploy or audit rather than every morning.
    #
    # It STOPS the run. It ran on and reported both at first, so that one invocation would name
    # everything wrong - but in use that spends minutes compiling to produce a verdict nobody may
    # act on, and prints it under a qualification a screen further up that a reader scrolls past. A
    # tag section that says "no changes under src/" reads as a pass however it was qualified.
    # Nothing is lost by stopping: converge the versions and run it again, and both halves are
    # answerable.
    # dependency-conflicts runs in this environment, which is bao-base's
    conflicts = program.run([sys.executable, "-m", "bao_base.dependency_conflicts"])
    if conflicts != 0:
        return conflicts
    LOGGER.info("every dependency shared with a repository this one depends on is staged at the same commit")

    if flags := [flag for flag in ("--pull", "--write", "--push") if flag in args]:
        # Each switch changes one side, as git's fetch, commit and push do.
        #
        # `--pull` takes origin's copy of each deployment tag, and origin's branches. It judges nothing:
        # `--write` corrects what it brought that the record does not derive.
        #
        # `--write` is the FIX, and the only thing in the system that writes the record - what a developer
        # runs when the check below fails, the way `fmt` answers `fmt --check`.
        #
        # ADDITIVE: it records a baseline for every deployed contract that has none, and never replaces
        # one already there. So rebuilding a record from nothing is not a mode of its own - delete
        # deployed.json and run this: every contract is then missing, so every one is derived again.
        # A single WRONG entry is corrected the same way, by deleting that entry first, because an
        # overwrite is the one edit a record of what is already deployed should never make silently.
        # The one removal it makes is of an entry no state file in deployments/ names, which the check
        # reports until then: the record follows the state files.
        #
        # Then the TAGS, over the whole record: each one the record derives is made, or corrected when it
        # is not what the record derives - on this computer only, where they can be checked. Only where
        # origin's default branch is checked out: the tags are that branch's (`off_default_branch`). In any
        # other checkout a temporary tag (`PENDING_TAGS`) is made on each deployed commit that no deployment
        # tag of origin's is on.
        #
        # `--push` publishes them with the current branch: only from a clean checkout, and only those
        # names. One atomic push carries the branch and the tags, so the branch never reaches a CI that
        # lacks its tags. From any other branch it carries the branch and those temporary tags. Here it
        # changes what `git push -u` does: `origin/<branch>`, and the upstream of a branch that tracks nothing.
        #
        # Given together they run in that order, each attempted whatever the one before did, exactly as
        # `--pull; --write; --push` would be.
        #
        # Placed AFTER the two guards above so it inherits them: this compiles, so a FOUNDRY_PROFILE
        # would decide its settings too, and a record built under mismatched dependency versions is a
        # record built with the wrong dependencies.
        #
        # The recovery narrates wherever this command reports, which is one stream - so its verdict
        # cannot arrive above the work that produced it, and nothing has to be flushed to prevent it.
        #
        # No other argument, refused by name: an argument it ignored would read as obeyed.
        if others := [argument for argument in args if argument not in flags]:
            raise log.Failure(
                f"verify-audit {' '.join(flags)} takes no other argument, and was given {' '.join(others)}"
            )
        # A detached HEAD is refused rather than written to. The TAGS would be placed correctly - they
        # go on the commits the record names, never on HEAD - but `deployed.json` has to be committed,
        # and there is no branch to commit it onto. A detached HEAD is also nearly always a throwaway
        # checkout - a CI job, a bisect, a worktree - where taking, leaving or publishing refs is a
        # surprise rather than a repair.
        if _git("symbolic-ref", "--quiet", "HEAD").returncode != 0:
            raise log.Failure(
                f"HEAD is detached, and verify-audit {' '.join(flags)} runs only on a branch\n"
                "check out the branch the record belongs on and run this again"
            )
        # The record or the labels file that cannot be read is a Failure, which stops the check, `--write` and
        # `--push` the same way: each reads both first.
        status = 0
        if "--pull" in flags:
            status = pull(Path.cwd())
        if "--write" in flags:
            status = max(status, run(Path.cwd(), write=True))
        if "--push" in flags:
            status = max(status, publish(Path.cwd()))
        return status

    found = review(Path.cwd())
    if _check_baselines(found) != 0:
        return 1

    # THE RECORD IS THE SWITCH. A repository holding deployed.json is audited BY that record, which
    # names per deployed contract the commit whose source built it - the thing the tag comparison below
    # only ever approximated, against tags a human had to remember to create. A repository without one
    # keeps the tag comparison, so this converts one repository at a time and none is left unchecked in
    # between; a repository converts by gaining the file.
    if (Path.cwd() / RECORD).is_file():
        # Everything below is an error here and info in a repository that has not converted. Once the
        # record IS the audit, a deployed contract it does not describe is a contract nothing checks,
        # and an entry it cannot read or cannot settle is a hole in the same coverage.
        gaps = 0
        if found.unrecovered:
            gaps = 1
            LOGGER.error(
                "\n".join(
                    [
                        f"{len(found.unrecovered)} deployed contract(s) have no baseline, so the record does not cover"
                        " what is deployed:",
                        *(
                            f"  {entry.chain}/{entry.address}  {entry.name or '(unnamed)'}"
                            for entry in found.unrecovered
                        ),
                        "run `yarn verify-audit --write` to record them",
                    ]
                )
            )

        if found.unreadable:
            gaps = 1
            LOGGER.error(
                "\n".join(
                    [
                        f"{len(found.unreadable)} deployment record(s) cannot be identified, so no baseline can cover"
                        " them:",
                        *(
                            f"  {problem.entry.manifest}: {problem.entry.recorded_path} — {problem.reason}"
                            for problem in found.unreadable
                        ),
                    ]
                )
            )

        # The tags are the default branch's (`off_default_branch`), so they are judged only where that branch is
        # checked out. Which branch that is, and what deletes a tag the record does not derive, only origin can
        # say. So origin is asked here, once a tag is not what the record derives, and a check with no such tag
        # never reaches it. Where origin cannot be asked, no tag is judged and the check fails.
        judging = bool(found.missing_tags or found.wrong_tags or found.stale_tags)
        origin: dict[str, Tag] = {}
        heads: dict[str, str] = {}
        record = [*found.recorded, *found.orphaned]
        temporary = pending_tags(held_tags(Path.cwd(), PENDING_TAGS))
        if judging:
            try:
                waits = off_default_branch(Path.cwd())
                if found.stale_tags and not waits:
                    origin, heads = origin_tags(Path.cwd()), origin_heads(Path.cwd())
            except OriginUnanswered as unanswered:
                gaps = 1
                judging = False
                LOGGER.error(
                    "the deployment tags here are not the ones the record derives, and origin could not be asked, so"
                    f" they are not judged:\n  {unanswered}\nreach origin, then run `yarn verify-audit` again"
                )
            else:
                if waits:
                    judging = False
                    # What is not judged is named. Whether the default branch makes, corrects or deletes one of
                    # these depends on that branch's record, which this checkout does not read.
                    lines = [f"{waits}, so the deployment tags are not judged here:"]
                    if found.missing_tags:
                        lines.append(f"  {len(found.missing_tags)} tag(s) this checkout's record derives are not here:")
                        lines.extend(f"    {tag}" for tag in found.missing_tags)
                    if found.wrong_tags:
                        lines.append(
                            f"  {len(found.wrong_tags)} tag(s) here differ from what this checkout's record derives:"
                        )
                        lines.extend(f"    {tag}: {faults}" for tag, faults in found.wrong_tags)
                    if found.stale_tags:
                        lines.append(
                            f"  {len(found.stale_tags)} tag(s) here have a name this checkout's record does not derive:"
                        )
                        lines.extend(f"    {tag}" for tag in found.stale_tags)
                    lines.append(
                        "  The default branch's record says what the tags are: `yarn verify-audit`, run there, judges"
                        " each of these"
                    )
                    LOGGER.info("\n".join(lines))
                    # The deployment tag of a deploy recorded here is made on the default branch, after the
                    # merge. Until then the deployed commit is kept by a tag on it: a deployment tag, or its
                    # temporary tag. A branch alone does not keep it: a branch is rewritten, squashed and deleted.
                    unkept = {
                        commit: tags
                        for commit, tags in unkept_commits(record, held_tags(Path.cwd())).items()
                        if f"{PENDING_TAGS}{commit}" not in temporary
                    }
                    if unkept:
                        gaps = 1
                        LOGGER.error(
                            "\n".join(
                                [
                                    f"{len(unkept)} recorded commit(s) have no tag here, neither a deployment tag nor"
                                    " a temporary tag:",
                                    *(
                                        f"  {commit[:10]}: the commit of {', '.join(tags)}"
                                        for commit, tags in unkept.items()
                                    ),
                                    "run `yarn verify-audit --pull --write`: it takes origin's deployment tags, and"
                                    " makes a temporary tag on each commit none of them is on. Commit"
                                    f" {RECORD} and {LABELS} where it changed them, then run `yarn verify-audit --push`",
                                ]
                            )
                        )

        if judging and found.missing_tags:
            gaps = 1
            # An ERROR because `--write` repairs it, which is what separates this from advice. A branch
            # holding a recorded commit is not preservation - branches move, are force-pushed, and are
            # deleted when work merges - and the check reads the CHECKOUT, so a deployment tag not here is
            # one a fresh clone may not have either.
            #
            # Listed by TAG, because each one is one tag to make. The contracts a tag covers are listed
            # under it, so the count of tags and the count of contracts both show.
            covered = {baseline.address for built in found.missing_tags.values() for baseline in built}
            lines = [
                f"{len(found.missing_tags)} deployment tag(s) the record derives are not here. They cover"
                f" {len(covered)} deployed contract(s):"
            ]
            for tag, built in found.missing_tags.items():
                lines.append(f"  {tag}: not here; on {built[0].commit[:10]}, covering {len(built)}:")
                lines.extend(f"    {baseline.chain} {baseline.address} {baseline.contractType}" for baseline in built)
            lines.append(
                f"run `yarn verify-audit --pull --write`, check the tags, commit {RECORD} and {LABELS}, then"
                " `yarn verify-audit --push`"
            )
            LOGGER.error("\n".join(lines))

        if found.untagged_libraries:
            gaps = 1
            # A library makes no tag of its own, so its commit is kept only by a tag whose commit holds it in its
            # history. Facts only: no switch repairs it.
            LOGGER.error(
                "\n".join(
                    [
                        f"{len(found.untagged_libraries)} librar(ies) are recorded at a commit no deployment tag the"
                        " record derives holds in its history:",
                        *(
                            f"  {baseline.chain} {baseline.address} {baseline.contractType}: recorded at"
                            f" {baseline.commit[:10]}"
                            for baseline in found.untagged_libraries
                        ),
                    ]
                )
            )

        if found.label_errors:
            gaps = 1
            # A tag the record wants has no usable label, so `--write` cannot make it, or an entry labels
            # a tag the record does not derive, so its words go nowhere.
            LOGGER.error(
                "\n".join(
                    [
                        f"{len(found.label_errors)} problem(s) with {LABELS}:",
                        *found.label_error_lines,
                        f"correct each entry named above in {LABELS}. For a tag with none, run `yarn verify-audit"
                        " --write`: it adds one with the words of the same deploy's entry under an earlier name, or"
                        " empty. Fill in each empty entry, then run it again",
                    ]
                )
            )

        if judging and found.wrong_tags:
            gaps = 1
            # A tag on each recorded commit is not enough: one that differs from what the record derives is
            # dated otherwise than its deploy, or says the wrong thing. In CI these are GitHub's tags.
            LOGGER.error(
                "\n".join(
                    [
                        f"{len(found.wrong_tags)} deployment tag(s) differ from what the record derives:",
                        *(f"  {tag}: {faults}" for tag, faults in found.wrong_tags),
                        "run `yarn verify-audit --pull --write`, check and commit, then `yarn verify-audit --push`",
                    ]
                )
            )

        if judging and found.stale_tags:
            gaps = 1
            # A deployment tag under a name the record does not derive: GitHub would list its deploy twice, or
            # list a deployment that is gone. What deletes it depends on what origin holds.
            lines = [f"{len(found.stale_tags)} deployment tag(s) here have a name the record no longer derives:"]
            here = Here(Path.cwd(), Path.cwd())
            old_here = [
                old for old in old_names(Path.cwd(), record, origin, heads, here) if old.tag in found.stale_tags
            ]
            for old in old_here:
                lines.append(f"  {old.said[0]}")
                lines.append(f"    {' '.join(old.said[1:])} To delete it:")
                lines.extend(f"      {step}" for step in old.steps)
            LOGGER.error("\n".join(lines))

        if found.conflicts:
            gaps = 1
            lines = [
                f"{len(found.conflicts)} address(es) are described by manifests that disagree, so what is deployed"
                " there is unsettled:"
            ]
            for problem in found.conflicts:
                lines.append(f"  {problem.entry.chain_id}/{problem.entry.address} {problem.reason}")
                lines.append(f"    claimed by {', '.join(problem.entry.manifests or (problem.entry.manifest,))}")
            LOGGER.error("\n".join(lines))

        # A temporary tag here can be of a deploy another branch records, or of one that was dropped before its
        # deployment tag was made: this checkout cannot say which. So each is listed, and none is a failure.
        if temporary:
            LOGGER.info(
                "\n".join(
                    [
                        f"{len(temporary)} temporary tag(s) are held here, each keeping a commit until a deployment"
                        " tag is on it:",
                        *(f"  {tag}" for tag in temporary),
                    ]
                )
            )

        if gaps:
            return 1
        LOGGER.info(f"{RECORD} covers every deployed contract the manifests describe")
        return 0

    ignores, scopes = _parse_ignore_file()

    # Origin's tags, read and never fetched: the audit changes nothing here. Whether the local tag list is
    # stale cannot be answered locally - a tag you have never seen leaves no trace - so origin is asked,
    # and each tag the patterns match that origin holds and this clone does not hold as origin does fails
    # the run, with the command that takes it. One that cannot ask fails too: passing would say origin
    # was looked at. It lives HERE rather than in each caller's yarn script because every repo that
    # consumes bao-base would otherwise need the same line, and they would drift.
    if patterns := [arg for arg in args if any(metacharacter in arg for metacharacter in "*?[")]:
        try:
            on_origin = origin_tags(Path.cwd())
        except OriginUnanswered as unanswered:
            raise log.Failure(
                "could not ask origin for its tags, so the audit cannot say this clone holds every tag the patterns"
                f" match\n{unanswered}"
            ) from unanswered
        listed = _git_lines("for-each-ref", "--format=%(refname:strip=2) %(objectname)", "refs/tags")
        held = dict(line.split(" ") for line in listed)
        behind = [
            (tag, tag not in held)
            for tag, there in sorted(on_origin.items())
            if any(fnmatch.fnmatchcase(tag, pattern) for pattern in patterns) and held.get(tag) != there.object
        ]
        if behind:
            lines = [
                f"origin holds {len(behind)} tag(s) the patterns match that this clone does not hold as origin does:",
                *(f"  {tag}: {'not here' if absent else 'here as another object'}" for tag, absent in behind),
                "run `yarn verify-audit --pull`, then run this again",
            ]
            if clashing := [tag for tag, absent in behind if not absent and not tag.startswith(DEPLOY_TAGS)]:
                lines.append(
                    "--pull takes origin's copy of a deployment tag only. To take origin's copy of the others:"
                )
                lines.append(f"  git fetch origin {' '.join(f'+refs/tags/{tag}:refs/tags/{tag}' for tag in clashing)}")
            raise log.Failure("\n".join(lines))

    # A shallow repository is refused rather than audited. It holds an unknown subset of the tagged
    # commits - the tag at the cloned tip is there, older ones are not - so the patterns below would
    # match only what happens to be present and the audit would report success having checked a
    # subset it never names. Nothing in the tag list distinguishes that from a genuinely complete
    # run, and the fetch above does not repair it: fetching into a shallow clone keeps it shallow.
    shallow = _git_value("rev-parse", "--is-shallow-repository")
    if shallow is None:
        raise log.Failure("could not determine whether this is a shallow repository")
    if shallow == "true":
        raise log.Failure(
            "this is a shallow clone, so an unknown subset of tagged commits is absent and the audit cannot be"
            " complete\n"
            "fetch the full history first (in GitHub Actions: actions/checkout with fetch-depth: 0)"
        )

    # Taken once, before any revision is looked at, so a tree that cannot be snapshotted is reported
    # on its own rather than part-way through a comparison that would then mean something else.
    builds = _Builds(_snapshot_commit())
    try:
        drift = _compare_revisions(args, builds, ignores, scopes)
    finally:
        builds.cleanup()

    # Last, not first. Said before the tag sections it is true and unread - the aggregators print
    # ninety-three findings after it, and a line at the top of that is a line nobody sees. The same
    # failure made a dependency disagreement stop the run rather than qualify a verdict a screen
    # further down; here stopping is wrong, because a backlog is not a fault, so it moves to the end
    # instead.
    _summarise_baselines(found)
    return drift


def _compare_revisions(args: list[str], builds: _Builds, ignores: dict[str, str], scopes: dict[str, str]) -> int:
    revisions, rev_sha, fail = _resolve_revisions(args)
    # The audit's result, in the styles and marks every tool's result shares. A line is never wrapped, so a path in
    # it stays whole.
    console = Console(theme=THEME, markup=False, highlight=False, soft_wrap=True)

    for revision in revisions:
        sha = rev_sha[revision]
        console.print(f"\n=== {revision} ===", style="bold")

        scope = scopes.get(revision, "src")
        scope_dirs, deployed, scope_failed = _resolve_scope(revision, sha, scope)
        if scope_failed:
            fail = True

        # The rename map is built over all of src so it can pair renames that cross a scope
        # boundary, mapping current-tree paths back to the revision's paths for both the deployed-set
        # check and the bytecode comparison.
        rename_src, status, changed_all = _changed_since(sha)

        # The revision's path for every changed file - the cascade overlaid so a narrowly-scoped
        # contract's renamed dependencies still resolve when it builds.
        all_old = [rename_src.get(f, f) for f in changed_all]
        changed = [f for f in changed_all if _in_scope(f, scope_dirs, deployed, rename_src)]

        # Scope check + collect in-scope file ignores. A file entry outside the revision's scope can
        # never be checked, so it is an error. Done before the no-changes short-circuit so it is
        # caught even on a clean scope.
        ignore_files: list[str] = []
        if ignores.get(revision):
            for entry in ignores[revision].split():
                if _in_scope(entry, scope_dirs, deployed, rename_src):
                    ignore_files.append(entry)
                else:
                    LOGGER.error(
                        f'.verify-audit-ignore entry: "{entry}" for revision "{revision}" is outside its scope'
                        f" {{{scope}}} — remove it"
                    )
                    fail = True

        # Whole-revision ignore
        if revision in ignores and ignores[revision] == "":
            if not changed:
                LOGGER.error(f'stale .verify-audit-ignore entry: revision "{revision}" has no changes — remove it')
                fail = True
            console.print("(ignored via .verify-audit-ignore)", style="passed.detail")
            continue

        if not changed:
            console.print(f"{log.PASSED_MARK} no changes under src/", style="passed")
            continue

        # File-level ignore: check for stale entries, then filter.
        check: list[str] = []
        ignored_changed: list[str] = []  # ignored files that DID change - verified below to flag
        # any whose change would now clear (a redundant entry to remove)
        if revision in ignores:
            # reverse check: flag any ignored file that has no actual drift (ignore_files was
            # validated against the revision's scope above)
            for entry in ignore_files:
                if not any(fnmatch.fnmatchcase(f, entry) for f in changed):
                    LOGGER.error(
                        f'stale .verify-audit-ignore entry: "{entry}" for revision "{revision}" has no changes'
                        " — remove it"
                    )
                    fail = True
            for f in changed:
                if any(fnmatch.fnmatchcase(f, entry) for entry in ignore_files):
                    ignored_changed.append(f)
                else:
                    check.append(f)
        else:
            check = list(changed)

        # Clear files whose baseline and current versions compile to the same metadata-stripped
        # creation bytecode. Build only the changed files and their import closure, once per
        # revision; reuse one build of the current tree across revisions. A file absent from it (a
        # rename git did not pair) cannot be compiled there - it is genuine drift, reported directly
        # without a build. Ignored files that DID change are built in the same pass to flag any that
        # would now clear (a redundant entry); a deletion an entry legitimately suppresses is not
        # built.
        pair_note: dict[str, str] = {}
        if check or ignored_changed:
            residue: list[str] = []
            compare: list[str] = []
            compare_old: list[str] = []
            compare_is_ignore: list[bool] = []
            vanished: list[str] = []  # in scope, absent from the current tree: a deletion or unpaired move
            for f in check:
                if _git("cat-file", "-e", f"{builds.base}:{f}").returncode == 0:
                    compare.append(f)
                    compare_old.append(rename_src.get(f, f))
                    compare_is_ignore.append(False)
                else:
                    vanished.append(f)

            # Candidate destinations for a file git could not pair, and the other claimants on a
            # pairing git DID make. Both are files ADDED since the revision, so they are absent from
            # the DMRT diff above and have to be asked for separately. Only gathered when something
            # actually needs explaining, because every one of them has to be compiled.
            added: list[str] = []
            if vanished or any(status.get(f) == "R" for f in compare):
                for line in _git_lines(
                    "diff", "-M", "-l0", "--name-status", "--diff-filter=A", sha, "--", *_AUDIT_PATHSPEC
                ):
                    path = line.split("\t")[1]
                    if path.endswith(".sol"):
                        added.append(path)

            for f in ignored_changed:
                if _git("cat-file", "-e", f"{builds.base}:{f}").returncode == 0:
                    compare.append(f)
                    compare_old.append(rename_src.get(f, f))
                    compare_is_ignore.append(True)
                else:
                    console.print(f"  {f} (ignored via .verify-audit-ignore)", style="passed.detail")

            if compare or vanished:
                builds.ensure_head_out()
                assert builds.head_out is not None and builds.head_cache is not None
                built, report = _forge_build(builds.head_out, builds.head_cache, compare + added)
                if not built:
                    raise log.Failure(f"the current tree failed to build — cannot compare bytecode\n{report.rstrip()}")
                builds.ensure_tree()
                # A vanished file is built at the revision too: its signature is the only handle on
                # where it went, since its path says nothing once it no longer exists.
                built, report = builds.overlay_and_build_revision(sha, all_old, compare_old + vanished)
                if not built:
                    # Two failures wear the same face if both are called "the build failed", and they
                    # send the reader to opposite places: sources that do not COMPILE are a problem
                    # with the revision, whereas sources that do not RESOLVE are a problem with the
                    # configuration compiling them - a remapping or dependency the current tree no
                    # longer provides. Naming the wrong one is what made this tool's own failure take
                    # an hour to place.
                    if "Unable to resolve imports" in report or "not found: File not found" in report:
                        raise log.Failure(
                            f'the sources at "{revision}" do not resolve in the current tree\'s build environment'
                            " — cannot compare bytecode\n"
                            "they import something the current configuration does not cover; forge reports:\n"
                            f"{report.rstrip()}"
                        )
                    raise log.Failure(
                        f'the sources at "{revision}" failed to compile — cannot compare bytecode\n'
                        f"forge reports:\n{report.rstrip()}"
                    )
                assert builds.tree_out is not None

                for f, old_path, is_ignore in zip(compare, compare_old, compare_is_ignore):
                    signature_old = _file_signature(builds.tree_out, old_path)
                    signature_new = _file_signature(builds.head_out, f)
                    if signature_old == signature_new and signature_old != _MISSING:
                        # git pairs by textual similarity. Where an ADDED file compiles to the same
                        # bytecode, the pairing had more than one candidate, and clearing it would
                        # accept whichever git happened to pick - silently taking the old file's
                        # deletion with it.
                        rivals: list[str] = []
                        if status.get(f) == "R" and _signature_identifies(signature_old):
                            rivals = _signature_matches(signature_old, builds.head_out, added)
                        if rivals:
                            residue.append(f)
                            pair_note[f] = (
                                f"git paired {rename_src.get(f, '?')} here, but more than one file at"
                                f" the current tree has that bytecode ({' '.join([f, *rivals])}) — which one it"
                                " became cannot be told apart"
                            )
                        elif is_ignore:
                            LOGGER.error(
                                f'stale .verify-audit-ignore entry: "{f}" for revision "{revision}" would now clear'
                                " (bytecode-equivalent) — remove it"
                            )
                            fail = True
                        else:
                            console.print(f"  {f} (cleared: bytecode-equivalent)", style="passed.detail")
                    else:
                        if is_ignore:
                            console.print(f"  {f} (ignored via .verify-audit-ignore)", style="passed.detail")
                        else:
                            residue.append(f)

                # A file gone from the current tree. Its signature is rename-proof, so if exactly one
                # file in the tree compiles to the same bytecode, that is where it went: report it,
                # naming both paths, and clear it. Anything else is drift - no match is a removal,
                # which is what the audit exists to catch, and more than one match is a question
                # this tool must not answer by guessing.
                for f in vanished:
                    signature_old = _file_signature(builds.tree_out, f)
                    matches: list[str] = []
                    if _signature_identifies(signature_old):
                        matches = _signature_matches(signature_old, builds.head_out, added)
                    if len(matches) == 1:
                        console.print(
                            f"  {f} -> {matches[0]} (cleared: paired by bytecode, moved or renamed)",
                            style="passed.detail",
                        )
                    else:
                        residue.append(f)
                        if len(matches) > 1:
                            pair_note[f] = (
                                f"more than one file in the current tree has this bytecode ({' '.join(matches)})"
                                " — which one it became cannot be told apart"
                            )
                builds.restore_overlay(all_old)
            check = residue

        if not check:
            console.print(f"{log.PASSED_MARK} no changes under src/ (ignored or cleared)", style="passed")
            continue

        fail = True
        console.print("  CHANGED (not ignored):", style="failed.detail")
        for f in check:
            console.print(f"    {f}", style="failed.detail")
            # An unresolved pairing: reported here rather than guessed at above.
            if pair_note.get(f):
                console.print(f"      {pair_note[f]}", style="failed.detail")
            # A deletion's diff is the whole file as removals: it says nothing beyond the filename
            # and drowns the other entries. Report the fact instead.
            if status.get(f) == "D":
                moved = _locate_moved(sha, f)
                if moved:
                    console.print(f"      deleted since the revision; {moved}", style="failed.detail")
                else:
                    console.print("      deleted since the revision (no diff shown)", style="failed.detail")
                continue
            # A pairing git made by TEXTUAL SIMILARITY, whose bytecode then disagreed. Two
            # explanations fit, and no bytecode test separates them: the old file's code is absent
            # from the current tree whether it was edited or removed. So name the path that is gone and
            # readings in front of the reader rather than picking one. Without this the report shows
            # only the new path, and the removal of a deployed contract - the drift this tool exists
            # to catch - is invisible.
            if status.get(f) == "R":
                old_path = rename_src.get(f, "")
                if old_path and old_path != f:
                    console.print(
                        f"      {old_path} is GONE from the current tree; git paired it with this file, but their"
                        " bytecode differs",
                        style="failed.detail",
                    )
                    console.print(
                        f"      so either {old_path} was renamed here AND changed, or it was removed and git",
                        style="failed.detail",
                    )
                    console.print(f"      mis-paired the deletion with {f}, which is simply new", style="failed.detail")
            _print_diff(console, sha, f, rename_src)
        console.print(f"{log.FAILED_MARK} changes under src/", style="failed")

    return 1 if fail else 0


if __name__ == "__main__":
    sys.exit(main())
