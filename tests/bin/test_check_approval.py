"""Tests for bin/check_approval.py: the changes a check read between its two points, written for approval with every
address named, less those the approved file's rules take, and compared with the file a reviewer approved, notes
ignored."""

import json
from pathlib import Path

import pytest

import check_approval
from check_approval import Readings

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

APPROVED = (
    "# GOLD's emptying, approved\n"
    "names\n"
    f"minter\t{MINTER}\n"
    f"anchor\t{TOKEN}\n"
    "rules\n"
    "state\n"
    "# the minter's records\n"
    "minter\tpeggedTokenBalance()\t5\t0\t# all redeemed\n"
    "execution\n"
)

NAMES_ONLY = f"names\nminter\t{MINTER}\nanchor\t{TOKEN}\nrules\nstate\nexecution\n"

# Each section's word as the received text writes it: followed by what its lines' fields hold
NAMES = "names\t# name, address"
RULES = (
    "rules\t# contract, reading, value before, value after, each a regular expression matching the whole field;"
    " changes taken"
)
STATE = "state\t# contract, reading, value before, value after"


def _readings(before: list[str], after: list[str], execution: tuple[str, ...] = ()) -> Readings:
    return Readings(before=before, after=after, execution=list(execution), kinds={})


def _between(text: str, first: str, last: str) -> list[str]:
    """The lines of `text` after the line opening the section `first`, before the line opening the section `last`, less
    the blank line that sets `last` apart."""
    lines = text.splitlines()
    words = [line.partition("\t#")[0] for line in lines]
    section = lines[words.index(first) + 1 : words.index(last)]
    return section[:-1] if section[-1:] == [""] else section


def _state(text: str) -> list[str]:
    """The lines of `text`'s state section."""
    return _between(text, "state", "execution")


def _rules(text: str) -> list[str]:
    """The lines of `text`'s rules section."""
    return _between(text, "rules", "state")


def _with_rules(approved: str, *rules: list[str]) -> str:
    """`approved` with `rules`, each a rule's fields, in its rules section."""
    return approved.replace("rules\n", "rules\n" + "".join("\t".join(rule) + "\n" for rule in rules), 1)


# A reading whose value differs between the reference point and the point checked is one line: its contract, its
# reading, its value at the reference point and its value at the point checked.
def test_a_reading_that_changed_is_one_line_with_both_values():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"]), approved=NAMES_ONLY
    ).text

    assert _state(text) == ["minter\tpeggedTokenBalance()\t5\t0"]


# A reading at one point only is written `(absent)` at the other: a view a paused proxy does not answer, a field only
# one implementation's layout names.
def test_a_reading_at_one_point_only_is_absent_at_the_other():
    text = check_approval.render(
        _readings([f"{MINTER}\tcollateralRatio()\t7"], [f"{MINTER}\tPEGGED_TOKEN()\t{TOKEN}"]), approved=NAMES_ONLY
    ).text

    assert _state(text) == ["minter\tPEGGED_TOKEN()\t(absent)\tanchor", "minter\tcollateralRatio()\t7\t(absent)"]


# A reading with the same value at both points is not written: the approved file holds the changes only.
def test_an_unchanged_reading_is_not_written():
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t2"], [f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t9"]),
        approved=NAMES_ONLY,
    ).text

    assert _state(text) == ["minter\tlimit\t2\t9"]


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

    assert [line for line in _state(text) if line] == [
        "minter\tcount\t(absent)\t1",
        "minter\tfee\t3\t4",
        "anchor\ttotalSupply()\t9\t0",
    ]


# A blank line sets each contract's changes apart from the next contract's, before the notes of its first change; the
# comparison ignores it.
def test_each_contracts_changes_are_set_apart_by_a_blank_line(tmp_path: Path):
    readings = _readings(
        [f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t2", f"{TOKEN}\ttotalSupply()\t9"],
        [f"{MINTER}\tfee\t4", f"{MINTER}\tlimit\t7", f"{TOKEN}\ttotalSupply()\t0"],
    )
    approved = NAMES_ONLY.replace("execution\n", "# the anchor's supply\nanchor\ttotalSupply()\t9\t0\nexecution\n")
    approved = approved.replace("state\n", "state\nminter\tfee\t3\t4\nminter\tlimit\t2\t7\n")
    file = tmp_path / "check.approved.tsv"
    file.write_text(approved)

    text = check_approval.render(readings, approved).text
    check_approval.verify_check(readings, file, tmp_path / "ruled.tsv")

    assert _state(text) == [
        "minter\tfee\t3\t4",
        "minter\tlimit\t2\t7",
        "",
        "# the anchor's supply",
        "anchor\ttotalSupply()\t9\t0",
    ]


# The received text writes each address the approved file's names map as its name, in the changes and the execution,
# whatever the address's case.
def test_the_received_text_names_each_address_the_approved_file_maps():
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tpeggedTokenBalance()\t5"],
            [f"{MINTER}\tpeggedTokenBalance()\t0", f"{MINTER}\tPEGGED_TOKEN()\t0x{TOKEN[2:].upper()}"],
            (f"transfer\t{TOKEN}\t{MINTER}\t{TOKEN}\t7",),
        ),
        approved=APPROVED,
    ).text

    assert "minter\tPEGGED_TOKEN()\t(absent)\tanchor" in text.splitlines()
    assert "transfer\tanchor\tminter\tanchor\t7" in text.splitlines()
    assert MINTER not in text.partition("\nstate")[2]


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

    assert _between(text, "names", "rules") == [
        f"minter\t{MINTER}",
        f"anchor\t{TOKEN}",
        f"address(3c3c)\t{HOLDER}\t# proposed",
        f"address(6666)\t{OTHER}\t# proposed",
        f"address(3c3c9)\t{NEAR_HOLDER}\t# proposed",
        f"Minter_v2(2026-03)\t{IMPLEMENTATION}\t# proposed",
    ]
    assert _state(text) == [
        "minter\tbalanceOf(address(3c3c))\t1\t0",
        "minter\tbalanceOf(address(6666))\t(absent)\t1",
        "minter\tguardian()\t(absent)\taddress(3c3c9)",
        "minter\timplementation\tMinter_v2(2026-03) (Minter_v2)\t(absent)",
        "minter\towner()\t(absent)\taddress(3c3c)",
    ]


# A proposal whose name the approved file or an earlier proposal already takes gets `-2`, `-3`, so no name maps two
# addresses.
def test_a_proposal_whose_name_is_taken_gets_a_suffix():
    text = check_approval.render(
        _readings([], [f"{MINTER}\towner()\t{HOLDER}", f"{MINTER}\tpauser()\t{OTHER}"]),
        approved=NAMES_ONLY,
        proposals={HOLDER: "minter", OTHER: "minter"},
    ).text

    assert _state(text) == ["minter\towner()\t(absent)\tminter-2", "minter\tpauser()\t(absent)\tminter-3"]


# The zero address is proposed as `address(0)`, Solidity's own name for it, the one a reviewer reads a burn, a mint or
# an unset field by.
def test_the_zero_address_is_proposed_as_address_0():
    text = check_approval.render(
        _readings([f"{MINTER}\towner()\t{TOKEN}"], [f"{MINTER}\towner()\t0x{'0' * 40}"]), approved=NAMES_ONLY
    ).text

    assert f"address(0)\t0x{'0' * 40}\t# proposed" in text.splitlines()
    assert _state(text) == ["minter\towner()\tanchor\taddress(0)"]


# Each line of the received text carries the notes the approved file holds for it: a change by its contract and
# reading, whatever its values; a name by the name; a section by its word; the notes before a line and after it.
def test_the_received_text_carries_each_note_to_its_line():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"]), approved=APPROVED
    ).text

    expected = APPROVED.replace("\t5\t0\t", "\t5\t3\t")
    headings = (("names", NAMES), ("rules", f"\n{RULES}"), ("state", f"\n{STATE}"), ("execution", "\nexecution"))
    for word, line in headings:
        expected = expected.replace(f"\n{word}\n", f"\n{line}\n", 1)
    assert text == expected


# Each section's word but the first is set apart from the section before by a blank line, above the notes on their
# own lines before the word; the comparison ignores it.
def test_each_section_after_the_first_is_set_apart_by_a_blank_line():
    approved = NAMES_ONLY.replace("state\n", "# what moved\nstate\n")

    text = check_approval.render(_readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"]), approved=approved).text

    assert text == (
        f"{NAMES}\nminter\t{MINTER}\nanchor\t{TOKEN}\n\n{RULES}\n\n# what moved\n{STATE}\nminter\tfee\t3\t4\n\n"
        "execution\n"
    )


# Each section's word is followed by a note of what its lines' fields hold, the execution's by the kinds of its lines,
# so the reviewer reads each column's meaning in the file; with no execution, `execution` stands alone.
def test_each_sections_word_is_followed_by_what_its_fields_hold():
    kinds = {"transfer": "token, from, to, amount in wei", "ether": "from, to, amount in wei"}
    executed = check_approval.render(Readings([], [], [], kinds), approved=NAMES_ONLY).text
    deployed = check_approval.render(_readings([], []), approved=NAMES_ONLY).text

    words = ("names", "rules", "state", "execution")
    assert [line for line in executed.splitlines() if line.partition("\t")[0] in words] == [
        NAMES,
        RULES,
        STATE,
        "execution\t# transfer, token, from, to, amount in wei; ether, from, to, amount in wei",
    ]
    assert deployed.splitlines()[-1] == "execution"


# The note after a section's word is written afresh each run, whatever the approved file holds there, so it never
# describes an older layout; the notes on their own lines before the word are carried.
def test_a_sections_fields_are_written_afresh_and_the_notes_before_it_carried():
    approved = NAMES_ONLY.replace("state\n", "# what moved\nstate\t# contract, reading, value\n")

    text = check_approval.render(_readings([], []), approved=approved).text

    assert f"\n# what moved\n{STATE}\n" in text


# The after block's number and time are written `<block>` and `<block time>` in a value at the point checked, as
# whole numbers only, so a file approved on a rehearsal checks the run on mainnet. A value at the reference point is
# written as read.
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

    assert _state(text) == [
        "minter\tcheckpoint\t26537014\t5",
        "minter\tpaused\tno\tat block <block>",
        "minter\tsupply\t1\t265370140",
        "minter\tupdatedAt\t1764000000\t<block time>",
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

    assert _state(text) == [
        f"minter\tslot 0x05\t0x{0:064x}\t<block time>",
        f"minter\tslot 0x06\t0x{0:064x}\t<block>",
    ]


# A revert whose selector an error of the build has is written as that error with its arguments decoded: an address,
# which is then named, and whole numbers, the after block's time then its placeholder.
def test_a_revert_is_written_as_its_error_with_its_arguments_decoded():
    data = "0xe8c6cb67" + _word(int(TOKEN, 16)) + _word(1796238635) + _word(1796306286) + _word(3600)
    text = check_approval.render(
        _readings([f"{MINTER}\tcollateralRatio()\t7"], [f"{MINTER}\tcollateralRatio()\treverted {data}"]),
        approved=NAMES_ONLY,
        placeholders={"1796306286": "<block time>"},
        errors=STALE_FEED,
    ).text

    assert _state(text) == [
        "minter\tcollateralRatio()\t7\treverted StaleFeedData(anchor, 1796238635, <block time>, 3600)"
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

    assert _state(text) == ["minter\tfee\t1\treverted Refused(true, -5, 0xabcd)", "minter\tlimit\t1\treverted Closed()"]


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

    assert _state(text) == [f"minter\tview{index}()\t1\t{revert}" for index, revert in enumerate(reverts)]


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


# A change whose contract, reading, value before and value after each match a rule's pattern is left out of the state;
# the rule is written with the number of changes it took.
def test_a_change_a_rule_matches_is_left_out_of_the_state_and_counted():
    rule = ["minter", r"balanceOf\(.*\)", "[0-9]+", "0"]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3", f"{MINTER}\tfee\t3"],
            [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0", f"{MINTER}\tfee\t0"],
        ),
        approved=_with_rules(NAMES_ONLY, [*rule, "0"]),
    ).text

    assert _rules(text) == ["\t".join([*rule, "2"])]
    assert _state(text) == ["minter\tfee\t3\t0"]


# Each pattern must match its whole field: neither `1` nor `0` takes a change to 10, and a rule that takes nothing is
# written with 0.
def test_a_rules_patterns_match_each_field_in_full():
    starts, ends = ["minter", "fee", "3", "1"], ["minter", "fee", "3", "0"]
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t10"]),
        approved=_with_rules(NAMES_ONLY, [*starts, "1"], [*ends, "1"]),
    ).text

    assert _rules(text) == ["\t".join([*starts, "0"]), "\t".join([*ends, "0"])]
    assert _state(text) == ["minter\tfee\t3\t10"]


# A rule matches a change as the received text writes it: an address as its name, a revert as its error, the after
# block's time as its placeholder.
def test_a_rule_matches_the_change_as_written():
    rules = [
        ["minter", r"owner\(\)", "anchor", r"address\(0\)"],
        ["minter", "ratio", "7", r"reverted Closed\(\)"],
        ["minter", "updatedAt", "1", "<block time>"],
    ]
    text = check_approval.render(
        _readings(
            [f"{MINTER}\towner()\t{TOKEN}", f"{MINTER}\tratio\t7", f"{MINTER}\tupdatedAt\t1"],
            [
                f"{MINTER}\towner()\t0x{'0' * 40}",
                f"{MINTER}\tratio\treverted 0x22222222",
                f"{MINTER}\tupdatedAt\t1764700000",
            ],
        ),
        approved=_with_rules(NAMES_ONLY, *([*rule, "0"] for rule in rules)),
        placeholders={"1764700000": "<block time>"},
        errors={"0x22222222": ("Closed", ())},
    ).text

    assert _rules(text) == ["\t".join([*rule, "1"]) for rule in rules]
    assert _state(text) == []


# Of two rules that match a change, the first in the file takes it.
def test_the_first_rule_that_matches_takes_a_change():
    first, second = ["minter", ".*", ".*", "0"], ["minter", "fee", "3", "0"]
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t0"]),
        approved=_with_rules(NAMES_ONLY, [*first, "1"], [*second, "1"]),
    ).text

    assert _rules(text) == ["\t".join([*first, "1"]), "\t".join([*second, "0"])]


# A rule carries its notes, before its line and after it, whatever its count.
def test_a_rule_carries_its_notes_whatever_its_count():
    rule = ["minter", r"balanceOf\(.*\)", ".*", "0"]
    approved = NAMES_ONLY.replace(
        "rules\n", "rules\n# each balance emptied\n" + "\t".join([*rule, "1"]) + "\t# test_emptiesEveryBalance\n"
    )
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3"],
            [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0"],
        ),
        approved=approved,
    ).text

    assert _rules(text) == ["# each balance emptied", "\t".join([*rule, "2"]) + "\t# test_emptiesEveryBalance"]


# A rule that takes a change more or fewer than its approved count fails the comparison, the diff showing the rule.
def test_a_rules_count_other_than_approved_fails(tmp_path: Path):
    rule = ["minter", r"balanceOf\(.*\)", ".*", "0"]
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(_with_rules(NAMES_ONLY, [*rule, "1"]))
    readings = _readings(
        [f"{MINTER}\tbalanceOf(a)\t5", f"{MINTER}\tbalanceOf(b)\t3"],
        [f"{MINTER}\tbalanceOf(a)\t0", f"{MINTER}\tbalanceOf(b)\t0"],
    )

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    diff = differs.value.diff.splitlines()
    assert "-" + "\t".join([*rule, "1"]) in diff
    assert "+" + "\t".join([*rule, "2"]) in diff


# The changes each rule took are listed for the reviewer, as the received text writes them: each rule with its count,
# then its changes, a blank line between rules, a rule that took none alone. The listing is written when the
# comparison fails too.
def test_the_changes_each_rule_took_are_listed(tmp_path: Path):
    emptied, unused = ["minter", r"balanceOf\(.*\)", ".*", "0"], ["anchor", ".*", ".*", ".*"]
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(_with_rules(NAMES_ONLY, [*emptied, "2"], [*unused, "0"]))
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
        _readings(
            [*before, f"{MINTER}\tpeggedTokenBalance()\t5"], [*after, f"{MINTER}\tpeggedTokenBalance()\t7"]
        ),
        approved=APPROVED,
        suggestions={**suggestions, f"{MINTER}\tpeggedTokenBalance()": "ConfigX.limit()"},
    ).text

    assert suggestions == {f"{MINTER}\tfee": "ConfigX.fee()", f"{MINTER}\tlimit": "ConfigX.limit()"}
    assert _state(text) == [
        "minter\tcount\t9\t0",
        "minter\tfee\t3\t4\t# = ConfigX.fee()",
        "minter\tlimit\t2\t7\t# = ConfigX.limit()",
        "# the minter's records",
        "minter\tpeggedTokenBalance()\t5\t7\t# all redeemed",
    ]


# Notes, on their own line or after a line's last field, take no part in the comparison; nor do blank lines.
def test_notes_on_their_own_line_or_after_a_line_are_ignored(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    ruled = tmp_path / "ruled.tsv"
    readings = _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"])
    approved.write_text(
        f"# a note\nnames\nminter\t{MINTER}\n\nrules\nstate\n# why\nminter\tfee\t3\t4\t# = ConfigX.fee()\nexecution\n"
    )

    check_approval.verify_check(readings, approved, ruled)
    approved.write_text(f"names\nminter\t{MINTER}\nrules\nstate\nminter\tfee\t3\t5\t# = ConfigX.fee()\nexecution\n")
    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(readings, approved, ruled)


# An approved file that holds an address outside its names is refused before any comparison, naming the line.
def test_an_approved_file_with_an_address_outside_its_names_is_refused():
    approved = APPROVED + f"transfer\tanchor\t{HOLDER}\tminter\t7\n"

    assert check_approval.problems(approved) == [
        f"line 10 holds the address {HOLDER}: an approved file writes each address as its name"
    ]


# An approved file whose names map a name twice, or an address twice, is refused, naming both lines.
def test_an_approved_file_mapping_a_name_or_an_address_twice_is_refused():
    approved = APPROVED.replace("rules\n", f"minter\t{HOLDER}\nholder\t{TOKEN}\nrules\n", 1)

    assert check_approval.problems(approved) == [
        "line 5 names minter again, which line 3 names",
        f"line 6 maps {TOKEN} again, which line 4 maps",
    ]


# A state line that is not a change, a contract, a reading and its two values, is refused, naming the line: a file of
# the whole state after is no approved file.
def test_an_approved_state_line_that_is_not_a_change_is_refused():
    approved = APPROVED.replace("minter\tpeggedTokenBalance()\t5\t0", "minter\tpeggedTokenBalance()\t0")

    assert check_approval.problems(approved) == [
        "line 8 is not a contract, a reading, its value before and its value after"
    ]


# A rule line that is not four patterns and a count is refused, naming the line.
def test_an_approved_rule_line_that_is_not_four_patterns_and_a_count_is_refused():
    approved = _with_rules(APPROVED, ["minter", "fee", "3", "0"], ["minter", "fee", "3", "0", "two"])
    refusal = (
        "is not a rule: a pattern for the contract, the reading, the value before and the value after, then a count"
    )

    assert check_approval.problems(approved) == [f"line 6 {refusal}", f"line 7 {refusal}"]


# A rule whose pattern is not a regular expression is refused, naming the line, the pattern and what `re` found.
def test_an_approved_rules_pattern_that_is_not_a_regular_expression_is_refused():
    approved = _with_rules(APPROVED, ["minter", "balanceOf(", ".*", "0", "1"])

    assert check_approval.problems(approved) == [
        "line 6: `balanceOf(` is not a regular expression: missing ), unterminated subpattern at position 9"
    ]


# An approved file with a problem is refused before its names and notes are read: a names line of one field is
# reported, not met as a crash.
def test_an_approved_file_with_a_bad_names_line_is_refused_before_it_is_read(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(APPROVED.replace(f"anchor\t{TOKEN}\n", "anchor\n"))

    with pytest.raises(check_approval.ApprovedFileRefused) as refused:
        check_approval.verify_check(_readings([], []), approved, tmp_path / "ruled.tsv")

    assert refused.value.found == ["line 4 is not a name and an address"]


# With no approved file, one is written with its four sections and nothing approved; the comparison then fails,
# leaving the received text, every change, beside it, until the reviewer approves it.
def test_a_missing_approved_file_is_written_empty_and_every_change_is_received(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv", proposals={MINTER: "minter"})

    assert approved.read_text() == "names\n\nrules\n\nstate\n\nexecution\n"
    assert differs.value.received.read_text() == (
        f"{NAMES}\nminter\t{MINTER}\t# proposed\n\n{RULES}\n\n{STATE}\nminter\tpeggedTokenBalance()\t5\t0\n\n"
        "execution\n"
    )


# A difference from the approved file fails, leaving the received file beside it for the reviewer, and giving the
# unified diff of the approved file and the received text.
def test_verify_fails_on_a_difference_leaving_the_received_file(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(APPROVED)
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    received = tmp_path / "check.received.tsv"
    assert differs.value.received == received
    assert received.read_text() == check_approval.render(readings, APPROVED).text
    diff = differs.value.diff.splitlines()
    assert diff[:2] == [f"--- {approved}", f"+++ {received}"]
    assert "-minter\tpeggedTokenBalance()\t5\t0\t# all redeemed" in diff
    assert "+minter\tpeggedTokenBalance()\t5\t3\t# all redeemed" in diff


# An approved file holding the received lines passes whatever its notes, and the received file a failed run left is
# gone.
def test_verify_passes_once_approved_whatever_the_notes(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])
    text = check_approval.render(readings, APPROVED).text
    approved.write_text(text.replace("\t3\t# all redeemed", "\t3\t# two redeemed, by design"))
    received = tmp_path / "check.received.tsv"
    received.write_text(text)

    check_approval.verify_check(readings, approved, tmp_path / "ruled.tsv")

    assert not received.exists()
