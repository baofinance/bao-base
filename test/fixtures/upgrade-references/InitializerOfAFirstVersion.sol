// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// A first version and the initializer that brings a proxy to it: neither has a predecessor to name, so this passes.

contract InitializerOfAFirstVersion_v1 is Initializable {}

contract InitializerOfAFirstVersionInitializer_v1 is Initializable {}
