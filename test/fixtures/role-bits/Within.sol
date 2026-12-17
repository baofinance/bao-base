// SPDX-License-Identifier: MIT
pragma solidity 0.8.30;

// Contracts whose roles validate's role-bits check reads, one case each.

uint256 constant FILE_LEVEL_ROLE = 1 << 0;

library LibraryRoles {
    uint256 internal constant LIBRARY_ROLE = 1 << 0;
}

// The role bits, as bao-base's BaoRoles_v2 gives them.
abstract contract RoleBits {
    uint256 internal constant _ROLE_0 = 1 << 0;
    uint256 internal constant _ROLE_1 = 1 << 1;
    uint256 internal constant _ROLE_2 = 1 << 2;
    uint256 internal constant _ROLE_3 = 1 << 3;
}

// Each role on a bit of its own.
contract Distinct is RoleBits {
    uint256 public constant FIRST_ROLE = _ROLE_0;
    uint256 public constant SECOND_ROLE = _ROLE_1;
}

// Two roles on one bit.
contract Shared is RoleBits {
    uint256 public constant FIRST_ROLE = _ROLE_1;
    uint256 public constant SECOND_ROLE = _ROLE_1;
}

// A base's role and the derived contract's on one bit.
abstract contract BaseWithRole is RoleBits {
    uint256 public constant BASE_ROLE = _ROLE_0;
}

contract DerivedOnBaseBit is BaseWithRole {
    uint256 public constant DERIVED_ROLE = _ROLE_0;
}

// The shape of harbor's reward bases: the distributor takes its roles as constructor parameters, the accumulator
// passes them on, and the pool gives them from private constants of the same names.
abstract contract Distributor is RoleBits {
    uint256 public immutable MANAGER_ROLE;
    uint256 public immutable DEPOSITOR_ROLE;

    constructor(uint256 managerRole, uint256 depositorRole) {
        MANAGER_ROLE = managerRole;
        DEPOSITOR_ROLE = depositorRole;
    }
}

abstract contract Accumulator is Distributor {
    constructor(uint256 managerRole, uint256 depositorRole) Distributor(managerRole, depositorRole) {}
}

contract Pool is Accumulator {
    uint256 private constant _MANAGER_ROLE = _ROLE_0;
    uint256 public constant REBALANCER_ROLE = _ROLE_1;
    uint256 private constant _DEPOSITOR_ROLE = _ROLE_2;
    uint256 public constant EXEMPT_ROLE = _ROLE_3;

    constructor() Accumulator(_MANAGER_ROLE, _DEPOSITOR_ROLE) {}
}

// A pool that gives its rebalancer's bit to the base's manager role.
contract PoolGivingAPublicRole is Accumulator {
    uint256 public constant REBALANCER_ROLE = _ROLE_1;
    uint256 private constant _DEPOSITOR_ROLE = _ROLE_2;

    constructor() Accumulator(REBALANCER_ROLE, _DEPOSITOR_ROLE) {}
}

// A pool that gives the base's two roles in the wrong order.
contract PoolWithSwappedRoles is Accumulator {
    uint256 private constant _MANAGER_ROLE = _ROLE_0;
    uint256 private constant _DEPOSITOR_ROLE = _ROLE_2;

    constructor() Accumulator(_DEPOSITOR_ROLE, _MANAGER_ROLE) {}
}

// A role of no bit, and a role of two.
contract NoBit {
    uint256 public constant NONE_ROLE = 0;
}

contract TwoBits is RoleBits {
    uint256 public constant BOTH_ROLE = _ROLE_0 | _ROLE_1;
}

// The base's roles given at deployment.
contract SetAtDeployment is Distributor {
    constructor(uint256 managerRole, uint256 depositorRole) Distributor(managerRole, depositorRole) {}
}

// A role whose value the check does not evaluate.
contract Unevaluated {
    uint256 public constant HASHED_ROLE = uint256(keccak256("HASHED_ROLE"));
}

// A role held in storage.
contract Stored {
    uint256 public STORED_ROLE = 1;
}

// A role declared at file level, and one in a library, each named by a contract's code.
contract FileLevelOverlap is RoleBits {
    uint256 public constant OWN_ROLE = _ROLE_0;

    function fileLevelRole() external pure returns (uint256) {
        return FILE_LEVEL_ROLE;
    }
}

contract LibraryOverlap is RoleBits {
    uint256 public constant OWN_ROLE = _ROLE_0;

    function libraryRole() external pure returns (uint256) {
        return LibraryRoles.LIBRARY_ROLE;
    }
}

// A bit used without a role name.
contract UnnamedBit is RoleBits {
    uint256 public constant OWN_ROLE = _ROLE_0;

    function unnamedRole() external pure returns (uint256) {
        return _ROLE_3;
    }
}
