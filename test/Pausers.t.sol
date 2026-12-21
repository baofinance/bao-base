// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";
import {LibString} from "@solady/utils/LibString.sol";

import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {Pauser, PauserNotDeployed, pausedAnswer, pauserNamed, pausers} from "@bao-script/src/Pausers.sol";
import {BaoTest} from "@bao-test/BaoTest.sol";

/// @notice Refuses every call with a reason that is not the pausers' `Paused`.
contract RefusesEveryCall {
    fallback() external {
        revert("refused");
    }
}

/// @notice The pausers a folder of bao-base's state files records, read from fixture folders, and how a pauser answers a
///         call.
contract BaoPausersTest is BaoTest {
    string internal constant FIXTURES = "test/fixtures/pausers/";
    /// @dev The pausers the fixtures record, at the addresses they record them.
    address internal constant BAO_PAUSER = 0xd8785d5C51aaDEb3AD1D015Cd67C8A34dBf58f61;
    address internal constant HARBOR_PAUSER = 0xE6Fb4697cdB24C2AC0b853131DD3860328d08623;

    function pauserNamedFromOutside(string memory folder, string memory contractType) external view returns (address) {
        return pauserNamed(folder, contractType);
    }

    /// @dev A folder whose JSON files are no state file, one beside the state files and one in a subfolder as a batch
    ///      is, lists no pauser, though each of those files names one.
    function test_pausers_folderWithNoStateFile_listsNone() public view {
        assertEq(pausers(string.concat(FIXTURES, "no-state-file")).length, 0, "no pauser");
    }

    /// @dev A state file recording no implementation lists no pauser.
    function test_pausers_stateFileRecordingNoImplementation_listsNone() public view {
        assertEq(pausers(string.concat(FIXTURES, "no-implementation")).length, 0, "no pauser");
    }

    /// @dev An older `state.json`, recording a pauser and a contract that is not one, lists the pauser alone, with its
    ///      type and its address.
    function test_pausers_olderStateFile_listsItsPauserAlone() public view {
        Pauser[] memory list = pausers(string.concat(FIXTURES, "older"));

        assertEq(list.length, 1, "one pauser");
        assertEq(list[0].contractType, "BaoPauser_v1", "its type");
        assertEq(list[0].implementation, BAO_PAUSER, "its address");
    }

    /// @dev A folder holding an older `state.json` and a `harbor_v1.state.json` lists the pauser each records, and not
    ///      the other contract the second records.
    function test_pausers_eachStateFile_listsThePausersOfBoth() public view {
        Pauser[] memory list = pausers(string.concat(FIXTURES, "both"));

        assertEq(list.length, 2, "two pausers");
        bool listsBaoPauser;
        bool listsHarborPauser;
        for (uint256 i = 0; i < list.length; ++i) {
            listsBaoPauser =
                listsBaoPauser ||
                (list[i].implementation == BAO_PAUSER && LibString.eq(list[i].contractType, "BaoPauser_v1"));
            listsHarborPauser =
                listsHarborPauser ||
                (list[i].implementation == HARBOR_PAUSER && LibString.eq(list[i].contractType, "HarborPauser_v1"));
        }
        assertTrue(listsBaoPauser, "BaoPauser_v1, from the older state.json");
        assertTrue(listsHarborPauser, "HarborPauser_v1, from harbor_v1.state.json");
    }

    /// @dev The pauser of the type named is given by its address.
    function test_pauserNamed_givesTheAddressOfThatType() public view {
        assertEq(pauserNamed(string.concat(FIXTURES, "both"), "HarborPauser_v1"), HARBOR_PAUSER, "HarborPauser_v1");
    }

    /// @dev A type no state file in the folder records is refused by name, with the folder.
    function test_pauserNamed_notRecorded_reverts() public {
        string memory folder = string.concat(FIXTURES, "both");

        vm.expectRevert(abi.encodeWithSelector(PauserNotDeployed.selector, folder, "NoSuchPauser_v1"));
        this.pauserNamedFromOutside(folder, "NoSuchPauser_v1");
    }

    /// @dev A call the pauser refuses with `Paused` reads paused, and not answered.
    function test_pausedAnswer_aCallThePauserRefuses_isPaused() public {
        address pauser = address(new HarborPauser_v1());

        (bool answered, bool paused) = pausedAnswer(pauser, abi.encodeWithSignature("totalSupply()"));

        assertFalse(answered, "not answered");
        assertTrue(paused, "paused");
    }

    /// @dev A call that is answered reads answered, and not paused.
    function test_pausedAnswer_aCallAnswered_isNotPaused() public {
        address pauser = address(new HarborPauser_v1());

        (bool answered, bool paused) = pausedAnswer(pauser, abi.encodeCall(IERC5313.owner, ()));

        assertTrue(answered, "answered");
        assertFalse(paused, "not paused");
    }

    /// @dev A call refused with another reason reads neither answered nor paused.
    function test_pausedAnswer_anotherRefusal_isNotPaused() public {
        address refuses = address(new RefusesEveryCall());

        (bool answered, bool paused) = pausedAnswer(refuses, abi.encodeWithSignature("totalSupply()"));

        assertFalse(answered, "not answered");
        assertFalse(paused, "not paused");
    }
}
