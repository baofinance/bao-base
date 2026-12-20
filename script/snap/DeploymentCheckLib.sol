// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";
import {WellKnownAddress} from "@bao-script/deployment/FactoryDeployer.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";

/// @title DeploymentCheckLib
/// @notice The state at a point and at a reference point, each read and nothing executed, written for a reviewer to
/// approve: the runner compares the changes between the two points with the file the reviewer approved.
/// @dev The proxies under a key prefix are read at both points, views and storage by layout, at the same known
/// addresses: the check's own, those the proxies' views with no argument return at either point, and the parties of the
/// execution checked (the accounts its transfers moved tokens between and whose roles it updated). Each slot the
/// execution wrote on one of them that no layout names is read too. It writes the readings at both points and the
/// block checked to the check's folder, and ends at the point checked.
library DeploymentCheckLib {
    using DynamicBufferLib for DynamicBufferLib.DynamicBuffer;

    Vm private constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// What the execution of the action checked did: the accounts its transfers moved tokens between and whose roles
    /// it updated, and the storage slots it wrote.
    struct Execution {
        address[] parties;
        DeploymentSnapLib.Slot[] written;
    }

    /// A check of the state at a point against the state at a reference point: the listing, the prefix of the proxies
    /// whose views and storage are read, addresses to read them at, a name for each address the check knows one for
    /// that no state file names, and the folder its files go to.
    struct PointCheck {
        string listing;
        string prefix;
        address[] known;
        WellKnownAddress[] named;
        string folder;
    }

    /// What verify-script and verify-batch name in the environment: the listing's path, and the folder the checks
    /// write their files to, each in a folder of its own in it. A check reads them through virtual functions of its
    /// own.
    string internal constant LISTING = "BAO_CHECK_LISTING";
    string internal constant FOLDER = "BAO_CHECK_FOLDER";

    /// Reads the state at the point `checked` and at `referencePoint`, each moved to by `select`: the proxies under the
    /// prefix, views and storage, at the check's addresses, the proxies', those the proxies' views return at either
    /// point and the parties of `execution`; and each slot `execution` wrote on one of them that no layout names. A proxy
    /// that holds no code at `referencePoint`, one a deploy created, is read at `checked` alone. Writes the readings,
    /// `before.tsv` and `after.tsv`, a reading a line, the block checked, `after-block.tsv` (its number and time), and
    /// the check's names, `names.tsv`, a name and an address a line, for the runner to propose, to the check's folder.
    /// Ends at the point checked.
    function checkAt(
        PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        Execution memory execution,
        function(uint256) select
    ) internal {
        DeploymentSnapLib.Listing memory parsed = DeploymentSnapLib.parse(check.listing);
        select(referencePoint);
        DeploymentSnapLib.Target[] memory atReference = DeploymentSnapLib.targetsPresent(parsed, check.prefix);
        address[] memory known = DeploymentSnapLib.union(DeploymentSnapLib.proxiesOf(atReference), check.known);
        known = DeploymentSnapLib.union(known, DeploymentSnapLib.returnedAddresses(parsed, atReference));
        known = DeploymentSnapLib.union(known, execution.parties);
        select(checked);
        DeploymentSnapLib.Target[] memory atChecked = DeploymentSnapLib.targets(parsed, check.prefix);
        known = DeploymentSnapLib.union(known, DeploymentSnapLib.proxiesOf(atChecked));
        known = DeploymentSnapLib.union(known, DeploymentSnapLib.returnedAddresses(parsed, atChecked));
        vm.createDir(check.folder, true);
        vm.writeFile(
            string.concat(check.folder, "/after-block.tsv"),
            string.concat(vm.toString(block.number), "\t", vm.toString(block.timestamp), "\n")
        );
        DynamicBufferLib.DynamicBuffer memory names;
        for (uint256 i = 0; i < check.named.length; ++i) {
            names.p(bytes(string.concat(check.named[i].label, "\t", vm.toString(check.named[i].addr), "\n")));
        }
        vm.writeFile(string.concat(check.folder, "/names.tsv"), names.s());
        _write(
            string.concat(check.folder, "/after.tsv"),
            DeploymentSnapLib.readings(parsed, atChecked, known, _layouts(atChecked, atReference), execution.written)
        );
        select(referencePoint);
        _write(
            string.concat(check.folder, "/before.tsv"),
            DeploymentSnapLib.readings(parsed, atReference, known, _layouts(atReference, atChecked), execution.written)
        );
        select(checked);
    }

    /// For each of `found`, the types whose layouts its storage is read by: its own, and the type it is read as in
    /// `atTheOtherPoint`, where that is another. A proxy whose type changes between the points is read by both layouts
    /// at both, so a field only one of them has reads the same at both while the batch leaves its slot unwritten, and a
    /// proxy on a type the build lacks at one point is read by the other point's layout.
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
            bool typeChanges = !DeploymentSnapLib.same(other, found[i].contractType);
            layouts[i] = new string[](typeChanges ? 2 : 1);
            layouts[i][0] = found[i].contractType;
            if (typeChanges) {
                layouts[i][1] = other;
            }
        }
    }

    /// The readings to the file at `path`, a reading a line.
    function _write(string memory path, DeploymentSnapLib.Reading[] memory readings) private {
        vm.writeFile(path, "");
        for (uint256 i = 0; i < readings.length; ++i) {
            vm.writeLine(path, DeploymentSnapLib.line(readings[i]));
        }
    }
}
