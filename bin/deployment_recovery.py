#!/usr/bin/env python3
"""Recover the commit a deployed contract was built from, and prove it against the chain.

Every repository's baselines were lost or never recorded, so this is how they come back: 307 entries
across the fleet, of which one is done. The method was established by hand on `BaoPauser_v1` and is
mechanised here, because a recovery run by hand proves one contract and nothing about the next.

FOUR STEPS, of which only the first is guesswork:

1. **Candidate** - the last commit before the deployment timestamp. The commit that RECORDS a deploy
   lands days AFTER it (measured: two days, for the pauser), and the source is often edited after that
   too, so "the commit that mentions this contract" is the wrong answer and the tag is the wrong
   answer.
2. **Build it** - a worktree at that commit, with every submodule placed at THAT commit's gitlink,
   recursively. This cannot be shortcut by copying a guessed set of files: the closure reaches nested
   submodules, and only forge knows which are reachable.
3. **Compare with the chain** - the deployed runtime code, minus its CBOR metadata trailer, with the
   artefact's declared immutable regions masked on both sides.
4. **Record it** - but only on a match. A candidate that does not match is reported, never written:
   an unrecovered baseline is a known gap, and a wrong one is a lie that everything downstream trusts.
"""

from __future__ import annotations

import io
import json
import re
import shlex
import subprocess
import tarfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path


class GitFailed(RuntimeError):
    """A git command exited with an error where its answer was needed. The message is what git said."""


def run_git(where: Path, *arguments: str, none_found: int = 0) -> str:
    """What `git <arguments>` printed, run in `where`. Raises `GitFailed` on any exit status but 0 and
    `none_found`.

    Every answer here is read from what git prints, and a git that fails prints nothing - which reads as
    "declared nowhere", "no history" or "no submodules", each a real answer somewhere. On git 2.56.0 the
    source search failed with exit 128 on every tree holding a submodule, and every contract was reported
    as "no candidate built what is deployed": a search that never ran, reported as one that found nothing.

    `none_found` is the one other status that is an answer: `git grep` exits 1 when nothing matches. Every
    other command used here says "nothing there" with exit 0 and no output - measured for an empty
    history, an absent path, a diff with no renames and a tree with no submodules."""
    done = subprocess.run(["git", *arguments], cwd=where, capture_output=True, text=True)
    if done.returncode not in (0, none_found):
        said = done.stderr.strip() or "nothing on stderr"
        raise GitFailed(f"{shlex.join(['git', *arguments])} exited {done.returncode} in {where}: {said}")
    return done.stdout


def strip_metadata(code: bytes) -> bytes:
    """`code` without its CBOR metadata trailer.

    Solidity appends the trailer and then two bytes giving its length, so it removes itself exactly -
    documented at https://docs.soliditylang.org/en/latest/metadata.html ("the last two bytes in the
    bytecode indicate the length of the CBOR encoded information"). The docs describe the trailer and
    say nothing about what precedes it, which is where the byte that broke this comparison lives; see
    `matches`.

    Applied to BOTH sides, because both carry a trailer and the two never agree - each hashes the
    sources and settings of the tree it was built in. The real recovery differed by precisely those 53
    bytes until this was applied, which is the first thing anyone repeating this will hit.

    Two guards, both HERE, where the decision is made, rather than left to a length comparison
    somewhere downstream - mitigation at a distance is not correctness:

    - a declared length that cannot fit is not applied, or the whole contract is stripped and an empty
      comparison against empty reads as a match;
    - the byte the length points at must begin a CBOR MAP (`0xa0 | n`, and solidity emits two or three
      entries), or real code whose final bytes happen to read as a plausible length loses that many
      bytes off its end."""
    if len(code) < 2:
        return code
    declared = int.from_bytes(code[-2:], "big")
    if declared + 2 > len(code):
        return code
    start = len(code) - declared - 2
    if not 0xA0 <= code[start] <= 0xAF:
        return code
    return code[:start]


def compiler_in(code: bytes) -> str | None:
    """The solc version that built `code`, read from its CBOR metadata trailer. None if it says none.

    The deployed code is the only place this is stated. A commit fixes the compiler only as far as its
    pragma and `foundry.toml` do - the aggregators pin `0.8.30` exactly, bao-base's sources mostly give
    a range - so a rebuild takes whatever version is installed and can differ from the deploy's while
    being asked to match it. Reading it here pins the rebuild to the compiler the artefact names.

    Solidity writes `{"ipfs": …, "solc": <3 bytes>}` and then the trailer's length, so the version is
    the three bytes after the key. Measured on two deployed contracts, `BaoPauser_v1` at 0xd8785d5C and
    `Aggregator_stETH_USD_mainnet` at 0x003056C3, both ending `64736f6c634300081e0033`: the key `solc`,
    a 3-byte string header `0x43`, then `00 08 1e` - 0.8.30.

    A NIGHTLY build writes a string there instead, and a contract built by one names no release: None
    is returned rather than a guess, because pinning a rebuild to the wrong compiler would be a match
    that proves nothing about what is deployed."""
    trailer = code[len(strip_metadata(code)) :]
    at = trailer.find(b"solc")
    if at < 0:
        return None
    marker = at + len(b"solc")
    # `0x43` is CBOR for "three bytes follow", which is how a RELEASE records major.minor.patch.
    if marker >= len(trailer) or trailer[marker] != 0x43 or marker + 4 > len(trailer):
        return None
    return ".".join(str(part) for part in trailer[marker + 1 : marker + 4])


def link_references(section: dict) -> dict:
    """A bytecode section's library regions as `{file:Library: [regions]}`, the shape `mask_regions`
    takes. Keyed by both because `linkReferences` nests a level deeper than `immutableReferences`,
    and one library name can appear in two files."""
    return {
        f"{file}:{library}": regions
        for file, libraries in (section.get("linkReferences") or {}).items()
        for library, regions in libraries.items()
    }


def without_link_addresses(section: dict) -> bytes:
    """`section`'s code as bytes, with every library address region zeroed.

    A build that has not been linked carries solc's `__$<34 hex>$__` where each address goes, which is
    not hex - `bytes.fromhex` refuses it, and that ended a `--write` run at position 6304 on harbor's
    Minter_v1.

    Zeroing gives ONE canonical form for the code the compiler produced, independent of what it was
    later linked against. That is what makes two builds comparable, and what lets a recorded hash of
    it be reproduced later without the chain - the addresses are recorded separately, as the
    deployment inputs they are."""
    body = list(section["object"][2:])
    for regions in link_references(section).values():
        for region in regions:
            for position in range(region["start"] * 2, (region["start"] + region["length"]) * 2):
                body[position] = "0"
    return bytes.fromhex("".join(body))


def link_libraries(artefact: dict, onchain: bytes) -> tuple[str | None, dict[str, str]]:
    """The creation bytecode with each library address filled in, and the addresses used.

    An unlinked build cannot be CONSTRUCTED: a placeholder is not code, and running it would produce
    something that was never deployed. The addresses are not guessed - the deployed RUNTIME code
    carries each one at the offsets the artefact's own `deployedBytecode.linkReferences` declares, so
    they are read from the very contract being proved.

    None when a library appears in the creation code but NOWHERE in the runtime code: nothing in this
    contract then says what address it had, and filling one in would be invention. The caller reports
    it rather than proving on a guess."""
    addresses = {
        name: "0x" + onchain[region["start"] : region["start"] + region["length"]].hex()
        for name, regions in link_references(artefact["deployedBytecode"]).items()
        for region in regions[:1]
    }
    body = list(artefact["bytecode"]["object"][2:])
    for name, regions in link_references(artefact["bytecode"]).items():
        if name not in addresses:
            return None, addresses
        for region in regions:
            for offset, character in enumerate(addresses[name][2:]):
                body[region["start"] * 2 + offset] = character
    return "0x" + "".join(body), addresses


def mask_regions(code: bytes, references: dict) -> bytes:
    """`code` with each declared region zeroed.

    Two things are written into runtime code after the compiler has finished with it, and neither is
    decided by the source: an IMMUTABLE, written at construction, and a LIBRARY ADDRESS, written when
    the build is linked. The artefact has zeros or a placeholder where the chain has a value, so
    masking both sides is what leaves the rest comparable.

    The regions come from the artefact's own `immutableReferences` and `linkReferences`, never from a
    guess - masking too widely is how a comparison starts accepting contracts it should reject, and
    the aggregators' immutables ARE their feed addresses, so what is masked must be reported beside
    the verdict rather than forgotten.
    """
    masked = bytearray(code)
    for regions in references.values():
        for region in regions:
            start, length = region["start"], region["length"]
            masked[start : start + length] = b"\x00" * length
    return bytes(masked)


# What a build reads. Used to DEDUPE work, never to exclude a candidate: a commit touching none of
# these cannot change any bytecode, but it is still a tree someone may have deployed from, and
# excluding it loses the true answer to save a build. `BaoPauser_v1` was deployed from a commit whose
# only change was to `bin/coverage`, and filtering it out recorded a two-month-older commit that
# happened to compile identically - equivalent bytecode, wrong provenance.
_BUILD_INPUTS = ["src", "lib", "foundry.toml", "remappings.txt", ".gitmodules"]


def build_id(repo_root: Path, commit: str) -> str:
    """Everything a build at `commit` would read, as one value: the id OF THE BUILD, not of the commit.

    Two commits with the same build id compile to the same bytecode, so the second need not be built -
    which is where the saving is, without any candidate being dropped. It is derived, not assigned:
    the tree object ids of the build's inputs, so git does the hashing and an unchanged directory costs
    nothing to compare."""
    return run_git(repo_root, "ls-tree", commit, "--", *_BUILD_INPUTS)


def still_to_try(tried: dict[str, set[str]], build: str, keys: Iterable[str]) -> list[str]:
    """Which of `keys` this build (a `build_id`) has not been tried for yet, claiming them.

    Two commits reading the same build inputs compile the same, so the second need not be built - but
    ONLY for the contracts the first build was actually tried for. Recording the build id alone, as a
    set of builds already done, silently drops every contract that becomes eligible later: its
    candidate window opens on a commit whose inputs were already built for somebody else, the commit is
    skipped, and the contract is reported as "no candidate built what is deployed" having never been
    compared with anything.

    Measured: `Aggregator_stETH_AAPL_arbitrum` recovers at 3a108494df in 82 candidates when run on its
    own, and was reported unrecovered in the run of 97 - one of 52 in that state. The two-pass order
    makes it worse, because the second pass skips every build id the first pass claimed.

    TRIED, not compared, and the two must not be conflated: a build is claimed here before the sources
    are looked for, and the commit may then declare the contract nowhere, fail to compile, or name a
    compiler that is not the one the chain names - in each of which nothing is built and nothing is
    compared. Claiming is still right, because a second commit with the same inputs would reach the
    same dead end; counting it as a comparison is not, and the run reported contracts as having been
    compared against every commit it had merely reached. What was actually compared is recorded by the
    caller, from what the build returns."""
    seen = tried.setdefault(build, set())
    fresh = [entry_key for entry_key in keys if entry_key not in seen]
    seen.update(fresh)
    return fresh


def all_commits(repo_root: Path) -> list[tuple[str, str]]:
    """Every commit this repository holds, newest first, each with its UTC timestamp.

    UNBOUNDED, and that is a correction. It was a time window (`--before-days 120 --after-days 30`),
    and before that `--limit 12` - a number with nothing behind it. Every version of the bound was
    wrong for the same reason: THE ERROR IS ONE-SIDED. A bound that is too narrow loses the answer and
    reports it as "no candidate built what is deployed", indistinguishable from a real miss; a bound
    that is too wide costs only time and cannot produce a wrong answer, because every match is verified
    against the deployed bytecode and the "latest at or before the deploy" rule fixes which commit wins
    however many were considered.

    And a time window measures the CALENDAR, not the repository: the same 120/30 days gave 89
    candidates around February 2026 and 23 around May, a fourfold swing in density for one window. So
    it never meant "enough candidates".

    What it bought, measured on harbor-price-aggregators: 145 commits carry 89 distinct builds; the
    150-day window covered 102 commits and 75 builds, at a mean of 1.0s a build. Searching everything
    costs FOURTEEN SECONDS more, because `build_id` bounds the work by the number of distinct builds
    in the repository rather than by the size of the window.

    ALL REFS, so an unmerged branch and a stash are both in - the arbitrum aggregators were deployed
    from `l2feeds`, and a deploy from a dirty tree that was stashed rather than committed is findable
    nowhere else.

    NOT `--first-parent`. It was, on the reasoning that a deploy runs from a point on the main line -
    and that is simply false: deploys run from whatever is checked out. `l2feeds`'s tip carried "Remove
    BASE_NAME storage from Arbitrum and Base oracles", exactly the change that decides that bytecode,
    and `--first-parent` offered 11 commits in a window holding 63, none of which could have built what
    is on chain.

    NOT narrowed to commits that touch a build input, though the saving would be large. A commit that
    changes nothing a build reads is still a tree someone deployed from: `BaoPauser_v1` was deployed
    from one whose only change was `bin/coverage`, and excluding it recorded a two-month-older commit
    that compiled identically - right bytecode, wrong provenance. `build_id` deduplicates the WORK
    instead, which saves the same builds and drops no candidate."""
    dated = []
    for line in run_git(repo_root, "log", "--all", "--format=%H %ct").splitlines():
        commit, _, seconds = line.partition(" ")
        if commit and seconds.isdigit():
            dated.append((commit, datetime.fromtimestamp(int(seconds), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")))
    return sorted(dated, key=lambda pair: pair[1], reverse=True)


def search_passes(
    dated: list[tuple[str, str]],
) -> list[tuple[str, list[tuple[str, str]], Callable[[str, str], bool]]]:
    """The two passes every contract's search is made of, over one shared list of commits.

    ONE guess is not enough - ten of the aggregators' contracts built cleanly at the last commit before
    their deploy and did not match. The order encodes what the measurements showed:

    1. The latest commit AT OR BEFORE the deploy: the tree that was checked out when forge ran.
    2. Progressively earlier ones: the deploy may have run from a tree behind the tip.
    3. Then the commits AFTER it, oldest first: a deploy from a DIRTY tree has its source committed
       afterwards - bao-base's pauser three days later, and the megaeth aggregators twelve minutes.

    Two passes over a SHARED order rather than an order per contract, because that is what lets one
    build serve every contract looking at that commit. Walking newest-first while admitting only
    commits at or before each contract's own deploy gives each of them (1) and (2) in the right order
    anyway, and the reversed second pass gives (3)."""
    return [
        ("at or before the deploy", dated, lambda when, deployed: when <= deployed),
        ("after it (an uncommitted tree)", list(reversed(dated)), lambda when, deployed: when > deployed),
    ]


def creation_block(has_code: Callable[[int], bool], *, near: int, ceiling: int, floor: int = 0) -> int | None:
    """The first block at which the contract's code exists, or None if it cannot be bracketed.

    `near` is an ESTIMATE and lands on either side of the answer. The manifest's `deploymentTime` is
    the deploy script's clock written after the broadcast, so the block found from it usually sits
    just past the creation - fifteen blocks past, for BaoPauser, whose manifest was 2m55s late. But
    two of the mainnet aggregators record a time whose block holds no code at all, so for them the
    creation is somewhere ABOVE the estimate.

    The search is therefore symmetric: double away from `near` in whichever direction the answer must
    lie until a block answers differently, then bisect the bracket that pins. From a close estimate
    that is a handful of calls, and from a distant one twice the logarithm of the distance - where a
    blind bisect of the whole chain costs about twenty-five however good the estimate was.

    None rather than a guess when the range cannot bracket it: every block down to `floor` has the
    code, so the creation is below it; or nothing up to `ceiling` - the head of the chain - has the
    code, so there is no creation to record. Returning either bound would name a block the contract
    did not exist at."""
    low = high = near
    step = 1
    if has_code(near):
        # Back towards the floor for the last block WITHOUT the code: the creation is just above it.
        while low > floor:
            low = max(floor, near - step)
            if not has_code(low):
                break
            step *= 2
        else:
            return None
    else:
        # Forward towards the head for the first block WITH it: the creation is at or below that.
        while high < ceiling:
            high = min(ceiling, near + step)
            if has_code(high):
                break
            step *= 2
        else:
            return None
    while high - low > 1:
        middle = (low + high) // 2
        if has_code(middle):
            high = middle
        else:
            low = middle
    return high


def commit_timestamp(repo_root: Path, commit: str) -> str:
    """When `commit` was made, in UTC.

    From Unix seconds rather than `%cI`, which carries the committer's local offset - two identical
    commits made in different zones would otherwise record differently, and a record of facts should
    not depend on where someone was sitting."""
    seconds = run_git(repo_root, "log", "-1", "--format=%ct", commit).strip()
    return datetime.fromtimestamp(int(seconds), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# A line declaring a contract or an external library, the name it declares captured: both are deployed and
# recorded. As Python reads it; `declaration_of` spells the same for `git grep`.
_DECLARED = r"^[ \t]*(?:(?:abstract[ \t]+)?contract|library)[ \t]+(\w+)"


def declared_in(repo_root: Path, commit: str, path: str, placed: dict[str, tuple[str, Path | None]]) -> str | None:
    """The single contract or library that `path` declares at `commit`, or None if it declares none or
    several.

    Several is not resolved by picking: a file declaring two contracts gives no reason to prefer
    either, and preferring wrongly means comparing a deployed contract against a different one's
    build.

    A file that cannot be read raises, as `source_text` says: it declares nothing that can be known, and
    None would report a question never asked as the answer "declares no single contract"."""
    declared = re.findall(_DECLARED, source_text(repo_root, commit, path, placed), re.MULTILINE)
    return declared[0] if len(declared) == 1 else None


def source_text(repo_root: Path, commit: str, path: str, placed: dict[str, tuple[str, Path | None]]) -> str:
    """What `path` holds at `commit`, read through `placement` - so a file inside a submodule is read
    where it exists, exactly as one in this repository's own tree is. `placed` is as `placement` takes it.

    Raises when the file cannot be read, with the facts: which path, and either that no checkout holds its
    submodule or what git said. git's words, because it exits 128 both for a path the tree lacks and for a
    commit the store lacks."""
    prefix, holder, holder_commit, inside = placement(repo_root, commit, path, placed)
    if holder is None:
        raise FileNotFoundError(f"{path} is in {prefix}, which no checkout in this tree holds")
    done = subprocess.run(["git", "show", f"{holder_commit}:{inside}"], cwd=holder, capture_output=True, text=True)
    if done.returncode != 0:
        raise FileNotFoundError(f"{path} could not be read at {commit[:10]}: {done.stderr.strip()}")
    return done.stdout


def _path_at(repo_root: Path, commit: str, recorded_path: str) -> str | None:
    """What `recorded_path` was called at `commit`, following renames, or None if git knows of none.

    Git already computes this, and computes it from CONTENT similarity rather than from names - which
    is the only thing that can follow a file whose name is the very thing that changed. The megaeth
    rename comes back as `R075 …Aggregator_USDMY_ETH_megaeth.sol → …Aggregator_USDM_ETH_megaeth.sol`."""
    for line in run_git(repo_root, "diff", "-M", "--name-status", commit, "HEAD").splitlines():
        fields = line.split("\t")
        if len(fields) == 3 and fields[0].startswith("R") and fields[2] == recorded_path:
            return fields[1]
    return None


def declaration_of(*contract_types: str) -> str:
    """The line where any of `contract_types` is declared, as a contract or an external library, as a
    POSIX extended regular expression.

    The names are one alternation group, so one search asks for all of them; which name a matching line
    declares is read back from the line itself.

    POSIX and not GNU, which is why this is named rather than written inline at its one call site.
    `git grep --extended-regexp` compiles the pattern with whatever `regcomp` the platform provides:
    glibc's on Linux, which accepts the GNU extensions, and the system one on macOS, which does not.
    Git adds Apple's `REG_ENHANCED` - the flag that would make `\\b` a word boundary there - only to
    patterns compiled WITHOUT `REG_EXTENDED` (`compat/regcomp_enhanced.c`), so an extended pattern
    never gets it, and `re_format(7)` reads a backslash before an ordinary character as that character.
    `Foo\\b` therefore searched for `Foob`: on macOS nothing was ever found, and every contract was
    reported as "no candidate built what is deployed" - a search that never looked, reported as one
    that found nothing.

    So the boundary is spelled the way both engines read alike: the name is not followed by another
    identifier character, or the line ends there - which a declaration whose brace is on the next line
    does."""
    names = "|".join(re.escape(contract_type) for contract_type in contract_types)
    return rf"^[[:space:]]*((abstract[[:space:]]+)?contract|library)[[:space:]]+({names})([^[:alnum:]_]|$)"


def sources_at(
    repo_root: Path, commit: str, questions: Iterable[tuple[str, str | None]], checkouts: dict[str, list[Path]]
) -> dict[tuple[str, str | None], tuple[str, str] | None]:
    """For each (contract name, recorded path) question: the file defining that contract at `commit` and
    the name it goes by THERE, or None.

    Every question shares one search of each repository in the tree: this one at `commit`, and each
    submodule at the commit this tree records for it. The search walks the files, and that walk is the
    cost: 0.36s a name on the aggregators, thirteen names waiting at a commit, 578s of one run. Asked for
    all 142 of its names at once it measured twice one name's cost. Each match prints the line it
    matched, and the name that line declares is what says which question it answers - so a name is never
    credited with a line declaring another that merely begins the same way.

    Two identities, because neither survives everything on its own:

    - The NAME survives a MOVE, which is the common case: `v3-oracles.json` records
      `src/Aggregator_…` where the tree later held `src/mainnet/Aggregator_…`, and building the
      recorded path at an older commit gave "No source files found" forty times. So the name is tried
      first, against that commit's own tree.
    - The recorded PATH, followed through git's rename detection, survives a RENAME - which the name
      cannot, by definition. The megaeth aggregators were `Aggregator_USDMY_*` when they were deployed
      and the token was renamed to USDM afterwards, so the manifest records a name that did not exist
      at the deploy: twelve contracts, fifty builds each, and not one comparison made.

    The name is tried FIRST because the path is the weaker fact - it is the path at deploy time, not
    at the candidate commit, and a moved file would otherwise be looked for where it no longer is.

    Returning the name AS DECLARED THERE is what makes the rename usable: the artefact must then be
    located by the name the build actually produced, not the one the manifest remembers.

    `lib/` is searched like anywhere else: a contract defined in a dependency is defined there, and
    nothing about the directory makes it a different kind of source. Skipping the submodules made harbor's
    `MintableBurnableERC20_v1` - which lives in bao-base and is deployed from harbor, the constructor being
    what makes each deployment differ - "no candidate built what is deployed" about a source never looked
    at. It is searched with `git grep`, one process per repository, rather than by reading files: the
    closure includes every submodule, and a `git show` per file would be thousands of processes.

    Each submodule is searched in the checkout `submodules_at` places it in - the one `export_tree`
    exports it from - and not by `git grep --recurse-submodules`, for two measured reasons. git 2.56.0
    cannot read a tree inside a submodule at a commit (`fatal: unable to read tree`, exit 128), so that
    search failed on every tree holding one. And it reads a submodule from whatever git data
    `.git/modules` happens to hold: on harbor it read `erc4626-tests` and `halmos-cheatcodes`, which no
    checkout holds, and skipped a `forge-std` that another checkout does hold - finding sources the build
    cannot export, and missing one it can. A submodule no checkout holds is not searched, for the same
    reason: nothing declared inside it can be built. The cost is the walk plus a process per repository:
    0.54s a commit on harbor's 22 repositories, against 0.27s for the one recursive search.

    The DECLARATION decides, never the filename: a `Foo.sol` holding `contract Bar` must not answer
    for `Foo`. A basename match only breaks a tie between two files that both declare it, and if that
    leaves two, the answer is None - two files declaring one name is the flat-namespace problem this
    fleet already has (three such names at HEAD, none of them deployed), and picking one would be
    arbitrary."""
    questions = list(questions)
    declaring: dict[str, list[str]] = {name: [] for name, _ in questions}
    if declaring:
        pattern = declaration_of(*declaring)

        def search(where: Path, at: str, prefix: str) -> None:
            # `git grep` stops at a gitlink, so this reads `where`'s own files and none of its submodules'.
            found = run_git(
                where,
                "grep",
                # A NUL after `commit:path` rather than a colon, so a path is never split at a colon of its own.
                "-z",
                "--extended-regexp",
                pattern,
                at,
                "--",
                "*.sol",
                none_found=1,
            )
            for line in found.split("\n"):
                located, separator, text = line.partition("\0")
                # The same declaration the search matched, read back to say which name this line declares.
                declared = re.match(_DECLARED, text)
                if not separator or declared is None or declared.group(1) not in declaring:
                    continue
                path = prefix + located.split(":", 1)[1]
                if path not in declaring[declared.group(1)]:
                    declaring[declared.group(1)].append(path)

        # This repository's own tree first, so a commit git cannot read fails the search itself.
        search(repo_root, commit, "")
        for mount, (gitlink, holder) in submodules_at(repo_root, commit, checkouts).items():
            if holder is not None:
                search(holder, gitlink, f"{mount}/")

    answers: dict[tuple[str, str | None], tuple[str, str] | None] = {}
    for name, recorded_path in questions:
        files = declaring[name]
        if len(files) != 1:
            named = [path for path in files if path.rsplit("/", 1)[-1] == f"{name}.sol"]
            files = named if len(named) == 1 else files
        if len(files) == 1:
            answers[(name, recorded_path)] = (files[0], name)
            continue
        was = _path_at(repo_root, commit, recorded_path) if recorded_path else None
        # No submodules to place: `git diff` reports a submodule as its one gitlink, never as paths inside
        # it, so a path `_path_at` follows is always in this repository's own tree.
        declared = declared_in(repo_root, commit, was, {}) if was else None
        answers[(name, recorded_path)] = (was, declared) if was and declared else None
    return answers


def holder_of(parent_repo: Path, parent_commit: str, path: str, gitlink: str, checkouts: dict) -> Path | None:
    """The checkout to read `gitlink` from, or None if nothing in the tree holds it.

    THE question every caller here asks about a dependency, asked once: a gitlink names an immutable
    tree, so any store holding it gives the same bytes, and where the superproject mounts it is a
    different matter entirely. Exporting a tree, walking the submodules a commit records and naming a
    build's inputs all need this answer, and answering it separately is how one of them ended a run
    with FileNotFoundError on a dependency that had moved.

    The recorded path is tried first because it is the declared home, not because it is trusted - it
    faces the same test as every other candidate, which is what stops a checkout that is present but
    lacks the commit from hiding a sibling that has it."""
    return next(
        (holder for holder in checkouts_of(parent_repo, parent_commit, path, checkouts) if holds(holder, gitlink)), None
    )


def checkouts_of(parent_repo: Path, parent_commit: str, path: str, checkouts: dict) -> Iterator[Path]:
    """Every place the dependency `parent_commit` mounts at `path` might be read from, declared home first.

    The mount path, then each checkout in the tree of the repository `parent_commit`'s `.gitmodules`
    names for it - the URL the COMMIT records, not today's: what matters is what that dependency was
    then, and a mount since removed from the tree is still named there. None of them is known to hold
    anything; that is the caller's test.

    Lazily, so the URL and the index are reached only when the declared home does not answer - which is
    almost always - without that being a second policy."""
    yield parent_repo / path
    named = subprocess.run(
        ["git", "config", "--blob", f"{parent_commit}:.gitmodules", "--get-regexp", r"\.path$"],
        cwd=parent_repo,
        capture_output=True,
        text=True,
    )
    for line in named.stdout.splitlines():
        key, _, declared_path = line.partition(" ")
        if declared_path.strip() != path:
            continue
        url = subprocess.run(
            ["git", "config", "--blob", f"{parent_commit}:.gitmodules", "--get", f"{key[: -len('.path')]}.url"],
            cwd=parent_repo,
            capture_output=True,
            text=True,
        )
        if url.returncode == 0:
            yield from checkouts.get(_repository_identity(url.stdout), [])
        return


def submodules_at(repo_root: Path, commit: str, checkouts: dict) -> dict[str, tuple[str, Path | None]]:
    """Every submodule `commit` records, at any depth: path -> (the commit recorded, where to read it).

    Read from the TREE, not from `.gitmodules`: the gitlink is what a checkout of this commit would
    place, where `.gitmodules` only says where to fetch it from. Recursive, because the closure reaches
    nested submodules - the OpenZeppelin contracts live inside contracts-upgradeable - and a blob in
    one resolves only against the commit its own parent records.

    The holder travels WITH the commit because they are one answer: a caller that kept only the commit
    would have to ask where to read it AGAIN, by the path, which is exactly what fails once a
    dependency has moved. It is None when nothing in the tree holds that commit - the submodule is
    still RECORDED, because the parent's tree says so and a record of what was built must say so too,
    but it cannot be descended into and `source_blobs` raises for anything inside it."""
    found: dict[str, tuple[str, Path | None]] = {}

    def walk(parent: Path, parent_commit: str, prefix: str) -> None:
        for line in run_git(parent, "ls-tree", "-r", parent_commit).splitlines():
            fields = line.split(maxsplit=3)
            if len(fields) < 4 or fields[1] != "commit":
                continue
            gitlink, path = fields[2], fields[3]
            holder = holder_of(parent, parent_commit, path, gitlink, checkouts)
            found[f"{prefix}{path}"] = (gitlink, holder)
            if holder is not None:
                walk(holder, gitlink, f"{prefix}{path}/")

    walk(repo_root, commit, "")
    return found


def placement(
    repo_root: Path, commit: str, path: str, placed: dict[str, tuple[str, Path | None]]
) -> tuple[str | None, Path | None, str, str]:
    """Where `path` as of `commit` is read: (the submodule it is in, its checkout, the commit to read
    there, the path inside it).

    The superproject's tree holds only a gitlink where a submodule is mounted, so a file inside one
    exists at the commit the superproject records for that submodule, in that submodule's own store -
    never at the superproject's commit. `placed` maps each submodule path to (that recorded commit, the
    checkout holding it or None), as `submodules_at` answers it. A path in no submodule is read from
    `repo_root` at `commit`, with the submodule None.

    The longest match wins, so a file in a nested submodule is read against the nested gitlink rather
    than its parent's. The checkout is None when nothing holds the submodule, and reading is the
    caller's decision: a record cannot be written without it, and a review can only say it did not look.
    """
    prefix = max((p for p in placed if path.startswith(f"{p}/")), key=len, default=None)
    if prefix is None:
        return None, repo_root, commit, path
    holder_commit, holder = placed[prefix]
    return prefix, holder, holder_commit, path[len(prefix) + 1 :]


def submodules_along(
    repo_root: Path, commit: str, path: str, checkouts: dict[str, list[Path]]
) -> dict[str, tuple[str, Path | None]]:
    """The submodules `path` lies inside at `commit`, as `placement` takes them - `submodules_at`'s
    answer for the one route to one file.

    One `git ls-tree` per level of nesting, naming every directory on the route at once, where the whole
    walk lists every submodule in the tree: 0.13-0.2s a commit on harbor, which a question asked at each
    of a search's thousand commits cannot afford. Stops where nothing holds a submodule, which leaves
    that submodule placed with no checkout, as `submodules_at` does.

    Bounded by the route itself: every submodule placed is one more directory on it, so a route of N
    directories places at most N. Running past that means a lookup placed something that is not on the
    route, and it raises rather than asking the same question forever."""
    found: dict[str, tuple[str, Path | None]] = {}
    for _ in range(path.count("/") + 1):
        prefix, holder, at, inside = placement(repo_root, commit, path, found)
        directories = inside.split("/")[:-1]
        if holder is None or not directories:
            return found
        route = ["/".join(directories[: depth + 1]) for depth in range(len(directories))]
        # Only an entry that IS a directory on the route. Naming `lib` to reach `lib/bao-base` lists
        # everything in `lib` - harbor's `lib/solady` among it - and at most one directory on the route
        # is a gitlink at this level, because everything below it is inside it.
        submodule = None
        for line in run_git(holder, "ls-tree", at, "--", *route).splitlines():
            fields, _, entry = line.partition("\t")
            mode_type_object = fields.split()
            if len(mode_type_object) == 3 and mode_type_object[1] == "commit" and entry in route:
                submodule = (entry, mode_type_object[2])
        if submodule is None:
            return found
        entry, recorded = submodule
        found[entry if prefix is None else f"{prefix}/{entry}"] = (
            recorded,
            holder_of(holder, at, entry, recorded, checkouts),
        )
    raise RuntimeError(
        f"placing the submodules on the route to {path} at {commit[:10]} did not end: placed {sorted(found)}"
    )


def source_blobs(
    repo_root: Path, commit: str, paths: Iterable[str], placed: dict[str, tuple[str, Path | None]]
) -> dict[str, str]:
    """Each path's git blob id at `commit` — the identity of the exact bytes a build read.

    A path inside a submodule is read against the commit the superproject RECORDS for that submodule,
    never the submodule's tip: otherwise the record would say what the dependency looks like today
    rather than what was built, and would change meaning every time the dependency moved.

    A path the commit does not have raises, because a record that cannot name every source is a record
    that cannot be rebuilt, and a missing one would leave a hole nothing else reports.
    """
    found: dict[str, str] = {}
    for path in paths:
        prefix, holder, holder_commit, inside = placement(repo_root, commit, path, placed)
        if holder is None:
            raise FileNotFoundError(f"{path} is in {prefix}, which no checkout in this tree holds")
        shown = subprocess.run(
            ["git", "rev-parse", f"{holder_commit}:{inside}"], cwd=holder, capture_output=True, text=True
        )
        if shown.returncode != 0:
            raise FileNotFoundError(f"{path} could not be read at {commit[:10]}: {shown.stderr.strip()}")
        found[path] = shown.stdout.strip()
    return found


def _repository_identity(url: str) -> str:
    """What a remote URL NAMES, independent of how it happens to be written.

    `git@host:org/repo.git`, `https://host/org/repo` and `ssh://git@host/org/repo/` are one
    repository. Comparing the text instead would miss the checkout that holds the objects, purely
    because it was cloned over a different transport."""
    text = url.strip().rstrip("/")
    for scheme in ("https://", "http://", "ssh://", "git://"):
        if text.startswith(scheme):
            text = text[len(scheme) :]
    if "@" in text:
        # `user@host:org/repo` - the colon separates host from path in scp-style form, and is not
        # one in any of the others by this point.
        text = text.partition("@")[2].replace(":", "/", 1)
    if text.endswith(".git"):
        text = text[: -len(".git")]
    return text.lower()


def holds(repo: Path, commit: str) -> bool:
    """Whether `repo`'s object store has `commit`. The only thing that makes a checkout a source.

    A path with no checkout at it has no store and so holds nothing - the same answer as a checkout
    that simply does not have the commit, and for the same reason. Being somewhere is not the test."""
    if not (repo / ".git").exists():
        return False
    done = subprocess.run(["git", "cat-file", "-e", f"{commit}^{{commit}}"], cwd=repo, capture_output=True)
    return done.returncode == 0


def checkouts_by_repository(repo_root: Path) -> dict[str, list[Path]]:
    """Every checkout in the tree, indexed by the repository it holds.

    A property of the WORKING TREE, not of any commit being exported, so it is built once by the
    caller and passed to each `export_tree` - a run rebuilding a thousand commits builds it once.

    Walked through `.gitmodules` rather than by searching for `.git` entries: that visits exactly the
    dependencies this tree declares, and never wanders into a build directory or an unrelated clone
    that happens to sit inside it."""
    found: dict[str, list[Path]] = {}

    def visit(repo: Path) -> None:
        origin = subprocess.run(["git", "remote", "get-url", "origin"], cwd=repo, capture_output=True, text=True)
        if origin.returncode == 0:
            found.setdefault(_repository_identity(origin.stdout), []).append(repo)
        listing = subprocess.run(
            ["git", "config", "-f", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"],
            cwd=repo,
            capture_output=True,
            text=True,
        )
        for line in listing.stdout.splitlines():
            path = line.partition(" ")[2].strip()
            if path and (repo / path / ".git").exists():
                visit(repo / path)

    visit(repo_root)
    return found


def pins_other_than(source: str, compiler: str) -> str | None:
    """The version `source` pins, when it pins one EXACTLY and it is not `compiler`. None otherwise.

    A commit whose source demands one compiler cannot have produced bytecode another one wrote, and
    that is decided by reading two strings - no build, no toolchain, nothing that depends on this
    machine. It is what rules out most of a long search: harbor's `MintableBurnableERC20_v1` moved
    from 0.8.28 to 0.8.30, so hundreds of commits were handed to forge only for it to refuse them.

    ONLY an exact pin answers. A range admits many versions and choosing among them is solc's
    resolver's job, not this function's - so a range rules nothing out and the build decides, as
    before. Saying otherwise would discard a commit that could have built the contract, which is the
    one mistake a search must not make."""
    found = re.search(r"^\s*pragma\s+solidity\s+([^;]+);", source, re.MULTILINE)
    if found is None:
        return None
    pinned = found.group(1).strip().removeprefix("=").strip()
    if not re.fullmatch(r"\d+\.\d+\.\d+", pinned):
        return None
    return None if pinned == compiler else pinned


def install_toolchain(tree: Path) -> str | None:
    """Install the python toolchain `tree`'s own `uv.lock` pins. Returns what failed, or None.

    A build needs this because `forge build` resolves the WHOLE project before it compiles anything,
    and a project declaring a vyper compiler must have one - even to build a solidity file that could
    never import vyper. harbor names it by a RELATIVE path into `.venv`, which is UNTRACKED and so
    reaches no export and no checkout of a commit: one vyper TEST MOCK in the tree was enough to
    report every contract in the repository as "does not compile here".

    Skipping the vyper sources instead does not work, measured three ways on forge 1.8.1 - `--skip`,
    a `skip` setting, and a profile carrying one all still fail with the compiler's path. Forge
    resolves it before any filter applies.

    `--frozen`, because the point is the version the REVISION pinned: `pyproject.toml` and `uv.lock`
    are tracked, so the export carries them and installs what that commit named (harbor: vyper
    0.3.10). A resolve would take today's instead, which is the thing pinning exists to stop - the
    same rule `--use` applies to solc, reached from the other end.

    NOT fatal, and returned rather than raised: a tree with no vyper in it builds perfectly well
    without this, so a failure here is only worth reporting beside the build error that follows if
    one does. A tree with no `uv.lock` has nothing pinned and is left alone."""
    if not (tree / "uv.lock").is_file():
        return None
    done = subprocess.run(["uv", "sync", "--frozen"], cwd=tree, capture_output=True, text=True)
    if done.returncode != 0:
        return (done.stdout + done.stderr).strip()
    return None


def export_commit(source_repo: Path, tree: str, into: Path) -> None:
    """`tree`'s files, read from `source_repo`'s own object store, written into `into`.

    ONE repository's files: a gitlink is not followed, so a caller that wants the dependencies too
    asks for each of them. `export_tree` is that caller for the whole closure; `verify-audit` is one
    that wants only the dependencies its remappings can reach.

    Local, and that is what makes it usable against work in progress: the objects come from the
    checkout in hand, so a dependency sitting at an unpushed commit exports as readily as any other,
    where a clone would have to ask a remote that has never heard of it.

    Raises `subprocess.CalledProcessError` when git cannot produce the archive - most often because
    the object store does not hold `tree`."""
    done = subprocess.run(["git", "archive", "--format=tar", tree], cwd=source_repo, capture_output=True, check=True)
    into.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(done.stdout)) as archive:
        archive.extractall(into, filter="tar")


def export_tree(repo_root: Path, commit: str, at: Path, checkouts: dict[str, list[Path]]) -> list[str]:
    """`commit`'s FILES at `at`, with every submodule at its recorded gitlink. Returns failures.

    Files, with no `.git` anywhere under `at`, and that is the whole point rather than an economy.
    A scratch made of linked worktrees shares the real repository's `.git/modules`, and `forge build`
    run in it settles the project's dependencies first: finding one it judges missing, it installs
    recursively, and that install re-points every SHARED gitdir's `core.worktree` at the scratch.
    The scratch is then deleted, leaving every dependency of the real checkout unreadable
    (`fatal: cannot chdir`). Measured both ways: forge installs nothing when there is no repository
    to install into, and the build fails instead with the file it could not resolve.

    Removing git from the scratch is also what makes this function's own promise keepable. Nothing
    here can now alter the repository it reads from, so there is no cleanup to get right and no
    worktree administration to leak - deleting the directory is the whole of it.

    Recursive, because the closure reaches nested submodules - the OpenZeppelin contracts live inside
    contracts-upgradeable, and a build without them does not fail cleanly, it fails as an unresolved
    import a long way from the cause.

    A dependency is read from whichever checkout HOLDS the commit, which is a different question from
    where the superproject mounts it. A gitlink names an immutable tree, so any store holding it gives
    the same bytes; `checkouts` is what makes the others reachable. Two things follow, and the second
    is why the recorded path gets no privilege: harbor at f05319fac8 reached its audited sources
    through `lib/bao-base-audit-2025-07` and `lib/bao-factory`, both since MOVED - and harbor also
    carries nine checkouts of forge-std at four commits whose object stores differ, so the checkout at
    the recorded path can be present and still not have what the commit names. Deciding on presence
    rather than on content would let that one hide a sibling that can answer.

    A submodule no checkout holds is REPORTED rather than fatal: it may not be in the closure at all
    (`solidity-stringutils` was not, in the real recovery), and a build that needs it fails loudly
    naming the file, which is actionable. Guessing which are needed and placing too few is the failure
    that is silent."""
    failures: list[str] = []

    def export(parent_repo: Path, parent_commit: str, parent_at: Path, prefix: str) -> None:
        for line in run_git(parent_repo, "ls-tree", parent_commit, "lib/").splitlines():
            fields = line.split()
            if len(fields) < 4 or fields[1] != "commit":
                continue
            gitlink, path = fields[2], fields[3]
            source = holder_of(parent_repo, parent_commit, path, gitlink, checkouts)
            if source is None:
                failures.append(f"{prefix}{path}@{gitlink[:10]} (no checkout in this tree holds it)")
                continue
            # Unguarded: the store has been shown to hold the commit, so a failure here is not the
            # absent-dependency case and must not be reported as one.
            export_commit(source, gitlink, parent_at / path)
            # `source`, not the recorded path: a dependency read from elsewhere carries its OWN
            # nested dependencies, and the recorded path may have no object store to read them from.
            export(source, gitlink, parent_at / path, f"{prefix}{path}/")

    export_commit(repo_root, commit, at)
    export(repo_root, commit, at, "")
    return failures


def artefact_for(out: Path, source: str, contract_type: str) -> tuple[dict | None, str]:
    """The compiled artefact for one contract, located by the source path it declares.

    Not by `out/<basename>.sol/`, which is a flat namespace this fleet already collides in - two
    different `Aggregator_stETH_USD` contracts live in one build tree. `compilationTarget` is the
    artefact's own statement of which file it came from, so it cannot be confused by a shared name.

    EQUALITY, not a suffix. `endswith` looked safe and is not: `src/XFoo.sol` does not match
    `src/Foo.sol`, but `myssrc/Foo.sol` does, and so does a vendored `lib/dep/src/Foo.sol`. This
    decides which bytecode a baseline is compared against.

    More than one claimant returns None. Either would be arbitrary, and arbitrary here means comparing
    a deployed contract against a different contract's build.

    An artefact that will not PARSE is reported, never skipped. Every file this looks at is named for
    the contract being recovered, so one that cannot be read may be the very build wanted - and
    passing over it silently made a broken build output read as "nothing here built that source",
    which is a statement about the sources instead of about the build."""
    claiming = []
    unreadable = []
    for candidate in sorted(out.rglob(f"{contract_type}.json")):
        try:
            artefact = json.loads(candidate.read_text())
        except json.JSONDecodeError as broken:
            unreadable.append(f"{candidate.name} does not parse: {broken}")
            continue
        targets = (artefact.get("metadata") or {}).get("settings", {}).get("compilationTarget") or {}
        if targets.get(source) == contract_type:
            claiming.append(artefact)
    if len(claiming) == 1:
        return claiming[0], ""
    if claiming:
        return None, f"{len(claiming)} artefacts declare {contract_type} from {source}"
    return None, "; ".join(unreadable) or f"no artefact declares {contract_type} from {source}"


@dataclass(frozen=True)
class Explanation:
    """One reason two builds of the same source may legitimately differ, and where it applies.

    A region MASKED out of a comparison is never looked at, so a wrong value in it passes and the match
    quietly means less than it says - and each mask added weakens every later verdict, with nothing in
    the output to show that it did. An EXPLANATION is looked at: it names a region and then asserts the
    difference found there is the one it predicts. `differences` takes a list of them, so a newly
    discovered reason is one more entry - the comparison, its callers and the report do not change.

    `accounts_for` receives the two differing slices and returns WHY, or None when the difference is not
    the one this explains. An explanation that returns a reason unconditionally is a mask wearing a
    different name, and buys nothing over the thing it replaced."""

    # Names the region in the report, so a reader sees WHICH explanation accounted for what, rather than
    # a verdict that quietly covers more ground each time one is added.
    what: str
    regions: tuple[tuple[int, int], ...]  # (start, length), offsets into both sides
    accounts_for: Callable[[bytes, bytes], str | None]


def own_address_immutable(references: dict, address: str) -> Explanation:
    """The one immutable a local construction cannot reproduce: `address(this)` is where the code runs,
    and a construction performed for comparison runs somewhere else. OpenZeppelin's UUPS `__self` is
    exactly this.

    Recognised by its VALUE - the deployed slot holds the deployed address, left-padded into a word -
    rather than by excusing immutables as a class, so one that merely happens to hold an address is not
    waved through. Every other immutable IS decided by the source: these constructors take no arguments,
    so executing the creation code reproduces them, and a difference means the source is not what was
    deployed."""
    wanted = address.lower().removeprefix("0x")
    return Explanation(
        what="immutable",
        regions=tuple((region["start"], region["length"]) for regions in references.values() for region in regions),
        accounts_for=lambda deployed, produced: (
            "the contract's own address" if deployed[-20:].hex() == wanted and not any(deployed[:-20]) else None
        ),
    )


def is_library_code(section: dict) -> bool:
    """Whether `section`'s code is an external library's: it begins by pushing the address it is at, `PUSH20` (0x73)
    and 20 bytes, which the build holds as zeros and the library's creation writes. Solidity's call protection for
    libraries: a call that changes state reverts unless it is a delegate call, and the code tells the two apart by
    comparing the address it runs at with the address it pushes. A contract's code begins otherwise."""
    return section["object"][2:44].lower() == "73" + "00" * 20


def library_own_address(section: dict, address: str) -> Explanation:
    """Where a library's code holds the address it is at, which a construction run for comparison writes as the address
    it runs at, somewhere else. Recognised by its VALUE, as `own_address_immutable` recognises its immutable: the
    deployed code holds the deployed address there. Code that is not a library's has no such region."""
    wanted = address.lower().removeprefix("0x")
    return Explanation(
        what="library address",
        regions=((1, 20),) if is_library_code(section) else (),
        accounts_for=lambda deployed, produced: "the library's own address" if deployed.hex() == wanted else None,
    )


def embedded_metadata(artefact: dict) -> tuple[Explanation | None, str]:
    """The metadata trailer of the runtime code a CREATION code carries, as a region of that creation
    code - and why it cannot be placed, if it cannot.

    A creation code does not end with its metadata. The trailer belongs to the runtime sub-assembly
    embedded inside it, and lands last only when the creation assembly has nothing after it - so
    stripping a trailer off the end takes the right bytes for some contracts and nothing at all for
    others. Measured across 956 distinct builds in four repositories: 804 with nothing after the
    embedded runtime, 151 with a 32-byte data item, one with a whole nested contract. The runtime is
    embedded verbatim, and exactly once, in every one of them.

    The extent is DECLARED, not read off the code. `legacyAssembly` gives the creation assembly as
    `.code` plus `.data`, where `.data["0"]` is the runtime sub-assembly and its `.auxdata` is the
    trailer byte for byte, and the creation assembly carries no `.auxdata` of its own. A build that does
    not say so is REFUSED rather than masked on a guess - the rule `mask_regions` already states, that a
    region comes from what the artefact declares.

    Only the sub-assembly's OFFSET is found by content, because no compiler output gives byte offsets.
    That is asserted rather than assumed: a runtime not appearing exactly once is refused."""
    assembly = artefact.get("legacyAssembly")
    if assembly is None:
        return None, "the build does not declare its assembly, so the metadata trailer cannot be placed"
    if ".auxdata" in assembly:
        return None, "the creation assembly carries metadata of its own, which this does not describe"
    runtime_assembly = (assembly.get(".data") or {}).get("0")
    if not isinstance(runtime_assembly, dict) or ".auxdata" not in runtime_assembly:
        return None, "the creation assembly declares no runtime sub-assembly carrying metadata"
    trailer = bytes.fromhex(runtime_assembly[".auxdata"])
    # Both sides zeroed the same way, so the runtime is found whether or not the contract links a
    # library - and zeroing moves no byte, so the offset holds for the linked form too.
    creation = without_link_addresses(artefact["bytecode"])
    runtime = without_link_addresses(artefact["deployedBytecode"])
    embedded = creation.count(runtime)
    if embedded != 1:
        return None, f"the runtime code appears {embedded} times in the creation code, so its trailer has no place"
    start = creation.find(runtime) + len(runtime) - len(trailer)
    if creation[start : start + len(trailer)] != trailer:
        return None, "the declared metadata is not where the end of the embedded runtime puts it"
    return (
        Explanation(
            what="the embedded runtime's metadata trailer",
            regions=((start, len(trailer)),),
            # Both sides must BE a trailer and name the same compiler. The digest hashes the tree each
            # was built in, so it never matches - but everything else about the trailer still must.
            accounts_for=lambda deployed, produced: (
                "the digest hashes the tree each was built in"
                if strip_metadata(deployed) == b""
                and strip_metadata(produced) == b""
                and compiler_in(deployed) is not None
                and compiler_in(deployed) == compiler_in(produced)
                else None
            ),
        ),
        "",
    )


def differences(onchain: bytes, produced: bytes, explanations: Iterable[Explanation]) -> tuple[list[str], list[str]]:
    """Every way `onchain` differs from `produced`, split into the ones something accounts for and the
    ones nothing does. Empty `unexplained` is the verdict.

    This replaces masking as the thing that DECIDES. Masking makes a comparison possible but weakens
    what it proves: a match becomes a match *modulo the masked regions*, so two sources differing only
    in a value that becomes an immutable - two aggregators with different Chainlink feeds - are
    indistinguishable, and "the only candidate that matched" is not evidence when the thing that would
    have told them apart was excluded before looking.

    They need not be excluded. Most immutables are decided by the source -
    `constructor() Aggregator_PAXG_USD(PAXG_USD.FEED, PAXG_USD.HEARTBEAT, 1, false) {}` - so executing
    the creation code reproduces them. Measured on `Aggregator_stETH_USD_mainnet`: 3356 bytes
    constructed against 3356 deployed, every differing byte inside an immutable region. What genuinely
    cannot be reproduced is named by an `Explanation` and CHECKED there, rather than skipped here.

    Everything else is unexplained, and unexplained means the source is not what was deployed. Each is
    named with both values and its offset, because a human deciding whether a baseline is true needs to
    see them - and because an offset is what makes a difference nothing yet explains diagnosable rather
    than mysterious."""
    if len(onchain) != len(produced):
        return [], [f"length: {len(onchain)} deployed, {len(produced)} produced"]

    explained: list[str] = []
    unexplained: list[str] = []
    covered: set[int] = set()
    for explanation in explanations:
        for start, length in explanation.regions:
            stop = start + length
            covered.update(range(start, stop))
            here, there = onchain[start:stop], produced[start:stop]
            if here == there:
                continue
            reason = explanation.accounts_for(here, there)
            if reason is None:
                unexplained.append(f"{explanation.what} at {start}: deployed {here.hex()}, produced {there.hex()}")
            else:
                explained.append(f"{explanation.what} at {start}: {reason}")

    outside = [i for i, (a, b) in enumerate(zip(onchain, produced)) if a != b and i not in covered]
    if outside:
        unexplained.append(f"{len(outside)} byte(s) differ outside every explained region, first at {outside[0]}")
    return explained, unexplained


def matches(onchain: bytes, artefact: dict) -> tuple[bool, list[str]]:
    """A SCREEN, not a verdict: could this artefact have built the deployed code, ignoring immutables?

    It exists to decide whether constructing is worth an RPC call. `differences` is what decides
    whether a baseline is true, and it needs the constructor run against the chain; running that for
    every candidate build would be one call per (contract, build) where this is free. So: screen here,
    prove there.

    Whether the deployed runtime code is what this artefact builds, and the immutables read off it.

    BOTH SIDES ARE STRIPPED. A build carries its own CBOR trailer and it never equals the deployed
    one, because each hashes the sources and settings of the tree it was built in - so the verdict has
    to rest on the code with both removed. Stripping only the chain's side happened to work while the
    build was forced to emit no metadata, and forcing that was itself the defect: whether the metadata
    is appended changes the CODE BEFORE IT. The compiler emits a terminator only when there is
    something after the code to separate from - ethereum/solidity, `libevmasm/Assembly.cpp`, in
    `assemble()` (https://raw.githubusercontent.com/ethereum/solidity/develop/libevmasm/Assembly.cpp;
    `develop` moves, so `git grep "help tests find miscompilation"` is the durable way to find it):

        if (!m_subs.empty() || !m_data.empty() || !m_auxiliaryData.empty())
            // Append an INVALID here to help tests find miscompilation.
            ret.bytecode.push_back(static_cast<uint8_t>(Instruction::INVALID));

    The CBOR metadata IS that auxiliary data, so a contract with no sub-assemblies and no data section
    loses the `INVALID` along with it, leaving the metadata-off build one byte shorter than anything
    that was ever deployed. Measured on `Aggregator_stETH_USD_mainnet` at a2ac04c401 - one source, one
    compiler: 3302 bytes with metadata off, 3303 after stripping with it on, 3303 deployed.

    The immutables are returned rather than discarded: they are excluded from the comparison, so they
    are the part a human still has to look at - and for the aggregators they are the Chainlink feed
    addresses, which is exactly the thing an audit is about."""
    # The regions are offsets from the START, and the trailer is at the end, so stripping moves none
    # of them.
    references = artefact["deployedBytecode"].get("immutableReferences") or {}
    # A library address is fixed when the build is LINKED, not by the source, so the same source
    # linked against another deployment of the same library is still the source that built this -
    # the same reason immutables are excluded, reached from the other end.
    links = link_references(artefact["deployedBytecode"])
    built = strip_metadata(without_link_addresses(artefact["deployedBytecode"]))
    stripped = strip_metadata(onchain)
    if len(stripped) != len(built):
        return False, []
    values = [
        "0x" + stripped[region["start"] : region["start"] + region["length"]].hex()
        for regions in references.values()
        for region in regions[:1]
    ]
    # A library's own address is decided by where it was created, and the proof reads its value.
    own = {"library address": [{"start": 1, "length": 20}]} if is_library_code(artefact["deployedBytecode"]) else {}
    # Everything the source does not decide, excluded from the comparison in one place.
    excluded = {**references, **links, **own}
    return mask_regions(stripped, excluded) == mask_regions(built, excluded), values
