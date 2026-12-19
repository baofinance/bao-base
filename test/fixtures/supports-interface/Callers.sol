// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";
import {ERC165Checker} from "@openzeppelin/contracts/utils/introspection/ERC165Checker.sol";

import {IFlat, IInherits} from "@bao-test/fixtures/supports-interface/Interfaces.sol";

// The callers of validate's supports-interface check: each asks a contract for an interface by its id.

/// @dev Asks for IFlat directly.
contract AsksFlat {
    function asks(address target) external view returns (bool) {
        return IERC165(target).supportsInterface(type(IFlat).interfaceId);
    }
}

/// @dev Asks for IInherits, whose id leaves out what it inherits.
contract AsksInherits {
    function asks(address target) external view returns (bool) {
        return IERC165(target).supportsInterface(type(IInherits).interfaceId);
    }
}

/// @dev Asks for IFlat through ERC165Checker, which answers false for a call that fails.
contract AsksThroughChecker {
    function asks(address target) external view returns (bool) {
        return ERC165Checker.supportsInterface(target, type(IFlat).interfaceId);
    }
}
