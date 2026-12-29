// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";

import {HARBOR_PAUSER_SALT_PREFIX, pausedAnswer} from "@bao-script/src/Pausers.sol";
import {BaoTest} from "@bao-test/BaoTest.sol";
import {HarborPauserTestDeployRun} from "@bao-test/HarborPauserTestDeployRun.sol";

/// @notice Refuses every call with a reason that is not the pausers' `Paused`.
contract RefusesEveryCall {
    fallback() external {
        revert("refused");
    }
}

/// @notice How a pauser answers a call.
contract BaoPausersTest is BaoTest {
    /// @dev The pauser, where its deploy run put it.
    address internal pauser;

    function setUp() public {
        HarborPauserTestDeployRun run = new HarborPauserTestDeployRun(HARBOR_PAUSER_SALT_PREFIX, "test");
        run.ensureFactory();
        pauser = run.deploy();
    }

    /// @dev A call the pauser refuses with `Paused` reads paused, and not answered.
    function test_pausedAnswer_aCallThePauserRefuses_isPaused() public view {
        (bool answered, bool paused) = pausedAnswer(pauser, abi.encodeWithSignature("totalSupply()"));

        assertFalse(answered, "not answered");
        assertTrue(paused, "paused");
    }

    /// @dev A call that is answered reads answered, and not paused.
    function test_pausedAnswer_aCallAnswered_isNotPaused() public view {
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
