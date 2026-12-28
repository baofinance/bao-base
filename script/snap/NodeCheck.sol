// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {Vm, VmSafe} from "forge-std/Vm.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";
import {ForkBlockRegistry} from "@bao-script/ForkBlockRegistry.sol";
import {DeploymentCheckLib} from "@bao-script/snap/DeploymentCheckLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";
import {DeployedCodeLib} from "@bao-script/snap/DeployedCodeLib.sol";

/// @title NodeCheck
/// @notice The check of a deploy, or of a Safe batch, read on the node it ran on: the state the deploy left, or the
///         state just after the batch's execution, against a reference state, written for the runner to compare with
///         the file a reviewer approved. The reference is a block of the fork-block registry, read on mainnet; or, for
///         a batch on contracts that users act on, the node just before the batch's execution. A deploy on contracts
///         that users act on is checked by its own transactions instead: replayed, they write no listed proxy. A check
///         deploys, builds and executes nothing.
/// @dev verify-script runs a script's `<Script>_Deploy`, and verify-batch a batch's `<Script>_Batch`
///      (tool/src/bao_base/forge_test_runs.py), each in `script/verify/`, each naming in the environment what the check
///      reads. A check is `<Script>_Deploy is NodeCheck, <its repo's blocks contract>`, and a test of it calls
///      `checkTheDeploy`, `checkTheDeployWroteNoListedProxy`, `checkTheBatch` or `checkTheBatchAgainstTheNodeBefore`
///      with what to read (DeploymentCheckLib's `PointCheck`). The check ends on the state it checked, for the test to
///      read more there. A test that reads the node itself selects that state first: `selectTheDeployBlock` for a
///      deploy, `selectAfterTheBatch` for a batch.
///      The node's fork is at a block no registry holds, so it is taken by the cheatcode. Each code a check compares
///      with the build's is asked of the node: a fork holds forge's own copy of each library of the build at its
///      deterministic address, whatever the node holds there.
abstract contract NodeCheck is Test, ForkBlockRegistry {
    using DynamicBufferLib for DynamicBufferLib.DynamicBuffer;

    /// What verify-script and verify-batch name in the environment besides the listing and the folder
    /// (DeploymentCheckLib's): the node, by its foundry.toml alias; the batch file; the block checked, the one the
    /// deploy left the node at or the one the batch ran in; the parties of a batch's execution,
    /// an address a line; the transactions the check replays, a hash a line, a batch's execution's in its block's
    /// order or a deploy's in the order sent; the transaction that follows a batch's execution in its block, when one
    /// does; and the file the check writes the ether the replay moved to.
    string internal constant NODE = "BAO_CHECK_NODE";
    string internal constant BATCH_FILE = "BAO_CHECK_BATCH_FILE";
    string internal constant BLOCK = "BAO_CHECK_BLOCK";
    string internal constant PARTIES = "BAO_CHECK_PARTIES";
    string internal constant TRANSACTIONS = "BAO_CHECK_TRANSACTIONS";
    string internal constant FOLLOWING = "BAO_CHECK_FOLLOWING";
    string internal constant ETHER = "BAO_CHECK_ETHER";

    /// Ether a call moved, from the account that called to the account called.
    struct EtherMoved {
        address from;
        address to;
        uint256 amount;
    }

    error ReplayNotTheChain(string report);
    error CodeNotTheBuilds(string report);
    error DeployWroteAListedProxy(string report);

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

    /// The content of the batch file: for a deploy, the last its run saved; for a batch, the one executed.
    function _batch() internal view virtual returns (string memory) {
        return vm.readFile(vm.envString(BATCH_FILE));
    }

    /// Whether verify-script names a batch file: false for a deploy whose run saved none.
    function _batchSaved() internal view virtual returns (bool) {
        return vm.envExists(BATCH_FILE);
    }

    /// The block checked: the one the deploy left the node at, or the one the batch ran in.
    function _checkedBlock() internal view virtual returns (uint256) {
        return vm.envUint(BLOCK);
    }

    /// The accounts the batch's execution moved tokens between and whose roles it updated.
    function _parties() internal view virtual returns (address[] memory parties) {
        string[] memory lines = linesOf(vm.readFile(vm.envString(PARTIES)));
        parties = new address[](lines.length);
        for (uint256 i = 0; i < lines.length; ++i) {
            parties[i] = vm.parseAddress(lines[i]);
        }
    }

    /// The transactions the check replays: the batch's execution's, in its block's order; or the deploy's, in the order
    /// sent, none for a deploy that sent none.
    function _replayedTransactions() internal view virtual returns (bytes32[] memory hashes) {
        string[] memory lines = linesOf(vm.readFile(vm.envString(TRANSACTIONS)));
        hashes = new bytes32[](lines.length);
        for (uint256 i = 0; i < lines.length; ++i) {
            hashes[i] = vm.parseBytes32(lines[i]);
        }
    }

    /// The transaction that follows the batch's execution in its block: `named` false when the execution ends the
    /// block.
    function _followingTransaction() internal view virtual returns (bool named, bytes32 hash) {
        named = vm.envExists(FOLLOWING);
        if (named) {
            hash = vm.envBytes32(FOLLOWING);
        }
    }

    /// The implementations a batch installs that the check does not compare with the build: each is another
    /// repository's deployment, which the check of its own deploy compares with the build that made it. None, unless
    /// a check names them.
    function _comparedByAnotherCheck() internal view virtual returns (address[] memory) {
        return new address[](0);
    }

    /// The lines of `text`, a file verify-batch writes a value a line to, in order, the empty ones left out.
    function linesOf(string memory text) internal pure returns (string[] memory lines) {
        lines = vm.split(text, "\n");
        uint256 count;
        for (uint256 i = 0; i < lines.length; ++i) {
            if (bytes(lines[i]).length != 0) {
                lines[count++] = lines[i];
            }
        }
        assembly ("memory-safe") {
            mstore(lines, count)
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

    /// The slots of `on` the transactions the check replays wrote, the values they left in them, and the ether they
    /// moved: replayed in order on one fork of the node just before the first (`forkBeforeTheTransactions`), whatever
    /// blocks they span, which is then left for the fork active before.
    function _replay(
        address[] memory on
    ) internal returns (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values, EtherMoved[] memory moved) {
        uint256 back = vm.activeFork();
        bytes32[] memory hashes = _replayedTransactions();
        vm.selectFork(forkBeforeTheTransactions());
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
    ) internal view returns (string memory) {
        DynamicBufferLib.DynamicBuffer memory failures;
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
            failures.p(bytes(failures.length() == 0 ? "" : "\n"), bytes(failure));
        }
        return failures.s();
    }

    // ── the blocks checked ────────────────────────────────────────────────────────────────────────

    /// Selects the node where a deploy is checked: at the block it left the node at, so a batch run after it is not
    /// read. Returns the fork.
    function selectTheDeployBlock() internal returns (uint256 forkId) {
        return vm.createSelectFork(_node(), _checkedBlock());
    }

    /// A fork of the node just before the transactions the check replays, not selected: at the first, the transactions
    /// before it in its block applied. For a batch, the node just before its execution.
    function forkBeforeTheTransactions() internal returns (uint256 forkId) {
        return vm.createFork(_node(), _replayedTransactions()[0]);
    }

    /// Selects the node just after the batch's execution, where the batch is checked: at the transaction that follows
    /// it in its block, or at its block when it ends the block. Returns the fork.
    function selectAfterTheBatch() internal returns (uint256 forkId) {
        (bool named, bytes32 following) = _followingTransaction();
        if (named) {
            return vm.createSelectFork(_node(), following);
        }
        return vm.createSelectFork(_node(), _checkedBlock());
    }

    // ── the checks ────────────────────────────────────────────────────────────────────────────────

    /// Checks the deploy at the block it is checked at (`selectTheDeployBlock`) against `comparedWith` of mainnet, the
    /// state the deploy found: each implementation the batch file installs, where the deploy saved one, is the build's
    /// code of the type the listing names it by, read on the node, unless each proxy it goes into ran it at
    /// `restoredFrom` of mainnet or another check compares it (`_requireTheBuildsCode`); so is the implementation of
    /// each proxy under the check's prefix that holds no code at
    /// `comparedWith`, one the deploy created; then `check` reads that block and `comparedWith`, where a proxy the
    /// deploy created has no readings. The code is checked first, and a failure of it stops the check.
    function checkTheDeploy(
        DeploymentCheckLib.PointCheck memory check,
        uint256 restoredFrom,
        uint256 comparedWith
    ) internal {
        uint256 checked = selectTheDeployBlock();
        _requireTheBuildsCode(check.listing, restoredFrom);
        uint256 referencePoint = _reference(comparedWith);
        vm.selectFork(referencePoint);
        address[] memory existed = DeploymentSnapLib.proxiesOf(
            DeploymentSnapLib.targetsPresent(DeploymentSnapLib.parse(check.listing), check.prefix)
        );
        vm.selectFork(checked);
        string memory failures = createdCodeFailures(check.listing, check.prefix, existed, _codeOnTheNode);
        if (bytes(failures).length != 0) {
            revert CodeNotTheBuilds(failures);
        }
        DeploymentCheckLib.Execution memory none = DeploymentCheckLib.Execution(
            new address[](0),
            new DeploymentSnapLib.Slot[](0)
        );
        DeploymentCheckLib.checkAt(check, referencePoint, checked, none, _selectFork);
    }

    /// Checks the deploy, for contracts users act on, which no registered block holds as the deploy found them: at the
    /// block it is checked at (`selectTheDeployBlock`), each implementation the batch file installs is the build's code,
    /// as `checkTheDeploy` finds it, with the same two kinds left out; then the
    /// deploy's transactions, replayed, write no slot of a proxy the listing of `check` names
    /// (`requireTheDeployWroteNone`). Fits a deploy of implementations only: a proxy it creates is a proxy it writes.
    /// Ends on the state it checked.
    function checkTheDeployWroteNoListedProxy(
        DeploymentCheckLib.PointCheck memory check,
        uint256 restoredFrom
    ) internal {
        selectTheDeployBlock();
        _requireTheBuildsCode(check.listing, restoredFrom);
        requireTheDeployWroteNone(_listedProxies(check.listing));
    }

    /// Stop the check when the deploy's transactions, replayed (`_replay`), wrote a slot of an account of `on`: the
    /// report a line a slot, with the value written last. A deploy that sent no transaction wrote none, and nothing is
    /// replayed.
    function requireTheDeployWroteNone(address[] memory on) internal {
        if (_replayedTransactions().length == 0) {
            return;
        }
        (DeploymentSnapLib.Slot[] memory written, bytes32[] memory values, ) = _replay(on);
        if (written.length == 0) {
            return;
        }
        DynamicBufferLib.DynamicBuffer memory report;
        for (uint256 w = 0; w < written.length; ++w) {
            string memory line = string.concat(
                "slot ",
                vm.toString(written[w].slot),
                " of ",
                vm.toString(written[w].account),
                ": the deploy wrote ",
                vm.toString(values[w])
            );
            report.p(bytes(w == 0 ? "" : "\n"), bytes(line));
        }
        revert DeployWroteAListedProxy(report.s());
    }

    /// Checks the batch just after its execution against `comparedWith` of mainnet, the state the batch found, for
    /// contracts nothing but the batch changes after that block: as `_checkTheBatch`.
    function checkTheBatch(
        DeploymentCheckLib.PointCheck memory check,
        uint256 restoredFrom,
        uint256 comparedWith
    ) internal {
        _checkTheBatch(check, restoredFrom, _reference(comparedWith));
    }

    /// Checks the batch just after its execution against the node just before it (`forkBeforeTheTransactions`), for
    /// contracts users act on, which no registered block holds as the batch found them: as `_checkTheBatch`.
    function checkTheBatchAgainstTheNodeBefore(
        DeploymentCheckLib.PointCheck memory check,
        uint256 restoredFrom
    ) internal {
        _checkTheBatch(check, restoredFrom, forkBeforeTheTransactions());
    }

    /// Checks the batch just after its execution (`selectAfterTheBatch`) against the fork `referencePoint`: each
    /// implementation the batch file installs is the build's code, read on the node, as the deploy check finds it,
    /// with the same two kinds left out; the execution, replayed, leaves in each slot
    /// of a listed proxy it wrote what the node holds just after it, and the ether it moved is written to
    /// `BAO_CHECK_ETHER`; then `check` reads the state just after the execution and `referencePoint`, at the
    /// execution's parties too, and the slots it wrote. The code is checked first, then the replay, and a failure of
    /// either stops the check.
    function _checkTheBatch(
        DeploymentCheckLib.PointCheck memory check,
        uint256 restoredFrom,
        uint256 referencePoint
    ) private {
        uint256 checked = selectAfterTheBatch();
        _requireTheBuildsCode(check.listing, restoredFrom);
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(
            _parties(),
            new DeploymentSnapLib.Slot[](0)
        );
        bytes32[] memory values;
        EtherMoved[] memory moved;
        (execution.written, values, moved) = _replay(_listedProxies(check.listing));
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
        DeploymentCheckLib.checkAt(check, referencePoint, checked, execution, _selectFork);
    }

    /// What is wrong with each implementation the batch `batch` installs, as the build's code of the type `listing`
    /// names it by, each code read by `codeOf`, a line each; "" when nothing is. Two kinds of implementation are not
    /// compared. One of `comparedByAnotherCheck`: another repository's deployment, which the check of its own deploy
    /// compares with the build that made it. And one that each proxy it goes into ran earlier, as `earlier` gives a
    /// proxy and the implementation it ran then: it restores code the proxy ran, whatever the build makes of its
    /// source.
    function installedCodeFailures(
        string memory listing,
        string memory batch,
        DeployedCodeLib.Upgrade[] memory earlier,
        address[] memory comparedByAnotherCheck,
        function(address) returns (bytes memory) codeOf
    ) internal returns (string memory) {
        DeploymentSnapLib.Listing memory parsed = DeploymentSnapLib.parse(listing);
        DeployedCodeLib.Upgrade[] memory made = DeployedCodeLib.upgrades(batch);
        address[] memory implementations = DeployedCodeLib.installed(batch);
        DynamicBufferLib.DynamicBuffer memory failures;
        for (uint256 i = 0; i < implementations.length; ++i) {
            if (DeploymentSnapLib.includes(comparedByAnotherCheck, implementations[i])) {
                continue;
            }
            bool restores = true;
            for (uint256 j = 0; j < made.length; ++j) {
                if (made[j].implementation != implementations[i]) {
                    continue;
                }
                bool ran = false;
                for (uint256 k = 0; k < earlier.length; ++k) {
                    ran = ran || (earlier[k].proxy == made[j].proxy && earlier[k].implementation == implementations[i]);
                }
                restores = restores && ran;
            }
            if (restores) {
                continue;
            }
            (bool named, string memory contractType) = DeploymentSnapLib.typeOf(parsed, implementations[i]);
            string memory failure = named
                ? DeployedCodeLib.failure(implementations[i], contractType, codeOf)
                : string.concat("the listing names no implementation at ", vm.toString(implementations[i]));
            if (bytes(failure).length != 0) {
                failures.p(bytes(failures.length() == 0 ? "" : "\n"), bytes(failure));
            }
        }
        return failures.s();
    }

    /// What is wrong with the implementation of each proxy `listing` names under `prefix` that `existed` does not hold,
    /// one the deploy created, as the build's code of the type `listing` names it by: the implementation its ERC-1967
    /// slot holds at the point selected, each code read by `codeOf`, a line each in the listing's order; "" when nothing
    /// is.
    function createdCodeFailures(
        string memory listing,
        string memory prefix,
        address[] memory existed,
        function(address) returns (bytes memory) codeOf
    ) internal returns (string memory) {
        DeploymentSnapLib.Target[] memory found = DeploymentSnapLib.targets(DeploymentSnapLib.parse(listing), prefix);
        DynamicBufferLib.DynamicBuffer memory failures;
        for (uint256 i = 0; i < found.length; ++i) {
            if (DeploymentSnapLib.includes(existed, found[i].proxy.proxy)) {
                continue;
            }
            string memory failure = DeployedCodeLib.failure(found[i].implementation, found[i].contractType, codeOf);
            if (bytes(failure).length != 0) {
                failures.p(bytes(failures.length() == 0 ? "" : "\n"), bytes(failure));
            }
        }
        return failures.s();
    }

    /// The code at `account` on the node, at the block selected, asked of the node itself: the fork holds forge's own
    /// copy of each library of the build at its deterministic address, whatever the node holds there.
    function _codeOnTheNode(address account) internal returns (bytes memory) {
        return DeploymentSnapLib.codeOnChainAt(account, block.number);
    }

    /// Stop the check unless each implementation the batch file installs is the build's code, read on the node. Two
    /// kinds are left out: one each proxy it goes into ran at `restoredFrom` of mainnet, and one the check names as
    /// compared by another check (`_comparedByAnotherCheck`, asked on the fork the check started on). A deploy that
    /// saved no batch installs nothing through one. Ends on the fork it started on.
    function _requireTheBuildsCode(string memory listing, uint256 restoredFrom) internal {
        if (!_batchSaved()) {
            return;
        }
        string memory batch = _batch();
        DeployedCodeLib.Upgrade[] memory made = DeployedCodeLib.upgrades(batch);
        uint256 checked = vm.activeFork();
        vm.selectFork(createFork("mainnet", restoredFrom));
        DeployedCodeLib.Upgrade[] memory earlier = new DeployedCodeLib.Upgrade[](made.length);
        for (uint256 i = 0; i < made.length; ++i) {
            bytes32 ran = vm.load(made[i].proxy, ERC1967Utils.IMPLEMENTATION_SLOT);
            earlier[i] = DeployedCodeLib.Upgrade(made[i].proxy, address(uint160(uint256(ran))));
        }
        vm.selectFork(checked);
        string memory failures = installedCodeFailures(
            listing,
            batch,
            earlier,
            _comparedByAnotherCheck(),
            _codeOnTheNode
        );
        if (bytes(failures).length != 0) {
            revert CodeNotTheBuilds(failures);
        }
    }

    /// The address of each proxy `listing` names.
    function _listedProxies(string memory listing) private pure returns (address[] memory on) {
        DeploymentSnapLib.Proxy[] memory listed = DeploymentSnapLib.parse(listing).proxies;
        on = new address[](listed.length);
        for (uint256 i = 0; i < listed.length; ++i) {
            on[i] = listed[i].proxy;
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
