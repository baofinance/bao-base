"""The changes a check read between its two points, written for approval and compared with the file a reviewer
approved.

The approved file is tab-separated, in four sections, each opened by its word on a line of its own, a blank line before
each but the first: `names`, a name and an address a line; `rules`, a rule a line: a pattern for a change's contract,
reading, value before and value after, each a Python regular expression that must match the whole field as the state
section writes it, then the number of changes the rule takes; `state`, a change a line: a contract, a reading, its
value at the reference point and its value at the point checked, `(absent)` at a point the reading has no value at, a
blank line between one contract's changes and the next's, a view's revert as its error and arguments where the build
has the error; `execution`, a transfer, a role update or an ether movement a line. A reading with the same value at
both points is not written. A change the first matching rule takes is not written in the state: the rule is written
with the number of changes it took, so a change more or fewer differs from the approved count, and the changes it took
are listed apart. Every address in the rules, the state and the execution is written as its name. `#` starts a note,
on a line of its own or after a line's last field (a tab, then `#`); notes and blank lines take no part in the
comparison. Each section's word is followed by a note of what its lines' fields hold, the execution's by the kinds of
its lines, written afresh each run.

With no approved file, one is written with its four sections and nothing in them: nothing is approved until a
reviewer approves it. On a difference the received text is left beside the approved file, `<name>.received.<extension>`
beside `<name>.approved.<extension>`, as approval testing names the two, for a reviewer to compare in a diff tool.
"""

from __future__ import annotations

import difflib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

from Crypto.Hash import keccak

SECTIONS = ("names", "rules", "state", "execution")

# What the fields of each section's lines hold, written after the section's word; the execution's are its kinds'
FIELDS = {
    "names": "name, address",
    "rules": "contract, reading, value before, value after, each a regular expression matching the whole field; "
    "changes taken",
    "state": "contract, reading, value before, value after",
}

# The approved file of a check nothing is approved for yet: its sections, empty, a blank line before each but the first
EMPTY = "\n\n".join(SECTIONS) + "\n"

# A change's value at a point the reading has no value at: a view a paused proxy does not answer, a field only one
# point's layout names
ABSENT = "(absent)"

# An address: 0x and 40 hex digits, no hex digit either side, so a 32-byte word is not read as one
ADDRESS = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# The name proposed for the zero address, Solidity's own: a burn's receiver, a mint's sender, a field not set
ZERO = {"0x" + "0" * 40: "address(0)"}

# A view's revert as a reading writes it: its selector, then its arguments' words, in hex
REVERT = re.compile(r"reverted 0x([0-9a-fA-F]{8})([0-9a-fA-F]*)")

# An argument type ABI-encoded in one word in place: an address, a bool, a whole number, signed or not, fixed bytes
STATIC = re.compile(r"address|bool|u?int\d*|bytes\d+")

# An error of the build, by its selector (`0x` and 8 hex digits): its name and its arguments' types
Errors = Mapping[str, tuple[str, tuple[str, ...]]]

# Values so many settings share that naming one setting would mislead
TRIVIAL_VALUES = frozenset({"0", "1", "true", "false", "1000000000000000000"})

NOTE = "\t#"


@dataclass(frozen=True)
class Readings:
    """What a check read: `before` and `after`, a contract, a reading and its value a line, tab-separated, at the
    reference point and at the point checked; `execution`, a kind and its fields a line; `kinds`, each kind of
    execution line to what its fields hold. Addresses are as read."""

    before: list[str]
    after: list[str]
    execution: list[str]
    kinds: Mapping[str, str]


@dataclass(frozen=True)
class Received:
    """What `render` writes of a check's readings: `text`, compared with the approved file, and `ruled`, the changes
    the approved file's rules took, each rule with its count followed by its changes, a blank line between rules."""

    text: str
    ruled: str


@dataclass
class _Line:
    """A line of an approved file: its section, its content without its note, the notes on the lines before it and
    the note after its last field."""

    number: int
    section: str | None
    content: str
    notes: list[str] = field(default_factory=list)
    trailing: str = ""


def _parse(text: str) -> tuple[list[_Line], list[str]]:
    """The content lines of `text`, each with its notes, and the notes after the last of them."""
    lines: list[_Line] = []
    pending: list[str] = []
    section = None
    for number, raw in enumerate(text.splitlines(), start=1):
        if not raw.strip():
            continue
        if raw.lstrip().startswith("#"):
            pending.append(raw)
            continue
        content, separator, note = raw.partition(NOTE)
        if content in SECTIONS:
            section = content
        lines.append(_Line(number, section, content, pending, "#" + note if separator else ""))
        pending = []
    return lines, pending


def _key(line: _Line) -> tuple[str, str]:
    """The line a received line takes its notes from: a section's word; a name; a rule's patterns; a state line's
    contract and reading; an execution line whole."""
    if line.content in SECTIONS:
        return ("section", line.content)
    if line.section == "names":
        return ("names", line.content.split("\t")[0])
    if line.section == "rules":
        return ("rules", "\t".join(line.content.split("\t")[:4]))
    if line.section == "state":
        return ("state", "\t".join(line.content.split("\t")[:2]))
    return (line.section or "", line.content)


def _values(readings: list[str]) -> dict[str, str]:
    """Each reading's value, by its contract and reading."""
    return {"\t".join(fields[:2]): fields[2] for fields in (line.split("\t", 2) for line in readings)}


def _canonical(argument: Mapping) -> str:
    """An ABI argument's type as a signature writes it: a tuple as its components' types in brackets, its array
    suffix after."""
    kind = argument["type"]
    if kind.startswith("tuple"):
        return "(" + ",".join(_canonical(component) for component in argument["components"]) + ")" + kind[5:]
    return kind


def build_errors(artifacts: Path) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Each error of the build's artifacts in `artifacts`, forge's out folder (`<source>.sol/<contract>.json`), by its
    selector: its name and its arguments' types."""
    errors: dict[str, tuple[str, tuple[str, ...]]] = {}
    for artifact in sorted(artifacts.glob("*.sol/*.json")):
        for entry in json.loads(artifact.read_text()).get("abi", []):
            if entry["type"] == "error":
                types = tuple(_canonical(argument) for argument in entry["inputs"])
                signature = f"{entry['name']}({','.join(types)})".encode()
                errors["0x" + keccak.new(digest_bits=256, data=signature).hexdigest()[:8]] = (entry["name"], types)
    return errors


def _argument(kind: str, word: str) -> str:
    """The value of the static argument type `kind` that the ABI word `word` (64 hex digits) encodes."""
    number = int(word, 16)
    if kind == "address":
        return "0x" + word[24:]
    if kind == "bool":
        return "true" if number else "false"
    if kind.startswith("int"):
        return str(number - (1 << 256) if number >> 255 else number)
    if kind.startswith("bytes"):
        return "0x" + word[: 2 * int(kind[5:])]
    return str(number)


def _decoded(value: str, errors: Errors) -> str:
    """`value` with a revert written as the error `errors` has for its selector, each argument decoded, where every
    argument is static and the data holds a word for each; otherwise as read."""
    revert = REVERT.fullmatch(value)
    if revert is None:
        return value
    selector, data = revert.groups()
    error = errors.get("0x" + selector.lower())
    if error is None:
        return value
    name, types = error
    if len(data) != 64 * len(types) or not all(STATIC.fullmatch(kind) for kind in types):
        return value
    arguments = ", ".join(_argument(kind, data[64 * i : 64 * (i + 1)]) for i, kind in enumerate(types))
    return f"reverted {name}({arguments})"


def render(
    readings: Readings,
    approved: str | None = None,
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
    suggestions: Mapping[str, str] | None = None,
    errors: Errors | None = None,
) -> Received:
    """The received text of `readings`: the approved file's names, then a proposed name for each address they lack
    in the changes and the execution (its name in `proposals`, `-2`, `-3` after it while that name is taken;
    `address(0)` for the zero address; otherwise `address(` and its first four hex digits `)`, a digit more while that
    name is taken); the approved file's rules; each reading whose value differs between the two
    points, in the order of its contract and reading as read, and the execution, with every address named, each whole
    number in `placeholders` written as its placeholder in a value at the point checked, in decimal or as a 32-byte
    word; each revert as the error `errors` has for it (`_decoded`); each line with the notes `approved` holds for it,
    or, for a change it holds none for, the config's name `suggestions` gives it (keyed by the contract and reading as
    read). A change so written is taken by the first rule whose four patterns each match its field in full, and left
    out of the state; each rule is written with the number of changes it took, which `ruled` lists. Each section's
    word is followed by what its lines' fields hold (`FIELDS`, the execution's from `readings.kinds`), whatever note the
    approved file holds after it; a section with nothing to describe has its word alone."""
    approved_lines, end_notes = _parse(approved or "")
    notes = {_key(line): line for line in approved_lines}
    names = [line for line in approved_lines if line.section == "names" and line.content != "names"]
    name_of = {line.content.split("\t")[1].lower(): line.content.split("\t")[0] for line in names}
    used = set(name_of.values())
    proposed = {address.lower(): name for address, name in {**ZERO, **(proposals or {})}.items()}

    was, now = _values(readings.before), _values(readings.after)
    changes = [
        (key, _decoded(was.get(key, ABSENT), errors or {}), _decoded(now.get(key, ABSENT), errors or {}))
        for key in sorted(was.keys() | now.keys())
        if was.get(key) != now.get(key)
    ]

    added: list[tuple[str, str]] = []
    for line in [*("\t".join(change) for change in changes), *readings.execution]:
        for address in ADDRESS.findall(line):
            if address.lower() in name_of:
                continue
            if address.lower() in proposed:
                base = proposed[address.lower()]
                name, suffix = base, 1
                while name in used:
                    suffix += 1
                    name = f"{base}-{suffix}"
            else:
                name = next(
                    shortened
                    for digits in range(4, 41)
                    if (shortened := f"address({address[2 : 2 + digits].lower()})") not in used
                )
            name_of[address.lower()] = name
            used.add(name)
            added.append((name, address))

    def named(text: str) -> str:
        return ADDRESS.sub(lambda match: name_of[match.group(0).lower()], text)

    def placed(value: str) -> str:
        for number, placeholder in (placeholders or {}).items():
            for form in (number, f"0x{int(number):064x}"):
                value = re.sub(
                    rf"(?<![0-9A-Za-z]){re.escape(form)}(?![0-9A-Za-z])", placeholder, value, flags=re.IGNORECASE
                )
        return value

    rules = [line for line in approved_lines if line.section == "rules" and line.content != "rules"]
    patterns = [[re.compile(pattern) for pattern in line.content.split("\t")[:4]] for line in rules]
    taken: list[list[str]] = [[] for _ in rules]
    kept: list[tuple[str, tuple[str, ...]]] = []
    for key, before, after in changes:
        fields = (*named(key).split("\t", 1), named(before), placed(named(after)))
        rule = next(
            (
                index
                for index, matchers in enumerate(patterns)
                if all(matcher.fullmatch(value) for matcher, value in zip(matchers, fields))
            ),
            None,
        )
        if rule is None:
            kept.append((key, fields))
        else:
            taken[rule].append("\t".join(fields))
    counted = ["\t".join([*line.content.split("\t")[:4], str(len(took))]) for line, took in zip(rules, taken)]

    out: list[str] = []

    def emit(key: tuple[str, str], content: str, suggestion: str = "") -> None:
        held = notes.get(key)
        if held is not None and (held.notes or held.trailing):
            out.extend(held.notes)
            out.append(f"{content}\t{held.trailing}" if held.trailing else content)
            return
        out.append(f"{content}\t# = {suggestion}" if suggestion else content)

    described = {**FIELDS, "execution": "; ".join(f"{kind}, {fields}" for kind, fields in readings.kinds.items())}

    def heading(word: str) -> None:
        if word != SECTIONS[0]:
            out.append("")
        held = notes.get(("section", word))
        out.extend(held.notes if held is not None else [])
        out.append(f"{word}\t# {described[word]}" if described[word] else word)

    heading("names")
    for line in names:
        emit(_key(line), line.content)
    out.extend(f"{name}\t{address}\t# proposed" for name, address in added)
    heading("rules")
    for line, content in zip(rules, counted):
        emit(_key(line), content)
    heading("state")
    for index, (_contract, contracts_changes) in enumerate(groupby(kept, lambda change: change[0].split("\t")[0])):
        if index:
            out.append("")
        for key, fields in contracts_changes:
            emit(("state", "\t".join(fields[:2])), "\t".join(fields), (suggestions or {}).get(key, ""))
    heading("execution")
    for line in readings.execution:
        emit(("execution", named(line)), named(line))
    out.extend(end_notes)

    listing: list[str] = []
    for index, (content, took) in enumerate(zip(counted, taken)):
        if index:
            listing.append("")
        listing.append(content)
        listing.extend(took)
    return Received("".join(f"{line}\n" for line in out), "".join(f"{line}\n" for line in listing))


def suggestions(before: list[str], after: list[str], config: Mapping[str, str]) -> dict[str, str]:
    """For each state line of `after` whose value differs from its value in `before` and is one `config` names (a
    value to its setting's name), the line's contract and reading to that name; a value in `TRIVIAL_VALUES` gets
    none."""
    was = {key: value for key, _, value in (line.rpartition("\t") for line in before)}
    found: dict[str, str] = {}
    for line in after:
        key, _, value = line.rpartition("\t")
        if key in was and was[key] != value and value in config and value not in TRIVIAL_VALUES:
            found[key] = config[value]
    return found


def problems(approved: str) -> list[str]:
    """What makes `approved` no approved file: a section missing; a names line that is not a name and an address; a
    name or an address mapped twice; a rule line that is not four patterns and a count, or whose pattern is no regular
    expression; a state line that is not a change; an address in the rules, the state or the execution."""
    lines, _ = _parse(approved)
    found: list[str] = []
    for section in SECTIONS:
        if not any(line.content == section for line in lines):
            found.append(f"no `{section}` section")
    first_name: dict[str, int] = {}
    first_address: dict[str, int] = {}
    for line in lines:
        if line.content in SECTIONS:
            continue
        if line.section == "names":
            fields = line.content.split("\t")
            if len(fields) != 2 or not ADDRESS.fullmatch(fields[1]):
                found.append(f"line {line.number} is not a name and an address")
                continue
            name, address = fields
            if name in first_name:
                found.append(f"line {line.number} names {name} again, which line {first_name[name]} names")
            else:
                first_name[name] = line.number
            first = first_address.setdefault(address.lower(), line.number)
            if first != line.number:
                found.append(f"line {line.number} maps {address} again, which line {first} maps")
            continue
        if line.section == "rules":
            fields = line.content.split("\t")
            if len(fields) != 5 or not re.fullmatch("[0-9]+", fields[4]):
                found.append(
                    f"line {line.number} is not a rule: a pattern for the contract, the reading, the value before and"
                    " the value after, then a count"
                )
            else:
                for pattern in fields[:4]:
                    try:
                        re.compile(pattern)
                    except re.error as error:
                        found.append(f"line {line.number}: `{pattern}` is not a regular expression: {error}")
        if line.section == "state" and len(line.content.split("\t")) != 4:
            found.append(f"line {line.number} is not a contract, a reading, its value before and its value after")
        for address in ADDRESS.findall(line.content):
            found.append(
                f"line {line.number} holds the address {address}: an approved file writes each address as its name"
            )
    return found


class ApprovedFileRefused(Exception):
    """An approved file `problems` finds fault with."""

    def __init__(self, approved: Path, found: list[str]) -> None:
        super().__init__(f"{approved}: " + "; ".join(found))
        self.approved = approved
        self.found = found


class NotApproved(Exception):
    """A received text that differs from its approved file: the received file left beside it, and the unified diff of
    the approved file and the received text."""

    def __init__(self, received: Path, diff: str) -> None:
        super().__init__(f"{received}: not as approved")
        self.received = received
        self.diff = diff


def received_path(approved: Path) -> Path:
    """The received file beside the approved file `approved`: its name with `.approved.` as `.received.`."""
    return approved.with_name(approved.name.replace(".approved.", ".received.", 1))


def verify_check(
    readings: Readings,
    approved: Path,
    ruled: Path,
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
    errors: Errors | None = None,
) -> None:
    """Compare the received text of `readings` (`render`) with `approved`, notes and blank lines ignored, first
    writing `approved` with nothing approved when it does not exist, and writing the changes its rules took to `ruled`.
    Raises ApprovedFileRefused when `approved` has a problem, before its names and notes are read, and NotApproved on a
    difference, the received file then left beside it; on a match, a received file an earlier run left is removed."""
    if ".approved." not in approved.name:
        raise ValueError(f"{approved}: an approved file is named <name>.approved.<extension>")
    if not approved.exists():
        approved.write_text(EMPTY)
    held = approved.read_text()
    found = problems(held)
    if found:
        raise ApprovedFileRefused(approved, found)
    rendered = render(readings, held, proposals, placeholders, errors=errors)
    ruled.write_text(rendered.ruled)
    text = rendered.text
    received = received_path(approved)
    if [line.content for line in _parse(held)[0]] == [line.content for line in _parse(text)[0]]:
        received.unlink(missing_ok=True)
        return
    received.write_text(text)
    lines = (held.splitlines(keepends=True), text.splitlines(keepends=True))
    raise NotApproved(received, "".join(difflib.unified_diff(*lines, str(approved), str(received))))
