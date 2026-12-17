"""type-and-version: each contract behind a proxy answers `typeAndVersion()` with its own name.

A caller that reads several versions of a contract, such as harbor's configurator, asks the contract which one it is,
and chooses what to do by the answer. bao-base's `ITypeAndVersion` declares the question, with the function Chainlink's
`ITypeAndVersion` declares. The answer is the contract's own name, which carries its version (`Minter_v4`), and the
compiler gives it: `return type(Minter_v4).name;`. A copy of the function into the next version that keeps the old
name fails to compile there, unless that file imports the old version; this check names it then. A literal name would
compile in the copy, and answer as the old version.

`type-and-version` reads the syntax trees in a build's build-infos. Each concrete contract (a `contract`, not abstract)
whose source path starts with the scope, and that inherits OpenZeppelin's `Initializable`, is behind a proxy. It:

1. declares `typeAndVersion()` itself, external or public, with no parameter: a base's declaration answers with the
   base's name;
2. has as its body the one statement `return type(<the contract>).name;`, with the type named by its declaration, so
   that another contract of the same name does not pass.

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
from typing import Any

from bao_base import log, storage_successor
from bao_base.checks import Check, report, stale_ignore_entry

LOGGER = logging.getLogger(__name__)

# The check's name in validate's `.validate-ignore`.
IGNORE_KEY = "type-and-version"

# The function each contract behind a proxy declares.
FUNCTION = "typeAndVersion"

# A syntax tree's node, as solc writes it in a build-info.
Node = dict[str, Any]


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


def _problem(build_info: dict[str, Any], contracts: dict[int, Node], label: str, contract: Node) -> str | None:
    """The problem of the concrete contract `contract`, said as `label`, or None for one that answers with its own
    name. `contracts` gives each contract of its build-info by id, its bases among them."""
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
    if _returns_its_name(contract, function):
        return None
    body = _text(build_info, function["body"]).removeprefix("{").removesuffix("}").strip()
    return f"{label}: its {FUNCTION}() is `{body}`, not `return type({contract['name']}).name;`"


def check(build_infos: list[dict[str, Any]], scope: str, ignored: Collection[str] = ()) -> Check:
    """The check of each concrete contract behind a proxy in `build_infos` whose source path starts with `scope`. A
    contract in a file of `ignored` is passed over, and said so; a file of `ignored` with no failing contract is a stale
    exemption. A contract that passes is said at INFO1."""
    behind_a_proxy = set(storage_successor.initializable(build_infos))
    read: dict[str, tuple[dict[str, Any], dict[int, Node], Node]] = {}
    for build_info in build_infos:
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
            if concrete and label.startswith(scope) and label in behind_a_proxy:
                read.setdefault(label, (build_info, contracts, node))
    problems = []
    exempted = set()
    for label, (build_info, contracts, node) in sorted(read.items()):
        problem = _problem(build_info, contracts, label, node)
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
            "a caller that reads several versions of a contract asks it which one it is, and the contract's own name, "
            "which the compiler gives, carries its version"
        ),
        cost=(
            "the caller cannot tell the version, or takes the contract for the version it was copied from; declare "
            f"`function {FUNCTION}() external pure returns (string memory) {{ return type(<the contract>).name; }}` "
            "in the contract itself, from bao-base's `ITypeAndVersion`"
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
