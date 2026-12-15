// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {LowLevelCall} from "@openzeppelin/contracts/utils/LowLevelCall.sol";

import {IPriceOracleErrors} from "@bao/interfaces/IPriceOracleErrors.sol";

/// @title PriceOracleErrorsLib
/// @notice The errors of `IPriceOracleErrors` that mean a price oracle cannot give its price now. Any other revert is a
///         defect: an oracle wired wrong, or a call that failed for another reason.
/// @dev A consumer that can do without a price for a while catches the oracle's revert and passes its data here. Only
///      an outage is absorbed. Every other revert propagates unchanged.
library PriceOracleErrorsLib {
    /// @notice Return if `reason` is an error a price oracle raises because its price cannot be read now: a feed past
    ///         its heartbeat or never updated, a negative or zero price, a rate out of bounds or stale. Revert with
    ///         `reason` unchanged otherwise.
    /// @dev An oracle wired wrong (`EmptyFeeds`, `InvalidFeedCount`) is a defect, not an outage. An empty reason is
    ///      what running out of gas looks like. Treating it as an outage would let a caller starve the oracle's call
    ///      to have its price counted as unavailable.
    /// @param reason The revert data of a call that read a price oracle.
    function requirePriceUnavailable(bytes memory reason) internal pure {
        if (reason.length >= 4) {
            bytes4 selector = bytes4(reason);
            if (
                selector == IPriceOracleErrors.StaleFeedData.selector ||
                selector == IPriceOracleErrors.FeedNeverUpdated.selector ||
                selector == IPriceOracleErrors.NegativePrice.selector ||
                selector == IPriceOracleErrors.ZeroPrice.selector ||
                selector == IPriceOracleErrors.InvalidRate.selector ||
                selector == IPriceOracleErrors.StaleRateSource.selector
            ) {
                return;
            }
        }
        LowLevelCall.bubbleRevert(reason);
    }
}
