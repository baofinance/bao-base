// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @title IHarborPauser_v1
/// @notice The implementation a proxy is upgraded to, to pause it. It answers ERC-165 true for this interface's id and
///         `paused()` true, so a caller tells a paused proxy from the others. It takes its owner's upgrade, and refuses
///         every call it does not implement with `Paused`.
interface IHarborPauser_v1 {
    /// @notice A call the pauser does not implement, an ether transfer included.
    error Paused(string message);

    /// @notice True: a proxy that runs the pauser is paused.
    function paused() external pure returns (bool);
}
