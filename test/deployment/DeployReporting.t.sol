// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {BaoTest} from "@bao-test/BaoTest.sol";
import {DeployReporting} from "@bao-script/deployment/DeployReporting.sol";

/// @notice Exposes the text each report composes from its arguments.
contract ReportingHarness is DeployReporting {
    function noTransactionsMessage(
        uint256 executed,
        uint256 awaiting,
        bool executesHere,
        string memory executor
    ) external pure returns (string memory) {
        return _noTransactionsMessage(executed, awaiting, executesHere, executor);
    }

    function ownershipTransferMessage(
        string memory salt,
        string memory ownerLabel,
        bool alreadyOwned
    ) external pure returns (string memory) {
        return _ownershipTransferMessage(salt, ownerLabel, alreadyOwned);
    }
}

/// @notice Exposes each report method, and answers the predicate with false after a call to `reportingAsked()`, so a
///         test sees each time a report asks whether to speak.
contract ReportingSpy is DeployReporting {
    /// @notice Does nothing: a test expects the call itself.
    function reportingAsked() external pure {}

    function _shouldReport() internal view override returns (bool) {
        ReportingSpy(address(this)).reportingAsked();
        return false;
    }

    function reportRun(string memory what, string memory saltPrefix_, string memory network) external view {
        _reportRun(what, saltPrefix_, network);
    }

    function reportRunComplete(string memory what) external view {
        _reportRunComplete(what);
    }

    function reportSection(string memory title) external view {
        _reportSection(title);
    }

    function reportContract(string memory key) external view {
        _reportContract(key);
    }

    function reportImplementation(address implementation) external view {
        _reportImplementation(implementation);
    }

    function reportProxy(address proxy) external view {
        _reportProxy(proxy);
    }

    function reportDetail(string memory label, address value) external view {
        _reportDetail(label, value);
    }

    function reportOwnershipTransfer(string memory salt, string memory ownerLabel, bool alreadyOwned) external view {
        _reportOwnershipTransfer(salt, ownerLabel, alreadyOwned);
    }

    function reportNoTransactions(
        uint256 executed,
        uint256 awaiting,
        bool executesHere,
        string memory executor
    ) external view {
        _reportNoTransactions(executed, awaiting, executesHere, executor);
    }

    function reportBatchSaved(string memory path, uint256 count) external view {
        _reportBatchSaved(path, count);
    }

    function reportExecuting(string memory description) external view {
        _reportExecuting(description);
    }
}

/// @notice The text an operator reads, for each report whose wording depends on its arguments.
contract DeployReportingTest is BaoTest {
    ReportingHarness internal reporting;

    function setUp() public {
        reporting = new ReportingHarness();
    }

    // ── an empty flush ────────────────────────────────────────────────────────

    function test_noTransactionsMessage_nothingSaved() public view {
        // a run that saved no batch says so in one line, whoever would have executed it
        string memory expected = "No transactions queued: no batch saved, nothing to execute";
        assertEq(reporting.noTransactionsMessage(0, 0, true, "deployer"), expected, "executing here");
        assertEq(reporting.noTransactionsMessage(0, 0, false, "deployer"), expected, "left for each batch's signer");
    }

    function test_noTransactionsMessage_allExecutedHere() public view {
        // a run that executed everything it saved gives both counts and names no one to execute the rest
        assertEq(
            reporting.noTransactionsMessage(3, 0, true, "deployer"),
            "No transactions queued since the last batch saved\n  Saved this run: 3\n  Executed here: 3"
        );
    }

    function test_noTransactionsMessage_awaitingExecutionHere() public view {
        // a run that executes here names the account it executes the saved transactions as
        assertEq(
            reporting.noTransactionsMessage(0, 2, true, "deployer"),
            "No transactions queued since the last batch saved\n  Saved this run: 2\n  To execute here now, as deployer: 2"
        );
    }

    function test_noTransactionsMessage_awaitingEachBatchSigner() public view {
        // a run that leaves its saved transactions for each batch's signer names no account
        assertEq(
            reporting.noTransactionsMessage(0, 2, false, "deployer"),
            "No transactions queued since the last batch saved\n  Saved this run: 2\n  For each batch's signer to execute: 2"
        );
    }

    function test_noTransactionsMessage_someExecutedSomeAwaiting() public view {
        // the count saved is the executed and the awaiting together, and each of those has its own line
        assertEq(
            reporting.noTransactionsMessage(1, 2, true, "deployer"),
            string.concat(
                "No transactions queued since the last batch saved\n  Saved this run: 3\n  Executed here: 1",
                "\n  To execute here now, as deployer: 2"
            )
        );
    }

    // ── an ownership handover ─────────────────────────────────────────────────

    function test_ownershipTransferMessage_transferred() public view {
        // a handover names the contract by its salt, and the owner it goes to
        assertEq(
            reporting.ownershipTransferMessage("bao_v1::minter", "multisig", false),
            "        bao_v1::minter -> multisig"
        );
    }

    function test_ownershipTransferMessage_alreadyOwned() public view {
        // a contract the owner already holds is named, and marked as already owned
        assertEq(
            reporting.ownershipTransferMessage("bao_v1::minter", "multisig", true),
            "        bao_v1::minter -> multisig (already owned)"
        );
    }
}

/// @notice Each report method asks the predicate before it prints, so a deploy is silent wherever the predicate says
///         so. A test cannot read console output, so each test shows the question asked, once, and not what is printed.
contract DeployReportingPredicateTest is BaoTest {
    ReportingSpy internal spy;

    function setUp() public {
        spy = new ReportingSpy();
    }

    function test_reportRun_asksWhetherToReport() public {
        // the run's announcement asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportRun("Minter Contracts", "bao_v1", "mainnet");
    }

    function test_reportRunComplete_asksWhetherToReport() public {
        // the run's closing line asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportRunComplete("Minter Contracts");
    }

    function test_reportSection_asksWhetherToReport() public {
        // a stage's heading asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportSection("Ownership");
    }

    function test_reportContract_asksWhetherToReport() public {
        // a contract's name asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportContract("minter");
    }

    function test_reportImplementation_asksWhetherToReport() public {
        // an implementation's address asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportImplementation(address(0x1));
    }

    function test_reportProxy_asksWhetherToReport() public {
        // a proxy's address asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportProxy(address(0x2));
    }

    function test_reportDetail_asksWhetherToReport() public {
        // a labelled detail asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportDetail("Market:", address(0x3));
    }

    function test_reportOwnershipTransfer_asksWhetherToReport() public {
        // an ownership handover asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportOwnershipTransfer("bao_v1::minter", "multisig", false);
    }

    function test_reportNoTransactions_asksWhetherToReport() public {
        // an empty flush asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportNoTransactions(1, 2, true, "deployer");
    }

    function test_reportBatchSaved_asksWhetherToReport() public {
        // a saved batch asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportBatchSaved("batches/0.json", 3);
    }

    function test_reportExecuting_asksWhetherToReport() public {
        // a transaction as it executes asks the predicate whether to speak, once
        vm.expectCall(address(spy), abi.encodeCall(ReportingSpy.reportingAsked, ()), 1);
        spy.reportExecuting("upgrade the minter");
    }
}
