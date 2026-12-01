// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";
import {DeploymentCheckLib} from "@bao-script/snap/DeploymentCheckLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";
import {DeployedCodeLib} from "@bao-script/snap/DeployedCodeLib.sol";

/// @title NodeCheck
/// @notice The check of a deploy, or of a Safe batch, read on the node it ran on: the state at one block of the node
///         against the state at a reference block of the fork-block registry, read on mainnet. A check deploys, builds
///         and executes nothing.
/// @dev verify-script runs a script's `<Script>_Deploy`, and verify-batch a batch's `<Script>_Batch`
///      (bin/forge_test_runs.py), each in `script/verify/`, each naming in the environment what the check reads. A
///      check is `<Script>_Deploy is NodeCheck, <its repo's blocks contract>`, and a test of it calls `checkTheDeploy`
///      or `checkTheBatch` with the readings it expects to differ (DeploymentCheckLib's claims). The check ends on the
///      block it checked, for the test to read more there. A test that reads the node itself selects that block first:
///      `selectTheNodeHead` for a deploy, `selectTheBatchBlock` for a batch.
///      The node's fork is at a block no registry holds, so it is taken by the cheatcode. Each code a check compares
///      with the build's is asked of the node: a fork holds forge's own copy of each library of the build at its
///      deterministic address, whatever the node holds there.
abstract contract NodeCheck is Test, ForkBlockRegistry {
    /// What verify-script and verify-batch name in the environment besides the listing and the folder
    /// (DeploymentCheckLib's): the node, by its foundry.toml alias; the batch file; the block a batch ran in; and the
    /// files of the `Transfer` and the `RolesUpdated` logs of its execution there.
    string internal constant NODE = "BAO_CHECK_NODE";
    string internal constant BATCH_FILE = "BAO_CHECK_BATCH_FILE";
    string internal constant BLOCK = "BAO_CHECK_BLOCK";
    string internal constant TRANSFERS = "BAO_CHECK_TRANSFERS";
    string internal constant ROLE_UPDATES = "BAO_CHECK_ROLE_UPDATES";

    error TransferLineNotRead(string line);
    error RoleUpdateLineNotRead(string line);
    error CodeNotTheBuilds(string report);

    // ── the inputs ────────────────────────────────────────────────────────────────────────────────

    /// The node the deploy or the batch ran on, by its foundry.toml alias.
    function _node() internal view virtual returns (string memory) {
        return vm.envString(NODE);
    }

    /// The listing of the deployment's contracts, written from the node's state files.
    function _listing() internal view virtual returns (string memory) {
        return vm.readFile(vm.envString(DeploymentCheckLib.LISTING));
    }

    /// The folder the checks write their files to, each in a folder of its own in it.
    function _checksFolder() internal view virtual returns (string memory) {
        return vm.envString(DeploymentCheckLib.FOLDER);
    }

    /// The content of the batch file: for a deploy, the newest the script saved; for a batch, the one executed.
    function _batch() internal view virtual returns (string memory) {
        return vm.readFile(vm.envString(BATCH_FILE));
    }

    /// The block the batch ran in.
    function _batchBlock() internal view virtual returns (uint256) {
        return vm.envUint(BLOCK);
    }

    /// The transfers the batch's execution logged.
    function _transfersLogged() internal view virtual returns (DeploymentCheckLib.Transfer[] memory) {
        return transfersOf(vm.readFile(vm.envString(TRANSFERS)));
    }

    /// The role updates the batch's execution logged.
    function _roleUpdatesLogged() internal view virtual returns (DeploymentCheckLib.RoleUpdate[] memory) {
        return roleUpdatesOf(vm.readFile(vm.envString(ROLE_UPDATES)));
    }

    // ── the blocks checked ────────────────────────────────────────────────────────────────────────

    /// Selects the node at its head, where a deploy is checked; returns the fork.
    function selectTheNodeHead() internal returns (uint256 forkId) {
        return vm.createSelectFork(_node());
    }

    /// Selects the node at the block the batch ran in, where the batch is checked; returns the fork.
    function selectTheBatchBlock() internal returns (uint256 forkId) {
        return vm.createSelectFork(_node(), _batchBlock());
    }

    // ── the checks ────────────────────────────────────────────────────────────────────────────────

    /// Checks the deploy at the node's head against `referenceBlock`: each implementation the batch file installs is
    /// the build's code of the type the listing names it by, read on the node, and every reading `check` makes that
    /// differs is claimed. A deploy is expected to log no transfer and no role update. The code is checked first, and
    /// a failure of it stops the check.
    function checkTheDeploy(DeploymentCheckLib.PointCheck memory check, uint256 referenceBlock) internal {
        uint256 head = selectTheNodeHead();
        _requireTheBuildsCode(check.listing);
        uint256 referencePoint = _reference(referenceBlock);
        DeploymentCheckLib.Logged memory none = DeploymentCheckLib.Logged(
            new DeploymentCheckLib.Transfer[](0),
            new DeploymentCheckLib.RoleUpdate[](0)
        );
        DeploymentCheckLib.checkAt(
            check,
            referencePoint,
            head,
            none,
            _selectFork,
            DeploymentSnapLib.implementationSlotOnChainAt
        );
    }

    /// Checks the batch at the block it ran in against `referenceBlock`: each implementation the batch file installs is
    /// the build's code, read on the node, as the deploy check finds it; every reading `check` makes that differs is
    /// claimed; and each transfer and role update the execution logged that `check` covers is one it expects. The code
    /// is checked first, and a failure of it stops the check.
    function checkTheBatch(DeploymentCheckLib.PointCheck memory check, uint256 referenceBlock) internal {
        uint256 checked = selectTheBatchBlock();
        _requireTheBuildsCode(check.listing);
        uint256 referencePoint = _reference(referenceBlock);
        DeploymentCheckLib.Logged memory logged = DeploymentCheckLib.Logged(_transfersLogged(), _roleUpdatesLogged());
        DeploymentCheckLib.checkAt(
            check,
            referencePoint,
            checked,
            logged,
            _selectFork,
            DeploymentSnapLib.implementationSlotOnChainAt
        );
    }

    /// What is wrong with each implementation the batch `batch` installs, as the build's code of the type `listing`
    /// names it by, each code read by `codeOf`, a line each; "" when nothing is.
    function installedCodeFailures(
        string memory listing,
        string memory batch,
        function(address) returns (bytes memory) codeOf
    ) internal returns (string memory) {
        DeploymentSnapLib.Listing memory parsed = DeploymentSnapLib.parse(listing);
        address[] memory implementations = DeployedCodeLib.installed(batch);
        string memory failures = "";
        for (uint256 i = 0; i < implementations.length; ++i) {
            (bool named, string memory contractType) = DeploymentSnapLib.typeOf(parsed, implementations[i]);
            string memory failure = named
                ? DeployedCodeLib.failure(implementations[i], contractType, codeOf)
                : string.concat("the listing names no implementation at ", vm.toString(implementations[i]));
            if (bytes(failure).length != 0) {
                failures = string.concat(failures, bytes(failures).length == 0 ? "" : "\n", failure);
            }
        }
        return failures;
    }

    /// The transfers of a transfers file, verify-batch's: a line each, the token, the sender, the receiver and the
    /// amount, tab-separated. A line of other fields stops it.
    function transfersOf(string memory text) internal pure returns (DeploymentCheckLib.Transfer[] memory transfers) {
        string[] memory lines = vm.split(text, "\n");
        transfers = new DeploymentCheckLib.Transfer[](lines.length);
        uint256 count;
        for (uint256 i = 0; i < lines.length; ++i) {
            if (bytes(lines[i]).length == 0) {
                continue;
            }
            string[] memory fields = vm.split(lines[i], "\t");
            if (fields.length != 4) {
                revert TransferLineNotRead(lines[i]);
            }
            transfers[count++] = DeploymentCheckLib.Transfer(
                vm.parseAddress(fields[0]),
                vm.parseAddress(fields[1]),
                vm.parseAddress(fields[2]),
                vm.parseUint(fields[3])
            );
        }
        assembly ("memory-safe") {
            mstore(transfers, count)
        }
    }

    /// The role updates of a role updates file, verify-batch's: a line each, the contract, the holder and the roles it
    /// has after the update, tab-separated. A line of other fields stops it.
    function roleUpdatesOf(string memory text) internal pure returns (DeploymentCheckLib.RoleUpdate[] memory updates) {
        string[] memory lines = vm.split(text, "\n");
        updates = new DeploymentCheckLib.RoleUpdate[](lines.length);
        uint256 count;
        for (uint256 i = 0; i < lines.length; ++i) {
            if (bytes(lines[i]).length == 0) {
                continue;
            }
            string[] memory fields = vm.split(lines[i], "\t");
            if (fields.length != 3) {
                revert RoleUpdateLineNotRead(lines[i]);
            }
            updates[count++] = DeploymentCheckLib.RoleUpdate(
                vm.parseAddress(fields[0]),
                vm.parseAddress(fields[1]),
                vm.parseUint(fields[2])
            );
        }
        assembly ("memory-safe") {
            mstore(updates, count)
        }
    }

    /// The code at `account` on the node, at the block selected, asked of the node itself: the fork holds forge's own
    /// copy of each library of the build at its deterministic address, whatever the node holds there.
    function _codeOnTheNode(address account) internal returns (bytes memory) {
        return DeploymentSnapLib.codeOnChainAt(account, block.number);
    }

    /// Stop the check unless each implementation the batch file installs is the build's code, read on the node.
    function _requireTheBuildsCode(string memory listing) private {
        string memory failures = installedCodeFailures(listing, _batch(), _codeOnTheNode);
        if (bytes(failures).length != 0) {
            revert CodeNotTheBuilds(failures);
        }
    }

    /// A fork of mainnet at `referenceBlock`, which the registry must hold, not selected.
    function _reference(uint256 referenceBlock) private returns (uint256 forkId) {
        return createFork("mainnet", referenceBlock);
    }

    function _selectFork(uint256 forkId) private {
        vm.selectFork(forkId);
    }
}
