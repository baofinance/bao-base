// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// A contract that gives its base's roles in its inheritance list, which is read in the file's scope: the names it
// gives are file-level constants.

uint256 constant _MANAGER_ROLE = 1 << 0;
uint256 constant _DEPOSITOR_ROLE = 1 << 2;

abstract contract ListedDistributor {
    uint256 public immutable MANAGER_ROLE;
    uint256 public immutable DEPOSITOR_ROLE;

    constructor(uint256 managerRole, uint256 depositorRole) {
        MANAGER_ROLE = managerRole;
        DEPOSITOR_ROLE = depositorRole;
    }
}

contract PoolByInheritanceList is ListedDistributor(_MANAGER_ROLE, _DEPOSITOR_ROLE) {}
