"""Tests for bin/check_approval.py: a check's state after a batch, written for approval with every address named, and
compared with the file a reviewer approved, notes ignored."""

from pathlib import Path

import pytest

import check_approval
from check_approval import Readings

MINTER = "0x" + "11" * 20
TOKEN = "0x" + "2b" * 20
HOLDER = "0x" + "3c" * 20
OTHER = "0x" + "66" * 20
IMPLEMENTATION = "0x" + "44" * 20

APPROVED = (
    "# GOLD's emptying, approved\n"
    "names\n"
    f"minter\t{MINTER}\n"
    f"anchor\t{TOKEN}\n"
    "state\n"
    "# the minter's records\n"
    "minter\tpeggedTokenBalance()\t0\t# all redeemed\n"
    "execution\n"
)


def _readings(state: list[str], execution: tuple[str, ...] = ()) -> Readings:
    return Readings(state=state, execution=list(execution))


# The received text writes each address the approved file's names map as its name, in the state and the execution,
# whatever the address's case.
def test_the_received_text_names_each_address_the_approved_file_maps():
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tpeggedTokenBalance()\t0", f"{MINTER}\tPEGGED_TOKEN()\t0x{TOKEN[2:].upper()}"],
            [f"transfer\t{TOKEN}\t{MINTER}\t{TOKEN}\t7"],
        ),
        approved=APPROVED,
    )

    assert "minter\tPEGGED_TOKEN()\tanchor" in text.splitlines()
    assert "transfer\tanchor\tminter\tanchor\t7" in text.splitlines()
    assert MINTER not in text.split("state\n")[1]


# An address the approved file does not name gets a proposed name, listed in the names with a note saying so: the
# listing's name where it has one, otherwise `address-<n>` in the order the addresses first appear, whatever their
# case.
def test_an_address_the_approved_file_lacks_gets_a_proposed_name():
    text = check_approval.render(
        _readings(
            [
                f"minter\tbalanceOf({HOLDER})\t0",
                f"minter\tbalanceOf(0x{HOLDER[2:].upper()})\t0",
                f"minter\tbalanceOf({OTHER})\t1",
                f"minter\timplementation\t{IMPLEMENTATION} (Minter_v2)",
            ]
        ),
        approved=APPROVED,
        proposals={IMPLEMENTATION: "Minter_v2"},
    )

    lines = text.splitlines()
    assert lines[2:7] == [
        f"minter\t{MINTER}",
        f"anchor\t{TOKEN}",
        f"address-1\t{HOLDER}\t# proposed",
        f"address-2\t{OTHER}\t# proposed",
        f"Minter_v2\t{IMPLEMENTATION}\t# proposed",
    ]
    assert lines.count("minter\tbalanceOf(address-1)\t0") == 2
    assert "minter\tbalanceOf(address-2)\t1" in lines
    assert "minter\timplementation\tMinter_v2 (Minter_v2)" in lines


# Each line of the received text carries the notes the approved file holds for it: a state line by its contract and
# reading, whatever its value; a name by the name; a section by its word; the notes before a line and after it.
def test_the_received_text_carries_each_note_to_its_line():
    text = check_approval.render(_readings([f"{MINTER}\tpeggedTokenBalance()\t5"]), approved=APPROVED)

    assert text == (
        "# GOLD's emptying, approved\n"
        "names\n"
        f"minter\t{MINTER}\n"
        f"anchor\t{TOKEN}\n"
        "state\n"
        "# the minter's records\n"
        "minter\tpeggedTokenBalance()\t5\t# all redeemed\n"
        "execution\n"
    )


# The after block's number and time are written `<block>` and `<block time>` in a value, as whole numbers only, so a
# file approved on a rehearsal checks the run on mainnet.
def test_the_after_blocks_number_and_time_are_written_as_placeholders():
    text = check_approval.render(
        _readings(
            [
                f"{MINTER}\tupdatedAt\t1764700000",
                f"{MINTER}\tpaused\tat block 26537014",
                f"{MINTER}\tsupply\t265370140",
            ]
        ),
        approved=APPROVED,
        placeholders={"26537014": "<block>", "1764700000": "<block time>"},
    )

    lines = text.splitlines()
    assert "minter\tupdatedAt\t<block time>" in lines
    assert "minter\tpaused\tat block <block>" in lines
    assert "minter\tsupply\t265370140" in lines


# A state line whose value changed from the before state to one the config names gets that name as a note, unless the
# approved file holds a note for it; values that many settings share (0, 1, true, false, 1e18) get none.
def test_a_changed_line_whose_value_the_config_names_gets_that_note():
    suggestions = check_approval.suggestions(
        before=[f"{MINTER}\tfee\t3", f"{MINTER}\tratio\t5", f"{MINTER}\tcount\t9", f"{MINTER}\tlimit\t2"],
        after=[f"{MINTER}\tfee\t4", f"{MINTER}\tratio\t5", f"{MINTER}\tcount\t0", f"{MINTER}\tlimit\t7"],
        config={"4": "ConfigX.fee()", "5": "ConfigX.ratio()", "0": "ConfigX.zero()", "7": "ConfigX.limit()"},
    )
    text = check_approval.render(
        _readings(
            [f"{MINTER}\tfee\t4", f"{MINTER}\tratio\t5", f"{MINTER}\tcount\t0", f"{MINTER}\tpeggedTokenBalance()\t7"]
        ),
        approved=APPROVED,
        suggestions={**suggestions, f"{MINTER}\tpeggedTokenBalance()": "ConfigX.limit()"},
    )

    lines = text.splitlines()
    assert suggestions == {f"{MINTER}\tfee": "ConfigX.fee()", f"{MINTER}\tlimit": "ConfigX.limit()"}
    assert "minter\tfee\t4\t# = ConfigX.fee()" in lines
    assert "minter\tratio\t5" in lines
    assert "minter\tcount\t0" in lines
    assert "minter\tpeggedTokenBalance()\t7\t# all redeemed" in lines


# Notes, on their own line or after a line's last field, take no part in the comparison; nor do blank lines.
def test_notes_on_their_own_line_or_after_a_line_are_ignored(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    text = "names\nstate\nminter\tfee\t4\nexecution\n"
    approved.write_text("# a note\nnames\n\nstate\n# why\nminter\tfee\t4\t# = ConfigX.fee()\nexecution\n")

    check_approval.verify_check(text, approved, seed="")
    approved.write_text("names\nstate\nminter\tfee\t5\t# = ConfigX.fee()\nexecution\n")
    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(text, approved, seed="")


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


# With no approved file, one is first written from the before state, so the diff a reviewer sees is the batch's
# changes; the comparison then fails until the reviewer approves the received text.
def test_with_no_approved_file_one_is_written_from_the_before_state(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    before = check_approval.render(_readings([f"{MINTER}\tpeggedTokenBalance()\t5"]), proposals={MINTER: "minter"})
    after = check_approval.render(_readings([f"{MINTER}\tpeggedTokenBalance()\t0"]), proposals={MINTER: "minter"})

    with pytest.raises(check_approval.NotApproved):
        check_approval.verify_check(after, approved, seed=before)

    assert approved.read_text() == before
    assert (tmp_path / "check.received.tsv").read_text() == after


# A difference from the approved file fails, leaving the received file beside it for the reviewer, and giving the
# unified diff of the approved file and the received text.
def test_verify_fails_on_a_difference_leaving_the_received_file(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    approved.write_text(APPROVED)
    text = check_approval.render(_readings([f"{MINTER}\tpeggedTokenBalance()\t3"]), approved=APPROVED)

    with pytest.raises(check_approval.NotApproved) as differs:
        check_approval.verify_check(text, approved, seed="")

    received = tmp_path / "check.received.tsv"
    assert differs.value.received == received
    assert received.read_text() == text
    diff = differs.value.diff.splitlines()
    assert diff[:2] == [f"--- {approved}", f"+++ {received}"]
    assert "-minter\tpeggedTokenBalance()\t0\t# all redeemed" in diff
    assert "+minter\tpeggedTokenBalance()\t3\t# all redeemed" in diff


# An approved file holding the received lines passes whatever its notes, and the received file a failed run left is
# gone.
def test_verify_passes_once_approved_whatever_the_notes(tmp_path: Path):
    approved = tmp_path / "check.approved.tsv"
    text = check_approval.render(_readings([f"{MINTER}\tpeggedTokenBalance()\t3"]), approved=APPROVED)
    approved.write_text(text.replace("\t3\t# all redeemed", "\t3\t# three left, by design"))
    received = tmp_path / "check.received.tsv"
    received.write_text(text)

    check_approval.verify_check(text, approved, seed="")

    assert not received.exists()
