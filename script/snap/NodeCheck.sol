// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {Vm, VmSafe} from "forge-std/Vm.sol";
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

    /// The execution's transactions, a hash a line in the block's order, which the check replays; and the file it
    /// writes the ether the replay moved to.
    string internal constant TRANSACTIONS = "BAO_CHECK_TRANSACTIONS";
    string internal constant ETHER = "BAO_CHECK_ETHER";

    /// Ether a call moved, from the account that called to the account called.
    struct EtherMoved {
        address from;
        address to;
        uint256 amount;
    }

    error ReplayNotTheChain(string report);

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

    /// The transactions of the batch's execution, in the block's order.
    function _transactions() internal view virtual returns (bytes32[] memory hashes) {
        string[] memory lines = vm.split(vm.readFile(vm.envString(TRANSACTIONS)), "\n");
        hashes = new bytes32[](lines.length);
        uint256 count;
        for (uint256 i = 0; i < lines.length; ++i) {
            if (bytes(lines[i]).length != 0) {
                hashes[count++] = vm.parseBytes32(lines[i]);
            }
        }
        assembly ("memory-safe") {
            mstore(hashes, count)
        }
    }

    // ── the replay ────────────────────────────────────────────────────────────────────────────────

    /// Each slot of `on` that `accesses` wrote, once, with the value written last; a write that was reverted is left
    /// out.
    function writtenOf(
        Vm.AccountAccess[] memory accesses,
        address[] memory on
    ) internal pure returns (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values) {
        uint256 most;
        for (uint256 a = 0; a < accesses.length; ++a) {
            most += accesses[a].storageAccesses.length;
        }
        written = new DeploymentSnapLib.Slot[](most);
        values = new bytes32[](most);
        uint256 count;
        for (uint256 a = 0; a < accesses.length; ++a) {
            for (uint256 s = 0; s < accesses[a].storageAccesses.length; ++s) {
                VmSafe.StorageAccess memory access = accesses[a].storageAccesses[s];
                if (!access.isWrite || access.reverted || !DeploymentSnapLib.includes(on, access.account)) {
                    continue;
                }
                uint256 at = count;
                for (uint256 w = 0; w < count; ++w) {
                    if (written[w].account == access.account && written[w].slot == access.slot) {
                        at = w;
                    }
                }
                if (at == count) {
                    written[count++] = DeploymentSnapLib.Slot(access.account, access.slot);
                }
                values[at] = access.newValue;
            }
        }
        assembly ("memory-safe") {
            mstore(written, count)
            mstore(values, count)
        }
    }

    /// Each ether movement of `accesses`: a call or a creation that carried value and was not reverted.
    function etherOf(Vm.AccountAccess[] memory accesses) internal pure returns (EtherMoved[] memory moved) {
        moved = new EtherMoved[](accesses.length);
        uint256 count;
        for (uint256 a = 0; a < accesses.length; ++a) {
            Vm.AccountAccess memory access = accesses[a];
            bool moves = access.kind == VmSafe.AccountAccessKind.Call || access.kind == VmSafe.AccountAccessKind.Create;
            if (moves && access.value != 0 && !access.reverted) {
                moved[count++] = EtherMoved(access.accessor, access.account, access.value);
            }
        }
        assembly ("memory-safe") {
            mstore(moved, count)
        }
    }

    /// The slots of `on` the batch's execution wrote, the values it left in them, and the ether it moved: its
    /// transactions replayed on a fork of the node at the block before the batch's, which is then left for the fork
    /// active before.
    function _replay(
        address[] memory on
    )
        internal
        returns (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values, EtherMoved[] memory moved)
    {
        uint256 back = vm.activeFork();
        bytes32[] memory hashes = _transactions();
        vm.createSelectFork(_node(), _batchBlock() - 1);
        vm.startStateDiffRecording();
        for (uint256 i = 0; i < hashes.length; ++i) {
            vm.transact(hashes[i]);
        }
        Vm.AccountAccess[] memory accesses = vm.stopAndReturnStateDiff();
        vm.selectFork(back);
        (written, values) = writtenOf(accesses, on);
        moved = etherOf(accesses);
    }

    /// Each slot of `written` that holds on the active fork other than its value in `values`, a line each; "" when
    /// none does.
    function replayFailures(
        DeploymentSnapLib.Slot[] memory written,
        bytes32[] memory values
    ) internal view returns (string memory failures) {
        for (uint256 w = 0; w < written.length; ++w) {
            bytes32 held = vm.load(written[w].account, written[w].slot);
            if (held == values[w]) {
                continue;
            }
            string memory failure = string.concat(
                "slot ",
                vm.toString(written[w].slot),
                " of ",
                vm.toString(written[w].account),
                ": the replay left ",
                vm.toString(values[w]),
                ", the chain holds ",
                vm.toString(held)
            );
            failures = string.concat(failures, bytes(failures).length == 0 ? "" : "\n", failure);
        }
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
        DeploymentCheckLib.Execution memory none = DeploymentCheckLib.Execution(
            new DeploymentCheckLib.Transfer[](0),
            new DeploymentCheckLib.RoleUpdate[](0),
            new DeploymentSnapLib.Slot[](0)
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
    /// the build's code, read on the node, as the deploy check finds it; the execution, replayed, leaves in each slot
    /// of a listed proxy it wrote what the node holds there, and the ether it moved is written to `BAO_CHECK_ETHER`;
    /// every reading `check` makes that differs is claimed, the slots the execution wrote among them; and each transfer
    /// and role update the execution logged that `check` covers is one it expects. The code is checked first, then the
    /// replay, and a failure of either stops the check.
    function checkTheBatch(DeploymentCheckLib.PointCheck memory check, uint256 referenceBlock) internal {
        uint256 checked = selectTheBatchBlock();
        _requireTheBuildsCode(check.listing);
        DeploymentSnapLib.Proxy[] memory listed = DeploymentSnapLib.parse(check.listing).proxies;
        address[] memory on = new address[](listed.length);
        for (uint256 i = 0; i < listed.length; ++i) {
            on[i] = listed[i].proxy;
        }
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(
            _transfersLogged(),
            _roleUpdatesLogged(),
            new DeploymentSnapLib.Slot[](0)
        );
        bytes32[] memory values;
        EtherMoved[] memory moved;
        (execution.written, values, moved) = _replay(on);
        string memory differences = replayFailures(execution.written, values);
        if (bytes(differences).length != 0) {
            revert ReplayNotTheChain(differences);
        }
        string memory etherFile = vm.envString(ETHER);
        vm.writeFile(etherFile, "");
        for (uint256 i = 0; i < moved.length; ++i) {
            string memory parties = string.concat(vm.toString(moved[i].from), "\t", vm.toString(moved[i].to));
            vm.writeLine(etherFile, string.concat(parties, "\t", vm.toString(moved[i].amount)));
        }
        DeploymentCheckLib.checkAt(
            check,
            _reference(referenceBlock),
            checked,
            execution,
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
