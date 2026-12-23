// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// The interfaces of validate's supports-interface check. Callers.sol asks for IFlat and IInherits by their ids, and no
// caller asks for IOther or IEventsOnly.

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

/// @dev IFlat's functions under another name, so IFlat's id.
interface ICopyOfFlat {
    function flatA() external view returns (uint256);

    function flatB() external view returns (uint256);
}

/// @dev An interface no caller asks for.
interface IOther {
    function other() external view returns (uint256);
}

/// @dev An interface that declares no function: its id is 0x00000000.
interface IEventsOnly {
    event Happened();
}
