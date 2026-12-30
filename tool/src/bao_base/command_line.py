"""The command line run-script, run-and-verify, verify-script, verify-batch and run-batch share.

A script is named by its path, which ends `.s.sol`: the file's name without it names the contract the file holds, as
forge's records and the script's batch files name it. Each command takes `--salt`, `--network` and `--local` alike;
run-batch and verify-batch, whose file names its salt, take `--salt` as a check of it. A command that runs forge takes
`-v`, `-vv` and so on as forge's verbosity. What follows `--` is split off before the rest is read: verify-script and
verify-batch take forge's other arguments there, run-script and run-and-verify the script's (`run_script`). Any other
argument is refused before anything runs, as argparse refuses one.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path

# The end of a script's file name, as forge names a script
SCRIPT_SUFFIX = ".s.sol"


def script_path(text: str) -> Path:
    """The script `text` names, by its path: a value not ending `.s.sol`, or naming no file, refused as argparse refuses
    a value."""
    if not text.endswith(SCRIPT_SUFFIX):
        raise argparse.ArgumentTypeError(f"takes a script's path, ending {SCRIPT_SUFFIX}: not '{text}'")
    path = Path(text)
    if not path.is_file():
        raise argparse.ArgumentTypeError(f"{text}: no such file")
    return path


def script_name(path: Path) -> str:
    """The contract the script at `path` holds, by which forge's records and its batch files name it: its file's name
    without `.s.sol`."""
    return path.name.removesuffix(SCRIPT_SUFFIX)


def split_at_double_dash(argv: Sequence[str]) -> tuple[list[str], list[str]]:
    """`argv` before its first `--`, and what follows it. Split before argparse reads `argv`: argparse's own reading of
    what follows `--` depends on where it stands, and would take a command's flag after the script for one of
    those."""
    arguments = list(argv)
    if "--" not in arguments:
        return arguments, []
    split = arguments.index("--")
    return arguments[:split], arguments[split + 1 :]


def add_node_options(parser: argparse.ArgumentParser, salt_required: bool) -> None:
    """Add `--salt`, required where `salt_required`, `--network` and `--local` to `parser`, as every command takes
    them."""
    parser.add_argument("--salt", required=salt_required, help="the salt prefix, e.g. harbor_v1")
    parser.add_argument("--network", required=True, help="the network, e.g. mainnet")
    parser.add_argument("--local", action="store_true", help="on the local node, forked from the network")


def add_verbosity(parser: argparse.ArgumentParser) -> None:
    """Add `-v` to `parser`, counted: forge's verbosity, `-vv` twice."""
    parser.add_argument("-v", action="count", default=0, dest="verbosity", help="forge's verbosity: -v, -vv, ...")


def verbosity_flag(count: int) -> list[str]:
    """forge's verbosity flag for `-v` given `count` times: none for zero."""
    return ["-" + "v" * count] if count else []
