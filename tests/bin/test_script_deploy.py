"""Tests for script_deploy: the deploy of a script that the node holds, found from forge's records of the
script's broadcasts, or from the batches a script that sends nothing saved; and whether the script's newest save
stands for the batches a run has just built. What the node holds is read through batch_execution, replaced here by what
each test says the node holds, and forge's configuration by a broadcast folder named `broadcast`."""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bao_base import log, script_deploy

SCRIPT = "EmptyMarkets_SILVER_mainnet"
RECORDED = datetime(2026, 12, 4, 10, 0, 30, tzinfo=timezone.utc)
LATER = datetime(2026, 12, 4, 12, 0, 0, tzinfo=timezone.utc)
# The contract each call of a batch file made here goes to
TARGET = "0x" + "a1" * 20
# The local node's batch folder, and the folder beside it a run's script writes its batches to
BATCHES = Path("deployments/local/mainnet/batch")
PENDING = "deployments/local/mainnet/batch.pending"


def _record_path(chain, written):
    return Path("broadcast") / f"{SCRIPT}.s.sol" / chain / f"run-{int(written.timestamp() * 1000)}.json"


def _project(tmp_path, monkeypatch, receipts, records=None):
    """A project in `tmp_path` whose forge records broadcasts in broadcast/, a record of the script on chain 1 by
    default (its chain, its transactions' hashes, the time written), the newest of each chain also as
    `run-latest.json`, as forge writes them, and a node holding the receipt `receipts` maps each hash to; each node read
    is recorded in `asked`, by the node read."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(script_deploy, "forge_config", lambda root: {"broadcast": "broadcast"})
    asked = []

    def receipt(node, transaction):
        asked.append(node)
        return receipts.get(transaction)

    monkeypatch.setattr(script_deploy.batch_execution, "receipt", receipt)
    for chain, hashes, written in records if records is not None else [("1", ["0xa", "0xb"], RECORDED)]:
        path = tmp_path / _record_path(chain, written)
        path.parent.mkdir(parents=True, exist_ok=True)
        record = json.dumps(
            {"transactions": [{"hash": hash_} for hash_ in hashes], "timestamp": int(written.timestamp() * 1000)}
        )
        path.write_text(record)
        (path.parent / "run-latest.json").write_text(record)
    return asked


def _saved(tmp_path, time, *suffixes, script=SCRIPT, folder="deployments/local/mainnet/batch", built=None, calls=None):
    """Batch files of `script` a run at `time` saved in `folder`, one second apart in the order given, each built at the
    time `built`, its createdAt, in seconds, by default `time`. With `calls`, each file makes the calls `calls` holds
    in its place, each a call's data, to `TARGET`."""
    folder = tmp_path / folder
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for order, suffix in enumerate(suffixes):
        file = folder / f"{script}_{time:%Y-%m-%dT%H:%M:%SZ}_{suffix}.json"
        content = {"createdAt": (built if built is not None else int(time.timestamp())) * 1000}
        if calls is not None:
            content["transactions"] = [{"to": TARGET, "value": "0", "data": data} for data in calls[order]]
        file.write_text(json.dumps(content))
        os.utime(file, (time.timestamp() + order, time.timestamp() + order))
        files.append(file.relative_to(tmp_path))
    return files


def _receipt(block):
    return {"blockNumber": hex(block)}


def _found(local: bool) -> script_deploy.Deployed:
    """The deploy of SCRIPT that `deployed` finds on the local node, or on mainnet. Finding none fails the test with how
    that is known."""
    found, how = script_deploy.deployed(SCRIPT, "mainnet", local)
    assert found is not None, how
    return found


# The deploy is forge's newest broadcast of the script whose every transaction the node holds a receipt of; its
# transactions are those the record names, in the order sent; its block is that of its last transaction. How that is
# known names the record. A record of another chain, whose transaction the node does not hold, is passed over.
def test_deployed_is_the_newest_broadcast_whose_transactions_the_node_holds(tmp_path, monkeypatch):
    _project(
        tmp_path,
        monkeypatch,
        {"0xa": _receipt(11), "0xb": _receipt(12)},
        records=[("1", ["0xa", "0xb"], RECORDED), ("11155111", ["0xc"], LATER)],
    )
    files = _saved(tmp_path, datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")
    record = _record_path("1", RECORDED)

    assert script_deploy.deployed(SCRIPT, "mainnet", True) == (
        script_deploy.Deployed(record, ["0xa", "0xb"], 12, files),
        f"{record}, the newest of forge's 2 records of the script's broadcasts whose every transaction the node holds "
        "a receipt of, the last in block 12",
    )


# A local node is a fork with the network's chain id, so forge writes a local run's record and a network run's to one
# folder. A newer record whose transactions the node holds no receipt of, `run-latest.json` among them, is passed over
# for an older one it holds: a network run after a local rehearsal finds the network's deploy, and reads the network.
def test_deployed_passes_over_newer_records_the_node_holds_no_receipt_of(tmp_path, monkeypatch):
    asked = _project(
        tmp_path,
        monkeypatch,
        {"0xa": _receipt(11), "0xb": _receipt(12)},
        records=[("1", ["0xa", "0xb"], RECORDED), ("1", ["0xc"], LATER)],
    )
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    _saved(tmp_path, run, "SILVER@harbor_multisig", folder="deployments/mainnet/batch")

    found = _found(False)

    assert (found.record, found.block) == (_record_path("1", RECORDED), 12)
    assert set(asked) == {"mainnet"}


# No deploy when forge's records of the script's broadcasts name no transaction, or when the node holds no receipt of
# one of each record's transactions; how that is known says which.
def test_deployed_is_none_without_a_broadcast_the_node_holds(tmp_path, monkeypatch):
    for name, records, receipts, how in (
        (
            "no transaction",
            [("1", [], RECORDED)],
            {},
            f"none of forge's 1 records of the script's broadcasts in broadcast/{SCRIPT}.s.sol names transactions the "
            "node holds a receipt of each",
        ),
        (
            "a receipt missing",
            [("1", ["0xa", "0xb"], RECORDED), ("1", ["0xc"], LATER)],
            {"0xa": _receipt(11)},
            f"none of forge's 2 records of the script's broadcasts in broadcast/{SCRIPT}.s.sol names transactions the "
            "node holds a receipt of each",
        ),
    ):
        case = tmp_path / name
        case.mkdir()
        _project(case, monkeypatch, receipts, records=records)

        assert script_deploy.deployed(SCRIPT, "mainnet", True) == (None, how), name


# The deploy's batches are those its run saved, in the order saved: the script's batch files of the newest save time not
# after forge's record of the run. An earlier run's, a later dry run's, and another script's are not among them.
def test_deployed_takes_the_batches_its_run_saved_in_order(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {"0xa": _receipt(11), "0xb": _receipt(12)})
    _saved(tmp_path, datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    files = _saved(tmp_path, run, "seed@harbor_multisig", "configure@harbor_multisig")
    _saved(tmp_path, run, "SILVER@harbor_multisig", script="EmptyMarkets_GOLD_mainnet")
    _saved(tmp_path, datetime(2026, 12, 4, 11, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")

    found = _found(True)

    assert found.saved == files


# The deploy's batches are those its own run saved, after forge's previous record of the script, a broadcast or a dry
# run: a broadcast whose run saved none has none, though an earlier broadcast, or a dry run between, saved some.
def test_deployed_takes_no_batch_an_earlier_run_saved(tmp_path, monkeypatch):
    dry_run = datetime(2026, 12, 4, 11, 0, 0, tzinfo=timezone.utc)
    for name, dry_runs in (("an earlier broadcast", []), ("a dry run between", [dry_run])):
        case = tmp_path / name
        case.mkdir()
        _project(case, monkeypatch, {"0xc": _receipt(13)}, records=[("1", ["0xa"], RECORDED), ("1", ["0xc"], LATER)])
        _saved(case, datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc), "SILVER@harbor_multisig")
        for saved in dry_runs:
            _saved(case, saved, "SILVER@harbor_multisig")
            written = int(saved.timestamp() * 1000) + 30_000
            dry = case / "broadcast" / f"{SCRIPT}.s.sol" / "1" / "dry-run" / f"run-{written}.json"
            dry.parent.mkdir(parents=True)
            dry.write_text(json.dumps({"transactions": [{"hash": None}], "timestamp": written}))

        found = _found(True)

        assert (found.record, found.saved) == (_record_path("1", LATER), []), name


# On a network the deploy's batches are in the network's batch folder, where run-script saves a network run's; the
# local node's are not among them.
def test_deployed_on_a_network_takes_its_batches_from_the_networks_folder(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {"0xa": _receipt(11), "0xb": _receipt(12)})
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    _saved(tmp_path, run, "SILVER@harbor_multisig")
    files = _saved(tmp_path, run, "SILVER@harbor_multisig", folder="deployments/mainnet/batch")

    found = _found(False)

    assert found.saved == files


# A deploy whose run left the batches it saved in the pending batch folder, where run-script leaves a failed run's,
# stops the run: the message names each pending file, and the moves run-script makes after a run that succeeds, the
# state file's `.pending` included. Nothing is moved.
def test_deployed_stops_at_a_deploy_whose_run_left_its_batches_pending(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {"0xa": _receipt(11), "0xb": _receipt(12)})
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    [left] = _saved(tmp_path, run, "SILVER@harbor_multisig", folder="deployments/mainnet/batch.pending")
    state = Path("deployments/mainnet/harbor_v1.state.json.pending")
    (tmp_path / state).write_text("{}")

    with pytest.raises(log.Failure) as raised:
        script_deploy.deployed(SCRIPT, "mainnet", False)

    lines = str(raised.value).splitlines()
    assert lines[0].startswith(str(_record_path("1", RECORDED))), lines
    assert lines[1:] == [
        f"  mv {left} deployments/mainnet/batch/",
        f"  mv {state} deployments/mainnet/harbor_v1.state.json",
        "  rmdir deployments/mainnet/batch.pending",
    ]
    assert (tmp_path / left).is_file() and (tmp_path / state).is_file()


# Batches a later run left pending, a run after the deploy's record that failed, are not the deploy's: the deploy is
# found as without them.
def test_deployed_passes_over_batches_a_later_run_left_pending(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {"0xa": _receipt(11), "0xb": _receipt(12)})
    _saved(tmp_path, LATER, "SILVER@harbor_multisig", folder="deployments/mainnet/batch.pending")

    found = _found(False)

    assert (found.record, found.saved) == (_record_path("1", RECORDED), [])


def _stamped(monkeypatch, blocks):
    """A node whose blocks stamped with the times `blocks` names are the blocks it maps them to, and no other block has
    a time named here; each node asked is recorded in the list returned."""
    asked = []

    def block_at(node, time):
        asked.append(node)
        return blocks.get(time)

    monkeypatch.setattr(script_deploy.batch_execution, "block_at", block_at)
    return asked


# A script forge holds no record of, a broadcast or a dry run, sends nothing: its deploy is its newest save of batches
# in the node's batch folder, in the order saved, at the block stamped with their createdAt, the head the script built
# them at, with no transaction. An earlier save, and another script's newer one, are not among them.
def test_deployed_takes_the_newest_save_of_a_script_forge_holds_no_record_of(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {}, records=[])
    _saved(tmp_path, datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc), "MCAP@harbor_multisig")
    run = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
    built = int(run.timestamp()) - 7
    files = _saved(tmp_path, run, "seed@harbor_multisig", "configure@harbor_multisig", built=built)
    _saved(tmp_path, LATER, "MCAP@harbor_multisig", script="EmptyMarkets_GOLD_mainnet")
    asked = _stamped(monkeypatch, {built: 77})

    assert script_deploy.deployed(SCRIPT, "mainnet", True) == (
        script_deploy.Deployed(None, [], 77, files),
        f"forge holds no record of the script in broadcast/{SCRIPT}.s.sol, a broadcast or a dry run, so it sends "
        "nothing: its deploy is its newest save of batches in deployments/local/mainnet/batch, at "
        "2026-12-04T10:00:00Z, built at block 77, the block stamped with their createdAt",
    )
    assert asked == ["local"]


# A script forge holds a dry run's record of sends transactions, so its saved batches are no deploy: with no record of a
# broadcast there is none.
def test_deployed_takes_no_save_of_a_script_forge_recorded_a_dry_run_of(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {}, records=[])
    dry = tmp_path / "broadcast" / f"{SCRIPT}.s.sol" / "1" / "dry-run" / "run-latest.json"
    dry.parent.mkdir(parents=True)
    dry.write_text(json.dumps({"transactions": [{"hash": None}], "timestamp": 0}))
    _saved(tmp_path, RECORDED, "SILVER@harbor_multisig")
    _stamped(monkeypatch, {int(RECORDED.timestamp()): 77})

    assert script_deploy.deployed(SCRIPT, "mainnet", True) == (
        None,
        f"forge holds no record of a broadcast of the script in broadcast/{SCRIPT}.s.sol",
    )


# A script forge holds no record of that saved no batch in the node's batch folder has no deploy; how that is known says
# both.
def test_deployed_is_none_when_the_script_left_no_record_and_saved_no_batch(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {}, records=[])
    _saved(tmp_path, RECORDED, "SILVER@harbor_multisig", script="EmptyMarkets_GOLD_mainnet")
    _saved(tmp_path, RECORDED, "SILVER@harbor_multisig", folder="deployments/mainnet/batch")

    assert script_deploy.deployed(SCRIPT, "mainnet", True) == (
        None,
        f"forge holds no record of the script in broadcast/{SCRIPT}.s.sol, a broadcast or a dry run, and "
        "deployments/local/mainnet/batch holds no batch it saved",
    )


# A save whose batches were built at different times stops the run, naming each file and its time.
def test_deployed_stops_at_a_save_whose_files_differ_in_time(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {}, records=[])
    first, second = _saved(tmp_path, RECORDED, "seed@harbor_multisig", "configure@harbor_multisig")
    built = int(RECORDED.timestamp())
    (tmp_path / second).write_text(json.dumps({"createdAt": (built + 12) * 1000}))
    _stamped(monkeypatch, {built: 77, built + 12: 78})

    with pytest.raises(log.Failure) as raised:
        script_deploy.deployed(SCRIPT, "mainnet", True)

    assert str(raised.value) == (
        f"the batches {SCRIPT} saved at 2026-12-04T10:00:30Z were built at different times: {first} at {built}, "
        f"{second} at {built + 12}"
    )


# A save built at a time no block of the node is stamped with stops the run, naming the file, the time and the node.
def test_deployed_stops_at_a_save_no_block_is_stamped_with(tmp_path, monkeypatch):
    _project(tmp_path, monkeypatch, {}, records=[])
    (file,) = _saved(tmp_path, RECORDED, "SILVER@harbor_multisig")
    _stamped(monkeypatch, {})

    with pytest.raises(log.Failure) as raised:
        script_deploy.deployed(SCRIPT, "mainnet", True)

    assert str(raised.value) == (
        f"no block of local is stamped {int(RECORDED.timestamp())}, the time {file} was built at (its createdAt)"
    )


def _searched(monkeypatch, executed):
    """A node that holds the execution of each batch file `executed` maps to its block, and of no other; each search
    for one is recorded in the list returned: the file, the block searched after, the node and whether it is local."""
    searches = []

    def first_execution(file, after, node, local):
        searches.append((file, after, node, local))
        return executed.get(file), "the batch's evidence"

    monkeypatch.setattr(script_deploy.batch_execution, "first_execution", first_execution)
    return searches


# The save the tests below start from: the script's newest save, of two batches, after an older save of one, and what
# the two make. A run's batches are built later, in the pending folder.
_NEWEST = datetime(2026, 12, 4, 10, 0, 0, tzinfo=timezone.utc)
_NEWEST_CALLS = [["0x01", "0x02"], ["0x03"]]
_OLDER_CALLS = [["0x09"]]


def _two_saves(tmp_path, monkeypatch):
    """A project in `tmp_path` whose node's batch folder holds the older save and the newest: the newest's files."""
    monkeypatch.chdir(tmp_path)
    _saved(tmp_path, datetime(2026, 12, 3, 9, 0, 0, tzinfo=timezone.utc), "MCAP@harbor_multisig", calls=_OLDER_CALLS)
    return _saved(tmp_path, _NEWEST, "seed@harbor_multisig", "configure@harbor_multisig", calls=_NEWEST_CALLS)


# A run's batches that make the calls of the script's newest save, file for file in the order saved, are saved already
# where the node has not executed that save: its files stand for them. The node is searched for each file's execution
# after the block the save was built at.
def test_a_batch_equal_to_a_save_the_node_has_not_executed_is_not_saved_again(tmp_path, monkeypatch):
    newest = _two_saves(tmp_path, monkeypatch)
    built = _saved(
        tmp_path, LATER, "seed@harbor_multisig", "configure@harbor_multisig", folder=PENDING, calls=_NEWEST_CALLS
    )
    _stamped(monkeypatch, {int(_NEWEST.timestamp()): 77})
    searches = _searched(monkeypatch, {})

    assert script_deploy.saved_already(SCRIPT, built, BATCHES, "local", True) == newest
    assert searches == [(file, 77, "local", True) for file in newest]


# Where the node holds an execution of one of the save's batches, the run's batches are new: executed again, their
# calls are made a second time.
def test_a_batch_equal_to_a_save_the_node_executed_is_a_new_batch(tmp_path, monkeypatch):
    newest = _two_saves(tmp_path, monkeypatch)
    built = _saved(
        tmp_path, LATER, "seed@harbor_multisig", "configure@harbor_multisig", folder=PENDING, calls=_NEWEST_CALLS
    )
    _stamped(monkeypatch, {int(_NEWEST.timestamp()): 77})
    _searched(monkeypatch, {newest[1]: 84})

    assert script_deploy.saved_already(SCRIPT, built, BATCHES, "local", True) == []


# A run's batches that differ from the script's newest save are new, and the node is not asked: a call that differs,
# one batch more, the calls of an older save alone, and a folder that holds no save of the script.
@pytest.mark.parametrize(
    "suffixes, calls, saves",
    [
        (("seed@harbor_multisig", "configure@harbor_multisig"), [["0x01", "0x02"], ["0x04"]], True),
        (
            ("seed@harbor_multisig", "configure@harbor_multisig", "last@harbor_multisig"),
            [*_NEWEST_CALLS, ["0x05"]],
            True,
        ),
        (("MCAP@harbor_multisig",), _OLDER_CALLS, True),
        (("seed@harbor_multisig", "configure@harbor_multisig"), _NEWEST_CALLS, False),
    ],
    ids=["another-call", "one-batch-more", "an-older-saves-calls", "no-save"],
)
def test_a_batch_that_differs_from_the_newest_save_is_a_new_batch_and_the_node_is_not_asked(
    tmp_path, monkeypatch, suffixes, calls, saves
):
    monkeypatch.chdir(tmp_path)
    if saves:
        _two_saves(tmp_path, monkeypatch)
    built = _saved(tmp_path, LATER, *suffixes, folder=PENDING, calls=calls)
    stamps = _stamped(monkeypatch, {int(_NEWEST.timestamp()): 77})
    searches = _searched(monkeypatch, {})

    assert script_deploy.saved_already(SCRIPT, built, BATCHES, "local", True) == []
    assert (stamps, searches) == ([], [])
