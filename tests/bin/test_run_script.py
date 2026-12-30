"""Tests for run_script, the command run-script — the forge script runner shared by every repo built on bao-base,
and the tooling that performs their deployments.

Almost none of these need a process or a fixture directory. The runner decides what to run in pure
functions — `forge_command`, `forge_arguments`, `deploy_state_dir`, `solidity_environment` — so a
test asserts the exact command and environment by calling them. The bash version this replaced could
only be checked by putting stub `forge` and `cast` executables on PATH and reading back what they
were handed, which tested the stubs as much as the runner.
"""

import contextlib
import itertools
import json
import os
import pathlib
import re
import time
from datetime import datetime, timezone

import pytest

from bao_base import anvil_fork, log, run_script

NOW = datetime(2026, 8, 25, 12, 30, 45, tzinfo=timezone.utc)

# The commit `git rev-parse HEAD` answers in the stubbed project.
HEAD = "0123456789abcdef0123456789abcdef01234567"


def _invocation(**overrides):
    """A minimal valid invocation, with the field under test overridden."""
    return run_script.Invocation(
        script_path=overrides.pop("script_path", pathlib.Path("script/Deploy_Thing_mainnet.s.sol")),
        salt=overrides.pop("salt", "harbor_v1"),
        network=overrides.pop("network", "mainnet"),
        **overrides,
    )


def _pair_index(command, first, second):
    """Index of `first` where `second` immediately follows it, or -1."""
    for i in range(len(command) - 1):
        if command[i] == first and command[i + 1] == second:
            return i
    return -1


# ── The default entry point ───────────────────────────────────────────────────────────────────────


def test_default_entry_point_passes_the_salt():
    # The default is bao-base's own entry point, Deployer.run(string): the salt prefix alone. The network reaches the
    # script in its environment, so nothing but the salt follows the signature.
    command = run_script.forge_command(_invocation())
    signature = _pair_index(command, "--sig", "run(string)")
    assert signature != -1, command
    assert command[signature + 2] == "harbor_v1"
    assert command[signature + 3] == "--rpc-url", command


def test_run_script_runs_the_contract_its_path_names():
    # forge is given the script's path, in any folder, and the contract its file's name names: the file and the contract
    # it holds are named the same, as forge's records and the batch files name the script by its contract.
    path = pathlib.Path("script/sub/Deploy_ETH_HarborYield_mainnet.s.sol")
    command = run_script.forge_command(_invocation(script_path=path))
    assert command[:5] == ["forge", "script", str(path), "--tc", "Deploy_ETH_HarborYield_mainnet"]


def test_forge_is_given_the_verbosity_the_run_is_given():
    # -v, counted, is forge's verbosity: none without it
    assert "-vv" in run_script.forge_command(_invocation(verbosity=2))
    assert not any(argument.startswith("-v") for argument in run_script.forge_command(_invocation()))


def test_words_after_double_dash_are_the_scripts_arguments_with_the_salt():
    # A script that takes arguments declares run(string,string[]): the salt prefix, then the words as forge reads a
    # list of strings, each in double quotes, where a word keeps its space or its comma. Nothing else follows the
    # signature.
    command = run_script.forge_command(_invocation(arguments=("USD", "B TC", "a,b")))
    assert command.count("--sig") == 1, command
    signature = _pair_index(command, "--sig", "run(string,string[])")
    assert signature != -1, command
    assert command[signature + 2 : signature + 5] == ["harbor_v1", '["USD","B TC","a,b"]', "--rpc-url"], command


def test_a_passthrough_replaces_the_default_entry_point():
    # A script on a signature of its own is run this way. Adding the default as well would hand forge two --sig
    # flags, leaving it to run whichever it saw last.
    command = run_script.forge_command(_invocation(passthrough=("--sig", "run(string,bool)", "harbor_v1", "false")))
    assert command.count("--sig") == 1, command
    assert _pair_index(command, "--sig", "run(string,bool)") != -1, command


def test_a_passthrough_still_gets_the_mode_flags():
    # The caller overrides the entry point, not the run: --broadcast still has to reach forge.
    command = run_script.forge_command(_invocation(broadcast=True, passthrough=("--sig", "run()")))
    assert "--broadcast" in command


# ── Modes ─────────────────────────────────────────────────────────────────────────────────────────


def test_a_dry_run_does_not_broadcast():
    # The default has to be the harmless one: a runner that broadcast unless told otherwise would
    # make every mistyped command an on-chain one.
    assert "--broadcast" not in run_script.forge_arguments(_invocation())


def test_broadcast_adds_slow_and_verify():
    arguments = run_script.forge_arguments(_invocation(broadcast=True))
    assert {"--broadcast", "--slow", "--verify"} <= set(arguments)


# The explorer's verification queue can hold a contract for minutes: forge asks after each 10 seconds, 30 times, up to 5
# minutes a contract, where its own 5 tries 5 seconds apart gave up on each of a deploy's 4.
def test_a_broadcast_waits_for_the_explorers_verification_queue():
    arguments = run_script.forge_arguments(_invocation(broadcast=True))
    assert _pair_index(arguments, "--retries", "30") >= 0
    assert _pair_index(arguments, "--delay", "10") >= 0


def test_a_local_broadcast_neither_verifies_nor_paces():
    # There is no explorer to verify against on a local node, and no reason to pace transactions for
    # one that mines them instantly.
    arguments = run_script.forge_arguments(_invocation(local=True, broadcast=True))
    assert "--broadcast" in arguments
    assert "--verify" not in arguments
    assert "--slow" not in arguments
    assert "--retries" not in arguments and "--delay" not in arguments


def test_local_impersonates_the_anvil_sender():
    arguments = run_script.forge_arguments(_invocation(local=True))
    assert "--unlocked" in arguments
    assert _pair_index(arguments, "--sender", run_script.ANVIL_SENDER) != -1


def test_an_explicit_account_replaces_the_impersonated_sender():
    # Naming an account means signing as it; also passing the impersonated default would leave forge
    # with two senders and no way for the caller to know which signed.
    arguments = run_script.forge_arguments(_invocation(local=True, account="deployer"))
    assert _pair_index(arguments, "--account", "deployer") != -1
    assert "--sender" not in arguments


def test_resume_is_forwarded():
    assert "--resume" in run_script.forge_arguments(_invocation(resume=True))


def test_ffi_is_always_enabled():
    # The deploy scripts shell out for address prediction, so a run without it fails partway rather
    # than at the start.
    assert "--ffi" in run_script.forge_arguments(_invocation())
    assert "--ffi" in run_script.forge_arguments(_invocation(local=True, broadcast=True))


def test_local_runs_against_the_local_rpc_not_the_named_network():
    # --network still names the chain being modelled, and the state files are kept under it, but the
    # transactions go to the local node.
    arguments = run_script.forge_arguments(_invocation(local=True, network="mainnet"))
    assert _pair_index(arguments, "--rpc-url", "local") != -1


def test_the_script_s_connection_retries_the_provider_s_refusals():
    # A provider refuses a request over its rate limit (HTTP 429): the fork and the endpoint the script sends through
    # retry it with a backoff, on a network and on a local node, whose fork reads through the same provider.
    for invocation in (_invocation(), _invocation(local=True)):
        arguments = run_script.forge_arguments(invocation)
        assert _pair_index(arguments, "--fork-retries", "100") != -1, arguments
        assert _pair_index(arguments, "--fork-retry-backoff", "5000") != -1, arguments


def test_a_local_run_sends_legacy_transactions():
    # A legacy transaction needs no fee estimate. The estimate asks anvil for a fee history, anvil asks the provider for
    # the block it forked, and for a block far behind the head the provider answers HTTP 503 until the request times
    # out: a fork of an old block could not broadcast. A network's fees are real, so it keeps the estimate.
    assert "--legacy" in run_script.forge_arguments(_invocation(local=True))
    assert "--legacy" not in run_script.forge_arguments(_invocation(broadcast=True, account="deployer"))


# ── Deployment state ──────────────────────────────────────────────────────────────────────────────


def test_a_real_run_writes_state_under_its_network():
    assert run_script.deploy_state_dir(_invocation(), pathlib.Path("/repo"), NOW) == pathlib.Path(
        "/repo/deployments/mainnet"
    )


def test_a_local_run_is_kept_apart_from_the_real_one():
    # A throwaway anvil deployment must never be readable as the state of a real network.
    assert run_script.deploy_state_dir(_invocation(local=True), pathlib.Path("/repo"), NOW) == pathlib.Path(
        "/repo/deployments/local/mainnet"
    )


def test_timestamping_separates_successive_local_runs():
    state_dir = run_script.deploy_state_dir(_invocation(local=True, timestamp=True), pathlib.Path("/repo"), NOW)
    assert state_dir == pathlib.Path("/repo/deployments/local-2026-08-25T12:30:45Z/mainnet")


def test_the_script_reads_one_state_file_and_writes_its_pending_sibling():
    # The separation is what stops forge's simulation pass polluting the file the broadcast pass
    # reads — the two passes run the same Solidity against the same paths.
    environment = run_script.solidity_environment(_invocation(), pathlib.Path("/repo/deployments/mainnet"), NOW, HEAD)
    assert environment["DEPLOY_STATE_FILE_READ"] == "/repo/deployments/mainnet/harbor_v1.state.json"
    assert environment["DEPLOY_STATE_FILE_WRITE"] == "/repo/deployments/mainnet/harbor_v1.state.json.pending"


def test_the_script_saves_its_batches_in_a_pending_folder():
    # Beside the batch folder, as the state file's `.pending` is beside it: a batch reaches the folder only when the run
    # succeeds, so a failed run leaves none for the next run to take as its deploy.
    environment = run_script.solidity_environment(_invocation(), pathlib.Path("/repo/deployments/mainnet"), NOW, HEAD)
    assert environment["SAFE_BATCH_DIR"] == "/repo/deployments/mainnet/batch.pending"


# forge's defaults, as `forge config --json` gives them: the gas of a script's run, and the memory of one execution.
FORGE_GAS_LIMIT = 1_073_741_824
FORGE_MEMORY_LIMIT = 134_217_728
# The EVM charges 3 gas a word of memory plus the square of the words over 512. 134,217,728 bytes is 4,194,304 words:
# 3 * 4,194,304 = 12,582,912, and 4,194,304**2 // 512 = 34,359,738,368.
SCRIPT_GAS_LIMIT = FORGE_GAS_LIMIT + 12_582_912 + 34_359_738_368


def test_the_script_gets_forges_gas_and_what_memory_to_its_limit_costs():
    # Memory alone never runs the script out of gas: forge's memory limit stops it first. Its computation keeps
    # forge's own budget.
    config = {"gas_limit": FORGE_GAS_LIMIT, "memory_limit": FORGE_MEMORY_LIMIT}
    assert run_script.script_gas_limit(config) == SCRIPT_GAS_LIMIT


def test_the_network_reaches_the_script_in_its_environment():
    # The default entry point takes the salt alone: the deploy machinery reads the network from the environment.
    environment = run_script.solidity_environment(_invocation(), pathlib.Path("/repo"), NOW, HEAD)
    assert environment["NETWORK"] == "mainnet"


def test_the_commit_reaches_the_script_in_its_environment():
    # The deploy records it on each entry it writes; "" names none.
    assert run_script.solidity_environment(_invocation(), pathlib.Path("/r"), NOW, HEAD)["DEPLOY_SOURCE_COMMIT"] == HEAD
    assert run_script.solidity_environment(_invocation(), pathlib.Path("/r"), NOW, "")["DEPLOY_SOURCE_COMMIT"] == ""


def test_no_run_asks_the_script_to_execute_its_batches():
    # A local run saves its batches as a mainnet run does: each is left for its signer, on the node as on mainnet.
    assert "EXECUTE_LOCAL" not in run_script.solidity_environment(_invocation(), pathlib.Path("/r"), NOW, HEAD)
    assert "EXECUTE_LOCAL" not in run_script.solidity_environment(
        _invocation(local=True), pathlib.Path("/r"), NOW, HEAD
    )


_CHANGED = " M src/minter/Minter_v4.sol\n M lib/bao-base\n"


def test_a_live_broadcast_from_a_changed_tree_is_refused_naming_each_change():
    # No commit holds the code it would deploy: a submodule moved or edited counts as a change.
    refusal = run_script.tree_refusal(_invocation(broadcast=True, account="deployer"), _CHANGED)
    assert refusal == (
        "a broadcast to mainnet is refused: the tree has uncommitted changes, so no commit holds the code it would"
        " deploy:\n M src/minter/Minter_v4.sol\n M lib/bao-base"
    )


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({"broadcast": True, "account": "deployer"}, ""),
        ({"broadcast": True, "local": True}, _CHANGED),
        ({}, _CHANGED),
    ],
    ids=["a clean tree", "a local node", "a dry run"],
)
def test_a_run_that_deploys_nothing_live_or_from_a_clean_tree_is_not_refused(overrides, status):
    assert run_script.tree_refusal(_invocation(**overrides), status) is None


def test_the_commit_is_heads_for_a_clean_tree_and_none_for_a_changed_one():
    assert run_script.source_commit("", HEAD) == HEAD
    assert run_script.source_commit(_CHANGED, HEAD) == ""


def test_a_batch_is_described_by_its_script_and_salt_when_no_message_is_given():
    assert run_script.safe_batch_description(_invocation()) == "Deploy_Thing_mainnet --salt harbor_v1"


def test_an_over_long_description_is_truncated_rather_than_rejected():
    # Safe refuses a longer one, and finding that out at the end of a deployment is the worst moment.
    description = run_script.safe_batch_description(_invocation(message="x" * 500))
    assert len(description) == run_script.MAX_DESCRIPTION
    assert description.endswith("...")


# ── Settling the pending state file ───────────────────────────────────────────────────────────────


def test_a_broadcast_run_promotes_its_pending_state(tmp_path):
    pending, final = tmp_path / "s.json.pending", tmp_path / "s.json"
    pending.write_text("new")
    final.write_text("old")
    run_script.promote_or_discard(pending, final, broadcast=True)
    assert final.read_text() == "new"
    assert not pending.exists()


def test_a_dry_run_discards_its_pending_state(tmp_path):
    # Its addresses were never deployed, so keeping them would leave a state file describing a chain
    # that does not exist — and the next run would read it as though it did.
    pending, final = tmp_path / "s.json.pending", tmp_path / "s.json"
    pending.write_text("simulated")
    final.write_text("real")
    run_script.promote_or_discard(pending, final, broadcast=False)
    assert final.read_text() == "real"
    assert not pending.exists()


def test_nothing_is_settled_when_the_script_wrote_no_state(tmp_path):
    final = tmp_path / "s.json"
    final.write_text("real")
    assert run_script.promote_or_discard(tmp_path / "s.json.pending", final, broadcast=True) is None
    assert final.read_text() == "real"


# ── The argument contract ─────────────────────────────────────────────────────────────────────────


# The script the parsing tests name, by its path, which each finds in its working folder
THING = "script/Deploy_Thing_mainnet.s.sol"


@pytest.fixture
def a_script(tmp_path, monkeypatch):
    """A working folder holding the script `THING`."""
    (tmp_path / "script").mkdir()
    (tmp_path / THING).write_text("")
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    "argv, expected",
    [
        ([THING, "--salt", "s"], "--network"),
        ([THING, "--network", "mainnet"], "--salt"),
        (["--salt", "s", "--network", "mainnet"], "script"),
    ],
    ids=["network missing", "salt missing", "script missing"],
)
def test_a_missing_requirement_names_itself(a_script, argv, expected, capsys):
    # --network names the RPC, the state folder and the script's NETWORK: without it the deployment would target
    # whatever the RPC defaulted to.
    with pytest.raises(SystemExit) as raised:
        run_script.parse_arguments(argv)
    assert raised.value.code == 2
    assert expected in capsys.readouterr().err


def test_a_broadcast_not_on_a_local_node_needs_an_account(a_script, capsys):
    # A broadcast that is not local is signed with a keystore account; a dry run sends nothing, and a local node's
    # sender is impersonated.
    with pytest.raises(SystemExit) as raised:
        run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", "--broadcast"])
    assert raised.value.code == 2
    assert (
        "run-script: error: --account required: a broadcast that is not --local signs with a keystore account"
        in capsys.readouterr().err.splitlines()
    )
    for accepted in (["--broadcast", "--account", "deployer"], [], ["--local", "--broadcast"]):
        run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", *accepted])


def test_timestamp_without_local_is_refused(a_script, capsys):
    # It names a subdirectory of the local state directory, which only exists in local mode; accepted
    # silently it would write state somewhere no later run reads.
    with pytest.raises(SystemExit) as raised:
        run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", "--timestamp"])
    assert raised.value.code == 2
    assert "run-script: error: --timestamp requires --local" in capsys.readouterr().err.splitlines()


def test_an_unknown_option_is_refused_rather_than_forwarded_to_forge(a_script, capsys):
    # Forwarding it would surface as a forge error about a flag the caller never typed at forge.
    with pytest.raises(SystemExit) as raised:
        run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", "--wat"])
    assert raised.value.code == 2
    assert "run-script: error: unrecognized arguments: --wat" in capsys.readouterr().err.splitlines()


def test_everything_after_the_separator_is_left_for_forge(a_script):
    # Where the first word past `--` starts with `-`, every word there is forge's, and none the script's: including
    # things that look like the runner's own flags.
    invocation = run_script.parse_arguments(
        [THING, "--salt", "s", "--network", "mainnet", "--", "--sig", "run()", "--local", "-vv"]
    )
    assert invocation.passthrough == ("--sig", "run()", "--local", "-vv")
    assert invocation.arguments == ()
    assert (invocation.local, invocation.verbosity) == (False, 0)


def test_words_after_the_separator_that_start_with_no_dash_are_the_scripts(a_script):
    # They are the script's arguments, in their order, and forge is handed none of them as its own.
    invocation = run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", "--", "USD", "BTC"])
    assert (invocation.arguments, invocation.passthrough) == (("USD", "BTC"), ())


@pytest.mark.parametrize(
    "words, refusal",
    [
        (
            ["USD", "--slow"],
            "run-script: error: after --, --slow follows a script's argument: the words there are the script's "
            "arguments, or, where the first starts with -, forge's",
        ),
        (
            ['U"SD'],
            "run-script: error: after --, the script's argument U\"SD holds a double quote, which forge's list of "
            "strings cannot hold",
        ),
    ],
    ids=["a-flag-after-an-argument", "a-double-quote"],
)
def test_a_flag_after_a_scripts_argument_and_a_word_with_a_double_quote_are_refused(a_script, capsys, words, refusal):
    # Before anything runs: a flag among a script's arguments would reach the script as one of them, and forge reads a
    # double quote as the end of the word.
    with pytest.raises(SystemExit) as raised:
        run_script.parse_arguments([THING, "--salt", "s", "--network", "mainnet", "--", *words])
    assert raised.value.code == 2
    assert refusal in capsys.readouterr().err.splitlines()


def test_the_runner_s_own_flags_are_read_wherever_they_appear(a_script):
    # The script is positional, so a flag after it must still be the runner's — argparse's
    # REMAINDER would have swallowed these, which is why `--` is split off before it runs.
    invocation = run_script.parse_arguments(
        [THING, "--salt", "s", "--network", "mainnet", "--broadcast", "-v", "--account", "deployer", "-v"]
    )
    assert (invocation.broadcast, invocation.verbosity) == (True, 2)


# ── main: the order things happen in ──────────────────────────────────────────────────────────────
# The pure functions above say what a run WOULD be. These say what actually happens around it, which
# is where a deployment's state file can be lost: cleaned up too late, promoted when it should not
# have been, or deleted when it was the only record of a broadcast that half-succeeded. This is the
# one place a fake process earns its keep, because the sequencing is the behaviour.


# The owner the local node's BaoFactory answers: not BaoFactory's owner on mainnet, so a run that used a copy of that
# address instead of asking the factory would send as the wrong account.
NODE_FACTORY_OWNER = "0x000000000000000000000000000000000000fAc7"


class _Forge:
    """Stands in for every process `main` starts, and for what forge does to the state file.

    `cast chain-id` must answer or the runner aborts before composing anything; on a local node the factory answers
    `owner()` with NODE_FACTORY_OWNER, each `cast rpc` answers `null`, the owner's balance is 1 ETH, and `cast code`
    answers code at every address but those in `without_code` (lowercase). A `cast send`
    with `--value` is a transfer, any other the operator grant: each can be refused on its own. The forge call
    optionally writes the `.pending` file, as the real one does through the Solidity script, so a test can drive
    promote-and-discard through `main` rather than around it, and saves a batch file for each of `batches`, in that
    order, as the script's flushes would, each making one call, whose data is the batch's name in hex.
    `forge config --json` answers the broadcast folder `broadcast_folder`, and
    `forge --version` answers as forge 1.10.1 does. With
    `recorded`, the script's run writes forge's record of the transactions it sent, of the receipts it holds of them,
    `receipts` (each one's status by hash, none for a hash it lacks; by default each mined, `0x1`), and of the libraries
    it linked, `linked`, as forge does: `run-latest.json` and a copy named for the run's time, under `dry-run/` for a
    run that does not broadcast. It stands in for the verification report's writer too, which asks the explorer: each
    call's project, network, salt, whether it asks about everything, and whether the state file is there by then are
    kept in `reports`, and the call raises `report_refusal` when set."""

    def __init__(self):
        self.calls = []
        self.returncode = 0
        self.rpc_fails = False
        self.owner_fails = False
        self.transfer_fails = False
        self.send_fails = False
        self.pending_written = None
        self.pending_seen_by_forge = None
        self.forge_environment = None
        self.batches: tuple[str, ...] = ()
        self.broadcast_folder = "broadcast"
        self.recorded: tuple[str, ...] | None = None
        self.receipts: dict[str, str] | None = None
        self.linked: tuple[str, ...] = ()
        self.git_status = ""
        self.without_code = set()
        self.reports = []
        self.report_refusal = None

    def write_report(self, root, network, salt, every, fetch, now):
        state_file = root / "deployments" / network / f"{salt}.state.json"
        self.reports.append((root, network, salt, every, state_file.is_file()))
        if self.report_refusal is not None:
            raise self.report_refusal
        return pathlib.Path("deployments") / network / f"{salt}.state.md"

    def run(self, command, **kwargs):
        self.calls.append(command)
        if command[:2] == ["git", "status"]:
            return _Completed(self.git_status)
        if command[:2] == ["git", "rev-parse"]:
            return _Completed(HEAD + "\n")
        if command[0] == "cast":
            return self._cast(command)
        if command == ["forge", "--version"]:
            return _Completed("forge Version: 1.10.1\n")
        if command[:2] == ["forge", "config"]:
            return _Completed(
                json.dumps(
                    {
                        "broadcast": self.broadcast_folder,
                        "gas_limit": FORGE_GAS_LIMIT,
                        "memory_limit": FORGE_MEMORY_LIMIT,
                    }
                )
            )
        # forge: record whether a stale pending file was still there when it started, then write the
        # one the Solidity script would have written.
        self.forge_environment = kwargs.get("env", {})
        pending = pathlib.Path(self.forge_environment["DEPLOY_STATE_FILE_WRITE"])
        self.pending_seen_by_forge = pending.exists()
        if self.pending_written is not None:
            pending.parent.mkdir(parents=True, exist_ok=True)
            pending.write_text(self.pending_written)
        # where the script saves them, as `Deployer._batchDirectory` reads it: SAFE_BATCH_DIR, else the state folder's
        # batch folder
        folder = pathlib.Path(
            self.forge_environment.get(
                "SAFE_BATCH_DIR", str(pathlib.Path(self.forge_environment["DEPLOY_STATE_DIR"]) / "batch")
            )
        )
        name = f"{self.forge_environment['SAFE_BATCH_NAME']}_{self.forge_environment['SAFE_BATCH_TIMESTAMP']}"
        for order, suffix in enumerate(self.batches):
            folder.mkdir(parents=True, exist_ok=True)
            batch = folder / f"{name}_{suffix}.json"
            call = {"to": NODE_FACTORY_OWNER, "value": "0", "data": "0x" + suffix.encode().hex()}
            batch.write_text(json.dumps({"transactions": [call]}))
            # saved one second apart, in this order
            os.utime(batch, ns=(order * 10**9, (1_000_000_000 + order) * 10**9))
        if self.recorded is not None:
            folder = pathlib.Path(self.broadcast_folder) / "Deploy_Thing_mainnet.s.sol" / "1"
            folder = folder if "--broadcast" in command else folder / "dry-run"
            folder.mkdir(parents=True, exist_ok=True)
            written = int(time.time() * 1000)
            receipts = self.receipts if self.receipts is not None else {sent: "0x1" for sent in self.recorded}
            record = json.dumps(
                {
                    "transactions": [{"hash": sent} for sent in self.recorded],
                    "receipts": [{"transactionHash": sent, "status": status} for sent, status in receipts.items()],
                    "libraries": list(self.linked),
                    "timestamp": written,
                }
            )
            (folder / "run-latest.json").write_text(record)
            (folder / f"run-{written}.json").write_text(record)
        return _Completed(returncode=self.returncode)

    def _cast(self, command):
        subcommand = command[1]
        if subcommand == "chain-id":
            return (
                _Completed(returncode=1, stderr="Error: error sending request\n")
                if self.rpc_fails
                else _Completed("1\n")
            )
        if subcommand == "call":
            if self.owner_fails:
                return _Completed(
                    returncode=1,
                    stderr="Error: could not decode output; did you specify the wrong function return data type?\n",
                )
            return _Completed(f"{NODE_FACTORY_OWNER}\n")
        if subcommand == "send" and "--value" in command:
            return (
                _Completed(returncode=1, stderr="Error: insufficient funds for gas * price + value\n")
                if self.transfer_fails
                else _Completed()
            )
        if subcommand == "send":
            return (
                _Completed(returncode=1, stderr="Error: execution reverted: Unauthorized\n")
                if self.send_fails
                else _Completed()
            )
        if subcommand == "balance":
            return _Completed("1.000000000000000000\n")
        if subcommand == "code":
            return _Completed("0x\n" if command[2].lower() in self.without_code else "0x6080\n")
        return _Completed("null\n")


class _Completed:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A project root holding one script, with every process `main` would start replaced."""
    (tmp_path / "foundry.toml").write_text('[profile.default]\nsrc = "src"\n')
    (tmp_path / "script").mkdir()
    (tmp_path / "script" / "Deploy_Thing_mainnet.s.sol").write_text("")
    monkeypatch.chdir(tmp_path)

    forge = _Forge()
    monkeypatch.setattr(run_script.subprocess, "run", forge.run)
    # the forge script runs to its end through bao_base.program, which gives back its exit status alone
    monkeypatch.setattr(run_script.program, "run", lambda command, **popen: forge.run(command, **popen).returncode)
    monkeypatch.setattr(run_script.etherscan_report, "write", forge.write_report)
    return forge


def _invoke(*arguments):
    return run_script.main([THING, *arguments])


def _state_files(tmp_path):
    directory = tmp_path / "deployments" / "mainnet"
    return directory / "harbor_v1.state.json.pending", directory / "harbor_v1.state.json"


def test_a_stale_pending_file_is_removed_before_forge_runs(project, tmp_path, monkeypatch):
    # Ordering is the whole point: cleaned up after forge instead, it would delete the state that
    # run had just written and the deployment would be unrecorded.
    pending, _ = _state_files(tmp_path)
    pending.parent.mkdir(parents=True)
    pending.write_text("left by a prior failed run")
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert project.pending_seen_by_forge is False


def test_forge_is_named_before_the_script_runs(project, logged):
    # A line naming forge and the version its --version prints comes before forge runs the script.
    _invoke("--salt", "harbor_v1", "--network", "mainnet")

    asked = _position(project.calls, "forge", "--version")
    script = _position(project.calls, "forge", "script")
    assert -1 < asked < script, project.calls
    assert "INFO  forge 1.10.1" in logged.readouterr().err.splitlines()


def test_a_failed_run_keeps_its_pending_file_and_exits_non_zero(project, tmp_path, monkeypatch):
    # It is the only record of how far a broadcast got, so it is deliberately not tidied away.
    pending, _ = _state_files(tmp_path)
    project.returncode = 1
    project.pending_written = "partial"
    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")
    assert str(raised.value) == f"forge exited 1\nState:      .pending left for debugging at {pending}"
    assert pending.read_text() == "partial"


def test_a_broadcast_promotes_its_pending_file(project, tmp_path, monkeypatch):
    pending, final = _state_files(tmp_path)
    project.pending_written = "deployed"
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")
    assert final.read_text() == "deployed"
    assert not pending.exists()


def test_a_dry_run_discards_its_pending_file(project, tmp_path, monkeypatch):
    # Nothing was deployed, so keeping it would leave a state file describing a chain that does not
    # exist — and the next run would read it as though it did.
    pending, final = _state_files(tmp_path)
    project.pending_written = "simulated"
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert not pending.exists()
    assert not final.exists()


def _batch_folders(tmp_path):
    directory = tmp_path / "deployments" / "mainnet"
    return directory / "batch.pending", directory / "batch"


def test_a_successful_run_moves_its_batches_into_the_batch_folder(project, tmp_path):
    # Each in the order saved, and none left behind.
    pending, folder = _batch_folders(tmp_path)
    project.batches = ("seed@harbor_multisig", "configure@harbor_multisig")

    saved = _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert [tmp_path / file for file in saved] == [
        folder / f"Deploy_Thing_mainnet_{timestamp}_{batch}@harbor_multisig.json" for batch in ("seed", "configure")
    ]
    assert not pending.exists()


def test_a_failed_run_leaves_its_batches_out_of_the_batch_folder(project, tmp_path):
    # A failed run's batch in the folder would be taken as the deploy of a script that sends nothing. It is kept beside
    # the folder for debugging, as the state file's `.pending` is.
    pending, folder = _batch_folders(tmp_path)
    project.returncode = 1
    project.batches = ("GOLD@harbor_multisig",)

    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet")

    assert str(raised.value) == f"forge exited 1\nBatches:    left for debugging in {pending}"
    assert not folder.exists()
    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert [file.name for file in pending.iterdir()] == [f"Deploy_Thing_mainnet_{timestamp}_GOLD@harbor_multisig.json"]


# A run whose forge fails once every transaction it broadcast is mined, as when verifying the contracts on the explorer
# fails, has deployed: its state is promoted and its batches moved into the batch folder, as a run's that succeeds. It
# still exits non-zero.
def test_a_run_forge_fails_after_its_broadcast_is_mined_keeps_its_state_and_batches(project, tmp_path):
    pending, final = _state_files(tmp_path)
    pending_batches, folder = _batch_folders(tmp_path)
    project.returncode = 1
    project.pending_written = "deployed"
    project.batches = ("SILVER@harbor_multisig",)
    project.recorded = ("0xaa", "0xbb")

    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    assert str(raised.value) == (
        "forge exited 1 once every transaction it sent was mined "
        "(broadcast/Deploy_Thing_mainnet.s.sol/1/run-latest.json): the run deployed, so its state and batches are kept"
    )
    assert final.read_text() == "deployed"
    assert not pending.exists()
    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert [file.name for file in folder.iterdir()] == [f"Deploy_Thing_mainnet_{timestamp}_SILVER@harbor_multisig.json"]
    assert not pending_batches.exists()


# A run whose forge fails before every transaction it broadcast is mined keeps its state and batches pending, as any
# failed run: forge holds no receipt of a transaction, or holds one of a transaction that reverted.
@pytest.mark.parametrize("receipts", [{"0xaa": "0x1"}, {"0xaa": "0x1", "0xbb": "0x0"}], ids=["unmined", "reverted"])
def test_a_run_forge_fails_before_its_broadcast_is_mined_keeps_its_state_and_batches_pending(
    project, tmp_path, receipts
):
    pending, final = _state_files(tmp_path)
    pending_batches, folder = _batch_folders(tmp_path)
    project.returncode = 1
    project.pending_written = "partial"
    project.batches = ("SILVER@harbor_multisig",)
    project.recorded = ("0xaa", "0xbb")
    project.receipts = receipts

    with pytest.raises(log.Failure, match="^forge exited 1\n"):
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    assert (pending.read_text(), final.exists(), folder.exists()) == ("partial", False, False)
    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    names = [file.name for file in pending_batches.iterdir()]
    assert names == [f"Deploy_Thing_mainnet_{timestamp}_SILVER@harbor_multisig.json"]


# A live broadcast that deployed, forge succeeding or failing once every transaction it sent is mined, writes the
# verification report of the network's state file once the state is promoted, asking Etherscan only about what the
# report does not show verified. A run forge failed still exits non-zero.
@pytest.mark.parametrize("returncode", [0, 1], ids=["forge-succeeded", "forge-failed-once-mined"])
def test_a_live_broadcast_that_deployed_writes_the_verification_report(project, tmp_path, returncode):
    project.returncode = returncode
    project.pending_written = "deployed"
    project.recorded = ("0xaa",)

    with pytest.raises(log.Failure) if returncode else contextlib.nullcontext():
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    assert project.reports == [(tmp_path, "mainnet", "harbor_v1", False, True)]


# A local node has no explorer, and a dry run deployed nothing: neither writes the report.
@pytest.mark.parametrize("arguments", [["--local", "--broadcast"], []], ids=["local-broadcast", "dry-run"])
def test_a_local_broadcast_or_a_dry_run_writes_no_verification_report(project, arguments):
    _invoke("--salt", "harbor_v1", "--network", "mainnet", *arguments)

    assert project.reports == []


# A report Etherscan refuses fails the run, after the deploy's state and batches are kept and the next steps named.
def test_a_refused_verification_report_fails_the_run_after_the_deploy_is_kept(project, tmp_path, logged):
    project.report_refusal = run_script.state_findings.EtherscanRefused("Etherscan getsourcecode 0xa1")
    pending, final = _state_files(tmp_path)
    _, folder = _batch_folders(tmp_path)
    project.pending_written = "deployed"
    project.batches = ("GOLD@harbor_multisig",)
    project.recorded = ("0xaa",)

    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    assert str(raised.value) == "the verification report is not written: Etherscan getsourcecode 0xa1"
    assert (final.read_text(), pending.exists(), len(list(folder.iterdir()))) == ("deployed", False, 1)
    assert "INFO  Next, for the signers" in logged.readouterr().err


def test_a_stale_pending_batch_folder_is_removed_before_forge_runs(project, tmp_path):
    # Left by a failed run: moved into the folder by the next run that succeeds, its batch would be taken as that run's.
    pending, folder = _batch_folders(tmp_path)
    pending.mkdir(parents=True)
    stale = "Deploy_Thing_mainnet_2026-01-01T00:00:00Z_GOLD@harbor_multisig.json"
    (pending / stale).write_text("{}")

    _invoke("--salt", "harbor_v1", "--network", "mainnet")

    assert not (folder / stale).exists()
    assert not pending.exists()


def test_forge_runs_the_script_with_that_gas_limit(project):
    # The stub's `forge config` answers forge's defaults.
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert project.forge_environment["FOUNDRY_GAS_LIMIT"] == str(SCRIPT_GAS_LIMIT)


def test_forge_is_told_where_the_state_files_are(project, tmp_path, monkeypatch):
    # The pure function builds the environment; this is the wiring that hands it over. Without it the
    # script would read and write wherever the ambient environment happened to point.
    pending, final = _state_files(tmp_path)
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert project.forge_environment["DEPLOY_STATE_FILE_READ"] == str(final)
    assert project.forge_environment["DEPLOY_STATE_FILE_WRITE"] == str(pending)
    assert project.forge_environment["NETWORK"] == "mainnet"


def test_forge_keeps_the_ambient_environment_as_well(project, monkeypatch):
    # Added to the environment rather than replacing it: forge needs PATH to find solc, and the RPC
    # aliases it resolves live in the caller's environment too.
    monkeypatch.setenv("SOME_AMBIENT_SETTING", "kept")
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert project.forge_environment["SOME_AMBIENT_SETTING"] == "kept"
    assert "PATH" in project.forge_environment


def test_an_unreachable_rpc_stops_before_forge_runs(project, monkeypatch):
    # Nothing downstream is meaningful without a chain id, and running forge anyway would fail with
    # forge's own error rather than the one naming the RPC that could not be reached.
    project.rpc_fails = True
    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert "RPC failed" in str(raised.value)
    assert not any(command[0] == "forge" for command in project.calls)


def test_run_script_refuses_a_path_with_no_script_before_any_process_starts(project, capsys):
    with pytest.raises(SystemExit) as raised:
        run_script.main(["script/Deploy_Missing_mainnet.s.sol", "--salt", "s", "--network", "mainnet"])
    assert raised.value.code == 2
    refusal = "run-script: error: argument script: script/Deploy_Missing_mainnet.s.sol: no such file"
    assert refusal in capsys.readouterr().err.splitlines()
    assert project.calls == []


def test_running_outside_a_project_root_is_refused(tmp_path, monkeypatch):
    # Every path it builds is relative to the working directory, so from the wrong one it would
    # compose a command that is wrong rather than one that fails.
    monkeypatch.chdir(tmp_path)
    with pytest.raises(log.Failure) as raised:
        run_script.main([THING, "--salt", "s", "--network", "mainnet"])
    assert str(raised.value) == "Run from project root"


# ── main: what a local run does to the node before forge runs ─────────────────────────────────────

_BAO_BASE = pathlib.Path(__file__).resolve().parents[2]


def _solidity(relative, pattern):
    """The first group of `pattern` in bao-base's file `relative`."""
    match = re.search(pattern, (_BAO_BASE / relative).read_text())
    assert match, f"{pattern} not found in {relative}"
    return match.group(1)


def _position(calls, *first_words):
    """Index of the first call starting with these words, or -1."""
    for index, command in enumerate(calls):
        if tuple(command[: len(first_words)]) == first_words:
            return index
    return -1


def test_the_factory_is_the_one_the_deploy_scripts_use():
    # The runner cannot ask Solidity for it, so it holds the address: this keeps that copy equal to the deploy
    # scripts' own, the factory's constant that `baoFactory()` returns.
    returned = _solidity(
        "script/deployment/FactoryDeployer.sol",
        r"function baoFactory\(\)[^{]*\{(?:\s*//[^\n]*)*\s*return ([\w.]+);",
    )
    assert returned == "BaoFactoryBytecode.PREDICTED_PROXY"
    deployers = _solidity(
        "lib/bao-factory/src/BaoFactoryBytecode.sol",
        r"address internal constant PREDICTED_PROXY = (0x[0-9a-fA-F]{40});",
    )
    assert run_script.BAO_FACTORY == deployers


def _sends(calls, *words):
    """Index of the first `cast send` holding each of `words`, or -1."""
    for index, command in enumerate(calls):
        if command[:2] == ["cast", "send"] and set(words) <= set(command):
            return index
    return -1


def test_a_local_run_funds_the_owner_by_a_transfer_and_rewrites_no_state(project, monkeypatch):
    # A node keeps each block it mines, and a check reads earlier blocks. A cheat rewrites the state of the latest
    # block, which can be a block a batch was executed in: a transfer is a transaction of a block of its own, as on a
    # network. It is sent by the node's first account, which the node holds the key of, so with any --account.
    for arguments in ([], ["--account", "deployer"]):
        project.calls.clear()
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast", *arguments)
        calls = project.calls

        # the one request it makes of the node stamps blocks to come, and rewrites none
        cheats = [command for command in calls if command[:2] == ["cast", "rpc"]]
        assert [command[2] for command in cheats] == ["anvil_setBlockTimestampInterval"], calls
        transfer = _sends(calls, "--value")
        assert transfer != -1, calls
        command = calls[transfer]
        assert _pair_index(command, "--from", run_script.ANVIL_SENDER) != -1, command
        assert _pair_index(command, "--value", run_script.LOCAL_OWNER_FUNDING_WEI) != -1, command
        assert {"--unlocked", "--legacy"} <= set(command), command
        assert _pair_index(command, "--rpc-url", "local") != -1, command
        # the recipient is the one argument that is not an option or an option's value
        assert command[-1] == NODE_FACTORY_OWNER, command


def test_a_local_run_has_the_node_stamp_blocks_apart_before_it_sends(project, monkeypatch):
    # The node's clock then moves by its blocks, not by the wall clock between runs: a price feed the fork holds, which
    # nothing updates on the node, goes stale only after its heartbeat's worth of blocks.
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")
    calls = project.calls

    paced = _position(calls, "cast", "rpc", "anvil_setBlockTimestampInterval", str(anvil_fork.BLOCK_SECONDS))
    funded = _sends(calls, "--value")
    assert -1 not in (paced, funded), calls
    assert paced < funded, calls
    assert _pair_index(calls[paced], "--rpc-url", "local") != -1, calls[paced]


def test_a_refused_funding_stops_the_run_before_forge(project, monkeypatch):
    project.transfer_fails = True
    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert str(raised.value) == (
        f"the transfer to {NODE_FACTORY_OWNER} from {run_script.ANVIL_SENDER} was refused: "
        "Error: insufficient funds for gas * price + value"
    )
    assert _position(project.calls, "forge") == -1, project.calls


def test_a_local_run_makes_its_sender_an_operator_as_the_factory_s_owner_before_forge_runs(project, monkeypatch):
    # BaoFactory deploys only for its owner or an operator, and only its owner can set an operator. The owner is the
    # one the node's factory answers; it is funded, then sends the grant, with no key on a node that impersonates.
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")
    calls = project.calls

    owner = _position(calls, "cast", "call", run_script.BAO_FACTORY, "owner()(address)")
    funded = _sends(calls, "--value", NODE_FACTORY_OWNER)
    send = _sends(calls, "setOperator(address,uint256)")
    forge = _position(calls, "forge", "script")
    assert -1 not in (owner, funded, send, forge), calls
    assert owner < funded < send < forge, calls
    command = calls[send]
    assert _pair_index(command, "--from", NODE_FACTORY_OWNER) != -1, command
    assert {"--unlocked", "--legacy"} <= set(command), command
    assert _pair_index(command, "--rpc-url", "local") != -1, command
    arguments = command[command.index(run_script.BAO_FACTORY) :]
    assert arguments[1:3] == ["setOperator(address,uint256)", run_script.ANVIL_SENDER], command
    # The deploy refuses a run with less than OPERATOR_ALLOWANCE_MARGIN of its allowance left: a local node is granted
    # far more.
    margin_days = int(_solidity("script/deployment/FactoryDeployer.sol", r"OPERATOR_ALLOWANCE_MARGIN = (\d+) days;"))
    assert int(arguments[3]) > margin_days * 24 * 60 * 60, command


def test_a_local_run_says_what_it_did_to_the_node(project, monkeypatch, logged):
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    printed = logged.readouterr().err.splitlines()
    assert f"INFO  Local node: the factory owner {NODE_FACTORY_OWNER} holds 1.000000000000000000 ETH" in printed
    assert f"INFO  Local node: the sender {run_script.ANVIL_SENDER} is a BaoFactory operator for a year" in printed


def test_a_local_run_with_an_account_sets_no_operator(project, monkeypatch):
    # The sender is then the keystore account, whose address only forge resolves: FactoryDeployer's own check speaks
    # for it. The factory's owner is funded all the same: it pays for any batch it signs on the node.
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast", "--account", "d")

    assert _sends(project.calls, "--value", NODE_FACTORY_OWNER) != -1, project.calls
    assert _sends(project.calls, "setOperator(address,uint256)") == -1, project.calls


# A local run on a node its state folder does not describe stops before it sends anything or runs forge, naming each
# contract the folder records that the node holds no code at. A contract the network's own state files record is not
# asked about: the fork holds it.
def test_a_local_run_on_a_node_its_state_folder_does_not_describe_stops_before_anything_is_sent(
    project, tmp_path, monkeypatch
):
    minter, emptier = "0x" + "e1" * 20, "0x0Dab60d41dB6F37e99f3e1c03a64EE0b76c0AF0C"
    proxies = {"SILVER::minter": {"address": minter}}
    for folder, implementations in (
        (tmp_path / "deployments" / "mainnet", {}),
        (tmp_path / "deployments" / "local" / "mainnet", {emptier: {"contractType": "Minter_v2_Emptier"}}),
    ):
        folder.mkdir(parents=True)
        (folder / "harbor_v1.state.json").write_text(
            json.dumps({"proxies": proxies, "implementations": implementations})
        )
    project.without_code = {minter, emptier.lower()}

    with pytest.raises(log.Failure) as stopped:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert f"  harbor_v1.state.json: the implementation Minter_v2_Emptier at {emptier}" in str(stopped.value), str(
        stopped.value
    )
    assert [command for command in project.calls if command[:2] == ["cast", "code"]] == [
        ["cast", "code", emptier, "--rpc-url", "local"]
    ]
    assert _position(project.calls, "cast", "send") == -1, project.calls
    assert _position(project.calls, "forge") == -1, project.calls


def test_a_run_on_a_network_leaves_the_node_alone(project, monkeypatch):
    # On a network the factory's owner is a multisig and the fees are real: nothing is asked of a node but its chain id.
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    casts = [command for command in project.calls if command[0] == "cast"]
    assert [command[1] for command in casts] == ["chain-id"], casts


def test_a_factory_that_does_not_answer_stops_the_run_before_forge(project, monkeypatch):
    project.owner_fails = True
    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert str(raised.value).startswith(
        f"BaoFactory {run_script.BAO_FACTORY} did not answer owner() on the local node: Error: could not decode"
    ), raised.value
    assert _position(project.calls, "forge") == -1, project.calls


def test_a_refused_operator_grant_stops_the_run_before_forge(project, monkeypatch):
    project.send_fails = True
    with pytest.raises(log.Failure) as raised:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert str(raised.value) == (
        f"the operator grant to {run_script.ANVIL_SENDER} was refused: Error: execution reverted: Unauthorized"
    )
    assert _position(project.calls, "forge") == -1, project.calls


# ── main: the batches a run saved, for their signer ───────────────────────────────────────────────


def _record(printed, start):
    """The lines of the record in `printed` whose text starts with `start`, without their indentation; none when there
    is no such record."""
    lines = printed.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith(f"INFO  {start}")]
    if not starts:
        return []
    further = itertools.takewhile(lambda line: line.startswith(" " * 6), lines[starts[0] + 1 :])
    return [line[6:] for line in [lines[starts[0]], *further]]


def _next_steps(printed):
    """The record that says which batches come next, a line each."""
    return _record(printed, "Next")


# An earlier run's batch file: it makes no call, so it stands for no batch a run here saves.
_EARLIER_BATCH = json.dumps({"transactions": []})


def test_a_local_run_ends_with_a_run_batch_command_for_each_batch_in_the_order_saved(
    project, tmp_path, monkeypatch, logged
):
    # Two batches, saved in an order their names do not sort in. An earlier run's batch of the same script and another
    # script's are in the folder too, and are not named. Each command is bao-base's run-batch, by its path from here,
    # with the run's salt, for the run's network on the node.
    folder = tmp_path / "deployments" / "local" / "mainnet" / "batch"
    folder.mkdir(parents=True)
    (folder / "Deploy_Thing_mainnet_2026-01-01T00:00:00Z_harbor_multisig.json").write_text(_EARLIER_BATCH)
    (folder / "Pause_AllStabilityPools_2026-01-01T00:00:00Z_harbor_multisig.json").write_text(_EARLIER_BATCH)
    project.batches = ("seed@harbor_multisig", "configure@harbor_multisig")
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    steps = _next_steps(logged.readouterr().err)
    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert steps[0] == "Next, on the node, as each batch's signer, in this order:", steps
    commands = [line.split() for line in steps[1:]]
    assert len(commands) == 2, steps
    for (run, *arguments), batch in zip(commands, ("seed", "configure")):
        assert (tmp_path / run).resolve() == _BAO_BASE / "run", run
        assert arguments == [
            "run-batch",
            f"deployments/local/mainnet/batch/Deploy_Thing_mainnet_{timestamp}_{batch}@harbor_multisig.json",
            "--salt",
            "harbor_v1",
            "--network",
            "mainnet",
            "--local",
        ], steps


def test_a_run_on_a_network_ends_naming_each_batch_for_the_safe_app(project, monkeypatch, logged):
    project.batches = ("GOLD@harbor_multisig",)
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert _next_steps(logged.readouterr().err) == [
        "Next, for the signers to execute in the Safe app, in this order:",
        f"  deployments/mainnet/batch/Deploy_Thing_mainnet_{timestamp}_GOLD@harbor_multisig.json",
    ]


def test_main_returns_the_batch_files_the_run_saved_in_order(project, tmp_path):
    # By their path from here, as the run names them: what a command that executes the batches next is handed. An
    # earlier run's batch of the same script, which makes other calls, is not among them.
    folder = tmp_path / "deployments" / "local" / "mainnet" / "batch"
    folder.mkdir(parents=True)
    (folder / "Deploy_Thing_mainnet_2026-01-01T00:00:00Z_harbor_multisig.json").write_text(_EARLIER_BATCH)
    project.batches = ("seed@harbor_multisig", "configure@harbor_multisig")

    saved = _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    assert saved == [
        pathlib.Path(f"deployments/local/mainnet/batch/Deploy_Thing_mainnet_{timestamp}_{batch}@harbor_multisig.json")
        for batch in ("seed", "configure")
    ]


# A run whose batches the script's newest save stands for, the node not having executed it, saves none again: it asks
# of the batches it built, in the order built, in the node's batch folder; removes them; returns none; and names the
# save's files.
def test_a_run_whose_batches_the_node_holds_unexecuted_saves_none_again(project, tmp_path, monkeypatch, logged):
    pending, folder = (tmp_path / "deployments" / "local" / "mainnet" / name for name in ("batch.pending", "batch"))
    folder.mkdir(parents=True)
    held = folder / "Deploy_Thing_mainnet_2026-01-01T00:00:00Z_harbor_multisig.json"
    held.write_text(_EARLIER_BATCH)
    asked = []

    def saved_already(script, built, batches, node, local):
        asked.append((script, [file.name for file in built], batches, node, local))
        return [held]

    monkeypatch.setattr(run_script.script_deploy, "saved_already", saved_already)
    project.batches = ("seed@harbor_multisig", "configure@harbor_multisig")

    saved = _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
    built = [f"Deploy_Thing_mainnet_{timestamp}_{batch}@harbor_multisig.json" for batch in ("seed", "configure")]
    assert asked == [("Deploy_Thing_mainnet", built, folder, "local", True)]
    assert saved == []
    assert not pending.exists()
    assert [file.name for file in folder.iterdir()] == [held.name]
    assert _record(logged.readouterr().err, "Batches:    none saved") == [
        "Batches:    none saved: the script's newest save makes the same calls, and local has not executed it:",
        f"  deployments/local/mainnet/batch/{held.name}",
    ]


def test_a_run_that_saved_no_batch_names_its_check_and_no_batch_to_execute(project, monkeypatch, logged):
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    printed = logged.readouterr().err
    assert _next_steps(printed) == []
    assert len(_record(printed, "The deploy's check: ")) == 1, printed


# A broadcast ends by naming the command that checks its deploy, whole, as typed from here: bao-base's verify-script,
# the script by its path, with the run's salt and network, on the node for a local run. It comes before the batches,
# which are executed once the deploy is checked.
@pytest.mark.parametrize("where, on", [(["--local"], ["--local"]), (["--account", "deployer"], [])])
def test_a_broadcast_names_the_command_that_checks_its_deploy_before_its_batches(
    project, tmp_path, monkeypatch, logged, where, on
):
    project.batches = ("GOLD@harbor_multisig",)
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", *where)

    printed = logged.readouterr().err
    (check,) = _record(printed, "The deploy's check: ")
    run, *command = check.removeprefix("The deploy's check: ").split()
    assert (tmp_path / run).resolve() == _BAO_BASE / "run", run
    assert command == ["verify-script", THING, "--salt", "harbor_v1", "--network", "mainnet", *on], check
    assert printed.index("INFO  The deploy's check: ") < printed.index("INFO  Next"), printed


def test_a_dry_run_lists_its_batches_for_review_with_no_next_step(project, monkeypatch, logged):
    # A dry run deploys nothing, but its script saves its batches all the same: they can call contracts that were never
    # deployed, so they are listed to be read, not to be executed, and no check of a deploy is named. On a local node
    # and on a network.
    for case, arguments in enumerate((["--local"], [])):
        project.batches = (f"case{case}@harbor_multisig",)
        _invoke("--salt", "harbor_v1", "--network", "mainnet", *arguments)

        printed = logged.readouterr().err
        timestamp = project.forge_environment["SAFE_BATCH_TIMESTAMP"]
        folder = "deployments/local/mainnet" if arguments else "deployments/mainnet"
        assert _next_steps(printed) == [], printed
        assert _record(printed, "The deploy's check: ") == [], printed
        assert _record(printed, "Saved by a dry run") == [
            "Saved by a dry run, for review: nothing was deployed",
            f"  {folder}/batch/Deploy_Thing_mainnet_{timestamp}_case{case}@harbor_multisig.json",
        ], printed


# ── main: the deploy's transactions, for a person to look at ──────────────────────────────────────

_DEPLOYED = ("0x" + "a" * 64, "0x" + "b" * 64)


def _deploy_lines(printed):
    return [line for line in printed.splitlines() if line.startswith("INFO  Deploy transactions:")]


@pytest.mark.parametrize("arguments", [["--local"], ["--account", "deployer"]])
def test_a_broadcast_prints_the_deploys_transactions(project, monkeypatch, logged, arguments):
    # forge's record of the run names them in the order sent; they print comma-separated, for `cast receipt`. On a
    # local node and on a network.
    project.recorded = _DEPLOYED
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", *arguments)

    assert _deploy_lines(logged.readouterr().err) == [f"INFO  Deploy transactions: {','.join(_DEPLOYED)}"]


def test_the_record_is_read_from_the_broadcast_folder_forge_resolves(project, monkeypatch, logged):
    project.broadcast_folder = "elsewhere"
    project.recorded = _DEPLOYED
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert _deploy_lines(logged.readouterr().err) == [f"INFO  Deploy transactions: {','.join(_DEPLOYED)}"]


def test_a_record_an_earlier_run_left_is_not_this_runs(project, tmp_path, monkeypatch, logged):
    # A run that sends no transaction writes no record: the one in the folder is an earlier run's, and is not printed.
    earlier = "0x" + "e" * 64
    folder = tmp_path / "broadcast" / "Deploy_Thing_mainnet.s.sol" / "1"
    folder.mkdir(parents=True)
    (folder / "run-latest.json").write_text(json.dumps({"transactions": [{"hash": earlier}], "timestamp": 1}))
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    printed = logged.readouterr().err
    assert _deploy_lines(printed) == [
        "INFO  Deploy transactions: none: forge recorded no transaction of this run in "
        "broadcast/Deploy_Thing_mainnet.s.sol/1"
    ], printed
    assert earlier not in printed


def test_a_dry_run_prints_no_deploy_transactions(project, monkeypatch, logged):
    # forge records a dry run's transactions too, under dry-run/: none of them was sent. On a local node and on a network.
    project.recorded = _DEPLOYED
    for arguments in (["--local"], []):
        _invoke("--salt", "harbor_v1", "--network", "mainnet", *arguments)

        assert _deploy_lines(logged.readouterr().err) == []


def test_two_records_of_the_run_stop_it_naming_both(project, tmp_path, monkeypatch):
    # forge names a record for the script's function: which one is this run's is not for the runner to guess.
    folder = tmp_path / "broadcast" / "Deploy_Thing_mainnet.s.sol" / "1"
    folder.mkdir(parents=True)
    later = int(time.time() * 1000) + 60_000
    (folder / "deploy-latest.json").write_text(json.dumps({"transactions": [], "timestamp": later}))
    project.recorded = _DEPLOYED
    with pytest.raises(log.Failure) as stopped:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert str(stopped.value) == (
        "forge wrote more than one record since the run started: "
        "broadcast/Deploy_Thing_mainnet.s.sol/1/deploy-latest.json, broadcast/Deploy_Thing_mainnet.s.sol/1/run-latest.json"
    )


def test_a_recorded_transaction_with_no_hash_stops_the_run(project, monkeypatch):
    project.recorded = (_DEPLOYED[0], None)
    with pytest.raises(log.Failure) as stopped:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")

    assert str(stopped.value) == (
        "forge's record broadcast/Deploy_Thing_mainnet.s.sol/1/run-latest.json names transaction 2 with no hash"
    )


# ── main: the tree a run deploys from ─────────────────────────────────────────────────────────────


def test_a_live_broadcast_from_a_changed_tree_stops_before_anything_runs(project, monkeypatch):
    # Refused before the RPC is asked anything, and before forge runs.
    project.git_status = _CHANGED
    with pytest.raises(log.Failure) as stopped:
        _invoke("--salt", "harbor_v1", "--network", "mainnet", "--broadcast", "--account", "deployer")

    assert str(stopped.value).startswith("a broadcast to mainnet is refused")
    assert [call[0] for call in project.calls] == ["git"]


def test_a_run_from_a_clean_tree_names_its_commit_to_the_script(project, monkeypatch):
    _invoke("--salt", "harbor_v1", "--network", "mainnet")
    assert project.forge_environment["DEPLOY_SOURCE_COMMIT"] == HEAD


def test_a_local_run_from_a_changed_tree_names_no_commit(project, monkeypatch):
    # A local node takes a trial from a changed tree; no commit holds its code, so none is named.
    project.git_status = _CHANGED
    _invoke("--salt", "harbor_v1", "--network", "mainnet", "--local", "--broadcast")
    assert project.forge_environment["DEPLOY_SOURCE_COMMIT"] == ""
