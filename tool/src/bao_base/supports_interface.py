"""supports-interface: each contract answers ERC-165 true for each interface it inherits, and false for the others.

OpenZeppelin's `IERC165` says `supportsInterface` "Returns true if this contract implements the interface defined by
`interfaceId`". A contract implements the interfaces it inherits: each interface among the bases the compiler lists for
it (`linearizedBaseContracts`), its own and those its bases bring, a dependency's included. An interface's id is the XOR
of the selectors of the functions it declares itself, its inherited functions left out (Solidity's documentation, "Type
Information"), each selector as the syntax tree gives it. An id of 0x00000000, that of an interface that declares no
function, names nothing to call: it is asked for neither true nor false.

`supports-interface` reads the syntax trees in a build's build-infos. Each caller whose source path starts with the
scope, where it asks for an interface by `type(I).interfaceId` outside a function named `supportsInterface`:

1. asks for no interface that inherits a function, which its id leaves out;
2. asks through no `ERC165Checker` (OpenZeppelin's), which answers false for a call that fails. This rule reads the
   callers of a further scope too, such as validate's `script/`, whose guards decide a batch on the answer.

Each concrete contract (a `contract`, not abstract) whose source path starts with the scope:

3. answers true for the id of each interface it inherits;
4. answers false for the id of each other interface of the build, and for 0xffffffff, as EIP-165 requires. An id the
   contract inherits is asked for true alone, though an interface it does not inherit has the same id.

A contract that inherits an interface and has no `supportsInterface` is named from the syntax tree. 3 and 4 are read by
running each contract's code, as the build-info gives it, each library link filled with the zero address, in a forge
test the check writes and runs: the answer is what the code returns, through every `super` its linearization reaches.
The test, the code, and forge's output and cache go in the work folder given, in the project's folder. forge runs the
test there, and reads the code under the project's `fs_permissions`. With no contract to ask, it runs no forge.

A problem of a caller, 1 and 2, is named at the line that asks: its `type(I).interfaceId`, or its use of
`ERC165Checker`. A problem of a contract's answer, 3 and 4, is named at the contract's declaration. A `bao-validate`
directive naming `supports-interface` exempts that line.

`check` gives the check validate runs with its others, and `main` reports it alone, with the directives read.
"""

from __future__ import annotations

import argparse
import functools
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, NamedTuple

from bao_base import log, storage_successor
from bao_base.checks import Check, Problem, report
from bao_base.solidity_source import Node, SourceTree
from bao_base.validate_directives import CheckId, exempt

LOGGER = logging.getLogger(__name__)

# The folder beside the build-info folder that holds the check's forge test, the code it runs, and forge's output.
WORK = "supports-interface"

# ERC-165's question, and the function in which a contract names the ids it answers.
FUNCTION = "supportsInterface"

# OpenZeppelin's library that asks ERC-165, and answers false where the call fails.
CHECKER = "ERC165Checker"

# The id EIP-165 requires every contract to answer false for.
INVALID_ID = 0xFFFFFFFF

# A library link's placeholder in a contract's code: 34 hex digits between `__$` and `$__`, an address's 40 characters.
_LINK = re.compile(r"__\$[0-9a-fA-F]{34}\$__")


class Declared(NamedTuple):
    """A contract, interface or library of a build-info."""

    node: Node
    # the source path of its file
    path: str

    @property
    def label(self) -> str:
        return f"{self.path}:{self.node['name']}"


class Test(NamedTuple):
    """One question the generated forge test asks a contract."""

    # the id asked for
    interface_id: int
    # the interfaces of that id, by name, as a problem names them
    names: str
    # whether the contract inherits an interface of that id, and so must answer true
    inherits: bool


def _within(
    node: Any, function: str | None, contract: Declared | None, path: str
) -> Iterator[tuple[Node, str | None, Declared | None]]:
    """Each node under `node`, with the name of the function and the contract it is in. An import's nodes are left out:
    an import names a declaration, and uses it nowhere."""
    if isinstance(node, list):
        for item in node:
            yield from _within(item, function, contract, path)
        return
    if not isinstance(node, dict) or node.get("nodeType") == "ImportDirective":
        return
    if node.get("nodeType") == "ContractDefinition":
        contract = Declared(node, path)
    if node.get("nodeType") == "FunctionDefinition":
        function = node.get("name")
    yield node, function, contract
    for value in node.values():
        if isinstance(value, dict | list):
            yield from _within(value, function, contract, path)


def _asked(node: Node) -> int | None:
    """The declaration of `I` where `node` is `type(I).interfaceId`, or None."""
    call = node.get("expression") or {}
    arguments = call.get("arguments") or []
    if (
        node.get("nodeType") == "MemberAccess"
        and node.get("memberName") == "interfaceId"
        and call.get("nodeType") == "FunctionCall"
        and call["expression"].get("name") == "type"
        and len(arguments) == 1
    ):
        return arguments[0].get("referencedDeclaration")
    return None


def _answers(declared: dict[int, Declared], contract: Node) -> bool:
    """Whether `contract` has a `supportsInterface` with a body, its own or a base's."""
    return any(
        member["nodeType"] == "FunctionDefinition" and member["name"] == FUNCTION and member["implemented"]
        for base in contract["linearizedBaseContracts"]
        for member in declared[base].node["nodes"]
    )


def _interface_id(interface: Node) -> int:
    """The ERC-165 id of `interface`: the XOR of the selectors of the functions it declares itself."""
    return functools.reduce(
        lambda id_, member: id_ ^ int(member["functionSelector"], 16),
        (member for member in interface["nodes"] if member["nodeType"] == "FunctionDefinition"),
        0,
    )


def _names(interfaces: set[str]) -> str:
    """The names of `interfaces`, each once, as a problem names them."""
    return ", ".join(sorted(interfaces))


def _run(root: Path, work: Path, tests: dict[str, list[Test]], codes: dict[str, str]) -> dict[tuple[str, int], str]:
    """Write a forge test that asks each contract of `tests` for each id its list gives, with the code `codes` gives
    it, and run it in `root`. Returns the reason of each test that failed, by contract and id."""
    for folder in ("test", "code"):
        shutil.rmtree(work / folder, ignore_errors=True)
        (work / folder).mkdir(parents=True)
    lines = [
        "// SPDX-License-Identifier: MIT",
        "pragma solidity >=0.8.0 <0.9.0;",
        "",
        "// Written by validate's supports-interface check, and run by it.",
        "",
        "interface Erc165 {",
        "    function supportsInterface(bytes4 interfaceId) external view returns (bool);",
        "}",
        "",
        "interface Cheats {",
        "    function etch(address target, bytes calldata code) external;",
        "    function readFile(string calldata path) external view returns (string memory);",
        "    function parseBytes(string calldata text) external pure returns (bytes memory);",
        "}",
    ]
    contracts = sorted(tests)
    for index, label in enumerate(contracts):
        code = work / "code" / f"{index}.hex"
        code.write_text(codes[label], encoding="utf-8")
        lines += [
            "",
            f"/// @dev Asks {label}.",
            f"contract Contract{index} {{",
            '    Cheats private constant VM = Cheats(address(uint160(uint256(keccak256("hevm cheat code")))));',
            "    address private constant TARGET = address(0x5eC0DE);",
            "",
            "    function setUp() public {",
            f'        VM.etch(TARGET, VM.parseBytes(VM.readFile("{code.relative_to(root)}")));',
            "    }",
        ]
        for number, test in enumerate(tests[label]):
            question = f"Erc165(TARGET).supportsInterface(bytes4(0x{test.interface_id:08x}))"
            # the reason names the answer given where it is the wrong one
            condition, wrong = (question, "false") if test.inherits else (f"!{question}", "true")
            lines += [
                "",
                f"    /// @dev {test.names}",
                f"    function test_{number}() public view {{",
                f'        require({condition}, "{wrong}");',
                "    }",
            ]
        lines.append("}")
    generated = work / "test" / "SupportsInterface.t.sol"
    generated.write_text("\n".join(lines) + "\n", encoding="utf-8")
    command = ["forge", "test", "--json", "--skip", "src/**", "--skip", "script/**"]
    command += ["--out", str(work / "out"), "--cache-path", str(work / "cache")]
    LOGGER.info(f"+ FOUNDRY_TEST={generated.parent.relative_to(root)} {shlex.join(command)}")
    result = subprocess.run(
        command,
        cwd=root,
        env={**os.environ, "FOUNDRY_TEST": str(generated.parent.relative_to(root))},
        capture_output=True,
        text=True,
    )
    try:
        suites = json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise log.Failure(
            f"forge test of {generated} gave no results ({error}; exit status {result.returncode}):\n"
            f"{result.stdout}{result.stderr}"
        ) from error
    failed: dict[tuple[str, int], str] = {}
    for index, label in enumerate(contracts):
        suite = f"{generated.relative_to(root)}:Contract{index}"
        if suite not in suites:
            raise log.Failure(f"forge test of {generated} reports no results for {suite}, which asks {label}")
        outcomes = suites[suite]["test_results"]
        expected = {f"test_{number}()" for number in range(len(tests[label]))}
        if not expected <= outcomes.keys():
            reported = "; ".join(
                f"{name}: {outcome['status']} {outcome['reason'] or ''}" for name, outcome in outcomes.items()
            )
            raise log.Failure(f"forge test of {generated} did not ask {label} ({suite}), and reported {reported}")
        for number, test in enumerate(tests[label]):
            outcome = outcomes[f"test_{number}()"]
            if outcome["status"] != "Success":
                failed[(label, test.interface_id)] = outcome["reason"] or ""
    return failed


def check(
    build_infos: list[dict[str, Any]],
    root: Path,
    work: Path,
    scope: str,
    checker_scope: tuple[str, ...] = (),
) -> Check:
    """The check of each caller and each concrete contract in `build_infos` whose source path starts with `scope`, its
    forge test written in `work` and run in `root`, the project's folder. A caller whose path starts with one of
    `checker_scope` is checked too, for `ERC165Checker` alone. A caller's problem is named at the line that asks, and
    a contract's at its declaration. A contract that passes is said at INFO1."""
    root, work = root.resolve(), work.resolve()
    # a build-info's text is read only for a problem in it
    trees = functools.cache(lambda at: SourceTree(build_infos[at]))
    # the names of the build's interfaces of each id but 0
    interfaces: dict[int, set[str]] = {}
    # each problem of a caller, once: a file compiled in two build-infos gives its callers in both
    callers: dict[Problem, None] = {}
    contracts: dict[str, tuple[int, dict[int, Declared], Declared]] = {}
    for at, build_info in enumerate(build_infos):
        declared = {
            node["id"]: Declared(node, path)
            for path, source in build_info["output"]["sources"].items()
            for node in source["ast"]["nodes"]
            if node["nodeType"] == "ContractDefinition"
        }
        checkers = {identifier for identifier, item in declared.items() if item.node["name"] == CHECKER}
        for path, source in build_info["output"]["sources"].items():
            for node, function, contract in _within(source["ast"], None, None, path):
                said = contract.node["name"] if contract else path
                interface = _asked(node)
                if interface is not None and function != FUNCTION and path.startswith(scope):
                    item = declared[interface]
                    inherited = [
                        declared[base].node["name"]
                        for base in item.node["linearizedBaseContracts"][1:]
                        if any(member["nodeType"] == "FunctionDefinition" for member in declared[base].node["nodes"])
                    ]
                    if inherited:
                        text = (
                            f"{said}: asks for {item.node['name']} by its id, which leaves out the functions it "
                            f"inherits from {', '.join(inherited)}"
                        )
                        callers[Problem(trees(at).location(node), text)] = None
                if node.get("referencedDeclaration") in checkers and path.startswith((scope, *checker_scope)):
                    text = f"{said}: asks through {CHECKER}, which answers false for a call that fails"
                    callers[Problem(trees(at).location(node), text)] = None
        for item in declared.values():
            if item.node["contractKind"] == "interface" and (interface_id := _interface_id(item.node)):
                interfaces.setdefault(interface_id, set()).add(item.node["name"])
            if item.node["contractKind"] == "contract" and not item.node["abstract"] and item.path.startswith(scope):
                contracts.setdefault(item.label, (at, declared, item))
    problems = sorted(callers)
    tests: dict[str, list[Test]] = {}
    codes: dict[str, str] = {}
    for label, (at, declared, item) in sorted(contracts.items()):
        # the names of the interfaces the contract inherits, by id, 0 left out
        inherits: dict[int, set[str]] = {}
        for base in item.node["linearizedBaseContracts"]:
            node = declared[base].node
            if node["contractKind"] == "interface" and (interface_id := _interface_id(node)):
                inherits.setdefault(interface_id, set()).add(node["name"])
        if not _answers(declared, item.node):
            if inherits:
                names = _names(set().union(*inherits.values()))
                text = f"{item.node['name']}: has no {FUNCTION}, and inherits {names}"
                problems.append(Problem(trees(at).location(item.node), text))
            continue
        others = {
            **{id_: names for id_, names in interfaces.items() if id_ not in inherits},
            INVALID_ID: {"0xffffffff"},
        }
        tests[label] = [Test(id_, _names(inherits[id_]), True) for id_ in sorted(inherits)] + [
            Test(id_, _names(others[id_]), False) for id_ in sorted(others)
        ]
        compiled = build_infos[at]["output"]["contracts"][item.path][item.node["name"]]
        codes[label] = _LINK.sub("0" * 40, compiled["evm"]["deployedBytecode"]["object"])
    failed = _run(root, work, tests, codes) if tests else {}
    for label, asked_of in sorted(tests.items()):
        at, _declared, item = contracts[label]
        contract = item.node["name"]
        for test in asked_of:
            if (label, test.interface_id) not in failed:
                continue
            reason = failed[(label, test.interface_id)]
            if test.inherits and reason == "false":
                text = f"{contract}: answers false for {test.names}, which it inherits"
            elif test.interface_id == INVALID_ID and reason == "true":
                text = f"{contract}: answers true for 0xffffffff, which EIP-165 requires answered false"
            elif not test.inherits and reason == "true":
                text = f"{contract}: answers true for {test.names}, which it does not inherit"
            else:
                text = f"{contract}: its {FUNCTION} reverts for {test.names}: {reason}"
            problems.append(Problem(trees(at).location(item.node), text))
        if not any((label, test.interface_id) in failed for test in asked_of):
            LOGGER.log(log.INFO1, f"{label}: answers true for each interface it inherits, and false for the others")
    return Check(
        name=f"each contract in {scope} answers {FUNCTION} true for each interface it inherits, and false for the "
        "others",
        problems=problems,
        id=CheckId.SUPPORTS_INTERFACE,
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Run the check on a build-info folder, in the project typed in, and report it with the project's directives
    read."""
    parser = argparse.ArgumentParser(
        prog="supports-interface",
        description="Check that each contract answers ERC-165 true for each interface it inherits, and false for the "
        "others.",
    )
    parser.add_argument(
        "build_info_dir",
        help=f"the build-info folder of a build with syntax trees, such as validate's; the forge test goes beside it, "
        f"in {WORK}/",
    )
    parser.add_argument(
        "--scope", required=True, help="check only the callers and contracts whose path starts with this"
    )
    args = parser.parse_args(argv)
    build_info_dir = Path(args.build_info_dir).resolve()
    found = check(
        storage_successor.compiled_build_infos(str(build_info_dir)),
        Path.cwd(),
        build_info_dir.parent / WORK,
        args.scope,
    )
    report(exempt([found], Path.cwd()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
