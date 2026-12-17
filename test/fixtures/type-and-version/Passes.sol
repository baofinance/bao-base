// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

import {PASSES_TYPE_AND_VERSION} from "./Agreed.sol";

// A file of validate's type-and-version check whose one contract passes: an ignore entry for it is stale.

contract Passes is Initializable {
    function typeAndVersion() external pure returns (string memory) {
        return PASSES_TYPE_AND_VERSION;
    }
}
