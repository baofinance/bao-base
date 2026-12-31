"""Recovering baselines for many contracts in one run.

The recovery places one worktree per commit and builds each contract waiting there on its own.
Grouping them into a single `forge build` was cheaper and changed answers: forge writes no artefact for
any source in a build that fails, so one file that did not compile discarded every contract at that
commit. A contract's baseline has to be the same whether it is recovered alone or beside contracts
whose source does not compile at the same commit.

These tests drive the real recovery loop against a small repository with real builds. Only the chain is
replaced, because it is the one input a test cannot reach: the code at each address, the block each
contract was created in, and what running a constructor returns.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import subprocess
import tomllib
from collections.abc import Sequence
from pathlib import Path

import eth_abi.abi
import pytest
from codetiming import Timer
from Crypto.Hash import keccak

from bao_base import log
from bao_base import recover_baselines as recover
from bao_base.deployment_baselines import key, read_baselines
from bao_base.deployment_records import Entry
from bao_base.deployment_recovery import (
    Explanation,
    artefact_for,
    embedded_metadata,
    strip_metadata,
)

ADDRESS_A = "0x" + "aa" * 20
ADDRESS_B = "0x" + "bb" * 20
ADDRESS_C = "0x" + "cc" * 20
DEPLOYED = "2026-01-03T00:00:00Z"


@pytest.fixture(autouse=True)
def _default_verbosity(caplog):
    """A run's messages, as a run at the default verbosity shows them: each at INFO and above. A test that reads a
    higher verbosity's sets it."""
    caplog.set_level(logging.INFO)


class _Logged(Sequence[str]):
    """The messages logged in the test since it started or last cleared them, a message an item, read afresh at
    each use: pytest's caplog gives each phase of a test a handler of its own."""

    def __init__(self, caplog: pytest.LogCaptureFixture) -> None:
        self._caplog = caplog

    def __getitem__(self, index):
        return self._caplog.messages[index]

    def __len__(self) -> int:
        return len(self._caplog.messages)

    def __repr__(self) -> str:
        return repr(self._caplog.messages)

    def clear(self) -> None:
        """Forget the messages logged so far, so what follows is the next call's alone."""
        self._caplog.clear()


@pytest.fixture
def printed(caplog) -> _Logged:
    """What the test's run says, a message an item. A test that sets up through the tool clears it before the call
    whose words it reads."""
    return _Logged(caplog)


def contract_source(name: str, value: int) -> str:
    return (
        "pragma solidity 0.8.30;\n"
        f"contract {name} {{\n"
        f"    function value() external pure returns (uint256) {{\n"
        f"        return {value};\n"
        "    }\n"
        "}\n"
    )


def commit(repo: Path, when: str, message: str) -> str:
    dated = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    for arguments in (["add", "-A"], ["commit", "-qm", message]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True, env=dated)
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()


def with_origin(repo: Path) -> Path:
    """`repo` given a bare `origin` beside it, holding `main`, its default branch: `--write` makes the tags
    where that branch is checked out, and `--push` pushes a tag only when origin already holds the commit it
    names."""
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    for arguments in (["remote", "add", "origin", str(origin)], ["push", "-q", "-u", "origin", "main"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    return origin


def clone_of(origin: Path, into: Path) -> Path:
    """A second clone of `origin`, as another developer's computer holds it."""
    subprocess.run(["git", "clone", "-q", str(origin), str(into)], check=True, capture_output=True)
    for setting, value in (("user.email", "other@t"), ("user.name", "other")):
        subprocess.run(["git", "config", setting, value], cwd=into, check=True, capture_output=True)
    return into


def labelled(repo: Path, text: str = "the fixture's deploy", when: str = DEPLOYED) -> None:
    """`repo` given a `deployed-labels.toml` labelling the tag the fixtures' one state file derives for a
    deploy beginning at `when`. Nearly every test here is about something other than labels, and a tag
    without one is never made. Not committed, like the record beside it, so a clone writes its own."""
    (repo / "deployed-labels.toml").write_text(f'"{deployment_tag(when)}" = "{text}"\n')


def git_out(where: Path, *arguments: str) -> str:
    return subprocess.run(["git", *arguments], cwd=where, capture_output=True, text=True).stdout.strip()


def tags_in(where: Path) -> dict[str, tuple[str, str]]:
    """Each tag `where` holds, name to (the object it names, that object's kind). A bare origin is read
    the same way as a clone, so what was pushed is compared object for object."""
    listed = git_out(where, "for-each-ref", "--format=%(refname:strip=2) %(objectname) %(objecttype)", "refs/tags")
    return {name: (obj, kind) for name, obj, kind in (line.split(" ") for line in listed.splitlines())}


def no_constructor_arguments(payload: bytes, creation: bytes, explanations) -> tuple[str, str]:
    """These fixtures' contracts take no constructor arguments, so the deployed payload IS the
    bytecode and the tail after it is empty.

    Patched in so a fixture need not reproduce the creation payload its contract was deployed with,
    which adds nothing to what these tests are about."""
    return "", ""


def created_by_its_own_transaction(address: str, chain: str, block: int) -> tuple[bytes, str]:
    """The chain's answer for a contract a transaction of its own created, standing in for the node.

    The payload is empty rather than invented: every fixture using this also replaces
    `_constructor_arguments`, so nothing reads it, and a test that stops replacing that fails on a payload
    shorter than any build instead of passing on bytes nobody deployed."""
    return b"", ""


def artefact_of(repo: Path, source: str, contract: str, scratch: Path) -> dict:
    """The whole artefact `contract` compiles to in the working tree now."""
    environment = {k: v for k, v in os.environ.items() if not k.startswith("FOUNDRY_") or k == "FOUNDRY_DIR"}
    out = scratch / f"out-{contract}"
    subprocess.run(
        ["forge", "build", source],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env={**environment, "FOUNDRY_OUT": str(out), "FOUNDRY_CACHE_PATH": str(scratch / f"cache-{contract}")},
    )
    return json.loads((out / Path(source).name / f"{contract}.json").read_text())


def runtime(repo: Path, source: str, contract: str, scratch: Path) -> bytes:
    """What `contract` compiles to in the working tree now: the code a deploy from this tree places."""
    return bytes.fromhex(artefact_of(repo, source, contract, scratch)["deployedBytecode"]["object"][2:])


class Chain:
    """Everything recovery reads from a chain, for contracts created at one moment.

    The fixture's contracts take no constructor arguments and have no immutables, so a constructor
    returns the runtime code its creation code carries, which is what `construct` returns."""

    def __init__(self, deployed: dict[str, bytes]):
        self.deployed = {address.lower(): code for address, code in deployed.items()}

    def code(self, address: str, chain: str) -> tuple[bytes | None, str]:
        return self.deployed.get(address.lower()), ""

    def deployment(self, address: str, chain: str, claimed: str) -> tuple[tuple[int, str], str]:
        return (100, DEPLOYED), ""

    def construct(self, creation: str, chain: str, block: int) -> tuple[bytes | None, str]:
        for code in self.deployed.values():
            if strip_metadata(code).hex() in creation.lower():
                return code, ""
        return None, "the constructor returned no code"


def test_one_uncompilable_source_does_not_hide_the_others_at_that_commit(tmp_path, monkeypatch):
    # Two contracts deployed from one tree. At the newest commit before their deploy, A's source is
    # exactly what was deployed and B's source does not compile. Built together they fail, and that
    # failure must not stand in for comparing A: A's baseline is that commit whatever happens to B.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED},
                    ADDRESS_B: {"contractSource": "src/B.sol", "contractType": "B", "deploymentTime": DEPLOYED},
                },
            },
            indent=2,
        )
        + "\n"
    )

    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    deployed_b = runtime(repo, "src/B.sol", "B", scratch)
    earlier = commit(repo, "2026-01-01T00:00:00+00:00", "A and B both compile")

    (repo / "src" / "A.sol").write_text(contract_source("A", 11))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    (repo / "src" / "B.sol").write_text("pragma solidity 0.8.30;\ncontract B { function broken( }\n")
    latest = commit(repo, "2026-01-02T00:00:00+00:00", "A is what was deployed; B no longer compiles")

    chain = Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, ADDRESS_B) in record, "B compiles at the earlier commit, which built what was deployed"
    assert record[key(1, ADDRESS_B)].commit == earlier
    assert key(1, ADDRESS_A) in record, "A was never compared at the commit where B failed to compile beside it"
    assert record[key(1, ADDRESS_A)].commit == latest


# ── the exit status says whether every outstanding contract was recorded ────────────────────────────
#
# A run that recorded 150 of 154 and exited 0 read as done. Nothing was lost - running again picks the
# four up - but nothing said to run again either: the listing is at the end of a long transcript, and a
# script or a person reading the status took it as success. The run still goes to the end first, since
# the chain work already done for every other contract would be wasted by stopping at the first failure.


def two_deployed_contracts(tmp_path: Path) -> tuple[Path, bytes, bytes]:
    """A repository whose one commit builds exactly what is deployed at ADDRESS_A and ADDRESS_B."""
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED},
                    ADDRESS_B: {"contractSource": "src/B.sol", "contractType": "B", "deploymentTime": DEPLOYED},
                },
            },
            indent=2,
        )
        + "\n"
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    deployed_a, deployed_b = runtime(repo, "src/A.sol", "A", scratch), runtime(repo, "src/B.sol", "B", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A and B as deployed")
    labelled(repo)
    with_origin(repo)
    return repo, deployed_a, deployed_b


def answered_by(recover, monkeypatch, repo: Path, chain: Chain) -> None:
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)


def test_a_write_that_leaves_a_contract_unrecorded_fails_after_recording_the_rest(tmp_path, monkeypatch, caplog):
    # B's node refuses - a rate limit, the case that made this matter - and A is proved regardless.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    chain = Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b})
    answered_by(recover, monkeypatch, repo, chain)
    refusal = "`cast code` failed: Error: Max retries exceeded HTTP error 429 with body: "
    monkeypatch.setattr(
        recover,
        "_deployed_code",
        lambda address, chain_name: (
            (None, refusal) if address.lower() == ADDRESS_B else chain.code(address, chain_name)
        ),
    )

    status = recover.run(repo, write=True)

    assert status == 1, "one deployed contract is still not recorded"
    assert key(1, ADDRESS_A) in read_baselines(repo), "the run went on and recorded everything it could"
    assert key(1, ADDRESS_B) not in read_baselines(repo)
    printed = "\n".join(caplog.messages)
    assert "1 deployed contract(s) have no baseline, so this run fails" in printed[printed.rindex("not recorded:") :], (
        "said last, under the listing, so the reason for the status is where the transcript ends"
    )


def test_a_write_that_records_every_contract_succeeds(tmp_path, monkeypatch):
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b}))

    assert recover.run(repo, write=True) == 0
    assert {key(1, ADDRESS_A), key(1, ADDRESS_B)} <= set(read_baselines(repo))


def test_a_write_fails_on_an_entry_that_cannot_be_identified_when_there_is_nothing_to_search(tmp_path, monkeypatch):
    # The early exit a finished repository takes: nothing to search, and still a deployment record no
    # baseline can ever cover. The check fails on it, so the write that is meant to repair the check does.
    repo, _ = repository_of_oracles(
        tmp_path,
        {"P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"}},
    )
    (repo / "src" / "Placeholder.sol").write_text(contract_source("Placeholder", 2))
    commit(repo, "2026-01-01T00:00:00+00:00", "the source")
    answered_by(recover, monkeypatch, repo, Chain({}))

    assert recover.run(repo, write=True) == 1


def test_a_contract_that_leaves_the_run_without_a_row_fails_it(tmp_path, monkeypatch, caplog):
    # The reconciliation exists because two contracts once left a run silently. A mismatch is a defect in
    # the run itself, so it fails the run rather than being a line a reader may scroll past.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a}))
    monkeypatch.setattr(
        recover, "drop", lambda pending, account, entry_key, entry, reason: pending.pop(entry_key, None)
    )

    status = recover.run(repo, write=True)

    assert "ACCOUNTING ERROR" in "\n".join(caplog.messages)
    assert status == 1


# ── every stage timed, and the whole run summarised at its end ─────────────────────────────────────
#
# A run is minutes long, and where the minutes go decides what is worth making faster - measured on
# harbor, chain calls were 81% of 839s and every build together 63s. The numbers are named timers kept
# in memory, so these tests read the timers rather than the transcript, and a line can be reworded freely.


def timed() -> dict[str, int]:
    """How many times each stage was timed in the latest run."""
    return {name: int(Timer.timers.count(name)) for name in Timer.timers.data}


def last_line(printed: str) -> str:
    return [line for line in printed.splitlines() if line.strip()][-1]


def test_a_run_ends_with_a_summary_of_every_stage_it_timed(tmp_path, monkeypatch, caplog):
    # Two contracts at one commit: the chain stages and the proof run per contract, the export per commit,
    # and each source is located and screened once.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b}))
    caplog.set_level(log.INFO2)

    assert recover.run(repo, write=True) == 0

    assert timed() == {
        # first, once: each older state file taken into the state file beside it
        "older state files": 1,
        # before the review, and again after the recovery
        "state files": 2,
        "review": 1,
        "chain: deployed code": 2,
        "chain: creation block": 2,
        "chain: creation payload": 2,
        "commit": 1,
        "locate source": 1,
        "pin screen": 2,
        "export tree": 1,
        "install toolchain": 1,
        "build": 2,
        "construct": 2,
        "record: submodules": 2,
        "record: source blobs": 2,
        "record: write": 2,
        "tags": 1,
    }
    summary = "\n".join(caplog.messages).rsplit("timings", 1)[-1]
    assert all(stage in summary for stage in timed()), "every stage has a row in the closing summary"


def test_the_failure_line_stays_last_after_the_summary(tmp_path, monkeypatch, caplog):
    # The verdict is what a reader looks for at the end, so the timings go above it.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    chain = Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b})
    answered_by(recover, monkeypatch, repo, chain)
    monkeypatch.setattr(
        recover,
        "_deployed_code",
        lambda address, chain_name: (
            (None, "`cast code` failed: Error: Max retries exceeded HTTP error 429 with body: ")
            if address.lower() == ADDRESS_B
            else chain.code(address, chain_name)
        ),
    )
    caplog.set_level(log.INFO2)

    assert recover.run(repo, write=True) == 1

    printed = "\n".join(caplog.messages)
    assert "timings" in printed
    assert last_line(printed) == "1 deployed contract(s) have no baseline, so this run fails"


def test_a_failing_runs_verdict_is_an_error_record(tmp_path, monkeypatch, caplog):
    # The verdict says why the run exits 1, so it is an error, as every message of a failing run's cause is.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    chain = Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b})
    answered_by(recover, monkeypatch, repo, chain)
    monkeypatch.setattr(
        recover,
        "_deployed_code",
        lambda address, chain_name: (
            (None, "`cast code` failed: Error: Max retries exceeded HTTP error 429 with body: ")
            if address.lower() == ADDRESS_B
            else chain.code(address, chain_name)
        ),
    )

    assert recover.run(repo, write=True) == 1

    verdicts = [record for record in caplog.records if record.getMessage().endswith("so this run fails")]
    assert [(record.levelno, record.getMessage()) for record in verdicts] == [
        (logging.ERROR, "1 deployed contract(s) have no baseline, so this run fails")
    ]


def test_each_stage_has_its_own_line_only_from_verbosity_two(tmp_path, monkeypatch, caplog):
    lines: dict[int, list[str]] = {}
    for level, verbosity in ((1, log.INFO1), (2, log.INFO2)):
        repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path / f"verbosity-{level}")
        answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b}))
        caplog.clear()
        caplog.set_level(verbosity)
        recover.run(repo, write=True)
        lines[level] = list(caplog.messages)

    assert any("build src/A.sol at " in line for line in lines[2]), "each build has a line of its own"
    assert any("timings" in line for line in lines[2]), "and the summary closes the run"
    assert not any("build src/A.sol at " in line for line in lines[1]), "neither is said below verbosity two"
    assert not any("timings" in line for line in lines[1])


def test_a_second_run_in_one_process_counts_only_its_own_stages(tmp_path, monkeypatch):
    # The totals are kept per process. The second run finds everything recorded and builds nothing, so a
    # count carried over from the first would report builds that did not happen. Its tags are still
    # looked at, since a recorded commit's tag is the other half of the record.
    repo, deployed_a, deployed_b = two_deployed_contracts(tmp_path)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b}))
    recover.run(repo, write=True)

    recover.run(repo, write=True)

    assert timed() == {"older state files": 1, "state files": 1, "review": 1, "tags": 1}


def test_every_chain_call_is_counted_by_kind(monkeypatch):
    # Every chain call goes through `_cast`, so its timer counts them all, a refused one included - a
    # rate limit costs its wait whether or not it answers. The rpc method is part of the kind.

    class Answered:
        returncode, stdout, stderr = 0, "0x", ""

    class Refused:
        returncode, stdout, stderr = 1, "", "Error: Max retries exceeded HTTP error 429 with body: "

    replies = iter([Answered(), Answered(), Answered(), Answered(), Refused()])
    monkeypatch.setattr(recover.subprocess, "run", lambda *arguments, **options: next(replies))
    Timer.timers.clear()

    recover._cast("code", "0xaa", "--rpc-url", "mainnet")
    recover._cast("code", "0xbb", "--rpc-url", "mainnet")
    recover._cast("block-number", "--rpc-url", "mainnet")
    recover._cast("rpc", "eth_getBlockReceipts", "0x64", "--rpc-url", "mainnet")
    with pytest.raises(recover._ChainRefused):
        recover._cast("find-block", "1767225600", "--rpc-url", "mainnet")

    assert timed() == {"cast code": 2, "cast block-number": 1, "cast rpc eth_getBlockReceipts": 1, "cast find-block": 1}


def test_the_nothing_to_recover_ending_prints_a_summary(tmp_path, monkeypatch, caplog):
    repo, _ = repository_of_oracles(
        tmp_path,
        {"P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"}},
    )
    (repo / "src" / "Placeholder.sol").write_text(contract_source("Placeholder", 2))
    commit(repo, "2026-01-01T00:00:00+00:00", "the source")
    answered_by(recover, monkeypatch, repo, Chain({}))
    caplog.set_level(log.INFO2)

    assert recover.run(repo, write=True) == 1

    assert timed() == {"older state files": 1, "state files": 1, "review": 1, "tags": 1}, (
        "nothing is searched; the older state files, the state files and the tags are still looked at"
    )
    printed = "\n".join(caplog.messages)
    assert "timings" in printed
    assert last_line(printed) == "1 deployed contract(s) have no baseline, so this run fails"


def test_reprove_ends_with_a_summary_of_its_stages(tmp_path, monkeypatch, caplog):
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch, head, creation = a_recorded_repository(tmp_path)
    write_baselines(repo, add({}, recorded_baseline(repo, scratch, head, recover._keccak256(creation))))
    monkeypatch.chdir(repo)
    caplog.set_level(log.INFO2)

    assert recover.run(repo, reprove=True) == 0

    assert timed() == {"review": 1, "export tree": 1, "install toolchain": 1, "build": 1}
    assert "timings" in "\n".join(caplog.messages)


# ── every contract that was not recorded, gathered where a reader will see it ──────────────────────
#
# A contract can drop out at four different places before the search even starts - its manifest names
# no contract, it has no deployment time, its code cannot be read, its creation block cannot be found -
# and each of those prints one line and continues. In a real run those lines sit eighty lines above the
# end, interleaved with the progress listing, and the closing tally says only "76 of 83 recovered": the
# other seven exist as an arithmetic gap and nothing else. Measured on the aggregators, that gap held
# four contracts whose manifests disagree about their name and two whose creation block was not found.
#
# So the run ends with every unrecorded contract and its reason, in one place.

ADDRESS_C = "0x" + "cc" * 20
ADDRESS_D = "0x" + "dd" * 20


def test_every_contract_that_was_not_recorded_is_listed_with_its_reason_at_the_end(tmp_path, monkeypatch, caplog):
    # Four contracts, four outcomes: one recorded, one the manifest does not name, one whose creation
    # block the chain will not give, and one nothing in the repository builds.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED},
                    # No contractType: two manifests disagreeing about a name leave exactly this.
                    ADDRESS_B: {"contractSource": "src/B.sol", "deploymentTime": DEPLOYED},
                    ADDRESS_C: {"contractSource": "src/C.sol", "contractType": "C", "deploymentTime": DEPLOYED},
                    ADDRESS_D: {"contractSource": "src/D.sol", "contractType": "D", "deploymentTime": DEPLOYED},
                },
            },
            indent=2,
        )
        + "\n"
    )
    for name, value in (("A", 1), ("B", 2), ("C", 3), ("D", 4)):
        (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    deployed_c = runtime(repo, "src/C.sol", "C", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "every contract's source")

    # D's deployed code is not what any commit here builds.
    deployed_d = runtime(repo, "src/D.sol", "D", scratch).replace(b"\x60\x04", b"\x60\x05")

    chain = Chain({ADDRESS_A: deployed_a, ADDRESS_C: deployed_c, ADDRESS_D: deployed_d})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    # C's creation block cannot be found, which in a real run is an RPC that will not answer for it.
    monkeypatch.setattr(
        recover,
        "_deployment",
        lambda address, chain_name, claimed: (None, "") if address.lower() == ADDRESS_C else ((100, DEPLOYED), ""),
    )
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    summary = printed[printed.rindex("not recorded") :]
    assert ADDRESS_B in summary, "the manifest names no contract for it, so it was never looked for"
    assert "names no contract" in summary
    assert ADDRESS_C in summary, "its creation block could not be found, so it was never searched for"
    # The search ran and no block was where it began - a finding about the address, said as that
    # rather than as a failure to look.
    assert "could not place the deploy" in summary
    assert ADDRESS_D in summary, "it was searched for and nothing built it"
    assert ADDRESS_A not in summary, "it was recorded, so it is not among the failures"
    assert "3 not recorded:" in printed, "all three are gathered under one heading"
    assert "1 of 4 recovered" in printed, "and the tally reconciles with it: 1 recorded, 3 listed, 4 described"

    # A row has to say WHERE the entry it is complaining about lives: a fleet has many state files, and
    # "this address is broken" sends the reader to grep for it.
    rows = [line for line in summary.splitlines() if line.startswith("  1/0x")]
    assert len(rows) == 3, "one row for each contract not recorded"
    assert all("deployments/mainnet/state.json" in row for row in rows), "every row names the state file holding it"

    # And "nothing built it" has to say what was actually looked at, or it reads as a dead end rather
    # than as a search that can be widened.
    unmatched = next(line for line in summary.splitlines() if ADDRESS_D in line)
    assert DEPLOYED in unmatched, "the deploy time, which decides which commits are candidates"
    assert "1 distinct build" in unmatched, "and how many distinct builds it was actually compared against"
    assert "every ref" in summary, "the search is `git log --all`, not a branch, and says so"
    assert "1 commit" in summary, "with the size of the space it covered"


def test_a_commit_predating_the_source_is_not_counted_as_a_comparison(tmp_path, monkeypatch, caplog):
    # Two candidate commits, and B's source exists at only the later one. The count claimed each
    # commit's build for every contract waiting there the moment the commit was reached - before the
    # sources were looked for, and so before anything could be built or compared - so the commit that
    # declares B nowhere was counted as a build B had been compared against. "Compared against 2" and
    # "compared against 1 of 2" send the reader to different places: the first says the search covered
    # the ground and the source is not in this repository, the second says half of it was never looked
    # at.
    repo, scratch = repository_of_oracles(
        tmp_path, {"B_USD": {"name": "B/USD", "address": ADDRESS_B, "contractPath": "src/B.sol:B"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    commit(repo, "2026-01-01T00:00:00+00:00", "before B's source existed")

    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    deployed_b = runtime(repo, "src/B.sol", "B", scratch)
    commit(repo, "2026-01-02T00:00:00+00:00", "B's source lands")

    # What is deployed is not what either commit builds, so B stays unrecovered and reaches the summary.
    chain = Chain({ADDRESS_B: deployed_b.replace(b"\x60\x02", b"\x60\x07")})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    row = next(line for line in printed.splitlines() if ADDRESS_B in line and "no candidate" in line)
    assert "compared against 1 of 2 distinct build(s)" in row, "one commit declares B; the other was never built"


# ── a commit nothing holds is refused, and the report says how to keep it ──────────────────────────
#
# A contract proved at a commit no branch or tag holds is not recorded, because the commit can be lost.
# The closing report prints the git commands that keep it. These tests run them as printed: one branch
# is enough for a commit, and contracts share both commits and names.


def committed_where_nothing_holds_it(repo: Path, scratch: Path, name: str, value: int, when: str) -> tuple[bytes, str]:
    """The code `src/<name>.sol` builds with `value`, and the commit holding that source, which `main` then
    moves back past. Only a ref that is neither a branch nor a tag reaches it, so `git log --all` still finds
    it, as it finds a stash entry."""
    (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    deployed = runtime(repo, f"src/{name}.sol", name, scratch)
    made = commit(repo, when, f"{name} as deployed")
    for arguments in (["update-ref", f"refs/kept/{made}", made], ["reset", "-q", "--hard", "HEAD~1"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    return deployed, made


def run_the_commands_printed(repo: Path, printed: str) -> None:
    """Every git command in `printed`, run in order as a person pasting them would. One that fails raises."""
    for line in printed.splitlines():
        if line.strip().startswith("git "):
            subprocess.run(shlex.split(line), cwd=repo, check=True, capture_output=True)


def test_a_refused_commit_with_two_contracts_of_one_name_is_kept_by_the_commands_printed(tmp_path, monkeypatch, caplog):
    # One commit built both contracts, so one branch keeps it. Run as printed, the commands work, and a
    # second run records both contracts with nothing left to keep.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A", ADDRESS_B: "A"})
    commit(repo, "2026-01-01T00:00:00+00:00", "not what was deployed")
    deployed, kept = committed_where_nothing_holds_it(repo, scratch, "A", 11, "2026-01-02T00:00:00+00:00")
    labelled(repo)
    origin = with_origin(repo)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed, ADDRESS_B: deployed}))

    status = recover.run(repo, write=True)

    assert status == 1, "both contracts are still not recorded"
    assert read_baselines(repo) == {}
    run_the_commands_printed(repo, "\n".join(caplog.messages))
    assert git_out(origin, "for-each-ref", "--format=%(objectname)", "refs/heads/deployed") == kept, "one branch"
    caplog.clear()

    recover.run(repo, write=True)

    recorded = read_baselines(repo)
    assert set(recorded) == {key(1, ADDRESS_A), key(1, ADDRESS_B)}
    assert {baseline.commit for baseline in recorded.values()} == {kept}
    assert "git branch" not in "\n".join(caplog.messages), "nothing is left to keep"


def test_each_refused_commit_is_kept_by_a_branch_of_its_own(tmp_path, monkeypatch, caplog):
    # Two commits nothing holds, each the source of one contract. One branch would leave the other to be lost.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A", ADDRESS_B: "B"})
    commit(repo, "2026-01-01T00:00:00+00:00", "neither is what was deployed")
    deployed_a, kept_a = committed_where_nothing_holds_it(repo, scratch, "A", 11, "2026-01-02T00:00:00+00:00")
    deployed_b, kept_b = committed_where_nothing_holds_it(repo, scratch, "B", 22, "2026-01-02T12:00:00+00:00")
    labelled(repo)
    origin = with_origin(repo)
    answered_by(recover, monkeypatch, repo, Chain({ADDRESS_A: deployed_a, ADDRESS_B: deployed_b}))

    recover.run(repo, write=True)

    run_the_commands_printed(repo, "\n".join(caplog.messages))
    branches = git_out(origin, "for-each-ref", "--format=%(objectname)", "refs/heads/deployed")
    assert set(branches.splitlines()) == {kept_a, kept_b}


# ── built by the compiler the deployed code names ──────────────────────────────────────────────────
#
# A commit fixes the compiler only as far as its pragma and foundry.toml do: the aggregators pin 0.8.30
# exactly, but bao-base's sources are mostly ranges, so a rebuild takes whatever version is installed
# and can differ from the one the deploy used while being asked to match its bytecode. The deployed
# code says which built it - solc writes the version into its CBOR trailer - so the rebuild is pinned
# to that, and the artefact is checked to have been built by it.


def test_the_build_is_pinned_to_the_compiler_the_deployed_code_names(monkeypatch, tmp_path):
    invoked = {}

    class Done:
        returncode = 0
        stdout = ""
        stderr = ""

    def record(command, **kwargs):
        invoked["command"] = command
        return Done()

    monkeypatch.setattr(recover.subprocess, "run", record)

    recover._build(tmp_path, "src/A.sol", tmp_path / "out", "0.8.30")

    assert "--use" in invoked["command"], "the version is pinned, not left to whatever is installed"
    assert invoked["command"][invoked["command"].index("--use") + 1] == "0.8.30"


def with_trailer(body: bytes, filler: int = 0x00) -> bytes:
    """`body` as a build carries it: a CBOR trailer and its length.

    The trailer is the real shape - `{"ipfs": <32 bytes>, "solc": <3 bytes>}` - because what reads it
    checks that it IS one and which compiler it names, so a stand-in that only looked roughly right
    would test something the tool never meets.

    `filler` varies the DIGEST, because two trailers over the same code are NOT equal - each hashes the
    sources and settings of the tree it was built in, and that digest is the only part that differs."""
    trailer = b"\xa2\x64ipfs\x58\x22\x12\x20" + bytes([filler]) * 32 + b"\x64solc\x43\x00\x08\x1e"
    return body + trailer + len(trailer).to_bytes(2, "big")


def metadata_of(built: bytes) -> Explanation:
    """The trailer explanation for a synthetic build whose creation code is its whole runtime.

    Placed by `embedded_metadata` rather than by hand, so a test that exercises the comparison is
    exercising the region the tool really computes."""
    explanation, why = embedded_metadata(
        {
            "legacyAssembly": {".data": {"0": {".auxdata": built[len(strip_metadata(built)) :].hex()}}},
            "bytecode": {"object": "0x" + built.hex()},
            "deployedBytecode": {"object": "0x" + built.hex()},
        }
    )
    assert explanation is not None, why
    return explanation


def test_the_constructor_arguments_are_whatever_follows_the_bytecode():
    # Nothing is decoded, so the argument TYPES cannot matter: an array, an array of structs and a
    # single word all leave a tail after the creation bytecode, and the tail is what was passed.
    built = with_trailer(bytes.fromhex("6080604052" + "11" * 40))
    encoded = bytes.fromhex("ab" * 320)  # longer than any fixed-size encoding: a dynamic argument

    assert recover._constructor_arguments(built + encoded, built, [metadata_of(built)]) == (encoded.hex(), "")


def test_a_constructor_taking_nothing_leaves_no_arguments():
    # An empty answer is a real one, and must not read as a failure to find them.
    built = with_trailer(bytes.fromhex("6080604052" + "11" * 40))

    assert recover._constructor_arguments(built, built, [metadata_of(built)]) == ("", "")


def test_the_arguments_are_found_though_the_rebuild_carries_its_own_metadata():
    # The rebuild's CBOR trailer never equals the deployed one - each hashes the sources and settings
    # of the tree it was built in - so demanding a byte-exact prefix would refuse every contract whose
    # metadata differs, which is all of them.
    body = bytes.fromhex("6080604052" + "11" * 40)
    built = with_trailer(body, filler=0x00)
    deployed = with_trailer(body, filler=0xEE)
    encoded = bytes.fromhex("cd" * 64)

    assert recover._constructor_arguments(deployed + encoded, built, [metadata_of(built)]) == (encoded.hex(), "")


def test_a_payload_that_is_not_this_build_yields_no_arguments():
    # The tail is only this contract's arguments if what precedes it is this contract. Without that
    # check the constructor would be handed whatever happened to follow someone else's bytecode.
    built = with_trailer(bytes.fromhex("6080604052" + "11" * 40))
    other = with_trailer(bytes.fromhex("6080604052" + "22" * 40))

    arguments, refused = recover._constructor_arguments(other + bytes.fromhex("cd" * 32), built, [metadata_of(built)])

    assert arguments is None
    # And the reason says the payload is not this build, which is a verdict on the candidate rather than
    # on anything that could not be read.
    assert refused.startswith("the deployed creation payload is not what this build produces")
    # With WHERE, so a difference nothing yet explains is diagnosable rather than mysterious.
    assert "outside every explained region, first at 5" in refused, "the first byte that differs is named"


# ── the creation payload is read from the node, once, before the search ────────────────────────────
#
# The payload - the creation bytecode with the constructor's arguments appended - is a fact about the
# deployment, the same at every commit. The deploy block is already known, and within it the receipt of
# the transaction that created the contract names it in `contractAddress`, so that transaction's input IS
# the payload. No block explorer is involved: Etherscan's free plan does not serve Base at all.
#
# A contract BaoFactory created is named in the factory's `Deployed` event. Where its transaction calls the
# factory's `deploy` itself, the call's `initCode` is the payload. Where its transaction calls another contract,
# the payload is not in the transaction's input, and the contract is reported with that transaction. Which of
# these it was is settled before any commit is searched, not discovered when something fails.

BAO_FACTORY = "0xD696E56b3A054734d4C6DCBD32E11a278b0EC458"
# keccak256("Deployed(address,bytes32,uint256)"), from `cast keccak`: BaoFactory's event naming what it created.
DEPLOYED_TOPIC = "0xc877950e53df8be800e454c6b5998cc737fca2ea44c18e91aac5f37b60419fc4"
# The selectors of `deploy(bytes,bytes32)` and `deploy(uint256,bytes,bytes32)`, from `cast sig`: the factory's two
# functions that create a contract.
DEPLOY = bytes.fromhex("4af63f02")
DEPLOY_WITH_VALUE = bytes.fromhex("6f9224c4")
# The salt in every `deployed_event`.
SALT = bytes.fromhex("5a" * 32)
BLOCK = 100
BLOCK_HASH = "0x" + "b1" * 32
DEPLOYER = "0x" + "de" * 20
UNRELATED = "0x" + "01" * 20
BASE_REFUSAL = (
    "`cast creation-code` failed: Error: Received error response: status=0,message=NOTOK, "
    'result=Some("Free API access is not supported for this chain.")'
)


def transaction(index: int, *, to: str | None, sent: bytes, creates: str | None = None, logs=()) -> tuple[dict, dict]:
    """The `index`th transaction in `BLOCK` and its receipt, in the shapes `eth_getTransactionByHash` and
    `eth_getBlockReceipts` answer with. A node writes addresses in lower case, whatever case a manifest uses."""
    transaction_hash = "0x" + f"{index + 1:064x}"
    placed = {"blockHash": BLOCK_HASH, "blockNumber": hex(BLOCK), "transactionIndex": hex(index)}
    sent_transaction = {
        **placed,
        "hash": transaction_hash,
        "from": DEPLOYER,
        "to": to,
        "input": "0x" + sent.hex(),
        "nonce": hex(index),
        "value": "0x0",
        "gas": "0x1e8480",
        "gasPrice": "0x3b9aca00",
        "maxFeePerGas": "0x77359400",
        "maxPriorityFeePerGas": "0x3b9aca00",
        "type": "0x2",
        "chainId": "0x1",
        "accessList": [],
        "v": "0x0",
        "r": "0x" + "11" * 32,
        "s": "0x" + "22" * 32,
    }
    receipt = {
        **placed,
        "transactionHash": transaction_hash,
        "from": DEPLOYER,
        "to": to,
        "contractAddress": creates,
        "status": "0x1",
        "type": "0x2",
        "gasUsed": "0x5208",
        "cumulativeGasUsed": hex(21000 * (index + 1)),
        "effectiveGasPrice": "0x3b9aca00",
        "logsBloom": "0x" + "00" * 256,
        "logs": [
            {**placed, **log, "transactionHash": transaction_hash, "logIndex": hex(position), "removed": False}
            for position, log in enumerate(logs)
        ],
    }
    return sent_transaction, receipt


def deployed_event(named: str, emitted_by: str = BAO_FACTORY) -> dict:
    """A `Deployed(address indexed deployed, bytes32 indexed salt, uint256 indexed value)` log naming `named`."""
    return {
        "address": emitted_by.lower(),
        "topics": [DEPLOYED_TOPIC, "0x" + "00" * 12 + named[2:].lower(), "0x" + SALT.hex(), "0x" + "00" * 32],
        "data": "0x",
    }


def factory_deploy(creation: bytes, salt: bytes = SALT) -> bytes:
    """The input of a call of the factory's `deploy(bytes initCode, bytes32 salt)` that creates from `creation`."""
    return DEPLOY + eth_abi.abi.encode(["bytes", "bytes32"], [creation, salt])


class Node:
    """A node holding `BLOCK`, answering the `cast` commands recovery sends, and recording every one.

    `creation-code` is answered the way the block explorer answers it - the input of the transaction that
    created the address - so a test can tell asking the explorer from not asking it. Or refused, as
    Etherscan's free plan refuses Base. Anything else is not something recovery should ask for."""

    def __init__(self, transactions: list[tuple[dict, dict]], refuse_explorer=None):
        self.transactions = {sent["hash"]: sent for sent, _ in transactions}
        self.receipts = [receipt for _, receipt in transactions]
        self.refuse_explorer = refuse_explorer
        self.asked: list[tuple[str, ...]] = []

    def cast(self, *arguments: str) -> str:
        self.asked.append(arguments)
        if arguments[:2] == ("rpc", "eth_getBlockReceipts"):
            assert int(arguments[2], 16) == BLOCK, f"asked for block {arguments[2]}, which is not the deploy block"
            return json.dumps(self.receipts)
        if arguments[:2] == ("rpc", "eth_getTransactionByHash"):
            return json.dumps(self.transactions.get(arguments[2]))
        if arguments[0] == "creation-code":
            if self.refuse_explorer is not None:
                raise self.refuse_explorer
            created = [r for r in self.receipts if (r["contractAddress"] or "") == arguments[1].lower()]
            if not created:
                raise AssertionError(f"no transaction in this block created {arguments[1]}")
            return self.transactions[created[0]["transactionHash"]]["input"]
        raise AssertionError(f"this node has no answer for `cast {' '.join(arguments)}`")


def payload_reads(node: Node) -> int:
    """How many times the creation payload itself was fetched, by either route."""
    return sum(
        1 for asked in node.asked if asked[0] == "creation-code" or asked[:2] == ("rpc", "eth_getTransactionByHash")
    )


def repository_deploying(tmp_path, contracts: dict[str, str]) -> tuple[Path, Path]:
    """A repository whose one manifest describes `contracts` - address to name - each built from `src/<name>.sol`,
    with the optimizer on as the fleet's builds have it. Nothing is committed."""
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    (repo / "foundry.toml").write_text(
        '[profile.default]\nsrc = "src"\nlibs = []\noptimizer = true\nremappings = ["@fixture/=src/"]\n'
    )
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    implementations = {
        address: {"contractSource": f"src/{name}.sol", "contractType": name, "deploymentTime": DEPLOYED}
        for address, name in contracts.items()
    }
    manifest.write_text(
        json.dumps({"network": "mainnet", "chainId": 1, "implementations": implementations}, indent=2) + "\n"
    )
    for value, name in enumerate(contracts.values(), start=1):
        (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    return repo, scratch


def test_a_contract_created_by_its_own_transaction_takes_its_payload_from_that_transaction(tmp_path, monkeypatch):
    # The chain Etherscan's free plan refuses: the payload comes from the creating transaction in the deploy
    # block, and the arguments recorded are what follows the bytecode in it.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A"})
    deployed = artefact_of(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A's source")
    encoded = bytes.fromhex("00" * 12 + "ab" * 20)  # one address argument, as a constructor would take it
    creation = bytes.fromhex(deployed["bytecode"]["object"][2:])

    node = Node(
        [transaction(0, to=None, sent=creation + encoded, creates=ADDRESS_A)],
        refuse_explorer=recover._ChainRefused(BASE_REFUSAL),
    )
    chain = Chain({ADDRESS_A: bytes.fromhex(deployed["deployedBytecode"]["object"][2:])})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, ADDRESS_A) in record, "the node carries the payload, so the explorer's refusal does not matter"
    assert record[key(1, ADDRESS_A)].constructorArguments == encoded.hex()


def test_the_creating_transaction_is_found_among_several_in_one_block(monkeypatch):
    # A deploy block holds other people's transactions and, in a batch deploy, other creations. The payload
    # is the one whose receipt names this address - not the first creation, not the first transaction - and
    # the manifest's checksummed spelling of the address is the same address as the node's lower case.
    checksummed = "0x2877330d6fbA9BC0299588BcBaf16bA42d12b05a"
    other = with_trailer(bytes.fromhex("6080604052" + "22" * 40))
    wanted = with_trailer(bytes.fromhex("6080604052" + "11" * 40)) + bytes.fromhex("cd" * 32)
    node = Node(
        [
            transaction(0, to=UNRELATED, sent=bytes.fromhex("a9059cbb" + "00" * 64)),
            transaction(1, to=None, sent=other, creates=ADDRESS_B),
            transaction(2, to=None, sent=wanted, creates=checksummed.lower()),
            transaction(3, to=UNRELATED, sent=b""),
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    assert recover._creation_payload(checksummed, "base", BLOCK) == (wanted, "")
    assert all(asked[-2:] == ("--rpc-url", "base") for asked in node.asked), "every read went to the chain named"


def test_the_payload_is_read_once_per_contract_however_many_commits_screen_it(tmp_path, monkeypatch):
    # Two commits screen and neither proves, so the proof is attempted twice. The payload is the same at
    # both - it belongs to the deployment, not to a commit - so it is fetched once, before the search.
    repo, scratch = repository_with_an_immutable(tmp_path)
    first_build = tree_with_staleness(repo, scratch, STALENESS_COMMITTED)
    commit(repo, "2026-01-01T00:00:00+00:00", "staleness of an hour")
    second_build = tree_with_staleness(repo, scratch, STALENESS_COMMITTED, note="// a note added later\n")
    commit(repo, "2026-01-02T00:00:00+00:00", "a note in the constant's file")
    onchain_artefact, onchain = tree_with_staleness(repo, scratch, STALENESS_DEPLOYED)

    node = Node(
        [transaction(0, to=None, sent=bytes.fromhex(onchain_artefact["bytecode"]["object"][2:]), creates=ADDRESS_A)]
    )
    chain = ImmutableChain(onchain, [first_build, second_build])
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert payload_reads(node) == 1, node.asked


@pytest.mark.parametrize(
    ("selector", "types", "before"),
    [(DEPLOY, ["bytes", "bytes32"], []), (DEPLOY_WITH_VALUE, ["uint256", "bytes", "bytes32"], [10**18])],
    ids=["deploy", "deploy with value"],
)
def test_a_contract_created_by_a_call_of_the_factorys_deploy_takes_its_payload_from_that_call(
    monkeypatch, selector, types, before
):
    # forge sends a script's deploy as a call of the factory itself. The call's `initCode` is the code that
    # created the contract, where the call's salt is the salt of the factory's event that names the contract.
    wanted = with_trailer(bytes.fromhex("6080604052" + "11" * 40)) + bytes.fromhex("cd" * 32)
    node = Node(
        [
            transaction(0, to=UNRELATED, sent=bytes.fromhex("a9059cbb" + "00" * 64)),
            transaction(
                1,
                to=BAO_FACTORY.lower(),
                sent=selector + eth_abi.abi.encode(types, [*before, wanted, SALT]),
                logs=[deployed_event(ADDRESS_A)],
            ),
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    assert recover._creation_payload(ADDRESS_A, "mainnet", BLOCK) == (wanted, "")


def test_a_contract_the_factory_created_by_a_direct_call_is_recorded(tmp_path, monkeypatch):
    # A contract a script deploys through the factory. Its baseline is recorded, and the arguments recorded are
    # what follows the build's bytecode in the call's `initCode`.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A"})
    deployed = artefact_of(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A's source")
    encoded = bytes.fromhex("00" * 12 + "ab" * 20)  # one address argument, as a constructor would take it
    creation = bytes.fromhex(deployed["bytecode"]["object"][2:])

    node = Node(
        [
            transaction(
                0, to=BAO_FACTORY.lower(), sent=factory_deploy(creation + encoded), logs=[deployed_event(ADDRESS_A)]
            )
        ]
    )
    chain = Chain({ADDRESS_A: bytes.fromhex(deployed["deployedBytecode"]["object"][2:])})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, ADDRESS_A) in record, "the factory call carries the payload"
    assert record[key(1, ADDRESS_A)].constructorArguments == encoded.hex()


def test_a_contract_the_factory_created_inside_another_contracts_call_is_reported_and_never_searched(
    tmp_path, monkeypatch, caplog
):
    # BaoFactory created B and named it in its `Deployed` event, inside a transaction that calls another
    # contract, as a Safe's batch does. The transaction's input is not the code that created B. So B is not
    # searched for - nothing is built for it - and its row says why, naming the transaction and the address it
    # calls. A, created by a transaction of its own in the same block, is recovered as usual.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A", ADDRESS_B: "B"})
    deployed_a = artefact_of(repo, "src/A.sol", "A", scratch)
    deployed_b = runtime(repo, "src/B.sol", "B", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A and B")

    node = Node(
        [
            transaction(0, to=None, sent=bytes.fromhex(deployed_a["bytecode"]["object"][2:]), creates=ADDRESS_A),
            transaction(1, to=UNRELATED, sent=bytes.fromhex("6a761202" + "00" * 96), logs=[deployed_event(ADDRESS_B)]),
        ],
        refuse_explorer=recover._ChainRefused(BASE_REFUSAL),
    )
    chain = Chain({ADDRESS_A: bytes.fromhex(deployed_a["deployedBytecode"]["object"][2:]), ADDRESS_B: deployed_b})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    built: list[str] = []
    real_build = recover._build

    def building(tree, source, out, compiler):
        built.append(source)
        return real_build(tree, source, out, compiler)

    monkeypatch.setattr(recover, "_build", building)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert "src/B.sol" not in built, "a contract whose creation code cannot be read is never searched for"
    assert key(1, ADDRESS_A) in read_baselines(repo), "and the contract created by its own transaction still is"
    printed = "\n".join(caplog.messages)
    row = next(line for line in printed[printed.rindex("not recorded") :].splitlines() if ADDRESS_B in line)
    assert "created by BaoFactory" in row
    assert "0x" + f"{2:064x}" in row, "naming the transaction that created it"
    assert UNRELATED in row, "and the address that transaction calls"


def test_a_call_of_the_factory_that_is_no_deploy_is_refused_by_its_selector(monkeypatch):
    # The transaction calls the factory, with a function that is neither of its `deploy` functions. Its input
    # holds no creation code the tool can name, so the reason gives the selector it read.
    node = Node(
        [
            transaction(
                0, to=BAO_FACTORY.lower(), sent=bytes.fromhex("5f1c9d3a" + "00" * 96), logs=[deployed_event(ADDRESS_A)]
            )
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    payload, reason = recover._creation_payload(ADDRESS_A, "mainnet", BLOCK)

    assert payload is None
    assert "created by BaoFactory" in reason and "0x" + f"{1:064x}" in reason, reason
    assert "0x5f1c9d3a" in reason, reason


def test_a_factory_deploy_of_another_salt_is_refused_with_both_salts(monkeypatch):
    # The transaction calls the factory's `deploy` with one salt, and the event that names this contract carries
    # another: the call created another contract, and this one was created within it. The call's `initCode` is
    # not this contract's.
    called_with = bytes.fromhex("77" * 32)
    node = Node(
        [
            transaction(
                0,
                to=BAO_FACTORY.lower(),
                sent=factory_deploy(bytes.fromhex("6080604052"), salt=called_with),
                logs=[deployed_event(ADDRESS_A)],
            )
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    payload, reason = recover._creation_payload(ADDRESS_A, "mainnet", BLOCK)

    assert payload is None
    assert "created by BaoFactory" in reason, reason
    assert "0x" + called_with.hex() in reason and "0x" + SALT.hex() in reason, reason


def test_a_factory_deploy_whose_input_does_not_decode_is_refused(monkeypatch):
    # The input begins with `deploy`'s selector and stops inside its `initCode`. Nothing is taken from it: the
    # reason names the function it does not decode as.
    whole = factory_deploy(bytes.fromhex("6080604052" + "11" * 100))
    node = Node([transaction(0, to=BAO_FACTORY.lower(), sent=whole[:-64], logs=[deployed_event(ADDRESS_A)])])
    monkeypatch.setattr(recover, "_cast", node.cast)

    payload, reason = recover._creation_payload(ADDRESS_A, "mainnet", BLOCK)

    assert payload is None
    assert "created by BaoFactory" in reason, reason
    assert "does not decode as `deploy(bytes,bytes32)`" in reason, reason


def test_a_deployed_event_for_another_address_or_from_another_contract_is_not_the_factory(monkeypatch):
    # The factory's event names ANOTHER contract here, and the event naming this one comes from a contract
    # that is not BaoFactory. Neither says the factory created this address.
    node = Node(
        [
            transaction(0, to=BAO_FACTORY.lower(), sent=b"\x5f\x1c\x9d\x3a", logs=[deployed_event(ADDRESS_B)]),
            transaction(
                1, to=UNRELATED, sent=b"\x5f\x1c\x9d\x3a", logs=[deployed_event(ADDRESS_A, emitted_by=UNRELATED)]
            ),
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    payload, reason = recover._creation_payload(ADDRESS_A, "mainnet", BLOCK)

    assert payload is None
    assert "BaoFactory" in reason and "created by BaoFactory" not in reason, reason


def test_a_contract_neither_created_nor_deployed_by_the_factory_names_its_block(monkeypatch):
    # Nothing in the deploy block creates the address and no factory event names it. That is reported with
    # the block it was read from - and settled from the node alone, with no other source asked instead.
    node = Node([transaction(0, to=UNRELATED, sent=b""), transaction(1, to=None, sent=b"\x60\x80", creates=ADDRESS_B)])
    monkeypatch.setattr(recover, "_cast", node.cast)

    payload, reason = recover._creation_payload(ADDRESS_A, "mainnet", BLOCK)

    assert payload is None
    assert f"block {BLOCK}" in reason, reason
    assert all(asked[0] == "rpc" for asked in node.asked), node.asked


def test_a_node_that_cannot_be_asked_is_reported_as_the_asking(monkeypatch):
    # A node that does not answer says nothing about how the contract was created, so the reason is the
    # node's own words and nothing is added that reads as a finding about the contract.
    refusal = "`cast rpc` failed: Error: Max retries exceeded HTTP error 429 with body:"

    def refusing(*arguments):
        raise recover._ChainRefused(refusal)

    monkeypatch.setattr(recover, "_cast", refusing)

    assert recover._creation_payload(ADDRESS_A, "mainnet", BLOCK) == (None, refusal)


def test_recovery_never_asks_a_block_explorer(tmp_path, monkeypatch):
    # Here the explorer WOULD answer, and correctly - so only not asking it passes. The node has the payload,
    # and a second source consulted anyway is a dependency on a key, a rate limit and a chain list.
    repo, scratch = repository_deploying(tmp_path, {ADDRESS_A: "A"})
    deployed = artefact_of(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A's source")

    node = Node([transaction(0, to=None, sent=bytes.fromhex(deployed["bytecode"]["object"][2:]), creates=ADDRESS_A)])
    chain = Chain({ADDRESS_A: bytes.fromhex(deployed["deployedBytecode"]["object"][2:])})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert key(1, ADDRESS_A) in read_baselines(repo)
    assert not [asked for asked in node.asked if asked[0] == "creation-code"], node.asked


def test_the_factory_address_is_the_one_bao_factory_declares(bao_base_dependencies):
    # The tool holds a copy of BaoFactory's address, because Python cannot import the Solidity constant that
    # declares it. The copy must be that constant, or the factory's events would be read from the wrong place.
    declaration = (bao_base_dependencies / "bao-factory" / "src" / "BaoFactoryBytecode.sol").read_text()
    declared = re.search(r"address internal constant PREDICTED_PROXY = (0x[0-9a-fA-F]{40});", declaration)
    assert declared, "BaoFactoryBytecode.sol declares PREDICTED_PROXY"

    assert recover.BAO_FACTORY == declared.group(1)


def test_the_factorys_deploy_functions_are_the_ones_bao_factory_declares(bao_base_dependencies):
    # The tool holds the argument types of each function of the factory that creates a contract, because Python
    # cannot import the Solidity interface that declares them. It holds every `deploy` IBaoFactory declares, each
    # with its types in order, under the selector `cast sig` gives for it.
    declaration = (bao_base_dependencies / "bao-factory" / "src" / "IBaoFactory.sol").read_text()
    declared = {
        tuple(argument.split()[0] for argument in arguments.split(","))
        for arguments in re.findall(r"function deploy\(([^)]*)\) external", declaration)
    }
    assert declared, "IBaoFactory.sol declares `deploy`"

    assert set(recover.FACTORY_DEPLOYS.values()) == declared
    assert recover.FACTORY_DEPLOYS[DEPLOY] == ("bytes", "bytes32")
    assert recover.FACTORY_DEPLOYS[DEPLOY_WITH_VALUE] == ("uint256", "bytes", "bytes32")


# ── a library forge's CREATE2 deployer created ───────────────────────────────────────────────────────
#
# forge deploys each external library a script links through the deterministic CREATE2 deployer, with salt 0: a call
# whose input is the salt and then the library's creation code, and whose receipt names no contract. A library's code
# begins by pushing the address it is at, which its build holds as 20 zero bytes and its creation writes: a
# construction run elsewhere, as `eth_call` runs one, writes the address it runs at instead.

CREATE2_DEPLOYER = "0x4e59b44847b379578588920ca78fbf26c0b4956c"
# Where `eth_call` places the code it creates, as the fakes below place it: not the library's address.
CALLED_AT = "0x" + "c0" * 20

LIBRARY_L1 = (
    "pragma solidity 0.8.30;\n"
    "library L1 {\n"
    "    function f(uint256 x) external pure returns (uint256) {\n"
    "        return x + 1;\n"
    "    }\n"
    "}\n"
)
# L2 calls L1's external function, so its code links L1, as harbor's MinterDryRuns_v1 links MinterAdjustments_v1.
LIBRARY_L2 = (
    "pragma solidity 0.8.30;\n"
    'import {L1} from "./L1.sol";\n'
    "library L2 {\n"
    "    function g(uint256 x) external pure returns (uint256) {\n"
    "        return L1.f(x) * 2;\n"
    "    }\n"
    "}\n"
)


def create2_address(salt: bytes, creation: bytes) -> str:
    """The address the CREATE2 deployer creates `creation` at with `salt`, in lower case as a node writes it."""
    hashed = keccak.new(digest_bits=256, data=creation).digest()
    return (
        "0x"
        + keccak.new(digest_bits=256, data=b"\xff" + bytes.fromhex(CREATE2_DEPLOYER[2:]) + salt + hashed).hexdigest()[
            -40:
        ]
    )


def with_links(section: dict, addresses: dict[str, str]) -> bytes:
    """A build's code with each library it links at the address given, `<file>:<Library>` to address."""
    body = list(section["object"][2:])
    for file, libraries in section["linkReferences"].items():
        for library, regions in libraries.items():
            for region in regions:
                body[region["start"] * 2 : (region["start"] + 20) * 2] = addresses[f"{file}:{library}"][2:]
    return bytes.fromhex("".join(body))


def at_address(code: bytes, address: str) -> bytes:
    """A library's code holding `address` where it pushes its own."""
    return code[:1] + bytes.fromhex(address[2:]) + code[21:]


class LibraryChain:
    """Recovery's reads of a chain on which the CREATE2 deployer created libraries, each at one block.

    A construction runs the creation code given, as `eth_call` does: it returns the code of the library whose code the
    creation carries, holding `CALLED_AT` where the code pushes its own address."""

    def __init__(self, deployed: dict[str, bytes]):
        self.deployed = {address.lower(): code for address, code in deployed.items()}

    def code(self, address: str, chain: str) -> tuple[bytes | None, str]:
        return self.deployed.get(address.lower()), ""

    def deployment(self, address: str, chain: str, claimed: str) -> tuple[tuple[int, str], str]:
        return (BLOCK, DEPLOYED), ""

    def construct(self, creation: str, chain: str, block: int) -> tuple[bytes | None, str]:
        for code in self.deployed.values():
            if at_address(strip_metadata(code), "0x" + "00" * 20).hex() in creation.lower():
                return at_address(code, CALLED_AT), ""
        return None, "the constructor returned no code"


def repository_with_libraries(tmp_path, libraries: dict[str, str]) -> tuple[Path, dict[str, dict]]:
    """A repository holding `libraries`, name to source, each in `src/<name>.sol`, committed, and the artefact of each
    as the tree builds it. Its manifest is written by the test, once the libraries' addresses are known."""
    repo, scratch = repository_deploying(tmp_path, {})
    for name, source in libraries.items():
        (repo / "src" / f"{name}.sol").write_text(source)
    commit(repo, "2026-01-01T00:00:00+00:00", "the libraries")
    return repo, {name: artefact_of(repo, f"src/{name}.sol", name, scratch) for name in libraries}


def record_libraries_in(repo: Path, libraries: dict[str, str]) -> None:
    """The repository's manifest recording `libraries`, address to name, in its `libraries` section, as a deploy
    records the libraries forge linked."""
    manifest = repo / "deployments" / "mainnet" / "state.json"
    document = json.loads(manifest.read_text())
    document["libraries"] = {
        address: {"contractSource": f"src/{name}.sol", "contractType": name, "deploymentTime": DEPLOYED}
        for address, name in libraries.items()
    }
    manifest.write_text(json.dumps(document, indent=2) + "\n")


def test_a_library_created_by_the_create2_deployer_takes_its_payload_from_that_call(monkeypatch):
    # The payload is the creation code of the call whose salt and code give this address, among the block's other
    # transactions and another library's creation, and whatever case the manifest spells the address in.
    other = with_trailer(bytes.fromhex("73" + "00" * 20 + "3014" + "22" * 40))
    wanted = with_trailer(bytes.fromhex("73" + "00" * 20 + "3014" + "11" * 40))
    salt = bytes(32)
    node = Node(
        [
            transaction(0, to=UNRELATED, sent=bytes.fromhex("a9059cbb" + "00" * 64)),
            transaction(1, to=CREATE2_DEPLOYER, sent=salt + other),
            transaction(2, to=CREATE2_DEPLOYER, sent=salt + wanted),
        ]
    )
    monkeypatch.setattr(recover, "_cast", node.cast)

    assert recover._creation_payload(create2_address(salt, wanted).upper().replace("0X", "0x"), "mainnet", BLOCK) == (
        wanted,
        "",
    )


def test_a_create2_deployer_call_for_another_address_is_not_the_creation(monkeypatch):
    # The deployer created something in the block, at another address: nothing there says how this one was created.
    other = with_trailer(bytes.fromhex("73" + "00" * 20 + "3014" + "22" * 40))
    node = Node([transaction(0, to=CREATE2_DEPLOYER, sent=bytes(32) + other)])
    monkeypatch.setattr(recover, "_cast", node.cast)

    assert recover._creation_payload(ADDRESS_A, "mainnet", BLOCK) == (
        None,
        f"no transaction in block {BLOCK} created it, no call there to the CREATE2 deployer gives its address, and no"
        " BaoFactory `Deployed` event there names it",
    )


def test_the_create2_deployer_is_the_one_forge_std_declares(bao_base_dependencies):
    # The tool holds a copy of the deployer's address, because Python cannot import the Solidity constant that declares
    # it. The copy must be that constant, or no library's creation would be found.
    declaration = (bao_base_dependencies / "forge-std" / "src" / "Base.sol").read_text()
    declared = re.search(r"address internal constant CREATE2_FACTORY = (0x[0-9a-fA-F]{40});", declaration)
    assert declared, "forge-std's Base.sol declares CREATE2_FACTORY"

    assert recover.CREATE2_DEPLOYER == declared.group(1)


def test_a_library_is_recovered_with_its_own_address_explained(tmp_path, monkeypatch):
    # A library recorded in the manifest's libraries section, created by the CREATE2 deployer. Its code holds its own
    # address where the build holds zeros, and the construction holds the address the call ran at: that difference is
    # the library's own address, and nothing else differs. Its baseline links nothing and was given no arguments.
    repo, artefacts = repository_with_libraries(tmp_path, {"L1": LIBRARY_L1})
    creation = bytes.fromhex(artefacts["L1"]["bytecode"]["object"][2:])
    address = create2_address(bytes(32), creation)
    record_libraries_in(repo, {address: "L1"})

    node = Node([transaction(0, to=CREATE2_DEPLOYER, sent=bytes(32) + creation)])
    chain = LibraryChain(
        {address: at_address(bytes.fromhex(artefacts["L1"]["deployedBytecode"]["object"][2:]), address)}
    )
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, address) in record, "the library is recovered"
    baseline = record[key(1, address)]
    assert (baseline.contractType, baseline.source) == ("L1", "src/L1.sol")
    assert (baseline.libraries, baseline.constructorArguments) == ({}, "")
    assert baseline.stateFiles == ["deployments/mainnet/state.json"]


def test_a_library_holding_another_address_at_its_start_is_not_proved(tmp_path, monkeypatch, caplog):
    # Where its code pushes its own address, the code at this address holds another: not a library's code at the
    # address it is at, so the source is not proved to be what is deployed there. The screen leaves that address out,
    # as the source does not decide it; the proof compares it with the address, and names both values.
    repo, artefacts = repository_with_libraries(tmp_path, {"L1": LIBRARY_L1})
    creation = bytes.fromhex(artefacts["L1"]["bytecode"]["object"][2:])
    address = create2_address(bytes(32), creation)
    record_libraries_in(repo, {address: "L1"})

    node = Node([transaction(0, to=CREATE2_DEPLOYER, sent=bytes(32) + creation)])
    elsewhere = "0x" + "ee" * 20
    chain = LibraryChain(
        {address: at_address(bytes.fromhex(artefacts["L1"]["deployedBytecode"]["object"][2:]), elsewhere)}
    )
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert key(1, address) not in read_baselines(repo)
    printed = "\n".join(caplog.messages)
    assert f"library address at 1: deployed {'ee' * 20}, produced {'c0' * 20}" in printed, printed
    row = next(line for line in printed[printed.rindex("not recorded") :].splitlines() if address[2:12] in line.lower())
    assert "the constructor ran but did not reproduce what is deployed" in row, row


def test_a_library_linking_a_library_is_recovered_with_it_recorded(tmp_path, monkeypatch):
    # L2 links L1: L2's creation code carries L1's address, so L2's address depends on it, and L2's baseline records it.
    # Both are created by the deployer, in one block, as forge creates a run's libraries.
    repo, artefacts = repository_with_libraries(tmp_path, {"L1": LIBRARY_L1, "L2": LIBRARY_L2})
    creation_l1 = bytes.fromhex(artefacts["L1"]["bytecode"]["object"][2:])
    l1 = create2_address(bytes(32), creation_l1)
    creation_l2 = with_links(artefacts["L2"]["bytecode"], {"src/L1.sol:L1": l1})
    l2 = create2_address(bytes(32), creation_l2)
    record_libraries_in(repo, {l1: "L1", l2: "L2"})

    node = Node(
        [
            transaction(0, to=CREATE2_DEPLOYER, sent=bytes(32) + creation_l1),
            transaction(1, to=CREATE2_DEPLOYER, sent=bytes(32) + creation_l2),
        ]
    )
    chain = LibraryChain(
        {
            l1: at_address(bytes.fromhex(artefacts["L1"]["deployedBytecode"]["object"][2:]), l1),
            l2: at_address(with_links(artefacts["L2"]["deployedBytecode"], {"src/L1.sol:L1": l1}), l2),
        }
    )
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_cast", node.cast)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, l1) in record and key(1, l2) in record, "both libraries are recovered"
    assert record[key(1, l2)].libraries == {"src/L1.sol:L1": l1}
    assert record[key(1, l1)].libraries == {}


def located(name: str, recorded_path: str) -> Entry:
    """A manifest's entry for one contract on mainnet, with its name and recorded path: all that locating its source
    needs. It has no address, so a test that goes on to prove a build fails at the entry's identity."""
    return Entry(
        address=None,
        name=name,
        recorded_path=recorded_path,
        chain_id=1,
        recorded_chain_id=1,
        chain="mainnet",
        deployed_at=DEPLOYED,
        manifest="deployments/mainnet/state.json",
        section="implementations",
    )


def test_one_contract_type_is_located_once_however_many_are_deployed(tmp_path, monkeypatch):
    # Locating a source greps the whole commit, and the question it answers is (name, recorded path).
    # harbor deploys twenty-three of one type, which asked it twenty-three times per commit for the
    # same answer - twelve minutes of a thirty-three minute run. And every question waiting at a commit
    # goes to ONE `sources_at` call: the aggregators' thirteen names a commit were 578s of a run.

    asked = []

    def counting(root, commit, questions, checkouts):
        questions = list(questions)
        asked.append(sorted(questions))
        return {question: None for question in questions}

    monkeypatch.setattr(recover, "sources_at", counting)

    pending = {
        f"1/0x{index:040x}": recover._Wanted(located("Token", "src/Token.sol"), b"", 1, DEPLOYED, b"")
        for index in range(5)
    }
    pending["1/0xffff"] = recover._Wanted(located("Other", "src/Token.sol"), b"", 1, DEPLOYED, b"")

    recover._try_commit(tmp_path, "c0ffee", pending, {})

    assert asked == [[("Other", "src/Token.sol"), ("Token", "src/Token.sol")]], "one call, each question once"


def repository_with_a_dependency(tmp_path: Path, own: str, dependency: str) -> tuple[Path, str]:
    """A repository whose `src/Own.sol` is `own`, with `lib/dep` mounted, whose `Dep.sol` is `dependency`.

    `lib/zeta` is mounted beside it and sorts after it, as harbor's `lib/solady` sorts after
    `lib/bao-base`: listing a directory on the route to a source names every submodule in it, so one
    dependency alone would never show a lookup taking a sibling for the one on the route."""
    origin, sibling, repo = tmp_path / "dep-origin", tmp_path / "zeta-origin", tmp_path / "repo"
    for made in (origin, sibling, repo):
        made.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(made)], check=True, capture_output=True)
        for setting, value in (("user.email", "t@t"), ("user.name", "test")):
            subprocess.run(["git", "config", setting, value], cwd=made, check=True, capture_output=True)
    (origin / "Dep.sol").write_text(dependency)
    commit(origin, DEPLOYED, "dependency")
    (sibling / "Zeta.sol").write_text("contract Zeta {}\n")
    commit(sibling, DEPLOYED, "a sibling dependency")
    (repo / "src").mkdir()
    (repo / "src" / "Own.sol").write_text(own)
    for mounted, path in ((origin, "lib/dep"), (sibling, "lib/zeta")):
        subprocess.run(
            ["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(mounted), path],
            cwd=repo,
            check=True,
            capture_output=True,
        )
    return repo, commit(repo, DEPLOYED, "own source and its dependencies")


def exports_at(monkeypatch, recover) -> list[str]:
    """The commits a tree is exported at. The export is stubbed to fail, so nothing is built afterwards."""
    exported: list[str] = []

    def export(root, commit, tree, checkouts):
        exported.append(commit)
        raise RuntimeError("exported")

    monkeypatch.setattr(recover, "export_tree", export)
    return exported


def test_a_source_pinning_another_compiler_is_ruled_out_before_the_tree_is_exported(tmp_path, monkeypatch, caplog):
    # Code built by 0.8.30 cannot have come from a source that demands 0.8.28, and both are read from git
    # - so the commit is ruled out without the second-long export. A source in a dependency is read the
    # same way as the repository's own, at the commit the superproject records for it: harbor deploys
    # `MintableBurnableERC20_v1` from bao-base, whose pin moved from 0.8.28 to 0.8.30.
    pinned_elsewhere = "pragma solidity 0.8.28;\n"
    repo, head = repository_with_a_dependency(
        tmp_path, pinned_elsewhere + "contract Own {}\n", pinned_elsewhere + "contract Dep {}\n"
    )
    exported = exports_at(monkeypatch, recover)
    built_by_0_8_30 = with_trailer(bytes.fromhex("6080604052"))
    pending = {
        "1/0xaa": recover._Wanted(located("Own", "src/Own.sol"), built_by_0_8_30, 1, DEPLOYED, b""),
        "1/0xbb": recover._Wanted(located("Dep", "lib/dep/Dep.sol"), built_by_0_8_30, 1, DEPLOYED, b""),
    }

    caplog.set_level(log.INFO1)
    outcome = recover._try_commit(repo, head, pending, recover.checkouts_by_repository(repo))

    assert exported == [], "every candidate is ruled out, so no tree is needed"
    assert outcome == ({}, set())
    assert sorted(line for line in caplog.messages if "pins 0.8.28" in line) == [
        f"  {head[:10]}: lib/dep/Dep.sol pins 0.8.28, and the deployed code names 0.8.30",
        f"  {head[:10]}: src/Own.sol pins 0.8.28, and the deployed code names 0.8.30",
    ]


def test_a_source_in_a_dependency_pinning_the_deployed_compiler_is_built(tmp_path, monkeypatch):
    # Reading a dependency's pin rules out only what it contradicts: the source that agrees goes on to
    # the export and the build.
    repo, head = repository_with_a_dependency(
        tmp_path, "pragma solidity 0.8.28;\ncontract Own {}\n", "pragma solidity 0.8.30;\ncontract Dep {}\n"
    )
    exported = exports_at(monkeypatch, recover)
    pending = {
        "1/0xbb": recover._Wanted(
            located("Dep", "lib/dep/Dep.sol"), with_trailer(bytes.fromhex("6080604052")), 1, DEPLOYED, b""
        )
    }

    with pytest.raises(RuntimeError, match="^exported$"):
        recover._try_commit(repo, head, pending, recover.checkouts_by_repository(repo))

    assert exported == [head]


def test_one_source_is_read_once_for_its_pin_however_many_contracts_it_built(tmp_path, monkeypatch):
    # The screen runs at every commit a search reaches, and harbor's twenty-three deployments of one
    # contract type share one file - so the file is read once for all of them, not once each.
    monkeypatch.setattr(
        recover,
        "sources_at",
        lambda root, commit, questions, checkouts: {(name, path): (path, name) for name, path in questions},
    )
    read: list[str] = []

    def reading(root, commit, path, placed):
        read.append(path)
        return "pragma solidity 0.8.28;\n"

    monkeypatch.setattr(recover, "source_text", reading)
    monkeypatch.setattr(recover, "submodules_along", lambda root, commit, path, checkouts: {})
    exported = exports_at(monkeypatch, recover)
    built_by_0_8_30 = with_trailer(bytes.fromhex("6080604052"))
    pending = {
        f"1/0x{index:040x}": recover._Wanted(located("Token", "lib/dep/Token.sol"), built_by_0_8_30, 1, DEPLOYED, b"")
        for index in range(5)
    }
    pending["1/0xffff"] = recover._Wanted(located("Other", "src/Other.sol"), built_by_0_8_30, 1, DEPLOYED, b"")

    recover._try_commit(tmp_path, "c0ffee", pending, {})

    assert sorted(read) == ["lib/dep/Token.sol", "src/Other.sol"], read
    assert exported == [], "and every one of them is still ruled out by what was read"


def test_the_submodules_on_a_route_are_what_the_whole_walk_says_they_are(tmp_path):
    # The route to one file is asked of every commit a search reaches, so it is resolved level by level
    # instead of walking every submodule in the tree - and must give the same answer the walk gives for
    # that file, at no nesting, one level, and two.
    from bao_base.deployment_recovery import checkouts_by_repository, submodules_along, submodules_at

    repo, _ = repository_with_a_dependency(tmp_path, "contract Own {}\n", "contract Dep {}\n")
    inner = tmp_path / "inner-origin"
    inner.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(inner)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=inner, check=True, capture_output=True)
    (inner / "Inner.sol").write_text("contract Inner {}\n")
    commit(inner, DEPLOYED, "inner")
    dependency = repo / "lib" / "dep"
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=dependency, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(inner), "lib/inner"],
        cwd=dependency,
        check=True,
        capture_output=True,
    )
    commit(dependency, DEPLOYED, "nest inner")
    head = commit(repo, DEPLOYED, "move the dependency to its nesting commit")
    checkouts = checkouts_by_repository(repo)
    walked = submodules_at(repo, head, checkouts)

    for path, depth in (("src/Own.sol", 0), ("lib/dep/Dep.sol", 1), ("lib/dep/lib/inner/Inner.sol", 2)):
        along = submodules_along(repo, head, path, checkouts)
        assert len(along) == depth, (path, along)
        assert along == {mounted: placed for mounted, placed in walked.items() if path.startswith(f"{mounted}/")}, path
        assert all(holder is not None for _, holder in along.values()), "every level is checked out here"


def test_a_deployed_contract_naming_no_compiler_is_reported_not_guessed(tmp_path, monkeypatch, caplog):
    # A contract whose code carries no trailer names no compiler. Recovering it anyway would record a
    # compiler that merely happens to be installed here, which is the claim this record exists to stop.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "the contract")

    # Its trailer removed: the code is otherwise exactly what was built.
    from bao_base.deployment_recovery import strip_metadata

    chain = Chain({ADDRESS_A: strip_metadata(deployed_a)})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert key(1, ADDRESS_A) not in read_baselines(repo), "nothing is recorded for it"
    assert "names no compiler" in printed, "and the reason is said, not left as a silent miss"


def test_a_contract_two_manifests_disagree_about_names_both_of_them(tmp_path, monkeypatch, caplog):
    # The row has to name every manifest describing the contract, not just the one the reader kept:
    # when two disagree, the kept one is as likely to be the innocent file. Measured on the MegaETH
    # aggregators, whose row named v3-aggregators.json where the disagreement was with v4-oracles.json.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    (repo / "deployments" / "mainnet").mkdir(parents=True)
    for manifest, declared in (
        ("old.json", "A"),
        ("new.json", "Renamed"),
    ):
        (repo / "deployments" / "mainnet" / manifest).write_text(
            json.dumps(
                {
                    "network": "mainnet",
                    "chainId": 1,
                    "implementations": {
                        ADDRESS_A: {
                            "contractSource": f"src/{declared}.sol",
                            "contractType": declared,
                            "deploymentTime": DEPLOYED,
                        }
                    },
                },
                indent=2,
            )
            + "\n"
        )
    # BOTH sources exist: a path no file in the repository has ever had is rejected before the merge,
    # as a record naming another repository's file, so the two descriptions would never meet.
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "Renamed.sol").write_text(contract_source("Renamed", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "the contract, under both of its names")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    summary = printed[printed.rindex("not recorded") :]
    assert "deployments/mainnet/old.json" in summary, "the manifest the reader kept"
    assert "deployments/mainnet/new.json" in summary, "and the one it disagrees with"


# ── a screen is not a proof, so a contract stays in the search until it gets one ───────────────────
#
# The screen masks the immutables, so every tree whose only difference becomes an immutable matches it.
# `Aggregator_wBTC_USD_mainnet` screened at the commit before its deploy, where the staleness constant
# was 3600, while the chain holds 86400 — written by the commit two minutes AFTER the contract was
# created, from the dirty tree it was deployed from. A contract that leaves the search on a screen never
# reaches that commit, and is reported as though nothing in the repository built it.

STALENESS_COMMITTED = 3600
STALENESS_DEPLOYED = 86400

# Its immutable comes from a constant another file holds, so a commit can change what this contract
# builds without touching it — which is what makes two trees screen the same and prove differently.
IMMUTABLE_CONTRACT = (
    "pragma solidity 0.8.30;\n"
    'import {Staleness} from "@fixture/Staleness.sol";\n'
    "contract A {\n"
    "    uint256 public immutable staleness = Staleness.VALUE;\n"
    "}\n"
)


def staleness_library(value: int, note: str = "") -> str:
    return f"pragma solidity 0.8.30;\nlibrary Staleness {{\n    uint256 internal constant VALUE = {value};\n}}\n{note}"


def repository_with_an_immutable(tmp_path) -> tuple[Path, Path]:
    """A repository holding that contract, and nothing committed yet.

    Each test commits the trees it needs, because what separates them is which trees exist and when."""
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    (repo / "src" / "A.sol").write_text(IMMUTABLE_CONTRACT)
    return repo, scratch


def tree_with_staleness(repo: Path, scratch: Path, value: int, note: str = "") -> tuple[dict, bytes]:
    """Put `value` in the constant, build, and return the artefact with the code a deploy from here holds.

    The artefact carries zeros where the immutable goes and the constructor writes the value into every
    reference to it before returning the code, so filling them is what the chain ends up with."""
    (repo / "src" / "Staleness.sol").write_text(staleness_library(value, note))
    artefact = artefact_of(repo, "src/A.sol", "A", scratch)
    references = artefact["deployedBytecode"]["immutableReferences"]
    assert references, "the fixture contract must carry an immutable, or the screen masks nothing"
    code = bytearray(bytes.fromhex(artefact["deployedBytecode"]["object"][2:]))
    for regions in references.values():
        for region in regions:
            code[region["start"] : region["start"] + region["length"]] = value.to_bytes(region["length"], "big")
    return artefact, bytes(code)


class ImmutableChain:
    """The chain for a contract whose immutable the tree's own constant decides.

    `construct` answers per BUILD, as the real one does: it runs the creation code a candidate commit
    produced, so the value written is THAT tree's constant rather than the chain's. A creation code
    carries its runtime verbatim, metadata trailer included, and the trailer hashes the sources of the
    tree it was built in — so the build that produced a given creation code is identified by it."""

    def __init__(self, onchain: bytes, builds: list[tuple[dict, bytes]]):
        self.onchain = onchain
        self.builds = builds

    def code(self, address: str, chain: str) -> tuple[bytes | None, str]:
        return (self.onchain if address.lower() == ADDRESS_A else None), ""

    def deployment(self, address: str, chain: str, claimed: str) -> tuple[tuple[int, str], str]:
        return (100, DEPLOYED), ""

    def construct(self, creation: str, chain: str, block: int) -> tuple[bytes, str]:
        for artefact, produced in self.builds:
            if artefact["deployedBytecode"]["object"][2:].lower() in creation.lower():
                return produced, ""
        raise AssertionError("no build in this fixture produced that creation code")


def test_a_screened_candidate_that_fails_the_constructor_stays_in_the_search(tmp_path, monkeypatch):
    # The tree committed BEFORE the deploy holds 3600 where the chain holds 86400, in an immutable: it
    # screens, and cannot be the answer. The tree committed AFTER holds 86400 — the dirty tree the
    # contract was deployed from, committed later. The first screen must not end the search.
    repo, scratch = repository_with_an_immutable(tmp_path)
    committed = tree_with_staleness(repo, scratch, STALENESS_COMMITTED)
    commit(repo, "2026-01-01T00:00:00+00:00", "staleness of an hour")
    deployed = tree_with_staleness(repo, scratch, STALENESS_DEPLOYED)
    later = commit(repo, "2026-01-04T00:00:00+00:00", "staleness of a day, committed after the deploy")

    chain = ImmutableChain(deployed[1], [committed, deployed])
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, ADDRESS_A) in record, "the commit after the deploy builds what is deployed, immutable included"
    assert record[key(1, ADDRESS_A)].commit == later, "and it is that commit, not the one that only screened"


def test_a_contract_proved_after_an_unproven_screen_is_not_also_reported_unproven(tmp_path, monkeypatch, caplog):
    # A failed constructor at one commit is a step in the search, not an outcome, so a contract proved
    # at a later one appears nowhere in the closing lists.
    repo, scratch = repository_with_an_immutable(tmp_path)
    committed = tree_with_staleness(repo, scratch, STALENESS_COMMITTED)
    commit(repo, "2026-01-01T00:00:00+00:00", "staleness of an hour")
    deployed = tree_with_staleness(repo, scratch, STALENESS_DEPLOYED)
    commit(repo, "2026-01-04T00:00:00+00:00", "staleness of a day, committed after the deploy")

    chain = ImmutableChain(deployed[1], [committed, deployed])
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "1 of 1 recovered" in printed
    assert "not recorded:" not in printed, "it was recorded, so nothing is gathered as missing"
    assert "screened but NOT recorded" not in printed, "and the screen it failed on the way is not an outcome"


def test_a_contract_never_proved_names_every_commit_it_screened_at(tmp_path, monkeypatch, caplog):
    # Two commits screen and neither proves. "No candidate built what is deployed" would be untrue of a
    # contract whose code matched everywhere except an immutable, and the commits that came close are
    # what the reader needs: the next step is to look at that immutable, not to widen the search.
    repo, scratch = repository_with_an_immutable(tmp_path)
    first_build = tree_with_staleness(repo, scratch, STALENESS_COMMITTED)
    first = commit(repo, "2026-01-01T00:00:00+00:00", "staleness of an hour")
    # The same constant in a file whose bytes changed: a second distinct build, screening as the first
    # does, so there are two commits to name rather than one.
    second_build = tree_with_staleness(repo, scratch, STALENESS_COMMITTED, note="// a note added later\n")
    second = commit(repo, "2026-01-02T00:00:00+00:00", "a note in the constant's file")
    # What the chain holds was never committed, so nothing here can prove it.
    onchain = tree_with_staleness(repo, scratch, STALENESS_DEPLOYED)[1]

    chain = ImmutableChain(onchain, [first_build, second_build])
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "1 screened but NOT recorded" in printed, "the remedy is the immutable, so it keeps its own block"
    summary = printed[printed.rindex("not recorded") :]
    row = next(line for line in summary.splitlines() if ADDRESS_A in line)
    assert first[:10] in row, "the first commit that came close"
    assert second[:10] in row, "and the second, so the reader sees every one of them"
    # The reason, not a single sentence covering every way a screen can fail to prove: a constructor
    # that disagreed is a different remedy from one that was never run.
    assert "the constructor ran but did not reproduce what is deployed" in row
    assert "no candidate built" not in row, "something did build it — everywhere but an immutable"


def test_a_contract_whose_payload_is_not_this_build_is_named_rather_than_ending_the_run(tmp_path, monkeypatch, caplog):
    # The only commit screens, and the payload its creating transaction carries does not begin with the
    # bytecode that build produces - so the arguments cannot be read and nothing proves it. It leaves the run as a
    # screened contract carrying that refusal, which is a different remedy from a constructor that ran
    # and disagreed. The refusal is the LAST thing the search met, and the closing account still runs.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "A's source")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(
        recover,
        "_constructor_arguments",
        lambda payload, creation, explanations: (
            None,
            "the deployed creation payload is not what this build produces",
        ),
    )
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "1 screened but NOT recorded" in printed, "it matched a commit, so it is not an unsearched contract"
    summary = printed[printed.rindex("not recorded") :]
    row = next(line for line in summary.splitlines() if ADDRESS_A in line)
    assert "the deployed creation payload is not what this build produces" in row
    assert read_baselines(repo) == {}, "nothing was proved, so nothing is recorded"


def carrying_a_data_section(note: str) -> str:
    """A contract whose creation code carries a DATA SECTION, so its metadata trailer is NOT last.

    The event's topic is a 32-byte constant, and emitting the event TWICE while constructing is what
    makes solc hoist it into a data item read by `CODECOPY` rather than repeat a `PUSH32` - which needs
    the optimizer on, as the fixture's `foundry.toml` has it. That is the shape `BaoPauser_v1` has, and
    151 of the 956 builds measured across the four repositories.

    `note` changes the source bytes without changing the code, which makes two builds differ in their
    metadata digest and in nothing else - the only difference a rebuild of the deployed source can
    legitimately have."""
    return (
        "pragma solidity 0.8.30;\n"
        f"// {note}\n"
        "contract Twice {\n"
        "    event Moved(address indexed from, address indexed to);\n"
        "    address private owner;\n"
        "    constructor() {\n"
        "        emit Moved(address(0), msg.sender);\n"
        "        owner = msg.sender;\n"
        "        emit Moved(msg.sender, msg.sender);\n"
        "    }\n"
        "    function move(address to) external {\n"
        "        emit Moved(owner, to);\n"
        "        owner = to;\n"
        "    }\n"
        "}\n"
    )


def test_a_contract_whose_metadata_trailer_is_not_last_is_still_proved(tmp_path, monkeypatch):
    # The creation code embeds the runtime, trailer and all, and then a data item - so the trailer is
    # INTERIOR and the two builds' digests differ inside the payload rather than at its end. The rebuild
    # is the deployed source with only a comment changed, so the digest is the one and only difference,
    # and it must not stop the contract being proved.
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    # The optimizer is what puts the repeated constant in a data section, and every deployed contract
    # in the fleet is built with it on.
    (repo / "foundry.toml").write_text(
        '[profile.default]\nsrc = "src"\nlibs = []\noptimizer = true\nremappings = ["@fixture/=src/"]\n'
    )
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/Twice.sol", "contractType": "Twice", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    # What was DEPLOYED, built from a tree that is not the one committed.
    (repo / "src" / "Twice.sol").write_text(carrying_a_data_section("the tree this was deployed from"))
    deployed = artefact_of(repo, "src/Twice.sol", "Twice", scratch)
    deployed_creation = bytes.fromhex(deployed["bytecode"]["object"][2:])
    deployed_runtime = bytes.fromhex(deployed["deployedBytecode"]["object"][2:])
    assert deployed_creation.find(deployed_runtime) + len(deployed_runtime) < len(deployed_creation), (
        "the fixture must carry bytes AFTER the embedded runtime, or its trailer is last and nothing is proved"
    )
    # The only commit: the same code, one comment different, so only the metadata digest moves.
    (repo / "src" / "Twice.sol").write_text(carrying_a_data_section("the tree that is committed"))
    commit(repo, "2026-01-01T00:00:00+00:00", "Twice, with a different comment")

    chain = Chain({ADDRESS_A: deployed_runtime})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    # The real `_constructor_arguments` runs: it is what reads the payload, and the payload is the one
    # thing here only the chain knows.
    monkeypatch.setattr(recover, "_creation_payload", lambda address, chain, block: (deployed_creation, ""))
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    record = read_baselines(repo)
    assert key(1, ADDRESS_A) in record, "the digest is the only difference, and a digest never matches"
    assert record[key(1, ADDRESS_A)].constructorArguments == "", "the constructor takes nothing, so the tail is empty"


def a_repository_building(tmp_path, source: str, contract: str) -> tuple[Path, Path]:
    """A one-contract repository with the optimizer on, which is what the fleet's builds use and what
    decides whether a repeated constant becomes a data section."""
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    (repo / "foundry.toml").write_text(
        '[profile.default]\nsrc = "src"\nlibs = []\noptimizer = true\nremappings = ["@fixture/=src/"]\n'
    )
    (repo / "src" / f"{contract}.sol").write_text(source)
    return repo, scratch


def test_asking_for_the_assembly_does_not_change_the_code(tmp_path):
    # The recovery asks every build for `legacyAssembly`, and every baseline it writes claims the
    # bytecode it compared is what the source produces. An output selection that changed the output
    # would make every one of those claims about a build nobody else can reproduce.
    repo, scratch = a_repository_building(tmp_path, carrying_a_data_section("either way"), "Twice")

    plain = artefact_of(repo, "src/Twice.sol", "Twice", scratch)
    out = scratch / "with-assembly"
    compiled, said = recover._build(repo, "src/Twice.sol", out, "0.8.30")
    assert compiled, said
    asked, unusable = artefact_for(out, "src/Twice.sol", "Twice")
    assert asked is not None, unusable

    assert asked["bytecode"]["object"] == plain["bytecode"]["object"]
    assert asked["deployedBytecode"]["object"] == plain["deployedBytecode"]["object"]
    assert asked.get("legacyAssembly"), "and the build asked for it does carry the declaration"


def test_the_compiler_puts_the_metadata_inside_the_runtime_not_at_the_creation_code_s_end(tmp_path):
    # What `embedded_metadata` relies on, asserted against the compiler's own words rather than
    # assumed: the trailer belongs to the runtime sub-assembly, the creation assembly has none of its
    # own, and where the runtime ENDS is where the trailer sits. A compiler that changed any of it
    # would fail here rather than silently move what the comparison excuses.
    repo, scratch = a_repository_building(tmp_path, carrying_a_data_section("with a data section"), "Twice")
    out = scratch / "declared"
    compiled, said = recover._build(repo, "src/Twice.sol", out, "0.8.30")
    assert compiled, said
    artefact, unusable = artefact_for(out, "src/Twice.sol", "Twice")
    assert artefact is not None, unusable

    assembly = artefact["legacyAssembly"]
    assert ".auxdata" not in assembly, "the creation assembly carries no metadata of its own"
    declared = bytes.fromhex(assembly[".data"]["0"][".auxdata"])
    creation = bytes.fromhex(artefact["bytecode"]["object"][2:])
    runtime = bytes.fromhex(artefact["deployedBytecode"]["object"][2:])

    assert declared == runtime[len(strip_metadata(runtime)) :], "the declaration is the runtime's own trailer"
    assert creation.count(runtime) == 1, "the runtime is embedded verbatim, and once, so its trailer has one place"
    assert creation.find(runtime) + len(runtime) < len(creation), "and this fixture has a data section after it"
    assert strip_metadata(creation) == creation, "so stripping the creation code's END reaches nothing"


def test_a_contract_whose_creation_code_ends_in_its_trailer_is_still_proved(tmp_path, monkeypatch):
    # The other half of the fleet: 804 of the 956 builds have nothing after the embedded runtime, so
    # their trailer IS last. They were passing by accident, and must keep passing on purpose.
    repo, scratch = a_repository_building(tmp_path, contract_source("A", 1) + "// deployed from here\n", "A")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    deployed = artefact_of(repo, "src/A.sol", "A", scratch)
    deployed_creation = bytes.fromhex(deployed["bytecode"]["object"][2:])
    deployed_runtime = bytes.fromhex(deployed["deployedBytecode"]["object"][2:])
    assert deployed_creation.find(deployed_runtime) + len(deployed_runtime) == len(deployed_creation), (
        "this fixture must have NOTHING after the embedded runtime, or it is the other shape"
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1) + "// committed from here\n")
    commit(repo, "2026-01-01T00:00:00+00:00", "A, with a different comment")

    chain = Chain({ADDRESS_A: deployed_runtime})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_creation_payload", lambda address, chain, block: (deployed_creation, ""))
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert key(1, ADDRESS_A) in read_baselines(repo)


def test_a_difference_nothing_explains_names_where_it_is(tmp_path, monkeypatch, caplog):
    # A contract whose constructor deploys another carries that contract's whole creation code - its
    # own metadata trailer included - after the runtime. Nothing explains a SECOND trailer, so the
    # candidate is refused; the offset is what makes that a thing to look at rather than a mystery.
    def deploying_another(note: str) -> str:
        return (
            "pragma solidity 0.8.30;\n"
            f"// {note}\n"
            "contract Inner {\n"
            "    function value() external pure returns (uint256) {\n"
            "        return 7;\n"
            "    }\n"
            "}\n"
            "contract Outer {\n"
            "    address public inner;\n"
            "    constructor() {\n"
            "        inner = address(new Inner());\n"
            "    }\n"
            "}\n"
        )

    repo, scratch = a_repository_building(tmp_path, deploying_another("deployed from here"), "Outer")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {
                "network": "mainnet",
                "chainId": 1,
                "implementations": {
                    ADDRESS_A: {"contractSource": "src/Outer.sol", "contractType": "Outer", "deploymentTime": DEPLOYED}
                },
            },
            indent=2,
        )
        + "\n"
    )
    deployed = artefact_of(repo, "src/Outer.sol", "Outer", scratch)
    deployed_creation = bytes.fromhex(deployed["bytecode"]["object"][2:])
    deployed_runtime = bytes.fromhex(deployed["deployedBytecode"]["object"][2:])
    (repo / "src" / "Outer.sol").write_text(deploying_another("committed from here"))
    commit(repo, "2026-01-01T00:00:00+00:00", "Outer, with a different comment")

    chain = Chain({ADDRESS_A: deployed_runtime})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_creation_payload", lambda address, chain, block: (deployed_creation, ""))
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert read_baselines(repo) == {}, "a second trailer is not explained, so nothing is proved on it"
    printed = "\n".join(caplog.messages)
    assert "outside every explained region, first at " in printed, "and the reader is told where to look"


# ── nothing leaves a run without being named ──────────────────────────────────────────────────────
#
# A contract stops being a candidate at one of several stages: `review` cannot key its manifest entry,
# the chain will not answer for it, nothing in the repository builds it. Each stage narrows what the run
# works on, and the closing account has to carry every one of them - a count at the top of a long run is
# not a report, it is a number the reader has to go and explain for themselves. Measured on the
# aggregators: five entries in `megaeth/v4-oracles.json` carry `"address": ""`, and the run said
# `5 cannot be read, so cannot be recovered` without ever naming one of them.

NO_ADDRESS = "the record gives no address, so the contract cannot be identified"


def repository_of_oracles(tmp_path, oracles: dict) -> tuple[Path, Path]:
    """A repository whose manifest uses the `oracles` shape: keyed by label, with an `address` field.

    The only shape in which an entry can name no address at all - `implementations` is keyed BY address,
    so the gap cannot arise there - and the shape the aggregators' own placeholders are written in."""
    repo, scratch = tmp_path / "repo", tmp_path / "scratch"
    (repo / "src").mkdir(parents=True)
    scratch.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, capture_output=True)
    for setting, value in (("user.email", "t@t"), ("user.name", "test")):
        subprocess.run(["git", "config", setting, value], cwd=repo, check=True, capture_output=True)
    (repo / "foundry.toml").write_text('[profile.default]\nsrc = "src"\nlibs = []\nremappings = ["@fixture/=src/"]\n')
    manifest = repo / "deployments" / "mainnet" / "state.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        json.dumps(
            {"schemaVersion": 1, "network": "mainnet", "chainId": 1, "deploymentTime": DEPLOYED, "oracles": oracles},
            indent=2,
        )
        + "\n"
    )
    return repo, scratch


def test_an_entry_with_no_address_is_named_in_the_closing_list(tmp_path, monkeypatch, caplog):
    # An entry review cannot key never reaches the search, so no later stage can report it - and it is
    # the one row whose identity cannot be an address, because not having one is what it is.
    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"},
            "P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"},
        },
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "Placeholder.sol").write_text(contract_source("Placeholder", 2))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "both sources")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert key(1, ADDRESS_A) in read_baselines(repo), "the keyable one is recovered as usual"
    summary = printed[printed.rindex("not recorded") :]
    row = next(line for line in summary.splitlines() if "Placeholder" in line)
    assert "deployments/mainnet/state.json" in row, "the file a human has to edit"
    assert "src/Placeholder.sol" in row, "and what identifies it, since it has no address to be named by"
    assert NO_ADDRESS in row, "with the reason review already wrote, not a count"


def test_the_described_total_accounts_for_every_entry_the_manifests_hold(tmp_path, monkeypatch, caplog):
    # "manifests describe N" was recorded + unrecovered, leaving the unkeyable ones outside the
    # arithmetic: 83 described where the files held 88. A total that excludes what it could not read
    # cannot be reconciled against anything, which is how five entries stayed invisible.
    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"},
            "P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"},
        },
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "Placeholder.sol").write_text(contract_source("Placeholder", 2))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "both sources")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "manifests describe 2 deployed contracts" in printed, "both entries, including the unkeyable one"
    assert "1 that cannot be identified" in printed, "counted INSIDE the total it belongs to"


def test_a_drop_removes_the_contract_and_records_its_reason_in_one_call():
    # The shared call exists so that leaving the run and being accounted for cannot happen separately;
    # it also serves the stages BEFORE the search, where the key was never in the working set at all.
    from bao_base.deployment_baselines import drop
    from bao_base.deployment_records import Entry, Problem

    def entry_for(address: str | None) -> Entry:
        return Entry(
            address=address,
            name="A",
            recorded_path="src/A.sol",
            chain_id=1,
            recorded_chain_id=1,
            chain="mainnet",
            deployed_at=DEPLOYED,
            manifest="deployments/mainnet/state.json",
            section="oracles",
        )

    held, never_held = entry_for(ADDRESS_A), entry_for(None)
    pending = {key(1, ADDRESS_A): "the chain facts"}
    account: list[Problem] = []

    drop(pending, account, key(1, ADDRESS_A), held, "nothing built it")
    assert pending == {}, "out of the working set"
    assert [(problem.entry, problem.reason) for problem in account] == [(held, "nothing built it")]

    drop(pending, account, "deployments/mainnet/state.json:src/A.sol", never_held, NO_ADDRESS)
    assert [problem.reason for problem in account] == ["nothing built it", NO_ADDRESS], "a key the set never held"


def test_every_drop_reason_reaches_the_summary_from_every_stage(tmp_path, monkeypatch, caplog):
    # Three contracts leaving at three different stages - unkeyable, unreadable on chain, built by
    # nothing - and one closing list holding all three. The stages are independent code paths, and a
    # reader should not have to know which one applied to find out what happened.
    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"},
            "B_USD": {"name": "B/USD", "address": ADDRESS_B, "contractPath": "src/B.sol:B"},
            "C_USD": {"name": "C/USD", "address": ADDRESS_C, "contractPath": "src/C.sol:C"},
        },
    )
    for name, value in (("Placeholder", 1), ("B", 2), ("C", 3)):
        (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    deployed_c = runtime(repo, "src/C.sol", "C", scratch).replace(b"\x60\x03", b"\x60\x09")
    commit(repo, "2026-01-01T00:00:00+00:00", "every source")

    # B's code cannot be read, which in a real run is an RPC that will not answer for it.
    chain = Chain({ADDRESS_C: deployed_c})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "3 not recorded:" in printed, "every stage's casualties under one heading"
    summary = printed[printed.rindex("not recorded") :]
    assert NO_ADDRESS in summary, "the entry review could not key"
    # The chain ANSWERED here, and what it said is that nothing is deployed - which is a finding
    # about the address, not about the RPC. "unreadable" claimed the opposite.
    assert "nothing is deployed at that address" in summary, "the one with no code on the chain"
    assert "no candidate built what is deployed" in summary, "and the one nothing built"


def test_the_entries_that_cannot_be_read_are_named_when_there_is_nothing_to_recover(tmp_path, monkeypatch, caplog):
    # The state a finished repository is in: every keyable contract already has a baseline, so the run
    # exits before the search - and that early exit is the one path on which nothing at all would be
    # said about the entries review could not key. The aggregators sat here, reporting five as a count.
    repo, scratch = repository_of_oracles(
        tmp_path,
        {"P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"}},
    )
    (repo / "src" / "Placeholder.sol").write_text(contract_source("Placeholder", 2))
    commit(repo, "2026-01-01T00:00:00+00:00", "the source")

    chain = Chain({})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert "1 not recorded:" in printed, "said even when there was nothing to search for"
    assert NO_ADDRESS in printed, "with the reason, which is the whole point of naming it"


# ── every count has rows, including the two the record itself raises ───────────────────────────────
#
# Two conditions are about the manifests and the record rather than about recovery: an address two
# manifests describe differently, and a baseline no state file names. `verify-audit` names both;
# this run reduced them to counts at the top. Such a baseline IS recorded, so it does not belong among the
# contracts with no baseline - it gets its own listing, and so does a disagreement. A run that writes drops
# it, and names it there.

ADDRESS_GHOST = "0x" + "ee" * 20


def named_in_the_state_file(repo: Path, name: str, address: str) -> None:
    """The fixtures' one state file given an entry for the contract `name` at `address`, as its deploy writes one,
    so a baseline recorded for it is one a state file names. Not committed."""
    state_file = repo / "deployments" / "mainnet" / "state.json"
    document = json.loads(state_file.read_text())
    document["oracles"][address] = {"name": f"{name}/USD", "address": address, "contractPath": f"src/{name}.sol:{name}"}
    state_file.write_text(json.dumps(document, indent=2) + "\n")


def removed_from_the_state_file(repo: Path, address: str) -> None:
    """The fixtures' one state file without its entry for the contract at `address`. The file stays. Not committed."""
    state_file = repo / "deployments" / "mainnet" / "state.json"
    document = json.loads(state_file.read_text())
    document["oracles"] = {name: entry for name, entry in document["oracles"].items() if entry["address"] != address}
    state_file.write_text(json.dumps(document, indent=2) + "\n")


def orphan_baseline(address: str, name: str):
    """A baseline for an address no manifest mentions: what deleting a manifest entry leaves behind."""
    from bao_base.deployment_baselines import Baseline

    return Baseline(
        chainId=1,
        chain="mainnet",
        address=address,
        contractType=name,
        source=f"src/{name}.sol",
        stateFiles=["deployments/mainnet/state.json"],
        commit="a" * 40,
        commitTimestamp=DEPLOYED,
        deployBlock=100,
        deployTimestamp=DEPLOYED,
        creationBytecodeKeccak256="b" * 64,
        compiler="0.8.30+commit.73712a01",
        settings={},
        sources={},
        submodules={},
        libraries={},
        constructorArguments="",
    )


def test_a_baseline_no_state_file_names_is_named_in_the_summary(tmp_path, monkeypatch, caplog):
    # harbor dropped eleven manifest entries in one commit, leaving eleven baselines nothing claimed and
    # nothing saying what built the contracts still on chain. A count cannot be acted on: the reader
    # needs the address and the name to know which entry was deleted. A run that only reports lists each.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch = repository_of_oracles(
        tmp_path, {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "the source")
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_GHOST, "Ghost")))

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo)

    printed = "\n".join(caplog.messages)
    assert "1 recorded but no state file names them:" in printed, printed
    assert ADDRESS_GHOST in printed.lower(), "the baseline is named, not counted"
    assert "Ghost" in printed, "with the contract it records, which is what says which entry went"
    assert key(1, ADDRESS_GHOST) in read_baselines(repo), "a run that only reports drops nothing"


def test_every_count_in_the_head_line_has_rows_at_the_end(tmp_path, monkeypatch, caplog):
    # The rule itself, over one run holding all three: an entry review cannot key, an address two
    # manifests describe differently, and a baseline no state file names, which the run drops. Nothing may
    # be counted that is not also listed, whichever stage or side of the record it came from.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"},
            "P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"},
        },
    )
    for name, value in (("A", 1), ("Placeholder", 2)):
        (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    # The file moved, and an older manifest still describes A where it was - both paths real in history,
    # which is the situation behind eleven of the aggregators' addresses.
    (repo / "src" / "moved").mkdir()
    (repo / "src" / "moved" / "A.sol").write_text(contract_source("A", 1))
    (repo / "deployments" / "mainnet" / "older.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "network": "mainnet",
                "chainId": 1,
                "deploymentTime": DEPLOYED,
                "oracles": {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/moved/A.sol:A"}},
            },
            indent=2,
        )
        + "\n"
    )
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "two descriptions of A, and a placeholder")
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_GHOST, "Ghost")))

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    printed = "\n".join(caplog.messages)
    assert NO_ADDRESS in printed, "the entry that cannot be keyed"
    assert "src/moved/A.sol" in printed, "the disagreement, naming what each manifest says"
    assert "Ghost" in printed, "and the baseline no state file names"


# ── tier 2: rebuild what the record claims and compare the hash ────────────────────────────────────
#
# `creationBytecodeKeccak256` is the field that carries the chain proof forward, and nothing has ever
# read it. Checking it means rebuilding - minutes, not milliseconds - so it is asked for explicitly,
# where the per-build check settles for the inputs being unchanged. It selects over the RECORD, unlike
# `--only`, which filters the backlog and so cannot name a contract that already has a baseline.


def recorded_baseline(repo: Path, scratch: Path, commit: str, digest: str):
    """A baseline for A at `commit`, claiming `digest` as the hash of its creation bytecode."""
    from bao_base.deployment_baselines import Baseline

    return Baseline(
        chainId=1,
        chain="mainnet",
        address=ADDRESS_A,
        contractType="A",
        source="src/A.sol",
        stateFiles=["deployments/mainnet/state.json"],
        commit=commit,
        commitTimestamp=DEPLOYED,
        deployBlock=100,
        deployTimestamp=DEPLOYED,
        creationBytecodeKeccak256=digest,
        compiler="0.8.30+commit.73712a01",
        settings={},
        sources={},
        submodules={},
        libraries={},
        constructorArguments="",
    )


def a_recorded_repository(tmp_path):
    """A repository with A committed and nothing else, plus the creation hash a rebuild of it gives."""
    repo, scratch = repository_of_oracles(
        tmp_path, {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    creation = artefact_of(repo, "src/A.sol", "A", scratch)["bytecode"]["object"]
    head = commit(repo, "2026-01-01T00:00:00+00:00", "the source")
    return repo, scratch, head, bytes.fromhex(creation[2:])


def test_a_rebuild_that_reproduces_the_recorded_hash_passes(tmp_path, monkeypatch, caplog):
    # The ordinary case: the commit still builds what the record says it built, so the proof the chain
    # gave once still holds without asking the chain again.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch, head, creation = a_recorded_repository(tmp_path)
    write_baselines(repo, add({}, recorded_baseline(repo, scratch, head, recover._keccak256(creation))))
    monkeypatch.chdir(repo)

    assert recover.run(repo, reprove=True) == 0

    printed = "\n".join(caplog.messages)
    assert "1 rebuilt" in printed, "it says what it did, so a silent pass cannot be mistaken for a skip"


def test_a_rebuild_that_does_not_reproduce_the_recorded_hash_is_reported(tmp_path, monkeypatch, caplog):
    # The failure the field exists to catch: the inputs still resolve, and what they build is not what
    # was deployed. Nothing else in the system would notice - the screen and the constructor proof ran
    # once, at recovery, and their verdict lives on in this hash alone.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch, head, _ = a_recorded_repository(tmp_path)
    write_baselines(repo, add({}, recorded_baseline(repo, scratch, head, "f" * 64)))
    monkeypatch.chdir(repo)

    assert recover.run(repo, reprove=True) != 0, "a record that no longer rebuilds is a failure, not a note"

    printed = "\n".join(caplog.messages)
    assert ADDRESS_A in printed.lower()
    assert "does not rebuild" in printed


def test_the_rebuild_is_not_run_unless_asked(tmp_path, monkeypatch, caplog):
    # The per-build path stays cheap. A plain run says nothing about the hash, however wrong it is -
    # rebuilding eighty-three baselines is minutes, which is why the inputs check exists instead.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch, head, _ = a_recorded_repository(tmp_path)
    write_baselines(repo, add({}, recorded_baseline(repo, scratch, head, "f" * 64)))
    monkeypatch.chdir(repo)

    assert recover.run(repo) == 0

    printed = "\n".join(caplog.messages)
    assert "rebuilt" not in printed and "does not rebuild" not in printed


def test_a_selector_that_names_nothing_still_reports_what_is_wrong(tmp_path, monkeypatch, caplog):
    # `--only` filters the BACKLOG, so once a contract is recorded the selector matches nothing - and
    # that path returned before the listings, reporting less than the same run would without a selector.
    # A focused question is no reason to stop saying what is wrong: the head-line still counts the
    # entries that cannot be identified, and a count with no rows is what this section exists to remove.
    from bao_base.deployment_baselines import add, write_baselines

    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"},
            "P_USD": {"name": "P/USD", "address": "", "contractPath": "src/Placeholder.sol:Placeholder"},
        },
    )
    for name, value in (("A", 1), ("Placeholder", 2)):
        (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    commit(repo, "2026-01-01T00:00:00+00:00", "both sources")
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_A, "A")))

    chain = Chain({})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    assert recover.run(repo, only=f"mainnet/{ADDRESS_A}") == 1, "a selector naming nothing is still a mistyped argument"

    printed = "\n".join(caplog.messages)
    assert NO_ADDRESS in printed, "and the run still says what it knows is wrong"


def two_recorded_baselines(tmp_path, recover):
    """A and B committed and recorded, where A's recorded hash is right and B's is not."""
    from dataclasses import replace

    from bao_base.deployment_baselines import add

    repo, scratch = repository_of_oracles(
        tmp_path,
        {
            "A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"},
            "B_USD": {"name": "B/USD", "address": ADDRESS_B, "contractPath": "src/B.sol:B"},
        },
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    creation = artefact_of(repo, "src/A.sol", "A", scratch)["bytecode"]["object"]
    head = commit(repo, "2026-01-01T00:00:00+00:00", "both sources")
    sound = recorded_baseline(repo, scratch, head, recover._keccak256(bytes.fromhex(creation[2:])))
    broken = replace(sound, address=ADDRESS_B, contractType="B", source="src/B.sol", creationBytecodeKeccak256="f" * 64)
    return repo, add(add({}, sound), broken)


def test_only_chooses_which_baseline_is_reproved(tmp_path, monkeypatch, caplog):
    # The same selector, over the other set. `--only` narrows what is SEARCHED when recovering and what
    # is REBUILT when re-proving, which is one idea either way - and re-proving eighty-three baselines
    # to ask about one is the cost that makes a selector worth having.
    from bao_base.deployment_baselines import write_baselines

    repo, baselines = two_recorded_baselines(tmp_path, recover)
    write_baselines(repo, baselines)
    monkeypatch.chdir(repo)

    assert recover.run(repo, reprove=True, only=f"mainnet/{ADDRESS_A}") == 0, (
        "the one asked about rebuilds to what it records"
    )

    printed = "\n".join(caplog.messages)
    assert "1 rebuilt" in printed, "one, not both — the broken one was not asked about"


def test_a_selector_naming_no_recorded_baseline_is_refused(tmp_path, monkeypatch, caplog):
    # A mistyped selector reads exactly like a clean run otherwise. The message differs from the
    # recovery one because the set does: there, a contract is missing from the backlog; here, from the
    # record.
    from bao_base.deployment_baselines import write_baselines

    repo, baselines = two_recorded_baselines(tmp_path, recover)
    write_baselines(repo, baselines)
    monkeypatch.chdir(repo)

    assert recover.run(repo, reprove=True, only="mainnet/0x" + "de" * 20) == 1

    printed = "\n".join(caplog.messages)
    assert "no recorded baseline is" in printed, "named for the set it was looked for in"


# ── which state file a baseline came from ──────────────────────────────────────────────────────────
#
# Recovery knows it and throws it away: the entry it recovered from carries every manifest describing
# the address. Recorded, it gives provenance - and more usefully makes COVERAGE computable, since "is
# every contract this state file records now recorded" stops being a hand classification. It also
# derives the deploy tag's name, `deployments/<chain>/<file>.json` becoming `deploy/<chain>/<file>`.


def test_a_baseline_records_the_state_file_it_came_from(tmp_path, monkeypatch):
    repo, scratch = repository_of_oracles(
        tmp_path, {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "the source")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert read_baselines(repo)[key(1, ADDRESS_A)].stateFiles == ["deployments/mainnet/state.json"]


def test_a_contract_two_manifests_describe_records_both_state_files(tmp_path, monkeypatch):
    # 44 of the aggregators' addresses are in two manifests. Recording one of them would be the same
    # arbitrary pick the merge refuses to make elsewhere - and the wrong one would send a reader, or a
    # coverage check, to the file that does not claim it.
    repo, scratch = repository_of_oracles(
        tmp_path, {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    (repo / "deployments" / "mainnet" / "older.json").write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "network": "mainnet",
                "chainId": 1,
                "deploymentTime": DEPLOYED,
                "oracles": {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}},
            },
            indent=2,
        )
        + "\n"
    )
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    commit(repo, "2026-01-01T00:00:00+00:00", "two manifests, one contract")

    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)

    recover.run(repo, write=True)

    assert read_baselines(repo)[key(1, ADDRESS_A)].stateFiles == [
        "deployments/mainnet/older.json",
        "deployments/mainnet/state.json",
    ]


# ── regeneration the tool owns ─────────────────────────────────────────────────────────────────────
#
# Recovery skips what is already recorded, so a wrong entry can only be corrected by deleting the file
# and running again - a manual deletion, which is the one operation the record's history should never
# need. `--regenerate` derives from the state files WITHOUT reading the existing record, and with
# `--write` replaces it; without, it reports every difference and touches nothing, which is a check CI
# can run because it cannot lose anything.


def a_repository_recording(tmp_path, existing, committed="2026-01-01T00:00:00+00:00"):
    """A repo where A is recoverable at HEAD, committed at `committed`, with `existing` already written as
    its record. The fake chain deploys A at DEPLOYED, so the default commit comes before the deploy."""
    repo, scratch = repository_of_oracles(
        tmp_path, {"A_USD": {"name": "A/USD", "address": ADDRESS_A, "contractPath": "src/A.sol:A"}}
    )
    (repo / "src" / "A.sol").write_text(contract_source("A", 1))
    deployed_a = runtime(repo, "src/A.sol", "A", scratch)
    head = commit(repo, committed, "the source")
    with_origin(repo)
    (repo / "deployed.json").write_text(existing)
    labelled(repo)
    return repo, deployed_a, head


def driven(recover, monkeypatch, repo, deployed_a):
    chain = Chain({ADDRESS_A: deployed_a})
    monkeypatch.setattr(recover, "_deployed_code", chain.code)
    monkeypatch.setattr(recover, "_deployment", chain.deployment)
    monkeypatch.setattr(recover, "_construct", chain.construct)
    monkeypatch.setattr(recover, "_constructor_arguments", no_constructor_arguments)
    monkeypatch.setattr(recover, "_creation_payload", created_by_its_own_transaction)
    monkeypatch.chdir(repo)


def test_regeneration_replaces_a_baseline_the_existing_record_holds_wrongly(tmp_path, monkeypatch):
    # The reason this exists: an ordinary run sees the address as recorded and leaves the wrong commit
    # standing. Correcting it by hand is the edit the record refuses to sanction.
    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, "{}")
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_A, "A")))
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, regenerate=True, write=True) == 0

    assert read_baselines(repo)[key(1, ADDRESS_A)].commit == head, "the tool corrected it, not a human"


def test_regeneration_never_reads_the_existing_record(tmp_path, monkeypatch):
    # Output depends only on the state files. Proved with a record that cannot be READ at all - the
    # state a mandatory new field leaves every existing record in, and precisely when regeneration is
    # the remedy: a mode that had to parse the old file first could not rescue it.
    repo, deployed_a, head = a_repository_recording(
        tmp_path, '{"schemaVersion": 1, "baselines": {"1/0x": {"chain": "mainnet"}}}\n'
    )
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, regenerate=True, write=True) == 0, (
        "an unreadable record is what this replaces, not something it trips over"
    )

    assert read_baselines(repo)[key(1, ADDRESS_A)].commit == head


def test_verify_reports_a_record_regeneration_would_change(tmp_path, monkeypatch, caplog):
    # The check half: regenerate in memory, say what differs, write nothing. A hand-edited record that
    # is internally consistent passes every other check in the system - this is what catches it.
    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, "{}")
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_A, "A")))
    before = (repo / "deployed.json").read_text()
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, regenerate=True) == 1, "a record regeneration would change is a failure, not a note"

    printed = "\n".join(caplog.messages)
    assert "regeneration would change" in printed
    assert ADDRESS_A in printed.lower() and head[:10] in printed, "the address, and what it should say"
    assert (repo / "deployed.json").read_text() == before, "the check writes nothing"


def test_verify_says_an_unreadable_record_would_be_replaced(tmp_path, monkeypatch, caplog):
    # Asked as a question rather than performed as an action. A record that cannot be read is the case
    # this mode exists to repair, so the check must not trip over one - and "would regeneration change
    # this" has an obvious answer for it: entirely. Without this the `except` path ships untested, and
    # an exception tuple is only evaluated when something raises, so a missing name there stays green.
    repo, deployed_a, head = a_repository_recording(
        tmp_path, '{"schemaVersion": 1, "baselines": {"1/0x": {"chain": "mainnet"}}}\n'
    )
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, regenerate=True) == 1, "a record that cannot be read is a failure, and a repairable one"

    printed = "\n".join(caplog.messages)
    assert "cannot be read" in printed and "would replace it" in printed
    assert (repo / "deployed.json").read_text().startswith('{"schemaVersion": 1'), "the check writes nothing"


# ── the tags: taken by `--pull`, made and corrected by `--write`, published by `--push` ──────────────
#
# A tag keeps a recorded commit reachable once the branch holding it moves on, and only a tag origin
# holds does that for every other clone and for CI. Each switch changes one side, as git's fetch, commit
# and push do. `--pull` takes origin's copy of each deployment tag. `--write` makes the tags the record
# derives and corrects any that differ from what it derives, on this computer only, where they can be
# checked. `--push` publishes them once the record they derive from is committed, and changes nothing
# here. It pushes only names the record derives, and only for a commit origin already holds, so nothing
# else leaves this clone with them. When origin holds something this clone should take first, it pushes
# nothing and says to pull.


def refs_in(repo: Path) -> tuple[str, str]:
    """Every ref this clone holds, with its object, and the FETCH_HEAD a fetch writes: what a run that
    changes nothing here leaves exactly as it found."""
    fetch_head = repo / ".git" / "FETCH_HEAD"
    listed = git_out(repo, "for-each-ref", "--format=%(refname) %(objectname)")
    return listed, fetch_head.read_text() if fetch_head.exists() else ""


def deployment_tag(when: str = DEPLOYED) -> str:
    """The tag the fixtures' one state file derives for a deploy beginning at `when`. The fake chain deploys
    every contract at DEPLOYED."""
    return f"deploy/mainnet/state@{when.replace(':', '-')}"


def temporary_tag(commit: str) -> str:
    """The temporary tag that keeps `commit` until a deployment tag is on it."""
    return f"deploy-pending/{commit}"


def recorded_and_committed(recover, repo: Path) -> int:
    """`--write`, then the record committed, as a developer does before `--push`. Returns `--write`'s
    exit status."""
    status = recover.run(repo, write=True)
    commit(repo, "2026-01-04T00:00:00+00:00", "the record")
    return status


def refusing_tags(origin: Path, refs: str = "refs/tags/*") -> Path:
    """A pre-receive hook in `origin` that refuses a push carrying any ref `refs` matches - every tag unless
    told otherwise - as a tag protection rule would."""
    hook = origin / "hooks" / "pre-receive"
    hook.write_text(
        "#!/bin/sh\nwhile read old new ref; do\n"
        f'  case "$ref" in {refs}) echo "tags are protected" >&2; exit 1;; esac\n'
        "done\n"
    )
    hook.chmod(0o755)
    return hook


def refusing_branches(origin: Path) -> Path:
    """An update hook in `origin` that refuses every branch and nothing else, as a branch protection rule does.
    It runs once per ref, so a push that is not atomic still lands the tags beside a refused branch."""
    hook = origin / "hooks" / "update"
    hook.write_text('#!/bin/sh\ncase "$1" in refs/heads/*) echo "branches are protected" >&2; exit 1;; esac\n')
    hook.chmod(0o755)
    return hook


def logging_pushes(origin: Path) -> Path:
    """A post-receive hook in `origin` that logs each push it takes: a line `push`, then one line per ref the push
    changed, `<old> <new> <ref>`. Returns the log's path."""
    log = origin / "pushes.log"
    hook = origin / "hooks" / "post-receive"
    hook.write_text(f'#!/bin/sh\necho push >> "{log}"\ncat >> "{log}"\n')
    hook.chmod(0o755)
    return log


def with_submodule(repo: Path) -> Path:
    """`repo` given a submodule at `lib/dep`, added and not committed, cloned from a bare origin of its own,
    `dep.git` beside `repo`, which holds its one commit. Returns the submodule's folder."""
    dep_origin, seed = repo.parent / "dep.git", repo.parent / "dep-seed"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(dep_origin)], check=True, capture_output=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True, capture_output=True)
    (seed / "README.md").write_text("a dependency\n")
    for arguments in (["add", "-A"], ["commit", "-qm", "the dependency"], ["push", "-q", str(dep_origin), "main"]):
        subprocess.run(["git", *arguments], cwd=seed, check=True, capture_output=True)
    subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(dep_origin), "lib/dep"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    return repo / "lib" / "dep"


def deployed_from_here(repo: Path, name: str, address: str, value: int, deployed: str) -> str:
    """A deploy of `name` at `address` beginning at `deployed`, built from a commit made here on the current
    branch, with its entry in the state file, recorded and labelled. Returns that commit: origin does not hold
    it until the branch is pushed."""
    from dataclasses import replace

    from bao_base.deployment_baselines import add, write_baselines

    # The source the baseline names, so the review reads it at that commit as it would any other.
    (repo / "src" / f"{name}.sol").write_text(contract_source(name, value))
    named_in_the_state_file(repo, name, address)
    for arguments in (
        ["add", f"src/{name}.sol", "deployments/mainnet/state.json"],
        ["commit", "-q", "-m", f"{name}, only on this computer"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    made = git_out(repo, "rev-parse", "HEAD")
    built = replace(orphan_baseline(address, name), commit=made, deployTimestamp=deployed)
    write_baselines(repo, add(read_baselines(repo), built))
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"{deployment_tag(deployed)}" = "{name}, deployed from this computer"\n')
    return made


def test_write_makes_the_tags_and_pushes_none(tmp_path, monkeypatch):
    # The repair CREATES them, rather than printing a checklist of `git tag` lines for a reader to
    # retype - the names are derived from the record, so nothing about them needed a human. On this
    # computer only, so they can be checked before anything is published.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    at_head = subprocess.run(
        ["git", "tag", "--points-at", head], cwd=repo, capture_output=True, text=True
    ).stdout.split()
    assert at_head == [deployment_tag()], "derived from the state file that claimed it"
    assert tags_in(repo)[deployment_tag()][1] == "tag", "annotated"
    assert tags_in(origin) == {}, "and nothing is published"


def test_write_names_the_next_steps(tmp_path, monkeypatch, printed):
    # What is left is the developer's: check, commit the record, then publish. `--write` cannot know what
    # origin holds, so it leaves the branch to `--push`, which asks origin: it takes the branch with a tag
    # only the branch holds, and says when `git push` is still to do.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    said = "\n".join(printed)
    assert "commit" in said and "yarn verify-audit --push" in said, said
    assert "git push" not in said, said


def test_push_pushes_the_tags_write_made(tmp_path, monkeypatch):
    # A tag only this clone holds keeps the commit for nobody else, and CI checks out only what origin has.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    made = tags_in(repo)[tag]

    assert recover.publish(repo) == 0

    assert tags_in(origin)[tag] == made, "the tag `--write` made, the very object"


def test_push_refuses_while_the_record_has_changes(tmp_path, monkeypatch, printed):
    # The tags derive from the record, so they are published only from a record that is committed - the
    # one the developer checked. Untracked counts as a change.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}
    said = "\n".join(printed)
    assert "not committed" in said and "yarn verify-audit --push" in said, said


def test_push_refuses_while_a_change_is_staged(tmp_path, monkeypatch, printed):
    # The push sends commits, so a change staged and not committed would be left behind without a word. So
    # nothing goes, and the run names the path.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    with (repo / "src" / "A.sol").open("a") as source:
        source.write("// staged, not committed\n")
    subprocess.run(["git", "add", "src/A.sol"], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any(line.strip() == "src/A.sol" for line in printed), printed
    assert any("not committed" in line and "nothing was pushed" in line for line in printed), printed


def test_push_refuses_while_a_file_has_changes_not_staged(tmp_path, monkeypatch, printed):
    # A change not staged is left behind by the push just the same: `git add` is the only difference.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    with (repo / "src" / "A.sol").open("a") as source:
        source.write("// changed, not staged\n")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any(line.strip() == "src/A.sol" for line in printed), printed


def test_push_refuses_while_a_new_file_is_not_tracked(tmp_path, monkeypatch, printed):
    # A new file not added is a commit's worth of work the push leaves behind, and CI fails on its absence.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any(line.strip() == "src/B.sol" for line in printed), printed


def test_push_ignores_a_file_git_ignores(tmp_path, monkeypatch):
    # The rule is what `git status` shows, so a file under an ignored folder, such as a run's log, stops nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    (repo / ".gitignore").write_text("tmp/\n")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    (repo / "tmp").mkdir()
    (repo / "tmp" / "run.log").write_text("a log\n")

    assert recover.publish(repo) == 0

    assert deployment_tag() in tags_in(origin)
    assert git_out(origin, "rev-parse", "refs/heads/main") == git_out(repo, "rev-parse", "main")


def test_push_refuses_while_a_submodule_moved_without_a_commit(tmp_path, monkeypatch, printed):
    # The case that found this: a dependency's new commit, pushed to its own origin, staged here and not
    # committed. The push would leave the pointer behind, so nothing goes, and the run names the submodule.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    dependency = with_submodule(repo)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    for arguments in (
        ["commit", "-q", "--allow-empty", "-m", "the dependency moves"],
        ["push", "-q", "origin", "HEAD:main"],
    ):
        subprocess.run(["git", *arguments], cwd=dependency, check=True, capture_output=True)
    subprocess.run(["git", "add", "lib/dep"], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any(line.strip() == "lib/dep" for line in printed), printed


def test_push_refuses_while_a_submodule_holds_changes_not_committed(tmp_path, monkeypatch, printed):
    # A file changed inside a submodule: `--push` would run, and the push would publish, a dependency's code
    # that no commit holds. `git status` reports it, so nothing goes.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    dependency = with_submodule(repo)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    (dependency / "README.md").write_text("changed in the dependency, not committed there\n")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any(line.strip() == "lib/dep" for line in printed), printed


def test_push_refuses_a_submodule_commit_its_origin_lacks(tmp_path, monkeypatch, printed):
    # A commit points the submodule at a commit only this computer holds, so CI could not fetch it. git's own
    # check stops the push before it reaches origin, and the run gives git's words, which name the submodule.
    # With that commit pushed to the submodule's origin, the push goes.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    dependency = with_submodule(repo)
    subprocess.run(
        ["git", "commit", "-q", "--allow-empty", "-m", "only on this computer"],
        cwd=dependency,
        check=True,
        capture_output=True,
    )
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "rev-parse", "refs/heads/main") == head, "nothing goes"
    assert any("git stopped the push" in line for line in printed), printed
    assert any(line.strip() == "lib/dep" for line in printed), printed

    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], cwd=dependency, check=True, capture_output=True)
    assert recover.publish(repo) == 0
    assert deployment_tag() in tags_in(origin)


def test_a_correct_tag_is_neither_rewritten_nor_pushed_again(tmp_path, monkeypatch, printed):
    # Tagging is incremental, like the record: a second run rewrites nothing and sends nothing. Otherwise
    # every run would replace a tag that other clones have already fetched.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    recorded_and_committed(recover, repo)
    recover.publish(repo)
    here, there = tags_in(repo), tags_in(origin)

    printed.clear()
    assert recover.run(repo, write=True) == 0
    assert recover.publish(repo) == 0

    assert tags_in(repo) == here and tags_in(origin) == there, "the same objects, here and on origin"
    said = "\n".join(printed)
    assert not any(word in said for word in ("created", "corrected", "pushed")), said


def test_write_corrects_an_unpushed_lightweight_tag_and_logs_it(tmp_path, monkeypatch, printed):
    # A lightweight tag carries no message, so `git tag -n` shows the commit's subject as if it were one.
    # Six of harbor's eight tags were made that way and never pushed.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    subprocess.run(["git", "tag", tag, head], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert tags_in(repo)[tag][1] == "tag", "annotated now"
    assert git_out(repo, "rev-parse", f"{tag}^{{commit}}") == head, "on the same commit"
    assert any(tag in line and "lightweight" in line for line in printed), printed
    commit(repo, "2026-01-04T00:00:00+00:00", "the record")
    assert recover.publish(repo) == 0
    assert tags_in(origin)[tag] == tags_in(repo)[tag], "and `--push` publishes the correction"


def test_push_replaces_a_published_lightweight_tag_and_logs_it(tmp_path, monkeypatch, printed):
    # Thirteen were pushed that way, by bao-base and the aggregators. Correcting one is a forced push of
    # that tag alone, and the log says origin's copy was replaced: every clone holding it is affected.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    for arguments in (["tag", tag, head], ["push", "-q", "origin", f"refs/tags/{tag}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert tags_in(origin)[tag][1] == "commit", "`--write` corrected it here and left origin's copy alone"

    printed.clear()
    assert recover.publish(repo) == 0

    assert tags_in(origin)[tag][1] == "tag", "origin's copy is annotated now"
    assert tags_in(origin)[tag] == tags_in(repo)[tag]
    assert any("replaced 1 tag(s) on origin" in line for line in printed), printed
    assert any(tag in line and "it was lightweight" in line for line in printed), printed


def test_push_replaces_origins_copy_after_a_label_change(tmp_path, monkeypatch, printed):
    # A label changed and committed, and `--write` corrected the tag here. This clone held origin's copy
    # before the correction, so `--push` reads it, finds it is not what the record derives, and replaces
    # it. No `--pull` is needed.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    published = tags_in(origin)[tag]
    labelled(repo, "A, relabelled")
    commit(repo, "2026-01-05T00:00:00+00:00", "the label")
    assert recover.run(repo, write=True) == 0

    printed.clear()
    assert recover.publish(repo) == 0

    assert tags_in(origin)[tag] == tags_in(repo)[tag] != published
    assert any(tag in line and "its message was not the derived one" in line for line in printed), printed


def test_push_fails_for_a_tag_wrong_here(tmp_path, monkeypatch, printed):
    # A label changed and committed, and `--write` not run: this clone's tag and origin's are one object,
    # and it does not say what the record derives. `--push` makes no tag, so it names the tag, says to run
    # `--write`, and changes nothing, here or on origin.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    labelled(repo, "A, relabelled")
    commit(repo, "2026-01-05T00:00:00+00:00", "the label")
    here, there = tags_in(repo)[tag], tags_in(origin)[tag]

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(repo)[tag] == here and tags_in(origin)[tag] == there
    assert any(tag in line and "its message was not the derived one" in line for line in printed), printed
    assert any("yarn verify-audit --write" in line for line in printed), printed


def test_push_moves_only_origins_branch_here(tmp_path, monkeypatch):
    # `--push` changes origin. Here it replaces origin's lightweight copy of the tag, deletes a replaced tag on
    # origin, and pushes the branch. The one ref it changes here is `origin/main`, which git's push moves to
    # where origin's branch now is. Every other ref here, and the FETCH_HEAD a fetch writes, is as it was.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    stale = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (
        ["tag", tag, head],
        ["tag", stale, head],
        ["push", "-q", "origin", f"refs/tags/{tag}", f"refs/tags/{stale}"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    refs, fetch_head = refs_in(repo)
    tip = git_out(repo, "rev-parse", "main")
    moved = refs.replace(f"refs/remotes/origin/main {head}", f"refs/remotes/origin/main {tip}")
    assert moved != refs, "origin/main is at the commit origin held before the push"

    assert recover.publish(repo) == 0

    assert refs_in(repo) == (moved, fetch_head)
    assert tags_in(origin)[tag] == tags_in(repo)[tag] and stale not in tags_in(origin)


def test_write_corrects_a_tag_whose_message_is_not_the_derived_one(tmp_path, monkeypatch, printed):
    # Annotated and on the right commit, but saying something else: `git tag -n` misleads just the same.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    tag = deployment_tag()
    subprocess.run(["git", "tag", "-a", tag, "-m", "something else", head], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    message = git_out(repo, "tag", "-n99", "-l", tag)
    assert "Recorded-in: deployed.json" in message and "something else" not in message, message
    assert any(tag in line and "message" in line for line in printed), printed


def test_write_moves_a_derived_tag_on_the_wrong_commit(tmp_path, monkeypatch, printed):
    # The name carries the commit, so a tag of that name on any other commit cannot be right for anything.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "a later commit"], cwd=repo, check=True)
    later = git_out(repo, "rev-parse", "HEAD")
    subprocess.run(["git", "tag", tag, later], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert git_out(repo, "rev-parse", f"{tag}^{{commit}}") == head
    assert any(tag in line and later[:10] in line for line in printed), printed
    commit(repo, "2026-01-04T00:00:00+00:00", "the record")
    assert recover.publish(repo) == 0
    assert git_out(origin, "rev-parse", f"{tag}^{{commit}}") == head


def test_push_fails_for_a_correct_copy_origin_holds_as_another_object(tmp_path, monkeypatch, printed):
    # Another clone corrected it already, and this one still holds the old lightweight tag. `--write`
    # corrects it here without looking at origin, as another object. Origin's is right too, and taking it
    # would change this clone, which `--push` does not do: it fails and says to pull, as git's push does
    # when origin holds what this clone lacks. Pulled, the two are one object, and `--push` passes.
    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = first.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, first, deployed_a)
    assert recorded_and_committed(recover, first) == 0
    assert recover.publish(first) == 0
    # Cloned after the first's push, which carried the record and the labels: `--write` here changes no file.
    second = clone_of(origin, tmp_path / "second")
    subprocess.run(["git", "tag", "-f", tag, head], cwd=second, check=True, capture_output=True)
    driven(recover, monkeypatch, second, deployed_a)
    # The second clone's own identity, so the tag it makes is another object: the suite names one identity
    # for every repository, and two clones would otherwise make the very same tag.
    with monkeypatch.context() as other:
        other.setenv("GIT_COMMITTER_NAME", "a second clone")
        assert recover.run(second, write=True) == 0
    own = tags_in(second)[tag]
    assert own != tags_in(origin)[tag], "`--write` made its own correction here"

    printed.clear()
    assert recover.publish(second) == 1

    assert tags_in(origin)[tag] == tags_in(first)[tag], "origin's copy stays"
    assert tags_in(second)[tag] == own, "and so does this clone's"
    assert any(tag in line and "what the record derives" in line for line in printed), printed
    assert any("yarn verify-audit --pull" in line for line in printed), printed

    assert recover.pull(second) == 0
    assert tags_in(second)[tag] == tags_in(origin)[tag]
    assert recover.publish(second) == 0


def test_push_fails_for_an_origin_copy_this_clone_never_held(tmp_path, monkeypatch, printed):
    # Another clone pushed the tag after this one was cloned, so origin's copy is an object this clone has
    # never held and cannot read. Like git's "fetch first", nothing is pushed until it is pulled.
    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = first.parent / "origin.git", deployment_tag()
    second = clone_of(origin, tmp_path / "second")
    driven(recover, monkeypatch, first, deployed_a)
    assert recorded_and_committed(recover, first) == 0
    assert recover.publish(first) == 0
    # The second clone takes origin's main, with the record and the label, and not the tag.
    subprocess.run(["git", "pull", "-q", "--no-tags"], cwd=second, check=True, capture_output=True)
    driven(recover, monkeypatch, second, deployed_a)
    # The second clone's own identity, so the tag it makes is another object than the first's.
    with monkeypatch.context() as other:
        other.setenv("GIT_COMMITTER_NAME", "a second clone")
        assert recover.run(second, write=True) == 0
    own = tags_in(second)[tag]

    printed.clear()
    assert recover.publish(second) == 1

    assert tags_in(origin)[tag] == tags_in(first)[tag] and tags_in(second)[tag] == own, "nothing changed"
    assert any(tag in line and "never held" in line for line in printed), printed
    assert any("yarn verify-audit --pull" in line for line in printed), printed


def test_pull_takes_origins_copy_of_a_deployment_tag(tmp_path, monkeypatch, printed):
    # `--pull` is origin to this clone: origin's copy of a deployment tag replaces the one held here, and the
    # run names it. It does not judge the copy against the record; `--write` does.
    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = first.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, first, deployed_a)
    assert recorded_and_committed(recover, first) == 0
    assert recover.publish(first) == 0
    second = clone_of(origin, tmp_path / "second")
    subprocess.run(["git", "tag", "-f", tag, head], cwd=second, check=True, capture_output=True)

    printed.clear()
    assert recover.pull(second) == 0

    assert tags_in(second)[tag] == tags_in(origin)[tag]
    assert any(tag in line and "replaced this clone's" in line for line in printed), printed


def test_pull_keeps_a_tag_only_this_clone_holds(tmp_path, monkeypatch):
    # A tag `--write` made and nobody pushed is not origin's to take away: `--pull` leaves it as it was.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    tag = deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    made = tags_in(repo)[tag]

    assert recover.pull(repo) == 0

    assert tags_in(repo)[tag] == made


def test_a_pull_that_cannot_reach_origin_fails_and_says_why(tmp_path, monkeypatch, printed):
    # Nothing to take is not the same as origin out of reach: the run fails, in git's words.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    origin.rename(origin.with_name("away.git"))

    assert recover.pull(repo) == 1

    said = "\n".join(printed)
    assert str(origin) in said, "with git's own words, which say where it looked"
    assert printed[-1].strip() == "origin could not be fetched, so this run fails", printed[-1]


def test_a_published_tag_does_not_stand_in_for_a_deployment_tag(tmp_path, monkeypatch):
    # Every deploy gets its deployment tag, so the deployment tags list in deploy order, each dated as its
    # deploy. A release tag on the same commit is someone's own, and is left as it is.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    for arguments in (["tag", "-a", "v1.2.3", "-m", "a release", head], ["push", "-q", "origin", "refs/tags/v1.2.3"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    release = tags_in(origin)["v1.2.3"]
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    assert tags_in(origin)[deployment_tag()][1] == "tag", "the deployment tag is made and pushed"
    assert tags_in(origin)["v1.2.3"] == release, "and the release tag is unchanged"


def test_write_corrects_a_lightweight_tag_on_a_commit_a_published_tag_also_names(tmp_path, monkeypatch):
    # The published tag means no deployment tag needs creating. One that exists is still made right,
    # and the other tag is not touched.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    for arguments in (
        ["tag", "-a", "v1.2.3", "-m", "a release", head],
        ["push", "-q", "origin", "refs/tags/v1.2.3"],
        ["tag", tag, head],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    release = tags_in(origin)["v1.2.3"]
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    assert tags_in(origin)[tag][1] == "tag"
    assert tags_in(origin)["v1.2.3"] == release


def test_push_never_pushes_a_tag_it_does_not_derive(tmp_path, monkeypatch):
    # An annotated tag on the branch is exactly what `push.followTags` would send. `--push` names what it
    # pushes, so a tag that has nothing to do with deployments stays where it was made.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "tag", "-a", "release-note", "-m", "mine", head], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    assert deployment_tag() in tags_in(origin)
    assert "release-note" not in tags_in(origin)


def test_push_fails_for_a_commit_origin_does_not_hold(tmp_path, monkeypatch, printed):
    # Pushing a tag carries its commit to origin, which would publish work nobody pushed. B's commit is on a
    # branch origin does not hold, and not the current one, so nothing goes: not A's tag, whose commit origin
    # holds, nor the branch. The run names the branch to push, and fails.
    from dataclasses import replace

    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=repo, check=True, capture_output=True)
    # The source the second baseline names, so the review reads it at that commit as it would any other.
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    for arguments in (["add", "src/B.sol"], ["commit", "-q", "-m", "only on this computer"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    unpushed = git_out(repo, "rev-parse", "HEAD")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    # B's own deploy, a day before A's, so its tag is a name of its own.
    deployed_b = "2026-01-02T00:00:00Z"
    named_in_the_state_file(repo, "B", ADDRESS_B)
    write_baselines(
        repo, add({}, replace(orphan_baseline(ADDRESS_B, "B"), commit=unpushed, deployTimestamp=deployed_b))
    )
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"{deployment_tag(deployed_b)}" = "B, built on a branch only this computer has"\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "not even the tag whose commit origin holds"
    assert git_out(origin, "rev-parse", "refs/heads/main") == head, "nor the branch"
    held = subprocess.run(["git", "cat-file", "-e", f"{unpushed}^{{commit}}"], cwd=origin, capture_output=True)
    assert held.returncode != 0, "and the commit stayed on this computer"
    said = "\n".join(printed)
    assert unpushed[:10] in said and "side" in said, said


def test_push_fails_for_a_commit_on_an_origin_branch_not_held_here(tmp_path, monkeypatch, printed):
    # Origin's branch reaches the tag's commit, but its tip is a commit another clone pushed and this one
    # has not fetched, so only a fetch could show that origin holds it. `--push` fetches nothing: it pushes
    # nothing and says to pull. Pulled, it pushes the tag.
    from dataclasses import replace

    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "checkout", "-q", "-b", "side"], cwd=repo, check=True, capture_output=True)
    (repo / "src" / "B.sol").write_text(contract_source("B", 2))
    for arguments in (
        ["add", "src/B.sol"],
        ["commit", "-q", "-m", "B, on a side branch"],
        ["push", "-q", "origin", "side"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    on_side = git_out(repo, "rev-parse", "HEAD")
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True, capture_output=True)
    other = clone_of(origin, tmp_path / "other")
    for arguments in (
        ["checkout", "-q", "side"],
        ["commit", "-q", "--allow-empty", "-m", "another clone's work on side"],
        ["push", "-q", "origin", "side"],
    ):
        subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)
    deployed_b = "2026-01-02T00:00:00Z"
    named_in_the_state_file(repo, "B", ADDRESS_B)
    write_baselines(repo, add({}, replace(orphan_baseline(ADDRESS_B, "B"), commit=on_side, deployTimestamp=deployed_b)))
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"{deployment_tag(deployed_b)}" = "B, built on a side branch"\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "nothing is pushed"
    assert any(deployment_tag(deployed_b) in line and on_side[:10] in line for line in printed), printed
    assert any("yarn verify-audit --pull" in line for line in printed), printed

    assert recover.pull(repo) == 0
    assert recover.publish(repo) == 0
    assert deployment_tag(deployed_b) in tags_in(origin)


def test_push_takes_the_branch_with_tags_only_it_holds(tmp_path, monkeypatch, printed):
    # Deploys made from commits on main that are not pushed: the tags' commits are only on this clone's main. A
    # tag alone would publish its commit, and the branch alone would reach a CI that lacks the tags its record
    # derives. So `--push` sends them together, in one push, as `git push` would send the branch.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    deployed_from_here(repo, "B", ADDRESS_B, 2, "2026-01-02T00:00:00Z")
    deployed_from_here(repo, "C", ADDRESS_C, 3, "2026-01-02T12:00:00Z")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    tip = git_out(repo, "rev-parse", "main")

    printed.clear()
    assert recover.publish(repo) == 0

    assert len(tags_in(repo)) == 3 and tags_in(origin) == tags_in(repo), "every tag, the very objects made here"
    assert git_out(origin, "rev-parse", "refs/heads/main") == tip, "and the branch, at this clone's tip"
    assert git_out(repo, "rev-parse", "refs/remotes/origin/main") == tip, "which moves origin/main, as git push does"
    said = "\n".join(printed)
    assert any("main" in line and "pushed" in line for line in printed), said
    assert "git push" not in said, "nothing is left to push"


def test_a_refused_branch_takes_no_tag_with_it(tmp_path, monkeypatch, printed):
    # The branch and its tags land together or not at all. Origin refuses the branch alone, as a protection
    # rule does, so not even the tag whose commit origin already held is pushed: CI would check out a branch
    # whose tags were half there. The run names the branch with git's reason.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    refusing_branches(origin)
    deployed_from_here(repo, "B", ADDRESS_B, 2, "2026-01-02T00:00:00Z")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert len(tags_in(repo)) == 2

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "no tag, not even the one whose commit origin held"
    assert git_out(origin, "rev-parse", "refs/heads/main") == head, "and origin's branch stays where it was"
    assert any("main" in line and "hook declined" in line for line in printed), printed


def test_push_sets_a_branch_that_tracks_nothing_to_track_origins(tmp_path, monkeypatch, printed):
    # A branch made here tracks nothing, so an editor still offers to publish it after `--push` sent it. As
    # `git push -u` does, and git's `push.autoSetupRemote`, the push that sends it sets it to track origin's.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    subprocess.run(["git", "checkout", "-q", "-b", "release"], cwd=repo, check=True, capture_output=True)
    deployed_from_here(repo, "B", ADDRESS_B, 2, "2026-01-02T00:00:00Z")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert git_out(repo, "rev-parse", "--abbrev-ref", "release@{upstream}") == "", "it tracks nothing yet"

    printed.clear()
    assert recover.publish(repo) == 0

    assert git_out(repo, "rev-parse", "--abbrev-ref", "release@{upstream}") == "origin/release"
    assert any(line.strip() == "release now tracks origin/release" for line in printed), printed


def test_push_sets_the_upstream_when_origin_holds_everything_else(tmp_path, monkeypatch, printed):
    # The branch is on origin with the temporary tags of its deployed commits, pushed without `-u`, as `--push`
    # left one before it set upstreams. Nothing else is to send, and the push still runs, to set the upstream:
    # the run is not "nothing to push".
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    subprocess.run(["git", "checkout", "-q", "-b", "release"], cwd=repo, check=True, capture_output=True)
    deployed_from_here(repo, "B", ADDRESS_B, 2, "2026-01-02T00:00:00Z")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(
        ["git", "push", "-q", "origin", "release", "refs/tags/deploy-pending/*:refs/tags/deploy-pending/*"],
        cwd=repo,
        check=True,
        capture_output=True,
    )

    printed.clear()
    assert recover.publish(repo) == 0

    assert git_out(repo, "rev-parse", "--abbrev-ref", "release@{upstream}") == "origin/release"
    assert printed[-1].strip() == "release now tracks origin/release", printed


def test_push_leaves_an_upstream_it_finds(tmp_path, monkeypatch):
    # A branch that already tracks something keeps it: that choice is the person's, and `--set-upstream` would
    # replace it. The push still sends the branch to origin's branch of the same name.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(
        ["git", "checkout", "-q", "-b", "release", "--track", "origin/main"], cwd=repo, check=True, capture_output=True
    )
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    assert git_out(repo, "rev-parse", "--abbrev-ref", "release@{upstream}") == "origin/main", "its upstream stays"
    assert git_out(origin, "rev-parse", "refs/heads/release") == git_out(repo, "rev-parse", "release")


def test_push_pushes_the_branch_with_the_tags(tmp_path, monkeypatch, printed):
    # The tag's commit is on origin, and the record's commit is not. `--push` sends the branch with the tag,
    # so the deploy's steps end with it: no `git push` is left to do.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    tip = git_out(repo, "rev-parse", "main")

    printed.clear()
    assert recover.publish(repo) == 0

    assert deployment_tag() in tags_in(origin) and tags_in(origin) == tags_in(repo)
    assert git_out(origin, "rev-parse", "refs/heads/main") == tip, "and the branch, at this clone's tip"
    said = "\n".join(printed)
    assert "git push" not in said, said


def test_push_sends_the_branch_tags_and_deletions_in_one_push(tmp_path, monkeypatch):
    # Origin holds the tag under the naming by commit, which the tag the record now derives replaces. One push
    # creates the new tag, deletes the old one and moves the branch: origin never holds the deploy under two
    # names, nor the branch without its tag.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    stale = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (["tag", stale, head], ["push", "-q", "origin", f"refs/tags/{stale}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    log = logging_pushes(origin)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted(["refs/heads/main", f"refs/tags/{deployment_tag()}", f"refs/tags/{stale}"]), changed


def test_nothing_to_push_says_so(tmp_path, monkeypatch, printed):
    # Origin holds the branch at this clone's tip, and every tag as this clone does: a second `--push` sends
    # nothing, says so, and passes.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    there = git_out(origin, "for-each-ref", "--format=%(refname) %(objectname)")

    printed.clear()
    assert recover.publish(repo) == 0

    assert git_out(origin, "for-each-ref", "--format=%(refname) %(objectname)") == there
    closing = printed[-1].strip()
    assert closing == "nothing to push: origin holds main and every tag the record derives, as this clone does", closing


def test_nothing_goes_while_a_tag_is_not_what_the_record_derives(tmp_path, monkeypatch, printed):
    # B's commit is on origin, so B's tag could go alone. A's tag is not here, and making it is `--write`'s.
    # So nothing goes, not B's tag, nor the branch, and the run says to run `--write`.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    deployed_from_here(repo, "B", ADDRESS_B, 2, "2026-01-02T00:00:00Z")
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)
    on_origin = git_out(repo, "rev-parse", "main")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "tag", "-d", tag], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "not B's tag, whose commit origin holds"
    assert git_out(origin, "rev-parse", "refs/heads/main") == on_origin, "nor the branch"
    assert any(tag in line and "it is not here" in line for line in printed), printed
    assert any("yarn verify-audit --write" in line for line in printed), printed


def test_nothing_goes_while_a_label_is_in_error(tmp_path, monkeypatch, printed):
    # A label naming no tag the record derives is an error the person corrects. A's tag and its label are
    # sound, and still nothing goes until it is corrected.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    stray = "deploy/mainnet/state@1999-01-01T00-00-00Z"
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"{stray}" = "a deploy the record does not hold"\n')
    commit(repo, "2026-01-05T00:00:00+00:00", "a label for no tag")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "not A's tag, whose label is sound"
    assert git_out(origin, "rev-parse", "refs/heads/main") == head, "nor the branch"
    assert any(stray in line for line in printed), printed


def test_nothing_goes_while_origins_branch_has_commits_this_clone_lacks(tmp_path, monkeypatch, printed):
    # Another clone pushed to `main` since this one last fetched, so the record here may be behind origin's,
    # and git would refuse the branch. Nothing goes, and the run says to pull. Pulled, it all goes.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    other = clone_of(origin, tmp_path / "other")
    for arguments in (
        ["commit", "-q", "--allow-empty", "-m", "another clone's work"],
        ["push", "-q", "origin", "HEAD"],
    ):
        subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)
    theirs = git_out(other, "rev-parse", "HEAD")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "not the tag, whose commit origin holds"
    assert git_out(origin, "rev-parse", "refs/heads/main") == theirs, "and origin's branch is the other clone's"
    assert any("main" in line and theirs[:10] in line for line in printed), printed
    assert any("git pull" in line for line in printed), printed

    # While this clone's main did not contain origin's, `--write` made no tag. Pulled, it makes it.
    subprocess.run(["git", "pull", "-q", "--no-rebase", "--no-edit"], cwd=repo, check=True, capture_output=True)
    assert recover.run(repo, write=True) == 0
    assert recover.publish(repo) == 0
    assert deployment_tag() in tags_in(origin)
    assert git_out(origin, "rev-parse", "refs/heads/main") == git_out(repo, "rev-parse", "main")


def test_a_branch_origin_moves_during_the_push_takes_nothing_with_it(tmp_path, monkeypatch, printed):
    # Another clone pushes to `main` between this run's look at origin and its push. The tag's lease still
    # holds, and the branch is never forced: origin refuses the branch, in git's words, and the tag does not
    # land without it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    other = clone_of(origin, tmp_path / "other")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    def another_clone_pushes_main():
        for arguments in (
            ["commit", "-q", "--allow-empty", "-m", "another clone's work"],
            ["push", "-q", "origin", "HEAD"],
        ):
            subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)

    racing(recover, monkeypatch, another_clone_pushes_main)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "the tag does not land without the branch"
    assert git_out(origin, "rev-parse", "refs/heads/main") == git_out(other, "rev-parse", "HEAD")
    assert any("main" in line and "rejected" in line for line in printed), printed


def test_a_push_that_cannot_reach_origin_pushes_nothing_and_says_why(tmp_path, monkeypatch, printed):
    # Origin's copy decides whether a tag needs sending and what it replaces, so nothing is pushed blind.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    away = origin.rename(origin.with_name("away.git"))

    printed.clear()
    assert recover.publish(repo) == 1

    said = "\n".join(printed)
    assert "could not ask origin" in said, said
    assert str(origin) in said, "with git's own words, which say where it looked"
    assert printed[-1].strip() == "origin could not be asked, so this run fails", printed[-1]
    away.rename(origin)
    assert tags_in(origin) == {}


def test_a_tag_origin_refuses_is_named_and_the_push_fails(tmp_path, monkeypatch, printed):
    # A tag protection rule, or anything else origin refuses: the push cannot finish, so it names each
    # tag left unpushed with git's reason, and fails.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    refusing_tags(origin)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert deployment_tag() not in tags_in(origin)
    assert git_out(origin, "rev-parse", "refs/heads/main") == head, "nor the branch"
    assert any(deployment_tag() in line and "declined" in line for line in printed), printed


def test_push_pushes_a_tag_it_finds_unpushed(tmp_path, monkeypatch):
    # A push that failed leaves the tag here. The next `--push` pushes that very tag rather than
    # making another.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    hook = refusing_tags(origin)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 1
    made = tags_in(repo)[tag]
    hook.unlink()

    assert recover.publish(repo) == 0

    assert tags_in(origin)[tag] == made


def test_the_tag_is_annotated_with_what_it_preserves(tmp_path, monkeypatch):
    # A lightweight tag has no message, and `git tag -n` then prints the COMMIT's subject instead -
    # which says nothing about why the tag exists while looking exactly like an annotation that does.
    # The tool's lines are git trailers, so git itself reads each one back by its key.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)

    recover.run(repo, write=True)

    kind = subprocess.run(
        ["git", "cat-file", "-t", deployment_tag()], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    assert kind == "tag", "an annotated tag is an object; a lightweight one is only a ref"

    def trailer(name: str) -> str:
        return git_out(
            repo, "for-each-ref", f"--format=%(trailers:key={name},valueonly)", f"refs/tags/{deployment_tag()}"
        )

    block = next(iter(json.loads((repo / "deployed.json").read_text())["baselines"].values()))["deployBlock"]
    assert trailer("Deployed-in") == f"block {block}"
    assert trailer("Committed") == "before the deploy"
    assert trailer("Recorded-in") == "deployed.json"


def test_the_tag_takes_its_deploys_date(tmp_path, monkeypatch):
    # Dated as its deploy's first block, a deployment tag says when the deploy ran, and lists in deploy
    # order with `git tag --sort=creatordate`.
    from datetime import datetime

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    dated = git_out(repo, "for-each-ref", "--format=%(taggerdate:iso-strict)", f"refs/tags/{deployment_tag()}")
    assert datetime.fromisoformat(dated) == datetime.fromisoformat(DEPLOYED), "the block's time, the fake chain's"


def test_write_corrects_a_tag_whose_date_is_not_its_deploys(tmp_path, monkeypatch, printed):
    # The right commit and the right message, but dated the day it was made, so it no longer says when the
    # deploy ran. The date alone makes it not correct.
    from datetime import datetime

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    tag = deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    message = git_out(repo, "for-each-ref", "--format=%(contents)", f"refs/tags/{tag}")
    subprocess.run(["git", "tag", "-a", "-f", tag, "-m", message, head], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    dated = git_out(repo, "for-each-ref", "--format=%(taggerdate:iso-strict)", f"refs/tags/{tag}")
    assert datetime.fromisoformat(dated) == datetime.fromisoformat(DEPLOYED)
    assert any(tag in line and "date" in line for line in printed), printed


def test_a_tag_for_a_deploy_from_uncommitted_changes_says_so(tmp_path, monkeypatch):
    # The source committed two days after the deploy: no commit before it builds what is deployed, so the
    # search's second pass finds this one, and the tag says what that means.
    repo, deployed_a, head = a_repository_recording(
        tmp_path, '{"schemaVersion": 1, "baselines": {}}\n', committed="2026-01-05T00:00:00+00:00"
    )
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    message = git_out(repo, "for-each-ref", "--format=%(contents)", f"refs/tags/{deployment_tag()}")
    assert "Committed: after the deploy, which ran from changes not yet committed" in message, message


# ── labels: a title and any further lines per tag, in deployed-labels.toml, written by a person ──────
#
# A tag's label says what was deployed, and only a person knows that. `--write` adds an empty entry for each
# tag that has none and fails, so the person writes the labels; the next `--write` makes the tags with them.
# A label is written as a git message is: a first line that `git tag -n` and GitHub show as the title, then
# a blank line and the body. No line is longer than 72 characters, so GitHub shows each one whole.


def test_write_adds_an_empty_label_for_each_tag_and_fails(tmp_path, monkeypatch, printed):
    # The first run of a recovery: the tag's name is only known now, so its entry is added for the person
    # to fill in. The chain work is kept; the tag waits for its label. The report describes the file as the
    # run leaves it, so it does not say an entry is absent that the person then finds there.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").unlink()
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    written = (repo / "deployed-labels.toml").read_text()
    assert written.startswith("#"), "a header says what the file is"
    assert f'"{deployment_tag()}" = ""\n' in written
    assert key(1, ADDRESS_A) in read_baselines(repo), "the record is written"
    assert tags_in(repo) == {}, "and no tag is made without its label"
    assert any(deployment_tag() in line and "its label is empty" in line for line in printed), printed
    assert any("added an empty entry" in line for line in printed), printed


def test_write_says_what_each_tag_it_adds_an_empty_label_for_deployed(tmp_path, monkeypatch, printed):
    # The person filling in the entry has only a time, in the tag's name. So under the tag the run says what the
    # record and the history hold of its deploy: its blocks, its contracts by type, and the commit that added its
    # first contract to the state file, with that commit's subject.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").unlink()
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    tag_line = f"  {deployment_tag()}: its label is empty"
    assert tag_line in printed, printed
    at = printed.index(tag_line)
    assert printed[at + 1 : at + 4] == [
        "    deployed in block 100",
        "    covering 1 contract(s): 1 A",
        f"    its first contract was added to deployments/mainnet/state.json by {head[:10]}: the source",
    ], printed


def test_write_with_the_labels_written_makes_the_tags(tmp_path, monkeypatch):
    # The label leads the tag's message, so it is what `git tag -n` shows.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    labelled(repo, "A, as the oracle for A/USD")
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    tag = deployment_tag()
    assert (
        git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}")
        == "A, as the oracle for A/USD"
    )
    assert "Recorded-in: deployed.json" in git_out(
        repo, "for-each-ref", "--format=%(contents:body)", f"refs/tags/{tag}"
    )


def test_a_label_of_several_lines_makes_the_tag(tmp_path, monkeypatch):
    # The first line is the title `git tag -n` shows; the lines after the blank one are the tag's body, above
    # the tool's trailers.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").write_text(
        f'"{deployment_tag()}" = """\nA, as the oracle for A/USD\n\nfirst line of the body\nsecond line of the body\n"""\n'
    )
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    tag = deployment_tag()
    assert git_out(repo, "tag", "-n1", "-l", tag).split(None, 1)[1] == "A, as the oracle for A/USD"
    body = git_out(repo, "for-each-ref", "--format=%(contents:body)", f"refs/tags/{tag}")
    assert body.startswith("first line of the body\nsecond line of the body\n\nDeployed-in: "), body


def test_lines_of_72_characters_make_the_tag(tmp_path, monkeypatch):
    # 72 characters is the longest line GitHub shows whole, in the title and in the body alike.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    title, body = "t" * 72, "b" * 72
    (repo / "deployed-labels.toml").write_text(f'"{deployment_tag()}" = """\n{title}\n\n{body}"""\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{deployment_tag()}") == title


@pytest.mark.parametrize(
    ("label", "number"), [("t" * 73 + "\n\nbody", 1), ("title\n\nbody\n" + "b" * 73, 4)], ids=["title", "body"]
)
def test_a_line_longer_than_72_characters_is_an_error(tmp_path, monkeypatch, printed, label, number):
    # GitHub cuts a longer title with "…" and carries the rest into the body, which is what made the first
    # labels hard to read; a body line is held to the same width.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").write_text(f'"{deployment_tag()}" = """\n{label}"""\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    said = [line for line in printed if deployment_tag() in line]
    assert any(f"line {number} is 73 characters, over 72" in line for line in said), printed
    assert tags_in(repo) == {}


def test_write_keeps_every_line_of_the_labels_file(tmp_path, monkeypatch):
    # The file is the person's: what they wrote, comments and layout included, is never rewritten. The new entry
    # goes at the end.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    theirs = "# Our deployments, in our words.\n\n# (the next one is still to come)\n"
    (repo / "deployed-labels.toml").write_text(theirs)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    written = (repo / "deployed-labels.toml").read_text()
    assert written.startswith(theirs), written
    assert written.endswith(f'"{deployment_tag()}" = ""\n'), written


@pytest.mark.parametrize("label", ["", "   "])
def test_an_empty_label_is_an_error(tmp_path, monkeypatch, printed, label):
    # An entry with no words in it labels nothing, and would put a blank line at the head of the tag.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    labelled(repo, label)
    before = (repo / "deployed-labels.toml").read_text()
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert any(deployment_tag() in line and "empty" in line for line in printed), printed
    assert tags_in(repo) == {}
    assert (repo / "deployed-labels.toml").read_text() == before, "an entry that exists is not added again"


def test_a_second_line_that_is_not_blank_is_an_error(tmp_path, monkeypatch, printed):
    # Git takes every line before the first blank one as the title, while `git tag -n` shows only the first,
    # so the two would disagree.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").write_text(f'"{deployment_tag()}" = """first line\nsecond line"""\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert any(deployment_tag() in line and "second line is not blank" in line for line in printed), printed
    assert tags_in(repo) == {}


def test_a_carriage_return_in_a_label_is_an_error(tmp_path, monkeypatch, printed):
    # TOML turns the line endings inside a multi-line string into line feeds, so a carriage return is an
    # escape someone wrote, and a terminal showing `git tag -n` would print over the line with it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    labelled(repo, "first\\rsecond")
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert any(deployment_tag() in line and "carriage return" in line for line in printed), printed
    assert tags_in(repo) == {}


def test_a_body_line_starting_with_a_hash_is_kept(tmp_path, monkeypatch, printed):
    # Git's default clean-up drops a line starting with `#` as a comment. The tag would then never be the one
    # the record derives, and every `--write` would rewrite it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").write_text(f'"{deployment_tag()}" = """\nthe deploy\n\n#12 fixed by it"""\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0

    printed.clear()
    assert recover.run(repo, write=True) == 0

    body = git_out(repo, "for-each-ref", "--format=%(contents:body)", f"refs/tags/{deployment_tag()}")
    assert body.startswith("#12 fixed by it\n"), body
    assert not any("corrected" in line for line in printed), printed


def test_a_label_naming_no_derived_tag_is_an_error_and_is_kept(tmp_path, monkeypatch, printed):
    # A misspelt or stale entry would otherwise label nothing, and nobody would know. It is reported, and
    # left for the person to fix, since the file is theirs.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    stray = "deploy/mainnet/state@0000000000"
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"{stray}" = "a deploy this record does not hold"\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert any(stray in line and "names no tag" in line for line in printed), printed
    assert stray in (repo / "deployed-labels.toml").read_text()


def test_a_changed_label_corrects_the_tag(tmp_path, monkeypatch, printed):
    # A label edited after its tag was made makes the tag not correct, so the next `--write` rewrites it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    tag = deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    labelled(repo, "A, relabelled")

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}") == "A, relabelled"
    assert any(tag in line and "message" in line for line in printed), printed


def test_push_refuses_while_the_labels_have_changes(tmp_path, monkeypatch, printed):
    # The labels are part of what a tag says, so like the record they are published only once committed.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    labelled(repo, "A, relabelled and not committed")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}
    said = "\n".join(printed)
    assert "deployed-labels.toml" in said and "not committed" in said, said


def test_push_reports_a_missing_label_and_appends_nothing(tmp_path, monkeypatch, printed):
    # Only `--write` adds entries: an entry added here would leave the file with changes not committed,
    # which is what `--push` refuses. So it names the tag and fails.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "rm", "-q", "deployed-labels.toml"], cwd=repo, check=True, capture_output=True)
    commit(repo, "2026-01-05T00:00:00+00:00", "the labels, gone")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}
    assert not (repo / "deployed-labels.toml").exists(), "nothing appended"
    assert any(deployment_tag() in line and "no label" in line for line in printed), printed


def test_push_says_what_a_tag_with_no_label_deployed(tmp_path, monkeypatch, printed):
    # The push names the tag it refuses for, whose name gives only a time. So under it the run says what the
    # record and the history hold of its deploy, as the check and `--write` do.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "rm", "-q", "deployed-labels.toml"], cwd=repo, check=True, capture_output=True)
    commit(repo, "2026-01-05T00:00:00+00:00", "the labels, gone")

    printed.clear()
    assert recover.publish(repo) == 1

    tag_line = f"  {deployment_tag()}: no label in deployed-labels.toml"
    assert tag_line in printed, printed
    at = printed.index(tag_line)
    assert printed[at + 1 : at + 4] == [
        "    deployed in block 100",
        "    covering 1 contract(s): 1 A",
        f"    its first contract was added to deployments/mainnet/state.json by {head[:10]}: the source",
    ], printed


# ── renamed, replaced and stale deployment tags ─────────────────────────────────────────────────────
#
# A tag is named by its deploy's first block, so its name moves if the record later gains an earlier
# contract under it, and every tag of the earlier naming, by commit, no longer matches. A deployment tag the
# record no longer derives is stale. The tool deletes a stale tag that is REPLACED: on the commit of
# the tag the record now derives under the same state file, and holding nothing the record cannot make
# again - lightweight, or annotated with the tool's last line. `--write` deletes it here once its
# replacement is made; `--push` deletes it on origin once origin holds the replacement, on a lease of the
# copy it looked at, and changes nothing here. A stale tag named as the tool names one, which is not replaced,
# is the tag of a deploy the record does not hold: the tool deletes it where origin holds its commit without
# it (the section on such tags, below). Any other stale tag is the person's to delete, and `--push` refuses
# while one is held here or on origin, as it does while a deployed contract has no baseline, since that
# deploy's record may be incomplete. A label follows its tag to the new name, and the old entry goes when its
# words are the new one's.


def a_test_deploy_recorded(repo: Path) -> None:
    """The record gains contract B, named only by a test deploy's state file, `deployments/mainnet/test.json`."""
    from dataclasses import replace

    from bao_base.deployment_baselines import add, read_baselines, write_baselines

    test_deploy = replace(orphan_baseline(ADDRESS_B, "B"), stateFiles=["deployments/mainnet/test.json"])
    write_baselines(repo, add(read_baselines(repo), test_deploy))


def test_write_drops_the_baselines_of_a_deleted_state_file(tmp_path, monkeypatch, printed):
    # The test deploy's state file is not in deployments/, so no state file names its contract: --write drops the
    # contract from the record, and names it with the state file it was recorded for. The contract a state file in
    # deployments/ names stays. A second run changes nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    a_test_deploy_recorded(repo)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert set(read_baselines(repo)) == {key(1, ADDRESS_A)}
    assert any("dropped 1 recorded contract(s)" in line and "no state file" in line for line in printed), printed
    assert any(ADDRESS_B in line and "deployments/mainnet/test.json" in line for line in printed), printed
    record = (repo / "deployed.json").read_text()
    printed.clear()
    assert recover.run(repo, write=True) == 0
    assert (repo / "deployed.json").read_text() == record
    assert not any("dropped" in line for line in printed), printed


def test_a_state_file_under_deprecated_is_not_read(tmp_path, monkeypatch, printed):
    # The test deploy's state file is kept under deprecated/, at its full path, and names the contract there. That
    # folder is not read: the contract is dropped as for a deleted state file, and the file stays where it is.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    a_test_deploy_recorded(repo)
    parked = repo / "deprecated" / "deployments" / "mainnet" / "test.json"
    parked.parent.mkdir(parents=True)
    naming_b = {"B_USD": {"name": "B/USD", "address": ADDRESS_B, "contractPath": "src/B.sol:B"}}
    parked.write_text(json.dumps({"network": "mainnet", "chainId": 1, "oracles": naming_b}) + "\n")
    kept = parked.read_text()

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert set(read_baselines(repo)) == {key(1, ADDRESS_A)}
    assert any("dropped 1 recorded contract(s)" in line for line in printed), printed
    assert not any("retired" in line for line in printed), printed
    assert parked.read_text() == kept


def test_write_drops_a_baseline_whose_entry_a_state_file_lost(tmp_path, monkeypatch, printed):
    # The record holds a contract for the state file in deployments/, which has no entry for it: an entry removed
    # from a state file that stays. --write drops the contract, and names it. The file's other contract stays.
    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    write_baselines(repo, add(read_baselines(repo), orphan_baseline(ADDRESS_B, "B")))

    printed.clear()
    recover.run(repo, write=True)

    assert set(read_baselines(repo)) == {key(1, ADDRESS_A)}
    assert any("dropped 1 recorded contract(s)" in line and "no state file" in line for line in printed), printed
    assert any(ADDRESS_B in line and "deployments/mainnet/state.json" in line for line in printed), printed


def test_write_keeps_a_baseline_whose_entry_the_completion_of_the_state_files_adds(tmp_path, monkeypatch, printed):
    # A state file has no entry for a recorded contract, and completing the state files adds one, as it does for an
    # implementation a proxy runs. --write completes the state files before the record follows them, so the
    # contract keeps its baseline, with the commit that built it.
    from dataclasses import replace

    from bao_base.deployment_baselines import add, write_baselines

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    run_by_a_proxy = replace(orphan_baseline(ADDRESS_B, "A"), commit=head)
    write_baselines(repo, add(read_baselines(repo), run_by_a_proxy))

    def completing(root: Path) -> list[str]:
        """The completion's part here: the entry of the contract a proxy runs, added to the state file."""
        named_in_the_state_file(root, "A", ADDRESS_B)
        return []

    monkeypatch.setattr(recover, "_complete_state_files", completing)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert read_baselines(repo)[key(1, ADDRESS_B)] == run_by_a_proxy
    assert not any("dropped" in line for line in printed), printed


def test_write_moves_a_baseline_to_the_state_file_that_names_it_now(tmp_path, monkeypatch, printed):
    # The state file is renamed in its folder, so another file names the contract. --write lists that file for the
    # contract, with the commit that built it; makes the tag under the new name, with the old tag's words; and
    # deletes the old tag and its label. --push then does the same on origin. A second --write changes nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    old, new = deployment_tag(), deployment_tag().replace("/state@", "/renamed@")
    assert set(tags_in(origin)) == {old}
    mainnet = repo / "deployments" / "mainnet"
    (mainnet / "state.json").rename(mainnet / "renamed.json")

    printed.clear()
    assert recover.run(repo, write=True) == 0

    recorded = read_baselines(repo)[key(1, ADDRESS_A)]
    assert recorded.stateFiles == ["deployments/mainnet/renamed.json"] and recorded.commit == head
    assert any(
        ADDRESS_A in line and "deployments/mainnet/state.json" in line and "deployments/mainnet/renamed.json" in line
        for line in printed
    ), printed
    assert set(tags_in(repo)) == {new}
    assert git_out(repo, "rev-parse", f"{new}^{{commit}}") == head
    assert tomllib.loads((repo / "deployed-labels.toml").read_text()) == {new: "the fixture's deploy"}

    commit(repo, "2026-01-05T00:00:00+00:00", "the state file renamed")
    assert recover.publish(repo) == 0
    assert tags_in(origin) == tags_in(repo)

    files = (repo / "deployed.json").read_text(), (repo / "deployed-labels.toml").read_text()
    assert recover.run(repo, write=True) == 0
    assert ((repo / "deployed.json").read_text(), (repo / "deployed-labels.toml").read_text()) == files
    assert set(tags_in(repo)) == {new}


def test_a_renamed_state_files_tag_moves_though_origin_holds_its_commit_by_the_tag_alone(
    tmp_path, monkeypatch, printed
):
    # No branch on origin reaches the deploy's commit: origin holds it by the deploy's tag alone. The state file is
    # renamed. --write makes the tag under the new name here before it deletes the old one, and --push sends the new
    # name and deletes the old one in one push, so the commit is under a tag on origin throughout.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    for arguments in (
        ["checkout", "-q", "--orphan", "fresh"],
        ["commit", "-q", "-m", "a history without the deploy's commit"],
        ["branch", "-M", "main"],
        ["push", "-q", "--force", "-u", "origin", "main"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    assert subprocess.run(["git", "merge-base", "--is-ancestor", head, "main"], cwd=repo).returncode == 1
    old, new = deployment_tag(), deployment_tag().replace("/state@", "/renamed@")
    mainnet = repo / "deployments" / "mainnet"
    (mainnet / "state.json").rename(mainnet / "renamed.json")
    log = logging_pushes(origin)

    assert recover.run(repo, write=True) == 0
    assert set(tags_in(repo)) == {new}
    commit(repo, "2026-01-05T00:00:00+00:00", "the state file renamed")
    printed.clear()
    assert recover.publish(repo) == 0

    assert tags_in(origin) == tags_in(repo)
    assert git_out(origin, "rev-parse", f"{new}^{{commit}}") == head
    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted(["refs/heads/main", f"refs/tags/{new}", f"refs/tags/{old}"]), changed


def test_write_lists_each_state_file_that_names_a_recorded_contract(tmp_path, monkeypatch, printed):
    # A second state file names a contract the record holds for one. --write lists both for it, in the order read,
    # so the record derives a tag for each. The new tag's label is the person's to write: the run adds an empty
    # entry for it and fails.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    mainnet = repo / "deployments" / "mainnet"
    (mainnet / "second.json").write_text((mainnet / "state.json").read_text())

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert read_baselines(repo)[key(1, ADDRESS_A)].stateFiles == [
        "deployments/mainnet/second.json",
        "deployments/mainnet/state.json",
    ]
    assert tomllib.loads((repo / "deployed-labels.toml").read_text()) == {
        deployment_tag(): "the fixture's deploy",
        deployment_tag().replace("/state@", "/second@"): "",
    }


def test_push_refuses_while_the_record_is_not_what_the_state_files_say(tmp_path, monkeypatch, printed):
    # A state file was deleted and the change committed without --write, so the record holds a contract no state
    # file names. Its tags are of a deployment that is gone: --push pushes nothing, names the contract and --write.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    a_test_deploy_recorded(repo)
    commit(repo, "2026-01-04T00:00:00+00:00", "the record")

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}, "nothing is pushed"
    assert any("named by no state file" in line and "so no tag was pushed" in line for line in printed), printed
    assert any(ADDRESS_B in line for line in printed), printed
    assert any("Run yarn verify-audit --write" in line for line in printed), printed


def test_write_takes_an_older_state_file_and_its_contracts_keep_their_baselines(tmp_path, monkeypatch):
    # bao-base's pauser deploy wrote `state.json`, with no salt prefix, and the record names that file. One --write
    # takes it into the `<salt prefix>.state.json` beside it, which then names its contract: the entry lists the file
    # that took it alone, and keeps everything else, the commit that built it included. The older file is moved
    # under deprecated/. A second --write changes neither file.
    from dataclasses import replace

    from bao_base import state_findings

    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    recorded = read_baselines(repo)[key(1, ADDRESS_A)]
    mainnet = repo / "deployments" / "mainnet"
    a_entry = {"contractSource": "src/A.sol", "contractType": "A", "deploymentTime": DEPLOYED}
    older = {"schemaVersion": 1, "network": "mainnet", "chainId": 1, "implementations": {ADDRESS_A: a_entry}}
    (mainnet / "state.json").write_text(json.dumps(older, indent=2) + "\n")
    newest = {"schemaVersion": 2, "network": "mainnet", "chainId": 1}
    (mainnet / "harbor_v1.state.json").write_text(
        json.dumps({**newest, "implementations": {}, "libraries": {}, "proxies": {}}, indent=2) + "\n"
    )
    (repo / "deployed-labels.toml").write_text(
        f'"deploy/mainnet/harbor_v1.state@{DEPLOYED.replace(":", "-")}" = "the fixture\'s deploy"\n'
    )
    written: list[Path] = []

    def writer(root, state_file, found, run=None):
        """The Solidity writer's part here: each finding's facts set on the entry at its address, however spelt."""
        document = json.loads(state_file.read_text())
        for section in ("implementations", "libraries"):
            for address, facts in getattr(found, section).items():
                spelt = next((held for held in document[section] if held.lower() == address), address)
                document[section][spelt] = {**document[section].get(spelt, {}), **facts}
        state_file.write_text(json.dumps({**document, "schemaVersion": 2}, indent=2) + "\n")
        written.append(state_file)

    monkeypatch.setattr(state_findings, "write", writer)

    assert recover.run(repo, write=True) == 0

    assert read_baselines(repo) == {
        key(1, ADDRESS_A): replace(recorded, stateFiles=["deployments/mainnet/harbor_v1.state.json"])
    }
    assert recorded.commit == head
    assert not (mainnet / "state.json").exists()
    assert json.loads((repo / "deprecated" / "deployments" / "mainnet" / "state.json").read_text()) == older
    taker = json.loads((mainnet / "harbor_v1.state.json").read_text())
    assert taker["implementations"][ADDRESS_A]["contractType"] == "A"

    files = (repo / "deployed.json").read_text(), (mainnet / "harbor_v1.state.json").read_text()
    written.clear()
    assert recover.run(repo, write=True) == 0
    assert ((repo / "deployed.json").read_text(), (mainnet / "harbor_v1.state.json").read_text()) == files
    assert written == []


def an_earlier_contract_recorded(repo: Path, head: str) -> str:
    """The record gains another contract from A's commit and state file, deployed a day before A, so the
    tag's name moves to its time, which this returns. Its source is A's, which that commit holds. The state
    file gains its entry, not committed."""
    from dataclasses import replace

    from bao_base.deployment_baselines import add, read_baselines, write_baselines

    earlier = "2026-01-02T00:00:00Z"
    named_in_the_state_file(repo, "A", ADDRESS_B)
    sibling = replace(orphan_baseline(ADDRESS_B, "A"), commit=head, deployBlock=50, deployTimestamp=earlier)
    write_baselines(repo, add(read_baselines(repo), sibling))
    return earlier


def a_stale_tag_on_another_commit(repo: Path, stale: str = "deploy/mainnet/state@1999-01-01T00-00-00Z") -> str:
    """A tag named `stale` under the fixtures' state file, on a commit made here that no tag the record derives is
    on, and no branch on origin holds: stale, and not replaced. Deleting it stays the person's: by default it is
    named as the tool names a tag, and origin does not hold its commit without it. Returns its name."""
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "another commit"], cwd=repo, check=True)
    subprocess.run(["git", "tag", stale, git_out(repo, "rev-parse", "HEAD")], cwd=repo, check=True, capture_output=True)
    return stale


def test_push_refuses_while_a_deployed_contract_has_no_baseline(tmp_path, monkeypatch, printed):
    # Its tag's name could still move when it is recorded, so nothing is published until it is. Recording
    # it is `--write`'s, so `--push` builds nothing for it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    commit(repo, "2026-01-04T00:00:00+00:00", "an empty record, and its labels")
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.publish(repo) == 1

    assert "build" not in timed() and "commit" not in timed(), timed()
    assert tags_in(origin) == {}
    said = "\n".join(printed)
    assert "have no baseline" in said and ADDRESS_A in said.lower(), said


def test_write_deletes_a_replaced_tag_the_tool_made(tmp_path, monkeypatch, printed):
    # A rename: the record gains an earlier contract under the tag, so its name moves. The old tag is the
    # tool's own - annotated, ending with the tool's line - on the new one's commit, so `--write` deletes it
    # here once the new one is made.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    earlier = an_earlier_contract_recorded(repo, head)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert deployment_tag(earlier) in tags_in(repo), "the new name is made"
    assert deployment_tag() not in tags_in(repo), "and the old one deleted"
    assert any(deployment_tag() in line and deployment_tag(earlier) in line for line in printed), printed


def test_write_deletes_a_replaced_lightweight_tag_here(tmp_path, monkeypatch, printed):
    # The earlier naming, by commit, as the first deployment tags were made by hand: lightweight, so it holds
    # nothing but its name and commit, and the tag the record derives keeps that commit.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    stale = f"deploy/mainnet/state@{head[:10]}"
    subprocess.run(["git", "tag", stale, head], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert stale not in tags_in(repo)
    assert deployment_tag() in tags_in(repo)
    assert any(stale in line and deployment_tag() in line for line in printed), printed


def test_write_keeps_a_stale_tag_on_another_commit(tmp_path, monkeypatch, printed):
    # No tag the record derives is on its commit, so deleting it could lose that commit: it is reported for
    # the person. Origin is asked, and does not hold it, so the repair is this clone's deletion alone.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    stale = a_stale_tag_on_another_commit(repo)

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert stale in tags_in(repo)
    assert any("Only this clone holds it." in line for line in printed), printed
    assert any(line.strip() == f"git tag -d {stale}" for line in printed), printed
    assert not any("git push origin --delete" in line for line in printed), printed


def test_write_deletes_a_stale_tag_origin_holds_on_origin_first(tmp_path, monkeypatch, printed):
    # Origin holds the person's tag too. While origin holds it, each fetch brings it back here, so origin's deletion
    # comes first, and the repair says so.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    stale = a_stale_tag_on_another_commit(repo)
    subprocess.run(["git", "push", "-q", "origin", f"refs/tags/{stale}"], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert any("This clone and origin hold it." in line for line in printed), printed
    commands = [line.strip() for line in printed if line.strip().startswith("git ")]
    assert commands == [f"git push origin --delete refs/tags/{stale}", f"git tag -d {stale}"], printed


def test_write_keeps_a_stale_annotated_tag_with_other_words(tmp_path, monkeypatch, printed):
    # Someone's own words on a tag of the tool's naming: deleting it would lose them, so it stays.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    stale = f"deploy/mainnet/state@{head[:10]}"
    subprocess.run(["git", "tag", "-a", stale, "-m", "my own notes", head], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert stale in tags_in(repo)
    said = f"{stale} is an old name of {deployment_tag()}, on the same commit, with a message the tool did not write"
    assert any(said in line for line in printed), printed


def test_write_does_not_bring_back_a_tag_deleted_here(tmp_path, monkeypatch):
    # Origin holds a stale tag; deleted here, it stays deleted, since `--write` fetches nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    stale = a_stale_tag_on_another_commit(repo)
    for arguments in (["push", "-q", "origin", f"refs/tags/{stale}"], ["tag", "-d", stale]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert stale not in tags_in(repo)
    assert stale in tags_in(origin)


def test_push_deletes_a_replaced_tag_on_origin_after_its_replacement(tmp_path, monkeypatch, printed):
    # bao-base's case: origin holds the tag under the naming by commit. `--write` deletes it here. `--push`
    # pushes the replacement, then deletes the old one on origin.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    stale = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (["tag", stale, head], ["push", "-q", "origin", f"refs/tags/{stale}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 0

    assert deployment_tag() in tags_in(origin) and stale not in tags_in(origin)
    assert stale not in tags_in(repo)
    assert any(stale in line and "deleted on origin" in line for line in printed), printed


def test_push_deletes_a_renamed_tag_on_origin(tmp_path, monkeypatch):
    # The tool's own tag, published, then renamed by an earlier contract: `--write` deletes it here, and
    # `--push` deletes it on origin once the new name is there.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    earlier = an_earlier_contract_recorded(repo, head)
    assert recorded_and_committed(recover, repo) == 0

    assert recover.publish(repo) == 0

    assert deployment_tag(earlier) in tags_in(origin) and deployment_tag() not in tags_in(origin)
    assert deployment_tag() not in tags_in(repo)


def test_a_tag_named_by_commit_under_an_earlier_file_name_is_replaced_here_and_on_origin(tmp_path, monkeypatch):
    # A lightweight tag, published, named by its commit and by a state file since renamed. `--write` makes the tag
    # the record derives on that commit and deletes the old name here, and `--push` does the same on origin.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    old = f"deploy/mainnet/before@{head[:10]}"
    for arguments in (["tag", old, head], ["push", "-q", "origin", f"refs/tags/{old}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recorded_and_committed(recover, repo) == 0
    assert set(tags_in(repo)) == {deployment_tag()} and set(tags_in(origin)) == {old}

    assert recover.publish(repo) == 0
    assert tags_in(origin) == tags_in(repo)


def test_push_deletes_on_origin_only_the_copy_it_looked_at(tmp_path, monkeypatch, printed):
    # Between this push's look at origin and its push, another clone put a copy of its own under the old name
    # there. The deletion is leased on the copy looked at, so it fails, and the whole push with it: the other
    # copy stays, the replacement does not land, and the run names the old tag and says to pull.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    stale = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (["tag", stale, head], ["push", "-q", "origin", f"refs/tags/{stale}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    other = clone_of(origin, tmp_path / "other")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    def another_copy_is_pushed():
        for arguments in (
            ["tag", "-f", "-a", stale, "-m", "another copy", head],
            ["push", "-q", "-f", "origin", f"refs/tags/{stale}"],
        ):
            subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)

    racing(recover, monkeypatch, another_copy_is_pushed)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin)[stale][1] == "tag", "the other clone's copy stays"
    assert deployment_tag() not in tags_in(origin), "and the replacement does not land without the deletion"
    assert any(stale in line and "yarn verify-audit --pull" in line for line in printed), printed


def test_push_keeps_a_replaced_tag_whose_replacement_origin_refused(tmp_path, monkeypatch, printed):
    # Origin refuses the replacement, so the old tag is what keeps the commit there: it stays.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    stale = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (["tag", stale, head], ["push", "-q", "origin", f"refs/tags/{stale}"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    refusing_tags(origin, f"refs/tags/{deployment_tag()}")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert stale in tags_in(origin), "the old tag stays on origin"
    assert deployment_tag() not in tags_in(origin)
    assert any(deployment_tag() in line and "declined" in line for line in printed), printed


def test_push_still_refuses_for_a_stale_tag_it_does_not_replace(tmp_path, monkeypatch, printed):
    # Publishing beside a stale tag the tool does not replace would leave GitHub with both, and deleting
    # that one is the person's.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    stale = a_stale_tag_on_another_commit(repo)
    assert recorded_and_committed(recover, repo) == 1, "the stale tag fails the write as well"

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {}
    assert any(stale in line and "derives no tag of this name" in line for line in printed), printed
    assert any("so deleting it is yours" in line for line in printed), printed


def test_a_rename_carries_the_label_to_the_new_name(tmp_path, monkeypatch):
    # The new name gets the old entry's words, so the person's words follow the deploy.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    earlier = an_earlier_contract_recorded(repo, head)

    assert recover.run(repo, write=True) == 0

    written = (repo / "deployed-labels.toml").read_text()
    assert f'"{deployment_tag(earlier)}" = "the fixture\'s deploy"' in written, written
    tag = deployment_tag(earlier)
    assert git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}") == "the fixture's deploy"


def test_a_label_under_the_old_commit_name_is_carried_over(tmp_path, monkeypatch):
    # The migration: labels written for tags named by their commit move to the names by deploy time.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    old = f"deploy/mainnet/state@{head[:10]}"
    (repo / "deployed-labels.toml").write_text(f'"{old}" = "harbor-1.0.1 the words written for it"\n')
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    tag = deployment_tag()
    assert git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}") == (
        "harbor-1.0.1 the words written for it"
    )


def test_write_removes_the_label_of_a_tag_it_replaced(tmp_path, monkeypatch):
    # The old entry's words are the new entry's, so removing it loses nothing. The new entry goes at the end. Every
    # other line of the file stays as the person wrote it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    labels = repo / "deployed-labels.toml"
    labels.write_text(f'# my notes\n"{deployment_tag()}" = "the fixture\'s deploy"\n\n# kept as written\n')
    earlier = an_earlier_contract_recorded(repo, head)

    assert recover.run(repo, write=True) == 0

    assert labels.read_text() == (
        f'# my notes\n\n# kept as written\n"{deployment_tag(earlier)}" = "the fixture\'s deploy"\n'
    ), labels.read_text()


def test_a_rename_carries_a_label_of_several_lines(tmp_path, monkeypatch):
    # The words follow the deploy whatever their length: the new entry, at the end, reads as the earlier one did,
    # the earlier entry goes whole, and every other line of the file stays as the person wrote it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    labels = repo / "deployed-labels.toml"
    labels.write_text(
        "# my notes\n"
        f'"{deployment_tag()}" = """\n'
        "the fixture's deploy\n"
        "\n"
        'its body, with "quotes" and a \\\\ backslash\n'
        '"""\n'
        "\n"
        "# kept as written\n"
    )
    earlier = an_earlier_contract_recorded(repo, head)

    assert recover.run(repo, write=True) == 0

    written = labels.read_text()
    assert written.startswith("# my notes\n\n# kept as written\n"), written
    tag = deployment_tag(earlier)
    assert tomllib.loads(written) == {tag: 'the fixture\'s deploy\n\nits body, with "quotes" and a \\ backslash\n'}
    assert git_out(repo, "for-each-ref", "--format=%(contents:subject)", f"refs/tags/{tag}") == "the fixture's deploy"
    body = git_out(repo, "for-each-ref", "--format=%(contents:body)", f"refs/tags/{tag}")
    assert body.startswith('its body, with "quotes" and a \\ backslash\n'), body


def test_a_rename_whose_earlier_entries_differ_gets_an_empty_label(tmp_path, monkeypatch):
    # Two earlier entries for the one deploy say different things. Which is right is the person's call, so
    # neither is carried, and the tag waits for its label.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write(f'"deploy/mainnet/state@{head[:10]}" = "other words for the same deploy"\n')
    earlier = an_earlier_contract_recorded(repo, head)

    assert recover.run(repo, write=True) == 1

    written = (repo / "deployed-labels.toml").read_text()
    assert f'"{deployment_tag(earlier)}" = ""\n' in written, written
    assert deployment_tag(earlier) not in tags_in(repo)
    assert deployment_tag() in tags_in(repo), "the old tag stays until its replacement is made"


def test_a_stale_tag_origin_holds_is_deleted_there_first(tmp_path, monkeypatch, printed):
    # `--push` reads origin. While origin holds a tag, the next fetch brings it back, so a deletion here
    # alone does not last: the repair gives origin's deletion first, and says why.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    stale = a_stale_tag_on_another_commit(repo)
    subprocess.run(["git", "push", "-q", "origin", f"refs/tags/{stale}"], cwd=repo, check=True, capture_output=True)
    assert recorded_and_committed(recover, repo) == 1

    printed.clear()
    assert recover.publish(repo) == 1

    there = [i for i, line in enumerate(printed) if f"git push origin --delete refs/tags/{stale}" in line]
    here = [i for i, line in enumerate(printed) if f"git tag -d {stale}" in line]
    assert there and here and there[0] < here[0], printed
    assert any("This clone and origin hold it." in line for line in printed), printed
    assert any("each fetch brings it back" in line for line in printed), printed


def test_push_refuses_for_a_stale_tag_only_origin_holds(tmp_path, monkeypatch, printed):
    # `--push` reads origin without fetching, so a stale tag deleted here and still on origin is seen there.
    # The repair is origin's deletion alone: there is nothing here to delete.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    stale = a_stale_tag_on_another_commit(repo)
    for arguments in (["push", "-q", "origin", f"refs/tags/{stale}"], ["tag", "-d", stale]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert deployment_tag() not in tags_in(origin), "nothing is pushed"
    assert any("Only origin holds it." in line for line in printed), printed
    assert any(f"git push origin --delete refs/tags/{stale}" in line for line in printed), printed
    assert not any("git tag -d" in line for line in printed), printed
    closing = printed[-1].strip()
    assert closing == "1 deployment tag(s) the record no longer derives are held on origin, so this run fails", closing


def test_push_fails_for_a_tag_this_clone_lacks(tmp_path, monkeypatch, printed):
    # The record is committed and the tag it derives is not here: `--push` makes no tag, so it names the
    # tag, says to run `--write`, and pushes nothing for it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "tag", "-d", tag], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and tag not in tags_in(repo)
    assert any(tag in line and "it is not here" in line for line in printed), printed
    assert any("yarn verify-audit --write" in line for line in printed), printed


def test_a_stale_tag_origin_lacks_is_deleted_only_here(tmp_path, monkeypatch, printed):
    # `--push` reads origin, so for a stale tag only this clone holds, deleting it here is the whole repair.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    stale = a_stale_tag_on_another_commit(repo)
    assert recorded_and_committed(recover, repo) == 1

    printed.clear()
    assert recover.publish(repo) == 1

    assert any("Only this clone holds it." in line for line in printed), printed
    assert any(f"git tag -d {stale}" in line for line in printed), printed
    assert not any("git push origin --delete" in line for line in printed), printed


def test_push_refuses_for_an_old_name_whose_copy_on_origin_is_not_the_tools(tmp_path, monkeypatch, printed):
    # This clone holds the old name as the tool made it, origin holds it with someone's own message. Deleting origin's
    # copy is the person's, so `--push` refuses, says so, and gives both deletions as plain git, origin's first.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    old = f"deploy/mainnet/state@{head[:10]}"
    for arguments in (
        ["tag", "-a", "notes", "-m", "my own notes", head],
        ["push", "-q", "origin", f"refs/tags/notes:refs/tags/{old}"],
        ["tag", "-d", "notes"],
        ["tag", old, head],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert deployment_tag() not in tags_in(origin), "nothing is pushed"
    assert any(f"{old} is an old name of {deployment_tag()}" in line for line in printed), printed
    assert any("deleting it is yours" in line for line in printed), printed
    commands = [line.strip() for line in printed if line.strip().startswith("git ")]
    assert commands == [f"git push origin --delete refs/tags/{old}", f"git tag -d {old}"], printed


# ── a tag of the tool's that the record does not derive ─────────────────────────────────────────────
#
# A deploy leaves the record when its state file leaves `deployments/`, or when the state file stops naming its
# contracts. Its tag is then stale. The tool deletes one that is its own - named as it names a tag, and lightweight
# or annotated with its last line - whose commit origin holds by a branch or by a tag that stays: `--write` here,
# with its label, and `--push` on origin, in its one push. Any other it keeps, says why, and fails.

GONE = "deploy/mainnet/retired.state@2025-06-01T00-00-00Z"


def a_tag_of_a_gone_state_file(
    repo: Path, on: str, words: str = "a retired deploy\n\nRecorded-in: deployed.json"
) -> str:
    """A tag on the commit `on`, named as the tool names one, for a state file `repo` does not hold and its record
    names no contract of. It is annotated with `words`: by default as the tool annotates a tag, its last line naming
    the record. Returns its name."""
    subprocess.run(["git", "tag", "-a", GONE, "-m", words, on], cwd=repo, check=True, capture_output=True)
    return GONE


def test_write_deletes_the_tag_of_a_state_file_that_is_gone(tmp_path, monkeypatch, printed):
    # The tool's own tag, on a commit origin's main holds: nothing is lost with it, so `--write` deletes it here
    # and says so. A second run finds nothing to do.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    gone = a_tag_of_a_gone_state_file(repo, head)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert gone not in tags_in(repo)
    assert any("deleted 1 tag(s) here that the record no longer derives" in line for line in printed), printed
    assert any(gone in line and "is not in deployments/" in line for line in printed), printed
    assert any("yarn verify-audit --push deletes" in line for line in printed), printed
    left = tags_in(repo)
    printed.clear()
    assert recover.run(repo, write=True) == 0
    assert tags_in(repo) == left
    assert not any(gone in line for line in printed), printed


def test_write_keeps_such_a_tag_with_a_persons_words(tmp_path, monkeypatch, printed):
    # Named as the tool names a tag, with someone's own message: deleting it would lose their words. It stays,
    # listed with the git command that deletes it, and the run fails.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    gone = a_tag_of_a_gone_state_file(repo, head, words="my own notes")

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert gone in tags_in(repo)
    said = "\n".join(printed)
    assert f"{gone}: its state file, deployments/mainnet/retired.state.json, is not in deployments/." in said, said
    assert "This clone's copy has a message the tool did not write, so deleting it is yours." in said, said
    commands = [line.strip() for line in printed if line.strip().startswith("git ")]
    assert commands == [f"git tag -d {gone}"], printed


def test_write_keeps_such_a_tag_whose_commit_origin_holds_nowhere_else(tmp_path, monkeypatch, printed):
    # The tool's own tag, here and on origin, on a commit origin holds through the tag alone: no branch there
    # reaches it. Deleting the tag would leave nothing on origin to keep the commit, so it stays, with that fact,
    # and the run fails.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "only under the tag"], cwd=repo, check=True)
    only_tagged = git_out(repo, "rev-parse", "HEAD")
    gone = a_tag_of_a_gone_state_file(repo, only_tagged)
    subprocess.run(["git", "push", "-q", "origin", f"refs/tags/{gone}"], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert gone in tags_in(repo)
    said = "\n".join(printed)
    assert f"No branch on origin reaches its commit, {only_tagged[:10]}" in said, said
    assert "so deleting it is yours." in said, said
    commands = [line.strip() for line in printed if line.strip().startswith("git ")]
    assert commands == [f"git push origin --delete refs/tags/{gone}", f"git tag -d {gone}"], printed


def test_push_deletes_such_a_tag_on_origin(tmp_path, monkeypatch, printed):
    # Origin holds the tool's tag of a state file that is gone, on a commit its main holds. `--write` deletes it
    # here. `--push` deletes it on origin, in the one push that carries the branch and the tag the record derives.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    gone = a_tag_of_a_gone_state_file(repo, head)
    subprocess.run(["git", "push", "-q", "origin", f"refs/tags/{gone}"], cwd=repo, check=True, capture_output=True)
    log = logging_pushes(origin)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert gone not in tags_in(repo) and gone in tags_in(origin)

    printed.clear()
    assert recover.publish(repo) == 0

    assert gone not in tags_in(origin) and deployment_tag() in tags_in(origin)
    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted(["refs/heads/main", f"refs/tags/{deployment_tag()}", f"refs/tags/{gone}"]), changed
    assert any("deleted 1 tag(s) on origin that the record no longer derives" in line for line in printed), printed
    assert any(gone in line and "is not in deployments/" in line for line in printed), printed


def test_push_refuses_while_such_a_tag_is_still_here(tmp_path, monkeypatch, printed):
    # `--push` deletes no tag here, and publishing while this clone holds the tag would leave it for the next
    # fetch to find gone. So it pushes nothing and names `--write`, which deletes it here.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    gone = a_tag_of_a_gone_state_file(repo, head)
    subprocess.run(["git", "push", "-q", "origin", f"refs/tags/{gone}"], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert gone in tags_in(repo) and gone in tags_in(origin)
    assert deployment_tag() not in tags_in(origin), "nothing is pushed"
    assert any(gone in line and "is not in deployments/" in line for line in printed), printed
    assert any("Run yarn verify-audit --write, then yarn verify-audit --push again" in line for line in printed), (
        printed
    )


def test_push_keeps_such_a_tag_whose_commit_origin_holds_nowhere_else(tmp_path, monkeypatch, printed):
    # Only origin holds the tag, on a commit no branch there reaches. `--push` deletes nothing that would leave a
    # commit on origin under no ref: it pushes nothing, says so, and gives the deletion as the person's.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    for arguments in (["checkout", "-q", "-b", "side"], ["commit", "-q", "--allow-empty", "-m", "only under the tag"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    only_tagged = git_out(repo, "rev-parse", "HEAD")
    gone = a_tag_of_a_gone_state_file(repo, only_tagged)
    for arguments in (["push", "-q", "origin", f"refs/tags/{gone}"], ["tag", "-d", gone], ["checkout", "-q", "main"]):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 1

    assert gone in tags_in(origin)
    assert deployment_tag() not in tags_in(origin), "nothing is pushed"
    said = "\n".join(printed)
    assert f"No branch on origin reaches its commit, {only_tagged[:10]}" in said, said
    assert any("Only origin holds it." in line for line in printed), printed
    commands = [line.strip() for line in printed if line.strip().startswith("git ")]
    assert commands == [f"git push origin --delete refs/tags/{gone}"], printed
    closing = printed[-1].strip()
    assert closing == "1 deployment tag(s) the record no longer derives are held on origin, so this run fails", closing


def test_write_removes_the_label_of_a_tag_it_deletes(tmp_path, monkeypatch, printed):
    # The label of a tag the tool deletes names no tag any more, so it goes with the tag, and the run names it
    # with its words. Every other line of the file stays as the person wrote it.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    gone = a_tag_of_a_gone_state_file(repo, head)
    labels = repo / "deployed-labels.toml"
    kept = f'"{deployment_tag()}" = "the fixture\'s deploy"\n\n# kept as written\n'
    labels.write_text(f'# my notes\n"{gone}" = "a retired deploy"\n{kept}')

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert labels.read_text() == f"# my notes\n{kept}", labels.read_text()
    assert any("removed 1 label(s) from deployed-labels.toml" in line for line in printed), printed
    assert any(line.strip() == f"{gone}: a retired deploy" for line in printed), printed


def test_write_deletes_the_tag_of_an_entry_removed_from_a_state_file_that_stays(tmp_path, monkeypatch, printed):
    # The state file names two contracts, each deployed from its own commit, so the record derives a tag for each.
    # B's entry is then removed from the state file. --write drops B, and deletes B's tag here with its label:
    # the tag is the tool's own, and origin's main holds its commit. A's tag and label stay. A second run changes
    # nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    deployed_b = "2026-01-02T00:00:00Z"
    deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=repo, check=True, capture_output=True)
    assert set(tags_in(repo)) == {deployment_tag(), deployment_tag(deployed_b)}
    removed_from_the_state_file(repo, ADDRESS_B)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert set(read_baselines(repo)) == {key(1, ADDRESS_A)}
    assert set(tags_in(repo)) == {deployment_tag()}
    labels = repo / "deployed-labels.toml"
    assert tomllib.loads(labels.read_text()) == {deployment_tag(): "the fixture's deploy"}
    assert any(deployment_tag(deployed_b) in line and "derives no tag of this name" in line for line in printed), (
        printed
    )
    left = (repo / "deployed.json").read_text(), labels.read_text(), tags_in(repo)
    assert recover.run(repo, write=True) == 0
    assert ((repo / "deployed.json").read_text(), labels.read_text(), tags_in(repo)) == left


def test_write_deletes_the_tag_of_a_state_file_left_with_no_recorded_contract(tmp_path, monkeypatch, printed):
    # The state file's one entry is removed, and the file stays in deployments/. --write drops its contract, so
    # the record holds no contract of that state file, and deletes its tag here with its label.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    assert set(tags_in(repo)) == {deployment_tag()}
    removed_from_the_state_file(repo, ADDRESS_A)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert read_baselines(repo) == {}
    assert tags_in(repo) == {}
    assert tomllib.loads((repo / "deployed-labels.toml").read_text()) == {}
    assert any(deployment_tag() in line and "holds no contract of its state file" in line for line in printed), printed


def test_push_deletes_on_origin_the_tag_of_an_entry_removed_from_a_state_file(tmp_path, monkeypatch, printed):
    # Origin holds the tags of both deploys. B's entry is removed from the state file, --write drops B and deletes
    # its tag here, and the change is committed. --push deletes B's tag on origin, in the one push that carries the
    # branch. A's tag stays there.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    deployed_b = "2026-01-02T00:00:00Z"
    deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    assert set(tags_in(origin)) == {deployment_tag(), deployment_tag(deployed_b)}
    removed_from_the_state_file(repo, ADDRESS_B)
    assert recorded_and_committed(recover, repo) == 0
    log = logging_pushes(origin)

    printed.clear()
    assert recover.publish(repo) == 0

    assert set(tags_in(origin)) == {deployment_tag()}
    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted(["refs/heads/main", f"refs/tags/{deployment_tag(deployed_b)}"]), changed
    assert any(deployment_tag(deployed_b) in line and "derives no tag of this name" in line for line in printed), (
        printed
    )


# ── the deployment tags are origin's default branch's ───────────────────────────────────────────────
#
# Every branch shares the tags, and each branch has its own record. The record at the tip of origin's default
# branch says what the tags are. So `--write` makes, corrects and deletes a tag, and `--push` sends and deletes
# one, only where that branch is checked out and holds origin's tip of it. On any other checkout they write and
# push what is the branch's: the record, the labels file and the branch. Those reach the default branch when the
# branch is merged. There `--write` and `--push` then change the tags, and no file.

NO_TAG_CHANGED_ON_FEATURE = (
    "feature is checked out, and origin's default branch is main, so no deployment tag was made or deleted here"
)


def a_branch_behind_the_default_branch(tmp_path, monkeypatch) -> tuple[Path, Path, set[str]]:
    """`main` records the deploys of A and B, and origin holds both tags. `feature` was made before B was recorded,
    so its record holds A alone. `feature` is checked out. Returns the repository, origin and the two tags."""
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    subprocess.run(["git", "branch", "feature"], cwd=repo, check=True, capture_output=True)
    deployed_b = "2026-01-02T00:00:00Z"
    deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    both = {deployment_tag(), deployment_tag(deployed_b)}
    assert set(tags_in(origin)) == both
    subprocess.run(["git", "switch", "-q", "feature"], cwd=repo, check=True, capture_output=True)
    return repo, origin, both


def merged_into_main(repo: Path, branch: str) -> None:
    """`branch` merged into `main` with a merge commit, as a pull request merges it, and `main` pushed, so origin's
    `main` holds the branch's commits. `main` is left checked out."""
    for arguments in (
        ["switch", "-q", "main"],
        ["merge", "-q", "--no-ff", "-m", f"merge {branch}", branch],
        ["push", "-q", "origin", "main"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)


def test_write_off_the_default_branch_writes_the_record_and_the_label_and_makes_no_deployment_tag(
    tmp_path, monkeypatch, printed
):
    # A deploy is recorded on a branch. --write there writes the record and adds the tag's entry to the labels
    # file, and makes no deployment tag. The deployed commit's temporary tag is the one tag here. Once the label
    # is written the run passes, still with no deployment tag, and says why.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    labels = repo / "deployed-labels.toml"
    labels.unlink()
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert key(1, ADDRESS_A) in read_baselines(repo)
    assert tomllib.loads(labels.read_text()) == {deployment_tag(): ""}
    assert set(tags_in(repo)) == {temporary_tag(head)}
    labelled(repo)
    printed.clear()
    assert recover.run(repo, write=True) == 0
    assert set(tags_in(repo)) == {temporary_tag(head)}
    assert NO_TAG_CHANGED_ON_FEATURE in [line.strip() for line in printed], printed


def test_write_on_a_branch_behind_deletes_no_tag_of_a_deploy_the_default_branch_records(tmp_path, monkeypatch, printed):
    # The branch's record does not derive the tag of B's deploy, which main records. That says nothing of the tag:
    # --write on the branch leaves it here, and says why it changes no tag. It makes no temporary tag either:
    # origin's deployment tag of A keeps the commit of the one deploy the branch records.
    repo, origin, both = a_branch_behind_the_default_branch(tmp_path, monkeypatch)
    held = tags_in(repo)
    assert set(held) == both

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert tags_in(repo) == held
    assert NO_TAG_CHANGED_ON_FEATURE in [line.strip() for line in printed], printed


def test_push_on_a_branch_behind_deletes_no_tag_on_origin(tmp_path, monkeypatch, printed):
    # This clone does not hold the tag of B's deploy, as one that has not fetched it. --push on the branch sends
    # the branch, and leaves origin's tags as they are.
    repo, origin, both = a_branch_behind_the_default_branch(tmp_path, monkeypatch)
    newer = (both - {deployment_tag()}).pop()
    subprocess.run(["git", "tag", "-d", newer], cwd=repo, check=True, capture_output=True)
    there = tags_in(origin)

    printed.clear()
    assert recover.publish(repo) == 0

    assert tags_in(origin) == there
    assert git_out(origin, "rev-parse", "refs/heads/feature") == git_out(repo, "rev-parse", "feature")


def test_push_off_the_default_branch_sends_the_temporary_tag_and_no_deployment_tag(tmp_path, monkeypatch, printed):
    # A deploy recorded on a branch, and committed. --push sends the branch and the temporary tag of the deployed
    # commit, in one push, and no deployment tag, and says so. A second --push finds nothing to send.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    log = logging_pushes(origin)
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    printed.clear()
    assert recover.publish(repo) == 0

    assert tags_in(origin) == {temporary_tag(head): (head, "commit")}
    assert git_out(origin, "rev-parse", "refs/heads/feature") == git_out(repo, "rev-parse", "feature")
    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted(["refs/heads/feature", f"refs/tags/{temporary_tag(head)}"]), changed
    said = [line.strip() for line in printed]
    assert (
        "feature is checked out, and origin's default branch is main, so no deployment tag was pushed or deleted on"
        " origin"
    ) in said, printed
    assert "pushed feature to origin" in said, printed
    assert (
        "pushed 1 temporary tag(s) to origin, each keeping a deployed commit until its deployment tag is made:" in said
    ), printed
    assert temporary_tag(head) in said, printed
    printed.clear()
    assert recover.publish(repo) == 0
    assert printed[-1].strip() == "nothing to push: origin holds feature as this clone does", printed


def test_push_off_the_default_branch_says_to_write_where_the_temporary_tag_is_not_here(tmp_path, monkeypatch, printed):
    # A deploy recorded on a branch and committed, and the deployed commit's temporary tag is not here. --push
    # sends nothing, the branch included, and names --write, which makes the tag.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    subprocess.run(["git", "tag", "-d", temporary_tag(head)], cwd=repo, check=True, capture_output=True)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin) == {} and git_out(origin, "branch", "--list", "feature") == ""
    said = [line.strip() for line in printed]
    assert f"{temporary_tag(head)}: it is not here" in said, printed
    assert "Run yarn verify-audit --write, then yarn verify-audit --push again" in said, printed


def test_write_on_a_default_branch_behind_origins_makes_no_deployment_tag(tmp_path, monkeypatch, printed):
    # Another clone pushed a commit to main, which this clone's main does not contain. Its record can be older
    # than origin's, so --write here writes the record, makes no deployment tag, and says why. As on any branch
    # whose tags are not its own, it makes the deployed commit's temporary tag.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    other = clone_of(repo.parent / "origin.git", tmp_path / "other")
    for arguments in (["commit", "-q", "--allow-empty", "-m", "pushed by another clone"], ["push", "-q"]):
        subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)
    pushed = git_out(other, "rev-parse", "HEAD")
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert key(1, ADDRESS_A) in read_baselines(repo)
    assert set(tags_in(repo)) == {temporary_tag(head)}
    assert (
        f"this clone's main does not contain origin's, which is at {pushed[:10]}, so no deployment tag was made or"
        " deleted here"
    ) in [line.strip() for line in printed], printed


def test_write_changes_no_tag_and_fails_when_origin_cannot_be_asked_for_its_default_branch(
    tmp_path, monkeypatch, printed
):
    # Only origin can say whether the branch checked out is its default one. With origin out of reach, --write
    # writes the record, and makes and deletes no tag: here it holds a tag the tool replaces where the tags are
    # this checkout's. It fails, with git's words, which say where it looked.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    stale = f"deploy/mainnet/state@{head[:10]}"
    subprocess.run(["git", "tag", stale, head], cwd=repo, check=True, capture_output=True)
    nowhere = tmp_path / "not-a-repository"
    subprocess.run(["git", "remote", "set-url", "origin", str(nowhere)], cwd=repo, check=True)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert key(1, ADDRESS_A) in read_baselines(repo)
    assert set(tags_in(repo)) == {stale}
    said = [line.strip() for line in printed]
    assert "origin could not be asked, so no deployment tag was made or deleted here:" in said, printed
    assert any(str(nowhere) in line for line in printed), printed
    assert said[-1] == "origin could not be asked, so this run fails", printed


def test_write_off_the_default_branch_removes_the_label_of_a_deploy_it_drops(tmp_path, monkeypatch, printed):
    # main records two deploys, and their tags are here and on origin. On a branch, B's entry is removed from the
    # state file. --write there drops B from the record and removes B's label, in that run, and names the label
    # with its words. B's tag stays here. A second run changes nothing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    deployed_b = "2026-01-02T00:00:00Z"
    deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    held = tags_in(repo)
    assert set(held) == {deployment_tag(), deployment_tag(deployed_b)}
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    removed_from_the_state_file(repo, ADDRESS_B)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    assert set(read_baselines(repo)) == {key(1, ADDRESS_A)}
    labels = repo / "deployed-labels.toml"
    assert tomllib.loads(labels.read_text()) == {deployment_tag(): "the fixture's deploy"}
    assert tags_in(repo) == held
    assert any("removed 1 label(s) from deployed-labels.toml" in line for line in printed), printed
    assert f"{deployment_tag(deployed_b)}: B, deployed from this computer" in [line.strip() for line in printed]
    left = (repo / "deployed.json").read_text(), labels.read_text()
    assert recover.run(repo, write=True) == 0
    assert ((repo / "deployed.json").read_text(), labels.read_text(), tags_in(repo)) == (*left, held)


def test_write_carries_a_label_to_a_renamed_state_files_tag_that_was_never_made(tmp_path, monkeypatch):
    # On a branch a deploy is recorded and labelled, and its deployment tag is not made. Its state file is then
    # renamed. --write carries the label's words to the tag's new name and removes the entry under the old name,
    # with no deployment tag held to go by. The deployed commit keeps its one temporary tag.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    assert set(tags_in(repo)) == {temporary_tag(head)}
    renamed = deployment_tag().replace("/state@", "/renamed@")
    mainnet = repo / "deployments" / "mainnet"
    (mainnet / "state.json").rename(mainnet / "renamed.json")

    assert recover.run(repo, write=True) == 0

    assert tomllib.loads((repo / "deployed-labels.toml").read_text()) == {renamed: "the fixture's deploy"}
    assert set(tags_in(repo)) == {temporary_tag(head)}


def test_the_default_branch_makes_a_merged_branchs_tag_and_changes_no_file(tmp_path, monkeypatch):
    # A deploy is recorded and labelled on a branch, which is pushed with the deployed commit's temporary tag and
    # then merged. On main, --write makes the deploy's tag, deletes the temporary one here and changes no file, so
    # it needs no commit. --push sends the tag and deletes the temporary one on origin.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    merged_into_main(repo, "feature")
    assert set(tags_in(repo)) == {temporary_tag(head)} == set(tags_in(origin))

    assert recover.run(repo, write=True) == 0

    assert set(tags_in(repo)) == {deployment_tag()}
    assert git_out(repo, "status", "--porcelain") == ""
    assert recover.publish(repo) == 0
    assert tags_in(origin) == tags_in(repo)


def test_the_default_branch_deletes_the_tag_of_a_deploy_a_merged_branch_dropped_and_changes_no_file(
    tmp_path, monkeypatch
):
    # main records two deploys, and origin holds both tags. On a branch, B's entry is removed from the state file,
    # --write drops B and its label, and the branch is pushed and then merged. Both tags stay until then. On main,
    # --write deletes B's tag here and changes no file, and --push deletes it on origin.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    deployed_b = "2026-01-02T00:00:00Z"
    deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    both = {deployment_tag(), deployment_tag(deployed_b)}
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    removed_from_the_state_file(repo, ADDRESS_B)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    merged_into_main(repo, "feature")
    assert set(tags_in(repo)) == both and set(tags_in(origin)) == both

    assert recover.run(repo, write=True) == 0

    assert set(tags_in(repo)) == {deployment_tag()}
    assert git_out(repo, "status", "--porcelain") == ""
    assert recover.publish(repo) == 0
    assert set(tags_in(origin)) == {deployment_tag()}


# ── a temporary tag keeps a deployed commit until its deployment tag is made ─────────────────────────
#
# A deploy recorded on a branch has no deployment tag until the branch is merged, and a branch is squashed,
# rewritten and deleted. So `--write` on the branch makes a temporary tag on the deployed commit,
# `deploy-pending/<commit>`, and `--push` sends it with the branch. A deployment tag on a commit keeps it. Once
# one is there, `--write` deletes the temporary tag here and `--push` deletes it on origin.


def test_write_off_the_default_branch_makes_a_temporary_tag_on_each_deployed_commit(tmp_path, monkeypatch, printed):
    # Two deploys are recorded on a branch: A from a commit main holds, B from a commit of the branch. Origin
    # holds a deployment tag on neither commit, so --write makes a temporary tag on each, lightweight, and names
    # each with the deployment tag the record derives on its commit. A second run makes none, and says nothing
    # of them.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    deployed_b = "2026-01-02T00:00:00Z"
    made_b = deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 0

    assert tags_in(repo) == {temporary_tag(head): (head, "commit"), temporary_tag(made_b): (made_b, "commit")}
    said = [line.strip() for line in printed]
    assert "created 2 temporary tag(s), each keeping a deployed commit until its deployment tag is made:" in said, (
        printed
    )
    assert f"{temporary_tag(made_b)}: the commit of {deployment_tag(deployed_b)}" in said, printed
    assert f"{temporary_tag(head)}: the commit of {deployment_tag()}" in said, printed
    printed.clear()
    assert recover.run(repo, write=True) == 0
    assert len(tags_in(repo)) == 2
    assert not any("temporary tag" in line for line in printed), printed


def test_write_on_the_default_branch_makes_no_temporary_tag(tmp_path, monkeypatch):
    # On main a deploy's commit is kept by its deployment tag, made in that run. Where that tag is not made, for
    # want of a label, no temporary tag stands in for it: the run fails until the label is written.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    (repo / "deployed-labels.toml").unlink()
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert tags_in(repo) == {}
    labelled(repo)
    assert recover.run(repo, write=True) == 0
    assert set(tags_in(repo)) == {deployment_tag()}


def test_the_default_branch_replaces_the_temporary_tag_after_a_squash_merge_with_the_branch_deleted(
    tmp_path, monkeypatch, printed
):
    # B is deployed from a commit of a branch, and recorded there. --write makes the commit's temporary tag, and
    # --push sends it with the branch. The branch is then merged as one new commit, as a squash merge does, and
    # deleted: main does not reach the deployed commit, and origin holds it by the temporary tag alone. On main,
    # --write makes B's deployment tag, deletes the temporary one here and changes no file. --push sends the one
    # and deletes the other on origin, in one push, so origin holds the commit throughout.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=repo, check=True, capture_output=True)
    deployed_b = "2026-01-02T00:00:00Z"
    made_b = deployed_from_here(repo, "B", ADDRESS_B, 2, deployed_b)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    assert set(tags_in(origin)) == {deployment_tag(), temporary_tag(made_b)}
    for arguments in (
        ["switch", "-q", "main"],
        ["merge", "-q", "--squash", "feature"],
        ["commit", "-q", "-m", "B's deploy, as one commit"],
        ["push", "-q", "origin", "main"],
        ["push", "-q", "origin", "--delete", "feature"],
        ["branch", "-q", "-D", "feature"],
    ):
        subprocess.run(["git", *arguments], cwd=repo, check=True, capture_output=True)
    assert git_out(origin, "branch", "--contains", made_b) == ""
    assert git_out(origin, "tag", "--contains", made_b) == temporary_tag(made_b)
    log = logging_pushes(origin)

    printed.clear()
    assert recover.run(repo, write=True) == 0

    both = {deployment_tag(), deployment_tag(deployed_b)}
    assert set(tags_in(repo)) == both
    assert git_out(repo, "status", "--porcelain") == ""
    said = [line.strip() for line in printed]
    assert "deleted 1 temporary tag(s) here, each on a commit a deployment tag keeps:" in said, printed
    assert temporary_tag(made_b) in said, printed
    printed.clear()
    assert recover.publish(repo) == 0
    assert set(tags_in(origin)) == both
    assert git_out(origin, "tag", "--contains", made_b) == deployment_tag(deployed_b)
    pushes = log.read_text().split("push\n")[1:]
    assert len(pushes) == 1, pushes
    changed = sorted(line.split(" ")[2] for line in pushes[0].splitlines())
    assert changed == sorted([f"refs/tags/{deployment_tag(deployed_b)}", f"refs/tags/{temporary_tag(made_b)}"]), changed
    said = [line.strip() for line in printed]
    assert "deleted 1 temporary tag(s) on origin, each on a commit a deployment tag keeps:" in said, printed


def test_write_deletes_a_temporary_tag_once_the_deployment_tag_is_pulled(tmp_path, monkeypatch, printed):
    # A deploy is recorded on a branch in one clone, and pushed with its temporary tag. Another clone merges the
    # branch, and on main makes and pushes the deployment tag, which deletes the temporary tag on origin. The
    # first clone still holds the temporary tag. --write there keeps it while the deployment tag is not here.
    # Once --pull has taken the deployment tag, --write deletes the temporary one, and says so.
    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = first.parent / "origin.git"
    subprocess.run(["git", "switch", "-q", "-c", "feature"], cwd=first, check=True, capture_output=True)
    driven(recover, monkeypatch, first, deployed_a)
    assert recorded_and_committed(recover, first) == 0
    assert recover.publish(first) == 0
    second = clone_of(origin, tmp_path / "second")
    for arguments in (
        ["merge", "-q", "--no-ff", "-m", "merge feature", "origin/feature"],
        ["push", "-q", "origin", "main"],
    ):
        subprocess.run(["git", *arguments], cwd=second, check=True, capture_output=True)
    driven(recover, monkeypatch, second, deployed_a)
    assert recover.run(second, write=True) == 0
    assert recover.publish(second) == 0
    assert set(tags_in(origin)) == {deployment_tag()}

    driven(recover, monkeypatch, first, deployed_a)
    assert recover.run(first, write=True) == 0
    assert set(tags_in(first)) == {temporary_tag(head)}
    assert recover.pull(first) == 0
    printed.clear()
    assert recover.run(first, write=True) == 0

    assert set(tags_in(first)) == {deployment_tag()}
    said = [line.strip() for line in printed]
    assert "deleted 1 temporary tag(s) here, each on a commit a deployment tag keeps:" in said, printed
    assert temporary_tag(head) in said, printed


# ── the closing line: what is left, as facts ────────────────────────────────────────────────────────
#
# A run that fails on its tags ends by saying what is left, one fact per kind: a derived tag with no usable
# label, a label naming no tag, a tag git could not make, a stale tag held here, a tag not pushed. Each is
# what the run found, so a run that made every tag the record derives never says it did not.


def test_a_write_left_only_with_a_stale_tag_ends_by_saying_so(tmp_path, monkeypatch, printed):
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    a_stale_tag_on_another_commit(repo)

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert deployment_tag() in tags_in(repo), "the one tag the record derives is made"
    closing = printed[-1].strip()
    assert closing == "1 deployment tag(s) the record no longer derives are held here, so this run fails", closing


def test_a_write_left_only_with_a_label_naming_no_tag_ends_by_saying_so(tmp_path, monkeypatch, printed):
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    assert recover.run(repo, write=True) == 0
    with (repo / "deployed-labels.toml").open("a") as labels:
        labels.write('"deploy/mainnet/state@1999-01-01T00-00-00Z" = "words for no deploy"\n')

    printed.clear()
    assert recover.run(repo, write=True) == 1

    assert deployment_tag() in tags_in(repo), "the one tag the record derives is made"
    closing = printed[-1].strip()
    assert closing == "1 label(s) in deployed-labels.toml name no tag the record derives, so this run fails", closing


def test_a_write_whose_tag_has_no_usable_label_ends_by_saying_so(tmp_path, monkeypatch, printed):
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    labelled(repo, text="")
    driven(recover, monkeypatch, repo, deployed_a)

    assert recover.run(repo, write=True) == 1

    assert deployment_tag() not in tags_in(repo)
    closing = printed[-1].strip()
    assert closing == "1 tag(s) the record derives have no usable label, so this run fails", closing


def test_push_refused_for_a_stale_tag_ends_by_saying_so(tmp_path, monkeypatch, printed):
    # The tag the record derives is already on origin, so a closing line saying a tag is missing there
    # would be false. The refusal is for the stale tag, and the closing line says that.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = repo.parent / "origin.git"
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0
    assert recover.publish(repo) == 0
    a_stale_tag_on_another_commit(repo)

    printed.clear()
    assert recover.publish(repo) == 1

    assert deployment_tag() in tags_in(origin)
    closing = printed[-1].strip()
    assert closing == "1 deployment tag(s) the record no longer derives are held here, so this run fails", closing


def test_writing_again_does_not_pile_up_tags(tmp_path, monkeypatch):
    # Run twice on an unchanged tree and the second run has nothing to create: each deployment tag the
    # record derives is already held, which is the same question `Review.missing_tags` asks.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    recover.run(repo, write=True)
    after_one = subprocess.run(
        ["git", "tag", "--points-at", head], cwd=repo, capture_output=True, text=True
    ).stdout.split()

    recover.run(repo, write=True)

    after_two = subprocess.run(
        ["git", "tag", "--points-at", head], cwd=repo, capture_output=True, text=True
    ).stdout.split()
    assert after_two == after_one, "the second run created nothing"


def test_write_creates_tags_when_there_is_nothing_to_recover(tmp_path, monkeypatch):
    # The case the repair actually exists for: every contract already recorded, and no tag naming the
    # commit. Nothing is recovered, and the tags must still be created - the check FAILS on them, so a
    # `--write` that returned early would leave the very failure it was run to repair still standing.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    driven(recover, monkeypatch, repo, deployed_a)
    recover.run(repo, write=True)
    at_head = subprocess.run(
        ["git", "tag", "--points-at", head], cwd=repo, capture_output=True, text=True
    ).stdout.split()
    subprocess.run(["git", "tag", "-d", *at_head], cwd=repo, check=True, capture_output=True)

    recover.run(repo, write=True)

    again = subprocess.run(["git", "tag", "--points-at", head], cwd=repo, capture_output=True, text=True).stdout.split()
    assert again == at_head, "there was nothing to recover, and the tag still had to be created"


# ── two clones at once ──────────────────────────────────────────────────────────────────────────────
#
# Two developers run `--write` over the same deployments, then `--push`, then push their branches. The
# record is written in a fixed form, so both write the same file and their branches merge cleanly. Each
# tag is pushed on a lease of what this run saw on origin, so a push never overwrites a tag another clone
# changed in between. When a lease fails, the run changes nothing here and says to pull, then push again.


def racing(recover, monkeypatch, other_clone_acts) -> None:
    """Run `other_clone_acts()` once, at the moment the run under test is about to push its tags: as if
    another clone pushed between this run's look at origin and its push. That window is real but narrow,
    so the only way a test reaches it is to run the other clone inside it."""
    push, acted = recover.push_to_origin, []

    def push_after_the_other_clone(*arguments, **named):
        if not acted:
            acted.append(True)
            other_clone_acts()
        return push(*arguments, **named)

    monkeypatch.setattr(recover, "push_to_origin", push_after_the_other_clone)


def test_a_clone_that_loses_the_race_says_to_pull(tmp_path, monkeypatch, printed):
    # Both clones derive the same tag, as different objects. The one that pushes second finds origin's copy
    # changed since it looked: it changes nothing here, says to pull, and fails. Pulled, it holds the
    # winner's tag, which is what the record derives whoever made it. Its branch then merges origin's, which
    # holds the winner's identical record, and its next push sends only the merge.
    winner, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = winner.parent / "origin.git", deployment_tag()
    loser = clone_of(origin, tmp_path / "loser")
    labelled(loser)
    driven(recover, monkeypatch, loser, deployed_a)
    assert recorded_and_committed(recover, loser) == 0

    def the_winner_writes_and_pushes():
        # The winner's own identity, so its tag is another object than the loser's.
        with monkeypatch.context() as other:
            other.setenv("GIT_COMMITTER_NAME", "the winner")
            assert recorded_and_committed(recover, winner) == 0
            assert recover.publish(winner) == 0
        assert tags_in(winner)[tag] != tags_in(loser)[tag]

    racing(recover, monkeypatch, the_winner_writes_and_pushes)
    own = tags_in(loser)[tag]

    printed.clear()
    assert recover.publish(loser) == 1

    assert tags_in(origin)[tag] == tags_in(winner)[tag], "the winner's tag stands on origin"
    assert tags_in(loser)[tag] == own, "and the loser's own is unchanged"
    assert any(tag in line and "yarn verify-audit --pull" in line for line in printed), printed

    assert recover.pull(loser) == 0
    assert tags_in(loser)[tag] == tags_in(winner)[tag]
    subprocess.run(["git", "merge", "-q", "--no-edit", "origin/main"], cwd=loser, check=True, capture_output=True)
    assert recover.publish(loser) == 0
    assert tags_in(origin)[tag] == tags_in(winner)[tag]


def test_two_clones_correcting_the_same_tag_leave_one_correct_tag(tmp_path, monkeypatch):
    # Both correct one published lightweight tag. The second's forced push is leased on the lightweight
    # tag it saw, so it cannot overwrite the first's correction. Pulled, it holds that correction. Its branch
    # then merges origin's, which holds the first's identical record, and its next push sends the merge.
    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = first.parent / "origin.git", deployment_tag()
    for arguments in (["tag", tag, head], ["push", "-q", "origin", f"refs/tags/{tag}"]):
        subprocess.run(["git", *arguments], cwd=first, check=True, capture_output=True)
    second = clone_of(origin, tmp_path / "second")
    labelled(second)
    driven(recover, monkeypatch, second, deployed_a)
    assert recorded_and_committed(recover, second) == 0

    def the_first_corrects_it():
        # The first's own identity, so its correction is another object than the second's.
        with monkeypatch.context() as other:
            other.setenv("GIT_COMMITTER_NAME", "the first")
            assert recorded_and_committed(recover, first) == 0
            assert recover.publish(first) == 0
        assert tags_in(first)[tag] != tags_in(second)[tag]

    racing(recover, monkeypatch, the_first_corrects_it)

    assert recover.publish(second) == 1

    assert tags_in(origin)[tag][1] == "tag"
    assert tags_in(origin)[tag] == tags_in(first)[tag], "the first correction stands"
    assert recover.pull(second) == 0
    assert tags_in(second)[tag] == tags_in(first)[tag]
    subprocess.run(["git", "merge", "-q", "--no-edit", "origin/main"], cwd=second, check=True, capture_output=True)
    assert recover.publish(second) == 0


def test_a_lost_race_to_a_tag_that_is_still_wrong_fails_and_names_it(tmp_path, monkeypatch, printed):
    # Between this push's look at origin and its push, something else put a lightweight tag of that name
    # on origin. A forced push over a tag this run has not looked at is never made: it names the tag and
    # fails. Pulled, then written, the next `--push` corrects it on a fresh lease.
    repo, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin, tag = repo.parent / "origin.git", deployment_tag()
    other = clone_of(origin, tmp_path / "other")
    driven(recover, monkeypatch, repo, deployed_a)
    assert recorded_and_committed(recover, repo) == 0

    def a_lightweight_tag_is_pushed():
        for arguments in (["tag", tag, head], ["push", "-q", "origin", f"refs/tags/{tag}"]):
            subprocess.run(["git", *arguments], cwd=other, check=True, capture_output=True)

    racing(recover, monkeypatch, a_lightweight_tag_is_pushed)

    printed.clear()
    assert recover.publish(repo) == 1

    assert tags_in(origin)[tag][1] == "commit", "the other tag was not forced over"
    assert any(tag in line and "yarn verify-audit --pull" in line for line in printed), printed

    assert recover.pull(repo) == 0
    assert recover.run(repo, write=True) == 0
    assert recover.publish(repo) == 0
    assert tags_in(origin)[tag][1] == "tag", "and the next push corrects it"


def test_two_clones_recording_the_same_contracts_merge_cleanly_and_pass(tmp_path, monkeypatch):
    # Two developers run `--write` over the same deployments, and each commits the record. The first pushes,
    # with the tag. The second's main does not contain origin's by then, so its `--write` makes no tag: it
    # merges the first's branch, takes origin's tag, and pushes. The record has a fixed form - keys sorted,
    # nothing from the time of the run - so the two files are the same and the merge has nothing to resolve.
    from bao_base.deployment_baselines import RECORD, review

    first, deployed_a, head = a_repository_recording(tmp_path, '{"schemaVersion": 1, "baselines": {}}\n')
    origin = first.parent / "origin.git"
    second = clone_of(origin, tmp_path / "second")
    labelled(second)
    driven(recover, monkeypatch, first, deployed_a)
    assert recorded_and_committed(recover, first) == 0
    assert recover.publish(first) == 0
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=first, check=True, capture_output=True)

    driven(recover, monkeypatch, second, deployed_a)
    assert recover.run(second, write=True) == 0
    assert (second / RECORD).read_bytes() == (first / RECORD).read_bytes(), "the same file, byte for byte"
    commit(second, "2026-01-05T00:00:00+00:00", "the record, written again")
    merged = subprocess.run(
        ["git", "pull", "--no-rebase", "-q", "origin", "main"], cwd=second, capture_output=True, text=True
    )
    assert merged.returncode == 0, merged.stdout + merged.stderr
    assert recover.pull(second) == 0
    assert recover.publish(second) == 0
    subprocess.run(["git", "push", "-q", "origin", "main"], cwd=second, check=True, capture_output=True)

    found = review(clone_of(origin, tmp_path / "fresh"))
    assert (found.unrecovered, found.missing_tags, found.unreachable, found.wrong_tags, found.label_errors) == (
        [],
        {},
        [],
        [],
        [],
    ), "a fresh clone passes"


def test_regeneration_returns_its_differences_as_data(tmp_path):
    # The caller reports the differences, so it is handed the differences themselves - not a transcript
    # to parse, and not an exit code that has forgotten which baseline moved. Two commands ask this
    # question and word the answer differently, which only one shared comparison can keep consistent.
    from bao_base.deployment_baselines import add, write_baselines

    repo = tmp_path / "repo"
    repo.mkdir()
    write_baselines(repo, add({}, orphan_baseline(ADDRESS_A, "A")))

    difference = recover.regeneration_changes(repo, add({}, orphan_baseline(ADDRESS_B, "B")))

    assert difference.unreadable == "", "the committed record read cleanly"
    assert [(entry_key, was is None, now is None) for entry_key, was, now in difference.changes] == [
        (key(1, ADDRESS_A), False, True),
        (key(1, ADDRESS_B), True, False),
    ], "A recorded and not regenerated, B regenerated and not recorded - each named, in key order"


def test_an_unreadable_record_is_returned_as_a_difference_not_raised(tmp_path):
    # The one case regeneration exists to repair must not come back as an exception the caller has to
    # know to catch: it is an answer to "would this change", and the answer is "entirely".
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "deployed.json").write_text('{"schemaVersion": 99, "baselines": {}}\n')

    difference = recover.regeneration_changes(repo, {})

    assert "99" in difference.unreadable, "it says what it found, not merely that something was wrong"
    assert difference.changes == [], "nothing can be compared against a record that cannot be read"
