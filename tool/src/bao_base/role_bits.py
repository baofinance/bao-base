"""role-bits: no two roles in a contract share a bit, and each role keeps its bit in later versions.

A role is one bit of the `uint256` of roles an account holds, as in Solady's `OwnableRoles` and bao-base's
`BaoRoles_v2`, which name the bits `_ROLE_0` to `_ROLE_255`. A contract names each role it checks with a `*_ROLE`
constant or immutable. Two roles on one bit are one role: granting either grants both. A proxy keeps each account's
bits through an upgrade, so a bit keeps its role in every later version.

`role-bits` reads the syntax trees in a build's build-infos. For each concrete contract (a `contract`, not abstract)
whose source path starts with the scope:

1. Its roles are the state variables named `*_ROLE` that it or a base declares, and the constants named `*_ROLE`, at
   file level or in a library, that its code or a base's names. A storage variable named `*_ROLE` is a problem: a role
   is a constant or an immutable.
2. Each role's value is resolved. A constant takes its expression. An immutable takes its expression, or the one
   assignment to it in its own contract's constructor. A constructor's parameter takes the argument a derived contract
   gives that constructor, in its inheritance list or in its constructor's header, followed down to the contract
   checked. A parameter of the checked contract's own constructor is a problem: the bit is set at deployment, where
   the check cannot see it. The check evaluates numbers, the names above, `<<`, `>>`, `|`, `&`, `^`, `+`, `-`, `*`,
   `**`, parentheses and conversions to an unsigned integer type, in 256 bits; anything else is a problem.
3. Each role is one bit.
4. A name read without its leading underscores names one role: a private `_X_ROLE` is how a contract names the bit it
   gives a base's `X_ROLE`. One role on two bits is a problem.
5. No two roles share a bit.
6. Each bit the contract uses has a role name: a `_ROLE_<n>` outside the value of a `*_ROLE` declaration is a problem.
7. The contract's predecessors, given by name, are followed back to the first. A role in two versions has one bit, and
   a bit an earlier version gives one role is not given to another: the holders of the earlier role would hold the
   later one, a role since removed included. A predecessor that is not one concrete contract in the scope, or a chain
   of predecessors that returns to a contract, is a problem.

A problem about a contract's roles together (two on one bit, a version that moves one) is named at the contract's
declaration; a role held in storage, or one the check cannot resolve, at the role's declaration; an unnamed bit, where it
is used. A `bao-validate` directive naming `role-bits` exempts that line.

`check` gives the check validate runs with its others, and `main` reports it alone, with the directives read.
"""

from __future__ import annotations

import argparse
import logging
import operator
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from bao_base import log, storage_successor, upgrade_references
from bao_base.checks import Check, Problem, report
from bao_base.solidity_source import Node, SourceTree, walk
from bao_base.validate_directives import CheckId, exempt

LOGGER = logging.getLogger(__name__)

# A role's name, and the name of one of BaoRoles_v2's role bits.
_ROLE = re.compile(r"_ROLE$")
_ROLE_BIT = re.compile(r"^_ROLE_\d+$")

# A role's value is computed in 256 bits, a `uint256`'s.
_WORD = 1 << 256

# The operations the check evaluates, by their Solidity operators.
_OPERATIONS: dict[str, Callable[[int, int], int]] = {
    "<<": operator.lshift,
    ">>": operator.rshift,
    "|": operator.or_,
    "&": operator.and_,
    "^": operator.xor,
    "+": operator.add,
    "-": operator.sub,
    "*": operator.mul,
    "**": lambda base, exponent: pow(base, exponent, _WORD),
}

# A conversion to an unsigned integer type, with its width (none for `uint`, a `uint256`).
_UNSIGNED = re.compile(r"^uint(\d*)$")


class _Unresolved(Exception):
    """A role's value the check cannot resolve. Its text says what stopped it, to follow the role's name."""


@dataclass(frozen=True)
class _Role:
    """A role of a contract: its `name` as declared, where it is declared and who gave its value (`origin`), and its
    `value`."""

    name: str
    origin: str
    value: int

    @property
    def role(self) -> str:
        """The role's name without its leading underscores, which names one role."""
        return self.name.lstrip("_")


def _constructor(contract: Node) -> Node | None:
    """The constructor `contract` declares, or None for a contract that declares none."""
    return next(
        (
            member
            for member in contract["nodes"]
            if member["nodeType"] == "FunctionDefinition" and member["kind"] == "constructor"
        ),
        None,
    )


def _is_one_bit(value: int) -> bool:
    return value != 0 and value & (value - 1) == 0


def _shown(value: int) -> str:
    """A role's value as the check says it: the bit it is, or its bits."""
    return f"bit {value.bit_length() - 1}" if _is_one_bit(value) else f"{value:#b}"


def _listed(items: Iterable[str]) -> str:
    """`items` as a list in prose: `a`, `a and b`, `a, b and c`."""
    listed = list(items)
    return listed[0] if len(listed) == 1 else f"{', '.join(listed[:-1])} and {listed[-1]}"


class _Tree(SourceTree):
    """The syntax trees of one build-info, and for each contract read, what its code names that the check reads, kept
    as `named_in` gives it."""

    def __init__(self, build_info: dict[str, Any]) -> None:
        super().__init__(build_info)
        self._named: dict[int, tuple[list[Node], list[Node]]] = {}

    def fixed(self, declaration: Node) -> bool:
        """Whether the variable `declaration` is fixed when its contract is constructed: a constant, an immutable, or a
        constructor's parameter."""
        scope = self.nodes.get(declaration["scope"], {})
        parameters = scope["parameters"]["parameters"] if scope.get("kind") == "constructor" else []
        return declaration["mutability"] in ("constant", "immutable") or any(
            parameter["id"] == declaration["id"] for parameter in parameters
        )

    def variable(self, name: Node) -> Node | None:
        """The declaration of the variable that `name`, an identifier or a member access, names. None for any other
        node, and for a name of anything else: a function, a type, or a member with no declaration (`msg.sender`)."""
        referenced = name.get("referencedDeclaration")
        declaration = self.nodes.get(referenced) if isinstance(referenced, int) else None
        if name.get("nodeType") not in ("Identifier", "MemberAccess") or declaration is None:
            return None
        return declaration if declaration["nodeType"] == "VariableDeclaration" else None

    def named_in(self, contract: Node) -> tuple[list[Node], list[Node]]:
        """What the code of `contract` names that the check reads: each constant named `*_ROLE` that is declared at file
        level or in a library, and each `_ROLE_<n>` named outside the value of a `*_ROLE` declaration."""
        if contract["id"] not in self._named:
            in_role_values = {
                inner.get("id")
                for declaration in walk(contract)
                if declaration.get("nodeType") == "VariableDeclaration"
                and _ROLE.search(declaration["name"])
                and declaration.get("value") is not None
                for inner in walk(declaration["value"])
            }
            outside_roles = []
            unnamed_bits = []
            for reference in walk(contract):
                declaration = self.variable(reference)
                if declaration is None:
                    continue
                if _ROLE_BIT.match(declaration["name"]) and reference["id"] not in in_role_values:
                    unnamed_bits.append(reference)
                holder = self.nodes[declaration["scope"]]
                if _ROLE.search(declaration["name"]) and (
                    holder["nodeType"] == "SourceUnit" or holder.get("contractKind") == "library"
                ):
                    outside_roles.append(declaration)
            self._named[contract["id"]] = (outside_roles, unnamed_bits)
        return self._named[contract["id"]]


class _Contract:
    """A concrete contract of a build, whose roles' values are resolved: its bases, most derived first, and the
    arguments each base's constructor is given, with the name of the contract that gives them."""

    def __init__(self, tree: _Tree, node: Node) -> None:
        self.tree = tree
        self.node = node
        self.bases = [tree.nodes[base] for base in node["linearizedBaseContracts"]]
        self.arguments: dict[int, tuple[str, list[Node]]] = {}
        for base in self.bases:
            for specifier in base["baseContracts"]:
                if specifier.get("arguments"):
                    self.arguments[specifier["baseName"]["referencedDeclaration"]] = (
                        base["name"],
                        specifier["arguments"],
                    )
            constructor = _constructor(base)
            for modifier in constructor["modifiers"] if constructor is not None else []:
                given = tree.nodes.get(modifier["modifierName"]["referencedDeclaration"])
                if given is not None and given["nodeType"] == "ContractDefinition":
                    self.arguments[given["id"]] = (base["name"], modifier.get("arguments") or [])

    def value(self, expression: Node) -> tuple[int, str | None]:
        """The value of `expression`, and the name of the contract that gave it as a base constructor's argument, where a
        constructor's parameter carried it."""
        kind = expression["nodeType"]
        if kind == "Literal" and expression["kind"] == "number" and not expression.get("subdenomination"):
            digits = expression["value"].replace("_", "")
            number = Fraction(int(digits, 16)) if digits.lower().startswith("0x") else Fraction(digits)
            if number.denominator == 1:
                return int(number) % _WORD, None
        declaration = self.tree.variable(expression)
        if declaration is not None and self.tree.fixed(declaration):
            return self.declared(declaration)
        if kind == "TupleExpression" and len(expression["components"]) == 1 and not expression["isInlineArray"]:
            return self.value(expression["components"][0])
        if kind == "FunctionCall" and expression["kind"] == "typeConversion" and len(expression["arguments"]) == 1:
            unsigned = _UNSIGNED.match(expression["typeDescriptions"]["typeString"])
            if unsigned is not None:
                number, given_by = self.value(expression["arguments"][0])
                return number % (1 << int(unsigned[1] or 256)), given_by
        if kind == "BinaryOperation" and expression["operator"] in _OPERATIONS:
            left, left_given_by = self.value(expression["leftExpression"])
            right, right_given_by = self.value(expression["rightExpression"])
            return _OPERATIONS[expression["operator"]](left, right) % _WORD, left_given_by or right_given_by
        raise _Unresolved(
            f"has a value the check cannot evaluate: {self.tree.text(expression)}, at {self.tree.location(expression)}"
        )

    def declared(self, declaration: Node) -> tuple[int, str | None]:
        """The value of the constant, immutable or constructor parameter `declaration`, and the contract that gave it."""
        if declaration.get("value") is not None:
            return self.value(declaration["value"])
        if declaration["mutability"] == "immutable":
            owner = self.tree.nodes[declaration["scope"]]
            constructor = _constructor(owner)
            assigned = [
                node["rightHandSide"]
                for node in walk(constructor["body"] if constructor is not None else [])
                if node.get("nodeType") == "Assignment"
                and node["leftHandSide"].get("referencedDeclaration") == declaration["id"]
            ]
            if len(assigned) != 1:
                raise _Unresolved(
                    f"is assigned {len(assigned)} times in {owner['name']}'s constructor; the check reads one assignment"
                )
            return self.value(assigned[0])
        function = self.tree.nodes[declaration["scope"]]
        if function["scope"] == self.node["id"]:
            raise _Unresolved(
                f"is set at deployment, by {self.node['name']}'s constructor parameter {declaration['name']}"
            )
        giver, arguments = self.arguments[function["scope"]]
        position = [parameter["id"] for parameter in function["parameters"]["parameters"]].index(declaration["id"])
        number, given_by = self.value(arguments[position])
        return number, given_by or giver


def _read(tree: _Tree, node: Node) -> tuple[list[_Role], list[Problem]]:
    """The roles of the concrete contract `node`, and the problems of their declarations: a role held in storage or a
    value that cannot be resolved, each at the role's declaration, and a bit without a role name, where it is used."""
    name = node["name"]
    contract = _Contract(tree, node)
    declarations: dict[int, tuple[Node, str]] = {}
    unnamed_bits: list[Node] = []
    for base in contract.bases:
        for member in base["nodes"]:
            if member["nodeType"] == "VariableDeclaration" and _ROLE.search(member["name"]):
                declarations[member["id"]] = (member, f"{member['mutability']} of {base['name']}")
        outside_roles, bits = tree.named_in(base)
        for declaration in outside_roles:
            holder = tree.nodes[declaration["scope"]]
            if holder["nodeType"] == "SourceUnit":
                origin = f"constant at file level in {holder['absolutePath']}"
            else:
                origin = f"constant of library {holder['name']}"
            declarations.setdefault(declaration["id"], (declaration, origin))
        unnamed_bits.extend(bits)
    roles = []
    problems = []
    for declaration, origin in declarations.values():
        if declaration["mutability"] == "mutable":
            problems.append(
                Problem(
                    tree.location(declaration),
                    f"{name}: {declaration['name']} is a storage variable; a role is a constant or an immutable",
                )
            )
            continue
        try:
            value, given_by = contract.declared(declaration)
        except _Unresolved as unresolved:
            problems.append(Problem(tree.location(declaration), f"{name}: {declaration['name']} {unresolved}"))
            continue
        roles.append(_Role(declaration["name"], f"{origin}, given by {given_by}" if given_by else origin, value))
    problems.extend(
        Problem(tree.location(bit), f"{name}: {tree.text(bit)} is used without a role name") for bit in unnamed_bits
    )
    return roles, problems


def _problem(name: str, headline: str, roles: Iterable[_Role]) -> str:
    """A problem of the roles of the contract `name`: `headline`, then a line for each of `roles`, by value and then by
    name."""
    lines = [
        f"  {role.name}: {_shown(role.value)}, {role.origin}"
        for role in sorted(roles, key=lambda role: (role.value, role.name))
    ]
    return "\n".join([f"{name}: {headline}", *lines])


def _bit_problems(contract: str, roles: list[_Role]) -> list[str]:
    """The problems of the values of the roles of the contract named `contract`: a role that is not one bit, one role on
    two bits, two roles on one."""
    problems = []
    by_role: dict[str, list[_Role]] = {}
    for role in roles:
        by_role.setdefault(role.role, []).append(role)
    for name, declared in by_role.items():
        values = sorted({role.value for role in declared})
        for value in values:
            if not _is_one_bit(value):
                problems.append(
                    _problem(
                        contract,
                        f"{name} is {value:#b}, not one bit",
                        [role for role in declared if role.value == value],
                    )
                )
        if len(values) > 1:
            problems.append(_problem(contract, f"{name} has {_listed(_shown(value) for value in values)}", declared))
    by_bit: dict[int, dict[str, list[_Role]]] = {}
    for role in roles:
        if _is_one_bit(role.value):
            by_bit.setdefault(role.value, {}).setdefault(role.role, []).append(role)
    for value, names in sorted(by_bit.items()):
        if len(names) > 1:
            shared = [role for declared in names.values() for role in declared]
            problems.append(_problem(contract, f"{_listed(sorted(names))} share {_shown(value)}", shared))
    return problems


def _bits(roles: list[_Role]) -> dict[str, set[int]]:
    """Each role's one-bit values, by the role's name."""
    bits: dict[str, set[int]] = {}
    for role in roles:
        if _is_one_bit(role.value):
            bits.setdefault(role.role, set()).add(role.value)
    return bits


def _version_problems(
    label: str,
    roles: Mapping[str, list[_Role]],
    labels: Mapping[str, list[str]],
    predecessors: Mapping[str, str],
    scope: str,
) -> list[str]:
    """The problems of `label`'s roles against those of its predecessors, which `predecessors` names, each said of the
    contract by its name. `roles` gives each concrete contract's roles, and `labels` each concrete contract's label by
    its name."""
    name = label.rsplit(":", 1)[1]
    problems = []
    earlier: list[str] = []
    current = name
    while current in predecessors:
        current = predecessors[current]
        if current == name or current in earlier:
            problems.append(f"{name}: its predecessors return to {current}: {', '.join([name, *earlier, current])}")
            break
        earlier.append(current)
    own = _bits(roles[label])
    compared = []
    for predecessor in earlier:
        matches = labels.get(predecessor, [])
        if len(matches) != 1:
            problems.append(
                f"{name}: its predecessor {predecessor} matches {len(matches)} concrete contracts in {scope}; the "
                "check needs one"
            )
            continue
        theirs = _bits(roles[matches[0]])
        for role, bits in own.items():
            if role in theirs and theirs[role] != bits:
                problems.append(
                    f"{name}: {role} is {_listed(_shown(bit) for bit in sorted(bits))}; {predecessor} has it at "
                    f"{_listed(_shown(bit) for bit in sorted(theirs[role]))}"
                )
            for bit in sorted(bits):
                holders = sorted(other for other, their_bits in theirs.items() if bit in their_bits)
                if holders and role not in holders:
                    problems.append(f"{name}: {role} takes {_shown(bit)}, which {predecessor} gives {_listed(holders)}")
        compared.append(predecessor)
    if own and compared and not problems:
        LOGGER.log(log.INFO1, f"{label}: its roles keep the bits of {_listed(compared)}")
    return problems


def check(build_infos: list[dict[str, Any]], predecessors: Mapping[str, str], scope: str) -> Check:
    """The check of each concrete contract in `build_infos` whose source path starts with `scope`, with each contract's
    predecessor by name from `predecessors`. A contract that passes is said at INFO1, by its label,
    `<source>:<Name>`."""
    read: dict[str, tuple[_Tree, Node]] = {}
    for build_info in build_infos:
        tree = _Tree(build_info)
        for node in tree.nodes.values():
            if node["nodeType"] != "ContractDefinition" or node["contractKind"] != "contract" or node["abstract"]:
                continue
            label = f"{tree.nodes[node['scope']]['absolutePath']}:{node['name']}"
            if label.startswith(scope):
                read.setdefault(label, (tree, node))
    roles: dict[str, list[_Role]] = {}
    problems: list[Problem] = []
    for label, (tree, node) in sorted(read.items()):
        roles[label], found = _read(tree, node)
        found.extend(Problem(tree.location(node), text) for text in _bit_problems(node["name"], roles[label]))
        if roles[label] and not found:
            named = sorted({(role.value, role.role) for role in roles[label]})
            LOGGER.log(
                log.INFO1,
                f"{label}: each role has a bit of its own: {', '.join(f'{name} {_shown(value)}' for value, name in named)}",
            )
        problems.extend(found)
    labels: dict[str, list[str]] = {}
    for label in roles:
        labels.setdefault(label.rsplit(":", 1)[1], []).append(label)
    for label, (tree, node) in sorted(read.items()):
        problems.extend(
            Problem(tree.location(node), text) for text in _version_problems(label, roles, labels, predecessors, scope)
        )
    return Check(
        name=f"no two roles in a contract in {scope} share a bit, and each keeps its bit in later versions",
        problems=problems,
        id=CheckId.ROLE_BITS,
    )


@log.entry_point
def main(argv: list[str] | None = None) -> int:
    """Run the check on a build-info folder, with the predecessors an upgrades-core report and the build's bao links
    name, and report it with the directives of the folder it runs in read."""
    parser = argparse.ArgumentParser(
        prog="role-bits",
        description="Check that no two roles in a contract share a bit, and that each keeps its bit in later versions.",
    )
    parser.add_argument("build_info_dir", help="the build-info folder of a build with syntax trees, such as validate's")
    parser.add_argument("report", type=Path, help="the output of OpenZeppelin upgrades-core validate on that build")
    parser.add_argument("--scope", required=True, help="check only the contracts whose path starts with this")
    args = parser.parse_args(argv)
    build_infos = storage_successor.compiled_build_infos(args.build_info_dir)
    bao_links = dict(storage_successor.links(build_infos))
    report(
        exempt([check(build_infos, upgrade_references.predecessors(args.report, bao_links), args.scope)], Path.cwd())
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
