// SPDX-License-Identifier: MIT
pragma solidity 0.8.26;

import {Initializable} from "@openzeppelin/contracts-upgradeable/proxy/utils/Initializable.sol";
import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {ERC165Upgradeable} from "@openzeppelin/contracts-upgradeable/utils/introspection/ERC165Upgradeable.sol";

import {Ownable} from "@solady/auth/Ownable.sol";

contract SampleUpgradeable is Initializable, Ownable, UUPSUpgradeable {
    //------------------------------------------------------------------------------------
    // Storage
    //------------------------------------------------------------------------------------

    // cast index-erc7201 bao.storage.SampleUpgradeable
    bytes32 private constant _SAMPLE_UPGRADEABLE = 0xadde7f9c58e17d37b79d3d42bcf3cc2ef93806a57482261bf94ec0236d2ae000;

    // the storage layout with the @custom:storage storage location directive
    /// @custom:storage-location erc7201:bao.storage.SampleUpgradeable
    struct SampleUpgradeableStorage {
        // put your state storage here, just like you would in a normal contract, e.g.
        uint256 myValue;
    }

    // use this to access the state storage
    // e.g.
    //  SampleUpgradeableStorage $ = _getSampleUpgradeableStorage();
    //  $.myValue = 123;
    function _getSampleUpgradeableStorage() internal pure returns (SampleUpgradeableStorage storage $) {
        // solhint-disable-next-line no-inline-assembly
        assembly ("memory-safe") {
            $.slot := _SAMPLE_UPGRADEABLE
        }
    }

    // ------------------------------------------------------------------------------------
    // initialisation
    // ------------------------------------------------------------------------------------

    function initialize(address owner) external initializer {
        _initializeOwner(owner);
        __UUPSUpgradeable_init();
    }

    /// @notice In UUPS proxies the constructor is used only to stop the implementation being initialized to any version
    /// @custom:oz-upgrades-unsafe-allow constructor
    constructor() {
        _disableInitializers();
    }

    //------------------------------------------------------------------------------------
    // UUPS Upgrade
    //------------------------------------------------------------------------------------

    /// @notice The check that allow this contract to be upgraded:
    /// In UUPS proxies the implementation is responsible for upgrading itself
    /// only owners can upgrade this contract.
    function _authorizeUpgrade(address) internal override onlyOwner {} // solhint-disable-line no-empty-blocks
}
