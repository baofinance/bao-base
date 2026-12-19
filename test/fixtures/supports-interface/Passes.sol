// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {ERC165} from "@openzeppelin/contracts/utils/introspection/ERC165.sol";

import {FlatFunctions} from "@bao-test/fixtures/supports-interface/Contracts.sol";
import {IFlat} from "@bao-test/fixtures/supports-interface/Interfaces.sol";

/// @dev A file whose one contract answers true for IFlat, which it inherits and Callers.sol asks for.
contract AlsoAnswersFlat is FlatFunctions, ERC165 {
    function supportsInterface(bytes4 interfaceId) public view override returns (bool) {
        return interfaceId == type(IFlat).interfaceId || super.supportsInterface(interfaceId);
    }
}
