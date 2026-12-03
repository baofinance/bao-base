"""The changes a check read between its two points, written for approval and compared with the file a reviewer
approved.

The approved file is tab-separated, in three sections, each opened by its word on a line of its own: `names`, a name
and an address a line; `state`, a change a line: a contract, a reading, its value at the reference point and its value
at the point checked, `(absent)` at a point the reading has no value at, a blank line between one contract's changes
and the next's; `execution`, a transfer, a role update or an ether movement a line. A reading with the same value at
both points is not written. Every address in the state and the
execution is written as its name. `#` starts a note, on a line of its own or after a line's last field (a tab, then
`#`); notes take no part in the comparison.

With no approved file, one is written with its three sections and nothing in them: nothing is approved until a
reviewer approves it. On a difference the received text is left beside the approved file, `<name>.received.<extension>`
beside `<name>.approved.<extension>`, as approval testing names the two, for a reviewer to compare in a diff tool.
"""

from __future__ import annotations

import difflib
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from itertools import groupby
from pathlib import Path

SECTIONS = ("names", "state", "execution")

# The approved file of a check nothing is approved for yet: its sections, empty
EMPTY = "".join(f"{section}\n" for section in SECTIONS)

# A change's value at a point the reading has no value at: a view a paused proxy does not answer, a field only one
# point's layout names
ABSENT = "(absent)"

# An address: 0x and 40 hex digits, no hex digit either side, so a 32-byte word is not read as one
ADDRESS = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# The name proposed for the zero address: a burn's receiver, a mint's sender, a field not set
ZERO = {"0x" + "0" * 40: "zero"}

# Values so many settings share that naming one setting would mislead
TRIVIAL_VALUES = frozenset({"0", "1", "true", "false", "1000000000000000000"})

NOTE = "\t#"


@dataclass(frozen=True)
class Readings:
    """What a check read: `before` and `after`, a contract, a reading and its value a line, tab-separated, at the
    reference point and at the point checked; `execution`, a kind and its fields a line. Addresses are as read."""

    before: list[str]
    after: list[str]
    execution: list[str]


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
    """The line a received line takes its notes from: a section's word; a name; a state line's contract and
    reading; an execution line whole."""
    if line.content in SECTIONS:
        return ("section", line.content)
    if line.section == "names":
        return ("names", line.content.split("\t")[0])
    if line.section == "state":
        return ("state", "\t".join(line.content.split("\t")[:2]))
    return (line.section or "", line.content)


def _values(readings: list[str]) -> dict[str, str]:
    """Each reading's value, by its contract and reading."""
    return {"\t".join(fields[:2]): fields[2] for fields in (line.split("\t", 2) for line in readings)}


def render(
    readings: Readings,
    approved: str | None = None,
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
    suggestions: Mapping[str, str] | None = None,
) -> str:
    """The received text of `readings`: the approved file's names, then a proposed name for each address they lack
    in the changes and the execution (its name in `proposals`, `zero` for the zero address, otherwise `address-` and
    its first four hex digits; `-2`, `-3` after a name already taken); each reading whose value differs between the two
    points, in the order of its contract and reading as read, and the execution, with every address named, each whole
    number in `placeholders` written as its placeholder in a value at the point checked, in decimal or as a 32-byte
    word; each line with the notes `approved` holds for it, or, for a change it holds none for, the config's name
    `suggestions` gives it (keyed by the contract and reading as read)."""
    approved_lines, end_notes = _parse(approved or "")
    notes = {_key(line): line for line in approved_lines}
    names = [line for line in approved_lines if line.section == "names" and line.content != "names"]
    name_of = {line.content.split("\t")[1].lower(): line.content.split("\t")[0] for line in names}
    used = set(name_of.values())
    proposed = {address.lower(): name for address, name in {**ZERO, **(proposals or {})}.items()}

    was, now = _values(readings.before), _values(readings.after)
    changes = [
        (key, was.get(key, ABSENT), now.get(key, ABSENT))
        for key in sorted(was.keys() | now.keys())
        if was.get(key) != now.get(key)
    ]

    added: list[tuple[str, str]] = []
    for line in [*("\t".join(change) for change in changes), *readings.execution]:
        for address in ADDRESS.findall(line):
            if address.lower() in name_of:
                continue
            base = proposed.get(address.lower(), f"address-{address[2:6].lower()}")
            name, suffix = base, 1
            while name in used:
                suffix += 1
                name = f"{base}-{suffix}"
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

    out: list[str] = []

    def emit(key: tuple[str, str], content: str, suggestion: str = "") -> None:
        held = notes.get(key)
        if held is not None and (held.notes or held.trailing):
            out.extend(held.notes)
            out.append(f"{content}\t{held.trailing}" if held.trailing else content)
            return
        out.append(f"{content}\t# = {suggestion}" if suggestion else content)

    emit(("section", "names"), "names")
    for line in names:
        emit(_key(line), line.content)
    out.extend(f"{name}\t{address}\t# proposed" for name, address in added)
    emit(("section", "state"), "state")
    for index, (_contract, contracts_changes) in enumerate(groupby(changes, lambda change: change[0].split("\t")[0])):
        if index:
            out.append("")
        for key, before, after in contracts_changes:
            emit(
                ("state", named(key)),
                f"{named(key)}\t{named(before)}\t{placed(named(after))}",
                (suggestions or {}).get(key, ""),
            )
    emit(("section", "execution"), "execution")
    for line in readings.execution:
        emit(("execution", named(line)), named(line))
    out.extend(end_notes)
    return "".join(f"{line}\n" for line in out)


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
    name or an address mapped twice; a state line that is not a change; an address in the state or the execution."""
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
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
) -> None:
    """Compare the received text of `readings` (`render`) with `approved`, notes and blank lines ignored, first
    writing `approved` with nothing approved when it does not exist. Raises ApprovedFileRefused when `approved` has a
    problem, before its names and notes are read, and NotApproved on a difference, the received file then left beside
    it; on a match, a received file an earlier run left is removed."""
    if ".approved." not in approved.name:
        raise ValueError(f"{approved}: an approved file is named <name>.approved.<extension>")
    if not approved.exists():
        approved.write_text(EMPTY)
    held = approved.read_text()
    found = problems(held)
    if found:
        raise ApprovedFileRefused(approved, found)
    text = render(readings, held, proposals, placeholders)
    received = received_path(approved)
    if [line.content for line in _parse(held)[0]] == [line.content for line in _parse(text)[0]]:
        received.unlink(missing_ok=True)
        return
    received.write_text(text)
    lines = (held.splitlines(keepends=True), text.splitlines(keepends=True))
    raise NotApproved(received, "".join(difflib.unified_diff(*lines, str(approved), str(received))))
