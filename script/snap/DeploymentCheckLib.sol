// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Vm} from "forge-std/Vm.sol";
import {DynamicBufferLib} from "@solady/utils/DynamicBufferLib.sol";
import {WellKnownAddress} from "@bao-script/deployment/FactoryDeployer.sol";
import {DeploymentState} from "@bao-script/deployment/DeploymentState.sol";
import {DeploymentTypes} from "@bao-script/deployment/DeploymentTypes.sol";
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

    /// What a check has read of its two points: the listing, the proxies under the prefix at each, and every address
    /// their views are read at. Held in memory as one, as `checkAt` is otherwise too deep for the stack with `via_ir`.
    struct Points {
        DeploymentSnapLib.Listing parsed;
        DeploymentSnapLib.Target[] atReference;
        DeploymentSnapLib.Target[] atChecked;
        address[] known;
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
    /// `before.tsv` and `after.tsv`, a reading a line, the block checked, `after-block.tsv` (its number and time), the
    /// check's names, `names.tsv`, and the name of each implementation a proxy under the prefix runs at either point,
    /// `implementations.tsv`, each a name and an address a line, for the runner to propose, to the check's folder. An
    /// implementation is named by its type and the keys of the proxies under the prefix running it, as a state records
    /// it (`DeploymentState.recordImplementation`): `CheckPool(GOLD::*::pool)`. Ends at the point checked.
    function checkAt(
        PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        Execution memory execution,
        function(uint256) select
    ) internal {
        Points memory points;
        points.parsed = DeploymentSnapLib.parse(check.listing);
        select(referencePoint);
        points.atReference = DeploymentSnapLib.targetsPresent(points.parsed, check.prefix);
        points.known = DeploymentSnapLib.union(DeploymentSnapLib.proxiesOf(points.atReference), check.known);
        points.known = DeploymentSnapLib.union(
            points.known,
            DeploymentSnapLib.returnedAddresses(points.parsed, points.atReference)
        );
        points.known = DeploymentSnapLib.union(points.known, execution.parties);
        select(checked);
        points.atChecked = DeploymentSnapLib.targets(points.parsed, check.prefix);
        points.known = DeploymentSnapLib.union(points.known, DeploymentSnapLib.proxiesOf(points.atChecked));
        points.known = DeploymentSnapLib.union(
            points.known,
            DeploymentSnapLib.returnedAddresses(points.parsed, points.atChecked)
        );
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
        vm.writeFile(
            string.concat(check.folder, "/implementations.tsv"),
            _implementationNames(points.atReference, points.atChecked)
        );
        _write(
            string.concat(check.folder, "/after.tsv"),
            DeploymentSnapLib.readings(
                points.parsed,
                points.atChecked,
                points.known,
                _layouts(points.atChecked, points.atReference),
                execution.written
            )
        );
        select(referencePoint);
        _write(
            string.concat(check.folder, "/before.tsv"),
            DeploymentSnapLib.readings(
                points.parsed,
                points.atReference,
                points.known,
                _layouts(points.atReference, points.atChecked),
                execution.written
            )
        );
        select(checked);
    }

    /// The name of each implementation the proxies `atReference` and `atChecked` run, a name and an address a line, in
    /// the order first run: its type and the keys of the proxies running it, as a state records it. Split from
    /// `checkAt`, which is otherwise too deep for the stack.
    function _implementationNames(
        DeploymentSnapLib.Target[] memory atReference,
        DeploymentSnapLib.Target[] memory atChecked
    ) private pure returns (string memory) {
        DeploymentTypes.State memory running;
        DeploymentSnapLib.Target[][2] memory points = [atReference, atChecked];
        for (uint256 p = 0; p < points.length; ++p) {
            for (uint256 i = 0; i < points[p].length; ++i) {
                DeploymentTypes.ImplementationRecord memory record;
                record.proxy = points[p][i].proxy.key;
                record.contractType = points[p][i].contractType;
                record.implementation = points[p][i].implementation;
                DeploymentState.recordImplementation(running, record);
            }
        }
        DynamicBufferLib.DynamicBuffer memory names;
        for (uint256 i = 0; i < running.implementations.length; ++i) {
            DeploymentTypes.ImplementationRecord memory record = running.implementations[i];
            string memory name = string.concat(record.contractType, "(", record.proxy, ")");
            names.p(bytes(string.concat(name, "\t", vm.toString(record.implementation), "\n")));
        }
        return names.s();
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
