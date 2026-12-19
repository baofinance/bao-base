// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {ERC165} from "@openzeppelin/contracts/utils/introspection/ERC165.sol";

import {FlatFunctions} from "@bao-test/fixtures/supports-interface/Contracts.sol";

// Two contracts that answer false for IFlat, which they inherit and Callers.sol asks for: the check names only the
// concrete one.

/// @dev Abstract, so never deployed: not checked.
abstract contract AbstractSilentOnFlat is FlatFunctions, ERC165 {}

/// @dev Concrete: checked.
contract ConcreteSilentOnFlat is FlatFunctions, ERC165 {}
