"""Tests for command_line, the command line run-script, run-and-verify, verify-script, verify-batch and run-batch share:
a script named by its path, `--salt`, `--network` and `--local` on each, forge's verbosity counted, forge's other
arguments after `--`, and any other argument refused before anything runs."""

import argparse
import os
from pathlib import Path

import pytest

from bao_base import command_line, forge_test_runs, run_and_verify, run_batch, run_script

# A script, and a batch file of it, as each command is given them
SCRIPT = "script/X_mainnet.s.sol"
BATCH = "deployments/local/mainnet/batch/X_mainnet_2026-12-22T00:00:00Z_GOLD@harbor_multisig.json"

# Each command, as its entry point calls it, and what it is given before the argument under test: what each takes alike
COMMANDS = {
    "run-script": (run_script.main, SCRIPT),
    "run-and-verify": (run_and_verify.main, SCRIPT),
    "verify-script": (forge_test_runs.verify_script, SCRIPT),
    "verify-batch": (forge_test_runs.verify_batch, BATCH),
    "run-batch": (run_batch.main, BATCH),
}
ALIKE = ["--salt", "harbor_v1", "--network", "mainnet", "--local"]


# A script is named by its path, which ends .s.sol and names a file; anything else is refused as argparse refuses a
# value, naming it.
def test_a_script_is_named_by_its_path_to_its_file_ending_s_sol(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "script" / "sub").mkdir(parents=True)
    (tmp_path / "script" / "sub" / "X_mainnet.s.sol").write_text("")

    assert command_line.script_path("script/sub/X_mainnet.s.sol") == Path("script/sub/X_mainnet.s.sol")
    with pytest.raises(argparse.ArgumentTypeError) as named:
        command_line.script_path("X_mainnet")
    assert str(named.value) == "takes a script's path, ending .s.sol: not 'X_mainnet'"
    with pytest.raises(argparse.ArgumentTypeError) as missing:
        command_line.script_path("script/Y_mainnet.s.sol")
    assert str(missing.value) == "script/Y_mainnet.s.sol: no such file"


# The contract a script holds, by which forge's records and its batch files name it, is its file's name without .s.sol.
def test_a_scripts_contract_is_its_files_name_without_s_sol():
    assert command_line.script_name(Path("script/sub/X_mainnet.s.sol")) == "X_mainnet"


# forge's own arguments are those after the first `--`, a later `--` among them; without one there are none.
def test_forge_arguments_are_those_after_the_first_double_dash():
    assert command_line.split_forge_arguments(["a", "--", "b", "--", "c"]) == (["a"], ["b", "--", "c"])
    assert command_line.split_forge_arguments(["a", "-v"]) == (["a", "-v"], [])


# `-v` is counted, however it is typed, and given to forge as its one flag: none for none.
def test_verbosity_is_forges_flag_for_v_counted():
    parser = argparse.ArgumentParser(prog="p")
    command_line.add_verbosity(parser)

    counts = [parser.parse_args(typed).verbosity for typed in ([], ["-v"], ["-vv"], ["-v", "-v", "-v"])]
    assert counts == [0, 1, 2, 3]
    assert [command_line.verbosity_flag(count) for count in counts] == [[], ["-v"], ["-vv"], ["-vvv"]]


# Every command takes --salt, --network and --local; --network is required by each, --salt by those it names the state
# files of, and is optional where a file names it.
def test_every_command_takes_the_salt_the_network_and_the_local_switch(capsys):
    required = argparse.ArgumentParser(prog="p")
    command_line.add_node_options(required, salt_required=True)
    optional = argparse.ArgumentParser(prog="q")
    command_line.add_node_options(optional, salt_required=False)

    given = required.parse_args(ALIKE)
    assert (given.salt, given.network, given.local) == ("harbor_v1", "mainnet", True)
    given = optional.parse_args(["--network", "mainnet"])
    assert (given.salt, given.network, given.local) == (None, "mainnet", False)
    for parser, typed, refusal in (
        (required, ["--network", "mainnet"], "p: error: the following arguments are required: --salt"),
        (optional, ["--salt", "harbor_v1"], "q: error: the following arguments are required: --network"),
    ):
        with pytest.raises(SystemExit) as refused:
            parser.parse_args(typed)
        assert refused.value.code == 2
        assert refusal in capsys.readouterr().err.splitlines()


def _a_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project at `tmp_path`, the working folder, holding the script `SCRIPT`, with a forge, a cast and a git on PATH
    that each record their call in the file returned and fail."""
    (tmp_path / "foundry.toml").write_text('[profile.default]\nsrc = "src"\n')
    (tmp_path / "script").mkdir()
    (tmp_path / SCRIPT).write_text("")
    stubs, record = tmp_path / "stubs", tmp_path / "ran.txt"
    stubs.mkdir()
    for tool in ("forge", "cast", "git"):
        (stubs / tool).write_text(f'#!/bin/sh\necho "{tool} $*" >> "{record}"\nexit 1\n')
        (stubs / tool).chmod(0o755)
    monkeypatch.setenv("PATH", f"{stubs}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.chdir(tmp_path)
    return record


# Each command refuses an argument it does not take, before it runs anything, as argparse refuses one; what each takes
# alike, --salt, --network and --local, is taken.
@pytest.mark.parametrize("name", COMMANDS)
def test_each_command_refuses_an_argument_it_does_not_take_before_it_runs_anything(name, tmp_path, monkeypatch, capsys):
    record = _a_project(tmp_path, monkeypatch)
    command, subject = COMMANDS[name]

    with pytest.raises(SystemExit) as refused:
        command([subject, *ALIKE, "--nonsense"])
    assert refused.value.code == 2
    assert f"{name}: error: unrecognized arguments: --nonsense" in capsys.readouterr().err.splitlines()
    assert not record.exists()


# Each command that runs a script refuses its contract's name alone, before it runs anything.
@pytest.mark.parametrize("name", [name for name, (_, subject) in COMMANDS.items() if subject == SCRIPT])
def test_each_command_naming_a_script_refuses_its_contract_name_alone(name, tmp_path, monkeypatch, capsys):
    record = _a_project(tmp_path, monkeypatch)
    command, _ = COMMANDS[name]

    with pytest.raises(SystemExit) as refused:
        command(["X_mainnet", *ALIKE])
    assert refused.value.code == 2
    refusal = f"{name}: error: argument script: takes a script's path, ending .s.sol: not 'X_mainnet'"
    assert refusal in capsys.readouterr().err.splitlines()
    assert not record.exists()
