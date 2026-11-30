"""The `libraries` section of a deployment state file, as run-script and `record-libraries` write it.

The Solidity serializer is the section's other writer: every deploy loads the file and saves it again. So the first test
holds this writer to the bytes that serializer wrote, in a file a Solidity test saves (`test/deployment/
JsonSerialization.t.sol`, `test_save_libraries_theFileThePythonWriterIsTestedAgainst`).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

BIN = Path(__file__).resolve().parents[2] / "bin"
sys.path.insert(0, str(BIN))

from deployment_state import StateFileRefused, main, record_libraries  # noqa: E402

# Written by the Solidity serializer: four libraries, an implementation and a proxy.
SOLIDITY_WRITTEN = BIN.parent / "results" / "deployments" / "JsonSerializerTest::save_libraries.state.json"

CONFIG = "src/minter/library/Config_v1.sol:Config_v1"
ADJUSTMENTS = "src/minter/library/MinterAdjustments_v1.sol:MinterAdjustments_v1"


def state_file(tmp_path: Path, libraries: dict | None = None) -> Path:
    """A state file as a deploy writes one, with one implementation and one proxy, and `libraries` as its section
    when given: none when not, as a file written before the section existed."""
    document = {
        "schemaVersion": 1,
        "version": "v1",
        "saltPrefix": "harbor_v1",
        "network": "mainnet",
        "chainId": 1,
        "baoFactory": "0xD696E56b3A054734d4C6DCBD32E11a278b0EC458",
        "lastUpdated": "2026-03-24T16:46:35Z",
        "implementations": {
            "0x00E03920CaCde8333B58410822a7d3bb9ADAD7e9": {
                "proxy": "ETH::fxUSD::minter",
                "contractSource": "@harbor/minter/Minter_v2.sol",
                "contractType": "Minter_v2",
                "deploymentTime": "2026-03-24T16:46:35Z",
            }
        },
        "proxies": {
            "ETH::fxUSD::minter": {
                "address": "0x2000000000000000000000000000000000000002",
                "implementation": "0x00E03920CaCde8333B58410822a7d3bb9ADAD7e9",
                "salt": "harbor_v1::ETH::fxUSD::minter",
                "deploymentTime": "2026-03-24T16:46:35Z",
            }
        },
    }
    if libraries is not None:
        document = {
            **{key: document[key] for key in list(document)[:8]},
            "libraries": libraries,
            "proxies": document["proxies"],
        }
    path = tmp_path / "harbor_v1.state.json"
    path.write_text(json.dumps(document, indent=2) + "\n")
    return path


def test_the_libraries_are_written_as_the_solidity_renderer_writes_them(tmp_path):
    # The file the Solidity serializer wrote, without its libraries, given them again in another order, at their
    # times, and in lower case: the file the serializer wrote, byte for byte. Sorted by type, then time, then address,
    # each address checksummed, the section between the implementations and the proxies.
    written = SOLIDITY_WRITTEN.read_text()
    document = json.loads(written)
    del document["libraries"]
    path = tmp_path / "libraries.state.json"
    path.write_text(json.dumps(document, indent=2) + "\n")

    record_libraries(
        path,
        [
            f"{CONFIG}:0x8c4c0d42757bb5c1d8eacc300c10c8ed087ac07f",
            f"{CONFIG}:0x8298201758b6d75ec40c5335c4f4ea3fe33a86e9",
        ],
        "2024-01-01T00:00:00Z",
    )
    record_libraries(path, [f"{ADJUSTMENTS}:0x410d41a753b634ffaff33e27cede5ee22439f0fc"], "2023-01-01T00:00:00Z")
    record_libraries(path, [f"{CONFIG}:0xc09238cce03e5b90ed08360bcbbec023b456bfdb"], "2023-06-01T00:00:00Z")

    assert path.read_text() == written


def test_a_file_without_the_section_gains_it_after_the_implementations(tmp_path):
    # A file a deploy wrote before the section existed. Every other section is where it was, and holds what it held.
    path = state_file(tmp_path)
    before = json.loads(path.read_text())

    added = record_libraries(path, [f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"])

    after = json.loads(path.read_text())
    assert added == [f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"]
    assert list(after) == [*list(before)[:8], "libraries", "proxies"]
    assert {key: value for key, value in after.items() if key != "libraries"} == before
    assert after["libraries"] == {
        "0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB": {
            "contractSource": "src/minter/library/Config_v1.sol",
            "contractType": "Config_v1",
            "deploymentTime": "2026-03-24T16:46:35Z",
        }
    }


def test_a_library_is_recorded_at_the_time_given_or_else_at_the_files_last_update(tmp_path):
    # The time given, which the backfill takes from the block that created the library; with none, the time the deploy
    # saved the file, the clock its implementations are recorded by.
    path = state_file(tmp_path)

    record_libraries(path, [f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"], "2025-12-14T08:00:11Z")
    record_libraries(path, [f"{ADJUSTMENTS}:0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc"])

    libraries = json.loads(path.read_text())["libraries"]
    assert libraries["0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"]["deploymentTime"] == "2025-12-14T08:00:11Z"
    assert libraries["0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc"]["deploymentTime"] == "2026-03-24T16:46:35Z"


def test_a_library_already_recorded_keeps_its_entry_and_the_file_is_left_as_it_was(tmp_path):
    # forge's record of every run lists each library the run linked, also one an earlier run created and recorded.
    entry = {"contractSource": "src/minter/library/Config_v1.sol", "contractType": "Config_v1"}
    path = state_file(
        tmp_path,
        {"0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB": {**entry, "deploymentTime": "2025-12-14T08:00:11Z"}},
    )
    before = path.read_text()

    added = record_libraries(path, [f"{CONFIG}:0xc09238cce03e5b90ed08360bcbbec023b456bfdb"], "2026-11-29T00:00:00Z")

    assert added == []
    assert path.read_text() == before


def test_no_library_given_leaves_the_file_as_it_was(tmp_path):
    # A run that links no library: forge's record lists none, and a file without the section stays without it.
    path = state_file(tmp_path)
    before = path.read_text()

    assert record_libraries(path, []) == []
    assert path.read_text() == before


def test_an_address_recorded_as_another_library_is_refused_and_nothing_written(tmp_path):
    entry = {"contractSource": "src/minter/library/Config_v1.sol", "contractType": "Config_v1"}
    path = state_file(
        tmp_path,
        {"0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB": {**entry, "deploymentTime": "2025-12-14T08:00:11Z"}},
    )
    before = path.read_text()

    with pytest.raises(StateFileRefused) as refused:
        record_libraries(
            path,
            [
                f"{ADJUSTMENTS}:0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc",
                f"{ADJUSTMENTS}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB",
            ],
        )

    assert str(refused.value) == (
        f"{path} records 0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB as src/minter/library/Config_v1.sol:Config_v1,"
        " not as src/minter/library/MinterAdjustments_v1.sol:MinterAdjustments_v1"
    )
    assert path.read_text() == before


@pytest.mark.parametrize(
    "library",
    [
        "Config_v1:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB",
        "src/minter/library/Config_v1.sol:Config_v1:0xC09238CcE03e5B90ed08360BCbbeC023b456bf",
        "src/minter/library/Config_v1.sol:Config_v1",
    ],
)
def test_a_library_not_in_forges_form_is_refused(tmp_path, library):
    # Without the file, with an address one hex digit short, without the address.
    path = state_file(tmp_path)

    with pytest.raises(StateFileRefused) as refused:
        record_libraries(path, [library])

    assert str(refused.value) == f"{library!r} is not a library as forge's record names one, <path>:<Name>:<address>"


def test_a_time_not_in_the_state_files_form_is_refused(tmp_path):
    path = state_file(tmp_path)

    with pytest.raises(StateFileRefused) as refused:
        record_libraries(path, [f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"], "2025-12-14 08:00:11")

    assert str(refused.value) == "'2025-12-14 08:00:11' is not a time of the form YYYY-MM-DDTHH:MM:SSZ"


def test_a_file_that_is_not_there_is_refused(tmp_path):
    with pytest.raises(StateFileRefused) as refused:
        record_libraries(tmp_path / "missing.state.json", [f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"])

    assert str(refused.value) == f"{tmp_path / 'missing.state.json'} does not exist"


def test_the_command_records_each_library_and_names_it(tmp_path, capsys):
    path = state_file(tmp_path)
    libraries = [
        f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB",
        f"{ADJUSTMENTS}:0x410D41A753B634FfAfF33E27cEdE5ee22439F0fc",
    ]

    assert main([str(path), "--at", "2025-12-14T08:00:11Z", *libraries]) == 0

    assert capsys.readouterr().out.splitlines() == [f"  recorded {library}" for library in libraries]
    assert len(json.loads(path.read_text())["libraries"]) == 2


def test_the_command_says_so_when_every_library_is_recorded_already(tmp_path, capsys):
    path = state_file(tmp_path)
    library = f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"
    main([str(path), library])
    capsys.readouterr()

    assert main([str(path), library]) == 0

    assert capsys.readouterr().out.splitlines() == [f"  {path} records every library given already"]


def test_the_command_refuses_with_the_facts_and_fails(tmp_path, capsys):
    path = state_file(tmp_path)

    assert main([str(path), "--at", "yesterday", f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"]) == 1

    assert capsys.readouterr().err.splitlines() == ["❌ 'yesterday' is not a time of the form YYYY-MM-DDTHH:MM:SSZ"]


def test_the_entry_point_runs_the_command(tmp_path):
    # `bin/record-libraries`, as `run record-libraries` starts it.
    path = state_file(tmp_path)
    library = f"{CONFIG}:0xC09238CcE03e5B90ed08360BCbbeC023b456bfDB"

    done = subprocess.run(
        [sys.executable, str(BIN / "record-libraries"), str(path), library],
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [f"  recorded {library}"]
