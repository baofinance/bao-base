// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";

/// @title DeploymentCheckLib
/// @notice A check of the state at a point against the state at a reference point, each read and nothing executed:
/// every change is claimed, and every claim claims a change.
/// @dev The proxies under a key prefix are read at both points, views and storage by layout, at the same known
/// addresses: the check's own, those the proxies' views with no argument return at either point, each party of the
/// transfers logged, and each holder of the role updates logged. A proxy on a pauser is read on the implementation it
/// ran before its pause.
/// A claim names a contract key and a label, each with `*` matching any run of characters, and what the change must be.
/// The check fails listing each change no claim claims, a view's aside, each claim that claims nothing, each claim whose
/// value is not what the change ends with, each transfer or role update logged that it does not expect, and each it
/// expects that is not logged. A view also reads the block's time and other contracts, so it can move with nothing
/// written: its change needs no claim, and a claim on it is checked as any other. A holder's roles are kept where no
/// storage layout names them, so they are read by a view, and their every change is checked by its `RolesUpdated`
/// log. Either way it writes the readings at both points and the changes to the check's folder, and ends at the point
/// checked.
library DeploymentCheckLib {
    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// What a reading or a value no longer has, or does not yet have.
    string internal constant NONE = "(none)";

    enum Expectation {
        Becomes,
        BecomesTheBlockTime,
        IncreasesBy,
        Reverts,
        Changes
    }

    struct Claim {
        string contractKey;
        string label;
        Expectation expectation;
        /// the value the change ends with; the increase; the revert data in hex; the reason a value is not stated
        string value;
    }

    /// A token's movement, as its `Transfer` log gives it.
    struct Transfer {
        address token;
        address from;
        address to;
        uint256 amount;
    }

    /// A change of a holder's roles in a contract, as the contract's `RolesUpdated` log gives it: the contract, the
    /// holder, and the roles the holder has after the change.
    struct RoleUpdate {
        address contractAddress;
        address holder;
        uint256 roles;
    }

    /// What the execution of the action checked did: the transfers and the role updates it logged, each in the order
    /// logged, and the storage slots it wrote.
    struct Execution {
        Transfer[] transfers;
        RoleUpdate[] roleUpdates;
        DeploymentSnapLib.Slot[] written;
    }

    /// A check of the state at a point against the state at a reference point: the listing, the prefix of the proxies
    /// whose views and storage are read, addresses to read them at, the claims, the accounts besides those proxies
    /// whose transfers are checked, the transfers expected, the role updates of those proxies expected, and the folder
    /// its files go to.
    struct PointCheck {
        string listing;
        string prefix;
        address[] known;
        Claim[] claims;
        address[] accounts;
        Transfer[] transfers;
        RoleUpdate[] roleUpdates;
        string folder;
    }

    /// A reading that differs between the points: its value at the reference and at the point checked.
    struct Change {
        string contractKey;
        string label;
        string before;
        string afterwards;
    }

    struct Reads {
        DeploymentSnapLib.Reading[] before;
        DeploymentSnapLib.Reading[] afterwards;
    }

    /// The changes, whether each is a view's, what covers each, and the failures.
    struct Judged {
        Change[] changes;
        bool[] views;
        string[] coveredBy;
        string[] failures;
        uint256 failureCount;
    }

    /// What verify-script and verify-batch name in the environment: the listing's path, and the folder the checks
    /// write their files to, each in a folder of its own in it. A check reads them through virtual functions of its
    /// own.
    string internal constant LISTING = "BAO_CHECK_LISTING";
    string internal constant FOLDER = "BAO_CHECK_FOLDER";

    error ClaimsFailed(string report);

    // ── claims ────────────────────────────────────────────────────────────────────────────────────

    /// The change ends with `value`, written as the read writes it.
    function becomes(
        string memory contractKey,
        string memory label,
        string memory value
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Becomes, value);
    }

    function becomes(
        string memory contractKey,
        string memory label,
        uint256 value
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Becomes, vm.toString(value));
    }

    function becomes(
        string memory contractKey,
        string memory label,
        address value
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Becomes, vm.toString(value));
    }

    function becomes(string memory contractKey, string memory label, bool value) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Becomes, vm.toString(value));
    }

    /// The change ends with the time of the block checked.
    function becomesTheBlockTime(string memory contractKey, string memory label) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.BecomesTheBlockTime, "");
    }

    /// The change is an increase by `amount`.
    function increasesBy(
        string memory contractKey,
        string memory label,
        uint256 amount
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.IncreasesBy, vm.toString(amount));
    }

    /// The view reverts at the point checked, with exactly this revert data.
    function reverts(
        string memory contractKey,
        string memory label,
        bytes memory revertData
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Reverts, vm.toString(revertData));
    }

    /// The change's value is not stated: `reason` says why it changes.
    function changes(
        string memory contractKey,
        string memory label,
        string memory reason
    ) internal pure returns (Claim memory) {
        return Claim(contractKey, label, Expectation.Changes, reason);
    }

    // ── the check ─────────────────────────────────────────────────────────────────────────────────

    /// Checks the state at the point `checked` against the state at `referencePoint`, each moved to by `select`, a
    /// paused proxy's earlier implementation found in the history `slotAt` gives. The proxies under the prefix are read
    /// at both points, views and storage, at the check's addresses, those the proxies' views return at either point,
    /// the parties of the transfers `execution` logged and the holders of its role updates; so is each slot it wrote on
    /// one of them that no layout names. Every reading that differs is claimed, a view's aside, and every claim claims
    /// a change: a view also reads the block's time and other contracts, which move between two points with nothing
    /// written. Every transfer logged of a token that is a proxy under the prefix, or whose sender or receiver is one
    /// or is one of the check's accounts, is one the check expects, and every one it expects is logged; so is every
    /// role update a proxy under the prefix logged. The readings at both points, the changes and the block checked are
    /// written to the check's folder either way; it ends at the point checked.
    function checkAt(
        PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        Execution memory execution,
        function(uint256) select,
        function(address, uint256) returns (bytes32) slotAt
    ) internal {
        DeploymentSnapLib.Listing memory parsed = DeploymentSnapLib.parse(check.listing);
        select(referencePoint);
        DeploymentSnapLib.Target[] memory atReference = DeploymentSnapLib.targets(parsed, check.prefix, slotAt);
        address[] memory known = DeploymentSnapLib.union(DeploymentSnapLib.proxiesOf(atReference), check.known);
        known = DeploymentSnapLib.union(known, DeploymentSnapLib.returnedAddresses(parsed, atReference));
        select(checked);
        DeploymentSnapLib.Target[] memory atChecked = DeploymentSnapLib.targets(parsed, check.prefix, slotAt);
        known = DeploymentSnapLib.union(known, DeploymentSnapLib.returnedAddresses(parsed, atChecked));
        known = DeploymentSnapLib.union(known, _transferParties(execution.transfers));
        known = DeploymentSnapLib.union(known, _roleHolders(execution.roleUpdates));
        uint256 blockTime = block.timestamp;
        uint256 checkedBlock = block.number;
        Reads memory reads;
        reads.afterwards = DeploymentSnapLib.readings(
            parsed,
            atChecked,
            known,
            _layouts(atChecked, atReference),
            execution.written
        );
        select(referencePoint);
        reads.before = DeploymentSnapLib.readings(
            parsed,
            atReference,
            known,
            _layouts(atReference, atChecked),
            execution.written
        );
        select(checked);
        Judged memory judged = _judge(check.claims, reads, blockTime);
        _transferMismatches(check, DeploymentSnapLib.proxiesOf(atChecked), execution.transfers, judged);
        _roleUpdateMismatches(check, DeploymentSnapLib.proxiesOf(atChecked), execution.roleUpdates, judged);
        _write(check.folder, reads, judged);
        vm.writeFile(
            string.concat(check.folder, "/after-block.tsv"),
            string.concat(vm.toString(checkedBlock), "\t", vm.toString(blockTime), "\n")
        );
        if (judged.failureCount > 0) {
            revert ClaimsFailed(_joined(judged.failures, judged.failureCount));
        }
    }

    /// For each of `found`, the types whose layouts its storage is read by: its own, and the type it is read as in
    /// `atTheOtherPoint`, where that is another. A proxy whose type changes between the points is read by both layouts
    /// at both, so a field only one of them has reads the same at both while the batch leaves its slot unwritten.
    function _layouts(
        DeploymentSnapLib.Target[] memory found,
        DeploymentSnapLib.Target[] memory atTheOtherPoint
    ) private pure returns (string[][] memory layouts) {
        layouts = new string[][](found.length);
        for (uint256 i = 0; i < found.length; ++i) {
            string memory other = found[i].contractType;
            for (uint256 j = 0; j < atTheOtherPoint.length; ++j) {
                if (atTheOtherPoint[j].proxy.proxy == found[i].proxy.proxy) {
                    other = atTheOtherPoint[j].contractType;
                }
            }
            bool typeChanges = keccak256(bytes(other)) != keccak256(bytes(found[i].contractType));
            layouts[i] = new string[](typeChanges ? 2 : 1);
            layouts[i][0] = found[i].contractType;
            if (typeChanges) {
                layouts[i][1] = other;
            }
        }
    }

    // ── the transfers ─────────────────────────────────────────────────────────────────────────────

    /// Each transfer found of a token among `proxies`, or into or out of `proxies` or the check's accounts, that the
    /// check does not expect, and each it expects that is not found, as a failure. A transfer found matches one
    /// expected, once.
    function _transferMismatches(
        PointCheck memory check,
        address[] memory proxies,
        Transfer[] memory found,
        Judged memory judged
    ) private pure {
        address[] memory ours = DeploymentSnapLib.union(proxies, check.accounts);
        bool[] memory matched = new bool[](check.transfers.length);
        for (uint256 f = 0; f < found.length; ++f) {
            bool touchesOurs = DeploymentSnapLib.includes(proxies, found[f].token) ||
                DeploymentSnapLib.includes(ours, found[f].from) ||
                DeploymentSnapLib.includes(ours, found[f].to);
            if (!touchesOurs) {
                continue;
            }
            bool expected;
            for (uint256 e = 0; e < check.transfers.length && !expected; ++e) {
                if (!matched[e] && _sameTransfer(check.transfers[e], found[f])) {
                    (matched[e], expected) = (true, true);
                }
            }
            if (!expected) {
                _fail(judged, string.concat("transferred, not expected: ", _shownTransfer(found[f])));
            }
        }
        for (uint256 e = 0; e < check.transfers.length; ++e) {
            if (!matched[e]) {
                _fail(judged, string.concat("expected, not transferred: ", _shownTransfer(check.transfers[e])));
            }
        }
    }

    function _sameTransfer(Transfer memory a, Transfer memory b) private pure returns (bool) {
        return a.token == b.token && a.from == b.from && a.to == b.to && a.amount == b.amount;
    }

    function _shownTransfer(Transfer memory transfer) private pure returns (string memory) {
        return
            string.concat(
                vm.toString(transfer.token),
                "\t",
                vm.toString(transfer.from),
                " -> ",
                vm.toString(transfer.to),
                "\t",
                vm.toString(transfer.amount)
            );
    }

    /// Each sender and receiver of `transfers`, once.
    function _transferParties(Transfer[] memory transfers) private pure returns (address[] memory parties) {
        parties = new address[](0);
        for (uint256 t = 0; t < transfers.length; ++t) {
            address[] memory pair = new address[](2);
            (pair[0], pair[1]) = (transfers[t].from, transfers[t].to);
            parties = DeploymentSnapLib.union(parties, pair);
        }
    }

    // ── the role updates ──────────────────────────────────────────────────────────────────────────

    /// Each role update found of a contract among `proxies` that the check does not expect, and each it expects that
    /// is not found, as a failure. A role update found matches one expected, once.
    function _roleUpdateMismatches(
        PointCheck memory check,
        address[] memory proxies,
        RoleUpdate[] memory found,
        Judged memory judged
    ) private pure {
        bool[] memory matched = new bool[](check.roleUpdates.length);
        for (uint256 f = 0; f < found.length; ++f) {
            if (!DeploymentSnapLib.includes(proxies, found[f].contractAddress)) {
                continue;
            }
            bool expected;
            for (uint256 e = 0; e < check.roleUpdates.length && !expected; ++e) {
                if (!matched[e] && _sameRoleUpdate(check.roleUpdates[e], found[f])) {
                    (matched[e], expected) = (true, true);
                }
            }
            if (!expected) {
                _fail(judged, string.concat("roles updated, not expected: ", _shownRoleUpdate(found[f])));
            }
        }
        for (uint256 e = 0; e < check.roleUpdates.length; ++e) {
            if (!matched[e]) {
                _fail(judged, string.concat("expected, roles not updated: ", _shownRoleUpdate(check.roleUpdates[e])));
            }
        }
    }

    function _sameRoleUpdate(RoleUpdate memory a, RoleUpdate memory b) private pure returns (bool) {
        return a.contractAddress == b.contractAddress && a.holder == b.holder && a.roles == b.roles;
    }

    function _shownRoleUpdate(RoleUpdate memory update) private pure returns (string memory) {
        return
            string.concat(
                vm.toString(update.contractAddress),
                "\t",
                vm.toString(update.holder),
                "\t",
                vm.toString(update.roles)
            );
    }

    /// Each holder of `updates`, once.
    function _roleHolders(RoleUpdate[] memory updates) private pure returns (address[] memory holders) {
        holders = new address[](0);
        for (uint256 u = 0; u < updates.length; ++u) {
            address[] memory one = new address[](1);
            one[0] = updates[u].holder;
            holders = DeploymentSnapLib.union(holders, one);
        }
    }

    // ── judging ───────────────────────────────────────────────────────────────────────────────────

    function _judge(
        Claim[] memory claims,
        Reads memory reads,
        uint256 blockTime
    ) private pure returns (Judged memory judged) {
        (judged.changes, judged.views) = _changes(reads);
        judged.coveredBy = new string[](judged.changes.length);
        judged.failures = new string[](judged.changes.length * 2 + claims.length);
        uint256[] memory claimed = new uint256[](claims.length);
        for (uint256 c = 0; c < judged.changes.length; ++c) {
            Change memory change = judged.changes[c];
            for (uint256 k = 0; k < claims.length; ++k) {
                if (!_matches(claims[k].contractKey, change.contractKey) || !_matches(claims[k].label, change.label)) {
                    continue;
                }
                ++claimed[k];
                (bool holds, string memory expected) = _holds(claims[k], change, blockTime);
                if (!holds) {
                    string memory where = string.concat(change.contractKey, "\t", change.label);
                    _fail(judged, string.concat("wrong: ", where, ": expected ", expected, ", found ", _found(change)));
                }
                judged.coveredBy[c] = _described(claims[k]);
            }
            if (bytes(judged.coveredBy[c]).length == 0 && !judged.views[c]) {
                _fail(judged, string.concat("unclaimed: ", _shown(change)));
            }
        }
        for (uint256 k = 0; k < claims.length; ++k) {
            if (claimed[k] == 0) {
                _fail(judged, string.concat("claimed nothing: ", claims[k].contractKey, "\t", claims[k].label));
            }
        }
    }

    /// Whether a change is what the claim says, and what the claim expected.
    function _holds(
        Claim memory claim,
        Change memory change,
        uint256 blockTime
    ) private pure returns (bool, string memory) {
        if (claim.expectation == Expectation.Becomes) {
            return (_same(change.afterwards, claim.value), claim.value);
        }
        if (claim.expectation == Expectation.BecomesTheBlockTime) {
            string memory time = vm.toString(blockTime);
            return (_same(change.afterwards, time), string.concat(time, " (the block time)"));
        }
        if (claim.expectation == Expectation.IncreasesBy) {
            string memory expected = string.concat("an increase by ", claim.value);
            if (!_isNumber(change.before) || !_isNumber(change.afterwards)) {
                return (false, expected);
            }
            uint256 before = vm.parseUint(change.before);
            uint256 afterwards = vm.parseUint(change.afterwards);
            return (afterwards >= before && afterwards - before == vm.parseUint(claim.value), expected);
        }
        if (claim.expectation == Expectation.Reverts) {
            string memory reverted = string.concat("reverted ", claim.value);
            return (_same(change.afterwards, reverted), reverted);
        }
        return (true, "");
    }

    function _described(Claim memory claim) private pure returns (string memory) {
        if (claim.expectation == Expectation.Becomes) {
            return string.concat("becomes ", claim.value);
        }
        if (claim.expectation == Expectation.BecomesTheBlockTime) {
            return "becomes the block time";
        }
        if (claim.expectation == Expectation.IncreasesBy) {
            return string.concat("increases by ", claim.value);
        }
        if (claim.expectation == Expectation.Reverts) {
            return string.concat("reverts ", claim.value);
        }
        return string.concat("changes: ", claim.value);
    }

    /// The changes: each reading that differs, appears or goes, in the order read; and whether each is a view's.
    function _changes(Reads memory reads) private pure returns (Change[] memory found, bool[] memory views) {
        DeploymentSnapLib.Reading[] memory before = reads.before;
        DeploymentSnapLib.Reading[] memory afterwards = reads.afterwards;
        found = new Change[](before.length + afterwards.length);
        views = new bool[](found.length);
        uint256 count;
        bytes32[] memory afterIds = new bytes32[](afterwards.length);
        for (uint256 j = 0; j < afterwards.length; ++j) {
            afterIds[j] = _id(afterwards[j].contractKey, afterwards[j].label);
        }
        bool[] memory matched = new bool[](afterwards.length);
        uint256 cursor;
        for (uint256 i = 0; i < before.length; ++i) {
            (bool present, uint256 j) = _find(afterIds, _id(before[i].contractKey, before[i].label), cursor);
            string memory value = present ? afterwards[j].value : NONE;
            if (present) {
                matched[j] = true;
                cursor = j + 1;
            }
            if (!_same(before[i].value, value)) {
                views[count] = before[i].isView;
                found[count++] = Change(before[i].contractKey, before[i].label, before[i].value, value);
            }
        }
        for (uint256 j = 0; j < afterwards.length; ++j) {
            if (!matched[j]) {
                DeploymentSnapLib.Reading memory appeared = afterwards[j];
                views[count] = appeared.isView;
                found[count++] = Change(appeared.contractKey, appeared.label, NONE, appeared.value);
            }
        }
        assembly ("memory-safe") {
            mstore(found, count)
            mstore(views, count)
        }
    }

    /// The index of `id` among `ids`, searched from `cursor` on, then from the start: the reads keep one order.
    function _find(bytes32[] memory ids, bytes32 id, uint256 cursor) private pure returns (bool, uint256) {
        for (uint256 j = cursor; j < ids.length; ++j) {
            if (ids[j] == id) {
                return (true, j);
            }
        }
        for (uint256 j = 0; j < cursor && j < ids.length; ++j) {
            if (ids[j] == id) {
                return (true, j);
            }
        }
        return (false, 0);
    }

    function _id(string memory contractKey, string memory label) private pure returns (bytes32) {
        return keccak256(abi.encode(contractKey, label));
    }

    // ── the files ─────────────────────────────────────────────────────────────────────────────────

    /// `before.tsv` and `after.tsv`, a reading a line; and `changes.tsv`, a change and what claims it a line,
    /// "unclaimed" when nothing does, "unclaimed view" for a view's.
    function _write(string memory folder, Reads memory reads, Judged memory judged) private {
        vm.createDir(folder, true);
        _writeReadings(string.concat(folder, "/before.tsv"), reads.before);
        _writeReadings(string.concat(folder, "/after.tsv"), reads.afterwards);
        string memory changesPath = string.concat(folder, "/changes.tsv");
        vm.writeFile(changesPath, "");
        for (uint256 c = 0; c < judged.changes.length; ++c) {
            Change memory change = judged.changes[c];
            string memory claimedBy = judged.coveredBy[c];
            if (bytes(claimedBy).length == 0) {
                claimedBy = judged.views[c] ? "unclaimed view" : "unclaimed";
            }
            string memory values = string.concat(change.before, "\t", change.afterwards, "\t", claimedBy);
            vm.writeLine(changesPath, string.concat(change.contractKey, "\t", change.label, "\t", values));
        }
    }

    function _writeReadings(string memory path, DeploymentSnapLib.Reading[] memory readings) private {
        vm.writeFile(path, "");
        for (uint256 i = 0; i < readings.length; ++i) {
            vm.writeLine(path, DeploymentSnapLib.line(readings[i]));
        }
    }

    // ── small helpers ─────────────────────────────────────────────────────────────────────────────

    function _fail(Judged memory judged, string memory failure) private pure {
        if (judged.failureCount == judged.failures.length) {
            string[] memory larger = new string[](judged.failures.length * 2 + 1);
            for (uint256 i = 0; i < judged.failureCount; ++i) {
                larger[i] = judged.failures[i];
            }
            judged.failures = larger;
        }
        judged.failures[judged.failureCount++] = failure;
    }

    function _shown(Change memory change) private pure returns (string memory) {
        return string.concat(change.contractKey, "\t", change.label, "\t", change.before, " -> ", change.afterwards);
    }

    function _found(Change memory change) private pure returns (string memory) {
        return string.concat(change.before, " -> ", change.afterwards);
    }

    function _joined(string[] memory lines, uint256 count) private pure returns (string memory joined) {
        for (uint256 i = 0; i < count; ++i) {
            joined = i == 0 ? lines[i] : string.concat(joined, "\n", lines[i]);
        }
    }

    /// Whether `text` matches `pattern`, in which `*` matches any run of characters, none included.
    function _matches(string memory pattern, string memory text) private pure returns (bool) {
        bytes memory p = bytes(pattern);
        bytes memory t = bytes(text);
        uint256 pi;
        uint256 ti;
        uint256 star = type(uint256).max;
        uint256 mark;
        while (ti < t.length) {
            if (pi < p.length && p[pi] != "*" && p[pi] == t[ti]) {
                ++pi;
                ++ti;
            } else if (pi < p.length && p[pi] == "*") {
                star = pi++;
                mark = ti;
            } else if (star != type(uint256).max) {
                pi = star + 1;
                ti = ++mark;
            } else {
                return false;
            }
        }
        while (pi < p.length && p[pi] == "*") {
            ++pi;
        }
        return pi == p.length;
    }

    function _isNumber(string memory text) private pure returns (bool) {
        bytes memory raw = bytes(text);
        if (raw.length == 0) {
            return false;
        }
        for (uint256 i = 0; i < raw.length; ++i) {
            if (raw[i] < "0" || raw[i] > "9") {
                return false;
            }
        }
        return true;
    }

    function _same(string memory a, string memory b) private pure returns (bool) {
        return keccak256(bytes(a)) == keccak256(bytes(b));
    }
}
