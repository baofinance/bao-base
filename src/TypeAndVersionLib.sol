// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {ITypeAndVersion} from "@bao/interfaces/ITypeAndVersion.sol";

/// @notice A caller's check of which contract it reads, where some of those it reads were deployed before
///         `ITypeAndVersion` and have no `typeAndVersion()`. The caller reads those another way, by ERC-165.
library TypeAndVersionLib {
    /// @notice Whether `target` answers `typeAndVersion()` with `name`.
    /// @dev The call is a `staticcall`, and its answer is compared, as the ABI encodes it, with `name` so encoded. So
    ///      the check never reverts and decodes nothing: a contract without the function, one that reverts, and one
    ///      that answers with no data each give false.
    function answersTypeAndVersion(address target, string memory name) internal view returns (bool) {
        (bool answered, bytes memory answer) = target.staticcall(abi.encodeCall(ITypeAndVersion.typeAndVersion, ()));
        return answered && keccak256(answer) == keccak256(abi.encode(name));
    }
}
