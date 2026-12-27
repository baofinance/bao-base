// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

// Contracts, each with the initializer that brings a proxy to it, `<Name>Initializer_v<N>` for `<Name>_v<N>`. An
// initializer's storage is its contract's own structs. Every link to a predecessor here is a documented
// byte-compatible one, so only the tie between an initializer and its contract tells the good from the bad.

// ── ACCEPTED: the initializer points at storage as its contract's own struct. It reads the slot of a struct held in
//    that one, which points no variable at storage. ──
contract SameStruct_v1 {
    /// @custom:storage-location erc7201:test.initializer.same
    struct S {
        uint256 total;
    }
}

/// @custom:bao-upgrades-from test/fixtures/BaoUpgradeInitializers.sol:SameStruct_v1
contract SameStruct_v2 {
    struct Account {
        uint256 balance;
    }

    /// @custom:storage-location erc7201:test.initializer.same
    /// @custom:bao-added floor
    /// @custom:bao-added ceiling
    /// @custom:bao-added accounts
    struct S {
        uint256 total;
        uint256 floor;
        uint256 ceiling;
        mapping(address holder => Account) accounts;
    }
}

/// @custom:bao-upgrades-from test/fixtures/BaoUpgradeInitializers.sol:SameStruct_v1
contract SameStructInitializer_v2 {
    bytes32 private constant _SLOT = 0x147737845aa421b1d6f36e8f88bf6100b930711f1b460cd1d29dc68145400e00;

    function migrate(uint256 floor, uint256 ceiling) external {
        SameStruct_v2.S storage $ = _s();
        $.floor = floor;
        $.ceiling = ceiling;
    }

    function accountSlot(address holder) external view returns (bytes32 slot) {
        SameStruct_v2.Account storage account = _s().accounts[holder];
        // solhint-disable-next-line no-inline-assembly
        assembly {
            slot := account.slot
        }
    }

    function _s() private pure returns (SameStruct_v2.S storage $) {
        // solhint-disable-next-line no-inline-assembly
        assembly {
            $.slot := _SLOT
        }
    }
}

// ── ACCEPTED: the initializer inherits its contract, and so its struct ──
contract InheritedStruct_v1 {
    /// @custom:storage-location erc7201:test.initializer.inherited
    struct S {
        uint256 total;
    }

    bytes32 private constant _SLOT = 0x02def318b7f5641af520e8dc84d0c46e51dc70489f75d26c9185d7f06ffe4f00;

    function _s() internal pure returns (S storage $) {
        // solhint-disable-next-line no-inline-assembly
        assembly {
            $.slot := _SLOT
        }
    }
}

contract InheritedStructInitializer_v1 is InheritedStruct_v1 {
    function initialize(uint256 total) external {
        _s().total = total;
    }
}

// ── REJECTED: the initializer writes through a copy of the struct, with the two new fields in each other's places.
//    The copy is as good a successor of the first version as the contract's own struct is. A base declares it and
//    points at it, so the initializer's own code holds neither. ──
contract CopiedStruct_v1 {
    /// @custom:storage-location erc7201:test.initializer.copied
    struct S {
        uint256 total;
    }
}

/// @custom:bao-upgrades-from test/fixtures/BaoUpgradeInitializers.sol:CopiedStruct_v1
contract CopiedStruct_v2 {
    /// @custom:storage-location erc7201:test.initializer.copied
    /// @custom:bao-added floor
    /// @custom:bao-added ceiling
    struct S {
        uint256 total;
        uint256 floor;
        uint256 ceiling;
    }
}

abstract contract CopiedStructStorage {
    /// @custom:storage-location erc7201:test.initializer.copied
    /// @custom:bao-added ceiling
    /// @custom:bao-added floor
    struct S {
        uint256 total;
        uint256 ceiling;
        uint256 floor;
    }

    bytes32 private constant _SLOT = 0xf42413e158ffe97f64ed9a1e5d9c9dc101c630080e7acf2a68f26c4b2db02e00;

    function _s() internal pure returns (S storage $) {
        // solhint-disable-next-line no-inline-assembly
        assembly {
            $.slot := _SLOT
        }
    }
}

/// @custom:bao-upgrades-from test/fixtures/BaoUpgradeInitializers.sol:CopiedStruct_v1
contract CopiedStructInitializer_v2 is CopiedStructStorage {
    function migrate(uint256 floor, uint256 ceiling) external {
        S storage $ = _s();
        $.floor = floor;
        $.ceiling = ceiling;
    }
}

// ── REJECTED: a base of the initializer points a local variable at storage, as a struct of no namespace declared at
//    file level. No function returns the pointer. ──
struct FileLevelStruct {
    uint256 total;
}

contract LocalPointer_v1 {
    /// @custom:storage-location erc7201:test.initializer.pointer
    struct S {
        uint256 total;
    }
}

abstract contract LocalPointerStorage {
    bytes32 private constant _SLOT = 0x9fd95a912c1342f1943fe988147ecb56ba44d8c9855bc1f8e8504d180d08b200;

    function _write(uint256 total) internal {
        FileLevelStruct storage $;
        // solhint-disable-next-line no-inline-assembly
        assembly {
            $.slot := _SLOT
        }
        $.total = total;
    }
}

contract LocalPointerInitializer_v1 is LocalPointerStorage {
    function initialize(uint256 total) external {
        _write(total);
    }
}

// ── REJECTED: the build has no contract of the initializer's name and version ──
contract OtherVersion_v1 {}

contract OtherVersionInitializer_v2 {}

// ── NOT INITIALIZERS: an interface and an abstract contract are deployed nowhere ──
interface INoContractInitializer_v1 {}

abstract contract AbstractInitializer_v1 {}
