// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// The interfaces of validate's supports-interface check. Callers.sol asks for IFlat and IInherits by their ids, and
// no caller asks for INotAsked.

/// @dev An interface that declares every function it has, so its id covers them all.
interface IFlat {
    function flatA() external view returns (uint256);

    function flatB() external view returns (uint256);
}

/// @dev The base of IInherits.
interface IBaseOfInherits {
    function baseA() external view returns (uint256);
}

/// @dev An interface whose id leaves out `baseA()`, which it inherits.
interface IInherits is IBaseOfInherits {
    function inheritsB() external view returns (uint256);
}

/// @dev An interface no caller asks for: its id is named only inside a `supportsInterface`.
interface INotAsked {
    function notAsked() external view returns (uint256);
}
