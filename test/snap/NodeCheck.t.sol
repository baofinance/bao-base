// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {DeploymentCheckLib} from "@bao-test/snap/DeploymentCheckLib.sol";
import {NodeCheck} from "@bao-test/snap/NodeCheck.sol";
import {DeployedCodeFixture} from "@bao-test/snap/fixtures/DeployedCodeFixture.sol";
import {DeployedCodeLinkingFixture} from "@bao-test/snap/fixtures/DeployedCodeLinkingFixture.sol";
import {BatchFileTextLib} from "@bao-test/snap/fixtures/BatchFileTextLib.sol";

/// NodeCheck's reads of what the verify commands give it: the transfers file, and the code of the implementations a
/// batch file installs. Its checks fork the node, and are run where a node is (harbor's rehearsals).
contract NodeCheckTest is NodeCheck, BaoForkBlocks {
    /// `transfersOf`, called externally, for a test that expects it to revert.
    function transfersOfText(string memory text) external pure returns (DeploymentCheckLib.Transfer[] memory) {
        return transfersOf(text);
    }

    /// An `implementation` line of a listing.
    function _implementationLine(
        address implementation,
        string memory contractType
    ) private pure returns (string memory) {
        return string.concat("implementation\t", vm.toString(implementation), "\t", contractType, "\n");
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

    // ── installedCodeFailures ─────────────────────────────────────────────────────────────────────

    /// A batch that installs nothing has no code to check.
    function test_installedCodeFailures_noneWhenTheBatchInstallsNothing() public view {
        string[] memory calls = new string[](1);
        calls[0] = BatchFileTextLib.call(address(0xA0), abi.encodeWithSignature("pause()"));
        assertEq(installedCodeFailures("", BatchFileTextLib.batch(calls)), "");
    }

    /// An implementation the batch installs that is the build's code of the type the listing names it by fails
    /// nothing.
    function test_installedCodeFailures_noneWhenItIsTheBuilds() public {
        address fixture = address(new DeployedCodeFixture(7));
        string[] memory calls = new string[](1);
        calls[0] = BatchFileTextLib.upgrade(address(0xA0), fixture);
        assertEq(
            installedCodeFailures(_implementationLine(fixture, "DeployedCodeFixture"), BatchFileTextLib.batch(calls)),
            ""
        );
    }

    /// Each implementation that fails is a line, in the batch's order: one the listing does not name, and one that
    /// is not the build's code of the type the listing names it by. One that is the build's code adds nothing.
    function test_installedCodeFailures_eachFailureALine() public {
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
            installedCodeFailures(listing, BatchFileTextLib.batch(calls)),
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
