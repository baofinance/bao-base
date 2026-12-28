// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {Deployer} from "@bao-script/deployment/Deployer.sol";
import {DeployedCodeLib} from "@bao-script/snap/DeployedCodeLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";
import {NodeCheck} from "@bao-script/snap/NodeCheck.sol";
import {ERC1967ProxyLeftUninitialized} from "@bao-test/mocks/ERC1967ProxyLeftUninitialized.sol";
import {CoverageSkipLib} from "@bao-test/snap/fixtures/CoverageSkipLib.sol";
import {DeployedCodeFixture} from "@bao-test/snap/fixtures/DeployedCodeFixture.sol";
import {
    DeployedCodeFixtureLib,
    DeployedCodeLinkingFixture
} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";
import {BatchFileTextLib} from "@bao-test/snap/fixtures/BatchFileTextLib.sol";

/// Writes a slot, and writes one then reverts: the writes a replay records.
contract SlotWriter {
    function write(uint256 slot, uint256 value) external {
        assembly {
            sstore(slot, value)
        }
    }

    function writeThenRevert(uint256 slot, uint256 value) external {
        assembly {
            sstore(slot, value)
        }
        revert("refused");
    }
}

/// A check that is also a deploy script's base, as harbor's batch checks are (`MarketHarvestCheck`'s `HarborDeployer`):
/// the two compose, each name declared once, or this file does not compile.
abstract contract NodeCheckBesideADeployer is NodeCheck, Deployer {}

/// Takes ether, or refuses it.
contract EtherTaker {
    bool public refuses;

    function setRefuses(bool refuses_) external {
        refuses = refuses_;
    }

    receive() external payable {
        require(!refuses, "refused");
    }
}

/// NodeCheck's reads of what the verify commands give it: the transfers and role updates files, the code the node
/// holds, the code of the implementations a batch file installs, and the replay of a batch's execution and of a
/// deploy's transactions. Its checks fork the node, and are run where a node is (harbor's rehearsals).
contract NodeCheckTest is NodeCheck, BaoForkBlocks {
    /// WETH on mainnet: a contract forge does not place in a test's environment.
    address private constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;

    /// A mined Safe execution, the one the Python tests measure (tests/bin/test_batch_execution.py): BTC::stETH's 1.3
    /// upgrade, the 142nd transaction of its block, which executes the batch file below.
    bytes32 private constant SAFE_EXECUTION = 0xd8e34b0a1d0678cfceff19187e37cd430c51173f18ed9bd251b851f443c11a56;
    uint256 private constant SAFE_EXECUTION_BLOCK = 26_427_184;
    string private constant SAFE_BATCH =
        "tests/bin/fixtures/safe-execution/Upgrade_MarketsToV3_mainnet_2026-11-12T19:51:49Z_BTC::stETH@harbor_multisig.json";

    /// The three implementations that batch file installs, in the order of its calls. Each was created after
    /// `SHARED_FORK_BLOCK`, so no proxy ran one there.
    address private constant SAFE_BATCH_FIRST_INSTALLED = 0x790Af56Acb88B5e353722c47B88d5871A57af57D;
    address private constant SAFE_BATCH_SECOND_INSTALLED = 0x508C9A213f4F91CFAB45aeeb70a3b3b9382c497f;
    address private constant SAFE_BATCH_THIRD_INSTALLED = 0xDACe407d79dAfDa98C973E4c75695155ee7C2321;

    /// The transactions on either side of the Safe execution in its block, each by its sender and the nonce it was
    /// sent at: the 141st (index 140), and the 143rd (index 142), which follows it. The execution's own sender and
    /// nonce.
    address private constant SENDER_BEFORE = 0x3ff8d98fe2cd35a641E10aC4965E5CD7c5dd25cA;
    uint64 private constant NONCE_BEFORE = 27_552;
    bytes32 private constant FOLLOWING_TRANSACTION = 0x5ce61cf8a4721d5db79c14cb335c80db06b84f4b5689fda0409d9ac9bf962100;
    address private constant SENDER_AFTER = 0x6dfE2B7695029DEeF976c7fD90972a3Ad7B2b5D1;
    uint64 private constant NONCE_AFTER = 21_998;
    address private constant EXECUTOR = 0xf1674FE69b2920b4de51E909cbf060dd78724CD8;
    uint64 private constant EXECUTOR_NONCE = 332;

    /// A mined deploy, harbor's v3 upgrade's (`Upgrade_MarketsToV3_mainnet`, from forge's record of its broadcast): its
    /// first two transactions, each a creation from one sender, in consecutive blocks; the second's block; and the
    /// Minter_v3 the second created.
    bytes32 private constant DEPLOY_FIRST = 0x96dc1f658ba4028f644a4d20a93460db8d709fbcb7598585143b052f95830c86;
    bytes32 private constant DEPLOY_SECOND = 0x10b903b4b8c99a78f40e215764d9a37abb6c340a34f8072045e7fba4189f8568;
    uint256 private constant DEPLOY_SECOND_BLOCK = 26_399_092;
    address private constant DEPLOYED_MINTER = 0x3b92861c54Eb6627672F33033D54b1A77Bb610D9;

    /// OpenZeppelin's `Initializable` slot (its `INITIALIZABLE_STORAGE`, the ERC-7201 slot of
    /// `openzeppelin.storage.Initializable`), and what `_disableInitializers()` leaves in it: the largest uint64, not
    /// initializing.
    bytes32 private constant INITIALIZABLE_SLOT = 0xf0c57e16840df040f15088dc2f81fe391c3923bec73e23a9662efc9c229c6a00;
    bytes32 private constant INITIALIZERS_DISABLED = bytes32(uint256(type(uint64).max));

    /// The execution taken as ending its block: no transaction named as following it.
    bool private _endsTheBlock;

    /// The transactions replayed in place of the Safe execution, when a test names them (`_replaying`).
    bytes32[] private _replayed;
    bool private _namesOthers;

    /// The content of the batch file the check reads, when a test saves one.
    string private _savedBatch;

    /// The implementations the check takes as compared by another check, when a test names them.
    address[] private _namedAsAnotherChecks;

    /// The block checked read as the verify commands give it, from the environment, which no test sets.
    bool private _readsTheEnvironmentsBlock;

    /// The replay's node, block and transactions: the Safe execution's, on mainnet.
    function _node() internal pure override returns (string memory) {
        return "mainnet";
    }

    /// The block checked: the Safe execution's, unless a test reads the environment's.
    function _checkedBlock() internal view override returns (uint256) {
        if (_readsTheEnvironmentsBlock) {
            return super._checkedBlock();
        }
        return SAFE_EXECUTION_BLOCK;
    }

    /// `selectTheDeployBlock`, called from outside, for a test to expect its revert.
    function selectTheDeployBlockFromOutside() external returns (uint256 forkId) {
        return selectTheDeployBlock();
    }

    /// The Safe execution, unless a test names other transactions.
    function _replayedTransactions() internal view override returns (bytes32[] memory hashes) {
        if (_namesOthers) {
            return _replayed;
        }
        hashes = new bytes32[](1);
        hashes[0] = SAFE_EXECUTION;
    }

    /// Replay `hashes` in place of the Safe execution.
    function _replaying(bytes32[] memory hashes) private {
        _namesOthers = true;
        _replayed = hashes;
    }

    /// The deploy's first two transactions, in the order sent.
    function _deploysFirstTwo() private pure returns (bytes32[] memory hashes) {
        hashes = new bytes32[](2);
        (hashes[0], hashes[1]) = (DEPLOY_FIRST, DEPLOY_SECOND);
    }

    /// The transaction after the Safe execution in its block, unless the test takes the execution as ending it.
    function _followingTransaction() internal view override returns (bool named, bytes32 hash) {
        if (_endsTheBlock) {
            return (false, bytes32(0));
        }
        return (true, FOLLOWING_TRANSACTION);
    }

    /// No batch saved, as the configurator's deploy saves none, unless a test saves one.
    function _batchSaved() internal view override returns (bool) {
        return bytes(_savedBatch).length != 0;
    }

    /// The batch file's content: what a test saved; when none did, the environment's file, which no test names.
    function _batch() internal view override returns (string memory) {
        if (_batchSaved()) {
            return _savedBatch;
        }
        return super._batch();
    }

    /// The implementations a test names as compared by another check: none, unless a test names them.
    function _comparedByAnotherCheck() internal view override returns (address[] memory) {
        return _namedAsAnotherChecks;
    }

    /// `_requireTheBuildsCode`, called from outside, for a test to expect its revert.
    function requireTheBuildsCodeFromOutside(string memory listing, uint256 restoredFrom) external {
        _requireTheBuildsCode(listing, restoredFrom);
    }

    /// An `implementation` line of a listing.
    function _implementationLine(
        address implementation,
        string memory contractType
    ) private pure returns (string memory) {
        return string.concat("implementation\t", vm.toString(implementation), "\t", contractType, "\n");
    }

    /// The code at `account` as this environment holds it.
    function _codeHere(address account) private view returns (bytes memory) {
        return account.code;
    }

    // ── the files verify-batch writes ─────────────────────────────────────────────────────────────

    /// A file verify-batch writes holds a value a line: its lines are those values, in order, the empty ones (the end
    /// of the last line, and a file of none) left out. Exercised with none, one and several.
    function test_linesOf_eachLineNotEmptyInOrder() public pure {
        assertEq(linesOf("").length, 0, "none");
        string[] memory one = linesOf("0xaa\n");
        assertEq(one.length, 1, "one");
        assertEq(one[0], "0xaa");
        string[] memory several = linesOf("0xaa\n\n0xbb\n0xcc\n");
        assertEq(several.length, 3, "several");
        assertEq(several[0], "0xaa");
        assertEq(several[1], "0xbb");
        assertEq(several[2], "0xcc");
    }

    // ── the code on the node ──────────────────────────────────────────────────────────────────────

    /// The code the node holds is asked of the node: at a library's deterministic address the fork holds forge's own
    /// copy of the library, and the chain holds none; at another contract the two are the same code.
    function test_codeOnTheNode_isTheChainsNotForgesCopy() public {
        createSelectFork("mainnet", SHARED_FORK_BLOCK);
        address library_ = address(DeployedCodeFixtureLib);
        assertGt(library_.code.length, 0, "the fork holds forge's copy of the library");
        assertEq(_codeOnTheNode(library_).length, 0, "the chain holds no code there");
        assertGt(WETH.code.length, 0, "the fork holds WETH's code");
        assertEq(keccak256(_codeOnTheNode(WETH)), keccak256(WETH.code), "the chain's code is the fork's");
    }

    // ── installedCodeFailures ─────────────────────────────────────────────────────────────────────

    /// A batch that installs nothing has no code to check.
    function test_installedCodeFailures_noneWhenTheBatchInstallsNothing() public {
        string[] memory calls = new string[](1);
        calls[0] = BatchFileTextLib.call(address(0xA0), abi.encodeWithSignature("pause()"));
        assertEq(
            installedCodeFailures(
                "",
                BatchFileTextLib.batch(calls),
                new DeployedCodeLib.Upgrade[](0),
                new address[](0),
                _codeHere
            ),
            ""
        );
    }

    /// An implementation the batch installs that is the build's code of the type the listing names it by fails
    /// nothing.
    function test_installedCodeFailures_noneWhenItIsTheBuilds() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        string[] memory calls = new string[](1);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), fixture);
        assertEq(
            installedCodeFailures(
                _implementationLine(fixture, "DeployedCodeFixture"),
                BatchFileTextLib.batch(calls),
                new DeployedCodeLib.Upgrade[](0),
                new address[](0),
                _codeHere
            ),
            ""
        );
    }

    /// An implementation the batch installs only into proxies that each ran it earlier is not compared with the
    /// build, though it is not the build's code: it restores code its proxy ran. Each proxy is found in `earlier`
    /// whatever their order.
    function test_installedCodeFailures_noneForAnImplementationEachProxyRanEarlier() public {
        CoverageSkipLib.skipUnderCoverage();
        address mistyped = address(new DeployedCodeLinkingFixture());
        string[] memory calls = new string[](2);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), mistyped);
        calls[1] = BatchFileTextLib.upgrade(address(0xA1), mistyped);
        DeployedCodeLib.Upgrade[] memory earlier = new DeployedCodeLib.Upgrade[](2);
        earlier[0] = DeployedCodeLib.Upgrade(address(0xA1), mistyped);
        earlier[1] = DeployedCodeLib.Upgrade(address(0xA0), mistyped);
        assertEq(
            installedCodeFailures(
                _implementationLine(mistyped, "DeployedCodeFixture"),
                BatchFileTextLib.batch(calls),
                earlier,
                new address[](0),
                _codeHere
            ),
            ""
        );
    }

    /// An implementation the batch installs into a proxy that did not run it earlier is compared with the build, though
    /// another proxy it goes into ran it: an old implementation passes only into a proxy that ran it. It is compared
    /// once.
    function test_installedCodeFailures_anImplementationAProxyDidNotRunIsCompared() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address mistyped = address(new DeployedCodeLinkingFixture());
        string[] memory calls = new string[](2);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), mistyped);
        calls[1] = BatchFileTextLib.upgrade(address(0xA1), mistyped);
        DeployedCodeLib.Upgrade[] memory earlier = new DeployedCodeLib.Upgrade[](1);
        earlier[0] = DeployedCodeLib.Upgrade(address(0xA0), mistyped);
        assertEq(
            installedCodeFailures(
                _implementationLine(mistyped, "DeployedCodeFixture"),
                BatchFileTextLib.batch(calls),
                earlier,
                new address[](0),
                _codeHere
            ),
            string.concat(
                "the code at ",
                vm.toString(mistyped),
                " is ",
                vm.toString(mistyped.code.length),
                " bytes, and DeployedCodeFixture's in the build ",
                vm.toString(fixture.code.length),
                "; the artifact nearest it is DeployedCodeLinkingFixture.sol/DeployedCodeLinkingFixture.json"
            )
        );
    }

    /// Each implementation that fails is a line, in the batch's order: one the listing does not name, and one that
    /// is not the build's code of the type the listing names it by. One that is the build's code adds nothing.
    function test_installedCodeFailures_eachFailureALine() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address unlisted = address(new DeployedCodeFixture(8));
        address mistyped = address(new DeployedCodeLinkingFixture());
        string memory listing = string.concat(
            _implementationLine(fixture, "DeployedCodeFixture"),
            _implementationLine(mistyped, "DeployedCodeFixture")
        );
        string[] memory calls = new string[](3);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), fixture);
        calls[1] = BatchFileTextLib.upgrade(address(0xA1), unlisted);
        calls[2] = BatchFileTextLib.upgrade(address(0xA2), mistyped);
        assertEq(
            installedCodeFailures(
                listing,
                BatchFileTextLib.batch(calls),
                new DeployedCodeLib.Upgrade[](0),
                new address[](0),
                _codeHere
            ),
            string.concat(
                "the listing names no implementation at ",
                vm.toString(unlisted),
                "\nthe code at ",
                vm.toString(mistyped),
                " is ",
                vm.toString(mistyped.code.length),
                " bytes, and DeployedCodeFixture's in the build ",
                vm.toString(fixture.code.length),
                "; the artifact nearest it is DeployedCodeLinkingFixture.sol/DeployedCodeLinkingFixture.json"
            )
        );
    }

    /// An implementation the check names as compared by another check is not compared with the build, though it is not
    /// the build's code of the type the listing names it by: the check of the deploy that created it compares it with
    /// the build that made it. An implementation the check does not name is compared. Exercised with one named, and
    /// with two, which name every implementation the batch installs.
    function test_installedCodeFailures_leavesOutAnImplementationAnotherCheckCompares() public {
        address mistyped = address(new DeployedCodeLinkingFixture());
        address unlisted = address(new DeployedCodeFixture(8));
        string[] memory calls = new string[](2);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), mistyped);
        calls[1] = BatchFileTextLib.upgrade(address(0xA1), unlisted);
        string memory listing = _implementationLine(mistyped, "DeployedCodeFixture");
        address[] memory one = new address[](1);
        one[0] = mistyped;
        address[] memory two = new address[](2);
        (two[0], two[1]) = (unlisted, mistyped);

        assertEq(
            installedCodeFailures(
                listing,
                BatchFileTextLib.batch(calls),
                new DeployedCodeLib.Upgrade[](0),
                one,
                _codeHere
            ),
            string.concat("the listing names no implementation at ", vm.toString(unlisted)),
            "one named: the other is compared"
        );
        assertEq(
            installedCodeFailures(
                listing,
                BatchFileTextLib.batch(calls),
                new DeployedCodeLib.Upgrade[](0),
                two,
                _codeHere
            ),
            "",
            "both named: none is compared"
        );
    }

    /// The code check of a batch file leaves out the implementations the check names as compared by another check
    /// (`_comparedByAnotherCheck`), and compares the rest. The mined Safe execution's batch installs three
    /// implementations, none a restore from `SHARED_FORK_BLOCK`, and the listing names none: with the first two named
    /// as another check's, the check stops on the third alone.
    function test_requireTheBuildsCode_leavesOutTheImplementationsAnotherCheckCompares() public {
        _savedBatch = vm.readFile(SAFE_BATCH);
        _namedAsAnotherChecks.push(SAFE_BATCH_FIRST_INSTALLED);
        _namedAsAnotherChecks.push(SAFE_BATCH_SECOND_INSTALLED);
        createSelectFork("mainnet", SHARED_FORK_BLOCK);

        vm.expectRevert(
            abi.encodeWithSelector(
                CodeNotTheBuilds.selector,
                string.concat("the listing names no implementation at ", vm.toString(SAFE_BATCH_THIRD_INSTALLED))
            )
        );
        this.requireTheBuildsCodeFromOutside("", SHARED_FORK_BLOCK);
    }

    /// A deploy that saved no batch installs nothing through one: the code check reads no batch file, and compares
    /// nothing. No batch file is named here, so a read of one would stop the test.
    function test_requireTheBuildsCode_readsNoBatchWhereTheDeploySavedNone() public {
        assertFalse(vm.envExists(BATCH_FILE), "fixture: no batch file is named");
        _requireTheBuildsCode("", SAFE_EXECUTION_BLOCK);
    }

    // ── createdCodeFailures ───────────────────────────────────────────────────────────────────────

    /// A `proxy` line of a listing.
    function _proxyLine(string memory key, address proxy) private pure returns (string memory) {
        return string.concat("proxy\t", key, "\t", vm.toString(proxy), "\n");
    }

    /// A proxy whose ERC-1967 slot holds `implementation`.
    function _proxyOf(address implementation) private returns (address) {
        return address(new ERC1967ProxyLeftUninitialized(implementation));
    }

    /// A deploy that created no proxy under the prefix has no code to check: each proxy under it existed before,
    /// though its implementation is not the build's code of the type the listing names it by.
    function test_createdCodeFailures_noneWhenTheDeployCreatedNone() public {
        CoverageSkipLib.skipUnderCoverage();
        address mistyped = address(new DeployedCodeLinkingFixture());
        address[] memory existed = new address[](2);
        existed[0] = _proxyOf(mistyped);
        existed[1] = _proxyOf(mistyped);
        string memory listing = string.concat(
            _proxyLine("GOLD::pool", existed[0]),
            _proxyLine("GOLD::token", existed[1]),
            _implementationLine(mistyped, "DeployedCodeFixture")
        );
        assertEq(createdCodeFailures(listing, "GOLD::", existed, _codeHere), "");
    }

    /// A proxy the deploy created, behind the build's code of the type the listing names its implementation by, fails
    /// nothing.
    function test_createdCodeFailures_noneWhenACreatedProxyRunsTheBuilds() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        string memory listing = string.concat(
            _proxyLine("GOLD::pool", _proxyOf(fixture)),
            _implementationLine(fixture, "DeployedCodeFixture")
        );
        assertEq(createdCodeFailures(listing, "GOLD::", new address[](0), _codeHere), "");
    }

    /// Each proxy the deploy created behind code that is not the build's of the type the listing names it by is a
    /// line, in the listing's order.
    function test_createdCodeFailures_eachFailureALine() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address mistyped = address(new DeployedCodeLinkingFixture());
        string memory listing = string.concat(
            _proxyLine("GOLD::pool", _proxyOf(mistyped)),
            _proxyLine("GOLD::token", _proxyOf(mistyped)),
            _implementationLine(mistyped, "DeployedCodeFixture")
        );
        string memory failure = string.concat(
            "the code at ",
            vm.toString(mistyped),
            " is ",
            vm.toString(mistyped.code.length),
            " bytes, and DeployedCodeFixture's in the build ",
            vm.toString(fixture.code.length),
            "; the artifact nearest it is DeployedCodeLinkingFixture.sol/DeployedCodeLinkingFixture.json"
        );
        assertEq(
            createdCodeFailures(listing, "GOLD::", new address[](0), _codeHere),
            string.concat(failure, "\n", failure)
        );
    }

    /// A proxy the deploy created outside the prefix is not the check's: its code is not compared.
    function test_createdCodeFailures_skipsAProxyOutsideThePrefix() public {
        CoverageSkipLib.skipUnderCoverage();
        address fixture = address(new DeployedCodeFixture(7));
        address mistyped = address(new DeployedCodeLinkingFixture());
        string memory listing = string.concat(
            _proxyLine("GOLD::pool", _proxyOf(fixture)),
            _proxyLine("SILVER::pool", _proxyOf(mistyped)),
            _implementationLine(fixture, "DeployedCodeFixture"),
            _implementationLine(mistyped, "DeployedCodeFixture")
        );
        assertEq(createdCodeFailures(listing, "GOLD::", new address[](0), _codeHere), "");
    }

    // ── the replay ────────────────────────────────────────────────────────────────────────────────

    /// The slots a recorded execution wrote on the accounts watched: each once, with the value written last; a
    /// reverted write, and a write to an account not watched, left out.
    function test_writtenOf_eachSlotOnceWithItsLastValue() public {
        SlotWriter watched = new SlotWriter();
        SlotWriter other = new SlotWriter();
        vm.startStateDiffRecording();
        watched.write(1, 5);
        watched.write(1, 6);
        watched.write(2, 7);
        try watched.writeThenRevert(3, 9) {} catch {} // solhint-disable-line no-empty-blocks
        other.write(4, 1);
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();
        address[] memory on = new address[](1);
        on[0] = address(watched);

        (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values) = writtenOf(accesses, on);

        assertEq(written.length, 2, "two slots written");
        assertEq(written[0].account, address(watched));
        assertEq(written[0].slot, bytes32(uint256(1)));
        assertEq(values[0], bytes32(uint256(6)));
        assertEq(written[1].account, address(watched));
        assertEq(written[1].slot, bytes32(uint256(2)));
        assertEq(values[1], bytes32(uint256(7)));
    }

    /// The ether a recorded execution moved: each call that carried value and was not reverted, from the caller to the
    /// account called.
    function test_etherOf_eachValueMovedByACallNotReverted() public {
        EtherTaker taker = new EtherTaker();
        EtherTaker refuser = new EtherTaker();
        refuser.setRefuses(true);
        vm.deal(address(this), 10);
        vm.startStateDiffRecording();
        (bool sent, ) = payable(address(taker)).call{value: 3}("");
        (bool refused, ) = payable(address(refuser)).call{value: 4}("");
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();
        assertTrue(sent && !refused, "the taker took, the refuser refused");

        EtherMoved[] memory moved = etherOf(accesses);

        assertEq(moved.length, 1, "one movement");
        assertEq(moved[0].from, address(this));
        assertEq(moved[0].to, address(taker));
        assertEq(moved[0].amount, 3);
    }

    /// Each slot that holds other than what the replay left in it is reported with both values; one that holds it is
    /// not.
    function test_replayFailures_reportEachSlotHoldingOtherThanTheReplayLeft() public {
        SlotWriter account = new SlotWriter();
        account.write(1, 5);
        account.write(2, 8);
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](2);
        written[0] = DeploymentSnapLib.Slot(address(account), bytes32(uint256(1)));
        written[1] = DeploymentSnapLib.Slot(address(account), bytes32(uint256(2)));
        bytes32[] memory values = new bytes32[](2);
        values[0] = bytes32(uint256(5));
        values[1] = bytes32(uint256(9));

        assertEq(
            replayFailures(written, values),
            string.concat(
                "slot ",
                vm.toString(bytes32(uint256(2))),
                " of ",
                vm.toString(address(account)),
                ": the replay left ",
                vm.toString(bytes32(uint256(9))),
                ", the chain holds ",
                vm.toString(bytes32(uint256(8)))
            )
        );
    }

    /// A deploy is checked at the block verify-script names, the state the deploy left, whatever the node mined since.
    function test_selectTheDeployBlock_isTheBlockNamed() public {
        selectTheDeployBlock();

        assertEq(block.number, SAFE_EXECUTION_BLOCK, "the block named");
    }

    /// A deploy is checked at the block the verify commands name, and at no other: given none, the check fails, naming
    /// the variable it reads, rather than read the node's head, where a batch run after the deploy would be read too.
    function test_selectTheDeployBlock_failsWhenNoBlockIsNamed() public {
        _readsTheEnvironmentsBlock = true;
        vm.expectRevert(bytes('vm.envUint: environment variable "BAO_CHECK_BLOCK" not found'));
        this.selectTheDeployBlockFromOutside();
    }

    /// The node just before the transactions replayed, a batch's execution, has its block's earlier transactions
    /// applied, and not the execution: the 141st transaction's sender has sent it, and the execution's sender has not
    /// sent the execution.
    function test_forkBeforeTheTransactions_isJustBeforeTheFirst() public {
        vm.selectFork(forkBeforeTheTransactions());

        assertEq(block.number, SAFE_EXECUTION_BLOCK, "the execution's block");
        assertEq(vm.getNonce(SENDER_BEFORE), NONCE_BEFORE + 1, "the transaction before the execution has run");
        assertEq(vm.getNonce(EXECUTOR), EXECUTOR_NONCE, "the execution has not run");
    }

    /// The node just after the batch's execution has the execution applied, and not the transaction that follows it in
    /// its block.
    function test_selectAfterTheBatch_isJustAfterTheExecution() public {
        selectAfterTheBatch();

        assertEq(vm.getNonce(EXECUTOR), EXECUTOR_NONCE + 1, "the execution has run");
        assertEq(vm.getNonce(SENDER_AFTER), NONCE_AFTER, "the transaction after the execution has not run");
    }

    /// An execution that ends its block is checked at its block: every transaction of it has run, the one after the
    /// execution included.
    function test_selectAfterTheBatch_isItsBlockWhenTheExecutionEndsIt() public {
        _endsTheBlock = true;

        selectAfterTheBatch();

        assertEq(block.number, SAFE_EXECUTION_BLOCK, "the execution's block");
        assertGt(vm.getNonce(SENDER_AFTER), NONCE_AFTER, "the block's later transactions have run");
    }

    /// A mined Safe execution, replayed from the node just before it, leaves in each slot it wrote what the node holds
    /// just after it; among them, the implementation slot of the contract its first call upgrades.
    function test_replay_ofAMinedSafeExecutionLeavesWhatTheChainHolds() public {
        address[] memory on = new address[](1);
        on[0] = vm.parseJsonAddress(vm.readFile(SAFE_BATCH), ".transactions[0].to");
        selectAfterTheBatch();

        (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values, ) = _replay(on);

        bool upgraded;
        for (uint256 i = 0; i < written.length; ++i) {
            upgraded = upgraded || written[i].slot == ERC1967Utils.IMPLEMENTATION_SLOT;
        }
        assertTrue(upgraded, "the replay wrote the upgraded contract's implementation slot");
        assertEq(replayFailures(written, values), "");
    }

    // ── a deploy's transactions ───────────────────────────────────────────────────────────────────

    /// A deploy's transactions in two blocks, replayed in order on one fork of the node just before the first: the
    /// second, from the later block, runs there too, and leaves what the chain holds after its block in the slot it
    /// wrote, the initializer slot of the Minter_v3 it created.
    function test_replay_ofADeploysTransactionsInLaterBlocksLeavesWhatTheChainHolds() public {
        _replaying(_deploysFirstTwo());
        address[] memory on = new address[](1);
        on[0] = DEPLOYED_MINTER;
        vm.createSelectFork(_node(), DEPLOY_SECOND_BLOCK);

        (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values, ) = _replay(on);

        assertEq(written.length, 1, "one slot of the Minter_v3 written");
        assertEq(written[0].account, DEPLOYED_MINTER);
        assertEq(written[0].slot, INITIALIZABLE_SLOT);
        assertEq(values[0], INITIALIZERS_DISABLED);
        assertEq(replayFailures(written, values), "");
    }

    /// A deploy whose transactions wrote no slot of an account named passes: the v3 deploy's wrote none of WETH's. The
    /// node is selected where the deploy left it, as the check selects it.
    function test_requireTheDeployWroteNone_passesWhenItWroteNoAccountNamed() public {
        _replaying(_deploysFirstTwo());
        address[] memory on = new address[](1);
        on[0] = WETH;
        vm.createSelectFork(_node(), DEPLOY_SECOND_BLOCK);

        requireTheDeployWroteNone(on);
    }

    /// A deploy whose transactions wrote a slot of an account named stops the check, each slot written a line with the
    /// value written last: the Minter_v3 the second transaction created, its initializers disabled. WETH, also named,
    /// is not written.
    /// forge-config: default.allow_internal_expect_revert = true
    function test_requireTheDeployWroteNone_reportsEachSlotItWroteOnAnAccountNamed() public {
        _replaying(_deploysFirstTwo());
        address[] memory on = new address[](2);
        (on[0], on[1]) = (WETH, DEPLOYED_MINTER);
        string memory report = string.concat(
            "slot ",
            vm.toString(INITIALIZABLE_SLOT),
            " of ",
            vm.toString(DEPLOYED_MINTER),
            ": the deploy wrote ",
            vm.toString(INITIALIZERS_DISABLED)
        );
        vm.createSelectFork(_node(), DEPLOY_SECOND_BLOCK);

        vm.expectRevert(abi.encodeWithSelector(DeployWroteAListedProxy.selector, report));
        requireTheDeployWroteNone(on);
    }

    /// A deploy that sent no transaction wrote nothing: it passes, with nothing replayed and no fork before a first
    /// transaction.
    function test_requireTheDeployWroteNone_passesWhenItSentNothing() public {
        _replaying(new bytes32[](0));
        address[] memory on = new address[](1);
        on[0] = WETH;

        requireTheDeployWroteNone(on);
    }
}
