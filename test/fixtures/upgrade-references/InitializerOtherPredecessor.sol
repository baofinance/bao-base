// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// An initializer that names an older version than the one its contract upgrades from: its storage would be checked
// against a layout its contract is not checked against, so this fails.

contract InitializerOtherPredecessor_v1 is Initializable {}

/// @custom:oz-upgrades-from test/fixtures/upgrade-references/InitializerOtherPredecessor.sol:InitializerOtherPredecessor_v1
contract InitializerOtherPredecessor_v2 is Initializable {}

/// @custom:oz-upgrades-from test/fixtures/upgrade-references/InitializerOtherPredecessor.sol:InitializerOtherPredecessor_v2
contract InitializerOtherPredecessor_v3 is Initializable {}

/// @custom:bao-upgrades-from test/fixtures/upgrade-references/InitializerOtherPredecessor.sol:InitializerOtherPredecessor_v1
contract InitializerOtherPredecessorInitializer_v3 is Initializable {}
