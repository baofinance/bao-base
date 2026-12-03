"""Tests for bin/check_approval.py: the changes a check read between its two points, written for approval with every
address named, and compared with the file a reviewer approved, notes ignored."""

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
    "state\n"
    "# the minter's records\n"
    "minter\tpeggedTokenBalance()\t5\t0\t# all redeemed\n"
    "execution\n"
)

NAMES_ONLY = f"names\nminter\t{MINTER}\nanchor\t{TOKEN}\nstate\nexecution\n"


def _readings(before: list[str], after: list[str], execution: tuple[str, ...] = ()) -> Readings:
    return Readings(before=before, after=after, execution=list(execution))


def _state(text: str) -> list[str]:
    """The lines of `text`'s state section."""
    lines = text.splitlines()
    return lines[lines.index("state") + 1 : lines.index("execution")]


# A reading whose value differs between the reference point and the point checked is one line: its contract, its
# reading, its value at the reference point and its value at the point checked.
def test_a_reading_that_changed_is_one_line_with_both_values():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"]), approved=NAMES_ONLY
    )

    assert _state(text) == ["minter\tpeggedTokenBalance()\t5\t0"]


# A reading at one point only is written `(absent)` at the other: a view a paused proxy does not answer, a field only
# one implementation's layout names.
def test_a_reading_at_one_point_only_is_absent_at_the_other():
    text = check_approval.render(
        _readings([f"{MINTER}\tcollateralRatio()\t7"], [f"{MINTER}\tPEGGED_TOKEN()\t{TOKEN}"]), approved=NAMES_ONLY
    )

    assert _state(text) == ["minter\tPEGGED_TOKEN()\t(absent)\tanchor", "minter\tcollateralRatio()\t7\t(absent)"]


# A reading with the same value at both points is not written: the approved file holds the changes only.
def test_an_unchanged_reading_is_not_written():
    text = check_approval.render(
        _readings([f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t2"], [f"{MINTER}\tfee\t3", f"{MINTER}\tlimit\t9"]),
        approved=NAMES_ONLY,
    )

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
    )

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

    text = check_approval.render(readings, approved)
    check_approval.verify_check(readings, file)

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
    )

    assert "minter\tPEGGED_TOKEN()\t(absent)\tanchor" in text.splitlines()
    assert "transfer\tanchor\tminter\tanchor\t7" in text.splitlines()
    assert MINTER not in text.split("state\n")[1]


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
    )

    lines = text.splitlines()
    assert lines[: lines.index("state")] == [
        "names",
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
    )

    assert _state(text) == ["minter\towner()\t(absent)\tminter-2", "minter\tpauser()\t(absent)\tminter-3"]


# The zero address is proposed as `address(0)`, Solidity's own name for it, the one a reviewer reads a burn, a mint or
# an unset field by.
def test_the_zero_address_is_proposed_as_address_0():
    text = check_approval.render(
        _readings([f"{MINTER}\towner()\t{TOKEN}"], [f"{MINTER}\towner()\t0x{'0' * 40}"]), approved=NAMES_ONLY
    )

    assert f"address(0)\t0x{'0' * 40}\t# proposed" in text.splitlines()
    assert _state(text) == ["minter\towner()\tanchor\taddress(0)"]


# Each line of the received text carries the notes the approved file holds for it: a change by its contract and
# reading, whatever its values; a name by the name; a section by its word; the notes before a line and after it.
def test_the_received_text_carries_each_note_to_its_line():
    text = check_approval.render(
        _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"]), approved=APPROVED
    )

    assert text == APPROVED.replace("\t5\t0\t", "\t5\t3\t")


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
    )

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
    )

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
    )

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
    )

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
    )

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
    )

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
    readings = _readings([f"{MINTER}\tfee\t3"], [f"{MINTER}\tfee\t4"])
    approved.write_text(
        f"# a note\nnames\nminter\t{MINTER}\n\nstate\n# why\nminter\tfee\t3\t4\t# = ConfigX.fee()\nexecution\n"
    )

    check_approval.verify_check(readings, approved)
    approved.write_text(f"names\nminter\t{MINTER}\nstate\nminter\tfee\t3\t5\t# = ConfigX.fee()\nexecution\n")
    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(readings, approved)


# An approved file that holds an address outside its names is refused before any comparison, naming the line.
def test_an_approved_file_with_an_address_outside_its_names_is_refused():
    approved = APPROVED + f"transfer\tanchor\t{HOLDER}\tminter\t7\n"

    assert check_approval.problems(approved) == [
        f"line 9 holds the address {HOLDER}: an approved file writes each address as its name"
    ]


# An approved file whose names map a name twice, or an address twice, is refused, naming both lines.
def test_an_approved_file_mapping_a_name_or_an_address_twice_is_refused():
    approved = APPROVED.replace("state\n", f"minter\t{HOLDER}\nholder\t{TOKEN}\nstate\n", 1)

    assert check_approval.problems(approved) == [
        "line 5 names minter again, which line 3 names",
        f"line 6 maps {TOKEN} again, which line 4 maps",
    ]


# A state line that is not a change, a contract, a reading and its two values, is refused, naming the line: a file of
# the whole state after is no approved file.
def test_an_approved_state_line_that_is_not_a_change_is_refused():
    approved = APPROVED.replace("minter\tpeggedTokenBalance()\t5\t0", "minter\tpeggedTokenBalance()\t0")

    assert check_approval.problems(approved) == [
        "line 7 is not a contract, a reading, its value before and its value after"
    ]


# An approved file with a problem is refused before its names and notes are read: a names line of one field is
# reported, not met as a crash.
def test_an_approved_file_with_a_bad_names_line_is_refused_before_it_is_read(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(APPROVED.replace(f"anchor\t{TOKEN}\n", "anchor\n"))

    with pytest.raises(check_approval.ApprovedFileRefused) as refused:
        check_approval.verify_check(_readings([], []), approved)

    assert refused.value.found == ["line 4 is not a name and an address"]


# With no approved file, one is written with its three sections and nothing approved; the comparison then fails,
# leaving the received text, every change, beside it, until the reviewer approves it.
def test_a_missing_approved_file_is_written_empty_and_every_change_is_received(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t0"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved, proposals={MINTER: "minter"})

    assert approved.read_text() == "names\nstate\nexecution\n"
    assert differs.value.received.read_text() == (
        f"names\nminter\t{MINTER}\t# proposed\nstate\nminter\tpeggedTokenBalance()\t5\t0\nexecution\n"
    )


# A difference from the approved file fails, leaving the received file beside it for the reviewer, and giving the
# unified diff of the approved file and the received text.
def test_verify_fails_on_a_difference_leaving_the_received_file(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(APPROVED)
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(readings, approved)

    received = tmp_path / "check.received.tsv"
    assert differs.value.received == received
    assert received.read_text() == check_approval.render(readings, APPROVED)
    diff = differs.value.diff.splitlines()
    assert diff[:2] == [f"--- {approved}", f"+++ {received}"]
    assert "-minter\tpeggedTokenBalance()\t5\t0\t# all redeemed" in diff
    assert "+minter\tpeggedTokenBalance()\t5\t3\t# all redeemed" in diff


# An approved file holding the received lines passes whatever its notes, and the received file a failed run left is
# gone.
def test_verify_passes_once_approved_whatever_the_notes(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    readings = _readings([f"{MINTER}\tpeggedTokenBalance()\t5"], [f"{MINTER}\tpeggedTokenBalance()\t3"])
    text = check_approval.render(readings, APPROVED)
    approved.write_text(text.replace("\t3\t# all redeemed", "\t3\t# two redeemed, by design"))
    received = tmp_path / "check.received.tsv"
    received.write_text(text)

    check_approval.verify_check(readings, approved)

    assert not received.exists()
