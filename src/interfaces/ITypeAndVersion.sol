// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

/// @title Type and version
/// @notice A contract behind a proxy says which contract it is, its version included: `Minter_v4`. A caller that reads
///         several versions of a contract chooses what to do by this answer.
/// @dev Chainlink's `ITypeAndVersion`, with the same function. The contract produces the answer from its own name,
///      `return type(Minter_v4).name;`. The answer a caller compares it with is agreed in the contract's interface's
///      file: a constant at file level, `string constant MINTER_V4_TYPE_AND_VERSION = "Minter_v4";`, which the caller
///      imports with the interface. validate's `type-and-version` check requires both of every contract in `src/`
///      that inherits OpenZeppelin's `Initializable` or `UUPSUpgradeable`.
interface ITypeAndVersion {
    /// @notice The name of the contract behind the proxy, which carries its version.
    function typeAndVersion() external pure returns (string memory);
}
