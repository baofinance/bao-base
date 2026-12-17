"""type-and-version: each contract behind a proxy answers `typeAndVersion()` with its own name.

A caller that reads several versions of a contract, such as harbor's configurator, asks the contract which one it is,
and chooses what to do by the answer. bao-base's `ITypeAndVersion` declares the question, with the function Chainlink's
`ITypeAndVersion` declares. The answer belongs to the contract's interface, not to its implementation: a constant at
file level in the interface's file (`string constant MINTER_V4_TYPE_AND_VERSION = "Minter_v4";`), which the caller
imports with the interface and the contract returns. Its value is the contract's own name, which carries its version.
A copy of the function into the next version that keeps the old constant answers as the old version; this check names
it.

`type-and-version` reads the syntax trees in a build's build-infos. Each concrete contract (a `contract`, not abstract)
whose source path starts with the scope, and that inherits OpenZeppelin's `Initializable` or `UUPSUpgradeable`, is
behind a proxy: a pauser inherits the second alone. It:

1. declares `typeAndVersion()` itself, external or public, with no parameter: a base's declaration answers with the
   base's name;
2. has as its body the one statement `return <a constant>;`, of a constant declared at file level, in a file that
   declares no contract, so that a caller imports it without an implementation;
3. returns a constant whose value is the literal of the contract's own name.

A file exempted from the check (validate's `.validate-ignore`, `type-and-version <file>`) is passed over, and said so: a
contract deployed without the function is exempted by its file. An exemption for a file with no failing contract is
stale, and a problem.

`check` gives the check validate runs with its others, and `main` reports it alone.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Collection
from typing import Any, NamedTuple

from bao_base import log, storage_successor
from bao_base.checks import Check, report, stale_ignore_entry

LOGGER = logging.getLogger(__name__)

# The check's name in validate's `.validate-ignore`.
IGNORE_KEY = "type-and-version"

# The function each contract behind a proxy declares.
FUNCTION = "typeAndVersion"

# A syntax tree's node, as solc writes it in a build-info.
Node = dict[str, Any]


class Constant(NamedTuple):
    """A constant of a build-info, and where it is declared."""

    node: Node
    # the source path of its file
    path: str
    # the name of the contract, interface or library that declares it, or None for one at file level
    container: str | None
    # whether its file declares a contract, abstract or not
    beside_a_contract: bool


def _text(build_info: dict[str, Any], node: Node) -> str:
    """The source text of `node`, each run of whitespace in it one space."""
    start, length, index = (int(part) for part in node["src"].split(":"))
    path = next(path for path, source in build_info["output"]["sources"].items() if source["id"] == index)
    source = build_info["input"]["sources"][path]["content"].encode("utf-8")
    return " ".join(source[start : start + length].decode("utf-8").split())


def _declared(contract: Node) -> Node | None:
    """The external or public `typeAndVersion()` with no parameter that `contract` declares, or None."""
    return next(
        (
            member
            for member in contract["nodes"]
            if member["nodeType"] == "FunctionDefinition"
            and member["kind"] == "function"
            and member["name"] == FUNCTION
            and not member["parameters"]["parameters"]
            and member["visibility"] in ("external", "public")
        ),
        None,
    )


def _constants(build_info: dict[str, Any]) -> dict[int, Constant]:
    """Each constant of `build_info`, at file level or in a contract, interface or library, by its id."""
    constants = {}
    for path, source in build_info["output"]["sources"].items():
        top = source["ast"]["nodes"]
        beside_a_contract = any(
            node["nodeType"] == "ContractDefinition" and node["contractKind"] == "contract" for node in top
        )
        for node in top:
            if node["nodeType"] == "VariableDeclaration":
                constants[node["id"]] = Constant(node, path, None, beside_a_contract)
            elif node["nodeType"] == "ContractDefinition":
                for member in node["nodes"]:
                    if member["nodeType"] == "VariableDeclaration" and member["constant"]:
                        constants[member["id"]] = Constant(member, path, node["name"], beside_a_contract)
    return constants


def _problem(
    build_info: dict[str, Any], contracts: dict[int, Node], constants: dict[int, Constant], label: str, contract: Node
) -> str | None:
    """The problem of the concrete contract `contract`, said as `label`, or None for one that answers with its own
    name. `contracts` gives each contract of its build-info by id, its bases among them, and `constants` each constant
    of its build-info by id."""
    function = _declared(contract)
    if function is None:
        inherited = next(
            (
                contracts[base]["name"]
                for base in contract["linearizedBaseContracts"][1:]
                if (declared := _declared(contracts[base])) is not None and declared["implemented"]
            ),
            None,
        )
        if inherited is None:
            return f"{label}: defines no external {FUNCTION}()"
        return f"{label}: defines no external {FUNCTION}() of its own; it inherits {inherited}'s"
    statements = function["body"]["statements"]
    one_return = len(statements) == 1 and statements[0]["nodeType"] == "Return"
    returned = (statements[0].get("expression") or {}) if one_return else {}
    constant = constants.get(returned["referencedDeclaration"]) if returned.get("nodeType") == "Identifier" else None
    if constant is None:
        body = _text(build_info, function["body"]).removeprefix("{").removesuffix("}").strip()
        return f"{label}: its {FUNCTION}() is `{body}`, not `return <a constant declared at file level>;`"
    name = constant.node["name"]
    if constant.container is not None:
        return f"{label}: its {FUNCTION}() returns {name}, declared in {constant.container}, not at file level"
    if constant.beside_a_contract:
        return f"{label}: its {FUNCTION}() returns {name}, declared in {constant.path}, a file that declares a contract"
    value = constant.node["value"]
    if value["nodeType"] == "Literal" and value["value"] == contract["name"]:
        return None
    return f'{label}: its {FUNCTION}() returns {name}, which is {_text(build_info, value)}, not "{contract["name"]}"'


def check(build_infos: list[dict[str, Any]], scope: str, ignored: Collection[str] = ()) -> Check:
    """The check of each concrete contract behind a proxy in `build_infos` whose source path starts with `scope`. A
    contract in a file of `ignored` is passed over, and said so; a file of `ignored` with no failing contract is a stale
    exemption. A contract that passes is said at INFO1."""
    behind_a_proxy = set(storage_successor.initializable(build_infos))
    read: dict[str, tuple[dict[str, Any], dict[int, Node], dict[int, Constant], Node]] = {}
    for build_info in build_infos:
        constants = _constants(build_info)
        labels = {
            node["id"]: f"{path}:{node['name']}"
            for path, source in build_info["output"]["sources"].items()
            for node in source["ast"]["nodes"]
            if node["nodeType"] == "ContractDefinition"
        }
        contracts = {
            node["id"]: node
            for source in build_info["output"]["sources"].values()
            for node in source["ast"]["nodes"]
            if node["nodeType"] == "ContractDefinition"
        }
        for identifier, label in labels.items():
            node = contracts[identifier]
            concrete = node["contractKind"] == "contract" and not node["abstract"]
            uups = any(contracts[base]["name"] == "UUPSUpgradeable" for base in node["linearizedBaseContracts"])
            if concrete and label.startswith(scope) and (label in behind_a_proxy or uups):
                read.setdefault(label, (build_info, contracts, constants, node))
    problems = []
    exempted = set()
    for label, (build_info, contracts, constants, node) in sorted(read.items()):
        problem = _problem(build_info, contracts, constants, label, node)
        file = label.rsplit(":", 1)[0]
        if problem is None:
            LOGGER.log(log.INFO1, f"{label}: answers {FUNCTION}() with its own name")
        elif file in ignored:
            exempted.add(file)
            LOGGER.info(f"{label}: {IGNORE_KEY} check ignored via .validate-ignore")
        else:
            problems.append(problem)
    problems.extend(
        stale_ignore_entry(IGNORE_KEY, file, "check passes") for file in sorted(ignored) if file not in exempted
    )
    return Check(
        name=f"each contract behind a proxy in {scope} answers {FUNCTION}() with its own name",
        why=(
            "a caller that reads several versions of a contract asks it which one it is, and compares the answer with "
            "the constant the contract's interface file declares, whose value is the contract's own name"
        ),
        cost=(
            "the caller cannot tell the version, or takes the contract for the version it was copied from; declare "
            '`string constant <THE_CONTRACT>_TYPE_AND_VERSION = "<the contract>";` at file level in its interface\'s '
            f"file, and `function {FUNCTION}() external pure returns (string memory) "
            "{ return <THE_CONTRACT>_TYPE_AND_VERSION; }` in the contract itself, from bao-base's `ITypeAndVersion`"
        ),
        problems=problems,
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Run the check on a build-info folder, and report it."""
    parser = argparse.ArgumentParser(
        prog="type-and-version",
        description="Check that each contract behind a proxy answers typeAndVersion() with its own name.",
    )
    parser.add_argument("build_info_dir", help="the build-info folder of a build with syntax trees, such as validate's")
    parser.add_argument("--scope", required=True, help="check only the contracts whose path starts with this")
    args = parser.parse_args(argv)
    report([check(storage_successor.compiled_build_infos(args.build_info_dir), args.scope)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
