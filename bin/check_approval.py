"""A check's state after a batch, written for approval and compared with the file a reviewer approved.

The approved file is tab-separated, in three sections, each opened by its word on a line of its own: `names`, a name
and an address a line; `state`, a contract, a reading and its value a line; `execution`, a transfer, a role update
or an ether movement a line. Every address in the state and the execution is written as its name. `#` starts a note,
on a line of its own or after a line's last field (a tab, then `#`); notes take no part in the comparison.

ApprovalTests compares the received text with the approved file (`Options.with_comparator`) and, on a difference,
leaves the received file beside it and reports through its reporter.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from approvaltests import verify
from approvaltests.core.comparator import Comparator
from approvaltests.core.namer import Namer
from approvaltests.core.options import Options
from approvaltests.core.reporter import Reporter

SECTIONS = ("names", "state", "execution")

# An address: 0x and 40 hex digits, no hex digit either side, so a 32-byte word is not read as one
ADDRESS = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# Values so many settings share that naming one setting would mislead
TRIVIAL_VALUES = frozenset({"0", "1", "true", "false", "1000000000000000000"})

NOTE = "\t#"


@dataclass(frozen=True)
class Readings:
    """What a check read: `state`, a contract, a reading and its value a line, tab-separated; `execution`, a kind and
    its fields a line. Addresses are as read."""

    state: list[str]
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


def render(
    readings: Readings,
    approved: str | None = None,
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
    suggestions: Mapping[str, str] | None = None,
) -> str:
    """The received text of `readings`: the approved file's names, then a proposed name for each address they lack
    (its name in `proposals`, otherwise `address-<n>`); the state and the execution with every address named, each
    value in `placeholders` written as its placeholder in a state line's value; each line with the notes `approved`
    holds for it, or, for a state line it holds none for, the config's name `suggestions` gives it (keyed by the
    contract and reading as read)."""
    approved_lines, end_notes = _parse(approved or "")
    notes = {_key(line): line for line in approved_lines}
    names = [line for line in approved_lines if line.section == "names" and line.content != "names"]
    name_of = {line.content.split("\t")[1].lower(): line.content.split("\t")[0] for line in names}
    used = set(name_of.values())
    proposed = {address.lower(): name for address, name in (proposals or {}).items()}

    added: list[tuple[str, str]] = []
    counter = 0
    for line in [*readings.state, *readings.execution]:
        for address in ADDRESS.findall(line):
            if address.lower() in name_of:
                continue
            name = proposed.get(address.lower())
            if name is None or name in used:
                base = name
                suffix = 1
                while name is None or name in used:
                    if base is None:
                        counter += 1
                        name = f"address-{counter}"
                    else:
                        suffix += 1
                        name = f"{base}-{suffix}"
            name_of[address.lower()] = name
            used.add(name)
            added.append((name, address))

    def named(text: str) -> str:
        return ADDRESS.sub(lambda match: name_of[match.group(0).lower()], text)

    def placed(value: str) -> str:
        for value_text, placeholder in (placeholders or {}).items():
            value = re.sub(rf"(?<![0-9A-Za-z]){re.escape(value_text)}(?![0-9A-Za-z])", placeholder, value)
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
    for line in readings.state:
        contract, reading, value = line.split("\t", 2)
        key = f"{named(contract)}\t{named(reading)}"
        emit(("state", key), f"{key}\t{placed(named(value))}", (suggestions or {}).get(f"{contract}\t{reading}", ""))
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
    name or an address mapped twice; an address in the state or the execution."""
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
        for address in ADDRESS.findall(line.content):
            found.append(
                f"line {line.number} holds the address {address}: an approved file writes each address as its name"
            )
    return found


class NotesIgnored(Comparator):
    """The received and the approved files hold the same lines once notes and blank lines are left out."""

    def compare(self, received_path: str, approved_path: str) -> bool:
        received, approved = Path(received_path), Path(approved_path)
        if not (received.is_file() and approved.is_file()):
            return False
        lines = [[line.content for line in _parse(path.read_text())[0]] for path in (received, approved)]
        return lines[0] == lines[1]


class _Beside(Namer):
    """The approved file, `<name>.approved.<extension>`, and the received file beside it,
    `<name>.received.<extension>`."""

    def __init__(self, approved: Path) -> None:
        if ".approved." not in approved.name:
            raise ValueError(f"{approved}: an approved file is named <name>.approved.<extension>")
        self.approved = approved

    def get_approved_file(self, extension_with_dot: str) -> str:
        return str(self.approved)

    def get_received_file(self, extension_with_dot: str) -> str:
        return str(self.approved.with_name(self.approved.name.replace(".approved.", ".received.", 1)))


class ApprovedFileRefused(Exception):
    """An approved file `problems` finds fault with."""

    def __init__(self, approved: Path, found: list[str]) -> None:
        super().__init__(f"{approved}: " + "; ".join(found))
        self.approved = approved
        self.found = found


def verify_check(text: str, approved: Path, seed: str, reporter: Reporter | None = None) -> None:
    """Compare the received `text` with `approved`, notes ignored, first writing `seed` there when it does not exist.
    Raises ApprovedFileRefused when `approved` has a problem, and ApprovalTests' ApprovalException on a difference,
    leaving the received file beside it."""
    if not approved.exists():
        approved.write_text(seed)
    found = problems(approved.read_text())
    if found:
        raise ApprovedFileRefused(approved, found)
    options = Options().with_comparator(NotesIgnored()).with_namer(_Beside(approved))
    if reporter is not None:
        options = options.with_reporter(reporter)
    verify(text, options=options)
