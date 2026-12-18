"""type-and-version: each contract behind a proxy answers `typeAndVersion()` with its own name.

A caller that reads several versions of a contract, such as harbor's configurator, asks the contract which one it is,
and chooses what to do by the answer. bao-base's `ITypeAndVersion` declares the question, with the function Chainlink's
`ITypeAndVersion` declares. The answer is agreed between the parties in the contract's interface's file: a constant at
file level (`string constant MINTER_V4_TYPE_AND_VERSION = "Minter_v4";`), which the caller imports with the interface.
The contract produces the answer itself, from its own name, which the compiler gives: `return type(Minter_v4).name;`. A
copy of the function into the next version that keeps the old name fails to compile there, unless that file imports the
old version; this check names it then.

`type-and-version` reads the syntax trees in a build's build-infos. Each concrete contract (a `contract`, not abstract)
whose source path starts with the scope, and that inherits OpenZeppelin's `Initializable` or `UUPSUpgradeable`, is
behind a proxy: a pauser inherits the second alone. It:

1. declares `typeAndVersion()` itself, external or public, with no parameter: a base's declaration answers with the
   base's name;
2. has as its body the one statement `return type(<the contract>).name;`, with the type named by its declaration, so
   that another contract of the same name does not pass;
3. inherits an interface whose file declares, at file level, a constant whose value is the literal of the contract's
   name, in a file that declares no contract, so that a caller imports it without an implementation.

The first that a contract fails is its problem.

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


class Agreement(NamedTuple):
    """A string constant at file level: what a caller can import as a contract's answer."""

    # the constant's name
    name: str
    # the string it holds
    value: str
    # the source path of its file
    path: str
    # whether its file declares a contract, abstract or not
    beside_a_contract: bool


class Build(NamedTuple):
    """What the check reads of one build-info."""

    build_info: dict[str, Any]
    # each contract, interface and library, by id
    contracts: dict[int, Node]
    # the source path of each contract, interface and library, by id
    paths: dict[int, str]
    # each string constant at file level, by the source path of its file
    agreements: dict[str, list[Agreement]]


def _read(build_info: dict[str, Any]) -> Build:
    """The contracts of `build_info`, where each is declared, and its string constants at file level."""
    contracts: dict[int, Node] = {}
    paths: dict[int, str] = {}
    agreements: dict[str, list[Agreement]] = {}
    for path, source in build_info["output"]["sources"].items():
        top = source["ast"]["nodes"]
        declared = [node for node in top if node["nodeType"] == "ContractDefinition"]
        contracts.update((node["id"], node) for node in declared)
        paths.update((node["id"], path) for node in declared)
        beside_a_contract = any(node["contractKind"] == "contract" for node in declared)
        agreements[path] = [
            Agreement(node["name"], node["value"]["value"], path, beside_a_contract)
            for node in top
            if node["nodeType"] == "VariableDeclaration"
            and node["constant"]
            and node["value"]["nodeType"] == "Literal"
            and node["value"]["kind"] == "string"
        ]
    return Build(build_info, contracts, paths, agreements)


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


def _returns_its_name(contract: Node, function: Node) -> bool:
    """Whether the body of `function` is the one statement `return type(<contract>).name;`."""
    statements = function["body"]["statements"]
    if len(statements) != 1 or statements[0]["nodeType"] != "Return":
        return False
    returned = statements[0].get("expression") or {}
    call = returned.get("expression") or {}
    arguments = call.get("arguments") or []
    return (
        returned.get("nodeType") == "MemberAccess"
        and returned.get("memberName") == "name"
        and call.get("nodeType") == "FunctionCall"
        and call["expression"].get("name") == "type"
        and len(arguments) == 1
        and arguments[0].get("referencedDeclaration") == contract["id"]
    )


def _problem(build: Build, label: str, contract: Node) -> str | None:
    """The first problem of the concrete contract `contract` of `build`, said as `label`, or None for one that answers
    with its own name, as an interface it inherits agrees."""
    function = _declared(contract)
    if function is None:
        inherited = next(
            (
                build.contracts[base]["name"]
                for base in contract["linearizedBaseContracts"][1:]
                if (declared := _declared(build.contracts[base])) is not None and declared["implemented"]
            ),
            None,
        )
        if inherited is None:
            return f"{label}: defines no external {FUNCTION}()"
        return f"{label}: defines no external {FUNCTION}() of its own; it inherits {inherited}'s"
    name = contract["name"]
    if not _returns_its_name(contract, function):
        body = _text(build.build_info, function["body"]).removeprefix("{").removesuffix("}").strip()
        return f"{label}: its {FUNCTION}() is `{body}`, not `return type({name}).name;`"
    files = sorted(
        {
            build.paths[base]
            for base in contract["linearizedBaseContracts"]
            if build.contracts[base]["contractKind"] == "interface"
        }
    )
    agreed = [agreement for file in files for agreement in build.agreements[file] if agreement.value == name]
    if any(not agreement.beside_a_contract for agreement in agreed):
        return None
    if agreed:
        return (
            f"{label}: its answer is declared as {agreed[0].name} in {agreed[0].path}, a file that declares a contract"
        )
    return f'{label}: no file of an interface it inherits declares "{name}" as a constant at file level'


def check(build_infos: list[dict[str, Any]], scope: str, ignored: Collection[str] = ()) -> Check:
    """The check of each concrete contract behind a proxy in `build_infos` whose source path starts with `scope`. A
    contract in a file of `ignored` is passed over, and said so; a file of `ignored` with no failing contract is a stale
    exemption. A contract that passes is said at INFO1."""
    behind_a_proxy = set(storage_successor.initializable(build_infos))
    read: dict[str, tuple[Build, Node]] = {}
    for build_info in build_infos:
        build = _read(build_info)
        for identifier, node in build.contracts.items():
            label = f"{build.paths[identifier]}:{node['name']}"
            concrete = node["contractKind"] == "contract" and not node["abstract"]
            uups = any(build.contracts[base]["name"] == "UUPSUpgradeable" for base in node["linearizedBaseContracts"])
            if concrete and label.startswith(scope) and (label in behind_a_proxy or uups):
                read.setdefault(label, (build, node))
    problems = []
    exempted = set()
    for label, (build, node) in sorted(read.items()):
        problem = _problem(build, label, node)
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
            "the constant it imports with the contract's interface: the contract produces the answer from its own "
            "name, and its interface's file agrees it"
        ),
        cost=(
            "the caller cannot tell the version, or takes the contract for the version it was copied from; declare "
            f"`function {FUNCTION}() external pure returns (string memory) {{ return type(<the contract>).name; }}` in "
            "the contract itself, from bao-base's `ITypeAndVersion`, and "
            '`string constant <THE_CONTRACT>_TYPE_AND_VERSION = "<the contract>";` at file level in the file of an '
            "interface it inherits"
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
