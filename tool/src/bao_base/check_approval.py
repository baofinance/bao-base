"""The changes a check read between its two points, written for approval and compared with the file a reviewer
approved.

The approved file is TOML: a section each for the names, the rules, the state and each kind of execution line the check
reads, in that order, each an array opened by `<word> = [` and closed by `]`, an entry a line, a blank line before each
section but the first. Every entry is a row of values, its columns named in the note after its section's opening line.
`names`: a name and its address, `['minter', '0x…']`. `rules`: a rule, `['<contract>', '<reading>', '<before>',
'<after>', 2]`, a pattern for a change's contract, reading, value before and value after, each a Python regular
expression that must match the whole field as the state section writes it, then the number of changes the rule takes.
The four are one regular expression over the four fields, so a pattern can refer to a group an earlier one captures,
`\\1` or `(?P=name)`: `['BTC::(.*)::minter', '…', 'Minter_v3\\(BTC::\\1::minter\\)', …]` takes each minter's own
upgrade, not one to another market's implementation.
`state`: a change, its contract, its reading, its value at the reference point and its value at the point checked,
`(absent)` at a point the reading has no value at, a blank line between one contract's changes and the next's, a view's
revert as its error and arguments where the build has the error. A view's answer the listing reads raw, a struct or an
array, is written a change a field where it decodes as the view's outputs in the build, each field named by its path
after the reading, `config().redeem.ratios[0]`, a dynamic array by its `.length` and its elements; an answer that does
not decode is written as read. Then a section for each kind of execution line, a
line its fields: a batch's check reads `transfers`, `roles` and `ether`; a deploy's check reads none. A reading with the
same value at both points is not written. A change the first matching rule takes is not written in the state: the rule
is written with the number of changes it took, so a change more or fewer differs from the approved count, and the
changes it took are listed apart, tab-separated. Every address in the rules, the state and the execution is written as
its name. A whole number of 10,000 or more in a value is written as forge and cast print it, its digits then its short
form, `8711264274495421 [8.711e15]`; the short form alone where it holds every figure, `1e18`.

A value is written in single quotes, TOML's literal string, which takes a backslash as written; a value holding a single
quote or a control character in double quotes, escaped. Each entry ends with a comma, so a line copied whole is a whole
entry. `#` starts a note, on a line of its own or after an entry or a `]`. The comparison reads the entries' values:
notes, blank lines, spacing and the kind of quote take no part. Each section's opening line is followed by a note of
what its entries' fields hold, written afresh each run.

On a difference the received text is left beside the approved file, `<name>.received.<extension>` beside
`<name>.approved.<extension>`, as approval testing names the two, for a reviewer to compare in a diff tool. With no
approved file the comparison fails, even when the check read no change, as approval testing fails a missing approved
file: the received text is left where the approved file goes, for a reviewer to approve by moving it to the approved
file's name. Its rules section then proposes a rule, noted `# proposed`, for each set of changes that differ in one
place only (`render`), which the reviewer keeps, edits or deletes; against an approved file nothing is proposed. Nothing
here writes an approved file.

A state line's text copied into a rule is read as a regular expression, where brackets group, so `fee()` matches `fee`
alone. A difference therefore names each rule that takes no change and takes some once its fields are escaped, with the
fields to write so.
"""

from __future__ import annotations

import difflib
import json
import re
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from itertools import groupby, product
from pathlib import Path
from typing import Any

import eth_abi.abi
from Crypto.Hash import keccak
from eth_abi.exceptions import DecodingError

from bao_base import deployment_snap
from bao_base.checks import Location, Problem, unreadable

# The sections of every approved file, before those of the execution's kinds
SECTIONS = ("names", "rules", "state")

# A rule's patterns, one for each field of a change, in the state's order; the number of changes it takes follows them
PATTERNS = ("contract", "reading", "before", "after")

# What the fields of each section's entries hold, written after its opening line; an execution kind's are its own
FIELDS = {
    "names": "name, address",
    "rules": "contract, reading, before, after: each a regular expression matching the whole field, which can refer to "
    "a group an earlier one captures; then taken, how many changes the rule took",
    "state": "contract, reading, value before, value after",
}

# A section's opening line, its note aside
OPENER = re.compile(r"(\w+)\s*=\s*\[")

# A line's content and its note, which starts at the first `#` outside a string: a literal string in single quotes, a
# basic string in double quotes, with backslash escapes
NOTED = re.compile(r"""((?:[^#'"]|'[^']*'|"(?:[^"\\]|\\.)*")*)(#.*)?""")

# A character a literal string cannot hold: its own quote, a control character other than tab
NOT_LITERAL = re.compile(r"['\x00-\x08\x0a-\x1f\x7f]")

# A character a basic string escapes: its own quote, the backslash, a control character
ESCAPED = re.compile(r'["\\\x00-\x1f\x7f]')

# A change's value at a point the reading has no value at: a view a paused proxy does not answer, a field only one
# point's layout names
ABSENT = "(absent)"

# An address: 0x and 40 hex digits, no hex digit either side, so a 32-byte word is not read as one
ADDRESS = re.compile(r"(?<![0-9a-fA-F])0x[0-9a-fA-F]{40}(?![0-9a-fA-F])")

# A whole number in a value: decimal digits, a minus allowed, with no digit, letter, underscore or point either side, so
# a hex word, the digits in a name and a fraction are not one
NUMBER = re.compile(r"(?<![0-9A-Za-z_.])-?[0-9]+(?![0-9A-Za-z_.])")

# As forge and cast print a number: from 10,000 its digits are followed by its short form, its first 4 figures, cut
SHORT_FROM = 10_000
SHORT_FIGURES = 4

# The name proposed for the zero address, Solidity's own: a burn's receiver, a mint's sender, a field not set
ZERO = {"0x" + "0" * 40: "address(0)"}

# The note after a name or a rule the received text proposes; an approved file keeps it on each the reviewer kept
PROPOSED = "# proposed"

# A view's revert as a reading writes it: its selector, then its arguments' words, in hex
REVERT = re.compile(r"reverted 0x([0-9a-fA-F]{8})([0-9a-fA-F]*)")

# An argument type ABI-encoded in one word in place: an address, a bool, a whole number, signed or not, fixed bytes
STATIC = re.compile(r"address|bool|u?int\d*|bytes\d+")

# An error of the build, by its selector (`0x` and 8 hex digits): its name and its arguments' types
Errors = Mapping[str, tuple[str, tuple[str, ...]]]

# A view of the build the listing reads raw, by its signature, `name()` or `name(address)`: its outputs (`_shape`)
Views = Mapping[str, Sequence[Mapping]]

# A view's reading as read: its name, then in brackets the address it takes, if it takes one
VIEW = re.compile(r"(\w+)\((0x[0-9a-fA-F]{40})?\)")

# A view's raw answer as the listing writes it: `0x`, then its bytes in hex
RAW = re.compile(r"0x(?:[0-9a-fA-F]{2})*")

# Values so many settings share that naming one setting would mislead
TRIVIAL_VALUES = frozenset({"0", "1", "true", "false", "1000000000000000000"})

# The characters re treats as special outside a character class, as its documentation lists them: a proposed rule
# escapes a field's text at these alone, so it reads as a rule written by hand
SPECIAL = re.compile(r"[.^$*+?{}\[\]\\|()]")

# A pattern's special characters, each captured but those of an escape and of `.*`, any text
NOT_ESCAPED = re.compile(rf"\\.|\.\*|({SPECIAL.pattern})")


@dataclass(frozen=True)
class Kind:
    """A kind of execution line, a section of the approved file: what its fields hold, and its lines, the fields
    tab-separated."""

    fields: str
    lines: list[str]


@dataclass(frozen=True)
class Readings:
    """What a check read: `before` and `after`, a contract, a reading and its value a line, tab-separated, at the
    reference point and at the point checked; `execution`, each kind of execution line by its section's word, in the
    order of the sections. Addresses are as read."""

    before: list[str]
    after: list[str]
    execution: Mapping[str, Kind]


@dataclass(frozen=True)
class Received:
    """What `render` writes of a check's readings: `text`, compared with the approved file; `ruled`, the changes
    the approved file's rules took, each rule's patterns and count followed by its changes, tab-separated, a blank line
    between rules; and `unescaped`, the approved file's rules that take no change and take some once escaped, each its
    line's number and what to write."""

    text: str
    ruled: str
    unescaped: list[tuple[int, str]]


@dataclass
class _Line:
    """A line of an approved file that holds more than a note: its number, the section it is in, its content without
    its note, the entries its content holds as TOML array items (none for a section's opening or closing line, none
    when its content is no TOML), the notes on the lines before it and the note after it."""

    number: int
    section: str | None
    content: str
    entries: list
    notes: list[str] = field(default_factory=list)
    trailing: str = ""


def _parse(text: str) -> tuple[list[_Line], list[str]]:
    """The lines of `text` that hold more than a note, each with its notes, and the notes after the last of them."""
    lines: list[_Line] = []
    pending: list[str] = []
    section = None
    for number, raw in enumerate(text.splitlines(), start=1):
        noted = NOTED.fullmatch(raw)
        content, note = (noted[1].strip(), noted[2] or "") if noted is not None else (raw.strip(), "")
        if not content:
            if note:
                pending.append(raw)
            continue
        opened = OPENER.fullmatch(content)
        if opened is not None:
            section = opened[1]
        entries: list = []
        if opened is None and content != "]":
            try:
                entries = tomllib.loads(f"entry = [\n{content}\n]")["entry"]
            except tomllib.TOMLDecodeError:
                entries = []
        lines.append(_Line(number, section, content, entries, pending, note))
        pending = []
    return lines, pending


def _key(line: _Line) -> tuple:
    """The line a received line takes its notes from: a section's opening line by its word, its closing line by its
    section; a name; a rule's patterns; a change's contract and reading; an execution line whole, in its section."""
    opened = OPENER.fullmatch(line.content)
    if opened is not None:
        return ("section", opened[1])
    if line.content == "]":
        return ("end", line.section)
    entry = line.entries[0]
    if line.section == "names":
        return ("names", entry[0])
    if line.section == "rules":
        return ("rules", tuple(entry[:-1]))
    if line.section == "state":
        return ("state", tuple(entry[:2]))
    return (line.section, tuple(entry))


def _string(value: str) -> str:
    """`value` as a TOML string: in single quotes, a literal string, which takes a backslash as written; in double
    quotes, its quotes, backslashes and control characters escaped, when it holds a single quote or a control
    character."""
    if NOT_LITERAL.search(value) is None:
        return f"'{value}'"
    escaped = ESCAPED.sub(lambda match: {'"': '\\"', "\\": "\\\\"}.get(match[0], f"\\u{ord(match[0]):04x}"), value)
    return f'"{escaped}"'


def _array(fields: Sequence[str | int]) -> str:
    """An entry of `fields` as a line of the file: indented, each text a string, each count a number, a comma after."""
    return "  [" + ", ".join(_string(value) if isinstance(value, str) else str(value) for value in fields) + "],"


def _noted(content: str, note: str) -> str:
    """A line of `content` with `note` after it, one space between, as taplo, the TOML formatter VS Code saves the
    approved files with, lays out a comment after a value."""
    return f"{content} {note}"


def _readable(value: str) -> str:
    """`value` with each whole number of `SHORT_FROM` or more written as forge and cast print it, its digits then its
    short form in brackets, `8711264274495421 [8.711e15]`: its first `SHORT_FIGURES` figures, cut, not rounded, their
    trailing zeros dropped, and its power of ten. The short form stands alone where it holds every figure, `1e18`,
    `-2.5e16`."""

    def written(number: re.Match[str]) -> str:
        whole = int(number[0])
        if abs(whole) < SHORT_FROM:
            return number[0]
        sign, digits = "-" if whole < 0 else "", str(abs(whole))
        figures = digits[:SHORT_FIGURES].rstrip("0")
        short = f"{sign}{figures[0]}{'.' if len(figures) > 1 else ''}{figures[1:]}e{len(digits) - 1}"
        return short if len(digits.rstrip("0")) <= SHORT_FIGURES else f"{sign}{digits} [{short}]"

    return NUMBER.sub(written, value)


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


def _shape(argument: Mapping, named: bool) -> dict:
    """What of an ABI argument decodes its value and names its fields: its type, its name where `named`, and its
    components, each with its name."""
    shape: dict = {"type": argument["type"]}
    if named:
        shape["name"] = argument["name"]
    if "components" in argument:
        shape["components"] = [_shape(component, True) for component in argument["components"]]
    return shape


def build_views(artifacts: Path) -> dict[str, list[dict]]:
    """Each view of the build's artifacts in `artifacts`, forge's out folder (`<source>.sol/<contract>.json`), that the
    listing reads raw (`deployment_snap`), by its signature, `name()` or `name(address)`: its outputs, each its type and
    components (`_shape`), its name too where there are several. A view whose outputs differ between the build's types
    is left out."""
    found: dict[str, list[list[dict]]] = {}
    for artifact in sorted(artifacts.glob("*.sol/*.json")):
        for signature, entry in deployment_snap.listed_views(json.loads(artifact.read_text()).get("abi", [])):
            outputs = entry["outputs"]
            if deployment_snap.view_outputs(outputs) == "raw":
                found.setdefault(signature, []).append([_shape(output, len(outputs) > 1) for output in outputs])
    return {signature: shapes[0] for signature, shapes in found.items() if all(shape == shapes[0] for shape in shapes)}


def _field(kind: str, value: object) -> str:
    """A decoded value of the elementary ABI type `kind` as the check writes one: a bool as `true` or `false`, bytes in
    hex after `0x`, a string in double quotes, escaped as JSON escapes it; an address, checksummed, and a number as
    Python writes them."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, bytes):
        return "0x" + value.hex()
    if kind == "string":
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _leaves(path: str, argument: Mapping, value: Any) -> Iterator[tuple[str, str]]:
    """Each elementary field of `value`, decoded as `argument`, by its path after `path`, and its value (`_field`): a
    tuple's components by `.` and their names, or `[i]` for one with none; a dynamic array by `.length`, then each
    element by `[i]`; a fixed array by its elements. `value` is what eth_abi decodes, which it types as Any: an array
    or a tuple is a tuple, and the type in `argument` says which."""
    kind = argument["type"]
    if kind.endswith("]"):
        element = {**argument, "type": kind[: kind.rindex("[")]}
        if kind.endswith("[]"):
            yield f"{path}.length", str(len(value))
        for index, item in enumerate(value):
            yield from _leaves(f"{path}[{index}]", element, item)
    elif kind == "tuple":
        for index, (component, item) in enumerate(zip(argument["components"], value)):
            name = component.get("name")
            yield from _leaves(f"{path}.{name}" if name else f"{path}[{index}]", component, item)
    else:
        yield path, _field(kind, value)


def _expanded(lines: list[str], views: Views) -> list[str]:
    """`lines`, each a contract, a reading and its value, tab-separated, with a view's raw answer that decodes as its
    outputs in `views` written a line a field (`_leaves`), the field's path after the reading: a single output is the
    answer, several are the components of a tuple. An answer that does not decode as them is kept as read: one too
    short, or one whose string is not UTF-8 text."""
    expanded: list[str] = []
    for line in lines:
        contract, reading, value = line.split("\t", 2)
        view = VIEW.fullmatch(reading)
        outputs = views.get(f"{view[1]}({'address' if view[2] else ''})") if view is not None else None
        fields = [(reading, value)]
        if outputs is not None and RAW.fullmatch(value) is not None:
            whole = outputs[0] if len(outputs) == 1 else {"type": "tuple", "components": outputs}
            with suppress(DecodingError, UnicodeDecodeError):
                answer = eth_abi.abi.decode([_canonical(output) for output in outputs], bytes.fromhex(value[2:]))
                fields = list(_leaves(reading, whole, answer[0] if len(outputs) == 1 else answer))
        expanded.extend(f"{contract}\t{path}\t{written}" for path, written in fields)
    return expanded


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


def _described(fields: Sequence[str], varying: str) -> tuple[str, ...]:
    """Patterns for `fields`, and for fields that differ from them only in the text in place of `varying`, the same text
    wherever `varying` occurs as a word of its own: each field's text escaped where re treats a character as special
    (`SPECIAL`), and `varying` as `.*`; where it occurs more than once, captured `(.*)` where it first occurs and
    referred to as `\\1` after."""
    word = re.compile(rf"(?<!\w){re.escape(varying)}(?!\w)")
    split = [word.split(field) for field in fields]
    occurrences = sum(len(pieces) - 1 for pieces in split)
    stands = ["(.*)" if occurrences > 1 else ".*", *[r"\1"] * (occurrences - 1)]
    patterns: list[str] = []
    for pieces in split:
        escaped = [SPECIAL.sub(r"\\\g<0>", piece) for piece in pieces]
        patterns.append(escaped[0] + "".join(stands.pop(0) + piece for piece in escaped[1:]))
    return tuple(patterns)


def render(
    readings: Readings,
    approved: str | None = None,
    proposals: Mapping[str, str] | None = None,
    placeholders: Mapping[str, str] | None = None,
    suggestions: Mapping[str, str] | None = None,
    errors: Errors | None = None,
    propose_rules: bool = False,
    views: Views | None = None,
) -> Received:
    """The received text of `readings`: the approved file's names, less each noted as proposed whose address the
    changes and the execution hold nowhere, which is freed: the first address proposed that name takes it, on its line,
    and one no address takes is dropped. Then a proposed name for each address they lack
    in the changes and the execution (its name in `proposals`, `-2`, `-3` after it while that name is taken;
    `address(0)` for the zero address; otherwise `address(` and its first four hex digits `)`, a digit more while that
    name is taken); the approved file's rules; each reading whose value differs between the two points, a view's raw
    answer read a field a reading where `views` has its outputs (`_expanded`), in the order of its contract and reading
    as read, and the execution, with every address named, each whole
    number in `placeholders` written as its placeholder in a value at the point checked, in decimal or as a 32-byte
    word; each revert as the error `errors` has for it (`_decoded`); each other number in a value or an execution line
    as forge prints it (`_readable`); each line with the notes `approved` holds for it,
    or, for a change it holds none for, the config's name `suggestions` gives it (keyed by the contract and reading as
    read). A change so written is taken by the first rule whose four patterns, one regular expression over its four
    fields joined by line breaks, each match its field in full, and left out of the state; each rule is written with the
    number of changes it took, which `ruled` lists. With `propose_rules`, a rule is proposed after the approved ones,
    noted `# proposed`, for each set of two or more changes no approved rule takes that the same patterns describe
    (`_described`) where one thing varies: a part of the contract's name; or the name of an address the reading as read
    holds. The set of the most changes is considered first, then by its first change; its rule is proposed while its
    patterns match two or more changes that no rule proposed before it matches, the changes it will take. The approved
    and the proposed rules take the changes in one pass. Each kind of execution line follows in a section of its own.
    Each section's opening line is followed by what its entries' fields hold (`FIELDS`, an execution kind's its own),
    whatever note the approved file holds after it. An approved rule that takes no change is tried again with its fields
    escaped (`NOT_ESCAPED`), the fewest that make it take a change no rule before it takes; one that then takes some is
    listed with those fields and the number."""
    approved_lines, end_notes = _parse(approved or "")
    notes = {_key(line): line for line in approved_lines}

    was, now = (_values(_expanded(lines, views or {})) for lines in (readings.before, readings.after))
    changes = [
        (key, _decoded(was.get(key, ABSENT), errors or {}), _decoded(now.get(key, ABSENT), errors or {}))
        for key in sorted(was.keys() | now.keys())
        if was.get(key) != now.get(key)
    ]
    executed = [line for kind in readings.execution.values() for line in kind.lines]
    run = [*("\t".join(change) for change in changes), *executed]
    held = {address.lower() for line in run for address in ADDRESS.findall(line)}

    names = [line.entries[0] for line in approved_lines if line.section == "names" and line.entries]
    freed = {
        name
        for name, address in names
        if address.lower() not in held and notes[("names", name)].trailing.strip() == PROPOSED
    }
    name_of = {address.lower(): name for name, address in names if name not in freed}
    used = set(name_of.values())
    proposed_names = {address.lower(): name for address, name in {**ZERO, **(proposals or {})}.items()}

    added: list[tuple[str, str]] = []
    taking_freed: dict[str, str] = {}
    for line in run:
        for address in ADDRESS.findall(line):
            if address.lower() in name_of:
                continue
            if address.lower() in proposed_names:
                base = proposed_names[address.lower()]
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
            if name in freed:
                taking_freed[name] = address
            else:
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

    written = [
        (key, (*named(key).split("\t", 1), _readable(named(before)), _readable(placed(named(after)))))
        for key, before, after in changes
    ]

    def matching(rule: Sequence[str]) -> re.Pattern[str]:
        """The regular expression of `rule`'s patterns, matching a change's fields joined by line breaks. A field holds
        no line break, each reading being a line, so each pattern matches its field alone, `^` and `$` its ends."""
        return re.compile("\n".join(f"(?:{pattern})" for pattern in rule), re.MULTILINE)

    def taking(rules: Sequence[Sequence[str]]) -> tuple[list[list[tuple[str, ...]]], list[tuple[str, tuple[str, ...]]]]:
        """The changes each of `rules` takes, a change going to the first whose patterns match its fields
        (`matching`); and the changes none takes, each its key and its fields."""
        matchers = [matching(rule) for rule in rules]
        taken: list[list[tuple[str, ...]]] = [[] for _ in rules]
        kept: list[tuple[str, tuple[str, ...]]] = []
        for key, fields in written:
            joined = "\n".join(fields)
            rule = next((index for index, matcher in enumerate(matchers) if matcher.fullmatch(joined)), None)
            if rule is None:
                kept.append((key, fields))
            else:
                taken[rule].append(fields)
        return taken, kept

    rule_lines = [line for line in approved_lines if line.section == "rules" and line.entries]
    approved_rules = [line.entries[0] for line in rule_lines]
    proposed: list[tuple[str, ...]] = []
    if propose_rules:
        unruled = taking([rule[:-1] for rule in approved_rules])[1]
        groups: dict[tuple[str, ...], list[int]] = {}
        for index, (key, fields) in enumerate(unruled):
            parts = fields[0].split("::")
            varying = [part for part in parts if len(parts) > 1]
            varying += [name_of[address.lower()] for address in ADDRESS.findall(key.split("\t", 1)[1])]
            for patterns in dict.fromkeys(_described(fields, text) for text in varying):
                groups.setdefault(patterns, []).append(index)
        grouped: set[int] = set()
        for patterns, _ in sorted(groups.items(), key=lambda group: (-len(group[1]), group[1][0])):
            matcher = matching(patterns)
            free = [
                index
                for index, (_, fields) in enumerate(unruled)
                if index not in grouped and matcher.fullmatch("\n".join(fields))
            ]
            if len(free) >= 2:
                proposed.append(patterns)
                grouped.update(free)
    rules = [*(tuple(rule[:-1]) for rule in approved_rules), *proposed]
    taken, kept = taking(rules)

    unescaped: list[tuple[int, str]] = []
    for index, line in enumerate(rule_lines):
        if taken[index]:
            continue
        rule = rules[index]
        escaped = [NOT_ESCAPED.sub(lambda part: f"\\{part[1]}" if part[1] else part[0], pattern) for pattern in rule]
        # each choice of fields to escape, the fewest first; none escaped is the rule as written, which takes nothing
        choices = sorted(product((False, True), repeat=len(rule)), key=sum)[1:]
        for choice in choices:
            tried = tuple(new if chosen else old for chosen, new, old in zip(choice, escaped, rule))
            try:
                took = len(taking([*rules[:index], tried])[0][index])
            except re.error:
                # an escaped field has no group, so a later field that refers to one of its groups is no expression
                continue
            if took:
                fields = ", ".join(f"`{new}` for `{old}`" for new, old in zip(tried, rule) if new != old)
                why = "in a regular expression, a character such as `(` is text only after a backslash"
                unescaped.append((line.number, f"the rule takes no change; with {fields}, it takes {took}: {why}"))
                break

    out: list[str] = []

    def emit(key: tuple, content: str, suggestion: str = "") -> None:
        held = notes.get(key)
        if held is not None and (held.notes or held.trailing):
            out.extend(held.notes)
            out.append(_noted(content, held.trailing) if held.trailing else content)
            return
        out.append(_noted(content, f"# = {suggestion}") if suggestion else content)

    described = {**FIELDS, **{word: kind.fields for word, kind in readings.execution.items()}}

    def heading(word: str) -> None:
        if word != SECTIONS[0]:
            out.append("")
        held = notes.get(("section", word))
        out.extend(held.notes if held is not None else [])
        out.append(_noted(f"{word} = [", f"# {described[word]}"))

    heading("names")
    for name, address in names:
        if name not in freed:
            emit(("names", name), _array((name, address)))
        elif name in taking_freed:
            emit(("names", name), _array((name, taking_freed[name])))
    out.extend(_noted(_array((name, address)), PROPOSED) for name, address in added)
    emit(("end", "names"), "]")
    heading("rules")
    for rule, took in zip(approved_rules, taken):
        emit(("rules", tuple(rule[:-1])), _array((*rule[:-1], len(took))))
    out.extend(
        _noted(_array((*patterns, len(took))), PROPOSED)
        for patterns, took in zip(proposed, taken[len(approved_rules) :])
    )
    emit(("end", "rules"), "]")
    heading("state")
    for index, (_contract, contracts_changes) in enumerate(groupby(kept, lambda change: change[0].split("\t")[0])):
        if index:
            out.append("")
        for key, fields in contracts_changes:
            emit(("state", fields[:2]), _array(fields), (suggestions or {}).get(key, ""))
    emit(("end", "state"), "]")
    for word, kind in readings.execution.items():
        heading(word)
        for line in kind.lines:
            fields = tuple(_readable(field) for field in named(line).split("\t"))
            emit((word, fields), _array(fields))
        emit(("end", word), "]")
    out.extend(end_notes)

    listing: list[str] = []
    for index, (rule, took) in enumerate(zip(rules, taken)):
        if index:
            listing.append("")
        listing.append("\t".join([*rule, str(len(took))]))
        listing.extend("\t".join(fields) for fields in took)
    return Received("".join(f"{line}\n" for line in out), "".join(f"{line}\n" for line in listing), unescaped)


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


def _strings(entry: object) -> bool:
    """Whether `entry` is an array of strings."""
    return isinstance(entry, list) and all(isinstance(value, str) for value in entry)


def problems(file: str, approved: str, kinds: Mapping[str, str]) -> list[Problem | str]:
    """What makes `approved`, the text of `file`, no approved file of a check whose execution has `kinds`, each kind's
    section word to what its fields hold: not TOML, where the parser stopped; a section missing or not the check's; a
    line that is not one whole entry; a name that is not a name and an address, or a name or an address mapped twice; a
    rule that is not its four patterns and its count, or the first of whose patterns that is no regular expression on
    its own after the rule's earlier ones, so a group it refers to is one an earlier pattern captures; a change that is
    not four strings; an execution line that is not a string for each field its kind names; an address in the rules, the
    state or the execution. A problem with a line's form quotes the line and says how its entry is written. Each is a
    `Problem` at its line, or text opened by `file` where it is of no line: a section missing, or a text the parser read
    to its end."""
    try:
        tomllib.loads(approved)
    except tomllib.TOMLDecodeError as error:
        return [unreadable(file, "TOML", error)]
    lines, _ = _parse(approved)
    sections = (*SECTIONS, *kinds)
    words = {opened[1] for line in lines if (opened := OPENER.fullmatch(line.content)) is not None}
    found: list[Problem | str] = [
        f"{file}: no `{section}` section: a section is written `{section} = [`, an entry a line, then `]`"
        for section in sections
        if section not in words
    ]
    first_name: dict[str, Location] = {}
    first_address: dict[str, Location] = {}
    for line in lines:
        here = Location(file, line.number)
        quoted = f"`{line.content}`"
        opened = OPENER.fullmatch(line.content)
        if opened is not None and opened[1] not in sections:
            found.append(Problem(here, f"{quoted}: no section; the sections are {', '.join(sections)}"))
            continue
        if opened is not None or line.content == "]" or line.section not in sections:
            continue
        if len(line.entries) != 1:
            found.append(Problem(here, f"{quoted}: not one whole entry; each entry is written on a line of its own"))
            continue
        entry = line.entries[0]
        if line.section == "names":
            if not (_strings(entry) and len(entry) == 2 and ADDRESS.fullmatch(entry[1])):
                found.append(Problem(here, f"{quoted}: a name is written ['<name>', '<its address>']"))
                continue
            name, address = entry
            first = first_name.setdefault(name, here)
            if first != here:
                found.append(Problem(here, f"names {name} again, which {first} names"))
            first = first_address.setdefault(address.lower(), here)
            if first != here:
                found.append(Problem(here, f"maps {address} again, which {first} maps"))
            continue
        if line.section == "rules":
            if not (
                isinstance(entry, list)
                and len(entry) == len(PATTERNS) + 1
                and _strings(entry[:-1])
                and type(entry[-1]) is int
                and entry[-1] >= 0
            ):
                written = (
                    "a rule is written ['<contract>', '<reading>', '<value before>', '<value after>', "
                    "<how many changes it took>], each but the count a regular expression"
                )
                found.append(Problem(here, f"{quoted}: {written}"))
                continue
            entry = entry[:-1]
            for index, pattern in enumerate(entry):
                # the earlier patterns as `render` joins them, after a line break, as the first is after its own: an
                # inline flag stands only at the start of the whole
                earlier = "".join(f"\n(?:{field})" for field in entry[:index]) + "\n"
                try:
                    re.compile(earlier + pattern)
                except re.error as error:
                    at = None if error.pos is None else error.pos - len(earlier)
                    fault = re.error(error.msg, pattern, at)
                    found.append(Problem(here, f"`{pattern}` is not a regular expression: {fault}"))
                    break
        if line.section == "state" and not (_strings(entry) and len(entry) == 4):
            written = "a change is written ['<contract>', '<reading>', '<value before>', '<value after>']"
            found.append(Problem(here, f"{quoted}: {written}"))
            continue
        if line.section in kinds:
            columns = kinds[line.section].split(", ")
            if not (_strings(entry) and len(entry) == len(columns)):
                written = ", ".join(f"'<{column}>'" for column in columns)
                found.append(Problem(here, f"{quoted}: a line of `{line.section}` is written [{written}]"))
                continue
        for address in ADDRESS.findall("\t".join(entry)):
            held = f"holds the address {address}: an approved file writes each address as its name"
            found.append(Problem(here, held))
    return found


class ApprovedFileRefused(Exception):
    """An approved file `problems` finds fault with: each problem on a line of its own, opened by the file's path."""

    def __init__(self, approved: Path, found: Sequence[Problem | str]) -> None:
        super().__init__("\n".join(str(problem) for problem in found))
        self.approved = approved


class NotApproved(Exception):
    """A received text its approved file does not approve: the received file left beside it, the unified diff of
    the approved file and the received text, and each of the approved file's rules that takes no change for want of
    escaping, at its line."""

    reason = "not as approved"

    def __init__(self, received: Path, diff: str, unescaped: Sequence[Problem] = ()) -> None:
        super().__init__(f"{received}: {self.reason}")
        self.received = received
        self.diff = diff
        self.unescaped = unescaped


class NoApprovedFile(NotApproved):
    """A received text with no approved file to compare with: the received file left where the approved file goes, and
    the unified diff of a file with the check's sections and nothing approved and the received text."""

    reason = "no approved file to compare with"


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
    views: Views | None = None,
) -> None:
    """Compare the values of the received text of `readings` (`render`) with those of `approved`, writing the changes
    its rules took to `ruled`. Raises ApprovedFileRefused when `approved` has a problem, before its names and notes are
    read; NoApprovedFile when it does not exist, the received text rendered as against a file with the check's sections
    and nothing approved, which is not written, its rules proposed; and NotApproved on a difference. Each leaves the
    received file beside
    `approved`; on a match, a received file an earlier run left is removed."""
    if ".approved." not in approved.name:
        raise ValueError(f"{approved}: an approved file is named <name>.approved.<extension>")
    missing = not approved.exists()
    held = (
        "\n".join(f"{word} = [\n]\n" for word in (*SECTIONS, *readings.execution)) if missing else approved.read_text()
    )
    found = problems(str(approved), held, {word: kind.fields for word, kind in readings.execution.items()})
    if found:
        raise ApprovedFileRefused(approved, found)
    rendered = render(readings, held, proposals, placeholders, errors=errors, propose_rules=missing, views=views)
    ruled.write_text(rendered.ruled)
    text = rendered.text
    received = received_path(approved)
    if not missing and tomllib.loads(held) == tomllib.loads(text):
        received.unlink(missing_ok=True)
        return
    received.write_text(text)
    lines = (held.splitlines(keepends=True), text.splitlines(keepends=True))
    diff = "".join(difflib.unified_diff(*lines, str(approved), str(received)))
    if missing:
        raise NoApprovedFile(received, diff)
    unescaped = [Problem(Location(str(approved), number), text) for number, text in rendered.unescaped]
    raise NotApproved(received, diff, unescaped)
