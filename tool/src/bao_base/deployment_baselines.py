"""`deployed.json` — the commit each deployed contract was built from.

A manifest says a contract is at an address. It does not say which source produced it, and it cannot:
the manifest is WRITTEN BY the deploy, so it is committed after the source it records, and the tags
that were standing in for the missing fact turned out to mark the state commit rather than the source
commit for three of ten measured deploys.

So the baseline lives here instead - as content, in the tree, in every clone, keyed by the address,
which is the only identity that survives a rename, a move, or a contract changing repositories. A tag
is a ref: delete it and git keeps no record, which is how ten of them took 131 baselines with them.

APPEND-ONLY, and the reason is not immutability for its own sake. A baseline is a fact about an
immutable artefact - the bytecode at that address will never change - so an edit either corrects a lie
or tells one. Growth is expected; edits are not. The CHAIN is what makes this enforceable rather than
merely asserted: a baseline naming a commit that does not compile to the deployed bytecode fails
anchoring, so a hand-edited entry cannot be made to pass.

WHAT IS DELIBERATELY NOT HERE. No status, no purpose, no liveness. Whether a deploy was "production"
or "test" is a property of the PROXY, not of bytecode at an address - the same implementation can be
attached to a test proxy and later to a production one. Liveness is derived from the chain's
`Upgraded` events, which no script could capture anyway, since proxy upgrades are manually-signed Safe
transactions. A baseline carries facts about an artefact and no judgements about it.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Iterable
from typing import TypeVar
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from pathlib import Path

import tomlkit

from bao_base import log
from bao_base.checks import Location, unreadable
from bao_base.deployment_recovery import (
    checkouts_by_repository,
    checkouts_of,
    declared_in,
    holds,
    placement,
    run_git,
)
from bao_base.deployment_records import Entry, Problem, normalise, read_records
from bao_base.submodule_state import Here

SCHEMA_VERSION = 1
RECORD = "deployed.json"
# The person's words for each deployment tag, beside the record they describe: a title saying what was
# deployed, and any further lines below it. Written by hand, never generated: `--write` appends an entry for
# a tag that has none, and removes an earlier entry only once its words are carried to the new name
# (`replaced_labels`).
LABELS = "deployed-labels.toml"
_LABELS_HEADER = (
    "# What each deployment tag says about its deploy. Write it here, never on the tag: verify-audit --write\n"
    "# puts it at the head of the tag's message. The first line is the title that GitHub and git tag -n\n"
    '# show. Any further lines follow a blank one, in a """ string. No line is longer than 72 characters.\n'
    "# For a tag with no entry, --write adds one with the words of the same deploy's entry under an earlier\n"
    "# name, and removes that earlier entry. With no such entry, or several that differ, the new one is\n"
    "# empty, for you to fill in.\n"
)
# The longest line a label may hold. GitHub cuts a longer first line with "…" and carries the rest into the
# body, and git's convention wraps every line of a message at this width.
_LINE_LIMIT = 72


class UnreadableLabels(log.Failure):
    """The labels file is not valid TOML. Its message is what was found. Every command that reads the labels
    stops on it, so it is a Failure, which a tool's entry point reports as one error."""


class UnknownSchema(Exception):
    """The record was written by a version this does not understand.

    Raised rather than tolerated: every manifest in the fleet carries `schemaVersion: 1` and nothing
    reads it, which makes the field decoration. A version that is asserted is what makes changing the
    schema later safe, because an old reader stops instead of misreading."""


class Conflict(Exception):
    """A baseline already exists for this address, saying something different. Never resolved here -
    which of the two is true is a question about the chain, not about a file."""


class UnreadableRecord(log.Failure):
    """The record is not valid JSON. Its message is what was found, and when the file holds the markers a
    conflicting merge leaves, the repair. Every command that reads the record stops on it, so it is a Failure,
    which a tool's entry point reports as one error.

    The record is generated, so the repair is never an edit. Two clones that recorded different contracts
    conflict as whole files, and either side is a record the generator wrote: keep one, and `--write`
    records from the state files whatever that side lacks."""

    def __init__(self, broken: json.JSONDecodeError, text: str):
        markers = [
            number
            for number, line in enumerate(text.splitlines(), 1)
            if line.startswith(("<<<<<<< ", "||||||| ", ">>>>>>> ")) or line == "======="
        ]
        lines = [str(unreadable(RECORD, "JSON", broken))]
        if markers:
            lines += [
                f"it holds merge-conflict markers at {', '.join(str(Location(RECORD, number)) for number in markers)}",
                f"keep one side whole: git checkout --ours {RECORD}, or git checkout --theirs {RECORD}",
                "then run yarn verify-audit --write, which records from the state files what that side lacks",
            ]
        super().__init__("\n".join(lines))


# A field is named ONCE, by the dataclass below, and that name is the file's name. The file is
# camelCase because every manifest in the fleet already is (`contractSource`, `contractType`,
# `deploymentTime`, `chainId`) and a reader moving between them should not have to translate. The
# first draft carried a table of Python name to file name instead; every one of its fourteen rows was
# the mechanical snake-to-camel of the field beside it, so it stated the field list a second time and
# said nothing - a second place to forget a field. `Entry`, which mirrors the manifests rather than
# this file, keeps Python spelling: the two are different objects and only this one IS the record.


@dataclass(frozen=True)
class Baseline:
    """One deployed contract's source, as a fact.

    `contractType` duplicates the manifest's field of that name, deliberately and under the same
    spelling: it is what makes the record readable on its own, it cannot drift because both are
    write-once facts about one immutable artefact, and calling it something else would invite the
    question of whether it means something else. `deployedAt` is NOT duplicated, for the opposite
    reason - harbor's history shows it repaired twice (a null filled in, a date reformatted), so it is
    mutable metadata and copying it would be a copy that can diverge.


    Every timestamp is UTC, written with a `Z`. Both come from Unix seconds - the block's own, and
    `git log --format=%ct` - rather than from any formatter that carries a local offset, so a record
    does not depend on where the person recovering it was sitting.

    `commitTimestamp` beside `deployTimestamp` is diagnostic, not decoration: a commit made AFTER
    the deploy proves the deploy ran from a tree that was not committed yet, which is the ambiguity
    the tags could never settle. And `deployTimestamp` is the CHAIN's, where the manifests record the
    deploy script's clock - measured 2m55s late for BaoPauser, and shared across a whole batch of
    aggregators that were deployed at different moments."""

    chainId: int  # the chain. `chain` beside it is a label for reading and for the RPC alias
    chain: str
    address: str
    contractType: str
    source: str  # normalised and repo-qualified, resolvable at `commit`
    # Which manifest CLAIMED this deployment. Recovery knew it and threw it away, and without it
    # "is every contract this state file records now recorded" is a hand classification rather than a
    # query - which is what a deploy revision's coverage has to be before its tag check can retire. It
    # also derives the deploy tag: `deployments/<chain>/<file>.json` names `deploy/<chain>/<file>`.
    #
    # PLURAL, because 44 of the aggregators' addresses are in two manifests, and recording one of them
    # would be the arbitrary pick the merge refuses to make everywhere else. A list rather than a tuple
    # because `add` compares baselines whole, and a tuple read back from JSON is a list - which would
    # make a re-run of the same fact look like a conflicting one.
    stateFiles: list[str]
    commit: str
    commitTimestamp: str
    deployBlock: int
    deployTimestamp: str
    # The algorithm is in the NAME, not smuggled into the value as a prefix: a reader checking it runs
    # `cast keccak` and compares, with nothing to strip first.
    creationBytecodeKeccak256: str
    # What the commit alone does not settle, and every baseline carries. The compiler comes from the
    # pragma and whatever versions a machine has installed; the settings come from one forge release's
    # reading of that commit's foundry.toml. Both move under the record's feet - one deployed
    # contract's explorer record says `prague` where a rebuild here chose `osaka`, and both build the
    # deployed code - so a proof states what it was proved with.
    compiler: str
    # solc's own settings, minus `compilationTarget`, which is `source` and `contractType` said twice.
    settings: dict[str, object]
    # The closure the build read, each source as its git blob id, and the repository each blob lives
    # in: a blob id resolves only in the object store that holds it, and most of these are submodules.
    sources: dict[str, str]
    submodules: dict[str, str]
    # Each external library this contract was LINKED against, `<file>:<Library>` to its address, read
    # from the deployed runtime code at the offsets the build declared. Recorded rather than folded
    # into `creationBytecodeKeccak256` because an address is decided when the build is linked, not by
    # the source - the same reason that hash already excludes constructor arguments. Empty for a
    # contract that links nothing, which is most of them.
    libraries: dict[str, str]
    # What the constructor was given, ABI-encoded, as the deployment appended it to the creation
    # bytecode. Empty for a constructor that takes nothing.
    #
    # The ONLY deployment input here that the deployed contract does not carry: an immutable and a
    # library address are both readable from the runtime code, which is why neither is recorded and
    # both can be re-derived whenever they are wanted. An argument lives only in the creation
    # payload, which only the transaction that created the contract carries - so a baseline that does
    # not name it cannot be re-proved without reading the chain again, and the re-prove is deliberately
    # offline.
    constructorArguments: str


def key(chain_id: int, address: str) -> str:
    """The identity of a deployed contract, as one string.

    The chain is its ID, not a name: eight spellings covered four chains across these manifests
    (`Mainnet`/`mainnet`, `MegaETH`/`megaeth`), and a name is a label anyone can write differently. The
    id also caught a manifest recording `chainId: 0` for MegaETH where four others say 4326 - a defect
    no amount of name-matching would have seen.

    The address is lowercased because manifests checksum it, and two spellings of one address would
    otherwise become two baselines for one artefact."""
    return f"{chain_id}/{address.lower()}"


def identity_of(entry: Entry) -> tuple[int, str]:
    """The chain id and the address of a contract the record identifies, the parts of its `key`. An entry without
    either cannot be identified: `review` reports it as unreadable, and nothing after `review` meets one."""
    if not entry.chain_id or not entry.address:
        raise ValueError(
            f"{entry.manifest} ({entry.section}): the entry for {entry.name} has chain id {entry.chain_id!r} and "
            f"address {entry.address!r}, so it has no identity"
        )
    return entry.chain_id, entry.address


# Every tag the record derives starts with this, which is what lets one fetch take origin's version of
# exactly these tags and of no other.
DEPLOY_TAGS = "deploy/"

# Every temporary tag starts with this, followed by the commit it is on: `deploy-pending/<commit>`. A deployment
# tag is made on the default branch (`off_default_branch`), so a deploy recorded on another branch has none until
# that branch is merged. A branch can be rewritten, squashed or deleted before then, so a temporary tag keeps the
# deployed commit on origin until a deployment tag is on that commit. It is made lightweight: it names no deploy, and
# says nothing the deployment tag will not say.
PENDING_TAGS = "deploy-pending/"

# The one tag fetch, used by `verify-audit --pull`: every tag origin has, with origin's
# version of a deployment tag replacing the one held here. A plain `--tags` fetch refuses to replace a tag
# a clone already holds ("would clobber existing tag"), so a tag corrected in one clone would stop every
# other clone's fetch instead of reaching it. Only the deployment tags are forced: the record derives their
# names, so origin's copy is the shared one. Any other tag is its owner's, and a clash there is refused.
#
# TAGS ONLY. A refspec given on the command line replaces the remote's configured ones, so this leaves every
# `refs/remotes/origin/…` branch where it was. Where the branches are wanted too, `FETCH_BRANCHES` runs
# first: the two together fetch what a plain `git fetch --tags` did.
FETCH_TAGS = (
    "fetch",
    "--quiet",
    "--tags",
    "--no-recurse-submodules",
    "origin",
    f"+refs/tags/{DEPLOY_TAGS}*:refs/tags/{DEPLOY_TAGS}*",
)

# Origin's branches, by the remote's configured refspecs. The dependency alone: git's fetch otherwise follows
# any nested submodule that happens to be checked out and fails on a nested pin no remote holds.
FETCH_BRANCHES = ("fetch", "--quiet", "--no-recurse-submodules", "origin")


def _tag_prefix(state_file: str) -> str:
    """What every tag a state file derives starts with: `deploy/<chain>/<file>`.

    DERIVED, not agreed. A state file lives at `deployments/<chain>/<file>.json`, so the prefix is that
    path with the directory and the suffix removed - which makes "does this tag match the record"
    string equality rather than a naming convention someone has to keep, and puts the chain in the name
    for free."""
    return f"{DEPLOY_TAGS}{state_file.removeprefix('deployments/').removesuffix('.json')}"


# The last line of every annotated tag the tool makes. A stale tag ending with it is the tool's own, so it
# holds nothing the record cannot make again.
_TOOL_LINE = f"Recorded-in: {RECORD}"

# The form of every name the tool gives a tag (`derived_tags`): the state file's `_tag_prefix`, `@`, its deploy's
# first block time, then, where two commits' deploys begin in the same second, `@` and the commit's first 10
# characters. `path` is the state file's path under `deployments/`, without `.json`. `when` is all that follows
# it: what a deploy's tag keeps when its state file is renamed.
_TOOL_NAME = re.compile(
    rf"{re.escape(DEPLOY_TAGS)}(?P<path>.+)"
    r"(?P<when>@\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}Z(?:@[0-9a-f]{10})?)"
)

# The form of a deployment tag named by its commit: the state file's `_tag_prefix`, `@`, and the commit's first 10
# characters. The tool gives no tag such a name, and takes one as an earlier name only of a tag the record derives on
# that commit. `path` is as in `_TOOL_NAME`, and `folder` is its part up to the state file's own name.
_COMMIT_NAME = re.compile(
    rf"{re.escape(DEPLOY_TAGS)}(?P<path>(?P<folder>(?:[^@]+/)?)[^@/]+)(?P<commit>@[0-9a-f]{{10}})"
)


def _the_tools_own(repo_root: Path, tag: Tag) -> bool:
    """Whether the copy `tag` holds nothing the record cannot make again: it is lightweight, or annotated with the
    tool's last line. An annotated tag whose object is not here cannot be read, so it is not."""
    if tag.object == tag.commit:
        return True
    shown = subprocess.run(["git", "cat-file", "tag", tag.object], cwd=repo_root, capture_output=True, text=True)
    return shown.returncode == 0 and shown.stdout.rstrip().splitlines()[-1:] == [_TOOL_LINE]


def _seconds(timestamp: str) -> int:
    """An ISO 8601 timestamp from the record, as Unix seconds."""
    return int(datetime.fromisoformat(timestamp).timestamp())


def _deploy_span(built: list[Baseline]) -> tuple[Baseline, Baseline]:
    """The first and the last contract of a tag's deploy, by block."""
    by_block = sorted(built, key=lambda baseline: (baseline.deployBlock, baseline.deployTimestamp))
    return by_block[0], by_block[-1]


def _blocks(first: Baseline, last: Baseline) -> str:
    """The blocks a deploy spans, from its `first` contract to its `last`, as words."""
    if first.deployBlock == last.deployBlock:
        return f"block {first.deployBlock}"
    return f"blocks {first.deployBlock} to {last.deployBlock}"


def tag_message(built: list[Baseline], label: str) -> str:
    """What a deployment tag says about `built`, the contracts it covers: its label - the person's words on
    what was deployed, whose first line is what `git tag -n` and GitHub show - then the tool's lines. Blank
    lines around the label are not part of its words, as `label_errors` reads them.

    The tool's lines are git trailers, which `git for-each-ref --format=%(trailers)` reads. They say which
    blocks the deploy spans, and where the commit falls against it: at or before the first contract is the
    search's first pass; after the last, its second, where the deploy ran from changes committed only
    afterwards. They name the COMMIT, not the contracts: many contracts share one - twenty-two of harbor's -
    and deployed.json is where which-contracts is answered. No time is given: the first block's is the tag's
    date and is in its name, the last block's is the chain's, and the commit's is the commit's own."""
    first, last = _deploy_span(built)
    committed = _seconds(built[0].commitTimestamp)
    if committed <= _seconds(first.deployTimestamp):
        side = "before the deploy"
    elif committed > _seconds(last.deployTimestamp):
        side = "after the deploy, which ran from changes not yet committed"
    else:
        side = "during the deploy"
    return f"{label.strip()}\n\nDeployed-in: {_blocks(first, last)}\nCommitted: {side}\n{_TOOL_LINE}"


def tag_date(built: list[Baseline]) -> str:
    """The date a deployment tag carries: its deploy's first block's time. So the tag says when the deploy
    ran, and `git tag --sort=creatordate` lists deployment tags in deploy order, as their names sort."""
    return _deploy_span(built)[0].deployTimestamp


def linked_libraries(baselines: Iterable[Baseline]) -> set[str]:
    """The address, lowercase, of each library a contract of `baselines` links."""
    return {address.lower() for baseline in baselines for address in baseline.libraries.values()}


def derived_tags(baselines: Iterable[Baseline]) -> dict[str, list[Baseline]]:
    """Each tag the record derives, sorted by name, to every baseline it covers. They share one commit,
    and the deploy the tag describes spans their blocks.

    A tag is one state file's contracts from one commit, named `<prefix>@<time>`: the state file's
    `_tag_prefix`, and its deploy's first block time (`tag_date`) with each `:` as `-`, since a ref name
    cannot hold a colon. So the names sort in deploy order, and a reader sees when each deploy ran.

    One per state file, because a commit serves several: 25 such pairs across the aggregators' twelve
    recorded commits, since 44 of their addresses are described by two manifests.

    When two commits' deploys into one state file begin in the same second, each name gains `@` and its
    commit's first 10 characters, so neither is chosen over the other.

    `@` rather than `/`: `refs/tags/deploy/mainnet/v4-oracles` as a file blocks any directory of that
    name, so a further path segment cannot be created beside it. `@` keeps the time inside the last
    segment, where it can.

    A library, a contract another recorded contract links, neither makes nor dates a tag: on its own it names
    no deploy of the state file, as when a test run created it days before the deploy that linked it at its
    CREATE2 address. The review reports a library whose commit no tag holds in its history."""
    record = list(baselines)
    libraries = linked_libraries(record)
    groups: dict[tuple[str, str], list[Baseline]] = {}
    for baseline in record:
        if baseline.address.lower() in libraries:
            continue
        for state_file in baseline.stateFiles:
            groups.setdefault((_tag_prefix(state_file), baseline.commit), []).append(baseline)
    named: dict[str, list[tuple[str, list[Baseline]]]] = {}
    for (prefix, commit), built in groups.items():
        named.setdefault(f"{prefix}@{tag_date(built).replace(':', '-')}", []).append((commit, built))
    tags: dict[str, list[Baseline]] = {}
    for name, claims in named.items():
        if len(claims) == 1:
            tags[name] = claims[0][1]
        else:
            for commit, built in claims:
                tags[f"{name}@{commit[:10]}"] = built
    return dict(sorted(tags.items()))


def _prefix_of(name: str, prefixes: Iterable[str]) -> str | None:
    """The state file prefix `name` is a tag under, `<prefix>@…`, or None."""
    return next((prefix for prefix in prefixes if name.startswith(f"{prefix}@")), None)


def _commit_place(prefix: str, commit: str) -> str:
    """What a tag named by `commit` (`_COMMIT_NAME`) shares with the tag under `prefix` on that commit, when their
    state files are in one folder: the folder and the commit."""
    return f"{prefix.rpartition('/')[0]}/@{commit[:10]}"


def _gone_names(repo_root: Path, names: Iterable[str], record: list[Baseline]) -> dict[str, str]:
    """Those of `names` that the record does not derive and that are named as the tool names a tag (`_TOOL_NAME`):
    the tag of a deploy the record does not hold. And those named by a commit (`_COMMIT_NAME`), under a state file
    the record holds no contract of, where the record derives a tag on that commit for a state file of the same
    folder. With no such tag, one named by a commit is a person's.

    Each to what is true of its state file, as a sentence without its full stop: `deployments/` does not hold it; or
    the record holds no contract of it; or the record holds contracts of it, and derives no tag of this name.
    `deprecated/` is not read: a file kept there is gone from `deployments/` like one deleted."""
    prefixes = {_tag_prefix(state_file) for baseline in record for state_file in baseline.stateFiles}
    derived = derived_tags(record)
    on_commits = {_commit_place(_prefix_of(tag, prefixes) or "", built[0].commit) for tag, built in derived.items()}
    gone: dict[str, str] = {}
    for name in names:
        named = _TOOL_NAME.fullmatch(name)
        if named is None and _place(name, prefixes) in on_commits:
            named = _COMMIT_NAME.fullmatch(name)
        if named is None or name in derived:
            continue
        state_file = f"deployments/{named['path']}.json"
        if _prefix_of(name, prefixes) is not None:
            gone[name] = f"the record holds contracts of its state file, {state_file}, and derives no tag of this name"
        elif (repo_root / state_file).is_file():
            gone[name] = f"the record holds no contract of its state file, {state_file}"
        else:
            gone[name] = f"its state file, {state_file}, is not in deployments/"
    return gone


def _stale_names(repo_root: Path, names: Iterable[str], record: list[Baseline]) -> list[str]:
    """Those of `names` that are a deployment's and the record does not derive: under the prefix of a state file
    the record holds contracts for, but not a name it derives; or named as the tool names a tag, or by a commit the
    record derives a tag on (`_gone_names`)."""
    names = list(names)
    prefixes = {_tag_prefix(state_file) for baseline in record for state_file in baseline.stateFiles}
    derived = derived_tags(record)
    renamed = {name for name in names if name not in derived and _prefix_of(name, prefixes) is not None}
    return sorted(renamed | set(_gone_names(repo_root, names, record)))


def stale_tags(repo_root: Path, baselines: Iterable[Baseline]) -> list[str]:
    """The deployment tags held here that the record does not derive (`_stale_names`).

    A tag's name moves when the record gains an earlier contract under it, when its state file is renamed, and
    every tag named by the commit alone (`_COMMIT_NAME`) matches none. Each is an old name of the tag the record
    derives on its commit (`_replacing`). Those the tool replaces (`replaced_tags`) it deletes.

    A tag named as the tool names one, which the record derives no tag in place of, is the tag of a deploy the
    record does not hold: its state file is gone, or names its contracts no more. The tool deletes it where that
    loses nothing (`gone_tags`).

    Any other stale tag is the person's to delete: under a state file the record holds contracts for, and not named
    as the tool names one. Any other tag is left alone, so a hand-made `deploy/harbor-1.0.1` is not stale."""
    return _stale_names(repo_root, held_tags(repo_root), list(baselines))


def _replacing(record: list[Baseline], prefixes: set[str]) -> dict[tuple[str | None, str], str]:
    """Each tag the record derives that a stale name is an old name of, by where the stale name is (`_place`) and
    the commit it is on.

    Under the prefix of a state file the record holds contracts for, a stale name is an old name of that state
    file's tag on its commit: keyed by the prefix.

    A name of a state file that is gone is an old name of a deploy whose contracts another state file names, as
    after the file is renamed. With the deploy's time, it is an old name of the tag on its commit that ends as it
    does: keyed by that ending. Named by its commit, it is an old name of the tag on that commit for a state file of
    the same folder: keyed by the folder and the commit (`_commit_place`). Where the record derives several such
    tags, as when two state files name the contracts, none is keyed: which of them the name stands for cannot be
    told."""
    under: dict[tuple[str | None, str], str] = {}
    shared: dict[tuple[str | None, str], list[str]] = {}
    for tag, built in derived_tags(record).items():
        prefix = _prefix_of(tag, prefixes) or ""
        commit = built[0].commit
        under[(prefix, commit)] = tag
        for place in (tag.removeprefix(prefix), _commit_place(prefix, commit)):
            shared.setdefault((place, commit), []).append(tag)
    return {**under, **{place: tags[0] for place, tags in shared.items() if len(tags) == 1}}


def _place(name: str, prefixes: set[str]) -> str | None:
    """Where `_replacing` keys the stale name `name`: the prefix of its state file, where the record holds contracts
    for it; else its ending, as the tool names a tag (`_TOOL_NAME`); else its folder and commit, where it is named by
    a commit (`_COMMIT_NAME`); else None, which no key holds."""
    if (prefix := _prefix_of(name, prefixes)) is not None:
        return prefix
    if (named := _TOOL_NAME.fullmatch(name)) is not None:
        return named["when"]
    if (named := _COMMIT_NAME.fullmatch(name)) is not None:
        return f"{DEPLOY_TAGS}{named['folder']}{named['commit']}"
    return None


def replaced_tags(repo_root: Path, baselines: Iterable[Baseline], tags: dict[str, Tag] | None = None) -> dict[str, str]:
    """Each stale tag of `tags` - this clone's when not given - that the tool may delete, to the tag the
    record derives in its place.

    A REPLACED tag is on the same commit as the tag the record derives in its place (`_replacing`), and is the
    tool's own (`_the_tools_own`). The commit keeps its tag through the replacement, so deleting it loses
    nothing. Any other stale tag is not counted."""
    record = list(baselines)
    tags = held_tags(repo_root) if tags is None else tags
    prefixes = {_tag_prefix(state_file) for baseline in record for state_file in baseline.stateFiles}
    replacing = _replacing(record, prefixes)
    replaced: dict[str, str] = {}
    for name in _stale_names(repo_root, tags, record):
        replacement = replacing.get((_place(name, prefixes), tags[name].commit))
        if replacement is not None and _the_tools_own(repo_root, tags[name]):
            replaced[name] = replacement
    return replaced


def read_labels(repo_root: Path) -> dict[str, object]:
    """Each entry the labels file holds, by tag name, as written. No file holds none."""
    path = repo_root / LABELS
    if not path.is_file():
        return {}
    try:
        return tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as broken:
        raise UnreadableLabels(str(unreadable(LABELS, "TOML", broken))) from broken


def label_errors(labels: dict[str, object], derived: Iterable[str]) -> list[tuple[str, str]]:
    """(tag or entry, what is wrong) for each tag the record derives whose label is missing or cannot serve
    as one, and for each entry naming no tag the record derives - a misspelt or stale entry, whose text
    would otherwise go nowhere.

    A label is written as a git message is, without the blank lines around it, which `tag_message` leaves
    out too. Its first line is the title `git tag -n` and GitHub show. A blank line follows it, since git
    takes every line before the first blank one as the title, while `git tag -n` shows only the first. No
    line is longer than `_LINE_LIMIT`, so GitHub shows each one whole. A carriage return is refused: TOML
    turns line endings into line feeds, so one is an escape someone wrote, and a terminal prints over it.

    Every derived tag needs one, whatever other tags its commit has: a release tag keeps the commit, but
    is not dated as the deploy and does not say what was deployed."""
    errors: list[tuple[str, str]] = []
    known = list(derived)
    for tag in known:
        label = labels.get(tag)
        if tag not in labels:
            errors.append((tag, f"no label in {LABELS}"))
        elif not isinstance(label, str):
            errors.append((tag, "its label is not text"))
        elif not label.strip():
            errors.append((tag, "its label is empty"))
        elif "\r" in label:
            errors.append((tag, "its label holds a carriage return"))
        else:
            lines = label.strip().split("\n")
            if len(lines) > 1 and lines[1].strip():
                errors.append((tag, "its second line is not blank: a blank line separates the title from the rest"))
            errors += [
                (tag, f"its line {number} is {len(line)} characters, over {_LINE_LIMIT}")
                for number, line in enumerate(lines, start=1)
                if len(line) > _LINE_LIMIT
            ]
    errors += [(entry, "names no tag the record derives") for entry in labels if entry not in known]
    return errors


def label_error_lines(
    repo_root: Path, errors: list[tuple[str, str]], labels: dict[str, object], derived: dict[str, list[Baseline]]
) -> list[str]:
    """The lines that report `errors`, as `label_errors` gives them: `<tag or entry>: <what is wrong>` for each,
    indented as printed under the count of problems.

    A tag's name gives its deploy's time and nothing else. So under each tag whose label has no words - no entry,
    or an empty one - three further lines say what the record and the history hold of its deploy, for the person
    writing the label:

    - the blocks the deploy spans, as the tag's message gives them;
    - the contracts the tag covers, counted by type, the types in name order;
    - the oldest commit whose copy of the tag's state file holds the deploy's first contract, with its subject.
      That commit is made after the deploy, to record it, so its subject names the deploy. The tag's own commit
      is the one the deploy ran from, whose subject describes the step before. `-i` because the record and a
      state file can write one address in different letter case.

    A label in error that has words is its one line: the person who wrote them knows the deploy."""
    lines: list[str] = []
    for tag, problem in errors:
        lines.append(f"  {tag}: {problem}")
        label = labels.get(tag, "")
        if tag in derived and isinstance(label, str) and not label.strip():
            built = derived[tag]
            first, last = _deploy_span(built)
            types = Counter(baseline.contractType for baseline in built)
            counted = ", ".join(f"{count} {contract}" for contract, count in sorted(types.items()))
            state_file = next(path for path in first.stateFiles if tag.startswith(f"{_tag_prefix(path)}@"))
            adding = run_git(
                repo_root, "log", "--reverse", "--format=%H %s", "-i", f"-S{first.address}", "--", state_file
            ).splitlines()
            lines.append(f"    deployed in {_blocks(first, last)}")
            lines.append(f"    covering {len(built)} contract(s): {counted}")
            if adding:
                commit, _, subject = adding[0].partition(" ")
                lines.append(f"    its first contract was added to {state_file} by {commit[:10]}: {subject}")
            else:
                lines.append(f"    its first contract is in no commit of {state_file}")
    return lines


def add_labels(
    repo_root: Path,
    tags: Iterable[str],
    labels: dict[str, object],
    derived: dict[str, list[Baseline]],
    replaced: dict[str, str],
) -> dict[str, str]:
    """Add an entry to the labels file for each of `tags`, creating the file with a header when absent, and
    return what each entry says. The entries go at the end, an earlier deploy's first. Every line the person
    wrote, comments and layout included, stays as it was: `tomlkit` edits the file as it is written.

    An entry carries the words `labels` holds for the same deploy under a name the record no longer
    derives (`_earlier_entries`), so a renamed tag keeps its label. `replaced` is this clone's replaced tags
    (`replaced_tags`). The earlier entry stays until `--write` removes it (`replaced_labels`). With no such
    words, or with several that differ, the entry is empty, for the person to fill in. Words of several lines
    are written as a multi-line string, a line of the file for each."""
    held = held_tags(repo_root)
    added: dict[str, str] = {}
    for tag in tags:
        earlier = {
            text
            for entry, text in _earlier_entries(tag, derived, labels, held, replaced).items()
            if isinstance(text, str) and text.strip()
        }
        added[tag] = earlier.pop() if len(earlier) == 1 else ""
    path = repo_root / LABELS
    document = tomlkit.parse(path.read_text() if path.is_file() else _LABELS_HEADER)
    for tag in sorted(added, key=lambda name: (tag_date(derived[name]), name)):
        document.add(tag, tomlkit.string(added[tag], multiline="\n" in added[tag]))
    path.write_text(tomlkit.dumps(document))
    return added


def _earlier_entries(
    tag: str,
    derived: dict[str, list[Baseline]],
    labels: dict[str, object],
    held: dict[str, Tag],
    replaced: dict[str, str],
) -> dict[str, object]:
    """The entries of `labels` for `tag`'s deploy under a name the record no longer derives. Under `tag`'s state
    file: its name by commit alone, `<prefix>@<the commit's first 10 characters>`, or a tag held here on that
    commit. Under another state file, as after a rename: a tag held here that `tag` replaces (`replaced`, as
    `replaced_tags` gives this clone's)."""
    built = derived[tag]
    commit = built[0].commit
    prefix = _prefix_of(tag, map(_tag_prefix, built[0].stateFiles))
    return {
        entry: text
        for entry, text in labels.items()
        if entry not in derived
        and (
            replaced.get(entry) == tag
            or (
                entry.startswith(f"{prefix}@")
                and (entry == f"{prefix}@{commit[:10]}" or (entry in held and held[entry].commit == commit))
            )
        )
    }


def replaced_labels(
    repo_root: Path, labels: dict[str, object], derived: dict[str, list[Baseline]], replaced: dict[str, str]
) -> dict[str, str]:
    """The entries `--write` removes: each earlier entry of a deploy (`_earlier_entries`) whose words are
    exactly those of the deploy's own entry. They were carried to the new name, so nothing is lost. `replaced` is
    this clone's replaced tags (`replaced_tags`)."""
    held = held_tags(repo_root)
    return {
        entry: text
        for tag in derived
        if isinstance(labels.get(tag), str)
        for entry, text in _earlier_entries(tag, derived, labels, held, replaced).items()
        if isinstance(text, str) and text == labels[tag]
    }


def remove_labels(repo_root: Path, entries: dict[str, str]) -> list[str]:
    """Remove from the labels file each entry that is exactly one of `entries`, name and words both, and
    return their names, in the file's order. An entry goes whole, on as many lines as its value takes, and
    every other line stays byte for byte: comments, layout and the person's other entries."""
    path = repo_root / LABELS
    if not entries or not path.is_file():
        return []
    document = tomlkit.parse(path.read_text())
    removed = [name for name, words in document.items() if name in entries and words == entries[name]]
    for name in removed:
        document.remove(name)
    if removed:
        path.write_text(tomlkit.dumps(document))
    return removed


@dataclass(frozen=True)
class Tag:
    """A tag as one repository holds it."""

    object: str  # what the ref names: a tag object when annotated, the commit itself when lightweight
    commit: str  # the commit it resolves to


class OriginUnanswered(Exception):
    """Origin could not be asked for its tags. Its message is git's words, which say where it looked."""


class PushStopped(Exception):
    """git stopped a push before it reached any ref, so nothing changed on origin. Its message is git's
    words, whole: what stopped it, such as a submodule commit no remote holds, is in them."""


def origin_tags(repo_root: Path) -> dict[str, Tag]:
    """Every tag origin has, by name. Raises `OriginUnanswered` when origin cannot be asked.

    Git keeps a copy of each remote BRANCH (`refs/remotes/origin/…`) but none of the remote's tags: a
    fetched tag and one made here are the same thing in `refs/tags/`. So what origin holds can only be
    settled by asking it. An annotated tag is listed twice: the tag object, then a `^{}` line with the
    commit it resolves to."""
    listed = subprocess.run(["git", "ls-remote", "--tags", "origin"], cwd=repo_root, capture_output=True, text=True)
    if listed.returncode != 0:
        said = (listed.stderr or listed.stdout).strip()
        raise OriginUnanswered(said or f"git ls-remote exited {listed.returncode}")
    objects: dict[str, str] = {}
    commits: dict[str, str] = {}
    for line in listed.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            commits[name.removesuffix("^{}")] = sha
        elif name:
            objects[name] = sha
    return {name: Tag(found, commits.get(name, found)) for name, found in objects.items()}


def held_tags(repo_root: Path, under: str = DEPLOY_TAGS) -> dict[str, Tag]:
    """The tags this clone holds whose names start with `under`, by name: the deployment tags, unless another
    prefix is given."""
    listed = subprocess.run(
        [
            "git",
            "for-each-ref",
            "--format=%(refname:strip=2) %(objectname) %(objecttype) %(*objectname)",
            f"refs/tags/{under}",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    held: dict[str, Tag] = {}
    for line in listed.stdout.splitlines():
        name, found, kind, peeled = (line.split(" ") + [""])[:4]
        held[name] = Tag(found, peeled if kind == "tag" else found)
    return held


def pending_tags(tags: dict[str, Tag]) -> dict[str, str]:
    """Those of `tags` that are temporary tags, each to the commit it keeps: named `deploy-pending/<commit>`
    (`PENDING_TAGS`), and on that commit. The name is what makes one: an annotated tag so named keeps its commit as
    a lightweight one does. A tag under the prefix on another commit than its name gives, or named for no commit,
    is a person's."""
    return {name: tag.commit for name, tag in tags.items() if name == f"{PENDING_TAGS}{tag.commit}"}


def unkept_commits(baselines: Iterable[Baseline], tags: dict[str, Tag]) -> dict[str, list[str]]:
    """Each commit a tag the record derives is on that no deployment tag of `tags` is on, to the derived tags on
    it. A deployment tag on a commit keeps the commit, whatever deploy it names. A tag of any other kind is its
    owner's to move or delete, so it keeps none."""
    kept = {tag.commit for name, tag in tags.items() if name.startswith(DEPLOY_TAGS)}
    unkept: dict[str, list[str]] = {}
    for name, built in derived_tags(baselines).items():
        if built[0].commit not in kept:
            unkept.setdefault(built[0].commit, []).append(name)
    return unkept


def origin_heads(repo_root: Path) -> dict[str, str]:
    """Each branch origin has, by ref (`refs/heads/<name>`), to the commit at its tip. Raises
    `OriginUnanswered` when origin cannot be asked.

    Asked rather than read from `refs/remotes/origin/…`, which say where origin's branches were at this
    clone's last fetch: a branch since deleted there would vouch for a commit origin no longer holds."""
    listed = subprocess.run(["git", "ls-remote", "--heads", "origin"], cwd=repo_root, capture_output=True, text=True)
    if listed.returncode != 0:
        said = (listed.stderr or listed.stdout).strip()
        raise OriginUnanswered(said or f"git ls-remote exited {listed.returncode}")
    return {ref: tip for tip, _, ref in (line.partition("\t") for line in listed.stdout.splitlines() if line)}


def origin_default_branch(repo_root: Path) -> tuple[str, str] | None:
    """Origin's default branch, the one its HEAD names, and the commit at its tip. None when its HEAD names no
    branch, as in a repository nothing was pushed to. Raises `OriginUnanswered` when origin cannot be asked.

    Asked rather than read from `refs/remotes/origin/HEAD`, which says what origin's HEAD named when this clone
    last set it. git lists the branch as `ref: refs/heads/<name>`, then its tip, each followed by a tab and
    `HEAD`."""
    listed = subprocess.run(
        ["git", "ls-remote", "--symref", "origin", "HEAD"], cwd=repo_root, capture_output=True, text=True
    )
    if listed.returncode != 0:
        said = (listed.stderr or listed.stdout).strip()
        raise OriginUnanswered(said or f"git ls-remote exited {listed.returncode}")
    name = tip = ""
    for line in listed.stdout.splitlines():
        found, _, ref = line.partition("\t")
        if ref != "HEAD":
            continue
        if found.startswith("ref: refs/heads/"):
            name = found.removeprefix("ref: refs/heads/")
        else:
            tip = found
    return (name, tip) if name and tip else None


def held_objects(repo_root: Path, objects: Iterable[str]) -> set[str]:
    """Those of `objects` this clone holds. One that origin lists and this clone does not hold is one it has
    never fetched, and cannot read."""
    asked = list(dict.fromkeys(objects))
    found = subprocess.run(
        ["git", "cat-file", "--batch-check=%(objectname)"],
        cwd=repo_root,
        input="".join(f"{sha}\n" for sha in asked),
        capture_output=True,
        text=True,
        check=True,
    )
    return {line for line in found.stdout.splitlines() if not line.endswith(" missing")}


def _faults(repo_root: Path, held: Tag, built: list[Baseline], label: str) -> list[str]:
    """How the tag `held` differs from what the record derives for it from `built`, the contracts it
    covers, and its `label`: empty when it does not.

    Read from the tag's object, not from a ref, so it judges a copy origin holds as well as this clone's,
    once the object is here (`held_objects`).

    The date is compared, because it says when the deploy ran (`tag_date`). The tagger is not, so one
    another clone made is as good as one made here."""
    faults: list[str] = []
    if held.commit != built[0].commit:
        faults.append(f"it was on {held.commit[:10]}")
    if held.object == held.commit:
        faults.append("it was lightweight")
        return faults
    shown = subprocess.run(
        ["git", "cat-file", "tag", held.object], cwd=repo_root, capture_output=True, text=True, check=True
    ).stdout
    header, _, said = shown.partition("\n\n")
    # The tagger line ends with the time as Unix seconds and its zone: `tagger <name> <<email>> <time> <zone>`.
    tagger = next((line for line in header.splitlines() if line.startswith("tagger ")), "")
    dated = tagger.rsplit(" ", 2)[1] if tagger.count(" ") >= 2 else ""
    if said.strip() != tag_message(built, label):
        faults.append("its message was not the derived one")
    if dated != str(_seconds(tag_date(built))):
        faults.append(f"its date was not its deploy's, {tag_date(built)}")
    return faults


@dataclass(frozen=True)
class Made:
    """What `make_tags` did here."""

    created: list[str]
    corrected: list[tuple[str, str]]  # (tag, how it differed from what the record derives)
    unmade: list[tuple[str, str]]  # (tag, git's words)


def make_tags(repo_root: Path, baselines: Iterable[Baseline], labels: dict[str, str]) -> Made:
    """Make, here, each tag in `labels` that this clone lacks, and correct each one it holds that is not
    what the record derives. `push_to_origin` sends them; this touches nothing outside the clone.

    `labels` holds the derived tags whose labels are sound (`label_errors`), so a tag whose label is in
    error is left as it is: made, it would only be wrong.

    A tag is correct when it is annotated, on the recorded commit, carries `tag_message`, and is dated as
    its deploy (`tag_date`).

    Returns what it could not make as well, because `git tag` fails for reasons that matter: the commit
    absent from a shallow checkout, refs that are read-only. Swallowing those would leave the check red
    with nothing saying why."""
    held = held_tags(repo_root)
    created: list[str] = []
    corrected: list[tuple[str, str]] = []
    unmade: list[tuple[str, str]] = []
    for tag, built in derived_tags(baselines).items():
        if tag not in labels:
            continue
        here = held.get(tag)
        faults = [] if here is None else _faults(repo_root, here, built, labels[tag])
        if here is not None and not faults:
            continue
        # ANNOTATED. A lightweight tag has no message, and `git tag -n` then prints the COMMIT's subject
        # line instead - which describes whatever that commit was about and says nothing about why the
        # tag exists, while looking exactly like an annotation that does. DATED as its deploy's first
        # block (`tag_date`), through the committer date git gives a tag. `-f` writes over a tag that is
        # not correct, and creating one needs no other path. VERBATIM: git's default clean-up drops a line
        # starting with `#` as a comment, and the tag would then never be the one the record derives.
        done = subprocess.run(
            [
                "git",
                "tag",
                "-a",
                "-f",
                "--cleanup=verbatim",
                tag,
                "-m",
                tag_message(built, labels[tag]),
                built[0].commit,
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            env={**os.environ, "GIT_COMMITTER_DATE": tag_date(built)},
        )
        if done.returncode != 0:
            said = (done.stderr or done.stdout or "").strip()
            unmade.append((tag, said.splitlines()[-1] if said else f"git tag exited {done.returncode}"))
        elif here is None:
            created.append(tag)
        else:
            corrected.append((tag, ", ".join(faults)))
    return Made(created, corrected, unmade)


@dataclass(frozen=True)
class Pending:
    """What `write_pending_tags` did here."""

    made: list[tuple[str, list[str]]]  # (temporary tag, the tags the record derives on its commit)
    deleted: list[str]
    unmade: list[tuple[str, str]]  # (temporary tag, git's words)


def write_pending_tags(
    repo_root: Path, baselines: Iterable[Baseline], there: dict[str, Tag], *, making: bool
) -> Pending:
    """`--write`: make here each temporary tag the record wants, and delete here each one whose commit a
    deployment tag keeps. `push_to_origin` sends them and deletes them on origin; this touches nothing outside
    the clone.

    `there` holds the deployment tags that say which commits are kept: origin's, off the default branch, and this
    clone's own on it, which `--push` makes origin's (`off_default_branch`).

    `making` is whether this checkout makes temporary tags, which is off the default branch. There each commit a
    derived tag is on that no deployment tag of `there` is on (`unkept_commits`) gets its temporary tag. On the
    default branch the deployment tag itself is made, so no temporary one is.

    A temporary tag (`pending_tags`) is deleted once a deployment tag is on its commit both here and in `there`.
    With one in `there` alone, this clone has not taken it, and the commit would be left with no tag here. With
    one here alone, origin holds none, and the temporary tag is the one `making` makes.

    A tag held under a temporary name on another commit is a person's: git refuses to make the temporary tag over
    it, and its words are returned."""
    held = pending_tags(held_tags(repo_root, PENDING_TAGS))
    made: list[tuple[str, list[str]]] = []
    unmade: list[tuple[str, str]] = []
    for commit, derived in (unkept_commits(baselines, there) if making else {}).items():
        name = f"{PENDING_TAGS}{commit}"
        if name in held:
            continue
        # `--no-sign`: git set to sign every tag (`tag.gpgSign`) wants a message, and a lightweight tag has none.
        done = subprocess.run(["git", "tag", "--no-sign", name, commit], cwd=repo_root, capture_output=True, text=True)
        if done.returncode != 0:
            said = (done.stderr or done.stdout or "").strip()
            unmade.append((name, said.splitlines()[-1] if said else f"git tag exited {done.returncode}"))
        else:
            made.append((name, derived))
    kept = {tag.commit for tag in held_tags(repo_root).values()} & {
        tag.commit for name, tag in there.items() if name.startswith(DEPLOY_TAGS)
    }
    deleted = sorted(name for name, commit in held.items() if commit in kept)
    for name in deleted:
        subprocess.run(["git", "tag", "-d", name], cwd=repo_root, capture_output=True, text=True, check=True)
    return Pending(made, deleted, unmade)


def _reaches(repo_root: Path, commit: str, descendant: str) -> bool:
    """Whether `descendant`, a commit or ref, reaches `commit` here. git answers 0 for "reaches it" and 1 for
    "does not". Anything else reaches no commit either: a tag on a tree, or an object this clone does not
    hold, which no branch here contains."""
    return (
        subprocess.run(
            ["git", "merge-base", "--is-ancestor", commit, descendant], cwd=repo_root, capture_output=True
        ).returncode
        == 0
    )


def _origin_holds(repo_root: Path, commit: str, origin: dict[str, Tag], heads: dict[str, str]) -> bool | None:
    """Whether origin holds `commit`, from what origin lists now: the tips of its branches (`heads`) and the
    commits of its tags (`origin`), each read here. None when no tip or tag commit held here reaches it and
    origin lists one this clone does not hold: that one may reach it, and only a fetch can say."""
    candidates = list(dict.fromkeys([*heads.values(), *(tag.commit for tag in origin.values())]))
    held = held_objects(repo_root, candidates)
    if any(_reaches(repo_root, commit, candidate) for candidate in candidates if candidate in held):
        return True
    return None if len(held) < len(candidates) else False


def off_default_branch(repo_root: Path) -> str:
    """Why the deployment tags are not this checkout's to judge or to change, as a sentence without its full
    stop. Empty where they are.

    Every branch shares the tags, and each branch has its own record. The record that says what the tags are is
    the one at the tip of origin's default branch (`origin_default_branch`). So the tags are a checkout's only
    where that branch is checked out and reaches origin's tip of it. The record of any other checkout can be
    behind that one, ahead of it, or both. A tag it does not derive can be the tag of a deploy the default branch
    records, and a tag it derives can be of a deploy that never reaches the default branch.

    A detached HEAD is on no branch, whatever origin says, so origin is not asked for it. For a branch, raises
    `OriginUnanswered` when origin cannot be asked."""
    # `git symbolic-ref --quiet` exits 1, and prints nothing, when HEAD is detached.
    branch = run_git(repo_root, "symbolic-ref", "--quiet", "--short", "HEAD", none_found=1).strip()
    if not branch:
        return "HEAD is detached"
    default = origin_default_branch(repo_root)
    if default is None:
        return "origin's HEAD names no branch"
    name, tip = default
    if branch != name:
        return f"{branch} is checked out, and origin's default branch is {name}"
    if not _reaches(repo_root, tip, "HEAD"):
        return f"this clone's {name} does not contain origin's, which is at {tip[:10]}"
    return ""


@dataclass(frozen=True)
class Gone:
    """How the tool judges the deployment tag of a deploy the record does not hold (`gone_tags`)."""

    why: str  # what is true of the state file its name is of (`_gone_names`), as a sentence without its full stop
    kept: str  # why the tool keeps it, as a sentence without its full stop; empty when the tool deletes it
    yours: bool  # kept, and deleting it is the person's. A kept tag that is not is one the tool cannot judge yet.


def gone_tags(
    repo_root: Path, baselines: Iterable[Baseline], origin: dict[str, Tag], heads: dict[str, str]
) -> dict[str, Gone]:
    """Each deployment tag this clone or origin holds of a deploy the record does not hold (`_gone_names`), as the
    tool judges it. `origin` and `heads` are what origin listed (`origin_tags`, `origin_heads`).

    A name the record derives a tag in place of, in each copy held (`replaced_tags`), is not judged here: its
    deploy stays, under the name the record derives.

    The tool deletes such a tag only where that loses nothing:
    - every copy held, this clone's and origin's, is the tool's own (`_the_tools_own`), so no words of a person's
      go with it;
    - origin holds each copy's commit without the tag (`_origin_holds`): by a branch, or by a tag that is neither
      stale nor temporary (`PENDING_TAGS`). Each of those is one to be deleted, so it keeps no commit.

    Any other is kept. Deleting it is the person's when a copy is not the tool's own, or origin holds its commit by
    nothing else. Where the tool cannot judge, the tag stays the tool's to delete: origin lists an object this
    clone has not fetched, its copy of the tag or a commit that may reach the tag's. A fetch brings that object, so
    `verify-audit --pull` comes first."""
    record = list(baselines)
    held = held_tags(repo_root)
    names = {*held, *origin}
    gone = _gone_names(repo_root, names, record)
    stale = set(_stale_names(repo_root, names, record))
    staying = {name: tag for name, tag in origin.items() if name not in stale and not name.startswith(PENDING_TAGS)}
    fetched = held_objects(repo_root, [origin[name].object for name in gone if name in origin])
    replaced_here, replaced_there = replaced_tags(repo_root, record, held), replaced_tags(repo_root, record, origin)
    judged: dict[str, Gone] = {}
    for name, why in sorted(gone.items()):
        here_copy, there_copy = held.get(name), origin.get(name)
        if (here_copy is None or name in replaced_here) and (there_copy is None or name in replaced_there):
            continue
        kept, yours = "", False
        if here_copy is not None and not _the_tools_own(repo_root, here_copy):
            kept, yours = "This clone's copy has a message the tool did not write", True
        elif there_copy is not None and there_copy.object not in fetched:
            kept = "Origin's copy is an object this clone has never held"
        elif there_copy is not None and not _the_tools_own(repo_root, there_copy):
            kept, yours = "Origin's copy has a message the tool did not write", True
        else:
            for commit in dict.fromkeys(copy.commit for copy in (here_copy, there_copy) if copy is not None):
                holds = _origin_holds(repo_root, commit, staying, heads)
                if holds is None:
                    kept = (
                        f"Origin lists a commit this clone has not fetched, which may reach its commit, {commit[:10]}"
                    )
                    break
                if not holds:
                    kept = (
                        f"No branch on origin reaches its commit, {commit[:10]}, and no tag there but temporary"
                        " ones and those the record no longer derives"
                    )
                    yours = True
                    break
        judged[name] = Gone(why, kept, yours)
    return judged


def _leased_push(
    repo_root: Path, leases: dict[str, str], refspecs: list[str], *, set_upstream: bool
) -> dict[str, tuple[str, str]]:
    """Push `refspecs` to origin in one atomic push: origin takes every ref or none. Each tag in `leases` is
    leased on the object origin held when it was looked at - empty when it held none - so the push changes
    only the copy looked at, never one another clone put there since. A ref without a lease is pushed as git
    pushes it: a branch only moves forward. And git checks each submodule commit the pushed commits point
    to (`--recurse-submodules=check`): one that the submodule's remote-tracking refs do not reach stops the
    push, since CI could not fetch it. That check asks no remote and pushes no submodule. `set_upstream`
    sets each branch pushed to track origin's, as `git push -u` does; git sets it only when the push lands.

    Returns each refspec's destination ref's (flag, summary) as git's porcelain gives them: `*` new, `+`
    forced, `-` deleted, a space for a branch moved forward, `=` already there, anything else refused. One
    line per ref: `<flag>\\t<source>:<destination>\\t<summary>`, read by destination, which a deletion has
    alone. A push git stopped before it reached any ref prints no such line: it raises `PushStopped`, with
    git's whole complaint, since its last line alone ("the remote end hung up unexpectedly") says nothing of
    why."""
    done = subprocess.run(
        [
            "git",
            "push",
            "--porcelain",
            "--atomic",
            "--recurse-submodules=check",
            *(["--set-upstream"] if set_upstream else []),
            "origin",
            *(f"--force-with-lease=refs/tags/{tag}:{lease}" for tag, lease in leases.items()),
            *refspecs,
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    reported: dict[str, tuple[str, str]] = {}
    for line in done.stdout.splitlines():
        flag, _, rest = line.partition("\t")
        refs, _, summary = rest.partition("\t")
        reported[refs.partition(":")[2]] = (flag, summary)
    if done.returncode != 0 and not reported:
        raise PushStopped(done.stderr.strip() or f"git push exited {done.returncode}, and said nothing")
    complaint = (done.stderr.strip().splitlines() or [f"git push exited {done.returncode}"])[-1]
    # A refspec's destination follows its last colon; a refspec with none names its destination itself.
    return {ref: reported.get(ref, ("!", complaint)) for ref in (spec.rpartition(":")[2] for spec in refspecs)}


# How git's porcelain words a ref that failed only because another ref failed the atomic push: as git
# refuses it here, and as origin refuses it.
_FAILED_WITH_ANOTHER = ("(atomic push failed)", "(atomic push failure)")


@dataclass(frozen=True)
class Pushed:
    """What `push_to_origin` found, and what origin did with the push: all of it, or none. Origin changed only
    when every list here of what stops the push is empty, and so is `refused`."""

    # What stops the push: nothing is sent while any of these is not empty.
    to_pull: list[tuple[str, str]]  # (tag, what origin holds): taken first by `--pull`
    to_write: list[tuple[str, str]]  # (tag, how this clone's differs from what the record derives)
    waiting: list[tuple[str, str, list[str]]]  # (tag, its commit, the branches here holding it)
    behind: str  # origin's tip of the branch when this clone's branch does not contain it; empty otherwise
    # What origin did with the push.
    refused: list[tuple[str, str]]  # (tag or the branch, origin's reason): each ref that failed the push
    pushed: list[str]  # tags new on origin
    replaced: list[tuple[str, str]]  # (tag, how origin's copy differed from what the record derives), forced
    deleted: list[tuple[str, str]]  # (replaced tag, its replacement), deleted on origin
    gone: list[tuple[str, str]]  # (tag of a deploy the record does not hold, what is true of it), deleted on origin
    pending_pushed: list[str]  # temporary tags new on origin
    pending_deleted: list[str]  # temporary tags deleted on origin, each on a commit a deployment tag keeps
    branch_moved: bool  # origin's branch moved to this clone's tip
    upstream_set: bool  # the branch tracked nothing, and now tracks origin's


def push_to_origin(
    repo_root: Path,
    baselines: Iterable[Baseline],
    origin: dict[str, Tag],
    heads: dict[str, str],
    labels: dict[str, str],
    branch: str,
    *,
    with_tags: bool,
) -> Pushed:
    """Make origin hold `branch`, this clone's current branch, at its tip here, every tag the record derives
    as this clone holds it, no replaced tag, and no tag of a deploy the record does not hold which the tool
    deletes: in one atomic push, or not at all. Nothing here changes but what `git push -u` changes:
    `origin/<branch>`, and the upstream of a branch that tracks nothing.

    `with_tags` is whether the deployment tags are this checkout's (`off_default_branch`). Where they are not, no
    deployment tag is judged, sent or deleted. Each commit a derived tag is on that origin holds no deployment tag
    on (`unkept_commits`) is then kept by its temporary tag (`PENDING_TAGS`): origin's, or this clone's, which is
    sent by the rule of a deployment tag below. One that is not here is to write.

    A temporary tag origin holds (`pending_tags`) is deleted in the push once a deployment tag is on its commit
    when the push lands: one origin holds that this push leaves in place, or one this push sends. From any
    checkout: that is a fact about origin, the same whichever record is checked out.

    `origin` and `heads` are what origin listed (`origin_tags`, `origin_heads`), and every object `origin`
    lists for these tags is held here, so origin's copy is read and judged like this clone's (`_faults`).
    `labels` holds the label of every tag the record derives: a label in error stops the push before this.
    Only these tags are named, so a tag that has nothing to do with deployments never leaves this clone.

    Per tag:
    - origin holds what the record derives: as this clone's object, it is in place. As another object, or
      with none here, this clone should take it first - git's push refuses the same way - so it is to pull;
    - origin holds none, or a copy that is not what the record derives: this clone's is sent, if it is what
      the record derives, and is to write if it is not. Making or correcting a tag here is `--write`'s.

    A tag is sent only when origin holds its commit once the push lands: `branch` reaches it, or origin
    already holds it (`_origin_holds`). Any other would publish work nobody pushed, so it waits, naming the
    branches here that hold its commit. When only a fetch could say, it is to pull.

    `branch` goes to origin's branch of the same name, and only forward. When origin's branch is at a commit
    this clone's does not contain, it is behind: git would refuse it, and the record here may be older than
    origin's. Like `git push`, the push moves `origin/<branch>` here.

    A branch that tracks nothing (`branch.<b>.merge` unset) is set to track origin's by the same push
    (`--set-upstream`), as git's `push.autoSetupRemote` does, so an editor no longer offers to publish it. Such
    a branch is never "nothing to push": the push runs, with origin's refs up to date, to set it. A branch that
    tracks something is left alone, since `--set-upstream` would replace what it tracks.

    Each replaced tag origin holds (`replaced_tags`) is deleted in the same push. Its replacement is a tag
    the record derives, so origin holds it once the push lands.

    So is each tag of a deploy the record does not hold which the tool deletes (`gone_tags`), once this clone holds
    it no more. One this clone still holds is to write: deleting it here is `--write`'s.

    Nothing is sent while any tag is to pull, to write or waiting, or `branch` is behind; nor when origin
    already holds all of it. Otherwise one push carries the branch, each tag sent and each deletion
    (`_leased_push`), each tag leased on the copy `origin` listed. When origin refuses it, each ref that
    caused the refusal is named. A tag whose lease failed is asked about again, only to say why: its copy
    changed, which a pull takes, or git's reason."""
    record = list(baselines)
    held = held_tags(repo_root)
    # `git config --get` exits 1 when the key is not set.
    tracks = run_git(repo_root, "config", "--get", f"branch.{branch}.merge", none_found=1).strip() != ""
    tip_ref = f"refs/heads/{branch}"
    tip = run_git(repo_root, "rev-parse", "--verify", tip_ref).strip()
    to_pull: list[tuple[str, str]] = []
    to_write: list[tuple[str, str]] = []
    waiting: list[tuple[str, str, list[str]]] = []
    sending: list[tuple[str, str, list[str]]] = []  # (tag, the lease: what origin held, its copy's faults)

    def placed(tag: str, commit: str, lease: str, faults: list[str]) -> None:
        """A tag here on `commit` that origin lacks or holds wrong: sent where origin holds `commit` once the push
        lands, waiting where it does not, and to pull where only a fetch could say."""
        holds = _reaches(repo_root, commit, tip) or _origin_holds(repo_root, commit, origin, heads)
        if holds is None:
            to_pull.append((tag, f"origin lists a commit this clone has not fetched, which may reach {commit[:10]}"))
        elif holds:
            sending.append((tag, lease, faults))
        else:
            waiting.append((tag, commit, _contains(repo_root, "branch", commit)))

    for tag, built in (derived_tags(record) if with_tags else {}).items():
        here, there = held.get(tag), origin.get(tag)
        here_faults = ["it is not here"] if here is None else _faults(repo_root, here, built, labels[tag])
        if here is not None and there is not None and here.object == there.object:
            if here_faults:
                to_write.append((tag, ", ".join(here_faults)))
            continue
        there_faults = [] if there is None else _faults(repo_root, there, built, labels[tag])
        if there is not None and not there_faults:
            holding = "none" if here is None else "another"
            to_pull.append((tag, f"origin's copy is what the record derives, and this clone holds {holding}"))
            continue
        # a tag that is not here has the fault of not being here
        if here is None or here_faults:
            to_write.append((tag, ", ".join(here_faults)))
            continue
        placed(tag, here.commit, "" if there is None else there.object, there_faults)
    # Where the deployment tags are not sent, each commit origin holds none of them on is kept by its temporary tag.
    # A tag origin holds under that name on another commit is replaced, as a deployment tag origin holds wrong is.
    pending_here = pending_tags(held_tags(repo_root, PENDING_TAGS))
    for commit in {} if with_tags else unkept_commits(record, origin):
        name = f"{PENDING_TAGS}{commit}"
        there = origin.get(name)
        if there is not None and there.commit == commit:
            continue
        if name not in pending_here:
            to_write.append((name, "it is not here"))
            continue
        if there is None:
            placed(name, commit, "", [])
        else:
            placed(name, commit, there.object, [f"it is on {there.commit[:10]}, not the commit its name gives"])
    there_tip = heads.get(tip_ref)
    behind = "" if there_tip is None or _reaches(repo_root, there_tip, tip) else there_tip
    replaced = replaced_tags(repo_root, record, origin) if with_tags else {}
    judged_gone = gone_tags(repo_root, record, origin, heads) if with_tags else {}
    gone = {tag: judged for tag, judged in judged_gone.items() if not judged.kept}
    to_write += [(tag, judged.why) for tag, judged in gone.items() if tag in held]
    removing = [tag for tag in gone if tag in origin]
    # The commits a deployment tag is on once the push lands: each one origin holds that this push neither
    # deletes nor replaces, and each one this push sends.
    changing = {*replaced, *removing, *(tag for tag, _, _ in sending)}
    kept = {tag.commit for name, tag in origin.items() if name.startswith(DEPLOY_TAGS) and name not in changing}
    kept |= {held[tag].commit for tag, _, _ in sending if tag in held}
    unneeded = sorted(name for name, commit in pending_tags(origin).items() if commit in kept)
    if to_pull or to_write or waiting or behind:
        return Pushed(to_pull, to_write, waiting, behind, [], [], [], [], [], [], [], False, False)
    if not sending and not replaced and not removing and not unneeded and there_tip == tip and tracks:
        return Pushed([], [], [], "", [], [], [], [], [], [], [], False, False)

    deleting = [*replaced, *removing, *unneeded]
    leases = {
        **{tag: lease for tag, lease, _ in sending},
        **{tag: origin[tag].object for tag in deleting},
    }
    reported = _leased_push(
        repo_root,
        leases,
        [
            *(f"refs/tags/{tag}" for tag, _, _ in sending),
            *(f":refs/tags/{tag}" for tag in deleting),
            f"{tip_ref}:{tip_ref}",
        ],
        set_upstream=not tracks,
    )
    failed = {ref: summary for ref, (flag, summary) in reported.items() if flag not in ("*", "+", "-", " ", "=")}
    if failed:
        caused = {ref: why for ref, why in failed.items() if not why.endswith(_FAILED_WITH_ANOTHER)} or failed
        # Origin is asked again only to explain a tag it refused: unanswered, every ref is reported in git's words.
        try:
            now: dict[str, Tag] | None = origin_tags(repo_root) if any(ref != tip_ref for ref in caused) else None
        except OriginUnanswered:
            now = None
        refused: list[tuple[str, str]] = []
        for ref, why in caused.items():
            if ref == tip_ref:
                refused.append((branch, why))
                continue
            tag = ref.removeprefix("refs/tags/")
            there = None if now is None else now.get(tag)
            if now is not None and ("" if there is None else there.object) != leases[tag]:
                why = (
                    "origin's copy changed after this run looked at it. Run yarn verify-audit --pull, then"
                    " yarn verify-audit --push again"
                )
            refused.append((tag, why))
        return Pushed([], [], [], "", refused, [], [], [], [], [], [], False, False)
    new = [tag for tag, _, _ in sending if reported[f"refs/tags/{tag}"][0] == "*"]
    return Pushed(
        [],
        [],
        [],
        "",
        [],
        [tag for tag in new if not tag.startswith(PENDING_TAGS)],
        [(tag, ", ".join(faults)) for tag, _, faults in sending if reported[f"refs/tags/{tag}"][0] == "+"],
        sorted(replaced.items()),
        [(tag, gone[tag].why) for tag in removing],
        [tag for tag in new if tag.startswith(PENDING_TAGS)],
        unneeded,
        reported[tip_ref][0] in ("*", " "),
        not tracks,
    )


def unpublished_tags(repo_root: Path, baselines: Iterable[Baseline], origin: dict[str, Tag]) -> list[str]:
    """The deployment tags this clone holds that origin lacks or holds differently: what a push would
    send, or hold back for a commit origin lacks."""
    held = held_tags(repo_root)
    return [
        tag
        for tag in derived_tags(baselines)
        if tag in held and (tag not in origin or origin[tag].object != held[tag].object)
    ]


@dataclass(frozen=True)
class Deleted:
    """What `delete_replaced_tags` did here."""

    deleted: list[tuple[str, str]]  # (replaced tag, its replacement)
    kept: list[str]  # replaced tags kept, as their replacement is not in place


def delete_replaced_tags(repo_root: Path, baselines: Iterable[Baseline], in_place: set[str]) -> Deleted:
    """`--write`: delete here each replaced tag held here (`replaced_tags`) once its replacement is in place
    here. `in_place` is the tags the record derives that are correct here once `make_tags` has run. Nothing
    on origin changes: `push_to_origin` deletes them there."""
    deleted: list[tuple[str, str]] = []
    kept: list[str] = []
    for tag, replacement in replaced_tags(repo_root, baselines).items():
        if replacement not in in_place:
            kept.append(tag)
            continue
        subprocess.run(["git", "tag", "-d", tag], cwd=repo_root, capture_output=True, text=True, check=True)
        deleted.append((tag, replacement))
    return Deleted(sorted(deleted), kept)


@dataclass(frozen=True)
class OriginComparison:
    """How origin's deployment tags stand against the record and this clone."""

    lacking: list[str]  # tags the record derives that origin does not hold
    differing: list[str]  # tags the record derives that origin holds as another object than this clone's


def compare_with_origin(repo_root: Path, baselines: Iterable[Baseline], origin: dict[str, Tag]) -> OriginComparison:
    """Origin's deployment tags, as `origin_tags` listed them, against the record and this clone. A name the
    record no longer derives is `old_names`'s."""
    record = list(baselines)
    return OriginComparison(
        lacking=[tag for tag in derived_tags(record) if tag not in origin],
        differing=[tag for tag in unpublished_tags(repo_root, record, origin) if tag in origin],
    )


@dataclass(frozen=True)
class OldName:
    """A deployment tag under a name the record does not derive, held here, on origin, or both: the tag the record
    derives in its place when the tool replaces it, None otherwise; whether the tool's commands delete it as things
    stand; what is true of it, as sentences; and the commands that delete it, in the order to type them."""

    tag: str
    replacement: str | None
    deletes: bool
    said: list[str]
    steps: list[str]


def old_names(
    repo_root: Path,
    baselines: Iterable[Baseline],
    origin: dict[str, Tag],
    heads: dict[str, str],
    here: Here,
) -> list[OldName]:
    """Each deployment tag this clone or origin holds under a name the record does not derive, with the commands
    that delete it where it is held, typed where `here` says. `origin` and `heads` are origin's tags and branches as
    `origin_tags` and `origin_heads` list them.

    The tool replaces a tag only when it replaces every copy held (`replaced_tags`): each is on the commit of the tag
    the record derives in its place, and holds nothing the record cannot make again. Each copy is judged where it is
    held, as `--write` judges this clone's and `--push` origin's, so a copy that is not the tool's makes the tag the
    person's, and what is said of its message is said of that copy. Where the replacement is held too, deleting the
    old name loses nothing, so plain git deletes it. Where it is not, the tool's command puts the replacement there
    first: `--write` makes it here and deletes the old name, and `--push` sends it to origin and deletes the old name
    there, in one push, so `--write` runs before `--push`.

    A tag of a deploy the record does not hold is the tool's to delete where that loses nothing (`gone_tags`):
    `--write` deletes it here, then `--push` on origin, which pushes nothing while this clone holds it. Where the
    tool cannot judge it yet, the same commands delete it once it can: after `--pull`, when origin lists an object
    this clone has not fetched.

    Any other tag is the person's to delete, with git. Origin's copy goes first: while origin holds a tag, each fetch
    brings it back."""
    record = list(baselines)
    held = held_tags(repo_root)
    replaced_here = replaced_tags(repo_root, record, held)
    replaced_there = replaced_tags(repo_root, record, origin)
    gone = gone_tags(repo_root, record, origin, heads)
    prefixes = {_tag_prefix(state_file) for baseline in record for state_file in baseline.stateFiles}
    replacing = _replacing(record, prefixes)
    git = here.git(repo_root)
    found: list[OldName] = []
    for tag in _stale_names(repo_root, {*held, *origin}, record):
        on_here, on_there = tag in held, tag in origin
        if on_here and on_there:
            where = "This clone and origin hold it."
        elif on_there:
            where = "Only origin holds it."
        else:
            where = "Only this clone holds it."
        of_gone = gone.get(tag)
        if of_gone is not None and not of_gone.yours:
            # What the tool cannot judge is an object this clone has not fetched. A fetch brings origin's copy of the
            # tag here, where `--write` deletes it.
            pulling = of_gone.kept != ""
            found.append(
                OldName(
                    tag,
                    None,
                    of_gone.kept == "",
                    [
                        f"{tag}: {of_gone.why}.",
                        f"{of_gone.kept}, so the tool keeps it." if of_gone.kept else "The tool deletes it.",
                        where,
                    ],
                    [
                        *(["yarn verify-audit --pull"] if pulling else []),
                        *(["yarn verify-audit --write"] if on_here or pulling else []),
                        *(["yarn verify-audit --push"] if on_there else []),
                    ],
                )
            )
            continue
        # Each copy held, this clone's first, with the tag replacing it, or None when the tool does not replace it.
        judged = [
            (copies[tag], replaced.get(tag))
            for copies, replaced in ((held, replaced_here), (origin, replaced_there))
            if tag in copies
        ]
        theirs = next((copy for copy, replacing_it in judged if replacing_it is None), None)
        copy, replacement = judged[0] if theirs is None else (theirs, None)
        same_commit = replacing.get((_place(tag, prefixes), copy.commit))
        if replacement is not None:
            said = [f"{tag} is now {replacement}, on the same commit."]
        elif same_commit is not None:
            said = [
                f"{tag} is an old name of {same_commit}, on the same commit, with a message the tool did not write,"
                " so deleting it is yours."
            ]
        elif of_gone is not None:
            said = [f"{tag}: {of_gone.why}.", f"{of_gone.kept}, so deleting it is yours."]
        else:
            said = [
                f"{tag}: the record no longer derives it, nor a tag of its state file on its commit, so deleting it"
                " is yours."
            ]
        if on_here and on_there:
            said.append(f"{where} Delete it on origin first: while origin holds it, each fetch brings it back.")
        else:
            said.append(where)
        making = on_here and replacement is not None and replacement not in held
        sending = on_there and replacement is not None and replacement not in origin
        if making:
            said.append(f"{replacement} is not here, so the tool makes it, then deletes the old name.")
        if sending:
            said.append(
                f"Origin does not hold {replacement}, so the tool sends it and deletes the old name there, in one push."
            )
        deleting_here = []
        if on_here:
            deleting_here = ["yarn verify-audit --write" if making else f"{git} tag -d {tag}"]
        deleting_there = []
        if on_there:
            deleting_there = ["yarn verify-audit --push" if sending else f"{git} push origin --delete refs/tags/{tag}"]
        steps = [*deleting_here, *deleting_there] if making and sending else [*deleting_there, *deleting_here]
        found.append(OldName(tag, replacement, replacement is not None, said, steps))
    return found


def commit_reach(repo_root: Path, commit: str) -> str:
    """Where a commit lives in THIS checkout, which decides whether a baseline may name it.

    Purely local, and deliberately so: nothing here asks a remote. In CI the checkout holds exactly
    what was pushed, so "is it here" already answers "was it pushed" - with no network call, and with
    the tool needing no opinion about what anybody else can resolve. On a developer's machine the same
    question answers the weaker "is it in my tree", and CI is what catches the difference. That is the
    same bargain a formatter makes: it passes locally once you have fixed the file, and the build is
    what notices you never pushed it.

    Three answers:

    - `"reachable"` - a local branch, a remote branch or a tag here contains it, so this checkout can
      resolve it.
    - `"none"` - the object is here, but no ref reaches it: a stash entry, or a dangling commit. NEVER
      recordable. `git push` pushes refs, so nothing will ever carry it anywhere, and `git stash drop`
      destroys it - a downstream check is no safety net when the object can be gone before it runs.
    - `"absent"` - this repository does not have the commit at all. A force-push, an orphaning rebase,
      or garbage collection, leaving a baseline pointing at nothing. Distinguished from `"none"`
      because the remedy differs: fetch it, or the baseline is dead."""
    known = subprocess.run(
        ["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=repo_root, capture_output=True, text=True
    )
    if known.returncode != 0:
        return "absent"
    # A tag counts as well as a branch. It is the better ref for the job - it does not move and is not
    # deleted in the ordinary course of work - but either means this checkout can resolve the commit.
    # A remote branch counts as well as a local one: a clone has a local branch only for what it checked
    # out, and CI's checkout holds every other pushed branch as a remote branch.
    if _contains(repo_root, "branch", commit, "--all") or _contains(repo_root, "tag", commit):
        return "reachable"
    return "none"


def _contains(repo_root: Path, kind: str, commit: str, *scope: str) -> list[str]:
    """The branches or tags reaching `commit`, by name. Empty when none do. A git that cannot answer raises
    `GitFailed`, because an empty answer would report the commit as on no branch."""
    listed = run_git(repo_root, kind, *scope, "--contains", commit)
    return [line.lstrip("* ").strip() for line in listed.splitlines() if line.strip()]


def read_baselines(repo_root: Path) -> dict[str, Baseline]:
    """Every baseline this repository records, keyed by `key`. Absent file means none recorded yet -
    which is the ordinary state of a repo that has not started, not an error."""
    path = repo_root / RECORD
    if not path.is_file():
        return {}
    text = path.read_text()
    try:
        document = json.loads(text)
    except json.JSONDecodeError as broken:
        raise UnreadableRecord(broken, text) from broken
    version = document.get("schemaVersion")
    if version != SCHEMA_VERSION:
        raise UnknownSchema(f"{RECORD} declares schemaVersion {version!r}; this reads {SCHEMA_VERSION}")
    # Every field by name, and a field the record does not carry raises rather than defaulting: a
    # baseline that cannot say what built it is the gap this record exists to close, so it is not
    # readable as one that merely omits it.
    return {
        entry_key: Baseline(**{field.name: written[field.name] for field in fields(Baseline)})
        for entry_key, written in (document.get("baselines") or {}).items()
    }


def state_files_naming(entries: Iterable[Entry]) -> dict[str, list[str]]:
    """The state files that name each deployed contract, by `key`: each file once, in the order of `entries`, every
    entry the state files hold (`read_records`).

    A state file names a contract when one of its entries holds the contract's address and the file gives the
    chain's id. Whether the rest of the entry can be read makes no difference: an entry `review` reports as
    unreadable for its source path still names its address."""
    naming: dict[str, list[str]] = {}
    for entry in entries:
        if entry.chain_id and entry.address:
            files = naming.setdefault(key(entry.chain_id, entry.address), [])
            if entry.manifest not in files:
                files.append(entry.manifest)
    return naming


def out_of_step(
    baselines: dict[str, Baseline], entries: Iterable[Entry]
) -> tuple[list[Baseline], list[tuple[Baseline, list[str]]]]:
    """How the record differs from what the state files in `deployments/` say, `entries` being every entry they
    hold (`read_records`). Both lists in `key` order:

    - the baselines no state file names (`state_files_naming`): a deleted state file's, a moved one's, or those of
      entries removed from a state file that stays. `--write` drops them. A baseline whose address a state file
      holds without a usable chain id is not one: that address may be this chain's.
    - each baseline whose `stateFiles` are not the files that name its contract, with those files. `--write` lists
      them for it. After a state file is renamed, its contracts are named by the file under its new name."""
    said = list(entries)
    naming = state_files_naming(said)
    unplaced = {entry.address.lower() for entry in said if entry.address and not entry.chain_id}
    unnamed = [
        baselines[k] for k in sorted(baselines) if k not in naming and baselines[k].address.lower() not in unplaced
    ]
    moved = [
        (baselines[k], naming[k])
        for k in sorted(baselines)
        if k in naming and set(naming[k]) != set(baselines[k].stateFiles)
    ]
    return unnamed, moved


def dependency_baselines(repo_root: Path) -> dict[str, tuple[str, Baseline]]:
    """Every baseline the records of `repo_root`'s dependencies hold, keyed by `key`, each with the path of the
    dependency's checkout from `repo_root` and a closing `/`, which makes the baseline's paths `repo_root`'s. A contract
    a dependency deployed and proved, such as bao-base's pauser, can be run by this repository's proxies. A contract
    two checkouts' records hold is taken from the first `checkouts_by_repository` lists."""
    found: dict[str, tuple[str, Baseline]] = {}
    for checkouts in checkouts_by_repository(repo_root).values():
        for checkout in checkouts:
            if checkout == repo_root:
                continue
            prefix = f"{checkout.relative_to(repo_root).as_posix()}/"
            for entry_key, baseline in read_baselines(checkout).items():
                found.setdefault(entry_key, (prefix, baseline))
    return found


def add(baselines: dict[str, Baseline], baseline: Baseline) -> dict[str, Baseline]:
    """`baselines` with `baseline` added. Idempotent, and refuses to replace.

    Re-recording the same fact is a no-op, so a deploy re-run or a recovery pass that covers ground it
    already covered is safe. Recording something DIFFERENT for an address that already has a baseline
    is refused: the artefact at that address never changed, so the two claims cannot both be true and
    this is not the place to decide which is."""
    entry_key = key(baseline.chainId, baseline.address)
    existing = baselines.get(entry_key)
    if existing is not None and existing != baseline:
        raise Conflict(
            f"{entry_key} is already recorded as {existing.contractType} from {existing.commit[:10]}; "
            f"refusing to replace it with {baseline.contractType} from {baseline.commit[:10]}"
        )
    return {**baselines, entry_key: baseline}


def write_baselines(repo_root: Path, baselines: dict[str, Baseline]) -> None:
    """Write the record, sorted by key.

    Sorted so that two deploys racing collide as two disjoint ADDITIONS a human can resolve by eye,
    rather than as a reordering of the whole file. A trailing newline because every other file in the
    tree has one and a diff that says "no newline at end of file" wastes a reader's attention.

    Written through a temporary file and renamed, because callers write it REPEATEDLY - a recovery run
    saves after each contract it verifies, so a run over 85 of them that is interrupted keeps what it
    proved rather than losing all of it. A rename is atomic, so an interrupted write leaves the
    previous complete file rather than half of the new one."""
    document = {
        "schemaVersion": SCHEMA_VERSION,
        # `asdict` IS the file's shape: a field is named once, and that name serves both sides.
        "baselines": {entry_key: asdict(baselines[entry_key]) for entry_key in sorted(baselines)},
    }
    final = repo_root / RECORD
    pending = final.with_suffix(final.suffix + ".pending")
    pending.write_text(json.dumps(document, indent=2) + "\n")
    pending.replace(final)


# ── reviewing: what the manifests say against what the record holds ────────────────────────────────


@dataclass(frozen=True)
class Review:
    """What a repository's manifests and its record say about each other."""

    recorded: list[Baseline]  # a baseline whose contract a manifest still names
    unrecovered: list[Entry]  # deployed, with no baseline yet
    unreadable: list[Problem]  # a manifest path that cannot be normalised
    orphaned: list[Baseline]  # every other baseline: no manifest entry that can be identified names its contract
    # The state files that name each deployed contract (`state_files_naming`), and how the record differs from them
    # (`out_of_step`): the baselines no state file names, which `--write` drops, and each baseline with the state
    # files that name its contract where they are not its `stateFiles`, which `--write` lists for it.
    naming: dict[str, list[str]]
    unnamed: list[Baseline]
    moved: list[tuple[Baseline, list[str]]]
    conflicts: list[Problem]  # two manifests describing one address differently, one row per address
    # (baseline, reach) for every recorded commit THIS checkout cannot resolve — see `commit_reach`.
    # The reach is carried rather than a boolean because the remedy differs: a commit on no ref has to
    # be put on one, and an absent commit has to be fetched. In CI the checkout holds only what was
    # pushed, so this is also what catches a record pushed without the commits it names.
    unreachable: list[tuple[Baseline, str]]
    # (baseline, the recorded inputs that no longer resolve). The record names every source by its git
    # BLOB at the commit that built it, so this asks whether that commit still holds those exact bytes.
    inputs_missing: list[tuple[Baseline, list[str]]]
    # (baseline, the inputs this clone cannot look at) - inside a submodule whose repository has no
    # checkout anywhere in the tree. Separate from missing because a partial checkout is not a defect,
    # and failing on it would fail every developer's build for a clone only CI makes.
    inputs_unchecked: list[tuple[Baseline, list[str]]]
    # Each tag the record derives that is not held here, to the baselines it covers. The tag keeps its
    # commit: a branch holding it is not preservation, since branches move, are force-pushed and are
    # deleted when work merges, where a tag does none of those. It also names the deploy - dated as it, and
    # saying what was deployed - so another tag on the same commit, such as a release, does not stand in.
    missing_tags: dict[str, list[Baseline]]
    # (baseline, what its source actually declares) where the two disagree, `None` when the source
    # declares no single contract. A deployment record is a record of a DEPLOYMENT, so its contract
    # name is the name at deploy time and the source at that commit declares exactly that. Twelve of
    # the aggregators' eighty-three disagree, every one a rewrite after a rename.
    misnamed: list[tuple[Baseline, str | None]]
    # (tag, how it differs) for each deployment tag held here that is not what the record derives - see
    # `make_tags` for what correct means. A tag on each recorded commit is not enough: a wrong one is dated
    # otherwise than its deploy, or says the wrong thing. Only tags whose labels are sound; one in error is
    # reported once, in `label_errors`.
    wrong_tags: list[tuple[str, str]]
    # (tag or entry, what is wrong) - see `label_errors`.
    label_errors: list[tuple[str, str]]
    # The lines that report `label_errors` - see `label_error_lines`.
    label_error_lines: list[str]
    # The deployment tags held here that the record no longer derives - see `stale_tags`.
    stale_tags: list[str]
    # (baseline, state file, `<file>:<Library>`, address) for each library a recorded contract links that a state
    # file recording the contract does not record. A deploy records the libraries it linked in the state file it
    # writes, where the check reads every deployed contract: one left out is one nothing proves.
    unrecorded_libraries: list[tuple[Baseline, str, str, str]]
    # Each library whose commit no deployment tag the record derives holds in its history. A library makes no tag
    # of its own, so a tag on a commit descending from the library's is what keeps the library's commit.
    untagged_libraries: list[Baseline]


_Pending = TypeVar("_Pending")


def drop(pending: dict[str, _Pending], account: list[Problem], entry_key: str, entry: Entry, reason: str) -> None:
    """Take a contract out of a run and record why, in ONE call so neither can happen without the other.

    Every stage of a recovery narrows what is still being looked for - an entry that cannot be keyed, a
    chain that will not answer for an address, a screen no constructor bears out - and each narrowing was
    two statements: remove it, then append a row. A `continue` between them is all it takes for a contract
    to leave without a trace, which is what happened to both mainnet BTC aggregators: they left on a
    screen and were reported as though nothing in the repository had built them.

    `entry_key` need not be in `pending`. The stages BEFORE the search have nothing to remove, and they
    are exactly the ones whose reasons were reduced to a count at the top of the run - so one call serves
    both, and there is no second way to record a drop that could fall out of step with this one."""
    pending.pop(entry_key, None)
    account.append(Problem(entry, reason))


def _inputs_gone(
    repo_root: Path, baselines: list[Baseline], placed: dict[str, dict[str, tuple[str, Path | None]]]
) -> tuple[list[tuple[Baseline, list[str]]], list[tuple[Baseline, list[str]]]]:
    """Which recorded inputs no longer resolve, and which this clone cannot look at.

    `creationBytecodeKeccak256` states that these inputs produce that bytecode, and nothing has ever
    asked again. Rebuilding to check costs minutes; this asks the cheap half of the same question - are
    the INPUTS still what was built - and with the compiler and the settings pinned in the record, and
    solc deterministic, identical inputs mean identical output.

    It asks the STRONG form: does this path at this commit still hold these bytes. Whether the blob
    exists somewhere is a weaker question that a rewritten history passes, because the object survives
    in the odb while the tree at that commit says something else.

    A source inside a submodule is resolved against the gitlink THE RECORD holds for it, never the
    submodule's tip - the same routing that wrote the blob ids, so the question matches the answer.
    `placed` gives, per baseline key, the submodules its sources live in as `placement` takes them.

    One `git cat-file` per holding repository, not per source: eighty-three baselines naming thirty-two
    sources each is two and a half thousand lookups, asked as about thirty."""
    unchecked_by: dict[int, list[str]] = {}
    by_holder: dict[Path, list[tuple[int, str, str, str]]] = {}
    for index, baseline in enumerate(baselines):
        submodules = placed[key(baseline.chainId, baseline.address)]
        for path, blob in sorted(baseline.sources.items()):
            _, holder, at, inside = placement(repo_root, baseline.commit, path, submodules)
            if holder is None:
                unchecked_by.setdefault(index, []).append(path)
                continue
            by_holder.setdefault(holder, []).append((index, path, f"{at}:{inside}", blob))
        for path, (gitlink, holder) in sorted(submodules.items()):
            if holder is None:
                unchecked_by.setdefault(index, []).append(path)
                continue
            by_holder.setdefault(holder, []).append((index, path, gitlink, gitlink))

    missing_by: dict[int, list[str]] = {}
    for holder, asked in by_holder.items():
        answered = subprocess.run(
            ["git", "cat-file", "--batch-check"],
            cwd=holder,
            input="\n".join(expression for _, _, expression, _ in asked) + "\n",
            capture_output=True,
            text=True,
        ).stdout.splitlines()
        for position, (index, path, _, expected) in enumerate(asked):
            # An unanswered line is counted as missing rather than skipped: `--batch-check` answers one
            # line per input, so a short read means something is wrong, and passing it would be silent.
            said = answered[position] if position < len(answered) else "missing"
            if said.endswith(" missing") or said.split()[0] != expected:
                missing_by.setdefault(index, []).append(path)

    return (
        [(baselines[index], paths) for index, paths in sorted(missing_by.items())],
        [(baselines[index], paths) for index, paths in sorted(unchecked_by.items())],
    )


def review(repo_root: Path, *, ignoring_the_record: bool = False) -> Review:
    """Compare every deployed contract a repository records against the baselines it holds.

    UNNAMED is the one with teeth, and it is why a manifest entry cannot be removed quietly, with no git
    history read: deleting an entry leaves its baseline for a contract no state file names. harbor did
    exactly that - eleven `Minter_v2` implementations dropped in one commit when they were redeployed,
    still on chain, and nothing in the file says what built them. The check fails on such a baseline until
    the entry is put back, or `--write` drops the baseline.

    UNRECOVERED is a backlog, not a fault. Every repository starts with all of them, so failing on it
    would make the check red on the day it lands and red for as long as the backlog takes - which is
    how a check stops being read. It is reported and counted instead."""
    said = read_records(repo_root)
    entries, unreadable = normalise(said, repo_root)
    # A deployed contract IS a chain and an address, so an entry missing either cannot be keyed - and
    # an entry that cannot be keyed would silently vanish from every count, which is the failure this
    # whole model exists to remove. Both gaps are real in one file: `megaeth/v4-oracles.json` records
    # `chainId: 0` where four other manifests say 4326, and carries five entries whose `address` is an
    # empty string beside the deployed ones.
    unreadable = list(unreadable)
    identified: list[Entry] = []
    for entry in entries:
        if not entry.chain_id:
            unreadable.append(
                Problem(entry, f"chainId is {entry.recorded_chain_id!r}, so the chain cannot be identified")
            )
        elif not entry.address:
            unreadable.append(Problem(entry, "the record gives no address, so the contract cannot be identified"))
        else:
            identified.append(entry)
    # `ignoring_the_record` is what REGENERATION is: the manifests read as if nothing were recorded, so
    # every identified contract is a candidate again. It must not merely discard the record after
    # reading it - a mode whose purpose is replacing an unreadable record cannot begin by parsing one -
    # so the read does not happen at all, and every question below that asks about baselines answers
    # empty by itself.
    baselines = {} if ignoring_the_record else read_baselines(repo_root)
    unnamed, moved = out_of_step(baselines, said)
    claimed = {key(*identity_of(e)) for e in identified}
    # Over EVERY identified entry, not only the unrecorded ones. Merging just the ones without a baseline
    # meant a disagreement about a RECORDED address was never computed, so a complete record drove the
    # count to zero - and zero read as health. What the manifests say about each other cannot depend on
    # how much of the record happens to be filled in.
    merged, conflicts = _by_address(identified)
    # A contract a dependency deployed is proved by the dependency's record, so it is not looked for here: this
    # repository's history never built it.
    elsewhere = dependency_baselines(repo_root)
    unrecovered = [
        entry
        for entry in merged
        if key(*identity_of(entry)) not in baselines and key(*identity_of(entry)) not in elsewhere
    ]
    # Asked once per distinct COMMIT, not once per baseline: twelve commits carry the aggregators'
    # eighty-three records, so this is twelve `--contains` calls rather than eighty-three. Every one of
    # them local - a review touches no remote at all.
    reaches = {commit: commit_reach(repo_root, commit) for commit in {b.commit for b in baselines.values()}}
    # Only where the commit is present, for the reason `misnamed` gives below: a baseline whose commit
    # this repository has lost would report every one of its sources as missing too, sending the reader
    # after thirty-two files when the finding is one lost commit.
    present = [baselines[k] for k in sorted(baselines) if reaches[baselines[k].commit] != "absent"]
    # Where each present baseline's submodules are read, as `placement` takes them.
    #
    # Only a submodule some recorded source lives in. A baseline names thirty-two gitlinks and compiles
    # from three of them; the rest are pins of dependencies the build never read, and the aggregators
    # hold three that are not even checked out - so checking all of them warns on every build about
    # something nobody can act on. What reproduces the bytecode is the SOURCES plus the pinned compiler
    # and settings, so a submodule that supplied none of them cannot change the answer, which recovery
    # demonstrates by building while reporting exactly those three unplaced.
    #
    # Each gitlink is THE RECORD's, and its checkout is the first `checkouts_of` offers that holds it: a
    # gitlink names a commit, and any checkout of that repository holding it gives the same bytes. That
    # is what reads harbor's 153 records built from `lib/bao-base-audit-2025-07` - bao-base at the audit
    # tag, a mount since removed from the tree - out of `lib/bao-base`. When none holds it, the first
    # checkout of the repository that exists is taken anyway, so the commit is asked for there and
    # reported missing: a pin that went away. None only when the tree has no checkout of the repository
    # at all, which is a clone that cannot answer.
    #
    # Parents before children, so a nested submodule is looked for from its parent's checkout at the
    # parent's gitlink. Resolved once per distinct commit and submodule set, not per baseline: ten
    # commits carry harbor's 154 records.
    checkouts = checkouts_by_repository(repo_root)
    resolved: dict[tuple[str, tuple[tuple[str, str], ...]], dict[str, tuple[str, Path | None]]] = {}
    placed: dict[str, dict[str, tuple[str, Path | None]]] = {}
    for baseline in present:
        question = (
            baseline.commit,
            tuple(
                sorted(
                    (path, gitlink)
                    for path, gitlink in baseline.submodules.items()
                    if any(source.startswith(f"{path}/") for source in baseline.sources)
                )
            ),
        )
        if question not in resolved:
            submodules: dict[str, tuple[str, Path | None]] = {}
            for path, gitlink in sorted(question[1], key=lambda item: len(item[0])):
                _, parent_repo, parent_commit, inside = placement(repo_root, baseline.commit, path, submodules)
                checkout = None
                if parent_repo is not None:
                    for candidate in checkouts_of(parent_repo, parent_commit, inside, checkouts):
                        if holds(candidate, gitlink):
                            checkout = candidate
                            break
                        if checkout is None and (candidate / ".git").exists():
                            checkout = candidate
                submodules[path] = (gitlink, checkout)
            resolved[question] = submodules
        placed[key(baseline.chainId, baseline.address)] = resolved[question]
    inputs_missing, inputs_unchecked = _inputs_gone(repo_root, present, placed)
    # The name check reads a source's bytes at its commit, so it asks only where those ARE the recorded
    # bytes. A source not checked, or not what was built, is already reported as that; its name at the
    # commit would be a finding about some other file than the one deployed.
    inputs_reported: dict[str, set[str]] = {}
    for baseline, paths in (*inputs_missing, *inputs_unchecked):
        inputs_reported.setdefault(key(baseline.chainId, baseline.address), set()).update(paths)
    # The tags compared with what the record derives, and the labels they need, all from this clone.
    record = list(baselines.values())
    derived = derived_tags(record)
    labels = read_labels(repo_root)
    errors = label_errors(labels, derived)
    in_error = {tag for tag, _ in errors}
    held = held_tags(repo_root)
    wrong: list[tuple[str, str]] = []
    for tag, built in derived.items():
        if tag in held and tag not in in_error:
            if faults := _faults(repo_root, held[tag], built, str(labels[tag])):
                wrong.append((tag, ", ".join(faults)))
    # Each state file's libraries, as (state file, address), as the files say them: whether a file records an address
    # does not depend on whether its path can be normalised. A recorded contract's links are checked against the state
    # files that record the contract.
    libraries_held = {
        (entry.manifest, entry.address.lower()) for entry in said if entry.section == "libraries" and entry.address
    }
    # Every commit a derived tag's commit holds in its history, read in one `git rev-list`, over the commits this
    # clone has: a library's commit is kept when it is one of them. A commit this clone lacks is `unreachable`.
    tagged = sorted({built[0].commit for built in derived.values() if reaches[built[0].commit] != "absent"})
    kept = (
        set(
            subprocess.run(
                ["git", "rev-list", *tagged], cwd=repo_root, capture_output=True, text=True, check=True
            ).stdout.split()
        )
        if tagged
        else set()
    )
    libraries = linked_libraries(record)
    return Review(
        untagged_libraries=[
            baselines[k]
            for k in sorted(baselines)
            if baselines[k].address.lower() in libraries
            and reaches[baselines[k].commit] != "absent"
            and baselines[k].commit not in kept
        ],
        unrecorded_libraries=[
            (baselines[k], state_file, library, address)
            for k in sorted(baselines)
            if k in claimed
            for state_file in baselines[k].stateFiles
            for library, address in sorted(baselines[k].libraries.items())
            if (state_file, address.lower()) not in libraries_held
        ],
        wrong_tags=wrong,
        label_errors=errors,
        label_error_lines=label_error_lines(repo_root, errors, labels, derived),
        stale_tags=stale_tags(repo_root, record),
        missing_tags={tag: built for tag, built in derived.items() if tag not in held},
        recorded=[baselines[k] for k in sorted(baselines) if k in claimed],
        unrecovered=unrecovered,
        unreadable=unreadable,
        orphaned=[baselines[k] for k in sorted(baselines) if k not in claimed],
        naming=state_files_naming(said),
        unnamed=unnamed,
        moved=moved,
        conflicts=conflicts,
        inputs_missing=inputs_missing,
        inputs_unchecked=inputs_unchecked,
        unreachable=[
            (baselines[k], reaches[baselines[k].commit])
            for k in sorted(baselines)
            if reaches[baselines[k].commit] != "reachable"
        ],
        # Only where the commit is present: a baseline whose commit this repository has lost cannot be
        # read at all, and `unreachable` already says so. Reporting it twice, once as "absent" and
        # once as "declares nothing", would send the reader after the wrong fix.
        misnamed=[
            (baselines[k], declared)
            for k in sorted(baselines)
            if reaches[baselines[k].commit] != "absent"
            and baselines[k].source not in inputs_reported.get(k, set())
            and (declared := declared_in(repo_root, baselines[k].commit, baselines[k].source, placed[k]))
            != baselines[k].contractType
        ],
    )


# The fields a disagreement is reported for. `normalised_path` is deliberately absent: it is DERIVED
# from `recorded_path`, so reporting it too says one thing twice - twenty-two lines for eleven
# disagreements, in the aggregators. It follows its source instead.
_MERGED = ("name", "recorded_path", "deployed_at")


def _by_address(entries: Iterable[Entry]) -> tuple[list[Entry], list[Problem]]:
    """One entry per deployed contract, and the disagreements between the manifests describing it.

    A contract is often described by two manifests: 44 of the aggregators' 85 addresses are in both
    `v3-aggregators.json` and `v3-oracles.json`, and only the first carries `deploymentTime`. Listed
    separately they became two things to recover, one of which reported "no deployment time recorded"
    while the time sat in the other row - 64 of 152 outcomes in the first run.

    It is the same rule as everywhere else here: the ADDRESS is the identity of a deployed contract, so
    two rows about one address are two descriptions of one thing, not two things.

    A field one manifest supplies and the other omits is taken. A field they give DIFFERENTLY is a
    disagreement about one immutable artefact: it is reported, and left UNSET. Keeping the first was
    letting manifest filename order decide, silently - and there is no right pick, because the older
    manifest recorded the path the file had before it moved. Recovery finds the real one at the
    baseline commit by contract name, so nothing needs the guess."""
    merged: dict[str, Entry] = {}
    # Per address, per contested field, every description of it in the order met - so ONE row can name
    # them all. Collected rather than formatted where the disagreement is found, because the row belongs
    # to the MERGED entry, and that only knows every manifest describing the address once the merge ends.
    disagreements: dict[str, dict[str, list[tuple[str, object]]]] = {}
    # The FIRST manifest to claim each field of each address, with its value, and the fields that have
    # been contested. Comparing against what is HELD is not enough once three manifests describe one
    # address: a disagreement unsets the field, so the third row meets an empty value, `ours or theirs`
    # takes it, and the reader is told about one disagreement while a third description quietly becomes
    # the answer. A claim survives being contested, so every later description is judged against it.
    claimed: dict[str, dict[str, tuple[str, object]]] = {}
    contested: dict[str, set[str]] = {}
    for entry in entries:
        entry_key = key(*identity_of(entry))
        claims = claimed.setdefault(entry_key, {})
        disputed = contested.setdefault(entry_key, set())
        held = merged.get(entry_key)
        if held is None:
            # Every entry that leaves here knows which manifests describe it, so a report never has to
            # ask again - one for most, and for the contested ones all of them, in the order met.
            merged[entry_key] = replace(entry, manifests=(entry.manifest,))
            for field in _MERGED:
                if value := getattr(entry, field):
                    claims[field] = (entry.manifest, value)
            continue
        settled: dict[str, object] = {
            "manifests": held.manifests + tuple(m for m in (entry.manifest,) if m not in held.manifests)
        }
        for field in _MERGED:
            theirs = getattr(entry, field)
            claim = claims.get(field)
            if theirs and claim is None:
                claims[field] = (entry.manifest, theirs)
            elif theirs and claim is not None and claim[1] != theirs:
                # Seeded with the CLAIM, so the row carries the description being disagreed with and not
                # only the ones that disagree.
                disagreements.setdefault(entry_key, {}).setdefault(field, [claim]).append((entry.manifest, theirs))
                disputed.add(field)
            # A field a manifest supplies and another omits is taken; one they give DIFFERENTLY is left
            # UNSET, and stays unset however many more manifests offer a value for it.
            settled[field] = None if field in disputed else (claims.get(field) or (None, None))[1]
        # Follows its source: a path nobody can settle has no normalised form either.
        settled["normalised_path"] = (
            (held.normalised_path or entry.normalised_path) if settled["recorded_path"] else None
        )
        merged[entry_key] = replace(held, **settled)
    # ONE row per contested address. A row per FIELD named the first manifest and one other, so a third
    # description of the same address was unnamed in every row it did not appear in - and four rows said
    # "one address is wrong" four times where the reader needed one row saying which files to open.
    return list(merged.values()), [
        Problem(
            merged[entry_key],
            "; ".join(
                f"{field}: " + ", ".join(f"{manifest} says {value!r}" for manifest, value in said)
                for field, said in fields_in_dispute.items()
            ),
        )
        for entry_key, fields_in_dispute in disagreements.items()
    ]
