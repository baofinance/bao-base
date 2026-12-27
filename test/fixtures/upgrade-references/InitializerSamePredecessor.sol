// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// A contract and the initializer that brings a proxy to it, both naming the version the contract upgrades from: this
// passes. The initializer's predecessor is of its contract's family, not of its own.

contract InitializerSamePredecessor_v1 is Initializable {}

/// @custom:oz-upgrades-from test/fixtures/upgrade-references/InitializerSamePredecessor.sol:InitializerSamePredecessor_v1
contract InitializerSamePredecessor_v2 is Initializable {}

/// @custom:bao-upgrades-from test/fixtures/upgrade-references/InitializerSamePredecessor.sol:InitializerSamePredecessor_v1
contract InitializerSamePredecessorInitializer_v2 is Initializable {}
