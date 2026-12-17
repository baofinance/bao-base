// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";

import {ITypeAndVersion} from "@bao/interfaces/ITypeAndVersion.sol";

/// @dev What `HarborPauser_v1` answers to `typeAndVersion()`. A caller compares a proxy's answer with it to tell a
///      paused proxy from the others.
string constant HARBOR_PAUSER_V1_TYPE_AND_VERSION = "HarborPauser_v1";

/// @title IHarborPauser_v1
/// @notice The implementation a proxy is upgraded to, to pause it. It answers `owner()` and `typeAndVersion()`, takes
///         its owner's upgrade, and refuses every call it does not implement with `Paused`.
interface IHarborPauser_v1 is IERC5313, ITypeAndVersion {
    /// @notice A call the pauser does not implement, an ether transfer included.
    error Paused(string message);
}
