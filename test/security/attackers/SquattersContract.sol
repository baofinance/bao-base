// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @title SquattersContract
/// @notice The contract a squatter leaves at an address it takes before the deployment that was meant to be there.
contract SquattersContract {
    /// @notice Who put this contract here.
    address public immutable SQUATTER;

    constructor(address squatter) {
        SQUATTER = squatter;
    }
}
