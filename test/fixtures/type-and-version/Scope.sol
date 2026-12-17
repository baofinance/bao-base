// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

// The scope of validate's type-and-version check. None of these contracts answers typeAndVersion(), and the check reads
// only the one that is concrete and behind a proxy.

abstract contract AbstractBehindAProxy is Initializable {}

contract NotBehindAProxy {}

contract BehindAProxy is Initializable {}
