// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// An initializer whose contract is not in the build at the initializer's version: this fails.

contract InitializerNoContract_v1 is Initializable {}

/// @custom:bao-upgrades-from test/fixtures/upgrade-references/InitializerNoContract.sol:InitializerNoContract_v1
contract InitializerNoContractInitializer_v2 is Initializable {}
