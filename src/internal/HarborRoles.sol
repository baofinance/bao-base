// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {HarborCheckOwner} from "@bao/internal/HarborCheckOwner.sol";
import {HarborRolesCore} from "@bao/internal/HarborRolesCore.sol";

/// @title Harbor Roles
/// @author rootminus0x1 a barefaced copy of Solady's OwnableRoles contract
/// (https://github.com/vectorized/solady/blob/main/src/auth/OwnableRoles.sol)
/// @notice It is a copy of Solady's 'OwnableRoles' with the necessary 'Ownable' part
/// moved into a base contract 'HarborCheckOwner'.
/// We retain Solady's seed-based storage mechanism for user roles; ownership is provided
/// by `HarborCheckOwner` (and is not stored in the same seed slot).
/// This change allows it to be mixed in with 'HarborOwnable' to create a roles enabled version of it
/// it also adds IRC165 interface query support
abstract contract HarborRoles is HarborCheckOwner, HarborRolesCore {
    /// @dev The owner the roles checks see is the one every owner check sees, so a pending owner whose time has come
    /// passes `onlyOwnerOrRoles` and `onlyRolesOrOwner`, and the deployer no longer does.
    function _isOwner(address user) internal view virtual override returns (bool) {
        return user == _owner();
    }

    /*//////////////////////////////////////////////////////////////////////////
                               PUBLIC VIEW FUNCTIONS
    //////////////////////////////////////////////////////////////////////////*/
}
