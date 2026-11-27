// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoForkTest} from "@bao-test/BaoForkTest.sol";
import {ForkBlock, ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";

/// @dev The registry's lookups made from outside, so a refusal is a revert of a call a test can expect.
abstract contract RegistryCalls is BaoForkTest {
    function registeredBlockFromOutside(uint256 blockNumber) external pure returns (uint256) {
        return _registeredBlock(blockNumber);
    }

    function registeredTransactionFromOutside(bytes32 transaction) external pure returns (bytes32) {
        return _registeredTransaction(transaction);
    }

    function checkedForkBlocksFromOutside() external pure returns (ForkBlock[] memory) {
        return _checkedForkBlocks();
    }
}

/// @notice A fork is taken only at a block or transaction the registry holds: a registered block or transaction
///         passes, `LATEST` resolves to the highest block registered, and anything else is refused, naming it. The
///         registry is a fixture and no fork is created: these test the lookup every fork wrapper makes.
contract ForkBlockRegistryTest is RegistryCalls {
    bytes32 internal constant EXPLOIT = 0xb8701591c0fa3ee44a9f42379d167261f70e0532f7c0cea6fcda26ef999df3db;
    bytes32 internal constant UNREGISTERED = bytes32(uint256(1));

    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](4);
        entries[0] = ForkBlock("middle", 100, bytes32(0));
        entries[1] = ForkBlock("newer", 300, bytes32(0));
        entries[2] = ForkBlock("older", 50, bytes32(0));
        entries[3] = ForkBlock("exploit", 0, EXPLOIT);
    }

    // A block the registry holds is the block.
    function test_aRegisteredBlock_isTheBlock() public pure {
        assertEq(_registeredBlock(50), 50);
        assertEq(_registeredBlock(100), 100);
    }

    // LATEST is the highest block registered, wherever it is written.
    function test_latest_isTheHighestRegisteredBlock_notTheLastWritten() public pure {
        assertEq(_registeredBlock(LATEST), 300);
    }

    // A block the registry does not hold is refused, naming the block.
    function test_aBlockNotRegistered_isRefusedNamingIt() public {
        vm.expectRevert(bytes("the fork-block registry does not hold block 51"));
        this.registeredBlockFromOutside(51);
    }

    // Block zero is refused, though a transaction's entry holds zero as its number.
    function test_blockZero_isRefused_thoughATransactionsEntryHoldsZero() public {
        vm.expectRevert(bytes("the fork-block registry does not hold block 0"));
        this.registeredBlockFromOutside(0);
    }

    // A transaction the registry holds passes.
    function test_aRegisteredTransaction_passes() public pure {
        assertEq(_registeredTransaction(EXPLOIT), EXPLOIT);
    }

    // A transaction the registry does not hold is refused, naming the transaction.
    function test_aTransactionNotRegistered_isRefusedNamingIt() public {
        vm.expectRevert(
            bytes(
                "the fork-block registry does not hold transaction "
                "0x0000000000000000000000000000000000000000000000000000000000000001"
            )
        );
        this.registeredTransactionFromOutside(UNREGISTERED);
    }

    // Transaction zero is refused, though a block's entry holds zero as its transaction.
    function test_transactionZero_isRefused_thoughABlocksEntryHoldsZero() public {
        vm.expectRevert(
            bytes(
                "the fork-block registry does not hold transaction "
                "0x0000000000000000000000000000000000000000000000000000000000000000"
            )
        );
        this.registeredTransactionFromOutside(bytes32(0));
    }
}

/// @notice A registry of one transaction and no block: LATEST names no block, every block is refused, and its
///         transaction passes.
contract ForkBlockRegistryWithoutBlocksTest is RegistryCalls {
    bytes32 internal constant EXPLOIT = 0xb8701591c0fa3ee44a9f42379d167261f70e0532f7c0cea6fcda26ef999df3db;

    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](1);
        entries[0] = ForkBlock("exploit", 0, EXPLOIT);
    }

    // LATEST is refused when the registry holds no block.
    function test_latest_withNoBlockRegistered_isRefused() public {
        vm.expectRevert(bytes("the fork-block registry holds no block, so LATEST names none"));
        this.registeredBlockFromOutside(LATEST);
    }

    // A block is refused when the registry holds none.
    function test_aBlock_isRefused() public {
        vm.expectRevert(bytes("the fork-block registry does not hold block 1"));
        this.registeredBlockFromOutside(1);
    }

    // The transaction it holds passes.
    function test_itsTransaction_passes() public pure {
        assertEq(_registeredTransaction(EXPLOIT), EXPLOIT);
    }
}

/// @notice An empty registry refuses LATEST, every block and every transaction.
contract ForkBlockRegistryEmptyTest is RegistryCalls {
    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](0);
    }

    // LATEST, a block and a transaction are each refused.
    function test_everything_isRefused() public {
        vm.expectRevert(bytes("the fork-block registry holds no block, so LATEST names none"));
        this.registeredBlockFromOutside(LATEST);
        vm.expectRevert(bytes("the fork-block registry does not hold block 1"));
        this.registeredBlockFromOutside(1);
        vm.expectRevert(
            bytes(
                "the fork-block registry does not hold transaction "
                "0x0000000000000000000000000000000000000000000000000000000000000001"
            )
        );
        this.registeredTransactionFromOutside(bytes32(uint256(1)));
    }
}

/// @notice A registry naming one entry twice is refused at every lookup, naming the entry.
contract ForkBlockRegistryNameTwiceTest is RegistryCalls {
    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](3);
        entries[0] = ForkBlock("older", 50, bytes32(0));
        entries[1] = ForkBlock("newer", 300, bytes32(0));
        entries[2] = ForkBlock("older", 0, bytes32(uint256(7)));
    }

    // The lookup of a block the registry holds is refused, naming the entry held twice.
    function test_aNameRegisteredTwice_isRefusedNamingIt() public {
        vm.expectRevert(bytes("the fork-block registry names older twice"));
        this.registeredBlockFromOutside(300);
    }
}

/// @notice A registry naming an entry `latest`, the name `run anvil` gives the chain's head, is refused.
contract ForkBlockRegistryNamedLatestTest is RegistryCalls {
    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](2);
        entries[0] = ForkBlock("older", 50, bytes32(0));
        entries[1] = ForkBlock("latest", 300, bytes32(0));
    }

    // An entry named latest is refused.
    function test_aNameLatest_isRefused() public {
        vm.expectRevert(bytes("the fork-block registry names an entry latest, the name of the chain's head"));
        this.registeredBlockFromOutside(50);
    }
}

/// @notice An entry holding neither a block nor a transaction, and one holding both, are each refused, naming it.
contract ForkBlockRegistryMalformedTest is RegistryCalls {
    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](2);
        entries[0] = ForkBlock("older", 50, bytes32(0));
        entries[1] = ForkBlock("blank", 0, bytes32(0));
    }

    // An entry holding neither is refused, naming it.
    function test_anEntryHoldingNeither_isRefusedNamingIt() public {
        vm.expectRevert(
            bytes("the fork-block registry's entry blank holds neither a block nor a transaction, or both")
        );
        this.registeredBlockFromOutside(50);
    }
}

/// @notice An entry holding both a block and a transaction is refused, naming it.
contract ForkBlockRegistryBothTest is RegistryCalls {
    function _forkBlocks() internal pure override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](1);
        entries[0] = ForkBlock("both", 50, bytes32(uint256(7)));
    }

    // An entry holding both is refused, naming it.
    function test_anEntryHoldingBoth_isRefusedNamingIt() public {
        vm.expectRevert(bytes("the fork-block registry's entry both holds neither a block nor a transaction, or both"));
        this.registeredBlockFromOutside(50);
    }
}

/// @dev A repo's parent registry, of one block.
abstract contract ParentForkBlocks is ForkBlockRegistry {
    uint256 internal constant PARENTS = 10;

    function _forkBlocks() internal pure virtual override returns (ForkBlock[] memory entries) {
        entries = new ForkBlock[](1);
        entries[0] = ForkBlock("parents", PARENTS, bytes32(0));
    }
}

/// @dev A repo's registry over its parent's, adding two entries.
abstract contract ChildForkBlocks is ParentForkBlocks {
    uint256 internal constant CHILDS = 20;
    bytes32 internal constant CHILDS_TRANSACTION = bytes32(uint256(5));

    function _forkBlocks() internal pure virtual override returns (ForkBlock[] memory) {
        ForkBlock[] memory own = new ForkBlock[](2);
        own[0] = ForkBlock("childs", CHILDS, bytes32(0));
        own[1] = ForkBlock("childs-transaction", 0, CHILDS_TRANSACTION);
        return _extended(super._forkBlocks(), own);
    }
}

/// @notice A repo's registry holds its parent's entries, then its own, and a test takes forks at both. The test
///         inherits the fork base and the child's blocks contract, each of which reaches the registry.
contract ForkBlockRegistryLayersTest is RegistryCalls, ChildForkBlocks {
    // The parent's entry comes first, then the child's two, each as written.
    function test_aRepositorysRegistry_holdsItsParentsEntriesAndItsOwn() public pure {
        ForkBlock[] memory entries = _checkedForkBlocks();
        assertEq(entries.length, 3);
        assertEq(entries[0].name, "parents");
        assertEq(entries[0].number, PARENTS);
        assertEq(entries[1].name, "childs");
        assertEq(entries[1].number, CHILDS);
        assertEq(entries[2].name, "childs-transaction");
        assertEq(entries[2].transaction, CHILDS_TRANSACTION);
    }

    // A fork is taken at the parent's block, at the child's, and before the child's transaction.
    function test_eachLayersEntry_isRegistered() public pure {
        assertEq(_registeredBlock(PARENTS), PARENTS);
        assertEq(_registeredBlock(CHILDS), CHILDS);
        assertEq(_registeredBlock(LATEST), CHILDS);
        assertEq(_registeredTransaction(CHILDS_TRANSACTION), CHILDS_TRANSACTION);
    }

    // `_extended` puts the parent's entries first: an empty parent, an empty own list, one of each, and several.
    function test_extended_putsTheParentsEntriesFirst() public pure {
        ForkBlock[] memory none = new ForkBlock[](0);
        ForkBlock[] memory one = new ForkBlock[](1);
        one[0] = ForkBlock("a", 1, bytes32(0));
        ForkBlock[] memory two = new ForkBlock[](2);
        two[0] = ForkBlock("b", 2, bytes32(0));
        two[1] = ForkBlock("c", 3, bytes32(0));

        assertEq(_extended(none, none).length, 0);
        assertEq(_extended(none, two)[1].name, "c");
        assertEq(_extended(two, none)[0].name, "b");

        ForkBlock[] memory oneThenOne = _extended(one, two);
        assertEq(oneThenOne.length, 3);
        assertEq(oneThenOne[0].name, "a");
        assertEq(oneThenOne[1].name, "b");
        assertEq(oneThenOne[2].name, "c");

        ForkBlock[] memory twoThenTwo = _extended(two, two);
        assertEq(twoThenTwo.length, 4);
        assertEq(twoThenTwo[2].name, "b");
        assertEq(twoThenTwo[3].name, "c");
    }
}
