"""supports-interface: each contract answers ERC-165 truly for each interface a caller asks for by its id.

A caller, such as harbor's configurator, asks a contract by ERC-165 whether it has an interface, by the interface's id
(`supportsInterface(type(I).interfaceId)`), then calls it through that interface. The compiler derives the id from the
functions the interface declares itself, its inherited functions left out (Solidity's documentation, "Type
Information"), for the caller and the contract alike. An interface is asked for where `type(I).interfaceId` appears in
the build outside a function named `supportsInterface`, where a contract gives its answer.

`supports-interface` reads the syntax trees in a build's build-infos. Each caller whose source path starts with the
scope:

1. asks for no interface that inherits a function, which its id leaves out;
2. asks through no `ERC165Checker` (OpenZeppelin's), which answers false for a call that fails. This rule reads the
   callers of a further scope too, such as validate's `script/`, whose guards decide a batch on the answer.

Each concrete contract (a `contract`, not abstract) whose source path starts with the scope, for each interface asked
for anywhere in the build:

3. answers true for it where it inherits it; a contract with no `supportsInterface` is named from the syntax tree;
4. answers false for it where it does not inherit it.

3 and 4 are read by running each contract's code, as the build-info gives it, each library link filled with the zero
address, in a forge test the check writes and runs: the answer is what the code returns, through every `super` its
linearization reaches. The test, the code, and forge's output and cache go in the work folder given, in the project's
folder. forge runs the test there, and reads the code under the project's `fs_permissions`. With nothing asked for, it
runs no forge.

A file exempted from the check (validate's `.validate-ignore`, `supports-interface <file>`) is passed over, and said
so: the caller's file for 1 and 2, the contract's for 3 and 4. An exemption for a file with no problem is stale, and a
problem.

`check` gives the check validate runs with its others, and `main` reports it alone.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
from collections.abc import Collection, Iterator
from pathlib import Path
from typing import Any, NamedTuple

from bao_base import log, storage_successor
from bao_base.checks import Check, report, stale_ignore_entry

LOGGER = logging.getLogger(__name__)

# The check's name in validate's `.validate-ignore`.
IGNORE_KEY = "supports-interface"

# The folder beside the build-info folder that holds the check's forge test, the code it runs, and forge's output.
WORK = "supports-interface"

# ERC-165's question, and the function in which a contract names the ids it answers.
FUNCTION = "supportsInterface"

# OpenZeppelin's library that asks ERC-165, and answers false where the call fails.
CHECKER = "ERC165Checker"

# A library link's placeholder in a contract's code: 34 hex digits between `__$` and `$__`, an address's 40 characters.
_LINK = re.compile(r"__\$[0-9a-fA-F]{34}\$__")

# A syntax tree's node, as solc writes it in a build-info.
Node = dict[str, Any]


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

    # the contract asked
    label: str
    # the interface asked for, as its file's path and its name
    interface: str
    # whether the contract inherits it, and so must answer true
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


def _name(interface: str) -> str:
    """The name of `interface`, given as its file's path and its name."""
    return interface.rsplit(":", 1)[1]


def _run(
    root: Path, work: Path, tests: dict[str, list[Test]], askers: dict[str, set[str]], codes: dict[str, str]
) -> dict[tuple[str, str], str]:
    """Write a forge test that asks each contract of `tests` for each interface its list gives, with the code `codes`
    gives it, and run it in `root`. Returns the reason of each test that failed, by contract and interface."""
    for folder in ("test", "code"):
        shutil.rmtree(work / folder, ignore_errors=True)
        (work / folder).mkdir(parents=True)
    interfaces = sorted(askers)
    alias = {interface: f"I{index}" for index, interface in enumerate(interfaces)}
    lines = [
        "// SPDX-License-Identifier: MIT",
        "pragma solidity >=0.8.0 <0.9.0;",
        "",
        "// Written by validate's supports-interface check, and run by it.",
        "",
        *(
            f'import {{{_name(interface)} as {alias[interface]}}} from "{interface.rsplit(":", 1)[0]}";'
            for interface in interfaces
        ),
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
            question = f"Erc165(TARGET).supportsInterface(type({alias[test.interface]}).interfaceId)"
            # the reason names the answer given where it is the wrong one
            condition, wrong = (question, "false") if test.inherits else (f"!{question}", "true")
            lines += [
                "",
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
    failed: dict[tuple[str, str], str] = {}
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
                failed[(label, test.interface)] = outcome["reason"] or ""
    return failed


def check(
    build_infos: list[dict[str, Any]],
    root: Path,
    work: Path,
    scope: str,
    ignored: Collection[str] = (),
    checker_scope: tuple[str, ...] = (),
) -> Check:
    """The check of each caller and each concrete contract in `build_infos` whose source path starts with `scope`, its
    forge test written in `work` and run in `root`, the project's folder. A caller whose path starts with one of
    `checker_scope` is checked too, for `ERC165Checker` alone. A caller or a contract in a file of `ignored` is passed
    over, and said so; a file of `ignored` with no problem is a stale exemption. A contract that passes is said at
    INFO1."""
    root, work = root.resolve(), work.resolve()
    # the callers asking for each interface, given as its file's path and its name
    askers: dict[str, set[str]] = {}
    # each problem of a caller, with the caller's file
    callers: dict[str, str] = {}
    contracts: dict[str, tuple[dict[str, Any], dict[int, Declared], Declared]] = {}
    for build_info in build_infos:
        declared = {
            node["id"]: Declared(node, path)
            for path, source in build_info["output"]["sources"].items()
            for node in source["ast"]["nodes"]
            if node["nodeType"] == "ContractDefinition"
        }
        checkers = {identifier for identifier, item in declared.items() if item.node["name"] == CHECKER}
        for path, source in build_info["output"]["sources"].items():
            for node, function, contract in _within(source["ast"], None, None, path):
                asker = contract.label if contract else path
                interface = _asked(node)
                if interface is not None and function != FUNCTION:
                    item = declared[interface]
                    askers.setdefault(item.label, set()).add(asker)
                    inherited = [
                        declared[base].node["name"]
                        for base in item.node["linearizedBaseContracts"][1:]
                        if any(member["nodeType"] == "FunctionDefinition" for member in declared[base].node["nodes"])
                    ]
                    if inherited and path.startswith(scope):
                        callers[
                            f"{asker}: asks for {item.node['name']} by its id, which leaves out the functions it "
                            f"inherits from {', '.join(inherited)}"
                        ] = path
                if node.get("referencedDeclaration") in checkers and path.startswith((scope, *checker_scope)):
                    callers[f"{asker}: asks through {CHECKER}, which answers false for a call that fails"] = path
        for item in declared.values():
            if item.node["contractKind"] == "contract" and not item.node["abstract"] and item.path.startswith(scope):
                contracts.setdefault(item.label, (build_info, declared, item))
    found: list[tuple[str, str]] = sorted((problem, file) for problem, file in callers.items())
    tests: dict[str, list[Test]] = {}
    codes: dict[str, str] = {}
    for label, (build_info, declared, item) in sorted(contracts.items()):
        inherits = {declared[base].label for base in item.node["linearizedBaseContracts"]}
        answers = _answers(declared, item.node)
        for interface in sorted(askers):
            asked = f"asked for by its id in {', '.join(sorted(askers[interface]))}"
            if interface in inherits and not answers:
                found.append((f"{label}: has no {FUNCTION}, and inherits {_name(interface)}, {asked}", item.path))
            elif interface in inherits or answers:
                tests.setdefault(label, []).append(Test(label, interface, interface in inherits))
        if label in tests:
            code = build_info["output"]["contracts"][item.path][item.node["name"]]["evm"]["deployedBytecode"]["object"]
            codes[label] = _LINK.sub("0" * 40, code)
    failed = _run(root, work, tests, askers, codes) if tests else {}
    for label, asked_of in sorted(tests.items()):
        path = contracts[label][2].path
        for test in asked_of:
            if (label, test.interface) not in failed:
                continue
            reason = failed[(label, test.interface)]
            name = _name(test.interface)
            asked = f"asked for by its id in {', '.join(sorted(askers[test.interface]))}"
            if test.inherits and reason == "false":
                found.append((f"{label}: answers false for {name}, which it inherits, {asked}", path))
            elif not test.inherits and reason == "true":
                found.append((f"{label}: answers true for {name}, which it does not inherit, {asked}", path))
            else:
                found.append((f"{label}: its {FUNCTION} reverts for {name}, {asked}: {reason}", path))
        if not any((label, test.interface) in failed for test in asked_of):
            LOGGER.log(log.INFO1, f"{label}: answers truly for each interface asked for by its id")
    problems = []
    exempted = set()
    for problem, file in found:
        if file in ignored:
            exempted.add(file)
            LOGGER.info(f"{problem.split(': ', 1)[0]}: {IGNORE_KEY} check ignored via .validate-ignore")
        else:
            problems.append(problem)
    problems.extend(
        stale_ignore_entry(IGNORE_KEY, file, "check passes") for file in sorted(ignored) if file not in exempted
    )
    return Check(
        name=f"each contract in {scope} answers {FUNCTION} truly for each interface a caller asks for by its id",
        why=(
            "a caller, such as harbor's configurator, asks a contract for an interface by its id, then calls it "
            "through that interface: the id covers only the functions the interface declares itself, and a call that "
            "fails is no answer"
        ),
        cost=(
            "the caller refuses a contract it could read, or calls one through functions it lacks; answer "
            f"`interfaceId == type(I).interfaceId` in the {FUNCTION} of each contract that inherits I, and in no other, "
            "declare in I every function a caller calls through it, and ask with a call to supportsInterface itself, "
            f"not through {CHECKER}"
        ),
        problems=problems,
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Run the check on a build-info folder, in the project typed in, and report it."""
    parser = argparse.ArgumentParser(
        prog="supports-interface",
        description="Check that each contract answers ERC-165 truly for each interface a caller asks for by its id.",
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
    report(
        [
            check(
                storage_successor.compiled_build_infos(str(build_info_dir)),
                Path.cwd(),
                build_info_dir.parent / WORK,
                args.scope,
            )
        ]
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
