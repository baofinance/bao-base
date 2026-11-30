#!/usr/bin/env python3
"""The external libraries a deploy linked, recorded in its state file's `libraries` section.

A deploy's state file is written by bao-base's `DeploymentState.save`, in Solidity, through forge's `vm.writeJson`. The
libraries a deploy links are named only after it ran, in forge's record of the run (`<path>:<Name>:<address>`), so
run-script records them when it keeps the state file of a broadcast, and `record-libraries` records them in a file a
deploy wrote before the section existed. Both through `record_libraries`.

The section is written as `JsonSerializer` renders it: keyed by the checksummed address, each entry's source, type and
time in that order, the entries sorted by type, then time, then address. Nothing else in the file changes: forge's pretty
printer and `json.dumps(indent=2)` write a state file alike, byte for byte.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Iterable
from pathlib import Path

from Crypto.Hash import keccak

# The form the state file's times take, as `JsonSerializer.formatTimestamp` writes them.
_TIME = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
# A library as forge's record names it: the source file, the library's name and its address.
_LIBRARY = re.compile(r"(?P<source>[^:]+\.sol):(?P<name>[A-Za-z_$][A-Za-z0-9_$]*):(?P<address>0x[0-9a-fA-F]{40})")


class StateFileRefused(ValueError):
    """What stopped a library being recorded, as the facts: which file, which library, which value."""


def _checksummed(address: str) -> str:
    """`address` as EIP-55 writes it, as `LibString.toHexStringChecksummed` does."""
    lower = address.lower().removeprefix("0x")
    digest = keccak.new(digest_bits=256, data=lower.encode()).hexdigest()
    return "0x" + "".join(c.upper() if int(d, 16) >= 8 else c for c, d in zip(lower, digest))


def record_libraries(state_file: Path, libraries: Iterable[str], at: str | None = None) -> list[str]:
    """Record in `state_file` each of `libraries`, `<path>:<Name>:<address>` as forge's record names them, that it does
    not record yet, at `at`, or at the file's `lastUpdated`: the time the deploy saved it. Returns the libraries
    recorded, in the order given.

    A library already recorded at its address keeps its entry and its time. An address recorded as another library is
    refused, and nothing is written. When nothing is recorded the file is left as it was."""
    if not state_file.is_file():
        raise StateFileRefused(f"{state_file} does not exist")
    document = json.loads(state_file.read_text())
    if "implementations" not in document:
        raise StateFileRefused(
            f"{state_file} has no implementations section, which every state file a deploy writes has"
        )
    time = at or document["lastUpdated"]
    if not _TIME.fullmatch(time):
        raise StateFileRefused(f"{time!r} is not a time of the form YYYY-MM-DDTHH:MM:SSZ")
    recorded = {address.lower(): entry for address, entry in document.get("libraries", {}).items()}
    added = []
    for library in libraries:
        named = _LIBRARY.fullmatch(library)
        if named is None:
            raise StateFileRefused(f"{library!r} is not a library as forge's record names one, <path>:<Name>:<address>")
        held = recorded.get(named["address"].lower())
        if held is not None:
            if (held["contractSource"], held["contractType"]) != (named["source"], named["name"]):
                raise StateFileRefused(
                    f"{state_file} records {named['address']} as {held['contractSource']}:{held['contractType']},"
                    f" not as {named['source']}:{named['name']}"
                )
            continue
        recorded[named["address"].lower()] = {
            "contractSource": named["source"],
            "contractType": named["name"],
            "deploymentTime": time,
        }
        added.append(library)
    if not added:
        return added
    section = {
        _checksummed(address): entry
        for address, entry in sorted(
            recorded.items(), key=lambda item: (item[1]["contractType"], item[1]["deploymentTime"], int(item[0], 16))
        )
    }
    # after the implementations, where `JsonSerializer` renders the section
    rewritten = {}
    for key, value in document.items():
        if key != "libraries":
            rewritten[key] = value
        if key == "implementations":
            rewritten["libraries"] = section
    # written beside the file, then moved over it, as `DeploymentState.save` writes one
    written = state_file.with_name(f"{state_file.name}.tmp")
    written.write_text(json.dumps(rewritten, indent=2) + "\n")
    written.replace(state_file)
    return added


def main(argv: list[str]) -> int:
    """`record-libraries <state-file> [--at <time>] <path>:<Name>:<address>...`: the libraries recorded in the state file,
    at the time given, or at the file's `lastUpdated`."""
    parser = argparse.ArgumentParser(
        prog="record-libraries",
        description="Record external libraries in a deployment state file's libraries section, as run-script records "
        "the libraries forge's record of a broadcast lists.",
    )
    parser.add_argument("state_file", type=Path, help="the state file, deployments/<network>/<salt>.state.json")
    parser.add_argument(
        "libraries", nargs="+", metavar="<path>:<Name>:<address>", help="each library, as forge's record names it"
    )
    parser.add_argument(
        "--at", help="the time to record them at, YYYY-MM-DDTHH:MM:SSZ: by default the file's lastUpdated"
    )
    parsed = parser.parse_args(argv)
    try:
        added = record_libraries(parsed.state_file, parsed.libraries, parsed.at)
    except StateFileRefused as refused:
        print(f"❌ {refused}", file=sys.stderr)
        return 1
    for library in added:
        print(f"  recorded {library}")
    if not added:
        print(f"  {parsed.state_file} records every library given already")
    return 0
