// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @title Type and version
/// @notice A contract behind a proxy says which contract it is, its version included: `Minter_v4`. A caller that reads
///         several versions of a contract chooses what to do by this answer.
/// @dev Chainlink's `ITypeAndVersion`, with the same function. The answer is the contract's own name, which the
///      compiler gives: `return type(Minter_v4).name;`, in the contract itself. validate's `type-and-version` check
///      requires it of every contract in `src/` that inherits OpenZeppelin's `Initializable`.
interface ITypeAndVersion {
    /// @notice The name of the contract behind the proxy, which carries its version.
    function typeAndVersion() external pure returns (string memory);
}
