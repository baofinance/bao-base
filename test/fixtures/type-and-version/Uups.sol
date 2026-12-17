// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {UUPSUpgradeable} from "@openzeppelin/contracts/proxy/utils/UUPSUpgradeable.sol";

// A contract of validate's type-and-version check that a proxy runs with no initializer, as a pauser does: it inherits
// UUPSUpgradeable, from the package without Initializable, and answers no typeAndVersion().

contract UupsBehindAProxy is UUPSUpgradeable {
    function _authorizeUpgrade(address) internal override {} // solhint-disable-line no-empty-blocks
}
