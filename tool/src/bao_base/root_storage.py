"""root-storage: each upgradeable contract keeps its storage in ERC-7201 namespaces.

A root variable is a state variable solc places in sequential slots. A proxy keeps its storage through every upgrade,
so a root variable takes a slot every later version must keep, and an inherited base that adds one moves every slot
after it. A namespaced struct (ERC-7201) has a slot of its own, derived from its name.

The check reads solc's own storage layout, which never lists an ERC-7201 namespaced field, rather than `forge inspect`,
whose report can list them in the same array. forge leaves the layout out of the build-info when it would be empty, so a
contract with no root variables has none at all. That makes a build that read nothing, that never asked for layouts, or
in which forge wrote none, look clean, so all three are refused. The third is told by a contract built with the others
that declares root variables: validate builds `bin/solidity/KnownRootVariablesCanary.sol` for that.

Each root variable is a problem at the line that declares it, which a `bao-validate` directive naming `root-storage`
exempts. validate runs the check; it has no command of its own.
"""

from __future__ import annotations

import functools
import logging
import os
from typing import Any, NamedTuple

from bao_base import log
from bao_base.checks import Check, Problem
from bao_base.solidity_source import SourceTree
from bao_base.validate_directives import CheckId

LOGGER = logging.getLogger(__name__)


class RootVariable(NamedTuple):
    """A root variable: the index of the build-info that lays it out, its contract as `<source>:<Name>`, and its entry
    in the contract's storage layout, which names its declaration by `astId`."""

    at: int
    contract: str
    entry: dict[str, Any]

    def __str__(self) -> str:
        return f"{self.contract} {self.entry['label']} slot {self.entry['slot']} offset {self.entry['offset']}"


def root_storage(build_infos: list[dict[str, Any]], known: str) -> list[RootVariable]:
    """Every root variable of `build_infos`, but the known contract's.

    `known` is `<source>:<Name>` of a contract built with the others that declares root variables: a build that lists
    none for it is refused. Its source is compared as a resolved path, so `./x.sol` names the source forge records as
    `x.sol`, and a contract of the same name in another file is listed like any other."""
    known_source, known_name = known.rsplit(":", 1)
    compiled = [(at, build_info) for at, build_info in enumerate(build_infos) if "output" in build_info]
    if not compiled:
        raise log.Failure("no build-info holds compiled output")
    variables = []
    known_layouts = []
    for at, build_info in compiled:
        if "storageLayout" not in build_info["input"]["settings"]["outputSelection"]["*"]["*"]:
            raise log.Failure("a build-info did not ask solc for storageLayout")
        for source, contracts in build_info["output"]["contracts"].items():
            is_known_source = os.path.realpath(source) == os.path.realpath(known_source)
            for name, contract in contracts.items():
                storage = contract.get("storageLayout", {}).get("storage", [])
                if is_known_source and name == known_name:
                    known_layouts.append(storage)
                    continue
                variables.extend(RootVariable(at, f"{source}:{name}", entry) for entry in storage)
    if not known_layouts:
        raise log.Failure(f"no build-info holds {known}")
    if not any(known_layouts):
        raise log.Failure(f"the build-info lists no root variables for {known}, given as a contract that declares them")
    return variables


def check(build_infos: list[dict[str, Any]], contracts: list[str], known: str, scope: str) -> Check:
    """The check that no contract of `contracts`, each `<source>:<Name>`, whose source starts with `scope`, has a root
    variable, with each as a problem at its declaration, once: a file compiled in two build-infos gives its variables in
    both. `known` is as `root_storage` takes it. A contract that passes is said at INFO1."""
    checked = [contract for contract in contracts if contract.startswith(scope)]
    # a build-info's text is read only for a variable in it
    trees = functools.cache(lambda at: SourceTree(build_infos[at]))
    problems: dict[Problem, None] = {}
    rooted = set()
    for variable in root_storage(build_infos, known):
        if variable.contract not in checked:
            continue
        rooted.add(variable.contract)
        tree = trees(variable.at)
        entry = variable.entry
        text = (
            f"{entry['label']} is a root variable of {variable.contract.rsplit(':', 1)[1]}: slot {entry['slot']}, "
            f"offset {entry['offset']}"
        )
        problems[Problem(tree.location(tree.nodes[entry["astId"]]), text)] = None
    for contract in checked:
        if contract not in rooted:
            LOGGER.log(log.INFO1, f"{contract}: storage in namespaces")
    return Check(
        name=f"each upgradeable contract in {scope} keeps its storage in namespaces",
        problems=list(problems),
        id=CheckId.ROOT_STORAGE,
    )
