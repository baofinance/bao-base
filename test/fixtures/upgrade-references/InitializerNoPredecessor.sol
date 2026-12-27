// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// An initializer that names no predecessor where its contract names one: the storage it writes is checked against no
// earlier version, so this fails.

contract InitializerNoPredecessor_v1 is Initializable {}

/// @custom:oz-upgrades-from test/fixtures/upgrade-references/InitializerNoPredecessor.sol:InitializerNoPredecessor_v1
contract InitializerNoPredecessor_v2 is Initializable {}

contract InitializerNoPredecessorInitializer_v2 is Initializable {}
