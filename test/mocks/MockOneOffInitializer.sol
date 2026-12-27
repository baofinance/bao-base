// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";

import {HarborOwnable} from "@bao/HarborOwnable.sol";

/// @notice An implementation that a proxy runs only while it is initialized: `initialize` writes the proxy's owners,
///         then upgrades the proxy to the implementation the constructor is given, in the same call.
contract MockOneOffInitializer is Initializable, UUPSUpgradeable, HarborOwnable {
    /// @custom:oz-upgrades-unsafe-allow state-variable-immutable
    address public immutable IMPLEMENTATION;

    /// @custom:oz-upgrades-unsafe-allow constructor
    constructor(address implementation) {
        _disableInitializers();
        IMPLEMENTATION = implementation;
    }

    /// @dev The caller is the proxy's deployer, not its owner, so the upgrade is not `upgradeToAndCall`, the owner's.
    function initialize(address deployerOwner_, address pendingOwner_) external initializer {
        _initializeOwner(deployerOwner_, pendingOwner_);
        ERC1967Utils.upgradeToAndCall(IMPLEMENTATION, "");
    }

    function _authorizeUpgrade(address) internal override onlyOwner {} // solhint-disable-line no-empty-blocks
}
