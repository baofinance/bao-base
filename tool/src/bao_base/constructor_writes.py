"""constructor-writes: each upgradeable contract's constructor writes only what the constructor rule allows.

A proxy never runs its implementation's constructor, so storage written there is absent from the proxy's state. The
constructor rule: a constructor writes in one of three shapes.
- A beacon, whose runtime holds Solady's implementation slot, writes its implementation slot, once.
- A contract that inherits OpenZeppelin's `Initializable` writes once, to the `Initializable` slot: its
  `_disableInitializers()`. Inheritance is read from the build, not from the bytecode: a contract that forgets the call
  writes nothing, as a contract with no initializer does, and only its inheritance tells the two apart.
- Any other contract writes nothing.

The writes are the SSTOREs of the constructor's code: the creation code before the runtime code, from `forge inspect`
on validate's build, disassembled by `cast`. A contract whose runtime code is not inside its creation code has no
constructor code to read, and is a problem. A problem is named at the contract's constructor, or at the contract's
declaration where it declares none, which a `bao-validate` directive naming `constructor-writes` exempts. validate runs
the check; it has no command of its own.
"""

from __future__ import annotations

import functools
import logging
import re
import subprocess
from collections.abc import Collection
from typing import Any

from bao_base import log
from bao_base.checks import Check, Problem
from bao_base.solidity_source import SourceTree
from bao_base.validate_directives import CheckId

LOGGER = logging.getLogger(__name__)

# OpenZeppelin's Initializable slot (ERC-7201): `cast index-erc7201 openzeppelin.storage.Initializable`.
INITIALIZABLE_SLOT = "f0c57e16840df040f15088dc2f81fe391c3923bec73e23a9662efc9c229c6a00"

# Solady UpgradeableBeacon's implementation slot. It is written in assembly, so no storage layout lists it.
BEACON_IMPLEMENTATION_SLOT = "911c5a209f08d5ec5e"

# A line of `cast disassemble` that writes storage.
_SSTORE = re.compile(r"\bSSTORE\b", re.IGNORECASE)


def _output(command: list[str], description: str) -> str:
    """What `command` prints. A failing status stops the run, naming the command by `description`."""
    finished = subprocess.run(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if finished.returncode != 0:
        raise log.Failure(f"{description} exited with status {finished.returncode}")
    return finished.stdout


def check(
    out: str,
    build_infos: list[dict[str, Any]],
    contracts: list[str],
    initializable: Collection[str],
    scope: str,
) -> Check:
    """The check of the constructor of each contract of `contracts`, each `<source>:<Name>`, whose source starts with
    `scope`, read by `forge inspect` from the build in `out`, whose build-infos are `build_infos`. `initializable` holds
    each contract that inherits OpenZeppelin's `Initializable`. A contract that passes is said at INFO1."""
    # a build-info's text is read only for a contract that fails
    trees = functools.cache(lambda at: SourceTree(build_infos[at]))
    problems = []
    for contract in contracts:
        if not contract.startswith(scope):
            continue
        path, name = contract.rsplit(":", 1)
        inspect = ["forge", "inspect", "--out", out, contract]
        creation = _output([*inspect, "bytecode"], f"forge inspect {contract} bytecode").replace("\n", "")
        runtime = _output([*inspect, "deployedBytecode"], f"forge inspect {contract} deployedBytecode")
        runtime = runtime.replace("\n", "")
        broken = []
        position = creation.lower().rfind(runtime.removeprefix("0x").lower())
        if creation == "0x" or runtime == "0x":
            broken.append(f"the constructor of {name} cannot be read: forge inspect gives no creation or runtime code")
        elif position < 0:
            broken.append(
                f"the constructor of {name} cannot be read: forge inspect's runtime code is not inside its creation code"
            )
        else:
            is_beacon = BEACON_IMPLEMENTATION_SLOT in runtime
            # the whole creation code, because the slot can sit in the immutable data appended after the runtime
            references_slot = not is_beacon and INITIALIZABLE_SLOT in creation
            constructor = creation[:position]
            disassembly = _output(["cast", "disassemble", constructor], f"cast disassemble of {contract}'s constructor")
            writes = sum(1 for line in disassembly.split("\n") if _SSTORE.search(line))
            if is_beacon:
                if writes == 0:
                    broken.append(
                        f"the constructor of {name}, a beacon, writes no storage; a beacon writes its implementation "
                        "slot"
                    )
                elif writes > 1:
                    broken.append(
                        f"the constructor of {name}, a beacon, performs {writes} SSTOREs; a beacon writes its "
                        "implementation slot, once"
                    )
            elif contract in initializable:
                if writes == 0:
                    broken.append(
                        f"the constructor of {name} writes no storage; a contract that inherits Initializable calls "
                        "_disableInitializers()"
                    )
                elif writes > 1:
                    broken.append(
                        f"the constructor of {name} performs {writes} SSTOREs; a contract that inherits Initializable "
                        "writes only its Initializable slot"
                    )
                if not references_slot:
                    broken.append(
                        f"the constructor of {name} does not name the Initializable slot; a contract that inherits "
                        "Initializable writes it, by _disableInitializers()"
                    )
            else:
                if writes > 0:
                    broken.append(
                        f"the constructor of {name} performs {writes} SSTORE(s); a contract that does not inherit "
                        "Initializable writes no storage"
                    )
                if references_slot:
                    broken.append(
                        f"the constructor of {name} names the Initializable slot; {name} does not inherit Initializable"
                    )
        if not broken:
            LOGGER.log(log.INFO1, f"{contract}: a constructor the rule allows")
            continue
        declared = [
            (at, node)
            for at, build_info in enumerate(build_infos)
            if path in build_info.get("output", {}).get("sources", {})
            for node in build_info["output"]["sources"][path]["ast"]["nodes"]
            if node["nodeType"] == "ContractDefinition" and node["name"] == name
        ]
        if not declared:
            raise log.Failure(f"no build-info declares {contract}")
        at, node = declared[0]
        named = next(
            (
                member
                for member in node["nodes"]
                if member["nodeType"] == "FunctionDefinition" and member["kind"] == "constructor"
            ),
            node,
        )
        problems.extend(Problem(trees(at).location(named), text) for text in broken)
    return Check(
        name=f"each upgradeable contract in {scope} writes in its constructor only what the constructor rule allows",
        problems=problems,
        id=CheckId.CONSTRUCTOR_WRITES,
    )
