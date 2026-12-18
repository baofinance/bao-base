// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";

import {IPasses} from "./Agreed.sol";

// A file of validate's type-and-version check whose one contract passes: an ignore entry for it is stale.

contract Passes is Initializable, IPasses {
    function typeAndVersion() external pure returns (string memory) {
        return type(Passes).name;
    }
}
