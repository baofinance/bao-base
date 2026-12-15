// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";

import {IPriceOracleErrors} from "@bao/interfaces/IPriceOracleErrors.sol";
import {PriceOracleErrorsLib} from "@bao/PriceOracleErrorsLib.sol";

/// @dev Calls the library in a call of its own, so that its revert is that call's, where `vm.expectRevert` sees it.
contract PriceOracleErrorsLibHarness {
    function requirePriceUnavailable(bytes memory reason) external pure {
        PriceOracleErrorsLib.requirePriceUnavailable(reason);
    }
}

/// @dev Tests which of a price oracle's reverts `PriceOracleErrorsLib` counts as "no price now". The six errors are
///      the outage list as specified, restated here rather than read from the library.
contract PriceOracleErrorsLibTest is Test {
    address internal harness;

    function setUp() public {
        harness = address(new PriceOracleErrorsLibHarness());
    }

    /// @notice Each of the six errors that mean the price cannot be read now returns, whatever its arguments.
    function testFuzz_requirePriceUnavailable_eachErrorOfTheList_returns(
        address source,
        uint256 updatedAt,
        uint256 currentTime,
        uint256 heartbeat,
        int256 rawAnswer,
        uint256 rate
    ) public view {
        bytes[] memory reasons = new bytes[](6);
        reasons[0] = abi.encodeWithSelector(
            IPriceOracleErrors.StaleFeedData.selector,
            source,
            updatedAt,
            currentTime,
            heartbeat
        );
        reasons[1] = abi.encodeWithSelector(IPriceOracleErrors.FeedNeverUpdated.selector, source);
        reasons[2] = abi.encodeWithSelector(IPriceOracleErrors.NegativePrice.selector, source, rawAnswer);
        reasons[3] = abi.encodeWithSelector(IPriceOracleErrors.ZeroPrice.selector, source, rawAnswer);
        reasons[4] = abi.encodeWithSelector(IPriceOracleErrors.InvalidRate.selector, rate);
        reasons[5] = abi.encodeWithSelector(IPriceOracleErrors.StaleRateSource.selector, source, updatedAt);
        for (uint256 i = 0; i < reasons.length; i++) {
            PriceOracleErrorsLibHarness(harness).requirePriceUnavailable(reasons[i]);
        }
    }

    /// @notice An oracle wired wrong is a defect, not an outage: `EmptyFeeds` and `InvalidFeedCount` each revert with
    ///         their own data.
    function test_requirePriceUnavailable_aWiringError_revertsWithIt() public {
        bytes memory emptyFeeds = abi.encodeWithSelector(IPriceOracleErrors.EmptyFeeds.selector);
        vm.expectRevert(emptyFeeds);
        PriceOracleErrorsLibHarness(harness).requirePriceUnavailable(emptyFeeds);

        bytes memory invalidFeedCount = abi.encodeWithSelector(IPriceOracleErrors.InvalidFeedCount.selector, 9);
        vm.expectRevert(invalidFeedCount);
        PriceOracleErrorsLibHarness(harness).requirePriceUnavailable(invalidFeedCount);
    }

    /// @notice A reason whose first four bytes are none of the six reverts with that reason, unchanged: another error
    ///         of the oracle's, an `Error(string)` or a `Panic(uint256)` alike.
    function testFuzz_requirePriceUnavailable_anyOtherSelector_revertsWithTheReason(
        bytes4 selector,
        bytes memory tail
    ) public {
        vm.assume(
            selector != IPriceOracleErrors.StaleFeedData.selector &&
                selector != IPriceOracleErrors.FeedNeverUpdated.selector &&
                selector != IPriceOracleErrors.NegativePrice.selector &&
                selector != IPriceOracleErrors.ZeroPrice.selector &&
                selector != IPriceOracleErrors.InvalidRate.selector &&
                selector != IPriceOracleErrors.StaleRateSource.selector
        );
        bytes memory reason = abi.encodePacked(selector, tail);

        vm.expectRevert(reason);
        PriceOracleErrorsLibHarness(harness).requirePriceUnavailable(reason);
    }

    /// @notice An empty reason, which is what running out of gas looks like, reverts with no data: starving the oracle's
    ///         call never passes for an outage.
    function test_requirePriceUnavailable_anEmptyReason_revertsWithNoData() public {
        vm.expectRevert(bytes(""));
        PriceOracleErrorsLibHarness(harness).requirePriceUnavailable("");
    }

    /// @notice A reason shorter than a selector is none of the six, even when its bytes begin one: it reverts with
    ///         that reason, unchanged.
    function test_requirePriceUnavailable_aReasonShorterThanASelector_revertsWithIt() public {
        bytes memory reason = abi.encodePacked(bytes3(IPriceOracleErrors.StaleFeedData.selector));

        vm.expectRevert(reason);
        PriceOracleErrorsLibHarness(harness).requirePriceUnavailable(reason);
    }
}
