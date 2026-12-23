// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

import {UUPSUpgradeable} from "@openzeppelin/contracts-upgradeable/proxy/utils/UUPSUpgradeable.sol";
import {IERC1822Proxiable} from "@openzeppelin/contracts/interfaces/draft-IERC1822.sol";
import {IERC5313} from "@openzeppelin/contracts/interfaces/IERC5313.sol";
import {IERC165} from "@openzeppelin/contracts/utils/introspection/IERC165.sol";

import {HarborFixedOwnable} from "@bao/HarborFixedOwnable.sol";
import {IHarborFixedOwnable} from "@bao/interfaces/IHarborFixedOwnable.sol";
import {IHarborPauser_v1} from "@bao/interfaces/IHarborPauser_v1.sol";

/// @dev The Harbor multisig: the pauser's owner, written into its code for a deterministic deployment.
address constant HARBOR_MULTISIG = 0x9bABfC1A1952a6ed2caC1922BFfE80c0506364a2;

/**
 * @title HarborPauser
 * @author rootminus0x1
 * @notice A minimal upgradeable contract with no functionality beyond upgradeability, ownership, and saying that it
 *         pauses.
 * @dev Composes UUPSUpgradeable + HarborFixedOwnable + IHarborPauser_v1.
 *
 * The ownership is fixed to the Harbor multisig with no delay.
 *
 * Use cases:
 * 1) Emergency pause: All functionality is disabled when the proxy points to this implementation.
 *    Upgrade the proxy to this contract to "pause" and upgrade back to restore functionality.
 *
 * 2) Compromised owner recovery: If the owner of a previous contract is compromised but not disabled,
 *    the HarborPauser can be owned by the DAO multisig. Note: the HarborPauser cannot be installed
 *    unless the existing owner authorizes the upgrade.
 *
 * Key properties:
 * - Uses HarborFixedOwnable with (address(0), HARBOR_MULTISIG, 0) - immediate ownership to DAO
 * - No constructor parameters - deterministic bytecode for CREATE2/CREATE3
 * - Can be deployed via BaoFactory at a deterministic address
 * - A paused proxy answers ERC-165 true for `IHarborPauser_v1`'s id, so a caller that reads a contract through an
 *   interface it asks for tells a paused one from the others
 */
// solhint-disable-next-line contract-name-capwords
contract HarborPauser_v1 is UUPSUpgradeable, HarborFixedOwnable, IHarborPauser_v1 {
    /*//////////////////////////////////////////////////////////////////////////
                                  CONSTRUCTOR
    //////////////////////////////////////////////////////////////////////////*/

    /// @notice Deploy the pauser with fixed ownership to Harbor multisig
    /// @dev No parameters - deterministic bytecode for CREATE3 deployment
    /// @custom:oz-upgrades-unsafe-allow constructor
    constructor() HarborFixedOwnable(address(0), HARBOR_MULTISIG, 0) {}

    /*//////////////////////////////////////////////////////////////////////////
                                  PUBLIC FUNCTIONS
    //////////////////////////////////////////////////////////////////////////*/

    /// @notice Returns true if a given interface is supported.
    /// @dev See {IERC165-supportsInterface}.
    function supportsInterface(bytes4 interfaceId) public view virtual override returns (bool) {
        return
            interfaceId == type(IHarborPauser_v1).interfaceId ||
            interfaceId == type(IHarborFixedOwnable).interfaceId ||
            interfaceId == type(IERC5313).interfaceId ||
            interfaceId == type(IERC1822Proxiable).interfaceId ||
            interfaceId == type(IERC165).interfaceId;
    }

    /// @inheritdoc IHarborPauser_v1
    function paused() external pure returns (bool) {
        return true;
    }

    /*//////////////////////////////////////////////////////////////////////////
                                  INTERNAL FUNCTIONS
    //////////////////////////////////////////////////////////////////////////*/

    /// @notice Authorize upgrades - only owner can upgrade
    /// @dev This is the only way to "unpause" - upgrade to a functional implementation
    function _authorizeUpgrade(address) internal override onlyOwner {} // solhint-disable-line no-empty-blocks

    /*//////////////////////////////////////////////////////////////////////////
                                  FALLBACK
    //////////////////////////////////////////////////////////////////////////*/

    /// @dev Fallback function - all calls revert with Paused error
    /// @dev This includes ether transfers and any function calls
    // solhint-disable-next-line payable-fallback
    fallback() external {
        revert Paused("Contract is paused and all functions are disabled");
    }
}
