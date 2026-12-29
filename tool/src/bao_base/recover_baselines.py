"""Recover the source commit of every deployed contract that has no baseline, and prove it on chain.

Reports by default and writes only when told to: a baseline is believed by everything downstream, so
writing one is a deliberate act.

A contract is recorded ONLY when the commit's build matches the deployed code. A candidate that does
not match is reported and skipped - an unrecovered baseline is a known gap, and a wrong one is a lie.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import eth_abi.abi
from codetiming import Timer
from Crypto.Hash import keccak
from eth_abi.exceptions import DecodingError
from tabulate import tabulate

from bao_base import log
from bao_base.deployment_baselines import (
    DEPLOY_TAGS,
    FETCH_BRANCHES,
    FETCH_TAGS,
    LABELS,
    RECORD,
    Baseline,
    Deleted,
    Made,
    OldName,
    OriginUnanswered,
    Pending,
    PushStopped,
    Review,
    Tag,
    UnknownSchema,
    UnreadableRecord,
    add,
    add_labels,
    commit_reach,
    delete_replaced_tags,
    derived_tags,
    drop,
    held_objects,
    held_tags,
    identity_of,
    key,
    label_error_lines,
    label_errors,
    make_tags,
    off_default_branch,
    old_names,
    origin_heads,
    origin_tags,
    out_of_step,
    push_to_origin,
    read_baselines,
    read_labels,
    remove_labels,
    replaced_labels,
    replaced_tags,
    review,
    stale_tags,
    write_baselines,
    write_pending_tags,
)
from bao_base.deployment_records import Entry, Problem, read_records
from bao_base.deployment_recovery import (
    all_commits,
    artefact_for,
    build_id,
    commit_timestamp,
    compiler_in,
    creation_block,
    differences,
    embedded_metadata,
    Explanation,
    matches,
    own_address_immutable,
    checkouts_by_repository,
    export_tree,
    install_toolchain,
    library_own_address,
    link_libraries,
    pins_other_than,
    run_git,
    search_passes,
    source_blobs,
    sources_at,
    source_text,
    still_to_try,
    strip_metadata,
    submodules_along,
    submodules_at,
    without_link_addresses,
)
from bao_base.state_findings import (
    EtherscanRefused,
    History,
    UnreadableStateFile,
    etherscan,
    etherscan_key,
    take_older_state_files,
    upgrades,
    verified_source,
)
from bao_base.state_findings import complete as complete_state_files
from bao_base.submodule_state import Here

LOGGER = logging.getLogger(__name__)


def _keccak256(data: bytes) -> str:
    """keccak256, because that is what this ecosystem hashes with.

    sha256 was the first choice and it was convenience deciding a format other people have to verify
    against: it is in the stdlib, and keccak is not. But anyone checking a recorded digest by hand
    reaches for `cast keccak`, and a record exists to be checked."""
    digest = keccak.new(digest_bits=256)
    digest.update(data)
    return digest.hexdigest()


class _ChainRefused(Exception):
    """A `cast` command did not answer, carrying what it said.

    Raised rather than returned as an absence, because the two are different findings and only one of
    them is about the contract: a chain that cannot be reached, a key that has expired and a node
    without the history are all problems with the ASKING, while "there is no code at this address" is
    an answer. Collapsing them told the reader their contract could not be proved when in truth it
    had never been examined."""


def _cast(*arguments: str) -> str:
    """One `cast` command's output. Raises `_ChainRefused` with its own words if it did not answer.

    Every chain call passes through here, so this is where they are counted and timed, by kind - the
    `rpc` method is part of the kind, since `eth_getBlockReceipts` and `eth_call` cost very differently.
    A refused call is timed too: a rate limit spends its wait whether or not it answers. There is no line
    per call, only the summary's rows, because a run makes thousands of them."""
    kind = " ".join(arguments[:2]) if arguments[0] == "rpc" else arguments[0]
    with Timer(name=f"cast {kind}", logger=None):
        done = subprocess.run(["cast", *arguments], capture_output=True, text=True)
    if done.returncode != 0:
        said = (done.stderr or done.stdout or "").strip().splitlines()
        raise _ChainRefused(f"`cast {arguments[0]}` failed: {said[0] if said else 'it said nothing'}")
    return done.stdout.strip()


def _stage(name: str, what: str) -> Timer:
    """A timer for one stage of a run: its line, an INFO2 record, is `what` and the seconds it took, and
    its time is added to `name`'s row in the summary `run` closes with.

    The NAME is the stage and the line carries the particulars - which contract, commit, source - so the
    summary adds up a stage however many things it ran for, and nothing reads a line back to do it."""
    return Timer(
        name=name, text=lambda seconds: f"  {what}: {seconds:.2f}s", logger=lambda line: LOGGER.log(log.INFO2, line)
    )


def _json_or_none(answer: str) -> object | None:
    """`answer` parsed as JSON, or None when it is not JSON - for the caller to report what was said."""
    try:
        return json.loads(answer)
    except json.JSONDecodeError:
        return None


def _deployed_code(address: str, chain: str) -> tuple[bytes | None, str]:
    """The runtime code at an address, and what stopped the reading if it could not be read.

    `cast` reads the endpoint from foundry.toml and the environment itself, so no key is handled here.

    An address with NO code answers `(None, "")`: the chain replied, and what it said is that nothing
    is deployed there. A chain that could not be asked answers `(None, <its words>)`, and the caller
    says which - the two are different findings about different things."""
    try:
        answer = _cast("code", address, "--rpc-url", chain)
    except _ChainRefused as refused:
        return None, str(refused)
    if not answer.startswith("0x"):
        return None, f"`cast code` answered {answer[:60]!r}, which is not code"
    body = answer[2:]
    return (bytes.fromhex(body) if body else None), ""


def _deployment(address: str, chain: str, claimed: str) -> tuple[tuple[int, str] | None, str]:
    """The block the contract was created in and that block's UTC timestamp, or None.

    `claimed` - the manifest's `deploymentTime` - only ESTIMATES where to look, because it is the
    deploy SCRIPT's time. A script forge runs writes the `block.timestamp` it ran at, which is before the
    block that mines the deploy. A time taken from a computer's clock after the broadcast is after it -
    2m55s after, for BaoPauser. One time is shared across a whole batch of aggregators deployed at different
    moments. Two mainnet aggregators record a time whose block holds no code at all, so the search
    runs both ways from the estimate, and the head of the chain bounds the half that runs forward.

    The second half of the answer is what stopped the search, said in the chain's own words where the
    chain is what stopped it. A search that ran and found nothing is `(None, "")`: the blocks were
    read and none of them is where this contract began."""
    try:
        at = _cast(
            "find-block",
            str(int(datetime.fromisoformat(claimed.replace("Z", "+00:00")).timestamp())),
            "--rpc-url",
            chain,
        )
        if not at.isdigit():
            return None, f"`cast find-block` answered {at[:60]!r}, which is not a block number"
        head = _cast("block-number", "--rpc-url", chain)
        if not head.isdigit():
            return None, f"`cast block-number` answered {head[:60]!r}, which is not a block number"

        def has_code(block: int) -> bool:
            return _cast("code", address, "--rpc-url", chain, "--block", str(block)) not in ("", "0x")

        block = creation_block(has_code, near=int(at), ceiling=int(head))
        if block is None:
            return None, ""
        seconds = _cast("block", str(block), "--rpc-url", chain, "--field", "timestamp")
    except _ChainRefused as refused:
        return None, str(refused)
    if not seconds.isdigit():
        return None, f"`cast block` answered {seconds[:60]!r}, which is not a timestamp"
    return (block, datetime.fromtimestamp(int(seconds), tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")), ""


def _created(address: str, chain: str, estimate: str) -> str | None:
    """The time of the block that created `address` on `chain`, searched for near `estimate`, or None where the chain
    shows none."""
    found, _ = _deployment(address, chain, estimate)
    return found[1] if found is not None else None


def _complete_state_files(root: Path) -> list[str]:
    """Each state file completed from the record and the proxies' events, and what stopped an entry, each said."""
    fetchers: dict[str, Callable[[dict[str, str]], dict]] = {}

    def fetcher(network: str) -> Callable[[dict[str, str]], dict]:
        if network not in fetchers:
            fetchers[network] = etherscan(lambda: etherscan_key(root, network))
        return fetchers[network]

    def history(proxy: str, network: str, chain_id: int) -> History:
        return upgrades(proxy, chain_id, fetcher(network))

    def verified(address: str, network: str, chain_id: int) -> tuple[str, str] | None:
        return verified_source(address, chain_id, fetcher(network))

    with _stage("state files", "complete the state files from the record"):
        try:
            problems = complete_state_files(root, read_baselines(root), _created, history, verified)
        except (EtherscanRefused, UnreadableStateFile) as refused:
            problems = [str(refused)]
    for problem in problems:
        LOGGER.info(f"  {problem}")
    return problems


# BaoFactory's address, the same on every chain. A copy of `BaoFactoryBytecode.PREDICTED_PROXY` in
# lib/bao-factory, which Python cannot import; a test holds the two equal.
BAO_FACTORY = "0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"

# BaoFactory's functions that create a contract, by selector: the types of each one's arguments, the creation code
# and the salt last. A copy of the `deploy` declarations of `IBaoFactory` in lib/bao-factory, which Python cannot
# import; a test holds the two equal.
FACTORY_DEPLOYS: dict[bytes, tuple[str, ...]] = {
    bytes.fromhex(_keccak256(f"deploy({','.join(types)})".encode()))[:4]: types
    for types in (("bytes", "bytes32"), ("uint256", "bytes", "bytes32"))
}

# The deterministic deployer forge creates each external library a script links through, the same on every
# chain. A copy of forge-std's `CREATE2_FACTORY` (lib/forge-std/src/Base.sol), which Python cannot import; a
# test holds the two equal.
CREATE2_DEPLOYER = "0x4e59b44847b379578588920cA78FbF26c0B4956C"


def _creation_payload(address: str, chain: str, block: int) -> tuple[bytes | None, str]:
    """The payload that created the contract - its creation bytecode with the constructor's arguments
    appended - and, where there is none to read, what the deploy block says instead.

    Read from the node, not a block explorer: CI has an RPC and no Etherscan key, and Etherscan's free
    plan does not serve Base at all. The deploy block is where the address first holds code, so the
    transaction that created it is in that block, and a transaction that creates a contract at top level
    names it in its receipt's `contractAddress`. That transaction's input IS the payload.

    A contract created INSIDE another transaction has no receipt naming it. forge creates each library a
    script links by a call to the CREATE2 deployer, whose input is a 32-byte salt and then the creation
    code: the call whose salt and code give this address (EIP-1014) created it, and its code is the
    payload. BaoFactory names each contract it creates in its `Deployed` event. Where that event's
    transaction calls one of the factory's `deploy` functions itself, with the event's salt, the call's
    `initCode` is the payload. A transaction that calls anything else does not carry the code that created
    the contract in its input, so the answer is what the transaction calls rather than a payload. Anything
    else - no receipt, no call, no event - is said with the block it was read from.

    Which of these it was is a fact about the deployment, the same at every commit, so it is read once,
    before the search. A node that cannot be asked answers in its own words, because that is a problem
    with the asking and says nothing about how the contract was created."""
    wanted = address.lower()

    def sent(transaction_hash: str) -> bytes:
        """The input of a transaction in the block."""
        answer = _cast("rpc", "eth_getTransactionByHash", transaction_hash, "--rpc-url", chain)
        transaction = _json_or_none(answer)
        if not isinstance(transaction, dict) or not str(transaction.get("input", "")).startswith("0x"):
            raise _ChainRefused(
                f"`cast rpc eth_getTransactionByHash` answered {answer[:60]!r}, which is not a transaction"
            )
        return bytes.fromhex(transaction["input"][2:])

    try:
        answer = _cast("rpc", "eth_getBlockReceipts", hex(block), "--rpc-url", chain)
        receipts = _json_or_none(answer)
        if not isinstance(receipts, list):
            return None, f"`cast rpc eth_getBlockReceipts` answered {answer[:60]!r}, which is not a list of receipts"
        created = [receipt for receipt in receipts if (receipt.get("contractAddress") or "").lower() == wanted]
        if created:
            return sent(created[0]["transactionHash"]), ""
        deployer = bytes.fromhex(CREATE2_DEPLOYER[2:])
        for receipt in receipts:
            if (receipt.get("to") or "").lower() != CREATE2_DEPLOYER.lower():
                continue
            called = sent(receipt["transactionHash"])
            salt, creation = called[:32], called[32:]
            # keccak256(0xff ++ deployer ++ salt ++ keccak256(creation)), its last 20 bytes: where CREATE2 creates it
            if (
                creation
                and _keccak256(b"\xff" + deployer + salt + bytes.fromhex(_keccak256(creation)))[-40:] == wanted[2:]
            ):
                return creation, ""
        # `Deployed(address indexed deployed, bytes32 indexed salt, uint256 indexed value)`, as IBaoFactory declares
        # it: the event's signature and its three indexed fields are its four topics.
        topic = "0x" + _keccak256(b"Deployed(address,bytes32,uint256)")
        for receipt in receipts:
            for event in receipt.get("logs") or []:
                topics = event.get("topics") or []
                if (
                    event.get("address", "").lower() != BAO_FACTORY.lower()
                    or len(topics) != 4
                    or topics[0] != topic
                    or "0x" + topics[1][-40:].lower() != wanted
                ):
                    continue
                by_factory = f"created by BaoFactory in transaction {receipt['transactionHash']}"
                if (receipt.get("to") or "").lower() != BAO_FACTORY.lower():
                    return None, (
                        f"{by_factory}, which is sent to {receipt.get('to')}: the code that created it is read only "
                        "from a transaction that calls the factory's `deploy` itself"
                    )
                called = sent(receipt["transactionHash"])
                types = FACTORY_DEPLOYS.get(called[:4])
                if types is None:
                    return None, (
                        f"{by_factory}, which calls the factory's function 0x{called[:4].hex()}: the code that "
                        "created it is read only from a call of the factory's `deploy`"
                    )
                signature = f"deploy({','.join(types)})"
                try:
                    *_, creation, salt = eth_abi.abi.decode(types, called[4:])
                except DecodingError as undecoded:
                    return None, f"{by_factory}, whose input does not decode as `{signature}`: {undecoded}"
                if "0x" + salt.hex() != topics[2].lower():
                    return None, (
                        f"{by_factory}, which calls `{signature}` with the salt 0x{salt.hex()}, and the event that "
                        f"names it carries the salt {topics[2]}"
                    )
                return creation, ""
    except _ChainRefused as refused:
        return None, str(refused)
    return None, (
        f"no transaction in block {block} created it, no call there to the CREATE2 deployer gives its address, and no"
        " BaoFactory `Deployed` event there names it"
    )


def _construct(creation: str, chain: str, block: int) -> tuple[bytes | None, str]:
    """The runtime code this creation bytecode produces, by running its constructor.

    `eth_call` against a creation payload returns what the constructor returns, which IS the runtime
    code - so the immutables it writes are in the answer, and the comparison no longer has to exclude
    them. No transaction, no key, nothing written.

    AT THE DEPLOY BLOCK, because a constructor can capture chain state: one of the pauser's immutables
    is a `block.timestamp`, and running now would reproduce today's rather than the deploy's. It needs
    an archive node, which is the same thing the creation-block search already needs.

    `creation` is the payload as DEPLOYED - the creation bytecode with the constructor's arguments
    appended, which is how a deployment transaction carries them. The aggregators need none
    (`constructor() Aggregator_PAXG_USD(PAXG_USD.FEED, PAXG_USD.HEARTBEAT, 1, false) {}` hard-codes
    everything), so for them the payload IS the bytecode; harbor's do
    (`Genesis_v1(address minter_)`, `StabilityPool_v1(address minter_, address liquidationToken_, …)`)
    and running those without arguments silently constructs a contract whose immutables are zero -
    which then fails the comparison as though the SOURCE were wrong. `constructor_arguments` is where
    the real ones come from.

    The second half of the answer is why there is no code, said in the chain's own words. A
    constructor that REVERTED and a node that could not be reached both leave nothing to compare, and
    only the first is about this contract - so the reason travels up rather than being flattened into
    an absence the caller has to guess at."""
    try:
        answer = _cast("call", "--rpc-url", chain, "--block", str(block), "--create", creation)
    except _ChainRefused as refused:
        return None, str(refused)
    if not answer.startswith("0x"):
        return None, f"`cast call` answered {answer[:60]!r}, which is not code"
    if len(answer) <= 2:
        return None, "the constructor returned no code"
    return bytes.fromhex(answer[2:]), ""


def _constructor_arguments(
    payload: bytes, creation: bytes, explanations: Iterable[Explanation]
) -> tuple[str | None, str]:
    """The arguments the deployment appended to `creation`, as hex, and why there are none if so.

    `payload` is what created the contract, read once from its creating transaction by
    `_creation_payload`. A payload that is not this build says the tail is somebody else's arguments and
    must not be used, which is a reason not to trust this candidate and nothing more.

    READ, not guessed: a deployment transaction carries the creation bytecode with the arguments
    ABI-encoded after it, so whatever follows our own build's bytecode in the deployed payload IS
    what was passed. Nothing needs to know the constructor's signature, and nothing is decoded.

    The prefix is CHECKED rather than assumed: if the payload does not begin with the bytecode this
    build produced, the tail is not this contract's arguments and returning it would construct
    something arbitrary. That check is also why an empty answer is a real one - a constructor that
    takes nothing leaves the payload equal to the bytecode.

    The prefix is compared with the metadata EXPLAINED, not stripped. A rebuild's CBOR trailer never
    equals the deployed one - each hashes the sources and settings of the tree it was built in - so a
    byte-exact prefix would refuse every contract rather than the wrong ones. Stripping cannot reach it
    either: a creation code's trailer belongs to the runtime embedded inside it, so it is interior
    wherever the creation assembly has a data section or a nested contract after it, and stripping the
    end then removes nothing. `embedded_metadata` names that region from the compiler's declaration and
    checks the difference there is a digest and nothing else. The trailer's LENGTH is part of the code
    either way, so where the arguments begin is not in doubt."""
    if len(payload) < len(creation):
        return None, (
            f"the deployed creation payload is {len(payload)} bytes, shorter than the {len(creation)} this build "
            "produces, so none of it can be this contract's arguments"
        )
    _, unexplained = differences(payload[: len(creation)], creation, explanations)
    if unexplained:
        return None, "the deployed creation payload is not what this build produces: " + "; ".join(unexplained)
    return payload[len(creation) :].hex(), ""


def _build(tree: Path, source: str, out: Path, compiler: str) -> tuple[bool, str]:
    """Compile this source file and its closure, exactly as the deploy would have.

    PINNED to `compiler`, which is REQUIRED, because a commit does not fix the compiler on its own: it
    fixes it only as far as the pragma and `foundry.toml` do, and the rest is whatever versions this
    machine has installed. The aggregators pin `0.8.30` exactly, bao-base's sources are mostly ranges,
    and a rebuild that picks a different version from the deploy's is asked to match bytecode it cannot
    produce. A contract whose deployed code names no compiler is refused by the caller and never
    reaches here - building it unpinned would be this function choosing a version nothing vouches for.

    ONE source per build, and the exit code is that source's answer. Compiling the group together was
    cheaper - twenty aggregators at one commit share a closure - but `forge` writes no artefact for ANY
    source when one of them does not compile, so one broken file discarded every contract waiting at
    that commit, each then reported as "no candidate built what is deployed": a search that found
    nothing, where in truth it never looked. Measured at 1.6-1.7x the time for the whole run, against a
    defect that hides contracts, and it also removes the split-on-failure path that recovering the
    group's other answers would otherwise need.

    METADATA IS LEFT ON, and that one setting decides whether anything matches at all. It was forced
    off - `FOUNDRY_CBOR_METADATA=false`, `FOUNDRY_BYTECODE_HASH=none` - because the metadata embeds
    source hashes that cannot be expected to agree. True, and the action was still wrong: the trailer
    is stripped from both sides anyway, and disabling it changes the CODE BEFORE IT. `Assembly.cpp`
    ends the code with an `INVALID` only when something follows it to separate from, and the metadata
    is that something (`!m_subs.empty() || !m_data.empty() || !m_auxiliaryData.empty()`), so a contract
    with no sub-assemblies and no data section loses the byte along with the metadata:

        ethereum/solidity, libevmasm/Assembly.cpp, in `assemble()`
        https://raw.githubusercontent.com/ethereum/solidity/develop/libevmasm/Assembly.cpp

    (`develop` moves, so the line will not stay where it is; `git grep "help tests find
    miscompilation"` finds it in any checkout.) Measured on
    `Aggregator_stETH_USD_mainnet` at a2ac04c401, one source, one compiler:

        metadata off   3302 bytes, strips to 3302, ends ...610cb956
        metadata on    3356 bytes, strips to 3303, ends ...610cb956fe
        deployed       3356 bytes, strips to 3303, ends ...610cb956fe

    So the metadata-off build was a byte shorter than anything that has ever been deployed. It is not
    alignment padding - one byte, never a computed count, and 3303 is no more word-aligned than 3302.
    `BaoPauser_v1` recovered anyway because it HAS a data section, which puts its terminator further
    back where stripping the trailer does not reach - which is how a defect survives its first
    success."""
    done = subprocess.run(
        # `legacyAssembly` is what DECLARES the creation code's layout - which of its sections is the
        # runtime, and the metadata trailer that section carries - so the comparison against the
        # deployed creation payload reads the compiler's own answer instead of inferring one. Requesting
        # it selects an output and does not change the code emitted, which is checked by
        # `test_asking_for_the_assembly_does_not_change_the_code`.
        ["forge", "build", source, "--use", compiler, "--extra-output", "evm.legacyAssembly"],
        cwd=tree,
        capture_output=True,
        text=True,
        env={**_environment(), "FOUNDRY_OUT": str(out)},
    )
    # RETURNED, not printed. A build that fails is the ordinary way a commit is ruled out - a source
    # whose pragma pins a compiler the deployed code does not name cannot have built it - and a search
    # over a thousand commits rules out most of them. Writing forge's whole output each time buried the
    # run in `Error:` lines for its most expected outcome, and made the tool look broken while it
    # worked. The caller decides: one line always, this behind a verbosity level, where it is what a
    # diagnosis needs.
    return done.returncode == 0, (done.stdout + done.stderr).strip()


def _environment() -> dict[str, str]:
    """The caller's environment with every FOUNDRY_* variable dropped but the install location.

    The same scrub `verify-audit` applies, for the same reason: those variables steer the build -
    optimizer, via_ir, remappings, artefact paths - so letting them through would make a recovery
    depend on the shell it was started from, and a baseline must not."""
    return {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_") or k == "FOUNDRY_DIR"}


@dataclass
class _Wanted:
    """One contract still looking for its baseline, and everything already known about it."""

    entry: Entry
    onchain: bytes
    block: int
    deployed: str
    # What created it: the creation bytecode with the constructor's arguments appended.
    payload: bytes


def _try_commit(
    root: Path,
    commit: str,
    pending: dict[str, _Wanted],
    checkouts: dict[str, list[Path]],
) -> tuple[dict[str, tuple], set[str]]:
    """Export ONE tree at `commit`, then build each contract that is looking there on its own.

    The export is shared because making it is expensive and identical for every contract at this
    commit - the commit's files plus every submodule at its recorded gitlink, recursively. The BUILDS are not
    shared, because `forge` writes no artefact for any source in a build that fails, so grouping them
    made one source's syntax error into every waiting contract's missing baseline. `build_id` still
    keeps the work bounded by the number of distinct builds in the repository rather than by the number
    of candidates.

    Returns what matched, and which contracts were actually COMPARED here - the second being every
    contract this commit produced a build for, matching or not. It is smaller than `pending` whenever a
    source is declared nowhere at this commit, does not compile, or was built by a compiler the chain
    does not name, and the caller needs it because "compared against 5 builds" and "reached 5 commits
    and built at one of them" are different reports of a failed search."""
    # (path, name as declared THERE) - the two differ wherever the contract was renamed after its
    # deploy, and it is the declared name the build produces an artefact under.
    # ONE resolution per question, not per contract. Locating a source greps the whole commit, and the
    # question it answers is (name, recorded path) - so twenty-three deployments of one contract type
    # ask it twenty-three times and get the same answer. Measured on harbor: 26ms a time, 1204 commits
    # by 23 contracts, twelve minutes of a thirty-three minute run. And every question shares each search.
    questions = {(w.entry.name, w.entry.recorded_path or "") for w in pending.values() if w.entry.name}
    with _stage("locate source", f"locate {len(questions)} source(s) at {commit[:10]}"):
        resolved = sources_at(root, commit, questions, checkouts)
    located = {
        k: found
        for k, w in pending.items()
        if w.entry.name and (found := resolved[(w.entry.name, w.entry.recorded_path or "")])
    }
    # BEFORE the export, which costs about a second per commit and dwarfs what it saves afterwards: a
    # source pinning one compiler exactly cannot have produced bytecode another one wrote, and both
    # are readable from git. A commit every candidate is ruled out at never needs a tree at all.
    sources = {}
    # Each source read once, for the reason `resolved` gives: twenty-three deployments of one contract
    # type share one file.
    texts: dict[str, str] = {}
    for entry_key, (source, declared) in located.items():
        wanted = compiler_in(pending[entry_key].onchain)
        # A source inside a submodule is read at the commit the superproject records for it, like one in
        # this repository's own tree. `sources_at` found it by reading exactly there, so it is readable.
        if wanted and source not in texts:
            with _stage("pin screen", f"pin screen {source} at {commit[:10]}"):
                texts[source] = source_text(root, commit, source, submodules_along(root, commit, source, checkouts))
        pinned = pins_other_than(texts[source], wanted) if wanted else None
        if pinned is not None:
            LOGGER.log(log.INFO1, f"  {commit[:10]}: {source} pins {pinned}, and the deployed code names {wanted}")
            continue
        sources[entry_key] = (source, declared)
    if not sources:
        return {}, set()
    with tempfile.TemporaryDirectory(prefix="recover-baseline-") as scratch:
        tree = Path(scratch) / "tree"
        with _stage("export tree", f"export tree at {commit[:10]}"):
            missing = export_tree(root, commit, tree, checkouts)
        with _stage("install toolchain", f"install toolchain at {commit[:10]}"):
            unavailable = install_toolchain(tree)
        # Said once per export rather than per build: every contract at this commit would otherwise
        # repeat it, and it only explains a build failure that has not happened yet.
        if unavailable:
            LOGGER.log(log.INFO1, f"  {commit[:10]}: the pinned toolchain could not be installed: {unavailable}")
        found = {}
        compared: set[str] = set()
        for position, (entry_key, (source, declared)) in enumerate(sorted(sources.items())):
            # Its OWN output directory, so no artefact can be read as another source's: a failed
            # build writes none, and a shared directory would leave whatever was there before.
            out = Path(scratch) / f"out-{position}"
            # The deployed code says which compiler built it. Without that the rebuild takes
            # whatever this machine has installed, and a version that merely happens to be here
            # would end up recorded as the one that produced the bytecode.
            wanted = compiler_in(pending[entry_key].onchain)
            if wanted is None:
                LOGGER.info(f"  {commit[:10]}: {source} — the deployed code names no compiler, so nothing pins it")
                continue
            with _stage("build", f"build {source} at {commit[:10]}"):
                compiled, forge_said = _build(tree, source, out, wanted)
            if not compiled:
                # One source's failure is one source's answer. Building the whole group at once
                # made it everybody's: `forge` writes no artefact for ANY source when one of them
                # does not compile, so a single broken file discarded every contract waiting at
                # this commit and each was reported as "no candidate built what is deployed" -
                # a search that found nothing, where in truth it never looked. Measured twice in
                # the aggregators' own history, at fa8d73f7ae and at HEAD.
                note = f"  {commit[:10]}: {source} does not compile here"
                # A build failing right after something could not be exported is almost always that,
                # and reporting only "does not build" sends the reader nowhere.
                if missing:
                    note += f", and these could not be exported: {' '.join(missing)}"
                LOGGER.info(note)
                # What forge actually said, for the reader who has to work out WHY this commit was
                # ruled out - a pragma pinning a compiler the deployed code does not name reads very
                # differently from a source that genuinely does not compile.
                for line in forge_said.splitlines():
                    LOGGER.log(log.INFO2, f"      {line}")
                continue
            artefact, unusable = artefact_for(out, source, declared)
            if artefact is None:
                # Reported, not skipped: the fleet has twelve contract names declared in two files
                # at once, and a silent skip makes that read as "no candidate built what is
                # deployed" - a search that found nothing rather than one that could not look.
                LOGGER.log(log.INFO1, f"  {commit[:10]}: {source}: {unusable}")
                continue
            # solc writes into the artefact which version produced it, so the pin is CHECKED rather
            # than trusted: `--use` resolving to something else, or being ignored, would otherwise
            # leave a match that says it was built by a compiler it was not.
            built_by = (artefact.get("metadata") or {}).get("compiler", {}).get("version", "")
            if not built_by.startswith(wanted):
                LOGGER.info(
                    f"  {commit[:10]}: {source} was built by {built_by or 'an unnamed compiler'}, "
                    f"not the {wanted} the deployed code names",
                )
                continue
            compared.add(entry_key)
            agreed, immutables = matches(pending[entry_key].onchain, artefact)
            if agreed:
                found[entry_key] = (commit, source, declared, artefact, immutables)
        return found, compared


def _screening(commits: list[tuple[str, str]]) -> str:
    """How a contract's screens read in a report: how many, a few of them, and WHY none proved it.

    COUNTED, not listed: a contract that screens everywhere printed hundreds of hashes on one line,
    which is the same fact repeated rather than information. The REASONS are said because they are
    different remedies - a constructor that disagreed is a source question, one that was never run
    because a library address is unknown is not - and a single sentence covering all of them told the
    reader the constructor disagreed about contracts whose constructor never ran."""
    shown = ", ".join(at[:10] for at, _ in commits[:3])
    if len(commits) > 3:
        shown += f", and {len(commits) - 3} more"
    reasons = " / ".join(dict.fromkeys(reason for _, reason in commits))
    return f"screened at {len(commits)} commit(s) ({shown}); {reasons}"


def _listing(title: str, rows: list[tuple[str, str, str, str]], footer: str = "") -> None:
    """One titled block with the rows behind its count, aligned, and a footer said once if there is one.

    EVERY count this run prints ends up here. A count on its own is not a report: nobody can act on "5
    cannot be read" or "11 described by two manifests that disagree" without going to find out which,
    and in a long run those numbers sit eighty lines above the end with nothing next to them."""
    if not rows:
        return
    LOGGER.info(f"{len(rows)} {title}:")
    widths = [max(len(row[column]) for row in rows) for column in range(3)]
    for identity, name, where, reason in sorted(rows):
        LOGGER.info(f"  {identity:<{widths[0]}}  {name:<{widths[1]}}  {where:<{widths[2]}}  {reason}")
    if footer:
        LOGGER.info(f"  {footer}")


def _problem_rows(problems: list[Problem]) -> list[tuple[str, str, str, str]]:
    """One row per problem: what identifies it, what it is called, where it is written, and what is wrong.

    Each row names EVERY manifest describing the contract, not the one the merge happened to keep - where
    two disagree, the kept one is as likely to be the innocent file. An entry `review` could not key has
    no address to be named by, since not having one is what it is, so it is identified by the path it
    records, which is what a reader greps for."""
    return [
        (
            key(*identity_of(problem.entry))
            if problem.entry.chain_id and problem.entry.address
            else (problem.entry.recorded_path or problem.entry.name or "(unidentified)"),
            problem.entry.name or "(unnamed)",
            ", ".join(problem.entry.manifests or (problem.entry.manifest,)),
            problem.reason,
        )
        for problem in problems
    ]


def _listings(account: list[Problem], found: Review, searched: str = "") -> None:
    """Everything this run leaves unsettled: the contracts with no baseline, and what the record raises.

    A baseline no state file names IS recorded, so it does not belong among the contracts with no baseline
    - it is its own listing, as is a disagreement between manifests, which can be about an address that
    already has a baseline. `verify-audit` names both; this run counted them, and it is the same data
    either way. A run that writes has dropped each such baseline before its review, and lists none.

    Called on the early exit as well, because a repository whose keyable contracts all have baselines
    returns before the search - and that is the state a finished one sits in permanently."""
    _listing("not recorded", _problem_rows(account), searched)
    _listing("described by two manifests that disagree", _problem_rows(found.conflicts))
    _listing(
        "recorded but no state file names them",
        [
            (
                key(baseline.chainId, baseline.address),
                baseline.contractType,
                baseline.source,
                f"recorded at {baseline.commit[:10]}, and no state file holds this address",
            )
            for baseline in found.unnamed
        ],
    )


def _selected(wanted: str, chain: str, chain_id: int, address: str) -> bool:
    """Whether `--only` names this deployed contract, by either spelling. An empty selector names all.

    ONE definition for both modes. Recovery narrows the backlog and `--reprove` narrows the record -
    disjoint sets, since a contract leaves one by entering the other - but "only this contract" is the
    same idea either way, and two copies of the matching would drift apart at the first fix.

    A deployed contract is a chain AND an address: `0xA8643E35…` is `Aggregator_stETH_AAPL_arbitrum` on
    42161 and `Aggregator_hsfxUSD_ETH_USD_mainnet` on 1, so an address alone selects both. The name is
    accepted too, because it is what the progress lines print and a person copies what they see."""
    return not wanted or wanted in (key(chain_id, address), f"{chain}/{address}".lower())


def _reprove(root: Path, baselines: dict[str, Baseline]) -> list[tuple[str, str, str, str]]:
    """Rebuild each baseline from what it records and check it still produces the bytecode it claims.

    `creationBytecodeKeccak256` is where the chain's verdict lives on. The screen and the constructor
    proof ran once, at recovery, against the deployed code; afterwards that hash is the only thing
    carrying the result, and nothing has ever read it back. This reads it back.

    ONE export per COMMIT rather than per baseline - twelve commits carry the aggregators' eighty-three
    records - and the compiler comes from the baseline, whose version prefix is what `--use` takes.

    No chain and no search: the commit, the source, the compiler and the settings are all recorded, so
    this says whether the repository still holds a tree that builds what was deployed. It cannot say
    that a fresh search would choose the same commit; only a full re-derive does that."""
    failed: list[tuple[str, str, str, str]] = []
    # The tree's own layout, which every export reads and no export changes - so once, here.
    checkouts = checkouts_by_repository(root)
    at_commit: dict[str, list[Baseline]] = {}
    for baseline in baselines.values():
        at_commit.setdefault(baseline.commit, []).append(baseline)
    for position, (commit, wanted) in enumerate(sorted(at_commit.items()), start=1):
        LOGGER.log(log.INFO1, f"[{position:>3}/{len(at_commit)}] {commit[:10]}  {len(wanted)} baseline(s)")
        with tempfile.TemporaryDirectory(prefix="reprove-") as scratch:
            tree = Path(scratch) / "tree"
            with _stage("export tree", f"export tree at {commit[:10]}"):
                missing = export_tree(root, commit, tree, checkouts)
            with _stage("install toolchain", f"install toolchain at {commit[:10]}"):
                unavailable = install_toolchain(tree)
            if unavailable:
                LOGGER.log(log.INFO1, f"  {commit[:10]}: the pinned toolchain could not be installed: {unavailable}")
            for index, baseline in enumerate(sorted(wanted, key=lambda b: b.address)):
                entry_key = key(baseline.chainId, baseline.address)
                row = (entry_key, baseline.contractType, baseline.source)
                out = Path(scratch) / f"out-{index}"
                # The version prefix, because that is what `--use` resolves; the record carries the
                # full `0.8.30+commit.73712a01`, which is what the artefact is then checked against.
                with _stage("build", f"build {baseline.source} at {commit[:10]}"):
                    compiled, forge_said = _build(tree, baseline.source, out, baseline.compiler.split("+")[0])
                if not compiled:
                    note = f"does not rebuild at {commit[:10]}: {baseline.source} no longer compiles"
                    if missing:
                        note += f", and these could not be exported: {' '.join(missing)}"
                    failed.append((*row, note))
                    LOGGER.log(log.INFO2, f"      {forge_said}")
                    continue
                artefact, unusable = artefact_for(out, baseline.source, baseline.contractType)
                if artefact is None:
                    failed.append((*row, f"does not rebuild at {commit[:10]}: {unusable}"))
                    continue
                # The same unlinked form the baseline recorded, so this needs no chain to reproduce
                # it: a library address is not part of what the source, compiler and settings decide.
                digest = _keccak256(without_link_addresses(artefact["bytecode"]))
                if digest != baseline.creationBytecodeKeccak256:
                    built_by = (artefact.get("metadata") or {}).get("compiler", {}).get("version", "")
                    note = f"does not rebuild to {baseline.creationBytecodeKeccak256[:16]}… at {commit[:10]}"
                    if built_by and built_by != baseline.compiler:
                        # Said only here: a compiler difference is the likeliest cause, and naming it
                        # beside a passing hash would be noise.
                        note += f" (built by {built_by}, recorded {baseline.compiler})"
                    failed.append((*row, note))
    return failed


@dataclass
class Recovery:
    """What a run produced: the record it derived, and every contract that is not in it.

    Returned rather than printed, so a caller can ask what a regeneration would change without parsing a
    transcript to find out. The three lists are already IN `account` - which carries every contract that
    will not be in the record - but each has a remedy of its own to print, and `account` alone cannot say
    which contract needs which."""

    baselines: dict[str, Baseline]
    account: list[Problem]
    refused: list[tuple[str, Entry, str]]
    # Each screen that did not prove it, as (commit, why) - the reasons differ and so do their
    # remedies, so a caller must be able to say which rather than one sentence for all of them.
    unproven: list[tuple[str, Entry, list[tuple[str, str]]]]
    recovered: int
    built: int
    # Every commit the search ran over, newest first, as (commit, timestamp). The provenance of a
    # "nothing built it": that means nothing in ANY ref did, which is worth saying with the range.
    dated: list[tuple[str, str]]


def recover(
    root: Path,
    found: Review,
    outstanding: list[Entry],
    *,
    regenerate: bool,
    write: bool,
) -> Recovery:
    """Find the commit that built each contract in `outstanding`, and prove it against the deployed code.

    Everything that needs the chain, the git history, or a build. It narrates progress as it goes, because
    a run is minutes long and silence reads as a hang - but the closing REPORT belongs to the caller, which
    is what lets a second caller say something different about the same result."""
    # Every contract that will NOT be in the record when this run ends, and why - seeded with what
    # `review` could not even key, because those never become candidates and so no later stage is in a
    # position to report them. `drop` is the only way anything else joins them.
    account: list[Problem] = list(found.unreadable)
    # The tree's own layout, which every export reads and no export changes - so once, here, rather
    # than rebuilt for each of the hundreds of commits a search walks.
    checkouts = checkouts_by_repository(root)
    # Regeneration accumulates into an EMPTY record: what it derives is the answer, and reading the old
    # one to add to it would make the output depend on what was there.
    baselines = {} if regenerate else read_baselines(root)

    # Every contract's chain facts first, because they decide its candidate window and cost only RPC.
    LOGGER.info(f"reading the chain for {len(outstanding)} contract(s)")
    pending: dict[str, _Wanted] = {}
    for position, entry in enumerate(outstanding, start=1):
        chain_id, address = identity_of(entry)
        entry_key = key(chain_id, address)
        LOGGER.info(f"[{position:>3}/{len(outstanding)}] {entry.chain}/{entry.address}  {entry.name}")
        if not entry.name:
            LOGGER.info("  the manifest names no contract, so nothing can be located or built")
            drop(pending, account, entry_key, entry, "the manifest names no contract")
            continue
        if not entry.deployed_at:
            LOGGER.info("  no deployment time recorded, so the window cannot be placed")
            drop(pending, account, entry_key, entry, "no deployment time recorded")
            continue
        with _stage("chain: deployed code", f"chain: deployed code of {entry.address}"):
            onchain, refusal = _deployed_code(address, entry.chain)
        if onchain is None:
            # The chain's own words where the chain is what stopped it, so a broken endpoint does not
            # read as a finding about the contract.
            why = refusal or f"nothing is deployed at that address on {entry.chain}"
            LOGGER.info(f"  no deployed code to compare against: {why}")
            drop(pending, account, entry_key, entry, f"no deployed code to compare against: {why}")
            continue
        with _stage("chain: creation block", f"chain: creation block of {entry.address}"):
            deployment, refusal = _deployment(address, entry.chain, entry.deployed_at)
        if deployment is None:
            why = refusal or f"no block on {entry.chain} is where it was created"
            LOGGER.info(f"  could not place the deploy: {why}")
            drop(pending, account, entry_key, entry, f"could not place the deploy: {why}")
            continue
        block, deployed = deployment
        # The CHAIN's timestamp, not the manifest's: the manifest records the deploy script's clock,
        # which is written after the broadcast and so always sits late. It decides which commits count
        # as before the deploy and which as after, which is the whole two-pass split.
        LOGGER.log(log.INFO1, f"          created in block {block} at {deployed}, {len(onchain)} bytes on chain")
        with _stage("chain: creation payload", f"chain: creation payload of {entry.address}"):
            payload, why = _creation_payload(address, entry.chain, block)
        if payload is None:
            LOGGER.info(f"  not searched: {why}")
            drop(pending, account, entry_key, entry, f"not searched: {why}")
            continue
        pending[entry_key] = _Wanted(entry, onchain, block, deployed, payload)

    # THE DEPLOY BLOCK DECIDES WHICH COMMIT, not the order things happen to be tried in. Many commits
    # compile identically, so "the first that matches" is arbitrary; "the LATEST at or before the
    # moment the contract was created" is the tree that was actually checked out, and is unique.
    #
    # So: newest first, accepting only commits at or before each contract's deploy. Whatever is still
    # unmatched then had no committed source at deploy time - a dirty tree - and takes the EARLIEST
    # commit after it, which is where that source first landed.
    dated = all_commits(root)
    passes = search_passes(dated)
    LOGGER.info(f"trying every one of this repository's {len(dated)} commits for {len(pending)} contract(s)")
    recovered = 0
    built = 0
    opened = beat = time.monotonic()
    # Proved, but not recordable — or recordable here and not yet anywhere else. Each carries the
    # manifest that names the contract, because a fleet has many and "this address is broken" otherwise
    # sends the reader to grep for it.
    refused: list[tuple[str, Entry, str]] = []
    # Every commit each contract screened at without being proved. A screen masks the immutables, so
    # matching it is a candidacy and not an answer - which is why these do not end the search, and why
    # they are only an OUTCOME for a contract that was never proved anywhere.
    screened: dict[str, list[tuple[str, str]]] = {}
    # Which contracts each build (keyed by `build_id`) has already been TRIED for, and which commit
    # first carried that build - so a skip can say what it duplicates rather than leaving a gap in the
    # numbering that reads like a contract being dropped.
    tried: dict[str, set[str]] = {}
    claimed_by: dict[str, str] = {}
    # And which it was actually compared against, which is the smaller thing: a build is claimed above
    # before its sources are located, so a commit declaring the contract nowhere claims a build that
    # never ran. Counting the claims made every unrecovered contract read as having been compared
    # against every commit the run had reached.
    compared: dict[str, set[str]] = {}
    for label, order, admits in passes:
        if not pending:
            break
        LOGGER.log(log.INFO1, f"pass: commits {label} — {len(pending)} contract(s) still looking")
        for position, (commit, when) in enumerate(order, start=1):
            if not pending:
                break
            looking = {k: w for k, w in pending.items() if admits(when, w.deployed)}
            if not looking:
                continue
            place = f"[{position:>3}/{len(order)}] {commit[:10]} {when}"
            identity = build_id(root, commit)
            fresh = still_to_try(tried, identity, looking)
            if not fresh:
                LOGGER.log(
                    log.INFO1, f"{place}  same build inputs as {claimed_by[identity][:10]}, already tried — skipped"
                )
                continue
            claimed_by.setdefault(identity, commit)
            waiting = f"{len(fresh)} waiting"
            if len(fresh) != len(looking):
                waiting += f" ({len(looking) - len(fresh)} already tried against these inputs)"
            LOGGER.log(log.INFO1, f"{place}  {waiting}, building…")
            # No line of its own: the one below says it, with what matched, which is known only afterwards.
            with Timer(name="commit", logger=None) as this_commit:
                outcome, compared_here = _try_commit(root, commit, {k: looking[k] for k in fresh}, checkouts)
            compared.setdefault(identity, set()).update(compared_here)
            built += 1
            # While the per-commit INFO1 lines are hidden, a long stretch of builds that match nothing
            # would show nothing at all. A line every half minute keeps the run legible without becoming
            # the flood `-v` is for.
            if not LOGGER.isEnabledFor(log.INFO1) and time.monotonic() - beat > 30:
                beat = time.monotonic()
                elapsed = int(time.monotonic() - opened)
                LOGGER.info(
                    f"  … {built} builds, {recovered} recorded, {len(pending)} still looking,"
                    f" {elapsed // 60}m{elapsed % 60:02d}s elapsed",
                )
            LOGGER.log(log.INFO1, f"{' ' * len(place)}  {this_commit.last:.1f}s, {len(outcome)} matched")
            for entry_key, (built_at, source, declared, artefact, immutables) in outcome.items():
                # NOT popped here. What follows can still refuse this commit, and a contract taken out
                # of the search on a SCREEN is one no later commit is ever tried for.
                wants = pending[entry_key]
                entry = wants.entry
                chain_id, address = identity_of(entry)
                # a contract the manifest names no contract for leaves before the search
                assert entry.name, f"{entry_key}: a contract without a name reached the search"
                # A build that links a library cannot be CONSTRUCTED as it stands, so its addresses
                # are read from the deployed runtime code first. The HASH is taken from the unlinked
                # form, which is what the source, compiler and settings determine - the addresses are
                # recorded separately, as the deployment inputs they are, exactly as the creation
                # bytecode already excludes constructor arguments.
                linked, libraries = link_libraries(artefact, wants.onchain)
                creation = without_link_addresses(artefact["bytecode"])
                made = commit_timestamp(root, built_at)
                LOGGER.info(f"    MATCHES {entry.chain}/{entry.address}  {entry.name}")
                LOGGER.info(f"      built from {source} at {built_at[:10]}, committed {made}")
                if declared != entry.name:
                    # Said out loud because it changes what the baseline means: the manifest's name is
                    # today's, and this is what the contract was called when it was deployed.
                    LOGGER.log(log.INFO2, f"      NOTE: declared {declared} there — renamed to {entry.name} since")
                # The screen above ignored the immutables. Run the constructor and compare what it
                # actually produces, so they are IN the verdict rather than excluded from it.
                immutable_regions = artefact["deployedBytecode"].get("immutableReferences") or {}
                if linked is None:
                    LOGGER.info("      NOT PROVED HERE: it links a library that the deployed code never names,")
                    LOGGER.info("      so nothing here says what address it had — still looking at the other commits")
                    screened.setdefault(entry_key, []).append(
                        (built_at, "the constructor was never run: a library address is unknown")
                    )
                    continue
                # The deployed payload is the bytecode plus whatever the constructor was given, and
                # only the chain knows the second part. Without it a constructor taking arguments
                # runs against zeros and the contract it builds is not the one deployed.
                # A creation code's metadata sits INSIDE it, where the runtime it carries ends, so the
                # comparison below needs to be told where before it can judge anything.
                metadata, unplaceable = embedded_metadata(artefact)
                if metadata is None:
                    LOGGER.info(f"      NOT PROVED HERE: {unplaceable}")
                    LOGGER.info("      so the creation payload cannot be compared — still looking at the other commits")
                    screened.setdefault(entry_key, []).append((built_at, unplaceable))
                    continue
                arguments, refusal = _constructor_arguments(wants.payload, bytes.fromhex(linked[2:]), [metadata])
                if arguments is None:
                    LOGGER.info(f"      NOT PROVED HERE: {refusal}")
                    LOGGER.info("      so the constructor's arguments are unknown — still looking at the other commits")
                    screened.setdefault(entry_key, []).append((built_at, refusal))
                    continue
                with _stage("construct", f"construct {entry.address} at block {wants.block}"):
                    produced, refusal = _construct(linked + arguments, entry.chain, wants.block)
                if produced is None:
                    LOGGER.info(f"      NOT PROVED HERE: at block {wants.block}, {refusal}")
                    LOGGER.info("      so the immutables cannot be checked — still looking at the other commits")
                    screened.setdefault(entry_key, []).append((built_at, refusal))
                    continue
                explained, unexplained = differences(
                    strip_metadata(wants.onchain),
                    strip_metadata(produced),
                    [
                        own_address_immutable(immutable_regions, address),
                        library_own_address(artefact["deployedBytecode"], address),
                    ],
                )
                if unexplained:
                    LOGGER.info("      NOT PROVED HERE: the constructor does not reproduce what is deployed —")
                    for line in unexplained:
                        LOGGER.info(f"        {line}")
                    LOGGER.info("      the code outside the immutables matches — still looking at the other commits")
                    # The tree that differs only in a value that becomes an immutable screens exactly
                    # like the tree that was deployed, so the search has to go on. Both mainnet BTC
                    # aggregators screened at the commit before their deploy, where the staleness
                    # constant was an hour, against a chain holding a day - written by the commit two
                    # minutes AFTER they were created, which the second pass reaches.
                    screened.setdefault(entry_key, []).append(
                        (built_at, "the constructor ran but did not reproduce what is deployed")
                    )
                    continue
                # Proved. Nothing later can be a better answer, so the search for it ends here.
                del pending[entry_key]
                LOGGER.log(log.INFO2, f"      constructor reproduces the deployed code; {len(immutables)} immutables:")
                for value in immutables:
                    LOGGER.log(log.INFO2, f"        {value}")
                for line in explained:
                    LOGGER.log(log.INFO2, f"      {line} — differs by construction, as expected")
                if made and made > wants.deployed:
                    LOGGER.info(
                        f"      NOTE: committed AFTER the {wants.deployed} deploy — it ran from an uncommitted tree"
                    )
                # A baseline is only as good as the commit it names, and a commit no ref reaches will
                # never go anywhere - `git push` pushes refs. Refused here rather than left to the
                # check, because `git stash drop` can destroy it before any check runs.
                reach = commit_reach(root, built_at)
                if reach == "none":
                    LOGGER.info(f"      REFUSED: {built_at[:10]} is on no branch or tag, so nothing preserves it.")
                    refused.append((entry_key, entry, built_at))
                    continue
                # What the commit alone does not settle, taken from the build that just proved it.
                # solc writes its own metadata into the artefact, so the compiler and the settings are
                # the ones that produced this bytecode rather than a second reading of foundry.toml,
                # and `sources` there is the closure it actually read.
                metadata = artefact["metadata"]
                with _stage("record: submodules", f"record: submodules at {built_at[:10]}"):
                    placed = submodules_at(root, built_at, checkouts)
                # One walk, shared: naming the sources needs to know WHERE each submodule can be read, and
                # the record needs the commits it names - the same answer.
                with _stage("record: source blobs", f"record: source blobs of {entry.address}"):
                    blobs = source_blobs(root, built_at, metadata["sources"], placed)
                baselines = add(
                    baselines,
                    Baseline(
                        chainId=chain_id,
                        chain=entry.chain,
                        address=address,
                        contractType=entry.name,
                        source=source,
                        # Every state file that names it, in the order read: what `--write` keeps this list at.
                        stateFiles=list(found.naming[entry_key]),
                        commit=built_at,
                        commitTimestamp=made or "",
                        deployBlock=wants.block,
                        deployTimestamp=wants.deployed,
                        creationBytecodeKeccak256=_keccak256(creation),
                        compiler=metadata["compiler"]["version"],
                        # `compilationTarget` is `source` and `contractType` said again.
                        settings={
                            name: value for name, value in metadata["settings"].items() if name != "compilationTarget"
                        },
                        sources=blobs,
                        submodules={path: at for path, (at, _) in placed.items()},
                        libraries=libraries,
                        constructorArguments=arguments,
                    ),
                )
                recovered += 1
                # Saved as each is proved rather than at the end: these runs are long enough to be
                # interrupted, and each baseline is an independent fact with nothing spanning them. The
                # tags are made and pushed once, at the end, over the whole record: that needs origin, and
                # a run interrupted before then leaves them to the next `--write`.
                if write:
                    with _stage("record: write", f"record: write {entry.address}"):
                        write_baselines(root, baselines)

    # Read from what is STILL being looked for, not from every screen that happened: a contract proved
    # at a later commit passed through the screen that failed on its way there, and listing it as an
    # outcome would report a recovered contract as a failure.
    unproven = [
        (entry_key, wants.entry, screened[entry_key]) for entry_key, wants in pending.items() if entry_key in screened
    ]
    # Everything that was NOT recorded, gathered by the same call that takes it out of the run, so a
    # contract cannot leave without a row. The remedies are elsewhere - the immutable to look at above, the
    # commit to keep in the closing report - and this carries the completeness.
    for entry_key, entry, proved_at in refused:
        drop(pending, account, entry_key, entry, f"proved at {proved_at[:10]}, but that commit is on no branch")
    for entry_key, entry, commits in unproven:
        drop(
            pending,
            account,
            entry_key,
            entry,
            _screening(commits),
        )
    # Whatever is left was searched for and not found. "Nothing built it" would be untrue of a contract
    # something built everywhere except an immutable, and those have just been taken out above with the
    # commits that came close. Snapshotted because `drop` removes as it records.
    for entry_key, wants in list(pending.items()):
        drop(
            pending,
            account,
            entry_key,
            wants.entry,
            # Both numbers, because their GAP is the diagnosis: compared against all of them says the
            # source is not in this repository, and compared against few of them says most candidates
            # never produced a build to compare - a broken source, or a name declared nowhere there.
            f"no candidate built what is deployed (deployed {wants.deployed}, compared against "
            f"{sum(1 for seen in compared.values() if entry_key in seen)} of "
            f"{sum(1 for seen in tried.values() if entry_key in seen)} distinct build(s))",
        )
    return Recovery(
        baselines=baselines,
        account=account,
        refused=refused,
        unproven=unproven,
        recovered=recovered,
        built=built,
        dated=dated,
    )


@dataclass
class Regeneration:
    """How a freshly derived record differs from the one committed.

    `unreadable` is empty when the committed record parsed; when it is not there is nothing to compare
    against, so `changes` is empty. A record that cannot be read is the case regeneration exists to
    repair, which makes it an ANSWER here - it would be replaced entirely - rather than an exception
    every caller has to know to catch."""

    unreadable: str
    changes: list[tuple[str, Baseline | None, Baseline | None]]


def regeneration_changes(root: Path, baselines: dict[str, Baseline]) -> Regeneration:
    """Compare a derived record against the committed one, and return the differences as data.

    NOTHING CALLS THIS TODAY. It was written while two commands asked the question and worded the answer
    differently; the surface then collapsed to one command whose check is COVERAGE - does every deployed
    contract have a baseline - rather than a re-derive, and the caller went with it.

    Kept, with its tests, because it is the only thing that can answer "would deriving the record afresh
    produce the one that is committed". That is the strongest statement available about a record being
    correct rather than merely current, and a re-derive mode would need it again."""
    try:
        committed = read_baselines(root)
    except (KeyError, UnknownSchema, UnreadableRecord) as refused:
        return Regeneration(unreadable=str(refused), changes=[])
    return Regeneration(
        unreadable="",
        changes=[
            (entry_key, committed.get(entry_key), baselines.get(entry_key))
            for entry_key in sorted(set(committed) | set(baselines))
            if committed.get(entry_key) != baselines.get(entry_key)
        ],
    )


def _failing(left: list[str]) -> str:
    """The closing line of a run whose tag step leaves `left`, one fact per kind of thing left: empty when
    nothing is. Each fact is what the run found, so a run that made every tag never says it did not."""
    return f"{'; '.join(left)}, so this run fails" if left else ""


def _uncommitted(root: Path) -> list[str]:
    """The record and the labels file, each one that has changes not committed, an untracked file
    included: the tags are derived from both."""
    status = subprocess.run(
        ["git", "status", "--porcelain", "--", RECORD, LABELS], cwd=root, capture_output=True, text=True
    )
    return sorted({line[3:] for line in status.stdout.splitlines() if line.strip()})


def _say_old_names(found: list[OldName]) -> None:
    """Each tag under an old name: what is true of it, then the commands that delete it, in the order to type them."""
    for old in found:
        LOGGER.info(f"  {old.said[0]}")
        LOGGER.info(f"    {' '.join(old.said[1:])} To delete it:")
        for step in old.steps:
            LOGGER.info(f"      {step}")


def _tag_step(root: Path, baselines: Iterable[Baseline], earlier: dict[str, str]) -> str:
    """Write the labels the whole record needs, then make and correct the tags it derives, on this computer
    only, where they can be checked before anything is published, and say what was done.

    `--write` calls this from BOTH of its endings. A repository whose contracts are ALL recorded already has
    nothing to recover and every reason to need this - the check fails on a missing deployment tag, so a
    `--write` that returned before reaching here left standing the exact failure it had just been told to
    repair.

    The labels are the branch's, like the record, so they are written on every branch. A tag the record wants
    with no entry in the labels file gets one. The entry carries the words of the same deploy's entry under an
    earlier name, when there is one, and is empty otherwise; that earlier entry is then removed, whose words are
    now the new one's (`replaced_labels`). An earlier name is a tag held here, or a tag the record derived as
    this run found it: `earlier` gives each of those, to its commit. So a label follows its deploy where its tag
    was never made here. The label of a deploy this run dropped from the record is removed: `earlier` names
    its tag, and the record derives none in its place.

    The deployment tags are the default branch's (`off_default_branch`). In any other checkout none is made,
    corrected or deleted, and the run says why. Where origin cannot be asked, none is either, and the run fails.

    In such a checkout a deployed commit that no deployment tag of origin's is on gets a temporary tag, which
    keeps it until its deployment tag is made on the default branch. A temporary tag is deleted here once a
    deployment tag is on its commit (`write_pending_tags`). Origin is asked for its tags for that, and where it
    cannot be asked no temporary tag changes.

    It makes and deletes deployment tags from this clone alone: the record, the labels and the tags here. Taking
    origin's tags is `--pull`'s, and publishing these is `--push`'s. A tag whose label is in error is neither
    made nor corrected, since it would only be wrong.

    A deployment tag the record does not derive (`stale_tags`) is deleted here when the tool replaces this
    clone's copy (`delete_replaced_tags`); `--push` deletes it on origin. The tag of a renamed state file is
    one: the record derives its deploy's tag under the file's new name. Any other is judged by what origin
    holds, so origin is asked for its tags and branches (`old_names`). One of a deploy the record does not
    hold, which the tool deletes, is deleted here with its label, and `--push` deletes it on origin. The rest
    are reported and left, each with the commands that delete it. The run fails while one is held, and `--push`
    pushes nothing, so GitHub never holds a deploy under two names.

    Returns the closing line (`_failing`), empty when nothing is left, which the caller says last and
    turns into a failing exit status: a repair that half worked and said it was fine is worse than one
    that refused, because the next thing the user does is push a record whose commits nothing preserves."""
    recorded = list(baselines)
    held_stale = "deployment tag(s) the record no longer derives are held here"
    with _stage("tags", "make the tags"):
        derived = derived_tags(recorded)
        replaced = replaced_tags(root, recorded)
        stale = [tag for tag in stale_tags(root, recorded) if tag not in replaced]
        # Origin's answers come before any tag changes: whether the tags are this checkout's, then its tags. Where
        # they are this checkout's, those say what origin holds of each stale tag the tool does not replace. Where
        # they are not, those say which deployed commits a deployment tag keeps.
        waits = unanswered = ""
        found: list[OldName] = []
        there: dict[str, Tag] = {}
        try:
            waits = off_default_branch(root)
            if waits or stale:
                there = origin_tags(root)
            if stale and not waits:
                asked = old_names(root, recorded, there, origin_heads(root), Here(root, root))
                found = [old for old in asked if old.tag in stale]
        except OriginUnanswered as refusal:
            unanswered = str(refusal)
        ours = not waits and not unanswered
        # None of these is replaced here, so one the tool deletes is of a deploy the record does not hold.
        gone = {old.tag: old.said[0] for old in found if old.deletes}  # each tag deleted here, to what is true of it
        for tag in gone:
            run_git(root, "tag", "-d", tag)
        left_here = [old for old in found if not old.deletes]
        if left_here:
            LOGGER.info(f"{len(left_here)} deployment tag(s) held here that the record no longer derives or replaces:")
            _say_old_names(left_here)
            LOGGER.info("  Then run yarn verify-audit --write again")
        # Each name the record derived as this run found it and derives no more, as a tag on its commit, and those
        # of them the record derives a tag in place of. With the replaced tags held here, they are the earlier
        # names a label is carried from.
        was = {name: Tag(commit, commit) for name, commit in earlier.items() if name not in derived}
        renamed = {**replaced_tags(root, recorded, was), **replaced}
        labels = read_labels(root)
        dropped_names = [*gone, *(name for name in was if name not in renamed and name not in gone)]
        gone_labels = {tag: text for tag in dropped_names if isinstance(text := labels.get(tag), str)}
        unlabelled = remove_labels(root, gone_labels)
        labels = {entry: text for entry, text in labels.items() if entry not in unlabelled}
        missing = [tag for tag in derived if tag not in labels]
        carried: dict[str, str] = {}
        if missing:
            added = add_labels(root, missing, labels, derived, renamed)
            carried = {tag: text for tag, text in added.items() if text}
            labels = {**labels, **added}
        dropped = remove_labels(root, replaced_labels(root, labels, derived, renamed))
        labels = {entry: text for entry, text in labels.items() if entry not in dropped}
        errors = label_errors(labels, derived)
        in_error = {tag for tag, _ in errors}
        sound = {tag: str(labels[tag]) for tag in derived if tag not in in_error}
        made, deleted, pending = Made([], [], []), Deleted([], []), Pending([], [], [])
        if ours:
            made = make_tags(root, recorded, sound)
            unmade = {tag for tag, _ in made.unmade}
            deleted = delete_replaced_tags(root, recorded, {tag for tag in sound if tag not in unmade})
        # The deployment tags that say which commits are kept: this clone's where the tags are its own, as
        # `--push` makes them origin's, and origin's elsewhere.
        if not unanswered:
            pending = write_pending_tags(root, recorded, held_tags(root) if ours else there, making=not ours)

    if carried:
        LOGGER.info(f"{len(carried)} renamed tag(s) labelled with the words of their entry under an earlier name:")
        for tag, text in carried.items():
            # The title alone: it names the words, and a body would print unindented under the list.
            title = text.strip().split("\n")[0]
            LOGGER.info(f"  {tag}: {title}")
    if dropped:
        LOGGER.info(f"removed {len(dropped)} earlier entry(s) from {LABELS}, their words now under the new name:")
        for entry in dropped:
            LOGGER.info(f"  {entry}")
    if errors:
        LOGGER.info(f"{len(errors)} problem(s) with {LABELS}; a tag whose label is in error is not made:")
        for line in label_error_lines(root, errors, labels, derived):
            LOGGER.info(line)
        if any(tag not in carried for tag in missing):
            LOGGER.info("  This run added an empty entry for each tag that had none.")
            LOGGER.info("  Write each label there, then run yarn verify-audit --write again")
        else:
            LOGGER.info(f"  Correct them in {LABELS}, then run yarn verify-audit --write again")
    if made.created:
        LOGGER.info(f"created {len(made.created)} tag(s):")
        for tag in made.created:
            LOGGER.info(f"  {tag}")
    if made.corrected:
        LOGGER.info(f"corrected {len(made.corrected)} tag(s):")
        for tag, faults in made.corrected:
            LOGGER.info(f"  {tag}: {faults}")
    if made.unmade:
        LOGGER.info(f"{len(made.unmade)} tag(s) could not be made:")
        for tag, why in made.unmade:
            LOGGER.info(f"  {tag}: {why}")
    if deleted.deleted:
        LOGGER.info(f"deleted {len(deleted.deleted)} replaced tag(s):")
        for tag, replacement in deleted.deleted:
            LOGGER.info(f"  {tag}: replaced by {replacement}, deleted here")
        LOGGER.info("  yarn verify-audit --push deletes them on origin, where it holds them")
    if deleted.kept:
        LOGGER.info(f"{len(deleted.kept)} replaced tag(s) kept until the tag replacing each is in place:")
        for tag in deleted.kept:
            LOGGER.info(f"  {tag}")
    if gone:
        LOGGER.info(f"deleted {len(gone)} tag(s) here that the record no longer derives:")
        for said in gone.values():
            LOGGER.info(f"  {said}")
        LOGGER.info("  yarn verify-audit --push deletes them on origin, where it holds them")
    if unlabelled:
        LOGGER.info(f"removed {len(unlabelled)} label(s) from {LABELS}, each of a deploy the record holds no more:")
        for tag in unlabelled:
            # The title alone, as for a label carried to a new name.
            title = gone_labels[tag].strip().split("\n")[0]
            LOGGER.info(f"  {tag}: {title}")
    if unanswered:
        LOGGER.info("origin could not be asked, so no deployment tag was made or deleted here:")
        LOGGER.info(f"  {unanswered}")
    if waits:
        LOGGER.info(f"{waits}, so no deployment tag was made or deleted here")
    if pending.made:
        LOGGER.info(
            f"created {len(pending.made)} temporary tag(s), each keeping a deployed commit until its deployment tag"
            " is made:"
        )
        for tag, standing_for in pending.made:
            LOGGER.info(f"  {tag}: the commit of {', '.join(standing_for)}")
    if pending.unmade:
        LOGGER.info(f"{len(pending.unmade)} temporary tag(s) could not be made:")
        for tag, why in pending.unmade:
            LOGGER.info(f"  {tag}: {why}")
    if pending.deleted:
        LOGGER.info(f"deleted {len(pending.deleted)} temporary tag(s) here, each on a commit a deployment tag keeps:")
        for tag in pending.deleted:
            LOGGER.info(f"  {tag}")
    still_held = [old.tag for old in left_here] + deleted.kept
    # What is left is the developer's: check, commit, publish. `--write` cannot know what origin holds, so
    # it names `--push` whenever it changed a file or a tag, and leaves the branch to it: `--push` sends the
    # branch with its tags, in one push.
    changed = [] if errors or still_held or unanswered else _uncommitted(root)
    if changed:
        files = " and ".join(changed)
        checking = f"the tags and {files}" if ours else files
        LOGGER.info(f"next: check {checking}, commit {files}, then run yarn verify-audit --push")
    elif (
        not errors
        and not still_held
        and (made.created or made.corrected or deleted.deleted or gone or pending.made or pending.deleted)
    ):
        LOGGER.info("next: check the tags, then run yarn verify-audit --push")
    left = [f"{len(still_held)} {held_stale}"] if still_held else []
    left += ["origin could not be asked"] if unanswered else []
    # A label error names either a tag the record derives, which is then not made, or an entry naming no tag.
    left += [
        f"{count} {what}"
        for count, what in (
            (sum(tag in derived for tag, _ in errors), "tag(s) the record derives have no usable label"),
            (sum(tag not in derived for tag, _ in errors), f"label(s) in {LABELS} name no tag the record derives"),
            (len(made.unmade), "tag(s) the record derives could not be made"),
            (len(pending.unmade), "temporary tag(s) could not be made"),
        )
        if count
    ]
    return _failing(left)


def publish(root: Path) -> int:
    """`--push`: this clone's current branch and its deployment tags to origin, in one atomic push, or
    nothing. It fetches nothing, and makes, corrects and deletes no tag here - `--pull` and `--write` do
    those. It changes here what `git push -u` changes: `origin/<branch>`, which moves to where origin's branch
    now is, and the upstream of a branch that tracks nothing. The record is read as it stands, and no contract
    is searched for.

    The deployment tags are the default branch's (`off_default_branch`). From any other checkout none is judged,
    sent or deleted, and the run says why. The branch goes with the temporary tag of each deployed commit that
    no deployment tag of origin's is on, which keeps the commit on origin. A temporary tag made by `--write` is
    sent; one that is not here stops the push. From every checkout, a temporary tag on origin is deleted there
    once a deployment tag is on its commit.

    Only from a clean checkout: `git status` lists nothing. The push sends commits, so a change no commit
    holds - staged, not staged, a new file, a submodule moved or changed inside - would be left behind
    without a word. The record and the labels are two such files: the tags derive from both, so publishing
    them from changes nobody has committed would publish what nobody has checked. And only once every
    deployed contract has a baseline: a tag is named by its deploy's first block, so recording a contract
    can move the name of a tag already published.

    Origin is asked for its tags and branches. Nothing is pushed while origin holds a deployment tag as an
    object this clone has never held, a stale tag the tool does not delete is held here or there, or a
    label is in error. Then the branch, each tag the record derives and each stale tag the tool deletes are
    judged (`push_to_origin`). One push sends the branch, every tag origin lacks or holds wrong, and the
    deletion of every replaced tag and of every tag of a deploy the record does not hold, so CI never checks out
    the branch without its tags. Anything that stops one of them stops all of them, and is named.

    git stops the push when a commit in it points a submodule at a commit no remote of the submodule
    holds (`_leased_push`), and the run gives git's words.

    The exit status is the answer: 1 when nothing could be pushed, or origin or git refused the push. A run
    that finds origin holding all of it says so, and passes."""
    # The timers are kept per process, so a run before this one must not report its stages here.
    Timer.timers.clear()
    # Ignored files are not listed, and a submodule's `ignore` setting in `.gitmodules` is git's to apply.
    if changed := run_git(root, "status", "--porcelain").splitlines():
        LOGGER.info(f"{len(changed)} path(s) have changes not committed, so nothing was pushed:")
        for line in changed:
            LOGGER.info(f"  {line[3:]}")
        LOGGER.info("`git status` shows each change. Commit or stash them, then run yarn verify-audit --push again.")
        return 1
    found = review(root)
    if found.unrecovered:
        LOGGER.info(f"{len(found.unrecovered)} deployed contract(s) have no baseline, so no tag was pushed:")
        for entry in found.unrecovered:
            LOGGER.info(f"  {key(*identity_of(entry))}  {entry.name}")
        LOGGER.info("Run yarn verify-audit --write to record them, commit, then run yarn verify-audit --push again.")
        return 1
    # The tags are derived from the record, so one that is not what the state files say derives the tags of a
    # deployment that is gone, or of a state file under its earlier name.
    if found.unnamed:
        LOGGER.info(
            f"{len(found.unnamed)} recorded contract(s) are named by no state file in deployments/, so no tag was pushed:"
        )
        for baseline in found.unnamed:
            LOGGER.info(f"  {key(baseline.chainId, baseline.address)}  {baseline.contractType}")
    if found.moved:
        LOGGER.info(
            f"{len(found.moved)} recorded contract(s) are named by other state files than the record lists, so no tag"
            " was pushed:"
        )
        for baseline, _ in found.moved:
            LOGGER.info(f"  {key(baseline.chainId, baseline.address)}  {baseline.contractType}")
    if found.unnamed or found.moved:
        LOGGER.info(
            "Run yarn verify-audit --write, which brings the record into step with the state files, commit, then"
            " run yarn verify-audit --push again."
        )
        return 1
    recorded = [*found.recorded, *found.orphaned]
    with _stage("tags", "push the tags"):
        try:
            origin = origin_tags(root)
            heads = origin_heads(root)
            # Why the tags are not this checkout's, where they are not: then the branch alone is pushed.
            waits = off_default_branch(root)
        except OriginUnanswered as unanswered:
            LOGGER.info("could not ask origin for its tags and branches, so nothing was pushed:")
            LOGGER.info(f"  {unanswered}")
            LOGGER.info(_failing(["origin could not be asked"]))
            return 1
        # A deployment tag origin holds as an object never fetched here cannot be read, so whether it is the
        # tool's own, or what the record derives, cannot be said: `--pull` first, as git's push refuses when
        # origin holds commits this clone lacks.
        held = held_objects(root, [tag.object for tag in origin.values()])
        unheld = (
            []
            if waits
            else sorted(name for name, tag in origin.items() if name.startswith(DEPLOY_TAGS) and tag.object not in held)
        )
        if unheld:
            LOGGER.info(f"origin holds {len(unheld)} deployment tag(s) this clone cannot read, so no tag was pushed:")
            for tag in unheld:
                LOGGER.info(f"  {tag}: origin's copy is an object this clone has never held")
            LOGGER.info("  Run yarn verify-audit --pull, then yarn verify-audit --push again")
            LOGGER.info(_failing([f"{len(unheld)} deployment tag(s) on origin are objects this clone has never held"]))
            return 1
        # A tag the record does not derive that the tool does not delete as things stand, here or on origin:
        # the person's, or one the tool cannot judge yet. Publishing beside it would leave GitHub, or the next
        # fetch, with a deploy under two names, or with the tag of a deployment that is gone.
        held_here = held_tags(root)
        named = [] if waits else old_names(root, recorded, origin, heads, Here(root, root))
        theirs = [old for old in named if not old.deletes]
        if theirs:
            LOGGER.info(
                f"{len(theirs)} deployment tag(s) the record no longer derives or replaces, so no tag was pushed:"
            )
            _say_old_names(theirs)
            LOGGER.info("  Then run yarn verify-audit --push again")
            here = sum(old.tag in held_here for old in theirs)
            left = [f"{here} deployment tag(s) the record no longer derives are held here"] if here else []
            if there := len(theirs) - here:
                left.append(f"{there} deployment tag(s) the record no longer derives are held on origin")
            LOGGER.info(_failing(left))
            return 1
        labels = read_labels(root)
        derived = derived_tags(recorded)
        if errors := label_errors(labels, derived):
            LOGGER.info(f"{len(errors)} problem(s) with {LABELS}, so nothing was pushed:")
            for line in label_error_lines(root, errors, labels, derived):
                LOGGER.info(line)
            LOGGER.info(
                f"  Correct them in {LABELS}, run yarn verify-audit --write, commit,"
                " then yarn verify-audit --push again"
            )
            left = [
                f"{count} {what}"
                for count, what in (
                    (sum(tag in derived for tag, _ in errors), "tag(s) the record derives have no usable label"),
                    (
                        sum(tag not in derived for tag, _ in errors),
                        f"label(s) in {LABELS} name no tag the record derives",
                    ),
                )
                if count
            ]
            LOGGER.info(_failing(left))
            return 1
        # `verify-audit` refuses a detached HEAD before it gets here, so git names a branch.
        branch = run_git(root, "symbolic-ref", "--short", "HEAD").strip()
        try:
            sent = push_to_origin(
                root, recorded, origin, heads, {tag: str(labels[tag]) for tag in derived}, branch, with_tags=not waits
            )
        except PushStopped as stopped:
            LOGGER.info("git stopped the push before it reached origin, so nothing changed there:")
            for line in str(stopped).splitlines():
                # git's blank lines stay blank, rather than carrying the indent alone.
                LOGGER.info(f"  {line}".rstrip())
            LOGGER.info(_failing(["git stopped the push"]))
            return 1

    if sent.to_pull:
        LOGGER.info(
            f"origin holds what this clone has not taken, for {len(sent.to_pull)} tag(s), so nothing was pushed:"
        )
        for tag, why in sent.to_pull:
            LOGGER.info(f"  {tag}: {why}")
        LOGGER.info("  Run yarn verify-audit --pull, then yarn verify-audit --push again")
    if sent.to_write:
        LOGGER.info(f"{len(sent.to_write)} tag(s) here are not what the record derives, so nothing was pushed:")
        for tag, faults in sent.to_write:
            LOGGER.info(f"  {tag}: {faults}")
        LOGGER.info("  Run yarn verify-audit --write, then yarn verify-audit --push again")
    if sent.waiting:
        LOGGER.info(
            f"{len(sent.waiting)} tag(s) name a commit neither origin nor {branch} holds, so nothing was pushed:"
        )
        for tag, commit, branches in sent.waiting:
            where = f"on {', '.join(branches)}" if branches else "on no branch"
            LOGGER.info(f"  {tag}: {commit[:10]} is {where}. Push it, then run yarn verify-audit --push again")
    if sent.behind:
        LOGGER.info(f"origin's {branch} is at {sent.behind[:10]}, which this clone's {branch} does not contain,")
        LOGGER.info("so nothing was pushed. Run git pull, then yarn verify-audit --push again")
    if sent.refused:
        LOGGER.info("origin refused the push, so nothing changed there:")
        for name, why in sent.refused:
            LOGGER.info(f"  {name}: {why}")
    # A branch that is behind has said so above, and nothing was pushed.
    if waits and not sent.behind:
        LOGGER.info(f"{waits}, so no deployment tag was pushed or deleted on origin")
    if sent.branch_moved:
        LOGGER.info(f"pushed {branch} to origin")
    if sent.upstream_set:
        LOGGER.info(f"{branch} now tracks origin/{branch}")
    if sent.pushed:
        LOGGER.info(f"pushed {len(sent.pushed)} tag(s) to origin:")
        for tag in sent.pushed:
            LOGGER.info(f"  {tag}")
    if sent.replaced:
        LOGGER.info(f"replaced {len(sent.replaced)} tag(s) on origin, each not what the record derives:")
        for tag, faults in sent.replaced:
            LOGGER.info(f"  {tag}: {faults}")
    if sent.deleted:
        LOGGER.info(f"deleted {len(sent.deleted)} replaced tag(s) on origin:")
        for tag, replacement in sent.deleted:
            LOGGER.info(f"  {tag}: replaced by {replacement}, deleted on origin")
    if sent.gone:
        LOGGER.info(f"deleted {len(sent.gone)} tag(s) on origin that the record no longer derives:")
        for tag, why in sent.gone:
            LOGGER.info(f"  {tag}: {why}.")
    if sent.pending_pushed:
        LOGGER.info(
            f"pushed {len(sent.pending_pushed)} temporary tag(s) to origin, each keeping a deployed commit until its"
            " deployment tag is made:"
        )
        for tag in sent.pending_pushed:
            LOGGER.info(f"  {tag}")
    if sent.pending_deleted:
        LOGGER.info(
            f"deleted {len(sent.pending_deleted)} temporary tag(s) on origin, each on a commit a deployment tag keeps:"
        )
        for tag in sent.pending_deleted:
            LOGGER.info(f"  {tag}")
    left = ["origin holds what this clone has not taken"] if sent.to_pull else []
    left += [
        f"{count} {what}"
        for count, what in (
            (len(sent.to_write), "tag(s) here are not what the record derives"),
            (len(sent.waiting), f"tag(s) name a commit neither origin nor {branch} holds"),
        )
        if count
    ]
    left += [f"this clone's {branch} does not contain origin's"] if sent.behind else []
    left += ["origin refused the push"] if sent.refused else []
    if left:
        LOGGER.info(_failing(left))
        return 1
    if not (
        sent.branch_moved
        or sent.upstream_set
        or sent.pushed
        or sent.replaced
        or sent.deleted
        or sent.gone
        or sent.pending_pushed
        or sent.pending_deleted
    ):
        there = branch if waits else f"{branch} and every tag the record derives,"
        LOGGER.info(f"nothing to push: origin holds {there} as this clone does")
    return 0


def pull(root: Path) -> int:
    """`--pull`: origin to this clone - origin's branches, and its copy of every deployment tag it holds,
    which replaces this clone's (`FETCH_TAGS`). The first of the three, as git's fetch is: `--pull` takes,
    `--write` makes and corrects here, and `--push` publishes.

    It does not judge a tag against the record: `--write` does, and corrects what this brought that the
    record does not derive. A tag only this clone holds is kept. Any other tag that clashes with origin's is
    refused, in git's words, and the run fails."""
    before = held_tags(root)
    for fetching in (FETCH_BRANCHES, FETCH_TAGS):
        fetched = subprocess.run(["git", *fetching], cwd=root, capture_output=True, text=True)
        if fetched.returncode != 0:
            LOGGER.info("could not fetch from origin:")
            for line in (fetched.stderr or fetched.stdout).strip().splitlines():
                LOGGER.info(f"  {line}")
            LOGGER.info(_failing(["origin could not be fetched"]))
            return 1
    after = held_tags(root)
    if taken := [tag for tag in after if before.get(tag) != after[tag]]:
        LOGGER.info(f"took origin's copy of {len(taken)} deployment tag(s):")
        for tag in taken:
            LOGGER.info(f"  {tag}: " + ("new here" if tag not in before else "it replaced this clone's"))
    return 0


def run(
    root: Path,
    *,
    only: str = "",
    write: bool = False,
    regenerate: bool = False,
    reprove: bool = False,
) -> int:
    """Everything the command does apart from parsing its arguments. The exit status is the answer.

    Values, not an argument list: a second caller reaches this by saying what it wants, and never by
    assembling flags for somebody else's parser and reading a transcript back.

    EVERY ending closes the same way: at verbosity 2 the run's timings, stage by stage, and then - when it
    failed, at every verbosity - the verdict. The table says where the time went; the verdict is what a
    reader looks for last, so it goes under the table rather than above it."""
    # The timers are kept per process, so a second run in one process must not report the first's stages.
    Timer.timers.clear()
    opened = time.monotonic()
    # The failing endings' closing line, said after the timings.
    verdict = ""
    try:
        state_problems: list[str] = []
        # Each tag the record derives as this run finds it, to its commit: what the tag step reads a label's
        # earlier name from. A regeneration never reads the existing record, so it has none.
        earlier: dict[str, str] = {}
        if write and not regenerate:
            # An older state file, a deploy's `state.json` with no salt prefix, is taken into the state file beside it,
            # which then names its contracts.
            with _stage("older state files", "take each older state file into the state file beside it"):
                _, state_problems = take_older_state_files(root)
            for problem in state_problems:
                LOGGER.info(f"  {problem}")
            # Before the review, so a library a state file now records is one the recovery proves; and again after
            # it, for the links of each library it proved. Not before a regeneration, which never reads the existing
            # record.
            state_problems += _complete_state_files(root)
            # The record follows the state files in deployments/ (`out_of_step`). Once they are complete, so an
            # implementation a proxy runs has its entry, and its baseline stays. Before the review, so everything
            # after reads the record as written. Each baseline keeps the commit that built it.
            recorded_now = read_baselines(root)
            earlier = {tag: built[0].commit for tag, built in derived_tags(recorded_now.values()).items()}
            unnamed, moved = out_of_step(recorded_now, read_records(root))
            if unnamed or moved:
                gone = {key(baseline.chainId, baseline.address) for baseline in unnamed}
                listing = {
                    key(baseline.chainId, baseline.address): replace(baseline, stateFiles=files)
                    for baseline, files in moved
                }
                write_baselines(
                    root, {k: listing.get(k, baseline) for k, baseline in recorded_now.items() if k not in gone}
                )
            if moved:
                LOGGER.info(f"{len(moved)} recorded contract(s) now list the state files that name them:")
                for baseline, files in moved:
                    LOGGER.info(
                        f"  {baseline.chain} {baseline.address} {baseline.contractType}:"
                        f" {', '.join(baseline.stateFiles)} -> {', '.join(files)}"
                    )
            if unnamed:
                LOGGER.info(f"dropped {len(unnamed)} recorded contract(s) that no state file in deployments/ names:")
                for baseline in unnamed:
                    LOGGER.info(
                        f"  {baseline.chain} {baseline.address} {baseline.contractType}: recorded for"
                        f" {', '.join(baseline.stateFiles)}, built from {baseline.commit[:10]}"
                    )
                LOGGER.info(
                    f"  To bring one back, restore its entry in its state file and in {RECORD} from git, then run"
                    " yarn verify-audit --write again"
                )
        with _stage("review", "review the manifests and the record"):
            found = review(root, ignoring_the_record=regenerate)
        # A deployed contract is a chain AND an address: `0xA8643E35…` is `Aggregator_stETH_AAPL_arbitrum`
        # on 42161 and `Aggregator_hsfxUSD_ETH_USD_mainnet` on 1, and an address alone selected both. The
        # id is the identity, and the name is accepted too because it is what the progress lines print and
        # a person copies what they see.
        wanted = only.lower()
        outstanding = [entry for entry in found.unrecovered if _selected(wanted, entry.chain, *identity_of(entry))]

        # Named once because both the head-line below and the closing reconciliation read them.
        already, searching = len(found.recorded), len(found.unrecovered)
        described = already + searching + len(found.unreadable)

        # Said out loud because this run is long, occasional, and otherwise silent for minutes at a time -
        # and because every number here is one a reader would otherwise have to infer from what is missing.
        LOGGER.info(f"{root}")
        LOGGER.info(
            f"  manifests describe {described} deployed contracts: "
            f"{already} already recorded, {len(found.unrecovered)} without a baseline"
            # INSIDE the total rather than beside it. An entry that cannot be keyed used to sit outside the
            # arithmetic entirely, so five of the aggregators' eighty-eight could not be reconciled against
            # anything, and stayed invisible for it.
            + (f", {len(found.unreadable)} that cannot be identified" if found.unreadable else ""),
        )
        if reprove:
            # Over the RECORD, not the backlog: `--only` filters what has no baseline yet, so it can never
            # name a contract that has one - which is exactly what needs re-proving.
            recorded = {
                entry_key: baseline
                for entry_key, baseline in read_baselines(root).items()
                if _selected(wanted, baseline.chain, baseline.chainId, baseline.address)
            }
            if not recorded:
                # The message names the set it looked in. "No contract without a baseline" would be true of
                # every recorded contract, which is exactly the set this mode is about.
                if only:
                    LOGGER.info(f"no recorded baseline is {only!r}; the form is 42161/0x… or arbitrum/0x…")
                    return 1
                LOGGER.info("nothing recorded to re-prove")
                return 0
            LOGGER.info(f"rebuilding {len(recorded)} recorded baseline(s) from what each one records")
            failed = _reprove(root, recorded)
            _listing("not reproduced by a rebuild", failed)
            if failed:
                LOGGER.info("  The inputs still resolve, and what they build is not what was deployed.")
                return 1
            LOGGER.info(f"{len(recorded)} rebuilt and matched the creation bytecode each one records")
            return 0

        if only:
            LOGGER.info(f"  --only {only}: {len(outstanding)} of them")
        if not outstanding:
            if only:
                # Distinguished from "nothing to recover", because a selector that names nothing is a
                # mistyped argument and reads exactly like a finished job otherwise.
                LOGGER.info(f"no contract without a baseline is {only!r}; the form is 42161/0x… or arbitrum/0x…")
                # Said even here. A selector narrows what is SEARCHED for, never what is reported: the
                # head-line counts the entries that cannot be identified either way, and returning before
                # this made a focused run say less about the repository than a plain one.
                _listings(list(found.unreadable), found)
                return 1
            LOGGER.info("nothing to recover")
            # Nothing to RECORD is not nothing to do: the tags are the other half of the repair, and this
            # is the ending a converted repository reaches every time. Over the whole record, a baseline
            # whose manifest entry cannot be identified included: its state file still names its contract.
            tags_left = _tag_step(root, [*found.recorded, *found.orphaned], earlier) if write else ""
            _listings(list(found.unreadable), found)
            if found.unreadable:
                verdict = f"{len(found.unreadable)} deployed contract(s) have no baseline, so this run fails"
            elif tags_left:
                verdict = tags_left
            elif state_problems:
                verdict = f"{len(state_problems)} state file entr(ies) could not be completed, so this run fails"
            return 1 if found.unreadable or tags_left or state_problems else 0

        done = recover(root, found, outstanding, regenerate=regenerate, write=write)
        if write:
            state_problems += _complete_state_files(root)
        # Named locally because everything below is the report ON this one result, and `done.` in the middle
        # of a dozen f-strings buys no clarity where nothing else is in scope.
        account, refused, unproven = done.account, done.refused, done.unproven
        baselines, recovered, built, dated = done.baselines, done.recovered, done.built, done.dated

        if refused:
            LOGGER.info(
                f"{len(refused)} proved but NOT recorded — the commit is on no branch, so no remote can have it:"
            )
            for entry_key, entry, proved_at in refused:
                LOGGER.info(f"  {entry_key}  {entry.name}  at {proved_at[:10]}")
            # Once per commit: it is the commit that needs keeping, and contracts share commits and names.
            LOGGER.info("  Put each commit on a branch and push it, then run again:")
            for commit in dict.fromkeys(proved_at for _, _, proved_at in refused):
                LOGGER.info(f"    git branch deployed/{commit[:10]} {commit}")
                LOGGER.info(f"    git push origin deployed/{commit[:10]}")
            LOGGER.info("  Until then nothing preserves these commits: `git stash drop` destroys a stash entry,")
            LOGGER.info("  and `git gc` can remove a dangling commit.")

        if unproven:
            LOGGER.info(f"{len(unproven)} screened but NOT recorded:")
            for entry_key, entry, commits in unproven:
                LOGGER.info(f"  {entry_key}  {entry.name}  {_screening(commits)}")
            LOGGER.info("  A screen says the source is close: the code matches outside what the source does not")
            LOGGER.info("  decide. What stopped each of them is on its own row — they do not share a remedy.")

        # What was searched, said once rather than per row: `all_commits` is `git log --all`, so an unmerged
        # branch and a stash are both in it, and "nothing built it" means nothing in ANY of them did - which
        # is a different statement from "nothing on this branch did".
        _listings(account, found, f"searched {len(dated)} commit(s) from every ref, {dated[-1][1]} to {dated[0][1]}")

        LOGGER.info(
            f"{recovered} of {len(outstanding)} recovered, from {built} build(s) over {len(dated)} candidate commits"
        )
        # described = already recorded + recovered here + accounted for + never selected, and nothing is
        # still being looked for by now. Said as arithmetic so a removal that skipped the account can only
        # show up as a mismatch, instead of as a contract nobody mentions - which is how a screen took two
        # of them out silently.
        settled = already + recovered + len(account) + (searching - len(outstanding))
        if settled != described:
            LOGGER.info(f"  ACCOUNTING ERROR: {described} described but {settled} accounted for;")
            LOGGER.info(f"  {abs(described - settled)} contract(s) left this run without a row above.")
        if regenerate and not write:
            # The check half: what regeneration produces, against what is committed, writing nothing. It
            # proves CORRECTNESS where the currency checks prove freshness - a hand-edited record that is
            # internally consistent passes everything else in the system, and this is what catches it.
            difference = regeneration_changes(root, baselines)
            if difference.unreadable:
                # Not a crash: an unreadable record is the case regeneration exists to repair, and saying so
                # is the answer to "would regeneration change this" - it would replace it entirely.
                LOGGER.info(
                    f"the committed record cannot be read ({difference.unreadable}), so regeneration would replace it"
                )
                return 1
            changes = difference.changes
            if changes:
                LOGGER.info(f"{len(changes)} baseline(s) regeneration would change:")
                # a change has a baseline on one side at least: a key of neither record is no change
                for entry_key, was, now in changes:
                    if was is not None and now is not None:
                        LOGGER.info(
                            f"  {entry_key}  {now.contractType}  recorded at {was.commit[:10]},"
                            f" regenerates at {now.commit[:10]}"
                        )
                    elif now is not None:
                        LOGGER.info(f"  {entry_key}  {now.contractType}  would be ADDED, at {now.commit[:10]}")
                    elif was is not None:
                        # The hazard E16 measured: a from-scratch run took a record from 85 to 80, and six
                        # of those were contracts it could no longer recover rather than entries it fixed.
                        LOGGER.info(
                            f"  {entry_key}  {was.contractType}  would be REMOVED, recorded at {was.commit[:10]}"
                        )
                return 1
            LOGGER.info(f"the record is exactly what regeneration produces: {len(baselines)} baseline(s)")
            return 0

        # Over the WHOLE record, not just what this run proved: a repository converting to the record
        # arrives with every one of its commits untagged, and none of those is something this run recovered.
        tags_left = _tag_step(root, baselines.values(), earlier) if write else ""

        if recovered and write:
            LOGGER.info(f"deployed.json holds {len(baselines)} baseline(s)")
        elif recovered:
            LOGGER.info("not written; pass --write to record them")
        # Every contract under "not recorded" is one the record still does not cover, and the check fails on
        # each of them - so the status says so, however much else was recorded, and the verdict closes the
        # run, because the listing that explains it sits under a long transcript. A reconciliation that does
        # not add up is a contract that left without a row at all, and fails the run the same way.
        if account:
            verdict = f"{len(account)} deployed contract(s) have no baseline, so this run fails"
        elif tags_left:
            verdict = tags_left
        elif state_problems:
            verdict = f"{len(state_problems)} state file entr(ies) could not be completed, so this run fails"
        return 1 if account or settled != described or tags_left or state_problems else 0
    finally:
        # Read from the timers, never from the transcript. The chain calls are a group of their own because
        # each is inside a chain stage above them - adding the groups together would count that time twice -
        # and `commit` is the whole of one commit's work, so the stages timed inside it are inside it the
        # same way. Said even when the run raised, since where the time went is part of explaining that.
        wall = time.monotonic() - opened
        LOGGER.log(log.INFO2, f"timings, {wall:.1f}s in all:")
        for group, names in (
            ("stage", [name for name in Timer.timers.data if not name.startswith("cast ")]),
            ("chain call", [name for name in Timer.timers.data if name.startswith("cast ")]),
        ):
            if not names:
                continue
            rows = sorted(
                (
                    (
                        name,
                        int(Timer.timers.count(name)),
                        Timer.timers.total(name),
                        Timer.timers.mean(name),
                        Timer.timers.max(name),
                        100 * Timer.timers.total(name) / wall if wall else 0.0,
                    )
                    for name in names
                ),
                key=lambda row: -row[2],
            )
            table = tabulate(
                rows,
                headers=[group, "count", "total s", "mean s", "max s", "% of run"],
                floatfmt=("", "", ".1f", ".3f", ".3f", ".0f"),
            )
            for line in table.splitlines():
                LOGGER.log(log.INFO2, f"  {line}")
        if verdict:
            LOGGER.error(verdict)
