// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";

import {TypeAndVersionLib} from "@bao/TypeAndVersionLib.sol";
import {ITypeAndVersion} from "@bao/interfaces/ITypeAndVersion.sol";

/// @dev Answers `typeAndVersion()` with its own name.
contract Named is ITypeAndVersion {
    function typeAndVersion() external pure returns (string memory) {
        return type(Named).name;
    }
}

/// @dev Has no function and no fallback, as a contract deployed before `ITypeAndVersion`: a call reverts with no data.
contract Unnamed {}

/// @dev Refuses every call with an error, as a paused contract does.
contract Refusing {
    error Refused();

    // solhint-disable-next-line payable-fallback
    fallback() external {
        revert Refused();
    }
}

/// @dev Answers every call with success and no data.
contract Silent {
    // solhint-disable-next-line payable-fallback, no-empty-blocks
    fallback() external {}
}

/// The check a caller makes of a contract that may predate `typeAndVersion()`: whether it answers with a given name.
contract TypeAndVersionLibTest is BaoTest {
    using TypeAndVersionLib for address;

    /// A contract that answers with the name is that name.
    function test_answersTypeAndVersion_itsName_isTrue() public {
        assertTrue(address(new Named()).answersTypeAndVersion("Named"));
    }

    /// A contract that answers with another name is not the name: neither a name that starts its own, nor one its own
    /// starts.
    function test_answersTypeAndVersion_anotherName_isFalse() public {
        address named = address(new Named());
        assertFalse(named.answersTypeAndVersion("Other"), "another name");
        assertFalse(named.answersTypeAndVersion("Name"), "a name that starts its own");
        assertFalse(named.answersTypeAndVersion("Named_v2"), "a name its own starts");
    }

    /// A contract without the function reverts with no data, and is not the name.
    function test_answersTypeAndVersion_aContractWithoutTheFunction_isFalse() public {
        address unnamed = address(new Unnamed());
        (bool answered, bytes memory answer) = unnamed.staticcall(abi.encodeCall(ITypeAndVersion.typeAndVersion, ()));
        assertFalse(answered, "fixture: the call reverts");
        assertEq(answer.length, 0, "fixture: with no data");

        assertFalse(unnamed.answersTypeAndVersion("Unnamed"));
    }

    /// A contract that refuses the call with an error, as a paused one does, is not the name.
    function test_answersTypeAndVersion_aContractThatRevertsWithData_isFalse() public {
        assertFalse(address(new Refusing()).answersTypeAndVersion("Refusing"));
    }

    /// A contract that answers with no data is not the name, the empty name included, and the check does not revert:
    /// a decode of that answer as a string would.
    function test_answersTypeAndVersion_aContractThatAnswersNoData_isFalse() public {
        address silent = address(new Silent());
        assertFalse(silent.answersTypeAndVersion("Silent"), "its own name");
        assertFalse(silent.answersTypeAndVersion(""), "the empty name");
    }

    /// An address without code answers every call with no data, and is not the name.
    function test_answersTypeAndVersion_anAddressWithoutCode_isFalse() public {
        assertFalse(makeAddr("no code").answersTypeAndVersion(""));
    }
}
