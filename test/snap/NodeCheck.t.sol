// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {DeploymentCheckLib} from "@bao-script/snap/DeploymentCheckLib.sol";
import {NodeCheck} from "@bao-script/snap/NodeCheck.sol";
import {CoverageSkipLib} from "@bao-test/snap/fixtures/CoverageSkipLib.sol";
import {DeployedCodeFixture} from "@bao-test/snap/fixtures/DeployedCodeFixture.sol";
import {
    DeployedCodeFixtureLib,
    DeployedCodeLinkingFixture
} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";
import {BatchFileTextLib} from "@bao-test/snap/fixtures/BatchFileTextLib.sol";

/// NodeCheck's reads of what the verify commands give it: the transfers and role updates files, the code the node
/// holds, and the code of the implementations a batch file installs. Its checks fork the node, and are run where a
/// node is (harbor's rehearsals).
contract NodeCheckTest is NodeCheck, BaoForkBlocks {
    /// WETH on mainnet: a contract forge does not place in a test's environment.
    address private constant WETH = 0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2;

    /// `transfersOf`, called externally, for a test that expects it to revert.
    function transfersOfText(string memory text) external pure returns (DeploymentCheckLib.Transfer[] memory) {
        return transfersOf(text);
    }

    /// `roleUpdatesOf`, called externally, for a test that expects it to revert.
    function roleUpdatesOfText(string memory text) external pure returns (DeploymentCheckLib.RoleUpdate[] memory) {
        return roleUpdatesOf(text);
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

    function _assertTransfer(
        DeploymentCheckLib.Transfer memory transfer,
        address token,
        address from,
        address to,
        uint256 amount
    ) private pure {
        assertEq(transfer.token, token);
        assertEq(transfer.from, from);
        assertEq(transfer.to, to);
        assertEq(transfer.amount, amount);
    }

    function _assertRoleUpdate(
        DeploymentCheckLib.RoleUpdate memory update,
        address contractAddress,
        address holder,
        uint256 roles
    ) private pure {
        assertEq(update.contractAddress, contractAddress);
        assertEq(update.holder, holder);
        assertEq(update.roles, roles);
    }

    // ── transfersOf ───────────────────────────────────────────────────────────────────────────────

    /// A file of no line holds no transfer.
    function test_transfersOf_anEmptyFileHoldsNone() public pure {
        assertEq(transfersOf("").length, 0);
    }

    /// A line is a transfer: the token, the sender, the receiver and the amount, as verify-batch writes them.
    function test_transfersOf_oneLine() public pure {
        DeploymentCheckLib.Transfer[] memory transfers = transfersOf(
            "0x00000000000000000000000000000000000000aa\t0x00000000000000000000000000000000000000bb\t"
            "0x00000000000000000000000000000000000000cc\t1000000000000000000\n"
        );
        assertEq(transfers.length, 1);
        _assertTransfer(transfers[0], address(0xAA), address(0xBB), address(0xCC), 1 ether);
    }

    /// Several lines are several transfers, in the file's order.
    function test_transfersOf_severalLinesInOrder() public pure {
        DeploymentCheckLib.Transfer[] memory transfers = transfersOf(
            "0x00000000000000000000000000000000000000aa\t0x00000000000000000000000000000000000000bb\t"
            "0x00000000000000000000000000000000000000cc\t1\n"
            "0x00000000000000000000000000000000000000dd\t0x00000000000000000000000000000000000000cc\t"
            "0x0000000000000000000000000000000000000000\t2\n"
        );
        assertEq(transfers.length, 2);
        _assertTransfer(transfers[0], address(0xAA), address(0xBB), address(0xCC), 1);
        _assertTransfer(transfers[1], address(0xDD), address(0xCC), address(0), 2);
    }

    /// A line of other fields stops the read, naming the line.
    function test_transfersOf_aLineOfOtherFieldsStops() public {
        vm.expectRevert(abi.encodeWithSelector(NodeCheck.TransferLineNotRead.selector, "0xaa\t0xbb\t5"));
        this.transfersOfText("0xaa\t0xbb\t5\n");
    }

    // ── roleUpdatesOf ─────────────────────────────────────────────────────────────────────────────

    /// A file of no line holds no role update.
    function test_roleUpdatesOf_anEmptyFileHoldsNone() public pure {
        assertEq(roleUpdatesOf("").length, 0);
    }

    /// A line is a role update: the contract, the holder and the roles it has after the update, as verify-batch
    /// writes them.
    function test_roleUpdatesOf_oneLine() public pure {
        DeploymentCheckLib.RoleUpdate[] memory updates = roleUpdatesOf(
            "0x00000000000000000000000000000000000000aa\t0x00000000000000000000000000000000000000bb\t3\n"
        );
        assertEq(updates.length, 1);
        _assertRoleUpdate(updates[0], address(0xAA), address(0xBB), 3);
    }

    /// Several lines are several role updates, in the file's order.
    function test_roleUpdatesOf_severalLinesInOrder() public pure {
        DeploymentCheckLib.RoleUpdate[] memory updates = roleUpdatesOf(
            "0x00000000000000000000000000000000000000aa\t0x00000000000000000000000000000000000000bb\t3\n"
            "0x00000000000000000000000000000000000000cc\t0x00000000000000000000000000000000000000bb\t0\n"
        );
        assertEq(updates.length, 2);
        _assertRoleUpdate(updates[0], address(0xAA), address(0xBB), 3);
        _assertRoleUpdate(updates[1], address(0xCC), address(0xBB), 0);
    }

    /// A line of other fields stops the read, naming the line.
    function test_roleUpdatesOf_aLineOfOtherFieldsStops() public {
        vm.expectRevert(abi.encodeWithSelector(NodeCheck.RoleUpdateLineNotRead.selector, "0xaa\t0xbb\t3\t4"));
        this.roleUpdatesOfText("0xaa\t0xbb\t3\t4\n");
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
        assertEq(installedCodeFailures("", BatchFileTextLib.batch(calls), _codeHere), "");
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
                _codeHere
            ),
            ""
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
            installedCodeFailures(listing, BatchFileTextLib.batch(calls), _codeHere),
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
}
