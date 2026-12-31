"""`deployed.json` — the record that replaces the tags.

Every case here is a property the record has to hold for the design to work: an address is one
identity however it is spelled, a baseline can be re-recorded but never replaced, and a reader stops
rather than misreads a schema it does not know.
"""

from __future__ import annotations

import json
import subprocess
import tomllib
from dataclasses import replace
from pathlib import Path

import pytest

from bao_base.deployment_baselines import (
    LABELS,
    RECORD,
    SCHEMA_VERSION,
    Baseline,
    Conflict,
    Gone,
    OriginUnanswered,
    Pending,
    Tag,
    UnknownSchema,
    UnreadableLabels,
    UnreadableRecord,
    add,
    add_labels,
    commit_reach,
    derived_tags,
    gone_tags,
    held_tags,
    identity_of,
    key,
    label_error_lines,
    label_errors,
    make_tags,
    off_default_branch,
    origin_default_branch,
    origin_heads,
    origin_tags,
    out_of_step,
    pending_tags,
    push_to_origin,
    read_baselines,
    read_labels,
    remove_labels,
    replaced_tags,
    stale_tags,
    unkept_commits,
    write_baselines,
    write_pending_tags,
)
from bao_base.deployment_records import Entry
from bao_base.deployment_recovery import GitFailed

SETTINGS = {
    "evmVersion": "cancun",
    "optimizer": {"enabled": True, "runs": 700},
    "viaIR": True,
    "metadata": {"bytecodeHash": "ipfs"},
    "remappings": ["@bao/=lib/bao-base/src/"],
    "libraries": {},
}

PAUSER = Baseline(
    chainId=1,
    chain="mainnet",
    address="0xd8785d5C51aaDEb3AD1D015Cd67C8A34dBf58f61",
    contractType="BaoPauser_v1",
    source="src/BaoPauser_v1.sol",
    stateFiles=["deployments/mainnet/state.json"],
    commit="a" * 40,
    commitTimestamp="2026-03-19T20:50:21Z",
    deployBlock=24706244,
    deployTimestamp="2026-03-21T13:41:23Z",
    creationBytecodeKeccak256="b" * 64,
    compiler="0.8.30+commit.73712a01",
    settings=SETTINGS,
    sources={"src/BaoPauser_v1.sol": "d" * 40, "lib/bao-base/src/ERC165.sol": "e" * 40},
    submodules={"lib/bao-base": "f" * 40},
    libraries={},
    constructorArguments="",
)


# ── where a commit lives, which decides whether a baseline may name it ─────────────────────────────
#
# A baseline is only as good as the commit it names. The three failures are different and need
# different answers: a commit on no branch will NEVER be pushed by any normal operation and can be
# destroyed by `git stash drop`; a commit on a local branch is the ordinary state of work in progress
# and will be pushed in the usual course; a commit git no longer holds at all is a baseline already
# broken. Measured in harbor-price-aggregators: a recorded baseline names a stash entry, and HEAD
# itself is on two local branches and no remote - so "must be on origin" alone would refuse ordinary
# local work, and "will be caught by CI" alone would let a droppable commit be recorded.


def git(where: Path, *arguments: str) -> None:
    subprocess.run(["git", *arguments], cwd=where, capture_output=True, text=True, check=True)


@pytest.fixture
def repo(tmp_path):
    """A repository with a remote, one pushed commit, and a `main` that tracks it. The remote's default branch is
    `main`, on a computer whose git names a new repository's first branch otherwise too."""
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True, capture_output=True)
    git(work, "config", "user.email", "t@t")
    git(work, "config", "user.name", "test")
    git(work, "remote", "add", "origin", str(remote))
    (work / "one.txt").write_text("one\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "pushed")
    git(work, "push", "-q", "origin", "main")
    return work


def head(repo: Path) -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()


def test_a_commit_a_ref_reaches_may_be_recorded(repo):
    assert commit_reach(repo, head(repo)) == "reachable"


def test_a_commit_on_a_local_branch_only_is_the_ordinary_state_of_work(repo):
    # A deploy is committed and the record written before anything is pushed, so refusing this would
    # make the tool unusable in its own normal flow. Nothing here asks whether it was pushed: CI's
    # checkout holds only what was, so the same local question answers that there, with no network.
    (repo / "two.txt").write_text("two\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "not pushed")

    assert commit_reach(repo, head(repo)) == "reachable"


def test_a_commit_only_a_remote_branch_reaches_may_be_recorded(repo, tmp_path):
    # A clone holds a local branch only for what it checked out, and every other pushed branch as a
    # remote branch. The remote has the commit, so this is not the dangling commit "none" means.
    git(repo, "switch", "-qc", "theirs")
    git(repo, "commit", "-q", "--allow-empty", "-m", "on a branch someone else pushed")
    git(repo, "push", "-q", "origin", "theirs")
    pushed = head(repo)
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "-q", "-b", "main", str(tmp_path / "remote.git"), str(clone))

    assert commit_reach(clone, pushed) == "reachable"


def test_a_commit_on_no_branch_may_never_be_recorded(repo):
    # A stash. `git push` pushes branches, so nothing will ever carry this to a remote, and
    # `git stash drop` destroys it - which is why "CI will catch it" is not a safety net: the object
    # can be gone before CI ever sees it.
    (repo / "dirty.txt").write_text("dirty\n")
    git(repo, "add", "-A")
    git(repo, "stash", "-q")
    stashed = subprocess.run(["git", "rev-parse", "stash@{0}"], cwd=repo, capture_output=True, text=True).stdout.strip()

    assert commit_reach(repo, stashed) == "none"


def test_a_commit_this_repository_no_longer_holds_is_reported_as_absent(repo):
    # The case the whole reachability concern is about: a force-push, an orphaning rebase, or garbage
    # collection, and a recorded baseline points at nothing. It is a different answer from "on no
    # branch" because the remedy differs - fetch it, or the baseline is dead.
    assert commit_reach(repo, "0" * 40) == "absent"


def test_a_question_git_cannot_answer_raises_rather_than_reading_as_on_no_branch(repo):
    # A sort order git does not know makes `git branch` fail while the commit stays readable. Read as an
    # answer, a commit on a branch is reported as on none, and a proved deployment is refused for it.
    git(repo, "config", "branch.sort", "nonsense")

    with pytest.raises(GitFailed, match=r"^git branch --all --contains .* exited 128 in .*: fatal: "):
        commit_reach(repo, head(repo))


def test_a_repository_that_has_not_started_records_nothing(tmp_path):
    # The ordinary state of every repo before this lands, and not an error.
    assert read_baselines(tmp_path) == {}


def test_a_baseline_survives_the_round_trip(tmp_path):
    write_baselines(tmp_path, add({}, PAUSER))

    assert read_baselines(tmp_path) == {key(PAUSER.chainId, PAUSER.address): PAUSER}


def test_an_address_is_one_identity_however_it_is_spelled(tmp_path):
    # Manifests carry checksummed addresses, so two spellings of one address would otherwise become
    # two baselines for one artefact.
    assert key(1, "0xABCdef") == key(1, "0xabcdef")


def test_the_chain_is_identified_by_its_id_not_by_a_name(tmp_path):
    # Eight spellings covered four chains - `Mainnet` and `mainnet`, `MegaETH` and `megaeth` - and a
    # name is a label anyone can write differently. The id is the chain. It also caught a manifest
    # recording `chainId: 0` for MegaETH where four others say 4326, which no amount of name-matching
    # would have noticed.
    assert key(1, "0xAA") != key(42161, "0xAA"), "one address, two chains, two contracts"
    assert key(1, "0xAA") == key(1, "0xAA")


def _entry(chain_id: int | None, address: str | None) -> Entry:
    """A record's entry for a contract, on the chain `chain_id`, at `address`."""
    return Entry(
        address=address,
        name="Token",
        recorded_path="src/Token.sol",
        chain_id=chain_id,
        recorded_chain_id=chain_id,
        chain="mainnet",
        deployed_at="2025-01-01T00:00:00Z",
        manifest="deployments/mainnet/state.json",
        section="oracles",
    )


def test_an_identified_entry_gives_its_chain_and_address():
    # a deployed contract is a chain and an address, the two parts of its key
    assert identity_of(_entry(1, "0xAA")) == (1, "0xAA")


@pytest.mark.parametrize(
    "chain_id, address", [(None, "0xAA"), (1, None), (1, "")], ids=["no chain", "no address", "an empty address"]
)
def test_an_entry_without_a_chain_or_an_address_has_no_identity(chain_id, address):
    # such an entry cannot be keyed: review reports it, and nothing after review may key it
    with pytest.raises(ValueError, match="deployments/mainnet/state.json"):
        identity_of(_entry(chain_id, address))


def test_recording_the_same_fact_twice_is_a_no_op(tmp_path):
    # A deploy re-run, or a recovery pass covering ground it already covered, must be safe.
    once = add({}, PAUSER)

    assert add(once, PAUSER) == once


def test_a_different_claim_about_one_address_is_refused(tmp_path):
    # The artefact at an address never changed, so two claims cannot both be true - and which is true
    # is a question about the chain, not one this file can settle.
    other = Baseline(**{**PAUSER.__dict__, "commit": "c" * 40, "contractType": "HarborPauser_v1"})

    with pytest.raises(Conflict) as refused:
        add(add({}, PAUSER), other)

    assert PAUSER.commit[:10] in str(refused.value), "the refusal names both claims"
    assert other.commit[:10] in str(refused.value)


def test_a_schema_it_does_not_know_stops_it_rather_than_being_misread(tmp_path):
    # Every manifest in the fleet carries `schemaVersion: 1` and nothing reads it, which makes the
    # field decoration. Asserting it is what makes changing the schema later safe.
    (tmp_path / RECORD).write_text(json.dumps({"schemaVersion": SCHEMA_VERSION + 1, "baselines": {}}))

    with pytest.raises(UnknownSchema):
        read_baselines(tmp_path)


def test_a_record_a_merge_left_in_conflict_is_refused_at_each_marker_with_the_repair(tmp_path):
    # The record is refused at the line its parser stopped at, then each marker the merge left is named by its own
    # line, in the `<file>:<line>` form VS Code's terminal opens, and the repair follows.
    (tmp_path / RECORD).write_text('{\n<<<<<<< ours\n  "a": 1\n=======\n  "a": 2\n>>>>>>> theirs\n}\n')

    with pytest.raises(UnreadableRecord) as refused:
        read_baselines(tmp_path)

    stopped, markers, *repair = str(refused.value).splitlines()
    assert stopped.startswith("deployed.json:2: not valid JSON: ")
    assert markers == "it holds merge-conflict markers at deployed.json:2, deployed.json:4, deployed.json:6"
    assert repair == [
        "keep one side whole: git checkout --ours deployed.json, or git checkout --theirs deployed.json",
        "then run yarn verify-audit --write, which records from the state files what that side lacks",
    ]


def test_a_labels_file_that_is_not_toml_is_refused_at_the_line_its_parser_stopped_at(tmp_path):
    # A person writes the labels file, so the refusal opens it where it is to be put right.
    (tmp_path / LABELS).write_text('"deploy/one" = "the first"\n"deploy/two" "the second"\n')

    with pytest.raises(UnreadableLabels) as refused:
        read_labels(tmp_path)

    assert str(refused.value).startswith("deployed-labels.toml:2: not valid TOML: ")


def test_the_record_declares_its_schema(tmp_path):
    write_baselines(tmp_path, add({}, PAUSER))

    assert json.loads((tmp_path / RECORD).read_text())["schemaVersion"] == SCHEMA_VERSION


def test_the_file_is_camel_case_throughout_and_names_its_fields_as_the_manifests_do(tmp_path):
    # Every manifest in the fleet is camelCase - `contractSource`, `contractType`, `deploymentTime`,
    # `chainId` - so a reader moving between them should not have to translate. `contractType` keeps
    # the manifests' own spelling deliberately: a different name would invite the question of whether
    # it means something different. Python stays snake_case, because it is Python; the two conventions
    # meeting inside one JSON file is what this stops.
    write_baselines(tmp_path, add({}, PAUSER))

    fields = next(iter(json.loads((tmp_path / RECORD).read_text())["baselines"].values()))

    assert set(fields) == {
        "chainId",
        "chain",
        "address",
        "contractType",
        "source",
        "stateFiles",
        "commit",
        "commitTimestamp",
        "deployBlock",
        "deployTimestamp",
        "creationBytecodeKeccak256",
        "compiler",
        "settings",
        "sources",
        "submodules",
        "libraries",
        "constructorArguments",
    }
    assert not any("_" in name for name in fields), fields
    assert "Hash" not in "".join(fields), "the algorithm is named, not left for the value to declare"


def test_everyTimestamp_is_utc(tmp_path):
    # Both come from Unix seconds - the block's own, and `git log --format=%ct` - never from a
    # formatter carrying a local offset, so a record does not depend on where the person recovering it
    # was sitting.
    write_baselines(tmp_path, add({}, PAUSER))

    fields = next(iter(json.loads((tmp_path / RECORD).read_text())["baselines"].values()))

    for name in ("commitTimestamp", "deployTimestamp"):
        assert fields[name].endswith("Z"), (name, fields[name])


def test_the_commit_predates_the_deploy_in_the_ordinary_case(tmp_path):
    # Not enforced - a commit made AFTER the deploy is a real and recordable state, meaning the deploy
    # ran from an uncommitted tree - but the two are stored so that it can be SEEN, which the tags
    # could never show.
    assert PAUSER.commitTimestamp < PAUSER.deployTimestamp


def test_entries_are_written_sorted_so_two_deploys_collide_as_additions(tmp_path):
    # Racing deploys then conflict as two disjoint additions a human resolves by eye, rather than as a
    # reordering of the whole file.
    second = Baseline(**{**PAUSER.__dict__, "address": "0x0000000000000000000000000000000000000001"})
    write_baselines(tmp_path, add(add({}, PAUSER), second))

    written = list(json.loads((tmp_path / RECORD).read_text())["baselines"])

    assert written == sorted(written)


def test_the_file_ends_with_a_newline(tmp_path):
    write_baselines(tmp_path, add({}, PAUSER))

    assert (tmp_path / RECORD).read_text().endswith("}\n")


# ── the compiler input beside the commit ───────────────────────────────────────────────────────────
#
# A commit alone leaves the build to whatever the machine running it has: the compiler comes from the
# pragma and whatever versions are installed, and the settings from one forge release's reading of that
# commit's foundry.toml. Measured: one deployed contract's explorer record says `prague` where a
# rebuild here chose `osaka`, and both build the deployed code. So a baseline states what proved it -
# the compiler, solc's settings, the blob id of every source the build read, and the submodule commit
# holding each blob that lives in one, since a blob id resolves only where the object is.


def test_the_compiler_input_is_part_of_the_record(tmp_path):
    write_baselines(tmp_path, add({}, PAUSER))

    fields = next(iter(json.loads((tmp_path / RECORD).read_text())["baselines"].values()))

    assert fields["compiler"] == "0.8.30+commit.73712a01"
    assert fields["settings"]["evmVersion"] == "cancun", "the EVM version no pragma pins"
    assert fields["settings"]["remappings"], "remappings decide which file each import resolves to"
    assert fields["sources"]["lib/bao-base/src/ERC165.sol"] == "e" * 40, "a dependency, by blob id"
    assert fields["submodules"]["lib/bao-base"] == "f" * 40, "the repository that holds that blob"


def test_a_record_that_cannot_say_what_built_it_is_refused(tmp_path):
    # The gap this record exists to close, so it is not silently readable as "built by anything".
    without = {spelling: value for spelling, value in _written(PAUSER).items() if spelling != "settings"}
    (tmp_path / RECORD).write_text(
        json.dumps({"schemaVersion": SCHEMA_VERSION, "baselines": {key(PAUSER.chainId, PAUSER.address): without}})
    )

    with pytest.raises(KeyError) as refused:
        read_baselines(tmp_path)

    assert "settings" in str(refused.value), "the refusal names the field that is missing"


def test_a_different_compiler_input_for_one_address_is_refused(tmp_path):
    # Same rule as the commit: the artefact never changed, so two claims about what built it cannot
    # both be true, and which is true is a question about the chain.
    other = Baseline(**{**PAUSER.__dict__, "settings": {**SETTINGS, "evmVersion": "prague"}})

    with pytest.raises(Conflict):
        add(add({}, PAUSER), other)


def _written(baseline: Baseline) -> dict:
    """The record's own spelling of one baseline, taken from the file it writes."""
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        write_baselines(Path(directory), {key(baseline.chainId, baseline.address): baseline})
        return next(iter(json.loads((Path(directory) / RECORD).read_text())["baselines"].values()))


# ── the tags a record derives, named by their deploys ───────────────────────────────────────────────
#
# One tag per state file and commit. A state file lives at `deployments/<chain>/<file>.json`, so the name
# starts with that path, directory and suffix removed, and ends with the deploy's first block time, its
# colons - which git forbids in a ref name - as hyphens. Derivation rather than convention: "does this tag
# match the record" is string equality, and plain `git tag -l` lists a state file's deploys in time order.


def test_a_tag_is_named_by_its_deploys_first_block_time():
    # Two contracts from one commit into one state file are one tag, named by the earlier block.
    from dataclasses import replace

    from bao_base.deployment_baselines import derived_tags

    later = replace(
        PAUSER, address="0x" + "cc" * 20, deployBlock=PAUSER.deployBlock + 5, deployTimestamp="2026-03-21T13:42:00Z"
    )

    assert list(derived_tags([later, PAUSER])) == [f"deploy/mainnet/state@{PAUSER.deployTimestamp.replace(':', '-')}"]


def test_tag_names_sort_in_deploy_order():
    # Three deploys into one state file, from three commits: listed by name, they come in deploy order.
    from dataclasses import replace

    from bao_base.deployment_baselines import derived_tags, tag_date

    deploys = [
        replace(deployed_at(block, when), commit=letter * 40)
        for block, when, letter in (
            (300, "2026-03-23T09:00:00Z", "c"),
            (100, "2026-01-04T10:51:23Z", "a"),
            (200, "2026-02-11T17:11:59Z", "b"),
        )
    ]

    by_name = sorted(derived_tags(deploys).items())

    assert [tag_date(built) for _, built in by_name] == [
        "2026-01-04T10:51:23Z",
        "2026-02-11T17:11:59Z",
        "2026-03-23T09:00:00Z",
    ]


def test_two_commits_deployed_in_one_second_into_one_state_file_are_told_apart():
    # Their deploys would name one tag; each name gains its commit's 10 characters instead.
    from dataclasses import replace

    from bao_base.deployment_baselines import derived_tags

    one = replace(PAUSER, commit="a" * 40)
    other = replace(PAUSER, address="0x" + "cc" * 20, commit="b" * 40)

    when = PAUSER.deployTimestamp.replace(":", "-")
    assert list(derived_tags([one, other])) == [
        f"deploy/mainnet/state@{when}@{'a' * 10}",
        f"deploy/mainnet/state@{when}@{'b' * 10}",
    ]


def test_a_library_a_recorded_contract_links_makes_no_tag_of_its_own():
    # A library created days earlier by a test run, from another commit, names no deploy of the state file: only the
    # contract that links it makes a tag.
    from dataclasses import replace

    from bao_base.deployment_baselines import derived_tags

    library = replace(
        PAUSER,
        address="0x" + "bb" * 20,
        contractType="Config_v1",
        commit="b" * 40,
        deployBlock=PAUSER.deployBlock - 20000,
        deployTimestamp="2026-03-18T10:00:00Z",
    )
    linking = replace(PAUSER, libraries={"src/Config_v1.sol:Config_v1": "0x" + "BB" * 20})

    tags = derived_tags([library, linking])

    assert list(tags) == [f"deploy/mainnet/state@{PAUSER.deployTimestamp.replace(':', '-')}"]
    assert [baseline.address for built in tags.values() for baseline in built] == [PAUSER.address]


def test_a_library_does_not_date_its_runs_tag():
    # Created at the start of the run, from the run's commit, a library leaves the tag named by the contract's time.
    from dataclasses import replace

    from bao_base.deployment_baselines import derived_tags

    library = replace(
        PAUSER,
        address="0x" + "bb" * 20,
        contractType="Config_v1",
        deployBlock=PAUSER.deployBlock - 5,
        deployTimestamp="2026-03-21T13:40:23Z",
    )
    linking = replace(PAUSER, libraries={"src/Config_v1.sol:Config_v1": library.address})

    tags = derived_tags([library, linking])

    assert list(tags) == [f"deploy/mainnet/state@{PAUSER.deployTimestamp.replace(':', '-')}"]
    assert [baseline.address for built in tags.values() for baseline in built] == [PAUSER.address]


def test_each_label_added_goes_at_the_end(tmp_path):
    # The person's file holds a deploy of January and one of May written on several lines. The entries added for
    # deploys of February and April go after every line of theirs, the earlier deploy first though its name sorts
    # last, and every line the person wrote stays as it was.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    theirs = (
        "# Our deployments.\n"
        '"deploy/mainnet/state@2026-01-04T10-51-23Z" = "January"\n'
        '"deploy/mainnet/state@2026-05-23T09-00-00Z" = """\nMay\n\nin two paragraphs\n"""\n'
    )
    (tmp_path / LABELS).write_text(theirs)
    february = replace(PAUSER, commit="b" * 40, deployTimestamp="2026-02-11T17:11:59Z")
    april = replace(
        PAUSER,
        address="0x" + "cc" * 20,
        stateFiles=["deployments/mainnet/other.json"],
        commit="c" * 40,
        deployTimestamp="2026-04-01T00:00:00Z",
    )
    derived = derived_tags([april, february])

    add_labels(tmp_path, list(derived), {}, derived, {})

    assert (tmp_path / LABELS).read_text() == (
        theirs
        + '"deploy/mainnet/state@2026-02-11T17-11-59Z" = ""\n'
        + '"deploy/mainnet/other@2026-04-01T00-00-00Z" = ""\n'
    )


def test_removing_a_label_keeps_every_other_line(tmp_path):
    # An entry goes whole, on as many lines as its value takes, and only when its name and its words are both those
    # asked for. The header, a comment between entries, a comment after a value and each entry kept stay byte for
    # byte.
    header = "# Our deployments.\n# In our words.\n\n"
    january = '"deploy/mainnet/state@2026-01-04T10-51-23Z" = "January"\n'
    between = "# the next one took two attempts\n"
    march = '"deploy/mainnet/state@2026-03-23T09-00-00Z" = """\nMarch\n\nin two paragraphs\n"""\n'
    april = "\"deploy/mainnet/state@2026-04-01T00-00-00Z\" = 'April' # as planned\n"
    ending = "\n# more to come\n"
    labels = tmp_path / LABELS
    labels.write_text(header + january + between + march + april + ending)

    assert remove_labels(tmp_path, {"deploy/mainnet/state@2026-04-01T00-00-00Z": "other words"}) == []
    assert labels.read_text() == header + january + between + march + april + ending

    assert remove_labels(tmp_path, {"deploy/mainnet/state@2026-03-23T09-00-00Z": "March\n\nin two paragraphs\n"}) == [
        "deploy/mainnet/state@2026-03-23T09-00-00Z"
    ]
    assert labels.read_text() == header + january + between + april + ending

    both = {
        "deploy/mainnet/state@2026-04-01T00-00-00Z": "April",
        "deploy/mainnet/state@2026-01-04T10-51-23Z": "January",
    }
    assert remove_labels(tmp_path, both) == [
        "deploy/mainnet/state@2026-01-04T10-51-23Z",
        "deploy/mainnet/state@2026-04-01T00-00-00Z",
    ]
    assert labels.read_text() == header + between + ending


@pytest.mark.parametrize(
    "words",
    [
        'a "quoted" word, a \\ backslash and a \x7f',
        'the title\n\na body with "quotes", a \\ backslash,\na \x7f and three """ quotes\n',
    ],
    ids=["one line", "several lines"],
)
def test_a_label_added_reads_back_as_written(tmp_path, words):
    # A label carried to a deploy's new name is written so that TOML reads the same words back: quotes, a
    # backslash, DEL, which TOML reads only escaped, and several lines.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    derived = derived_tags([PAUSER])
    (tag,) = derived
    earlier = {f"deploy/mainnet/state@{PAUSER.commit[:10]}": words}

    assert add_labels(tmp_path, [tag], earlier, derived, {}) == {tag: words}

    assert tomllib.loads((tmp_path / LABELS).read_text()) == {tag: words}


def test_a_baseline_whose_address_no_state_file_holds_is_named_by_none():
    # Three recorded contracts. A state file names the first. No entry holds the second's address. A state file
    # holds the third's address on another chain. The last two are named by no state file; the first is in step.
    here, gone, elsewhere = (replace(PAUSER, address="0x" + digit * 40) for digit in "123")
    record = {key(1, baseline.address): baseline for baseline in (here, gone, elsewhere)}
    entries = [_entry(1, here.address), _entry(10, elsewhere.address)]

    assert out_of_step(record, entries) == ([gone, elsewhere], [])


def test_a_baseline_stays_while_a_state_file_of_no_chain_holds_its_address():
    # A state file that gives no usable chain id holds the address, in other letter case. The address may be this
    # chain's, so the baseline is not called unnamed, and its state files are left as they are.
    recorded = replace(PAUSER, address="0x" + "Ab" * 20)
    record = {key(1, recorded.address): recorded}

    assert out_of_step(record, [_entry(None, "0x" + "aB" * 20)]) == ([], [])


def test_a_baseline_names_the_state_files_that_name_its_address_now():
    # Recorded for a state file that names it no more; two others name its address, one of them twice. It is out of
    # step, with the files that name it, each once, in the order read. A baseline that lists the files that name it
    # in another order is in step.
    renamed, second = "deployments/mainnet/renamed.json", "deployments/mainnet/second.json"
    moved = replace(PAUSER, address="0x" + "11" * 20, stateFiles=["deployments/mainnet/before.json"])
    settled = replace(PAUSER, address="0x" + "22" * 20, stateFiles=[second, renamed])
    record = {key(1, baseline.address): baseline for baseline in (moved, settled)}
    entries = [
        replace(_entry(1, address), manifest=state_file)
        for state_file in (renamed, second, renamed)
        for address in (moved.address, settled.address)
    ]

    assert out_of_step(record, entries) == ([], [(moved, [renamed, second])])


def test_a_baseline_two_state_files_claim_is_in_a_tag_for_each():
    # 44 of the aggregators' addresses are in two manifests, and one commit serves several files - so the
    # state file, not the commit alone, is what a tag is for.
    from bao_base.deployment_baselines import derived_tags

    both = Baseline(
        **{
            **PAUSER.__dict__,
            "stateFiles": ["deployments/mainnet/v3-aggregators.json", "deployments/mainnet/v3-oracles.json"],
        }
    )

    when = PAUSER.deployTimestamp.replace(":", "-")
    assert list(derived_tags([both])) == [f"deploy/mainnet/v3-aggregators@{when}", f"deploy/mainnet/v3-oracles@{when}"]


# ── fetching tags: origin's deployment tags replace a clone's own ───────────────────────────────────
#
# One fetch serves `verify-audit --pull`. A deployment tag corrected in one clone has to
# reach every other, and a plain `git fetch --tags` refuses to replace a tag a clone already holds - it
# exits 1 with "would clobber existing tag". Origin's version wins only for the deployment tags, whose
# names the record derives. Any other tag a clone holds is its owner's, so a clash there is still refused.


def clone_of(remote: Path, into: Path) -> Path:
    subprocess.run(["git", "clone", "-q", str(remote), str(into)], check=True, capture_output=True)
    git(into, "config", "user.email", "t@t")
    git(into, "config", "user.name", "test")
    return into


def fetch_tags(where: Path) -> subprocess.CompletedProcess:
    from bao_base.deployment_baselines import FETCH_TAGS

    return subprocess.run(["git", *FETCH_TAGS], cwd=where, capture_output=True, text=True)


def named(where: Path, tag: str) -> tuple[str, str]:
    """The object `tag` names here and that object's kind: a tag object when annotated, a commit when not."""
    found = subprocess.run(
        ["git", "for-each-ref", "--format=%(objectname) %(objecttype)", f"refs/tags/{tag}"],
        cwd=where,
        capture_output=True,
        text=True,
    ).stdout.split()
    return (found[0], found[1]) if found else ("", "")


def test_the_tag_fetch_takes_origins_version_of_a_deployment_tag(repo, tmp_path):
    # This clone holds the lightweight tag an older tool made; another clone corrected it on origin.
    other = clone_of(tmp_path / "remote.git", tmp_path / "other")
    tag = "deploy/mainnet/state@2026-01-03T00-00-00Z"
    git(repo, "tag", tag)
    git(other, "tag", "-a", tag, "-m", "corrected", head(repo))
    git(other, "push", "-q", "origin", f"refs/tags/{tag}")

    fetched = fetch_tags(repo)

    assert fetched.returncode == 0, fetched.stderr
    assert named(repo, tag) == named(other, tag), "origin's annotated tag, the very object"
    assert named(repo, tag)[1] == "tag"


def test_the_tag_fetch_still_refuses_a_clash_outside_deployment_tags(repo, tmp_path):
    # A tag outside `deploy/` is somebody's own, so which version is right is not this fetch's to decide.
    other = clone_of(tmp_path / "remote.git", tmp_path / "other")
    git(repo, "tag", "private-note")
    git(other, "tag", "-a", "private-note", "-m", "theirs")
    git(other, "push", "-q", "origin", "refs/tags/private-note")
    mine = named(repo, "private-note")

    fetched = fetch_tags(repo)

    assert fetched.returncode != 0, "the clash is reported, not settled"
    assert named(repo, "private-note") == mine, "and this clone's own tag is kept"


def test_the_tag_fetch_brings_down_a_new_tag(repo, tmp_path):
    # Both kinds arrive: a deployment tag, and any other tag origin has.
    other = clone_of(tmp_path / "remote.git", tmp_path / "other")
    deployment = "deploy/mainnet/state@2026-01-03T00-00-00Z"
    git(other, "tag", "-a", deployment, "-m", "made elsewhere", head(repo))
    git(other, "tag", "-a", "v1.0.0", "-m", "a release", head(repo))
    git(other, "push", "-q", "origin", f"refs/tags/{deployment}", "refs/tags/v1.0.0")

    fetched = fetch_tags(repo)

    assert fetched.returncode == 0, fetched.stderr
    assert named(repo, deployment) == named(other, deployment)
    assert named(repo, "v1.0.0") == named(other, "v1.0.0")


# ── what a deployment tag says, and the date it carries ─────────────────────────────────────────────
#
# Under the person's label, the tool's lines - git trailers - say which blocks the deploy spans and where
# the commit falls against it, which is the very comparison the search's two passes make. All of it is read
# from the record. The tag is dated as its deploy's first block, so it says when the deploy ran.


def deployed_at(block: int, when: str, committed: str = PAUSER.commitTimestamp) -> Baseline:
    """PAUSER, as if deployed in `block` at `when` from a commit made at `committed`."""
    from dataclasses import replace

    return replace(PAUSER, deployBlock=block, deployTimestamp=when, commitTimestamp=committed)


def test_the_message_is_the_label_then_the_tools_trailers():
    # The label leads, so it is what `git tag -n` and GitHub show; the tool's three trailers end the message.
    from bao_base.deployment_baselines import tag_message

    message = tag_message([PAUSER], "the pauser")

    assert message == (
        "the pauser\n"
        "\n"
        f"Deployed-in: block {PAUSER.deployBlock}\n"
        "Committed: before the deploy\n"
        "Recorded-in: deployed.json"
    ), message


def test_a_label_of_several_lines_leads_the_message_whole():
    # The title, the blank line and the body are the person's, as written; the trailers follow a blank line.
    from bao_base.deployment_baselines import tag_message

    message = tag_message([PAUSER], "the pauser\n\nfirst line of the body\nsecond line of the body")

    assert message == (
        "the pauser\n"
        "\n"
        "first line of the body\n"
        "second line of the body\n"
        "\n"
        f"Deployed-in: block {PAUSER.deployBlock}\n"
        "Committed: before the deploy\n"
        "Recorded-in: deployed.json"
    ), message


def test_blank_lines_around_a_label_are_not_in_the_message():
    # A TOML multi-line string closed on its own line ends with a line break, which is no part of the words.
    from bao_base.deployment_baselines import tag_message

    message = tag_message([PAUSER], "\nthe pauser\n\nits body\n")

    assert message.startswith("the pauser\n\nits body\n\nDeployed-in: "), message


def test_the_message_names_the_first_and_last_block_of_several():
    # Given out of order: the first and last are the lowest and highest block.
    from bao_base.deployment_baselines import tag_message

    message = tag_message(
        [
            deployed_at(300, "2026-03-21T15:00:00Z"),
            deployed_at(100, "2026-03-21T13:00:00Z"),
            deployed_at(200, "2026-03-21T14:00:00Z"),
        ],
        "three",
    )

    assert "\nDeployed-in: blocks 100 to 300\n" in message, message


def test_the_message_says_the_commit_came_before_the_deploy():
    # The ordinary case, and the search's first pass: the commit is the tree that was checked out.
    from bao_base.deployment_baselines import tag_message

    message = tag_message([PAUSER], "the pauser")

    assert "\nCommitted: before the deploy\n" in message, message


def test_the_message_says_the_commit_came_after_the_deploy():
    # The search's second pass: the deploy ran from changes that were committed only afterwards.
    from bao_base.deployment_baselines import tag_message

    message = tag_message([deployed_at(100, "2026-03-21T13:00:00Z", "2026-03-22T00:00:00Z")], "late")

    assert "\nCommitted: after the deploy, which ran from changes not yet committed\n" in message, message


def test_the_message_says_the_commit_came_during_the_deploy():
    # Later than the first contract and no later than the last: neither before nor after the whole deploy.
    from bao_base.deployment_baselines import tag_message

    message = tag_message(
        [
            deployed_at(100, "2026-03-21T13:00:00Z", "2026-03-21T14:00:00Z"),
            deployed_at(200, "2026-03-21T15:00:00Z", "2026-03-21T14:00:00Z"),
        ],
        "midway",
    )

    assert "\nCommitted: during the deploy\n" in message, message


def test_every_line_the_tool_adds_fits_72_characters():
    # The limit the person's lines are held to holds for the tool's own, at their longest: nine-digit blocks,
    # and a commit made after the deploy.
    from bao_base.deployment_baselines import tag_message

    message = tag_message(
        [
            deployed_at(100_000_000, "2026-03-21T13:00:00Z", "2026-03-22T00:00:00Z"),
            deployed_at(999_999_999, "2026-03-21T15:00:00Z", "2026-03-22T00:00:00Z"),
        ],
        "late",
    )

    added = message.split("\n")[2:]
    assert len(added) == 3 and all(len(line) <= 72 for line in added), added


def test_the_tag_is_dated_by_its_first_contracts_block():
    from bao_base.deployment_baselines import tag_date

    dated = tag_date([deployed_at(200, "2026-03-21T15:00:00Z"), deployed_at(100, "2026-03-21T13:00:00Z")])

    assert dated == "2026-03-21T13:00:00Z"


# ── what is printed for a label in error ────────────────────────────────────────────────────────────
#
# A tag's name gives its deploy's time and nothing else. So a tag whose label has no words - no entry, or an
# empty one - is reported with what the record and the history hold of its deploy, for the person writing the
# label: the blocks it spans, the contracts it covers, and the commit that added its first contract to the state
# file. That commit is made after the deploy, to record it, so its subject names the deploy. The tag's own commit
# is the one the deploy ran from, whose subject describes the step before.

STATE_FILE = PAUSER.stateFiles[0]
PAUSER_TAG = f"deploy/mainnet/state@{PAUSER.deployTimestamp.replace(':', '-')}"


def state_file_committed(repo: Path, holding: dict, subject: str) -> str:
    """A commit with `subject` in which the state file is `holding`. Returns the commit."""
    state = repo / STATE_FILE
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps(holding))
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", subject)
    return head(repo)


def reported(repo: Path, record: list[Baseline], labels: dict[str, object]) -> list[str]:
    """The lines that report the labels in error, for the tags `record` derives and the entries of `labels`."""
    derived = derived_tags(record)
    return label_error_lines(repo, label_errors(labels, derived), labels, derived)


def test_a_tag_with_no_label_is_reported_with_the_blocks_its_deploy_spans(repo):
    # The tag's own line, then its deploy's first and last block, as the tag's message gives them.
    record = [
        replace(deployed_at(107, "2026-03-21T13:02:00Z"), address="0x" + "bb" * 20),
        deployed_at(100, "2026-03-21T13:00:00Z"),
    ]

    lines = reported(repo, record, {})

    assert lines[0] == "  deploy/mainnet/state@2026-03-21T13-00-00Z: no label in deployed-labels.toml", lines
    assert "    deployed in blocks 100 to 107" in lines, lines


def test_a_tag_with_an_empty_label_is_reported_with_its_contracts_counted_by_type(repo):
    # An entry `--write` added that nobody has filled in. The types are in name order, each with how many.
    record = [
        replace(PAUSER, address="0x" + "b1" * 20, contractType="StabilityPool_v3"),
        replace(PAUSER, address="0x" + "b2" * 20, contractType="Minter_v3"),
        replace(PAUSER, address="0x" + "b3" * 20, contractType="StabilityPool_v3"),
    ]

    lines = reported(repo, record, {PAUSER_TAG: ""})

    assert lines[0] == f"  {PAUSER_TAG}: its label is empty", lines
    assert "    covering 3 contract(s): 1 Minter_v3, 2 StabilityPool_v3" in lines, lines


def test_a_tag_with_no_label_is_reported_with_the_commit_that_added_its_first_contract(repo):
    # The line gives the oldest commit whose state file holds the deploy's first contract, however the file spells
    # the address. It is not the commit the deploy ran from, which the record names. It is not a later commit that
    # mentions the address again, nor the commit that added the deploy's last contract.
    first = deployed_at(100, "2026-03-21T13:00:00Z")
    later = replace(deployed_at(107, "2026-03-21T13:02:00Z"), address="0x" + "bb" * 20)
    in_the_file = first.address.lower()
    assert in_the_file != first.address, "the state file and the record spell the address differently"
    ran_from = state_file_committed(repo, {}, "the step before the deploy")
    recording = state_file_committed(repo, {"implementations": {in_the_file: {}}}, "silver emptier deploy")
    state_file_committed(
        repo,
        {
            "implementations": {in_the_file: {}, later.address: {}},
            "proxies": {"0x" + "cc" * 20: {"implementation": in_the_file}},
        },
        "the last contract, and a proxy running the first",
    )

    lines = reported(repo, [replace(first, commit=ran_from), replace(later, commit=ran_from)], {})

    wanted = f"    its first contract was added to {STATE_FILE} by {recording[:10]}: silver emptier deploy"
    assert wanted in lines, lines


def test_a_first_contract_in_no_commit_of_the_state_file_is_reported_as_that(repo):
    # A deploy whose state file is not committed: there is no commit to name, and the line says so.
    lines = reported(repo, [PAUSER], {})

    assert f"    its first contract is in no commit of {STATE_FILE}" in lines, lines


def test_a_label_with_words_in_error_is_reported_on_one_line(repo):
    # The person who wrote the words knows the deploy, so a title GitHub would cut is reported alone.
    lines = reported(repo, [PAUSER], {PAUSER_TAG: "t" * 73})

    assert lines == [f"  {PAUSER_TAG}: its line 1 is 73 characters, over 72"], lines


def test_an_empty_entry_naming_no_derived_tag_is_reported_on_one_line(repo):
    # An entry for a tag the record does not derive has no deploy to describe, empty or not.
    stray = "deploy/mainnet/state@2020-01-01T00-00-00Z"

    lines = reported(repo, [PAUSER], {PAUSER_TAG: "the pauser", stray: ""})

    assert lines == [f"  {stray}: names no tag the record derives"], lines


def test_no_label_in_error_is_reported_on_no_line(repo):
    assert reported(repo, [PAUSER], {PAUSER_TAG: "the pauser"}) == []


def test_each_tag_with_no_label_is_followed_by_its_own_deploy(repo):
    # Two deploys from two commits, half an hour apart, each of one contract in one block: each tag's line is
    # followed by its own three, so the person can tell the two apart.
    silver = replace(deployed_at(100, "2026-03-21T13:00:00Z"), contractType="Silver_Emptier")
    gold = replace(
        deployed_at(250, "2026-03-21T13:30:00Z"), address="0x" + "bb" * 20, commit="c" * 40, contractType="Gold_Emptier"
    )
    recorded_silver = state_file_committed(repo, {"implementations": {silver.address: {}}}, "silver emptier deploy")
    recorded_gold = state_file_committed(
        repo, {"implementations": {silver.address: {}, gold.address: {}}}, "gold emptier deployed"
    )

    lines = reported(repo, [gold, silver], {})

    assert lines == [
        "  deploy/mainnet/state@2026-03-21T13-00-00Z: no label in deployed-labels.toml",
        "    deployed in block 100",
        "    covering 1 contract(s): 1 Silver_Emptier",
        f"    its first contract was added to {STATE_FILE} by {recorded_silver[:10]}: silver emptier deploy",
        "  deploy/mainnet/state@2026-03-21T13-30-00Z: no label in deployed-labels.toml",
        "    deployed in block 250",
        "    covering 1 contract(s): 1 Gold_Emptier",
        f"    its first contract was added to {STATE_FILE} by {recorded_gold[:10]}: gold emptier deployed",
    ], lines


# ── a tag of the tool's that the record does not derive ─────────────────────────────────────────────
#
# A deploy leaves the record when its state file leaves `deployments/`, or when the state file stops naming its
# contracts. The record then derives no tag for it, so its tag is stale. Only a tag named as the tool names one
# counts: any other under `deploy/` is a person's, and the tool deletes none but an old name of a tag the record
# derives. The tool deletes such a tag where that loses nothing: every copy is the tool's own, and origin holds
# its commit by a branch or by a tag that stays. Where it cannot judge, it keeps the tag until it can.

GONE = "deploy/mainnet/retired.state@2025-06-01T00-00-00Z"
# As the tool annotates a tag: the person's label, then its own lines, the last naming the record.
THE_TOOLS_WORDS = "a retired deploy\n\nRecorded-in: deployed.json"


def test_a_tag_of_the_tools_whose_state_file_is_gone_is_stale(repo):
    # Named as the tool names a tag, with and without the commit that tells two deploys of one second apart, for
    # a state file `deployments/` does not hold and the record names no contract of. Whether `deprecated/` holds
    # the file makes no difference.
    same_second = f"{GONE}@0123456789"
    git(repo, "tag", GONE)
    git(repo, "tag", same_second)

    assert stale_tags(repo, [PAUSER]) == [GONE, same_second]

    parked = repo / "deprecated" / "deployments" / "mainnet" / "retired.state.json"
    parked.parent.mkdir(parents=True)
    parked.write_text("{}\n")
    assert stale_tags(repo, [PAUSER]) == [GONE, same_second]


def test_a_tag_of_the_tools_whose_state_file_holds_no_recorded_contract_is_the_tools_to_delete(repo):
    # The state file is in `deployments/`, and the record holds no contract of it, as after its last entry is
    # removed. Its tag, named and worded as the tool's, is stale. Origin's main holds its commit, so the tool
    # deletes it, and says what is true of its state file.
    state_file = repo / "deployments" / "mainnet" / "retired.state.json"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("{}\n")
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)

    assert stale_tags(repo, [PAUSER]) == [GONE]
    assert gone_tags(repo, [PAUSER], {}, {"refs/heads/main": head(repo)}) == {
        GONE: Gone("the record holds no contract of its state file, deployments/mainnet/retired.state.json", "", False)
    }


def test_a_tag_of_the_tools_on_a_commit_the_record_derives_no_tag_for_is_the_tools_to_delete(repo):
    # The record holds a contract of the state file, built from another commit than this tag's, as after the
    # entry of the tag's own contract is removed. The record derives no tag in its place. It is named and worded
    # as the tool's, and origin's main holds its commit, so the tool deletes it.
    left = "deploy/mainnet/state@2025-06-01T00-00-00Z"
    git(repo, "tag", "-a", left, "-m", THE_TOOLS_WORDS)

    assert replaced_tags(repo, [PAUSER]) == {}
    assert gone_tags(repo, [PAUSER], {}, {"refs/heads/main": head(repo)}) == {
        left: Gone(
            f"the record holds contracts of its state file, {STATE_FILE}, and derives no tag of this name", "", False
        )
    }


def test_a_tag_under_a_recorded_state_file_not_named_as_the_tool_names_one_is_not_the_tools_to_judge(repo):
    # Under a state file the record holds contracts of, on a commit the record derives no tag for: one named by a
    # commit, as the first deployment tags were, and one named by hand. Each is stale. Neither is named as the tool
    # names a tag, so the tool does not judge it for deletion.
    by_commit, by_hand = "deploy/mainnet/state@0123456789", "deploy/mainnet/state@by-hand"
    git(repo, "tag", by_commit)
    git(repo, "tag", by_hand)

    assert stale_tags(repo, [PAUSER]) == [by_commit, by_hand]
    assert gone_tags(repo, [PAUSER], {}, {"refs/heads/main": head(repo)}) == {}


def test_a_tag_not_in_the_tools_name_form_is_never_stale(repo):
    # A person's tag under `deploy/`: a release name, lightweight or annotated, and names under a state file
    # that is gone which end otherwise than with the deploy's time.
    git(repo, "tag", "deploy/harbor-1.0")
    git(repo, "tag", "-a", "deploy/harbor-1.0.1", "-m", "a release")
    git(repo, "tag", "deploy/mainnet/retired.state@by-hand")
    git(repo, "tag", "deploy/mainnet/retired.state@0123456789")
    git(repo, "tag", f"{GONE}-rc1")

    assert stale_tags(repo, [PAUSER]) == []


def test_a_tag_the_record_derives_is_not_stale_though_its_state_file_is_gone(repo):
    # The record names the pauser's state file, which this repository does not hold. The tag it derives stays.
    (derived,) = derived_tags([PAUSER])
    git(repo, "tag", derived)

    assert stale_tags(repo, [PAUSER]) == []


def test_a_gone_tag_of_a_derived_tags_time_on_its_commit_is_replaced_by_it(repo):
    # The state file was renamed: on the old tag's commit the record derives a tag of the same time, under the
    # name of the state file that names the contract now. The old name is replaced by it, as an old name under
    # one state file is, so it is not judged as the tag of a deployment that is gone.
    recorded = replace(PAUSER, commit=head(repo))
    (derived,) = derived_tags([recorded])
    old = derived.replace("deploy/mainnet/state@", "deploy/mainnet/before.state@")
    git(repo, "tag", "-a", old, "-m", THE_TOOLS_WORDS)

    assert replaced_tags(repo, [recorded]) == {old: derived}
    assert gone_tags(repo, [recorded], {}, {"refs/heads/main": head(repo)}) == {}


def test_a_gone_tag_of_another_deploy_or_with_a_persons_words_is_not_replaced(repo):
    # Three tags of state files that are gone. One is of another time on the derived tag's commit. One is of its
    # time, with a person's words. One is of its time on another commit. None is the tool's tag of the deploy the
    # record derives a tag for, so none is replaced.
    recorded = replace(PAUSER, commit=head(repo))
    (derived,) = derived_tags([recorded])
    when = derived.partition("@")[2]
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)
    git(repo, "tag", "-a", f"deploy/mainnet/mine.state@{when}", "-m", "my own notes")
    git(repo, "commit", "-q", "--allow-empty", "-m", "another commit")
    git(repo, "tag", "-a", f"deploy/mainnet/before.state@{when}", "-m", THE_TOOLS_WORDS)

    assert replaced_tags(repo, [recorded]) == {}


def test_a_gone_tag_is_not_replaced_where_two_derived_tags_share_its_time_and_commit(repo):
    # Two state files name the contract, so the record derives two tags of one time on one commit. Which of them
    # the old name stands for cannot be told, so it is not replaced, and is judged as the tag of a deployment that
    # is gone.
    recorded = replace(
        PAUSER, commit=head(repo), stateFiles=["deployments/mainnet/state.json", "deployments/mainnet/second.json"]
    )
    when = next(iter(derived_tags([recorded]))).partition("@")[2]
    old = f"deploy/mainnet/before.state@{when}"
    git(repo, "tag", "-a", old, "-m", THE_TOOLS_WORDS)

    assert replaced_tags(repo, [recorded]) == {}
    assert list(gone_tags(repo, [recorded], {}, {"refs/heads/main": head(repo)})) == [old]


def test_a_tag_named_by_its_commit_is_replaced_after_its_state_file_is_renamed(repo):
    # Named by its state file and its commit alone, as the first deployment tags were. The state file is not in
    # `deployments/`, and the record derives one tag on that commit, under the name of the file beside it. That tag
    # keeps the commit, so it replaces the old name, which is not judged as the tag of a deployment that is gone.
    recorded = replace(PAUSER, commit=head(repo))
    (derived,) = derived_tags([recorded])
    old = f"deploy/mainnet/before@{head(repo)[:10]}"
    git(repo, "tag", old)

    assert stale_tags(repo, [recorded]) == [old]
    assert replaced_tags(repo, [recorded]) == {old: derived}
    assert gone_tags(repo, [recorded], {}, {"refs/heads/main": head(repo)}) == {}


def test_a_tag_named_by_its_commit_is_replaced_by_the_tag_of_its_own_folder(repo):
    # One commit's build is deployed on two chains, so the record derives a tag on it for each. The old name is of a
    # state file in mainnet's folder, so mainnet's tag replaces it.
    recorded = replace(PAUSER, commit=head(repo))
    elsewhere = replace(recorded, chainId=8453, chain="base", stateFiles=["deployments/base/state.json"])
    (derived,) = derived_tags([recorded])
    old = f"deploy/mainnet/before@{head(repo)[:10]}"
    git(repo, "tag", old)

    assert len(derived_tags([recorded, elsewhere])) == 2
    assert replaced_tags(repo, [recorded, elsewhere]) == {old: derived}


def test_a_tag_named_by_its_commit_is_judged_as_gone_where_two_derived_tags_could_replace_it(repo):
    # Two state files of its folder have a tag on the commit. Which of them the old name stands for cannot be told,
    # so it is not replaced. Origin's main holds its commit, so the tool deletes it as the tag of a deployment that
    # is gone.
    recorded = replace(
        PAUSER, commit=head(repo), stateFiles=["deployments/mainnet/state.json", "deployments/mainnet/second.json"]
    )
    old = f"deploy/mainnet/before@{head(repo)[:10]}"
    git(repo, "tag", old)

    assert replaced_tags(repo, [recorded]) == {}
    assert gone_tags(repo, [recorded], {}, {"refs/heads/main": head(repo)}) == {
        old: Gone("its state file, deployments/mainnet/before.json, is not in deployments/", "", False)
    }


def test_a_tag_named_by_a_commit_its_folder_has_no_derived_tag_on_is_never_stale(repo):
    # The record derives a tag on the commit for another chain alone, so nothing says the name is an earlier one of
    # a tag the record derives. It is a person's, and is left alone.
    elsewhere = replace(
        PAUSER, commit=head(repo), chainId=8453, chain="base", stateFiles=["deployments/base/state.json"]
    )
    git(repo, "tag", f"deploy/mainnet/before@{head(repo)[:10]}")

    assert stale_tags(repo, [elsewhere]) == []


def test_a_tag_named_by_another_commit_than_the_one_it_is_on_is_not_replaced(repo):
    # The record derives a tag on the commit the name gives, and one on the commit the tag is on. The two disagree,
    # so neither is the tag's replacement.
    named = head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "another commit")
    recorded = [
        replace(PAUSER, commit=named),
        replace(PAUSER, address="0x" + "bb" * 20, commit=head(repo), deployTimestamp="2026-04-01T00:00:00Z"),
    ]
    git(repo, "tag", f"deploy/mainnet/before@{named[:10]}")

    assert len(derived_tags(recorded)) == 2
    assert replaced_tags(repo, recorded) == {}


def test_a_tag_named_by_its_commit_with_a_persons_words_is_the_persons_to_delete(repo):
    # Annotated, with words the tool did not write: they would go with the tag, so the tool keeps it and says why.
    recorded = replace(PAUSER, commit=head(repo))
    old = f"deploy/mainnet/before@{head(repo)[:10]}"
    git(repo, "tag", "-a", old, "-m", "my own notes")

    assert replaced_tags(repo, [recorded]) == {}
    judged = gone_tags(repo, [recorded], {}, {"refs/heads/main": head(repo)})[old]
    assert "a message the tool did not write" in judged.kept and judged.yours, judged


def test_a_gone_tag_waits_for_a_commit_this_clone_has_not_fetched(repo):
    # The tag is on a commit origin's main does not reach, and origin lists a branch at a commit this clone has
    # not fetched: that branch may reach it, so the tool keeps the tag, as its own.
    pushed = head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "only here")
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)
    heads = {"refs/heads/main": pushed, "refs/heads/other": "f" * 40}

    judged = gone_tags(repo, [PAUSER], {}, heads)[GONE]

    assert "has not fetched" in judged.kept and head(repo)[:10] in judged.kept and not judged.yours, judged


def test_a_gone_tag_waits_for_a_copy_on_origin_this_clone_has_never_held(repo):
    # Origin's copy is another object than this clone's, never fetched, so its message cannot be read here.
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)
    origin = {GONE: Tag("e" * 40, head(repo))}

    judged = gone_tags(repo, [PAUSER], origin, {"refs/heads/main": head(repo)})[GONE]

    assert "never held" in judged.kept and not judged.yours, judged


# ── the deployment tags are origin's default branch's ───────────────────────────────────────────────
#
# Every branch shares the tags, and each branch has its own record. One record says what the tags are: the one at
# the tip of origin's default branch. So a checkout judges and changes a deployment tag only where that branch is
# checked out and reaches origin's tip of it. Any other checkout can be behind that record, ahead of it or both,
# and what its record does not derive says nothing of a tag.


def test_origins_default_branch_is_the_branch_its_head_names(tmp_path):
    # Origin's default branch is asked of origin, not taken to be called main: here it is `trunk`. The answer is
    # its name and the commit at its tip.
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "trunk", str(remote)], check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "trunk", str(work)], check=True, capture_output=True)
    git(work, "config", "user.email", "t@t")
    git(work, "config", "user.name", "test")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "commit", "-q", "--allow-empty", "-m", "pushed")
    git(work, "push", "-q", "origin", "trunk")

    assert origin_default_branch(work) == ("trunk", head(work))


def test_an_origin_that_holds_no_branch_names_no_default_branch(tmp_path):
    # An origin nothing was pushed to: its HEAD names a branch that does not exist yet, so it names none.
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True, capture_output=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", "-b", "main", str(work)], check=True, capture_output=True)
    git(work, "remote", "add", "origin", str(remote))

    assert origin_default_branch(work) is None
    assert off_default_branch(work) == "origin's HEAD names no branch"


def test_the_default_branch_holding_origins_tip_is_not_off_it(repo):
    # main is checked out at origin's tip of it, then one commit ahead: either way its record is the one the tags
    # follow.
    assert off_default_branch(repo) == ""

    git(repo, "commit", "-q", "--allow-empty", "-m", "not pushed")

    assert off_default_branch(repo) == ""


def test_another_branch_is_off_the_default_branch(repo):
    # A branch made from main, at the same commit: it is another branch, so the tags are not its to judge.
    git(repo, "switch", "-qc", "feature")

    assert off_default_branch(repo) == "feature is checked out, and origin's default branch is main"


def test_a_default_branch_behind_origins_is_off_it(repo, tmp_path):
    # Another clone pushed a commit to main. This clone has fetched it, and its main has not moved: its record
    # can be older than origin's, so the tags are not its to judge.
    other = clone_of(tmp_path / "remote.git", tmp_path / "other")
    git(other, "commit", "-q", "--allow-empty", "-m", "pushed by another clone")
    git(other, "push", "-q", "origin", "main")
    git(repo, "fetch", "-q", "origin")

    assert off_default_branch(repo) == f"this clone's main does not contain origin's, which is at {head(other)[:10]}"


def test_a_detached_head_is_off_the_default_branch_and_origin_is_not_asked(repo, tmp_path):
    # A checkout of a commit and no branch, as CI makes for a pull request, is off the default branch whatever
    # origin says. Origin is out of reach here, so an answer shows it was not asked.
    git(repo, "checkout", "-q", "--detach")
    git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))

    assert off_default_branch(repo) == "HEAD is detached"


def test_off_the_default_branch_cannot_be_said_when_origin_cannot_be_asked(repo, tmp_path):
    # On a branch, only origin can say whether it is the default one.
    git(repo, "remote", "set-url", "origin", str(tmp_path / "nowhere.git"))

    with pytest.raises(OriginUnanswered):
        off_default_branch(repo)


# ── a temporary tag keeps a deployed commit until a deployment tag is on it ──────────────────────────
#
# The deployment tags are made on the default branch, so a deploy recorded on another branch has none until that
# branch is merged. A branch moves, is squashed and is deleted, so until then a temporary tag keeps the deployed
# commit: `deploy-pending/<commit>`, lightweight, on the commit its name gives. A recorded commit is kept when a
# deployment tag is on it, and then needs no temporary one.

SECOND_TAG = "deploy/mainnet/state@2026-04-01T00-00-00Z"


def temporary(commit: str) -> str:
    """The name of the temporary tag that keeps `commit`."""
    return f"deploy-pending/{commit}"


def test_a_temporary_tag_is_named_by_the_commit_it_is_on(repo):
    # A temporary tag is a tag under the prefix that is named by the commit it is on, lightweight or annotated. One
    # on another commit than its name gives, or with any other name, is a person's.
    first = head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "another commit")
    second = head(repo)
    git(repo, "tag", temporary(first), first)
    git(repo, "tag", "-a", temporary(second), "-m", "words", second)
    git(repo, "tag", temporary("0" * 40), second)
    git(repo, "tag", "deploy-pending/review", second)

    held = held_tags(repo, "deploy-pending/")

    assert set(held) == {temporary(first), temporary(second), temporary("0" * 40), "deploy-pending/review"}
    assert pending_tags(held) == {temporary(first): first, temporary(second): second}


def test_a_recorded_commit_is_kept_by_a_deployment_tag_on_it_and_by_no_other_tag():
    # A commit the record derives a tag on is kept by any deployment tag on it, here a release's. A tag of
    # another kind on it keeps nothing, and neither does a deployment tag on another commit. A commit that is not
    # kept comes with each tag the record derives on it: two, where two state files name the contract.
    on_it, elsewhere = Tag(PAUSER.commit, PAUSER.commit), Tag("c" * 40, "c" * 40)
    twice = replace(PAUSER, stateFiles=[STATE_FILE, "deployments/mainnet/second.json"])
    second_files_tag = PAUSER_TAG.replace("/state@", "/second@")

    assert unkept_commits([PAUSER], {"deploy/harbor-1.0": on_it}) == {}
    assert unkept_commits([PAUSER], {"v1.0": on_it, "deploy/harbor-1.0": elsewhere}) == {PAUSER.commit: [PAUSER_TAG]}
    assert unkept_commits([PAUSER], {}) == {PAUSER.commit: [PAUSER_TAG]}
    assert unkept_commits([twice], {}) == {PAUSER.commit: [second_files_tag, PAUSER_TAG]}
    assert unkept_commits([], {}) == {}


def test_a_temporary_tag_is_made_on_each_unkept_commit_and_a_second_run_makes_none(repo):
    # Two deploys from two commits, and origin holds a deployment tag on neither. Each commit gets its temporary
    # tag, lightweight, named with the tag the record derives on the commit. A second run has none to make.
    first = replace(PAUSER, commit=head(repo))
    git(repo, "commit", "-q", "--allow-empty", "-m", "the second deploy's source")
    second = replace(PAUSER, address="0x" + "bb" * 20, commit=head(repo), deployTimestamp="2026-04-01T00:00:00Z")

    done = write_pending_tags(repo, [first, second], {}, making=True)

    assert done == Pending(
        [(temporary(first.commit), [PAUSER_TAG]), (temporary(second.commit), [SECOND_TAG])], [], []
    ), done
    assert named(repo, temporary(first.commit)) == (first.commit, "commit")
    assert named(repo, temporary(second.commit)) == (second.commit, "commit")
    assert write_pending_tags(repo, [first, second], {}, making=True) == Pending([], [], [])


def test_a_temporary_tag_is_made_lightweight_in_a_clone_set_to_sign_every_tag(repo):
    # git set to sign every tag (`tag.gpgSign`) wants a message for each tag it makes. The temporary tag is made
    # lightweight all the same: it has no message to sign.
    commit = head(repo)
    git(repo, "config", "tag.gpgSign", "true")

    done = write_pending_tags(repo, [replace(PAUSER, commit=commit)], {}, making=True)

    assert done == Pending([(temporary(commit), [PAUSER_TAG])], [], []), done
    assert named(repo, temporary(commit)) == (commit, "commit")


def test_a_temporary_tag_is_deleted_once_a_deployment_tag_here_and_there_is_on_its_commit(repo):
    # The temporary tag stays while a deployment tag is on its commit only on origin, or only here: this clone
    # has not taken the first, and origin does not hold the second. With one in both places it is deleted.
    commit = head(repo)
    recorded = replace(PAUSER, commit=commit)
    git(repo, "tag", temporary(commit))
    there = {"deploy/harbor-1.0": Tag(commit, commit)}

    assert write_pending_tags(repo, [recorded], there, making=True) == Pending([], [], [])
    git(repo, "tag", "deploy/harbor-1.0")
    assert write_pending_tags(repo, [recorded], {}, making=True) == Pending([], [], [])
    assert temporary(commit) in held_tags(repo, "deploy-pending/")

    assert write_pending_tags(repo, [recorded], there, making=True) == Pending([], [temporary(commit)], [])
    assert held_tags(repo, "deploy-pending/") == {}


def test_a_tag_under_the_temporary_prefix_that_is_not_the_tools_is_left(repo):
    # Two tags under the temporary prefix that are a person's: one named for another commit than it is on, and one
    # named for no commit. A deployment tag is on their commit, here and on origin, and the tool still leaves both.
    first = head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "another commit")
    commit = head(repo)
    git(repo, "tag", temporary(first), commit)
    git(repo, "tag", "deploy-pending/review", commit)
    git(repo, "tag", "deploy/harbor-1.0")
    there = {"deploy/harbor-1.0": Tag(commit, commit)}

    assert write_pending_tags(repo, [replace(PAUSER, commit=commit)], there, making=True) == Pending([], [], [])
    assert set(held_tags(repo, "deploy-pending/")) == {temporary(first), "deploy-pending/review"}


def test_a_temporary_tag_on_origin_keeps_no_commit_for_a_tag_the_tool_deletes(repo):
    # The tool's tag of a deploy the record does not hold, on a commit no branch of origin reaches. Origin holds
    # a temporary tag on that commit. A temporary tag is itself one to be deleted, so it keeps nothing: the tool
    # keeps the deployment tag, as the person's to delete. A release tag on the commit does keep it, and then the
    # tool deletes the deployment tag.
    pushed = head(repo)
    git(repo, "commit", "-q", "--allow-empty", "-m", "only here")
    commit = head(repo)
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)
    heads = {"refs/heads/main": pushed}

    kept = gone_tags(repo, [PAUSER], {temporary(commit): Tag(commit, commit)}, heads)[GONE]

    assert kept.yours and "No branch on origin reaches its commit" in kept.kept, kept
    assert gone_tags(repo, [PAUSER], {"v1.0": Tag(commit, commit)}, heads)[GONE].kept == ""


def test_push_to_origin_off_the_default_branch_sends_the_temporary_tag_with_the_branch(repo):
    # `feature` records a deploy from its own commit. It holds the deployment tag its record derives, and the
    # temporary tag of that commit. Origin holds the tool's tag of a deploy this record does not hold. Pushed as
    # from a branch that is not the default one, the branch and the temporary tag reach origin. The deployment
    # tag is not sent, and origin's tag is not deleted.
    git(repo, "tag", "-a", GONE, "-m", THE_TOOLS_WORDS)
    git(repo, "push", "-q", "origin", f"refs/tags/{GONE}")
    git(repo, "tag", "-d", GONE)
    git(repo, "switch", "-qc", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the deployed source")
    commit = head(repo)
    recorded = replace(PAUSER, commit=commit)
    (derived,) = derived_tags([recorded])
    labels = {derived: "the pauser"}
    assert make_tags(repo, [recorded], labels).created == [derived]
    git(repo, "tag", temporary(commit))

    sent = push_to_origin(repo, [recorded], origin_tags(repo), origin_heads(repo), labels, "feature", with_tags=False)

    assert (sent.pushed, sent.gone, sent.to_write, sent.refused) == ([], [], [], []), sent
    assert (sent.pending_pushed, sent.pending_deleted, sent.branch_moved) == ([temporary(commit)], [], True), sent
    assert origin_heads(repo)["refs/heads/feature"] == commit
    assert origin_tags(repo) == {GONE: origin_tags(repo)[GONE], temporary(commit): Tag(commit, commit)}


def test_push_to_origin_waits_for_a_temporary_tag_that_is_not_here(repo):
    # The record derives a tag on a commit origin holds no deployment tag on, and the commit's temporary tag is
    # not here: making it is `--write`'s. Nothing is pushed, the branch included.
    git(repo, "switch", "-qc", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the deployed source")
    recorded = replace(PAUSER, commit=head(repo))
    (derived,) = derived_tags([recorded])
    labels = {derived: "the pauser"}

    sent = push_to_origin(repo, [recorded], origin_tags(repo), origin_heads(repo), labels, "feature", with_tags=False)

    assert sent.to_write == [(temporary(head(repo)), "it is not here")], sent
    assert not sent.branch_moved and "refs/heads/feature" not in origin_heads(repo), sent


def test_push_to_origin_puts_a_tag_under_a_temporary_name_on_the_commit_its_name_gives(repo):
    # Origin holds a tag under the deployed commit's temporary name, on another commit. The push replaces it with
    # this clone's, which is on the commit, and says where origin's was.
    elsewhere = head(repo)
    git(repo, "switch", "-qc", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the deployed source")
    commit = head(repo)
    recorded = replace(PAUSER, commit=commit)
    (derived,) = derived_tags([recorded])
    labels = {derived: "the pauser"}
    git(repo, "push", "-q", "origin", f"{elsewhere}:refs/tags/{temporary(commit)}")
    git(repo, "tag", temporary(commit))

    sent = push_to_origin(repo, [recorded], origin_tags(repo), origin_heads(repo), labels, "feature", with_tags=False)

    assert sent.replaced == [(temporary(commit), f"it is on {elsewhere[:10]}, not the commit its name gives")], sent
    assert (sent.pending_pushed, sent.to_write, sent.refused) == ([], [], []), sent
    assert origin_tags(repo)[temporary(commit)] == Tag(commit, commit)


def test_push_to_origin_deletes_the_temporary_tag_of_a_commit_a_deployment_tag_on_origin_keeps(repo):
    # Origin holds a deployment tag on the deployed commit, and the commit's temporary tag. Off the default
    # branch the push sends no temporary tag for that commit, and deletes origin's: the deployment tag keeps the
    # commit. This clone's copy is left, as the push deletes no tag here.
    git(repo, "switch", "-qc", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the deployed source")
    commit = head(repo)
    recorded = replace(PAUSER, commit=commit)
    (derived,) = derived_tags([recorded])
    labels = {derived: "the pauser"}
    assert make_tags(repo, [recorded], labels).created == [derived]
    git(repo, "tag", temporary(commit))
    git(repo, "push", "-q", "origin", "feature", f"refs/tags/{derived}", f"refs/tags/{temporary(commit)}")

    sent = push_to_origin(repo, [recorded], origin_tags(repo), origin_heads(repo), labels, "feature", with_tags=False)

    assert (sent.pending_pushed, sent.pending_deleted, sent.to_write) == ([], [temporary(commit)], []), sent
    assert set(origin_tags(repo)) == {derived}
    assert temporary(commit) in held_tags(repo, "deploy-pending/")


def test_push_to_origin_on_the_default_branch_sends_the_deployment_tag_and_deletes_the_temporary_one(repo):
    # As after a squash merge with the branch deleted: main does not reach the deployed commit, and origin holds
    # it by its temporary tag alone. On the default branch the push sends the deployment tag, which origin can
    # take as it holds the commit, and deletes the temporary one. Origin then holds the commit by the deployment
    # tag.
    git(repo, "switch", "-qc", "feature")
    git(repo, "commit", "-q", "--allow-empty", "-m", "the deployed source")
    commit = head(repo)
    git(repo, "tag", temporary(commit))
    git(repo, "push", "-q", "origin", f"refs/tags/{temporary(commit)}")
    git(repo, "switch", "-q", "main")
    git(repo, "branch", "-q", "-D", "feature")
    recorded = replace(PAUSER, commit=commit)
    (derived,) = derived_tags([recorded])
    labels = {derived: "the pauser"}
    assert make_tags(repo, [recorded], labels).created == [derived]

    sent = push_to_origin(repo, [recorded], origin_tags(repo), origin_heads(repo), labels, "main", with_tags=True)

    assert (sent.pushed, sent.pending_pushed, sent.pending_deleted) == ([derived], [], [temporary(commit)]), sent
    assert (sent.waiting, sent.to_write, sent.refused) == ([], [], []), sent
    there = origin_tags(repo)
    assert set(there) == {derived} and there[derived].commit == commit, there
