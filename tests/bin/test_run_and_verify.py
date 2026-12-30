"""Tests for run_and_verify, the command run-and-verify: a script's deploy, its batches and their checks, on the
local node or on the network, in one command, a deploy or a batch the node holds already not run again. The four steps
are each tested where they are defined; here they are replaced by a recorder, and these test the order, what each step
is handed, what a failure or a wait does, and what the run says of each step. What the node holds is read through
batch_execution, replaced here by what each test says the node holds. A command is printed as `bao_base_run.typed`
writes it, replaced here by `$` and its arguments."""

import itertools
from pathlib import Path

import pytest

from bao_base import forge_test_runs, log, run_and_verify, script_deploy

# The script's contract, and the script by its path, as the command is given it
NAME = "EmptyMarkets_SILVER_mainnet"
SCRIPT = f"script/{NAME}.s.sol"
FIRST, SECOND = (
    Path(f"deployments/local/mainnet/batch/{NAME}_2026-12-04T00:00:00Z_{suffix}@harbor_multisig.json")
    for suffix in ("SILVER", "GOLD")
)
RECORD = Path(f"broadcast/{NAME}.s.sol/1/run-1796378430000.json")
# The transaction the record names
SENT = ["0x" + "aa" * 32]
OPTIONS = [SCRIPT, "--salt", "harbor_v1", "--network", "mainnet"]
LOCAL = [*OPTIONS, "--local", "--broadcast", "-vv"]
NETWORK = [*OPTIONS, "--broadcast", "--account", "deployer", "-vv"]

# The node's head after a deploy run here
DEPLOYED = 90

# How the recorder says it knows what the node holds
DEPLOY_HOW, BATCH_HOW = "the deploy's evidence", "the batch's evidence"

ALWAYS = "Always run: a check reads the node and changes nothing."

# What the node holds after a deploy run, unless a test says otherwise: the run, its last transaction at `DEPLOYED`
LANDS = object()

# What a check that passes answers: its one test ran
PASSES = forge_test_runs.Verified(0, [], 1)


@pytest.fixture(autouse=True)
def _a_project(tmp_path, monkeypatch):
    """Each test runs in a project holding the script `SCRIPT`."""
    (tmp_path / "script").mkdir()
    (tmp_path / SCRIPT).write_text("")
    monkeypatch.chdir(tmp_path)


class _Steps:
    """Stands in for the four steps and for what the node holds, recording each call in order. The node holds the deploy
    `found`, or none, before a deploy runs, and `landed`, or none, after, by default the run with its last transaction
    at `DEPLOYED` and the batches it saved; each batch in the block `held` maps it to, or none; each answer comes with
    `DEPLOY_HOW` or `BATCH_HOW`. A deploy run saves `saved`, or fails when `deploy_fails`, and leaves the node's head at
    `DEPLOYED`; each batch run lands in the next of `blocks`, None for a batch of which nothing is applied; the deploy's
    check answers `deploy_check`, and each batch's check the next of `batch_checks`. The steps print nothing."""

    def __init__(
        self,
        monkeypatch,
        saved=(),
        blocks=(),
        found=None,
        landed=LANDS,
        held=None,
        deploy_fails=False,
        deploy_check=PASSES,
        batch_checks=None,
    ):
        self.calls = []
        self.saved = list(saved)
        self.blocks = iter(blocks)
        self.found = found
        self.landed = script_deploy.Deployed(RECORD, SENT, DEPLOYED, self.saved) if landed is LANDS else landed
        self.ran = False
        self.held = held or {}
        self.deploy_fails = deploy_fails
        self.deploy_check = deploy_check
        self.batch_checks = iter(batch_checks if batch_checks is not None else [PASSES] * 2)
        monkeypatch.setattr(run_and_verify.run_script, "main", self.deploy)
        monkeypatch.setattr(run_and_verify.forge_test_runs, "verify_script", self.verify_script)
        monkeypatch.setattr(run_and_verify.run_batch, "execute", self.execute)
        monkeypatch.setattr(run_and_verify.forge_test_runs, "verify_batch", self.verify_batch)
        monkeypatch.setattr(run_and_verify.script_deploy, "deployed", self.deployed)
        monkeypatch.setattr(run_and_verify.batch_execution, "first_execution", self.executed)
        monkeypatch.setattr(run_and_verify.batch_execution, "head", lambda node: DEPLOYED)
        monkeypatch.setattr(run_and_verify.bao_base_run, "typed", lambda arguments: "$ " + " ".join(arguments))

    def deploy(self, argv):
        self.calls.append(("run-script", *argv))
        if self.deploy_fails:
            raise log.Failure("forge exited 1")
        self.ran = True
        return self.saved

    def deployed(self, script, network, local):
        # forge's records of a script name it by its contract
        assert script == NAME
        return (self.landed if self.ran else self.found), DEPLOY_HOW

    def verify_script(self, argv):
        self.calls.append(("verify-script", *argv))
        return self.deploy_check

    def executed(self, file, after, node, local):
        self.calls.append(("search", str(file), after, node, local))
        return self.held.get(file), BATCH_HOW

    def execute(self, file, network, signer):
        self.calls.append(("run-batch", str(file), network, signer))
        return next(self.blocks)

    def verify_batch(self, argv):
        self.calls.append(("verify-batch", *argv))
        return next(self.batch_checks)

    def steps(self):
        """The four steps' calls, the searches of the node left out."""
        return [call for call in self.calls if call[0] != "search"]


def _deploy_check(block):
    return ("verify-script", *OPTIONS, "--local", "--block", str(block), "-vv")


def _check(file, block):
    return (
        "verify-batch",
        str(file),
        "--salt",
        "harbor_v1",
        "--network",
        "mainnet",
        "--local",
        "--block",
        str(block),
        "-vv",
    )


def _run_batch(file):
    return ("run-batch", str(file), "--salt", "harbor_v1", "--network", "mainnet", "--local")


def _typed(*command):
    """A step as the run names it, by the command that does it alone, whole: `command` as `bao_base_run.typed`, replaced
    here, writes it."""
    return "$ " + " ".join(command)


def _summary(printed, where="the local node"):
    """The lines of the summary that ends a run, under its heading, without their indentation: an info record, or the
    text of the error record when the run failed."""
    lines = printed.splitlines()
    start = [line[6:] for line in lines].index(f"RUN AND VERIFY: {SCRIPT} on {where}")
    return [line[6:] for line in itertools.takewhile(lambda line: line.startswith(" " * 6), lines[start + 1 :])]


# On a node that holds neither: the deploy, broadcast, forge's verbosity after; its check at the block it left the node
# at, forge's verbosity after; the batch it saved, executed as owner() of its first target; the batch's check at the
# block it landed in.
def test_runs_the_four_steps_in_order_handing_each_what_the_last_produced(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps() == [
        ("run-script", *OPTIONS, "--local", "--broadcast", "-vv"),
        _deploy_check(DEPLOYED),
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, DEPLOYED + 1),
    ]


# Each batch the deploy saved is executed and checked in the order saved, each check at its own batch's block.
def test_executes_and_checks_each_batch_the_deploy_saved_in_order(monkeypatch):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[101, 102])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps()[2:] == [
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, 101),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 102),
    ]


# A deploy the node holds is not run again: its check is at the block of its last transaction, and its batches are the
# ones its run saved.
def test_a_deploy_found_on_the_node_is_not_run_again(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST]), blocks=[81])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps() == [_deploy_check(80), ("run-batch", str(FIRST), "mainnet", None), _check(FIRST, 81)]
    assert _summary(capsys.readouterr().err)[0] == (
        f"✓ {_typed('run-script', *LOCAL)}: skipped, the local node holds it already"
    )


# A deploy run is checked at the block of its last transaction, which the node is searched for after the run: on a
# network other transactions follow it.
def test_a_deploy_run_is_checked_at_the_block_of_its_last_transaction(monkeypatch, capsys):
    steps = _Steps(
        monkeypatch, saved=[FIRST], landed=script_deploy.Deployed(RECORD, SENT, 88, [FIRST]), held={FIRST: 95}
    )

    assert run_and_verify.main(NETWORK) == 0
    assert steps.steps()[1] == ("verify-script", *OPTIONS, "--block", "88", "-vv")
    deployed = f"✓ {_typed('run-script', *NETWORK)}: deployed, its last transaction in block 88; batches saved: 1"
    assert deployed in _summary(capsys.readouterr().err, "mainnet")


# A batch the node holds is not run again, and is checked at the block it is in. The node is searched for each batch
# after the deploy's block, then after the block of the batch before.
def test_a_batch_found_on_the_node_is_not_run_again_and_is_checked_at_its_block(monkeypatch, capsys):
    deployed = script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND])
    steps = _Steps(monkeypatch, found=deployed, held={FIRST: 84}, blocks=[85])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.calls[1:] == [
        ("search", str(FIRST), 80, "local", True),
        _check(FIRST, 84),
        ("search", str(SECOND), 84, "local", True),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 85),
    ]
    assert f"✓ {_typed(*_run_batch(FIRST))}: skipped, the local node holds it already, in block 84" in _summary(
        capsys.readouterr().err
    )


# Each step is a section of its own, headed by the command that does it alone, whole, as a person types it; a step the
# node holds says it is skipped and how that is known, the deploy naming the batches its run saved; a check says it
# always runs and the block it reads; each step run ends with its result.
def test_each_step_is_a_section_naming_its_command_whether_it_ran_and_how_that_is_known(monkeypatch, capsys):
    _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]), held={FIRST: 84}, blocks=[85])

    run_and_verify.main(LOCAL)

    expected = [
        f"INFO  $ run-script {' '.join(OPTIONS)} --local --broadcast -vv",
        "      Skipped: the local node holds this deploy already.",
        f"      How it knows: {DEPLOY_HOW}",
        "      The batches that run saved, in order:",
        f"        {FIRST}",
        f"        {SECOND}",
        f"INFO  $ verify-script {' '.join(OPTIONS)} --local --block 80 -vv",
        f"      {ALWAYS}",
        "      It reads block 80, the deploy's block.",
        "INFO  Result: passed",
        f"INFO  $ run-batch {FIRST} --salt harbor_v1 --network mainnet --local",
        "      Skipped: the local node holds this batch already.",
        f"      How it knows: {BATCH_HOW}",
        f"INFO  $ verify-batch {FIRST} --salt harbor_v1 --network mainnet --local --block 84 -vv",
        f"      {ALWAYS}",
        "      It reads block 84, the batch's block.",
        "INFO  Result: passed",
        f"INFO  $ run-batch {SECOND} --salt harbor_v1 --network mainnet --local",
        "      Run: the local node does not hold this batch.",
        f"      How it knows: {BATCH_HOW}",
        "INFO  Result: landed in block 85",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy the node does not hold is run, saying so and how that is known.
def test_a_deploy_run_says_why_and_ends_with_its_result(monkeypatch, capsys):
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    run_and_verify.main(LOCAL)

    expected = [
        f"INFO  $ run-script {' '.join(OPTIONS)} --local --broadcast -vv",
        "      Run: the local node does not hold this deploy.",
        f"      How it knows: {DEPLOY_HOW}",
        f"INFO  Result: deployed, its last transaction in block {DEPLOYED}; batches saved: 1",
    ]
    assert capsys.readouterr().err.splitlines()[: len(expected)] == expected


# A deploy run that sends no transaction is found after it by the batches it saved, and is checked at the block they
# were built at.
def test_a_deploy_run_that_sends_nothing_is_checked_at_the_block_its_batches_were_built_at(monkeypatch, capsys):
    built = script_deploy.Deployed(None, [], 77, [FIRST])
    steps = _Steps(monkeypatch, saved=[FIRST], landed=built, blocks=[78])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps()[1] == _deploy_check(77)
    assert _summary(capsys.readouterr().err)[0] == (
        f"✓ {_typed('run-script', *LOCAL)}: deployed, sending no transaction, its batches built at block 77; "
        "batches saved: 1"
    )


# A broadcast whose deploy the node does not hold afterwards stops the run, failing, with how that is known: there is no
# block to check it at, and its batches would run on a node without it.
def test_a_broadcast_whose_deploy_is_not_found_afterwards_stops_the_run(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], landed=None, blocks=[78])

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script"]
    assert _summary(capsys.readouterr().err)[0] == (
        f"✗ {_typed('run-script', *LOCAL)}: the local node does not hold it after the run: {DEPLOY_HOW}"
    )


# A deploy that fails stops the run with its own failure: nothing after it has a deploy to check or a batch to run.
def test_stops_when_the_deploy_fails(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101], deploy_fails=True)

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script"]
    assert capsys.readouterr().err.splitlines()[-1] == "      forge exited 1"


# A batch of which nothing is applied stops the run, failing: it has no block to check, and a later batch would run on a
# node without it.
def test_stops_when_a_batch_fails_its_check_not_run(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], blocks=[None, 102])

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch"]
    assert "INFO  Result: nothing of it applied, so the run stops" in capsys.readouterr().err.splitlines()


# A check that fails does not stop the run: the batch still runs and its check writes its received file. The run fails,
# its summary giving each step's result, the step named by its whole command, which run alone does that step again; and
# under a failed check each step that acts on its failures.
def test_goes_on_after_a_check_fails_and_fails_at_the_end(monkeypatch, capsys):
    approve, review = "approve, once reviewed: mv a.received.toml a.approved.toml", "review: git difftool b c"
    steps = _Steps(
        monkeypatch,
        saved=[FIRST],
        blocks=[101],
        deploy_check=forge_test_runs.Verified(1, [approve, review], 2),
        batch_checks=[forge_test_runs.Verified(1, [], 2)],
    )

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.steps()] == ["run-script", "verify-script", "run-batch", "verify-batch"]
    on_the_node = "--salt harbor_v1 --network mainnet --local"
    assert _summary(capsys.readouterr().err)[:6] == [
        f"✓ $ run-script {SCRIPT} {on_the_node} --broadcast -vv: deployed, its last transaction in block {DEPLOYED}; "
        "batches saved: 1",
        f"✗ $ verify-script {SCRIPT} {on_the_node} --block {DEPLOYED} -vv: failed, as printed above",
        f"  {approve}",
        f"  {review}",
        f"✓ $ run-batch {FIRST} {on_the_node}: landed in block 101",
        f"✗ $ verify-batch {FIRST} {on_the_node} --block 101 -vv: failed, as printed above",
    ]


# A check that ran no test checked nothing, and stops the run, failing: no batch is searched for or executed after the
# deploy's check, and no later check runs. Its result says so, the step that acts on it under it.
def test_a_check_that_runs_no_test_stops_the_run_before_any_batch(monkeypatch, capsys):
    write = f"write: {NAME}_Deploy, a contract with a test, in script/verify/"
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101], deploy_check=forge_test_runs.Verified(1, [write], 0))

    assert run_and_verify.main(LOCAL) == 1
    assert [call[0] for call in steps.calls] == ["run-script", "verify-script"]
    assert _summary(capsys.readouterr().err)[1:3] == [
        f"✗ {_typed(*_deploy_check(DEPLOYED))}: ran no test, so nothing was checked: the run stops",
        f"  {write}",
    ]


# A batch's check that ran no test stops the run too: the next batch is not searched for, executed or checked.
def test_a_batchs_check_that_runs_no_test_stops_the_run_before_the_next_batch(monkeypatch, capsys):
    steps = _Steps(
        monkeypatch, saved=[FIRST, SECOND], blocks=[101, 102], batch_checks=[forge_test_runs.Verified(1, [], 0)]
    )

    assert run_and_verify.main(LOCAL) == 1
    assert steps.calls[2:] == [
        ("search", str(FIRST), DEPLOYED, "local", True),
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, 101),
    ]
    assert f"✗ {_typed(*_check(FIRST, 101))}: ran no test, so nothing was checked: the run stops" in _summary(
        capsys.readouterr().err
    )


# A check that waits for the reviewer's approval of its received file, on the local node, is no failure: its result is
# marked waiting, the move that approves the file under it, and the run passes.
def test_a_check_waiting_for_approval_is_marked_waiting_and_the_run_passes(monkeypatch, capsys):
    approve = "approve, once reviewed: mv a.received.toml a.approved.toml"
    _Steps(
        monkeypatch,
        saved=[FIRST],
        blocks=[101],
        batch_checks=[forge_test_runs.Verified(0, [approve], 1, waiting=True)],
    )

    assert run_and_verify.main(LOCAL) == 0
    on_the_node = "--salt harbor_v1 --network mainnet --local"
    printed = capsys.readouterr().err
    assert "INFO  Result: received file written, waiting for your approval" in printed.splitlines()
    assert _summary(printed)[3:5] == [
        f"⏸ $ verify-batch {FIRST} {on_the_node} --block 101 -vv: received file written, waiting for your approval",
        f"  {approve}",
    ]


# A run without its script, its salt or its network is refused before any step, naming what is missing.
def test_refuses_without_its_salt_or_network(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101])

    for argv, refusal in (
        ([], "run-and-verify: error: the following arguments are required: script, --salt, --network"),
        ([SCRIPT, "--network", "mainnet"], "run-and-verify: error: the following arguments are required: --salt"),
        ([SCRIPT, "--salt", "harbor_v1"], "run-and-verify: error: the following arguments are required: --network"),
    ):
        with pytest.raises(SystemExit) as raised:
            run_and_verify.main(argv)
        assert raised.value.code == 2
        assert refusal in capsys.readouterr().err.splitlines(), argv
    assert steps.calls == []


# Nothing is sent without --broadcast: the deploy is run-script's dry run, which deploys nothing, so the run stops after
# it, with nothing to check.
def test_a_run_without_broadcast_is_a_dry_run_of_the_deploy_and_stops_after_it(monkeypatch, capsys):
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[101])

    assert run_and_verify.main([*OPTIONS, "--local", "-vv"]) == 0
    assert steps.steps() == [("run-script", *OPTIONS, "--local", "-vv")]
    dry_run = _typed("run-script", *OPTIONS, "--local", "-vv")
    assert _summary(capsys.readouterr().err)[0] == (
        f"⏸ {dry_run}: a dry run, which deploys nothing, so nothing to check; batches saved for review: 1"
    )


# Without --broadcast a batch the local node does not hold is not run, and the run stops there; what the node holds is
# still checked.
def test_a_run_without_broadcast_runs_no_batch_the_node_does_not_hold(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]), blocks=[101])

    assert run_and_verify.main([*OPTIONS, "--local", "-vv"]) == 0
    assert steps.steps() == [_deploy_check(80)]
    assert _summary(capsys.readouterr().err)[2] == (
        f"⏸ {_typed(*_run_batch(FIRST))}: not run: run-batch sends, and the run has no --broadcast"
    )


# On a network each step runs without --local, the deploy with the account that signs it. The Safe's signers execute
# each batch, so none is run: each is searched for on the network and checked at its block.
def test_on_a_network_each_step_reads_the_network_and_no_batch_is_run(monkeypatch, capsys):
    deployed = script_deploy.Deployed(RECORD, SENT, 88, [FIRST, SECOND])
    steps = _Steps(monkeypatch, saved=[FIRST, SECOND], landed=deployed, held={FIRST: 95, SECOND: 97})

    assert run_and_verify.main(NETWORK) == 0
    assert steps.calls == [
        ("run-script", *OPTIONS, "--broadcast", "--account", "deployer", "-vv"),
        ("verify-script", *OPTIONS, "--block", "88", "-vv"),
        ("search", str(FIRST), 88, "mainnet", False),
        ("verify-batch", str(FIRST), "--salt", "harbor_v1", "--network", "mainnet", "--block", "95", "-vv"),
        ("search", str(SECOND), 95, "mainnet", False),
        ("verify-batch", str(SECOND), "--salt", "harbor_v1", "--network", "mainnet", "--block", "97", "-vv"),
    ]
    assert f"      Command: none: on mainnet the Safe's signers execute it, from {FIRST} loaded in the Safe app" in (
        capsys.readouterr().err.splitlines()
    )


# On a network a batch the Safe's signers have not executed stops the run, which does not fail: it says what the
# signers do, and the command that, run again once they have, finds the batch and checks it. Later batches wait too.
# No command executes a batch on a network, so the step is named by its file, not by a command.
def test_a_network_run_stops_at_a_batch_not_executed_naming_the_command_to_run_again(monkeypatch, capsys):
    steps = _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST, SECOND]))

    assert run_and_verify.main(NETWORK) == 0
    assert [call[:2] for call in steps.calls] == [("verify-script", SCRIPT), ("search", str(FIRST))]
    printed = capsys.readouterr().err
    expected = [
        f"INFO  batch {FIRST}",
        f"      Command: none: on mainnet the Safe's signers execute it, from {FIRST} loaded in the Safe app",
        "      Waiting: mainnet does not hold this batch.",
        f"      How it knows: {BATCH_HOW}",
        f"      Next: the Safe's signers execute it; then run again: $ run-and-verify {' '.join(NETWORK)}",
    ]
    lines = printed.splitlines()
    start = lines.index(f"INFO  batch {FIRST}")
    assert lines[start : start + len(expected)] == expected
    assert _summary(printed, "mainnet")[-1] == f"⏸ batch {FIRST}: waiting for the Safe's signers to execute it"


# A local run ends with the command that does the same on the network, its account to be named; a network run does not.
def test_a_local_run_ends_with_the_command_that_does_the_same_on_the_network(monkeypatch, capsys):
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    run_and_verify.main(LOCAL)

    assert _summary(capsys.readouterr().err)[-1] == (
        f"On mainnet, the same: $ run-and-verify {' '.join(OPTIONS)} --broadcast --account <name> -vv"
    )

    _Steps(monkeypatch, saved=[FIRST], landed=script_deploy.Deployed(RECORD, SENT, 88, [FIRST]), held={FIRST: 95})
    run_and_verify.main(NETWORK)

    assert not any("On mainnet" in line for line in _summary(capsys.readouterr().err, "mainnet"))


# What follows `--` is the script's: it goes to the deploy, after the deploy's own arguments, as run-script takes a
# script's arguments, and to no check.
def test_words_after_double_dash_go_to_the_script_and_to_no_check(monkeypatch):
    words = ["--", "USD", "BTC"]
    steps = _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    assert run_and_verify.main([*LOCAL, *words]) == 0
    assert steps.steps() == [
        ("run-script", *OPTIONS, "--local", "--broadcast", "-vv", *words),
        _deploy_check(DEPLOYED),
        ("run-batch", str(FIRST), "mainnet", None),
        _check(FIRST, DEPLOYED + 1),
    ]


# Each command the run prints whole holds the script's arguments: the deploy's heading, the command that does the same
# on the network, and, on a network, the command to run again once the signers have executed a batch.
def test_each_printed_command_holds_the_scripts_arguments(monkeypatch, capsys):
    words = ["--", "USD", "BTC"]
    _Steps(monkeypatch, saved=[FIRST], blocks=[DEPLOYED + 1])

    run_and_verify.main([*LOCAL, *words])

    printed = capsys.readouterr().err
    assert printed.splitlines()[0] == f"INFO  $ run-script {' '.join(LOCAL)} -- USD BTC"
    assert _summary(printed)[-1] == (
        f"On mainnet, the same: $ run-and-verify {' '.join(OPTIONS)} --broadcast --account <name> -vv -- USD BTC"
    )

    _Steps(monkeypatch, found=script_deploy.Deployed(RECORD, SENT, 80, [FIRST]))
    run_and_verify.main([*NETWORK, *words])

    again = f"$ run-and-verify {' '.join(NETWORK)} -- USD BTC"
    assert f"      Next: the Safe's signers execute it; then run again: {again}" in capsys.readouterr().err.splitlines()


# A script that sends no transaction is run each time, though the node holds a save of its batches: a run changes
# nothing on the node. The batch it saves is what follows, its deploy checked at the block the batch was built at.
def test_a_script_that_sends_nothing_is_run_though_the_node_holds_a_save_of_it(monkeypatch, capsys):
    held = script_deploy.Deployed(None, [], 77, [FIRST])
    built = script_deploy.Deployed(None, [], 90, [SECOND])
    steps = _Steps(monkeypatch, found=held, saved=[SECOND], landed=built, blocks=[91])

    assert run_and_verify.main(LOCAL) == 0
    assert steps.steps() == [
        ("run-script", *OPTIONS, "--local", "--broadcast", "-vv"),
        _deploy_check(90),
        ("run-batch", str(SECOND), "mainnet", None),
        _check(SECOND, 91),
    ]
    printed = capsys.readouterr().err
    assert printed.splitlines()[:3] == [
        f"INFO  $ run-script {' '.join(LOCAL)}",
        "      Run: the script sends no transaction, so it is run each time.",
        f"      How it knows: {DEPLOY_HOW}",
    ]
    assert _summary(printed)[0] == (
        f"✓ {_typed('run-script', *LOCAL)}: deployed, sending no transaction, its batches built at block 90; "
        "batches saved: 1"
    )


# A run of such a script that saves no batch, as when nothing is left for it to do or the node holds its batch already,
# is followed by the script's newest save: its batch is searched for after the block it was built at, and checked
# where the node holds it.
def test_a_run_that_saves_no_batch_checks_the_newest_save(monkeypatch, capsys):
    held = script_deploy.Deployed(None, [], 77, [FIRST])
    steps = _Steps(monkeypatch, found=held, saved=[], landed=held, held={FIRST: 84})

    assert run_and_verify.main(LOCAL) == 0
    assert steps.calls == [
        ("run-script", *OPTIONS, "--local", "--broadcast", "-vv"),
        _deploy_check(77),
        ("search", str(FIRST), 77, "local", True),
        _check(FIRST, 84),
    ]
    assert _summary(capsys.readouterr().err)[0] == (
        f"✓ {_typed('run-script', *LOCAL)}: ran, sending no transaction and saving no batch: its newest save, built at "
        "block 77, is what follows"
    )
