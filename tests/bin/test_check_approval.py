"""Tests for check_approval: the changes a check read between its two points, written for approval in TOML with
every address named, less those the approved file's rules take, and compared with the file a reviewer approved by
their values, notes ignored."""

import json
import tomllib
from collections.abc import Mapping
from pathlib import Path

import eth_abi.abi
import pytest

from bao_base import check_approval
from bao_base.check_approval import Kind, Readings

MINTER = "0x" + "11" * 20
TOKEN = "0x" + "2b" * 20
HOLDER = "0x" + "3c" * 20
OTHER = "0x" + "66" * 20
KEEPER = "0x" + "77" * 20
IMPLEMENTATION = "0x" + "44" * 20
NEAR_HOLDER = "0x3c3c" + "99" * 18

# bao-base's IPriceOracleErrors.StaleFeedData, its selector as `cast sig` gives it
STALE_FEED = {"0xe8c6cb67": ("StaleFeedData", ("address", "uint256", "uint256", "uint256"))}


def _word(value: int) -> str:
    """`value` as a 32-byte ABI word, in hex without 0x."""
    return f"{value:064x}"


def _entry(*fields: str) -> str:
    """An entry of strings as a file writes it: on a line of its own, indented, each field in single quotes, a comma
    after."""
    return "  [" + ", ".join(f"'{field}'" for field in fields) + "],"


def _rule(contract: str, reading: str, before: str, after: str, taken: int) -> str:
    """A rule as a file writes it: on a line of its own, indented, each pattern in single quotes, then its count, a
    comma after."""
    return f"  ['{contract}', '{reading}', '{before}', '{after}', {taken}],"


# A deploy's approved file: a deploy executes nothing, so its sections are the names, the rules and the state
APPROVED = (
    "# GOLD's emptying, approved\n"
    "names = [\n"
    f"{_entry('minter', MINTER)}\n"
    f"{_entry('anchor', TOKEN)}\n"
    "]\n"
    "\n"
    "rules = [\n"
    "]\n"
    "\n"
    "state = [\n"
    "  # the minter's records\n"
    f"{_entry('minter', 'peggedTokenBalance()', '5', '0')} # all redeemed\n"
    "  # nothing else moves\n"
    "] # the last section\n"
)

NAMES_ONLY = f"names = [\n{_entry('minter', MINTER)}\n{_entry('anchor', TOKEN)}\n]\n\nrules = [\n]\n\nstate = [\n]\n"

# The kind of execution line a batch's check reads in these tests: its section's word to what its fields hold
TRANSFERS = {"transfers": "token, from, to, amount in wei"}

# Each section's opening line as the received text writes it: followed by what its entries' fields hold
NAMES = "names = [ # name, address"
RULES = (
    "rules = [ # contract, reading, before, after: each a regular expression matching the whole field, which can refer"
    " to a group an earlier one captures; then taken, how many changes the rule took"
)
STATE = "state = [ # contract, reading, value before, value after"


def _readings(before: list[str], after: list[str]) -> Readings:
    """The readings of a deploy's check: `before` and `after`, no execution."""
    return Readings(before=before, after=after, execution={})


def _batch(before: list[str], after: list[str], *transfers: str) -> Readings:
    """The readings of a batch's check: `before`, `after` and the execution's `transfers`, the kind in `TRANSFERS`."""
    return Readings(before, after, {"transfers": Kind(TRANSFERS["transfers"], list(transfers))})


def _with(approved: str, word: str, *lines: str) -> str:
    """`approved` with `lines` first in its section `word`."""
    return approved.replace(f"{word} = [\n", f"{word} = [\n" + "".join(f"{line}\n" for line in lines), 1)


def _section(text: str, word: str) -> list[str]:
    """The lines of `text` between the line opening the section `word` and the `]` closing it."""
    lines = text.splitlines()
    start = next(index for index, line in enumerate(lines) if line.startswith(f"{word} = ["))
    end = next(index for index in range(start, len(lines)) if lines[index].startswith("]"))
    return lines[start + 1 : end]


# A reading whose value differs between the reference point and the point checked is one entry on a line of its own:
# its contract, its reading, its value at the reference point and its value at the point checked.
def test_a_reading_that_changed_is_one_line_with_both_values():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"]), approved=NAMES_ONLY
    ).text

    assert _section(text, "state") == [_entry("minter", "peggedTokenBalance()", "5", "0")]


# A reading at one point only is written `(absent)` at the other: a view a paused proxy does not answer, a field only
# one implementation's layout names.
def test_a_reading_at_one_point_only_is_absent_at_the_other():
    text = check_approval.render(
        _readings([f"{MINTER}\tcollateralRatio()\t7"], [f"{MINTER}\tPEGGED_TOKEN()\t{TOKEN}"]), approved=NAMES_ONLY
    ).text

    assert _section(text, "state") == [
        _entry("minter", "PEGGED_TOKEN()", "(absent)", "anchor"),
        _entry("minter", "collateralRatio()", "7", "(absent)"),
    ]


# A reading with the same value at both points is not written: the approved file holds the changes only.
def test_an_unchanged_reading_is_not_written():
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t2"], [f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t9"]),
        approved=NAMES_ONLY,
    ).text

    assert _section(text, "state") == [_entry("minter", "limit", "2", "9")]


# The changes are in the order of their contract and reading as read, whatever the order of the readings at either
# point, so a reading at one point only sits among its contract's other changes.
def test_the_changes_are_ordered_by_contract_and_reading():
    text = check_approval.render(
        _readings(
            [f"{TOKEN}\ttotalSupply()\t9", f"{MINTER}\tfee\t3"],
            [f"{MINTER}\tfee\t4", f"{TOKEN}\ttotalSupply()\t0", f"{MINTER}\tcount\t1"],
        ),
        approved=NAMES_ONLY,
    ).text

    assert [line for line in _section(text, "state") if line] == [
        _entry("minter", "count", "(absent)", "1"),
        _entry("minter", "fee", "3", "4"),
        _entry("anchor", "totalSupply()", "9", "0"),
    ]


# A blank line sets each contract's changes apart from the next contract's, before the notes of its first change; the
# comparison ignores it.
def test_each_contracts_changes_are_set_apart_by_a_blank_line(tmp_path: Path):
    readings = _readings(
        [f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t2", f"{TOKEN}\ttotalSupply()\t9"],
        [f"{MINTER}\tfee\t4", f"{MINTER}\tlimit\t7", f"{TOKEN}\ttotalSupply()\t0"],
    )
    approved = _with(
        NAMES_ONLY,
        "state",
        _entry("minter", "fee", "3", "4"),
        _entry("minter", "limit", "2", "7"),
        "  # the anchor's supply",
        _entry("anchor", "totalSupply()", "9", "0"),
    )
    file = tmp_path / "check.approved.toml"
    file.write_text(approved)

    text = check_approval.render(readings, approved).text
    check_approval.verify_check(readings, file, tmp_path / "ruled.tsv")

    assert _section(text, "state") == [
        _entry("minter", "fee", "3", "4"),
        _entry("minter", "limit", "2", "7"),
        "",
        "  # the anchor's supply",
        _entry("anchor", "totalSupply()", "9", "0"),
    ]


# The received text writes each address the approved file's names map as its name, in the changes and the execution,
# whatever the address's case.
def test_the_received_text_names_each_address_the_approved_file_maps():
    text = check_approval.render(
        _batch(
            [f"{MINTER}\tpeggedTokenBalance()\t5"],
            [f"{MINTER}\tpeggedTokenBalance()\t0", f"{MINTER}\tPEGGED_TOKEN()\t0x{TOKEN[2:].upper()}"],
            f"{TOKEN}\t{MINTER}\t{TOKEN}\t7",
        ),
        approved=APPROVED,
    ).text

    assert _entry("minter", "PEGGED_TOKEN()", "(absent)", "anchor") in text.splitlines()
    assert _section(text, "transfers") == [_entry("anchor", "minter", "anchor", "7")]
    assert MINTER not in text.partition("\nstate = [")[2]


# An address in a change the approved file does not name gets a proposed name, listed in the names with a note saying
# so, in the order the addresses first appear in the changes, the value before ahead of the value after, whatever
# their case: its name in the proposals where they have one, otherwise `address(` and its first four hex digits `)`,
# so an address is proposed the same name in every file, with a digit more while that name is taken. An address only in
# an unchanged reading gets none.
def test_an_address_the_approved_file_lacks_gets_a_proposed_name():
    text = check_approval.render(
        _readings(
            [
                f"minter\tbalanceOf({HOLDER})\t1",
                f"minter\timplementation\t{IMPLEMENTATION} (Minter_v2)",
                f"minter\tkeeper()\t{KEEPER}",
            ],
            [
                f"minter\tbalanceOf({HOLDER})\t0",
                f"minter\tbalanceOf({OTHER})\t1",
                f"minter\tguardian()\t{NEAR_HOLDER}",
                f"minter\tkeeper()\t{KEEPER}",
                f"minter\towner()\t0x{HOLDER[2:].upper()}",
            ],
        ),
        approved=NAMES_ONLY,
        proposals={IMPLEMENTATION: "Minter_v2(2026-03)"},
    ).text

    assert _section(text, "names") == [
        _entry("minter", MINTER),
        _entry("anchor", TOKEN),
        _entry("address(3c3c)", HOLDER) + " # proposed",
        _entry("address(6666)", OTHER) + " # proposed",
        _entry("address(3c3c9)", NEAR_HOLDER) + " # proposed",
        _entry("Minter_v2(2026-03)", IMPLEMENTATION) + " # proposed",
    ]
    assert _section(text, "state") == [
        _entry("minter", "balanceOf(address(3c3c))", "1", "0"),
        _entry("minter", "balanceOf(address(6666))", "(absent)", "1"),
        _entry("minter", "guardian()", "(absent)", "address(3c3c9)"),
        _entry("minter", "implementation", "Minter_v2(2026-03) (Minter_v2)", "(absent)"),
        _entry("minter", "owner()", "(absent)", "address(3c3c)"),
    ]


# A proposal whose name the approved file or an earlier proposal already takes gets `-2`, `-3`, so no name maps two
# addresses.
def test_a_proposal_whose_name_is_taken_gets_a_suffix():
    text = check_approval.render(
        _readings([], [f"{MINTER}\towner()\t{HOLDER}", f"{MINTER}\tpauser()\t{OTHER}"]),
        approved=NAMES_ONLY,
        proposals={HOLDER: "minter", OTHER: "minter"},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "owner()", "(absent)", "minter-2"),
        _entry("minter", "pauser()", "(absent)", "minter-3"),
    ]


# A name the approved file holds as proposed, whose address the changes and the execution hold nowhere, is freed: an
# implementation that moved takes its name, on its line, so the names show the move on one line and the changes keep
# their name.
def test_a_proposed_name_whose_address_the_run_holds_nowhere_goes_to_the_address_proposed_it():
    approved = _with(NAMES_ONLY, "names", _entry("Minter_v2(ETH::minter)", IMPLEMENTATION) + " # proposed")

    text = check_approval.render(
        _readings([], [f"{MINTER}\timplementation\t{OTHER} (Minter_v2)"]),
        approved=approved,
        proposals={OTHER: "Minter_v2(ETH::minter)"},
    ).text

    assert _section(text, "names") == [
        _entry("Minter_v2(ETH::minter)", OTHER) + " # proposed",
        _entry("minter", MINTER),
        _entry("anchor", TOKEN),
    ]
    assert _section(text, "state") == [
        _entry("minter", "implementation", "(absent)", "Minter_v2(ETH::minter) (Minter_v2)")
    ]


# A freed name no address is proposed is dropped from the names.
def test_a_proposed_name_whose_address_the_run_holds_nowhere_and_no_address_takes_is_dropped():
    approved = _with(NAMES_ONLY, "names", _entry("address(4444)", IMPLEMENTATION) + " # proposed")

    text = check_approval.render(_readings([], [f"{MINTER}\towner()\t{TOKEN}"]), approved=approved).text

    assert _section(text, "names") == [_entry("minter", MINTER), _entry("anchor", TOKEN)]


# A name a reviewer wrote, with no note or another note, is kept though the run holds its address nowhere, and so is a
# proposed name whose address the run holds: an address proposed it then takes a suffix.
def test_a_name_a_reviewer_wrote_or_whose_address_the_run_holds_is_kept():
    approved = _with(
        NAMES_ONLY,
        "names",
        _entry("Minter_v2(ETH::minter)", IMPLEMENTATION) + " # proposed",
        _entry("keeper", KEEPER) + " # the keeper bot",
    )

    text = check_approval.render(
        _readings([], [f"{MINTER}\timplementation\t{OTHER} (Minter_v2)", f"{MINTER}\tpauser()\t{IMPLEMENTATION}"]),
        approved=approved,
        proposals={OTHER: "Minter_v2(ETH::minter)"},
    ).text

    assert _section(text, "names") == [
        _entry("Minter_v2(ETH::minter)", IMPLEMENTATION) + " # proposed",
        _entry("keeper", KEEPER) + " # the keeper bot",
        _entry("minter", MINTER),
        _entry("anchor", TOKEN),
        _entry("Minter_v2(ETH::minter)-2", OTHER) + " # proposed",
    ]


# The zero address is proposed as `address(0)`, Solidity's own name for it, the one a reviewer reads a burn, a mint or
# an unset field by.
def test_the_zero_address_is_proposed_as_address_0():
    text = check_approval.render(
        _readings([f"{MINTER}\towner()\t{TOKEN}"], [f"{MINTER}\towner()\t0x{'0' * 40}"]), approved=NAMES_ONLY
    ).text

    assert _entry("address(0)", "0x" + "0" * 40) + " # proposed" in text.splitlines()
    assert _section(text, "state") == [_entry("minter", "owner()", "anchor", "address(0)")]


# Each line of the received text carries the notes the approved file holds for it: a change by its contract and
# reading, whatever its values; a name by the name; a section's opening line by its word and its closing line by its
# section; the notes before a line and after it.
def test_the_received_text_carries_each_note_to_its_line():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"]), approved=APPROVED
    ).text

    assert text == (
        "# GOLD's emptying, approved\n"
        f"{NAMES}\n"
        f"{_entry('minter', MINTER)}\n"
        f"{_entry('anchor', TOKEN)}\n"
        "]\n"
        "\n"
        f"{RULES}\n"
        "]\n"
        "\n"
        f"{STATE}\n"
        "  # the minter's records\n"
        f"{_entry('minter', 'peggedTokenBalance()', '5', '3')} # all redeemed\n"
        "  # nothing else moves\n"
        "] # the last section\n"
    )


# A note after a line's content is written one space after it, as taplo, the TOML formatter VS Code saves approved files
# with, lays out a comment after a value: a file saved in VS Code is written back as saved while its values match, so a
# diff of the two shows only what changed.
def test_a_file_saved_in_vs_code_is_written_back_as_saved():
    approved = (
        f"{NAMES}\n"
        f"{_entry('minter', MINTER)} # proposed\n"
        f"{_entry('anchor', TOKEN)}\n"
        "]\n"
        "\n"
        f"{RULES}\n"
        f"{_rule('minter', 'fee', '3', '4', 1)} # test_setsTheFee\n"
        "]\n"
        "\n"
        f"{STATE}\n"
        f"{_entry('minter', 'peggedTokenBalance()', '5', '0')} # all redeemed\n"
        "] # the last section\n"
    )

    text = check_approval.render(
        _readings(
            [f"{MINTER}\tfee\t3", f"{MINTER}\tpeggedTokenBalance()\t5"],
            [f"{MINTER}\tfee\t4", f"{MINTER}\tpeggedTokenBalance()\t0"],
        ),
        approved=approved,
    ).text

    assert text == approved


# Each section's opening line but the first is set apart from the section before by a blank line, above the notes on
# their own lines before it; the comparison ignores it.
def test_each_section_after_the_first_is_set_apart_by_a_blank_line():
    approved = NAMES_ONLY.replace("state = [\n", "# what moved\nstate = [\n")

    text = check_approval.render(_readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"]), approved=approved).text

    assert text == (
        f"{NAMES}\n{_entry('minter', MINTER)}\n{_entry('anchor', TOKEN)}\n]\n\n{RULES}\n]\n\n# what moved\n{STATE}\n"
        f"{_entry('minter', 'fee', '3', '4')}\n]\n"
    )


# Each kind of execution line has a section of its own after the state, in the order the check gives the kinds, its
# opening line followed by what its fields hold, so the reviewer reads each column's meaning in the file. A line holds
# the kind's fields alone and carries its notes. A check with no execution, a deploy's, has no section after the state.
def test_each_kind_of_execution_line_has_a_section_opened_by_what_its_fields_hold():
    kinds = {
        "transfers": Kind("token, from, to, amount in wei", [f"{TOKEN}\t{MINTER}\t{TOKEN}\t7"]),
        "ether": Kind("from, to, amount in wei", []),
    }
    approved = f"{NAMES_ONLY}\ntransfers = [\n  # the fee\n{_entry('anchor', 'minter', 'anchor', '7')}\n]\n"

    executed = check_approval.render(Readings([], [], kinds), approved=approved).text
    deployed = check_approval.render(_readings([], []), approved=NAMES_ONLY).text

    assert [line for line in executed.splitlines() if " = [" in line] == [
        NAMES,
        RULES,
        STATE,
        "transfers = [ # token, from, to, amount in wei",
        "ether = [ # from, to, amount in wei",
    ]
    assert _section(executed, "transfers") == ["  # the fee", _entry("anchor", "minter", "anchor", "7")]
    assert _section(executed, "ether") == []
    assert deployed.splitlines()[-2:] == [STATE, "]"]


# The note after a section's opening line is written afresh each run, whatever the approved file holds there, so it
# never describes an older layout; the notes on their own lines before it are carried.
def test_a_sections_fields_are_written_afresh_and_the_notes_before_it_carried():
    approved = NAMES_ONLY.replace("state = [\n", "# what moved\nstate = [ # contract, reading, value\n")

    text = check_approval.render(_readings([], []), approved=approved).text

    assert f"\n# what moved\n{STATE}\n" in text


# A value is written in single quotes, TOML's literal string, which takes a backslash as written; a value holding a
# single quote or a control character is written in double quotes, its quotes, backslashes and control characters
# escaped. Either reads back as the value.
def test_a_value_is_written_as_a_toml_string_that_reads_back_as_the_value():
    values = [r"claimable\(.*\)", 'it\'s "a\\b"', "bell\x07"]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tview{index}()\t1" for index in range(len(values))],
            [f"{MINTER}\tview{index}()\t{value}" for index, value in enumerate(values)],
        ),
        approved=NAMES_ONLY,
    ).text

    assert _section(text, "state") == [
        _entry("minter", "view0()", "1", r"claimable\(.*\)"),
        r"""  ['minter', 'view1()', '1', "it's \"a\\b\""],""",
        r"""  ['minter', 'view2()', '1', "bell\u0007"],""",
    ]
    assert tomllib.loads(text)["state"] == [
        ["minter", f"view{index}()", "1", value] for index, value in enumerate(values)
    ]


# A `#` inside a value, in single quotes or double, is part of the value: the note starts at the first `#` outside a
# string, and is carried with its entry.
def test_a_hash_inside_a_value_does_not_start_a_note():
    line = """  ['minter', 'label', '#1', "it's #2"], # renumbered"""

    text = check_approval.render(
        _readings([f"{MINTER}\tlabel\t#1"], [f"{MINTER}\tlabel\tit's #2"]), approved=_with(NAMES_ONLY, "state", line)
    ).text

    assert _section(text, "state") == [line]


# A whole number of 10,000 or more is written as forge and cast print it, its digits then its short form in brackets:
# its first 4 figures, cut, not rounded, without their trailing zeros, and its power of ten. Where the short form holds
# every figure it stands alone. A number below 10,000 is written as read; so is each number inside a value.
def test_a_whole_number_is_written_short_where_exact_and_as_forge_prints_it_otherwise():
    changes = [
        ("ratio", "1000000000000000000000000000000000000", "1000000000000000000", "1e36", "1e18"),
        (
            "price",
            "8711264274495421",
            "999999000000000000",
            "8711264274495421 [8.711e15]",
            "999999000000000000 [9.999e17]",
        ),
        ("incentive", "10000", "-25000000000000000", "1e4", "-2.5e16"),
        ("count", "9999", "-9999", "9999", "-9999"),
        ("held", "371005", "220000000000000", "371005 [3.71e5]", "2.2e14"),
        ("request", "(1787164271, 1787254271)", "(0, 0)", "(1787164271 [1.787e9], 1787254271 [1.787e9])", "(0, 0)"),
    ]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\t{reading}\t{before}" for reading, before, *_ in changes],
            [f"{MINTER}\t{reading}\t{after}" for reading, _, after, *_ in changes],
        ),
        approved=NAMES_ONLY,
    ).text

    assert _section(text, "state") == sorted(
        _entry("minter", reading, before, after) for reading, _, _, before, after in changes
    )


# A number is decimal digits standing alone: a hex word, the digits in a name or a word, and a fraction are written as
# read.
def test_a_hex_word_the_digits_in_a_name_and_a_fraction_are_written_as_read():
    values = [f"0x{10**36:064x}", "Minter_v2 (Minter_v2)", "v123456", "123456.5"]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tview{index}()\t1" for index in range(len(values))],
            [f"{MINTER}\tview{index}()\t{value}" for index, value in enumerate(values)],
        ),
        approved=NAMES_ONLY,
    ).text

    assert _section(text, "state") == [
        _entry("minter", f"view{index}()", "1", value) for index, value in enumerate(values)
    ]


# An execution line's numbers are written as a change's are: a transfer's amount.
def test_an_execution_lines_numbers_are_written_as_a_changes_are():
    text = check_approval.render(
        _batch([], [], f"{TOKEN}\t{MINTER}\t{TOKEN}\t10000000000000000", f"{TOKEN}\t{TOKEN}\t{MINTER}\t277486"),
        approved=APPROVED,
    ).text

    assert _section(text, "transfers") == [
        _entry("anchor", "minter", "anchor", "1e16"),
        _entry("anchor", "anchor", "minter", "277486 [2.774e5]"),
    ]


# The after block's number and time are written `<block>` and `<block time>` in a value at the point checked, as
# whole numbers only, so a file approved on a rehearsal checks the run on mainnet; other numbers as any number is. A
# value at the reference point is written as any value is.
def test_the_after_blocks_number_and_time_are_written_as_placeholders():
    text = check_approval.render(
        _readings(
            [
                f"{MINTER}\tupdatedAt\t1764000000",
                f"{MINTER}\tpaused\tno",
                f"{MINTER}\tsupply\t1",
                f"{MINTER}\tcheckpoint\t26537014",
            ],
            [
                f"{MINTER}\tupdatedAt\t1764700000",
                f"{MINTER}\tpaused\tat block 26537014",
                f"{MINTER}\tsupply\t265370140",
                f"{MINTER}\tcheckpoint\t5",
            ],
        ),
        approved=NAMES_ONLY,
        placeholders={"26537014": "<block>", "1764700000": "<block time>"},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "checkpoint", "26537014 [2.653e7]", "5"),
        _entry("minter", "paused", "no", "at block <block>"),
        _entry("minter", "supply", "1", "265370140 [2.653e8]"),
        _entry("minter", "updatedAt", "1.764e9", "<block time>"),
    ]


# A raw storage word equal to the after block's number or time is written as its placeholder too: a slot no layout
# names holds a timestamp as a 32-byte word.
def test_the_after_blocks_number_and_time_as_32_byte_words_are_written_as_placeholders():
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tslot 0x05\t0x{0:064x}", f"{MINTER}\tslot 0x06\t0x{0:064x}"],
            [f"{MINTER}\tslot 0x05\t0x{1764700000:064x}", f"{MINTER}\tslot 0x06\t0x{26537014:064X}"],
        ),
        approved=NAMES_ONLY,
        placeholders={"26537014": "<block>", "1764700000": "<block time>"},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "slot 0x05", f"0x{0:064x}", "<block time>"),
        _entry("minter", "slot 0x06", f"0x{0:064x}", "<block>"),
    ]


# A revert whose selector an error of the build has is written as that error with its arguments decoded: an address,
# which is then named, and whole numbers, the after block's time then its placeholder, another as any number is.
def test_a_revert_is_written_as_its_error_with_its_arguments_decoded():
    data = "0xe8c6cb67" + _word(int(TOKEN, 16)) + _word(1796238635) + _word(1796306286) + _word(3600)
    text = check_approval.render(
        _readings([f"{MINTER}\tcollateralRatio()\t7"], [f"{MINTER}\tcollateralRatio()\treverted {data}"]),
        approved=NAMES_ONLY,
        placeholders={"1796306286": "<block time>"},
        errors=STALE_FEED,
    ).text

    assert _section(text, "state") == [
        _entry(
            "minter",
            "collateralRatio()",
            "7",
            "reverted StaleFeedData(anchor, 1796238635 [1.796e9], <block time>, 3600)",
        )
    ]


# Each static kind of argument is decoded: a bool, a signed whole number, fixed bytes; an error with no argument is its
# name and empty brackets.
def test_an_errors_static_arguments_are_decoded_by_kind():
    errors = {"0x11111111": ("Refused", ("bool", "int256", "bytes2")), "0x22222222": ("Closed", ())}
    refused = "0x11111111" + _word(1) + _word(2**256 - 5) + "abcd" + "0" * 60
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tfee\t1", f"{MINTER}\tlimit\t1"],
            [f"{MINTER}\tfee\treverted {refused}", f"{MINTER}\tlimit\treverted 0x22222222"],
        ),
        approved=NAMES_ONLY,
        errors=errors,
    ).text

    assert _section(text, "state") == [
        _entry("minter", "fee", "1", "reverted Refused(true, -5, 0xabcd)"),
        _entry("minter", "limit", "1", "reverted Closed()"),
    ]


# A revert the build's errors cannot decode is written as read: a selector no error has, an error with a dynamic
# argument, data of another length than its arguments' words, and no data at all.
def test_a_revert_the_builds_errors_cannot_decode_is_written_as_read():
    errors = {"0x33333333": ("Said", ("string",)), "0x44444444": ("Counted", ("uint256",))}
    reverts = [
        "reverted 0xdeadbeef",
        "reverted 0x33333333" + _word(32) + _word(0),
        "reverted 0x44444444" + _word(1)[:62],
        "reverted 0x",
    ]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tview{index}()\t1" for index in range(len(reverts))],
            [f"{MINTER}\tview{index}()\t{revert}" for index, revert in enumerate(reverts)],
        ),
        approved=NAMES_ONLY,
        errors=errors,
    ).text

    assert _section(text, "state") == [
        _entry("minter", f"view{index}()", "1", revert) for index, revert in enumerate(reverts)
    ]


# Each error of the build's artifacts, `<source>.sol/<contract>.json` in forge's out folder, by its selector: its name
# and its arguments' types, a tuple's as its components'. Other entries and files take no part. The expected selectors
# are forge's (`forge inspect Genesis_v1 errors`) and cast's (`cast sig`).
def test_the_builds_errors_are_keyed_by_their_selectors(tmp_path: Path):
    for name, abi in {
        "Genesis_v1": [
            {"type": "error", "name": "GenesisIsNotEnded", "inputs": []},
            {"type": "function", "name": "claimable", "inputs": [], "outputs": []},
        ],
        "Oracle": [
            {"type": "error", "name": "StaleFeedData", "inputs": [{"type": t} for t in STALE_FEED["0xe8c6cb67"][1]]},
            {
                "type": "error",
                "name": "Rejected",
                "inputs": [{"type": "tuple[]", "components": [{"type": "uint256"}, {"type": "address"}]}],
            },
        ],
    }.items():
        (tmp_path / f"{name}.sol").mkdir()
        (tmp_path / f"{name}.sol" / f"{name}.json").write_text(json.dumps({"abi": abi}))
    (tmp_path / "build-info").mkdir()
    (tmp_path / "build-info" / "0123.json").write_text(json.dumps({"abi": [{"type": "error", "name": "Elsewhere"}]}))

    errors = check_approval.build_errors(tmp_path)

    assert len(errors) == 3
    assert errors["0xb4309ee2"] == ("GenesisIsNotEnded", ())
    assert errors["0xe8c6cb67"] == STALE_FEED["0xe8c6cb67"]
    assert ("Rejected", ("(uint256,address)[]",)) in errors.values()


def _answer(types: list[str], *values: object) -> str:
    """`values` ABI-encoded as `types`, as the check writes a view's raw answer: `0x` and its bytes in hex."""
    return "0x" + eth_abi.abi.encode(types, list(values)).hex()


# A schedule, as Minter's IncentiveConfig, and a view answering two, as Minter's config(), in a build's ABI
SCHEDULE = [{"type": "uint256[]", "name": "bounds"}, {"type": "int256[]", "name": "ratios"}]
SCHEDULES = [
    {
        "type": "tuple",
        "name": "config_",
        "components": [
            {"type": "tuple", "name": "mint", "components": SCHEDULE},
            {"type": "tuple", "name": "redeem", "components": SCHEDULE},
        ],
    }
]
SCHEDULES_TYPES = ["((uint256[],int256[]),(uint256[],int256[]))"]


# A view's answer the listing reads raw, a struct here, is decoded by its outputs in the build and written a reading a
# field, each named by its path: of two schedules whose one ratio changed, the change is that ratio alone.
def test_a_views_struct_answer_is_written_a_reading_a_field():
    before = _answer(SCHEDULES_TYPES, (([10, 20], [1, 2, 3]), ([10, 20], [-4, 5, 6])))
    after = _answer(SCHEDULES_TYPES, (([10, 20], [1, 2, 3]), ([10, 20], [0, 5, 6])))
    text = check_approval.render(
        _readings([f"{MINTER}\tconfig()\t{before}"], [f"{MINTER}\tconfig()\t{after}"]),
        approved=NAMES_ONLY,
        views={"config()": SCHEDULES},
    ).text

    assert _section(text, "state") == [_entry("minter", "config().redeem.ratios[0]", "-4", "0")]


# A dynamic array is written by its length, then each element; an element only one point has is absent at the other.
def test_a_views_array_of_another_length_is_written_by_its_length_and_its_elements():
    before = _answer(SCHEDULES_TYPES, (([10], [1, 2]), ([10], [3, 4])))
    after = _answer(SCHEDULES_TYPES, (([10], [1, 2, 7]), ([10], [3, 4])))
    text = check_approval.render(
        _readings([f"{MINTER}\tconfig()\t{before}"], [f"{MINTER}\tconfig()\t{after}"]),
        approved=NAMES_ONLY,
        views={"config()": SCHEDULES},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "config().mint.ratios.length", "2", "3"),
        _entry("minter", "config().mint.ratios[2]", "(absent)", "7"),
    ]


# A view's several outputs are each named by its name, or by its position where it has none, as ethers reads a result.
def test_a_views_outputs_are_named_by_their_names_else_their_positions():
    outputs = [{"type": "uint256", "name": "count"}, {"type": "address[]", "name": ""}]
    after = _answer(["uint256", "address[]"], 2, [HOLDER])
    text = check_approval.render(
        _readings([], [f"{MINTER}\tinfo()\t{after}"]), approved=NAMES_ONLY, views={"info()": outputs}
    ).text

    assert _section(text, "state") == [
        _entry("minter", "info().count", "(absent)", "2"),
        _entry("minter", "info()[1].length", "(absent)", "1"),
        _entry("minter", "info()[1][0]", "(absent)", "address(3c3c)"),
    ]


# Each field is written as the check writes a value of its kind: an address as its name, a bool, a number as forge
# prints it, fixed and dynamic bytes in hex, a string in double quotes, its quotes escaped.
def test_a_views_fields_are_written_as_the_check_writes_each_kind():
    kinds = (("holder", "address"), ("open", "bool"), ("cap", "int256"), ("tag", "bytes4"), ("data", "bytes"))
    components = [{"type": kind, "name": name} for name, kind in (*kinds, ("label", "string"))]
    after = _answer(
        ["(address,bool,int256,bytes4,bytes,string)"],
        (HOLDER, True, -(10**18), bytes.fromhex("12345678"), bytes.fromhex("abcd"), 'a "b"'),
    )
    text = check_approval.render(
        _readings([], [f"{MINTER}\tterms()\t{after}"]),
        approved=NAMES_ONLY,
        views={"terms()": [{"type": "tuple", "name": "", "components": components}]},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "terms().cap", "(absent)", "-1e18"),
        _entry("minter", "terms().data", "(absent)", "0xabcd"),
        _entry("minter", "terms().holder", "(absent)", "address(3c3c)"),
        _entry("minter", "terms().label", "(absent)", '"a \\"b\\""'),
        _entry("minter", "terms().open", "(absent)", "true"),
        _entry("minter", "terms().tag", "(absent)", "0x12345678"),
    ]


# An answer its outputs do not decode is written as read: one too short for them, one whose string is not UTF-8 text.
def test_a_views_answer_its_outputs_do_not_decode_is_written_as_read():
    not_text = _answer(["(bytes)"], (b"\xff",))
    text = check_approval.render(
        _readings([], [f"{MINTER}\tconfig()\t0x1234", f"{MINTER}\tlabel()\t{not_text}"]),
        approved=NAMES_ONLY,
        views={
            "config()": SCHEDULES,
            "label()": [{"type": "tuple", "name": "", "components": [{"type": "string", "name": "text"}]}],
        },
    ).text

    assert _section(text, "state") == [
        _entry("minter", "config()", "(absent)", "0x1234"),
        _entry("minter", "label()", "(absent)", not_text),
    ]


# A view taking an address is decoded by its signature, `name(address)`, the address in its reading named.
def test_a_view_taking_an_address_is_decoded_by_its_signature():
    fields = [{"type": "uint256", "name": "amount"}, {"type": "uint256", "name": "unlocks"}]
    text = check_approval.render(
        _readings([], [f"{MINTER}\trequest({HOLDER})\t{_answer(['(uint256,uint256)'], (5, 9))}"]),
        approved=NAMES_ONLY,
        views={"request(address)": [{"type": "tuple", "name": "", "components": fields}]},
    ).text

    assert _section(text, "state") == [
        _entry("minter", "request(address(3c3c)).amount", "(absent)", "5"),
        _entry("minter", "request(address(3c3c)).unlocks", "(absent)", "9"),
    ]


# The build's views the listing reads raw, a struct or an array, are keyed by signature, `name()` or `name(address)`,
# to their outputs, where every type that has one agrees on its outputs' types and field names: the declared type
# and a single output's own name take no part. A view of plain kinds, one whose outputs differ between types, one
# taking another argument, and a function that writes, are not among them.
def test_the_builds_struct_views_are_keyed_by_signature_where_their_outputs_agree(tmp_path: Path):
    def function(name, inputs, outputs, mutability="view"):
        inputs = [{"type": kind, "name": "", "internalType": kind} for kind in inputs]
        return {"type": "function", "name": name, "stateMutability": mutability, "inputs": inputs, "outputs": outputs}

    def schedules(name, declared):
        schedule = [{**field, "internalType": field["type"]} for field in SCHEDULE]
        parts = [
            {"type": "tuple", "name": part, "internalType": declared, "components": schedule}
            for part in ("mint", "redeem")
        ]
        return [{"type": "tuple", "name": name, "internalType": f"struct {declared}", "components": parts}]

    request = [{"type": "tuple", "name": "", "components": [{"type": "uint256", "name": "amount"}]}]
    for name, abi in {
        "Minter_v3": [
            function("config", [], schedules("config_", "IMinter_v3.Config")),
            function("owner", [], [{"type": "address", "name": ""}]),
            function("info", [], [{"type": "uint256[]", "name": ""}]),
            function("request", ["address"], request),
            function("configure", [], request, "nonpayable"),
        ],
        "IMinter": [
            function("config", [], schedules("", "IMinter.Config")),
            function("info", [], [{"type": "int256[]", "name": ""}]),
            function("quote", ["uint256"], request),
        ],
    }.items():
        (tmp_path / f"{name}.sol").mkdir()
        (tmp_path / f"{name}.sol" / f"{name}.json").write_text(json.dumps({"abi": abi}))

    views = check_approval.build_views(tmp_path)

    parts = [{"type": "tuple", "name": part, "components": SCHEDULE} for part in ("mint", "redeem")]
    assert views == {
        "config()": [{"type": "tuple", "components": parts}],
        "request(address)": [{"type": "tuple", "components": request[0]["components"]}],
    }


# A change whose contract, reading, value before and value after each match a rule's pattern is left out of the state;
# the rule is written with the number of changes it took.
def test_a_change_a_rule_matches_is_left_out_of_the_state_and_counted():
    rule = ("minter", r"balanceOf\(.*\)", "[0-9]+", "0")
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3", f"{MINTER}\tfee\t3"],
            [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0", f"{MINTER}\tfee\t0"],
        ),
        approved=_with(NAMES_ONLY, "rules", _rule(*rule, 0)),
    ).text

    assert _section(text, "rules") == [_rule(*rule, 2)]
    assert _section(text, "state") == [_entry("minter", "fee", "3", "0")]


# Each pattern must match its whole field: neither `1` nor `0` takes a change to 10, and a rule that takes nothing is
# written with 0.
def test_a_rules_patterns_match_each_field_in_full():
    starts, ends = ("minter", "fee", "3", "1"), ("minter", "fee", "3", "0")
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t10"]),
        approved=_with(NAMES_ONLY, "rules", _rule(*starts, 1), _rule(*ends, 1)),
    ).text

    assert _section(text, "rules") == [_rule(*starts, 0), _rule(*ends, 0)]
    assert _section(text, "state") == [_entry("minter", "fee", "3", "10")]


# A rule matches a change as the received text writes it: an address as its name, a revert as its error, the after
# block's time as its placeholder, a number in its short form.
def test_a_rule_matches_the_change_as_written():
    rules = [
        ("minter", r"owner\(\)", "anchor", r"address\(0\)"),
        ("minter", "ratio", "7", r"reverted Closed\(\)"),
        ("minter", "updatedAt", "1", "<block time>"),
        ("minter", "cap", "5", "1e18"),
    ]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\towner()\t{TOKEN}", f"{MINTER}\tratio\t7", f"{MINTER}\tupdatedAt\t1", f"{MINTER}\tcap\t5"],
            [
                f"{MINTER}\towner()\t0x{'0' * 40}",
                f"{MINTER}\tratio\treverted 0x22222222",
                f"{MINTER}\tupdatedAt\t1764700000",
                f"{MINTER}\tcap\t1000000000000000000",
            ],
        ),
        approved=_with(NAMES_ONLY, "rules", *(_rule(*rule, 0) for rule in rules)),
        placeholders={"1764700000": "<block time>"},
        errors={"0x22222222": ("Closed", ())},
    ).text

    assert _section(text, "rules") == [_rule(*rule, 1) for rule in rules]
    assert _section(text, "state") == []


# Of two rules that match a change, the first in the file takes it.
def test_the_first_rule_that_matches_takes_a_change():
    first, second = ("minter", ".*", ".*", "0"), ("minter", "fee", "3", "0")
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t0"]),
        approved=_with(NAMES_ONLY, "rules", _rule(*first, 1), _rule(*second, 1)),
    ).text

    assert _section(text, "rules") == [_rule(*first, 1), _rule(*second, 0)]


# A rule's patterns are one regular expression over the change's fields: a group one pattern captures can be referred to
# in a later one. A rule that captures the market in the contract and refers to it in both values takes each market's
# own upgrade, and not a minter upgraded to another market's implementation.
def test_a_rule_refers_in_a_later_field_to_a_group_an_earlier_field_captured():
    rule = (r"BTC::([^:]+)::minter", "implementation", r"Minter_v3\(BTC::\1::minter\)", r"Minter_v4\(BTC::\1::minter\)")
    markets = {MINTER: "fxUSD", OTHER: "stETH", KEEPER: "wBTC"}
    names = "".join(f"{_entry(f'BTC::{market}::minter', address)}\n" for address, market in markets.items())
    swapped = {MINTER: "fxUSD", OTHER: "stETH", KEEPER: "fxUSD"}
    text = check_approval.render(
        _readings(
            [f"{address}\timplementation\tMinter_v3(BTC::{market}::minter)" for address, market in markets.items()],
            [f"{address}\timplementation\tMinter_v4(BTC::{market}::minter)" for address, market in swapped.items()],
        ),
        approved=f"names = [\n{names}]\n\nrules = [\n{_rule(*rule, 0)}\n]\n\nstate = [\n]\n",
    ).text

    assert _section(text, "rules") == [_rule(*rule, 2)]
    assert _section(text, "state") == [
        _entry("BTC::wBTC::minter", "implementation", "Minter_v3(BTC::wBTC::minter)", "Minter_v4(BTC::fxUSD::minter)")
    ]


# Each pattern matches its own field in full, as alone: `^` and `$` mean the field's ends.
def test_a_rules_anchored_patterns_match_each_its_own_field():
    rule = ("^minter$", "^fee$", "^3$", "^0$")
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t0"]),
        approved=_with(NAMES_ONLY, "rules", _rule(*rule, 0)),
    ).text

    assert _section(text, "rules") == [_rule(*rule, 1)]
    assert _section(text, "state") == []


# A rule carries its notes, before its line and after it, whatever its count.
def test_a_rule_carries_its_notes_whatever_its_count():
    rule = ("minter", r"balanceOf\(.*\)", ".*", "0")
    approved = _with(NAMES_ONLY, "rules", "  # each balance emptied", _rule(*rule, 1) + " # test_emptiesEveryBalance")
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3"],
            [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0"],
        ),
        approved=approved,
    ).text

    assert _section(text, "rules") == ["  # each balance emptied", _rule(*rule, 2) + " # test_emptiesEveryBalance"]


# A rule that takes a change more or fewer than its approved count fails the comparison, the diff showing the rule.
def test_a_rules_count_other_than_approved_fails(tmp_path: Path):
    rule = ("minter", r"balanceOf\(.*\)", ".*", "0")
    approved = tmp_path / "check.approved.toml"
    approved.write_text(_with(NAMES_ONLY, "rules", _rule(*rule, 1)))
    readings = _readings(
        [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3"],
        [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0"],
    )

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    diff = differs.value.diff.splitlines()
    assert "-" + _rule(*rule, 1) in diff
    assert "+" + _rule(*rule, 2) in diff


def _unescaped(tmp_path: Path, changed: list[str], *rules: str) -> list[str]:
    """What the comparison says of `rules`, from line 7 of an approved file that approves no other change, where the
    readings `changed`, each a contract and a reading, went from 3 to 0: each line less the approved file's path."""
    approved = tmp_path / "check.approved.toml"
    approved.write_text(_with(NAMES_ONLY, "rules", *rules))
    readings = _readings([f"{reading}\t3" for reading in changed], [f"{reading}\t0" for reading in changed])
    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")
    return [str(problem).removeprefix(f"{approved}:") for problem in differs.value.unescaped]


_TEXT_ONLY_ESCAPED = "in a regular expression, a character such as `(` is text only after a backslash"


# A state line's fields copied into a rule are read as regular expressions, where brackets group: the rule takes no
# change. The comparison names the rule at its line, each field to write escaped, and the number of changes the rule
# then takes. A field that matches as written is not named, its own group included.
def test_a_rule_whose_text_is_not_escaped_is_named_with_the_fields_that_take_its_changes(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    approved.write_text(
        _with(NAMES_ONLY, "rules", _rule("pool(One|Two)", "CONFIGURATOR_ROLE()", "(absent)", "[0-9]+", 2))
    )
    readings = _readings([], ["poolOne\tCONFIGURATOR_ROLE()\t16", "poolTwo\tCONFIGURATOR_ROLE()\t16"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    assert [str(problem) for problem in differs.value.unescaped] == [
        f"{approved}:7: the rule takes no change; with `CONFIGURATOR_ROLE\\(\\)` for `CONFIGURATOR_ROLE()`, "
        f"`\\(absent\\)` for `(absent)`, it takes 2: {_TEXT_ONLY_ESCAPED}"
    ]


# A field is shown as a proposed rule writes it: each special character escaped, `.*` and what is escaped already kept.
@pytest.mark.parametrize(
    ("written", "reading", "escaped"),
    [
        ("balanceOf(BTC::.*)", "balanceOf(BTC::a)", r"balanceOf\(BTC::.*\)"),
        ("ratios[0]", "ratios[0]", r"ratios\[0\]"),
        (r"config\(\).ratios[0]", "config().ratios[0]", r"config\(\)\.ratios\[0\]"),
        ("code of *::pool", "code of *::pool", r"code of \*::pool"),
    ],
    ids=["a call", "an index", "partly escaped", "a star"],
)
def test_a_field_not_escaped_is_shown_as_a_proposed_rule_writes_it(
    tmp_path: Path, written: str, reading: str, escaped: str
):
    assert _unescaped(tmp_path, [f"minter\t{reading}"], _rule("minter", written, "3", "0", 1)) == [
        f"7: the rule takes no change; with `{escaped}` for `{written}`, it takes 1: {_TEXT_ONLY_ESCAPED}"
    ]


# The count is of the changes the rule then takes in its place: those an earlier rule takes are not among them.
def test_the_changes_counted_for_a_rule_not_escaped_are_those_no_earlier_rule_takes(tmp_path: Path):
    changed = ["minter\tcount(to a)", "minter\tcount(to b)", "minter\tcount(to c)"]
    first, second = _rule("minter", r"count\(to a\)", "3", "0", 1), _rule("minter", "count(to .*)", "3", "0", 3)

    assert _unescaped(tmp_path, changed, first, second) == [
        "8: the rule takes no change; with `count\\(to .*\\)` for `count(to .*)`, it takes 2: " + _TEXT_ONLY_ESCAPED
    ]


# A rule is named only where escaping makes it take a change: not one that takes changes as written, one whose change
# is not among those read, one whose change an earlier rule takes, or one that then refers to a group no pattern has.
@pytest.mark.parametrize(
    "rules",
    [
        [_rule("minter", r"fee\(\)", "3", "0", 5)],
        [_rule("minter", "gone()", "3", "0", 1)],
        [_rule("minter", ".*", "3", "0", 5), _rule("minter", "fee()", "3", "0", 1)],
        [_rule("minter", "fee()", "3", r"0\1", 1)],
        [],
    ],
    ids=["takes a change", "its change is not read", "an earlier rule takes it", "its group is gone", "no rule"],
)
def test_a_rule_that_escaping_does_not_help_is_not_named(tmp_path: Path, rules: list[str]):
    assert _unescaped(tmp_path, ["minter\tfee()"], *rules) == []


# The changes each rule took are listed for the reviewer, tab-separated, as the received text's values: each rule's
# patterns and count, then its changes, a blank line between rules, a rule that took none alone. The listing is written
# when the comparison fails too.
def test_the_changes_each_rule_took_are_listed(tmp_path: Path):
    emptied, unused = ("minter", r"balanceOf\(.*\)", ".*", "0"), ("anchor", ".*", ".*", ".*")
    approved = tmp_path / "check.approved.toml"
    approved.write_text(_with(NAMES_ONLY, "rules", _rule(*emptied, 2), _rule(*unused, 0)))
    ruled = tmp_path / "ruled.tsv"
    readings = _readings(
        [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf({HOLDER})\t3", f"{MINTER}\tfee\t3"],
        [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf({HOLDER})\t0", f"{MINTER}\tfee\t4"],
    )

    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(readings, approved, ruled)

    assert ruled.read_text() == (
        "\t".join([*emptied, "2"])
        + "\nminter\tbalanceOf(address(3c3c))\t3\t0\nminter\tbalanceOf(a)\t5\t0\n\n"
        + "\t".join([*unused, "0"])
        + "\n"
    )


# Changes that differ only in one address their reading names, the rest the same, are proposed as one rule: each field
# escaped, the address's name as `.*`, as a rule written by hand has it. A change of the same reading to another value
# stays a line.
def test_changes_that_differ_in_one_address_their_reading_names_are_proposed_as_one_rule():
    holders = (HOLDER, OTHER, KEEPER)
    text = check_approval.render(
        _readings([], [*(f"{TOKEN}\tmintedBy({holder})\t0" for holder in holders), f"{TOKEN}\tmintedBy({MINTER})\t5"]),
        approved=NAMES_ONLY,
        propose_rules=True,
    ).text

    assert _section(text, "rules") == [_rule("anchor", r"mintedBy\(.*\)", r"\(absent\)", "0", 3) + " # proposed"]
    assert _section(text, "state") == [_entry("anchor", "mintedBy(minter)", "(absent)", "5")]


# Changes that differ only in one part of their contract's name are proposed as one rule: the part as `.*`; where it
# occurs again as a word of its own, in a value, captured `(.*)` where it first occurs, in the contract, and referred
# to as `\1` after. The rule taking more changes is proposed first.
def test_changes_that_differ_in_one_part_of_their_contracts_name_are_proposed_as_one_rule():
    markets = {MINTER: "fxUSD", OTHER: "stETH", KEEPER: "wBTC"}
    names = "".join(f"{_entry(f'BTC::{market}::minter', address)}\n" for address, market in markets.items())
    upgraded = {MINTER: "fxUSD", OTHER: "stETH"}
    implementation = "ERC-1967 implementation"

    def upgraded_to(version: int) -> list[str]:
        """Each upgraded minter's implementation, of `version`, as its reading."""
        return [
            f"{address}\t{implementation}\tMinter_v{version}(BTC::{market}::minter) (Minter_v{version})"
            for address, market in upgraded.items()
        ]

    text = check_approval.render(
        _readings(
            [*upgraded_to(3), *(f"{address}\tpaused()\tfalse" for address in markets)],
            [*upgraded_to(4), *(f"{address}\tpaused()\ttrue" for address in markets)],
        ),
        approved=f"names = [\n{names}]\n\nrules = [\n]\n\nstate = [\n]\n",
        propose_rules=True,
    ).text

    assert _section(text, "rules") == [
        _rule("BTC::.*::minter", r"paused\(\)", "false", "true", 3) + " # proposed",
        _rule(
            "BTC::(.*)::minter",
            implementation,
            r"Minter_v3\(BTC::\1::minter\) \(Minter_v3\)",
            r"Minter_v4\(BTC::\1::minter\) \(Minter_v4\)",
            2,
        )
        + " # proposed",
    ]
    assert _section(text, "state") == []


# A proposed rule escapes a field's text only where re treats a character as special, `. ^ $ * + ? { } [ ] \ | ( )`, as
# its documentation lists them: a space, a hyphen, a `#` and the rest are written as they are, and the rule takes
# the changes it was proposed for.
def test_a_proposed_rule_escapes_only_the_characters_re_treats_as_special():
    reading = r"a.b^c$d*e+f?g{h}i[j]k\l|m n-o#p~q&r"
    text = check_approval.render(
        _readings([], [f"{TOKEN}\t{reading}({holder})\t1" for holder in (HOLDER, OTHER)]),
        approved=NAMES_ONLY,
        propose_rules=True,
    ).text

    assert _section(text, "rules") == [
        _rule("anchor", r"a\.b\^c\$d\*e\+f\?g\{h\}i\[j\]k\\l\|m n-o#p~q&r\(.*\)", r"\(absent\)", "1", 2) + " # proposed"
    ]
    assert _section(text, "state") == []


# A change two proposals describe goes to the one taking more changes, proposed first; the other is proposed only while
# two changes are left to it.
def test_a_change_two_proposals_describe_goes_to_the_larger():
    pools = {MINTER: "P::a::pool", OTHER: "P::b::pool"}
    names = "".join(f"{_entry(pool, address)}\n" for address, pool in pools.items())
    held = [f"{MINTER}\tbalanceOf({holder})" for holder in (HOLDER, KEEPER, NEAR_HOLDER)]
    held.append(f"{OTHER}\tbalanceOf({HOLDER})")
    text = check_approval.render(
        _readings([f"{line}\t5" for line in held], [f"{line}\t0" for line in held]),
        approved=f"names = [\n{names}]\n\nrules = [\n]\n\nstate = [\n]\n",
        propose_rules=True,
    ).text

    assert _section(text, "rules") == [_rule("P::a::pool", r"balanceOf\(.*\)", "5", "0", 3) + " # proposed"]
    assert _section(text, "state") == [_entry("P::b::pool", "balanceOf(address(3c3c))", "5", "0")]


# A change an earlier proposed rule's patterns match is that rule's, though its set did not hold it: each pool's rule,
# `balanceOf\(.*\)`, takes the pool's read of its own balance too, so the set those reads make, `(.*)` and
# `balanceOf\(\1\)`, is left no change, and no rule is proposed for it.
def test_no_rule_is_proposed_for_changes_an_earlier_proposed_rule_takes():
    pools = {MINTER: "P::a::pool", OTHER: "P::b::pool"}
    names = "".join(f"{_entry(pool, address)}\n" for address, pool in pools.items())
    held = [f"{pool}\tbalanceOf({holder})" for pool in pools for holder in (HOLDER, KEEPER, NEAR_HOLDER, pool)]
    text = check_approval.render(
        _readings([f"{line}\t5" for line in held], [f"{line}\t0" for line in held]),
        approved=f"names = [\n{names}]\n\nrules = [\n]\n\nstate = [\n]\n",
        propose_rules=True,
    ).text

    assert _section(text, "rules") == [
        _rule("P::a::pool", r"balanceOf\(.*\)", "5", "0", 4) + " # proposed",
        _rule("P::b::pool", r"balanceOf\(.*\)", "5", "0", 4) + " # proposed",
    ]
    assert _section(text, "state") == []


# A change to a value the config names gets that name as a note, unless the approved file holds a note for it; values
# that many settings share (0, 1, true, false, 1e18) get none.
def test_a_changed_line_whose_value_the_config_names_gets_that_note():
    before = [f"{MINTER}\tfee\t3", f"{MINTER}\tratio\t5", f"{MINTER}\tcount\t9", f"{MINTER}\tlimit\t2"]
    after = [f"{MINTER}\tfee\t4", f"{MINTER}\tratio\t5", f"{MINTER}\tcount\t0", f"{MINTER}\tlimit\t7"]
    suggestions = check_approval.suggestions(
        before,
        after,
        config={"4": "ConfigX.fee()", "5": "ConfigX.ratio()", "0": "ConfigX.zero()", "7": "ConfigX.limit()"},
    )
    text = check_approval.render(
        _readings([*before, f"{MINTER}\tpeggedTokenBalance()\t5"], [*after, f"{MINTER}\tpeggedTokenBalance()\t7"]),
        approved=APPROVED,
        suggestions={**suggestions, f"{MINTER}\tpeggedTokenBalance()": "ConfigX.limit()"},
    ).text

    assert suggestions == {f"{MINTER}\tfee": "ConfigX.fee()", f"{MINTER}\tlimit": "ConfigX.limit()"}
    assert _section(text, "state") == [
        _entry("minter", "count", "9", "0"),
        _entry("minter", "fee", "3", "4") + " # = ConfigX.fee()",
        _entry("minter", "limit", "2", "7") + " # = ConfigX.limit()",
        "  # the minter's records",
        _entry("minter", "peggedTokenBalance()", "5", "7") + " # all redeemed",
        "  # nothing else moves",
    ]


# Notes, on their own line or after an entry, take no part in the comparison; nor do blank lines.
def test_notes_on_their_own_line_or_after_a_line_are_ignored(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    ruled = tmp_path / "ruled.tsv"
    readings = _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"])
    approved.write_text(
        f"# a note\nnames = [\n{_entry('minter', MINTER)}\n\n]\nrules = [\n]\nstate = [\n  # why\n"
        f"{_entry('minter', 'fee', '3', '4')} # = ConfigX.fee()\n]\n"
    )

    check_approval.verify_check(readings, approved, ruled)
    approved.write_text(
        f"names = [\n{_entry('minter', MINTER)}\n]\nrules = [\n]\nstate = [\n"
        f"{_entry('minter', 'fee', '3', '5')} # = ConfigX.fee()\n]\n"
    )
    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(readings, approved, ruled)


# The comparison reads the entries' values: tabs or spaces between fields, either kind of quote and a missing last
# comma take no part, so an editor that turns a typed tab into spaces changes nothing.
def test_the_comparison_reads_values_whatever_the_spacing_and_quoting(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    approved.write_text(_with(NAMES_ONLY, "state", "\t[ \"minter\",'fee',   '3' ,\t\"4\" ]"))

    check_approval.verify_check(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"]), approved, tmp_path / "ruled.tsv"
    )

    assert not (tmp_path / "check.received.toml").exists()


# The path an approved file is refused under, as a check gives it: relative to the folder the command runs in
APPROVED_FILE = "script/verify/check.approved.toml"


def _refusals(approved: str, kinds: Mapping[str, str]) -> list[str]:
    """Each problem of the file `APPROVED_FILE` holding `approved`, as it is printed: `<file>:<line>: <problem>`, which
    VS Code's terminal opens at the line, or `<file>: <problem>` for one that is of no line."""
    return [str(problem) for problem in check_approval.problems(APPROVED_FILE, approved, kinds)]


# A file that is not TOML is refused at the line the parser stopped at, with the parser's account, its column in it.
def test_an_approved_file_that_is_not_toml_is_refused_with_where_the_parser_stopped():
    approved = APPROVED.replace("'5', '0'],", "'5' '0'],")

    (found,) = _refusals(approved, {})

    assert found.startswith(f"{APPROVED_FILE}:12: not valid TOML: ")
    assert "(at line 12, column " in found


# A file the parser read to its end, still inside an array, stopped at no line: it is refused by its name alone.
def test_an_approved_file_that_ends_inside_an_array_is_refused_by_its_name():
    (found,) = _refusals("names = [\n", {})

    assert found.startswith(f"{APPROVED_FILE}: not valid TOML: ")


# Each entry is on a line of its own, so a line copied across in a diff tool is one whole entry: a line holding two
# entries, or part of one, is refused, quoting the line.
def test_an_entry_not_on_a_line_of_its_own_is_refused():
    approved = _with(
        NAMES_ONLY,
        "state",
        "  ['minter', 'fee', '3', '4'], ['minter', 'limit', '2', '7'],",
        "  ['minter', 'cap', '1',",
        "    '2'],",
    )
    refusal = "not one whole entry; each entry is written on a line of its own"

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:10: `['minter', 'fee', '3', '4'], ['minter', 'limit', '2', '7'],`: {refusal}",
        f"{APPROVED_FILE}:11: `['minter', 'cap', '1',`: {refusal}",
        f"{APPROVED_FILE}:12: `'2'],`: {refusal}",
    ]


# A rule is written as its four patterns, strings, then its count, a whole number from 0: a pattern missing, a count
# in quotes, a count below 0 and a rule written with named fields are each refused, quoting the line and saying how a
# rule is written.
def test_a_rule_not_written_as_four_patterns_and_a_count_is_refused():
    lines = [
        "['minter', 'fee', '3', 1],",
        "['minter', 'fee', '3', '0', '1'],",
        "['minter', 'fee', '3', '0', -1],",
        "{ contract = 'minter', reading = 'fee', before = '3', after = '0', taken = 1 },",
    ]
    approved = _with(NAMES_ONLY, "rules", *(f"  {line}" for line in lines))
    refusal = (
        "a rule is written ['<contract>', '<reading>', '<value before>', '<value after>', <how many changes it "
        "took>], each but the count a regular expression"
    )

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:{7 + index}: `{line}`: {refusal}" for index, line in enumerate(lines)
    ]


# A section missing, or one the check has not, is refused, saying how a section is written and which there are: a
# batch's check has a section for each kind of execution line, and none named `execution`. A missing one is of no line.
def test_a_missing_or_unknown_section_is_refused():
    approved = NAMES_ONLY.replace("rules = [\n", "rule = [\n") + "\nexecution = [\n]\n"

    assert _refusals(approved, TRANSFERS) == [
        f"{APPROVED_FILE}: no `rules` section: a section is written `rules = [`, an entry a line, then `]`",
        f"{APPROVED_FILE}: no `transfers` section: a section is written `transfers = [`, an entry a line, then `]`",
        f"{APPROVED_FILE}:6: `rule = [`: no section; the sections are names, rules, state, transfers",
        f"{APPROVED_FILE}:12: `execution = [`: no section; the sections are names, rules, state, transfers",
    ]


# An execution line is written as strings, as many as the columns its section's opening note names: a transfer of
# three fields, and one with its amount a number, are refused, quoting the line and the kind's columns.
def test_an_execution_line_not_written_as_its_kinds_fields_is_refused():
    lines = ["['anchor', 'minter', '7'],", "['anchor', 'minter', 'anchor', 7],"]
    approved = _with(f"{NAMES_ONLY}\ntransfers = [\n]\n", "transfers", *(f"  {line}" for line in lines))
    refusal = "a line of `transfers` is written ['<token>', '<from>', '<to>', '<amount in wei>']"

    assert _refusals(approved, TRANSFERS) == [
        f"{APPROVED_FILE}:{13 + index}: `{line}`: {refusal}" for index, line in enumerate(lines)
    ]


# An approved file that holds an address outside its names is refused before any comparison, naming the line.
def test_an_approved_file_with_an_address_outside_its_names_is_refused():
    approved = _with(f"{APPROVED}\ntransfers = [\n]\n", "transfers", f"  ['anchor', '{HOLDER}', 'minter', '7'],")

    assert _refusals(approved, TRANSFERS) == [
        f"{APPROVED_FILE}:17: holds the address {HOLDER}: an approved file writes each address as its name"
    ]


# An approved file whose names map a name twice, or an address twice, is refused, naming both lines, each with its
# file.
def test_an_approved_file_mapping_a_name_or_an_address_twice_is_refused():
    approved = _with(APPROVED, "names", _entry("minter", HOLDER), _entry("holder", TOKEN))

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:5: names minter again, which {APPROVED_FILE}:3 names",
        f"{APPROVED_FILE}:6: maps {TOKEN} again, which {APPROVED_FILE}:4 maps",
    ]


# A state entry that is not a change, four strings, is refused, quoting the line: a file of the whole state after is
# no approved file, and a number without quotes is not a value as a check writes it.
def test_an_approved_state_line_that_is_not_a_change_is_refused():
    approved = _with(APPROVED.replace("'5', '0'],", "'0'],"), "state", "  ['minter', 'fee', 3, 4],")
    change = "a change is written ['<contract>', '<reading>', '<value before>', '<value after>']"

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:11: `['minter', 'fee', 3, 4],`: {change}",
        f"{APPROVED_FILE}:13: `['minter', 'peggedTokenBalance()', '0'],`: {change}",
    ]


# A rule whose pattern is not a regular expression is refused, naming the line, the pattern and what `re` found.
def test_an_approved_rules_pattern_that_is_not_a_regular_expression_is_refused():
    approved = _with(APPROVED, "rules", _rule("minter", "balanceOf(", ".*", "0", 1))

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:8: `balanceOf(` is not a regular expression: missing ), unterminated subpattern at position 9"
    ]


# A pattern can refer to a group an earlier pattern of its rule captured, by number or by name.
def test_an_approved_rule_may_refer_to_a_group_an_earlier_pattern_captured():
    approved = _with(
        APPROVED,
        "rules",
        _rule("(min)ter", "fee", r"\1", ".*", 1),
        _rule("(?P<contract>min)ter", "fee", ".*", "(?P=contract)", 1),
    )

    assert _refusals(approved, {}) == []


# Each pattern is a regular expression on its own, given its rule's earlier ones: one unbalanced alone is refused, at
# its own position, though the rule's patterns together balance. The patterns after it are not read.
def test_an_approved_rules_pattern_unbalanced_alone_is_refused_though_the_rule_balances():
    approved = _with(APPROVED, "rules", _rule("minter", "fee(", ")", "0", 1))

    assert _refusals(approved, {}) == [
        f"{APPROVED_FILE}:8: `fee(` is not a regular expression: missing ), unterminated subpattern at position 3"
    ]


# An approved file with problems is refused before its names and notes are read, so a name without its address is
# reported, not met as a crash; the refusal gives each problem on a line of its own, under the path given for the file.
def test_an_approved_file_with_problems_is_refused_before_it_is_read_each_problem_listed(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    approved.write_text(
        APPROVED.replace(f"['anchor', '{TOKEN}'],", "['anchor'],").replace("'5', '0'],", f"'5', '{HOLDER}'],")
    )

    with pytest.raises(check_approval.ApprovedFileRefused) as refused:
        check_approval.verify_check(_readings([], []), approved, tmp_path / "ruled.tsv")

    assert str(refused.value) == (
        f"{approved}:4: `['anchor'],`: a name is written ['<name>', '<its address>']\n"
        f"{approved}:12: holds the address {HOLDER}: an approved file writes each address as its name"
    )


# With no approved file the comparison fails, leaving the received text, every change, where the reviewer approves it
# by moving it to the approved file's name; nothing writes the approved file.
def test_a_missing_approved_file_fails_with_every_change_received_and_is_not_written(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    readings = _batch([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv", proposals={MINTER: "minter"})

    assert not approved.exists()
    assert isinstance(differs.value, check_approval.NoApprovedFile)
    assert differs.value.received.read_text() == (
        f"{NAMES}\n{_entry('minter', MINTER)} # proposed\n]\n\n{RULES}\n]\n\n{STATE}\n"
        f"{_entry('minter', 'peggedTokenBalance()', '5', '0')}\n]\n\n"
        "transfers = [ # token, from, to, amount in wei\n]\n"
    )


# With no approved file the comparison fails even when the check read no change: no change is approved until a reviewer
# approves the received text, its sections empty.
def test_a_missing_approved_file_fails_when_nothing_changed(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    readings = _batch([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t5"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    assert not approved.exists()
    assert differs.value.received.read_text() == (
        f"{NAMES}\n]\n\n{RULES}\n]\n\n{STATE}\n]\n\ntransfers = [ # token, from, to, amount in wei\n]\n"
    )


# A difference from the approved file fails, leaving the received file beside it for the reviewer, and giving the
# unified diff of the approved file and the received text.
def test_verify_fails_on_a_difference_leaving_the_received_file(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    approved.write_text(APPROVED)
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    received = tmp_path / "check.received.toml"
    assert differs.value.received == received
    assert received.read_text() == check_approval.render(readings, APPROVED).text
    diff = differs.value.diff.splitlines()
    assert diff[:2] == [f"--- {approved}", f"+++ {received}"]
    assert "-" + _entry("minter", "peggedTokenBalance()", "5", "0") + " # all redeemed" in diff
    assert "+" + _entry("minter", "peggedTokenBalance()", "5", "3") + " # all redeemed" in diff


# An approved file holding the received lines passes whatever its notes, and the received file a failed run left is
# gone.
def test_verify_passes_once_approved_whatever_the_notes(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])
    text = check_approval.render(readings, APPROVED).text
    approved.write_text(text.replace("'3'], # all redeemed", "'3'], # two redeemed, by design"))
    received = tmp_path / "check.received.toml"
    received.write_text(text)

    check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    assert not received.exists()


# Rules are proposed only when there is no approved file: against an approved file each change is a line, so a
# proposal the reviewer deleted is not proposed again.
def test_rules_are_proposed_only_with_no_approved_file(tmp_path: Path):
    readings = _readings([], [f"{TOKEN}\tmintedBy({HOLDER})\t0", f"{TOKEN}\tmintedBy({OTHER})\t0"])
    held = tmp_path / "held.approved.toml"
    held.write_text(NAMES_ONLY)

    with pytest.raises(check_approval.NoApprovedFile) as missing:
        check_approval.verify_check(
            readings, tmp_path / "missing.approved.toml", tmp_path / "ruled.tsv", proposals={TOKEN: "anchor"}
        )
    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, held, tmp_path / "ruled.tsv")

    proposed = missing.value.received.read_text()
    assert _section(proposed, "rules") == [_rule("anchor", r"mintedBy\(.*\)", r"\(absent\)", "0", 2) + " # proposed"]
    assert _section(proposed, "state") == []
    assert _section(differs.value.received.read_text(), "rules") == []
    assert _section(differs.value.received.read_text(), "state") == [
        _entry("anchor", "mintedBy(address(3c3c))", "(absent)", "0"),
        _entry("anchor", "mintedBy(address(6666))", "(absent)", "0"),
    ]


# The received file, its proposals among its rules, moved to the approved file's name passes the next run: the
# proposals, approved, take the same changes, and nothing is proposed again.
def test_the_received_file_with_its_proposals_moved_to_the_approved_file_passes(tmp_path: Path):
    approved = tmp_path / "check.approved.toml"
    readings = _readings(
        [],
        [f"{TOKEN}\tmintedBy({holder})\t0" for holder in (HOLDER, OTHER, KEEPER)] + [f"{TOKEN}\tmintedBy({MINTER})\t5"],
    )
    with pytest.raises(check_approval.NoApprovedFile) as missing:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv", proposals={TOKEN: "anchor"})
    missing.value.received.rename(approved)

    check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    assert _section(approved.read_text(), "rules") == [
        _rule("anchor", r"mintedBy\(.*\)", r"\(absent\)", "0", 3) + " # proposed"
    ]
    assert not missing.value.received.exists()
