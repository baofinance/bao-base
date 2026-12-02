// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {BaoERC1967Proxy} from "@bao/BaoERC1967Proxy.sol";
import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {DeploymentCheckLib} from "@bao-script/snap/DeploymentCheckLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";

/// A pool a check reads: values its views and its storage both show, one view that reverts when it is empty, and one
/// that answers the block's time.
contract CheckPool {
    error Empty(uint256 stamp);

    uint256 public count;
    uint256 public stamp;
    address public owner;
    bool public open;
    mapping(address => uint256) public credits;

    function setCount(uint256 to) external {
        count = to;
    }

    function touch() external {
        stamp = block.timestamp;
    }

    function setOwner(address to) external {
        owner = to;
    }

    function setOpen(bool to) external {
        open = to;
    }

    function credit(address who, uint256 amount) external {
        credits[who] += amount;
    }

    function fails() external view returns (uint256) {
        if (count == 0) {
            revert Empty(stamp);
        }
        return count;
    }

    function clock() external view returns (uint256) {
        return block.timestamp;
    }

    function upgradeTo(address next) external {
        ERC1967Utils.upgradeToAndCall(next, "");
    }

    /// What a UUPS upgrade asks of the implementation it upgrades to.
    function proxiableUUID() external pure returns (bytes32) {
        return ERC1967Utils.IMPLEMENTATION_SLOT;
    }
}

/// The pool's next version, as an upgrade leaves it: its count renamed `total`, its credits moved to a slot of their
/// own and the old slot kept unread, and a new `limit`.
contract CheckPoolNext {
    uint256 public total;
    uint256 public stamp;
    address public owner;
    bool public open;
    mapping(address => uint256) private _creditsUnused;
    uint256 public limit;
    mapping(address => uint256) public credits;

    function setLimit(uint256 to) external {
        limit = to;
    }

    function credit(address who, uint256 amount) external {
        credits[who] += amount;
    }

    /// What a UUPS upgrade asks of the implementation it upgrades to.
    function proxiableUUID() external pure returns (bytes32) {
        return ERC1967Utils.IMPLEMENTATION_SLOT;
    }
}

/// A token whose mints a check reads, each logged as a transfer.
contract CheckToken {
    event Transfer(address indexed from, address indexed to, uint256 value);

    mapping(address => uint256) public balanceOf;
    uint256 public totalSupply;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
        emit Transfer(address(0), to, amount);
    }
}

/// Calls the library externally, so a test can expect its reverts, and answers the history of each proxy's
/// implementation slot in place of the chain: one value before a block, another from it on.
contract CheckHarness {
    Vm private constant _vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    struct Change {
        bytes32 before;
        bytes32 afterwards;
        uint256 changedAt;
    }

    mapping(address => Change) private _history;

    function setHistory(address proxy, address before, address afterwards, uint256 changedAt) external {
        _history[proxy] = Change(bytes32(uint256(uint160(before))), bytes32(uint256(uint160(afterwards))), changedAt);
    }

    /// The check at two points, the points snapshots of the test's state, the execution having logged `found` and no
    /// role update.
    function checkAt(
        DeploymentCheckLib.PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        DeploymentCheckLib.Transfer[] memory found
    ) external {
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(
            found,
            new DeploymentCheckLib.RoleUpdate[](0),
            new DeploymentSnapLib.Slot[](0)
        );
        DeploymentCheckLib.checkAt(check, referencePoint, checked, execution, _revertTo, _slotAt);
    }

    /// The check at two points, the points snapshots of the test's state, the execution having logged
    /// `roleUpdatesFound` and no transfer.
    function checkAt(
        DeploymentCheckLib.PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        DeploymentCheckLib.RoleUpdate[] memory roleUpdatesFound
    ) external {
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(
            new DeploymentCheckLib.Transfer[](0),
            roleUpdatesFound,
            new DeploymentSnapLib.Slot[](0)
        );
        DeploymentCheckLib.checkAt(check, referencePoint, checked, execution, _revertTo, _slotAt);
    }

    /// The check at two points, the points snapshots of the test's state, the execution having written `written` and
    /// logged nothing.
    function checkAtWritten(
        DeploymentCheckLib.PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        DeploymentSnapLib.Slot[] memory written
    ) external {
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(
            new DeploymentCheckLib.Transfer[](0),
            new DeploymentCheckLib.RoleUpdate[](0),
            written
        );
        DeploymentCheckLib.checkAt(check, referencePoint, checked, execution, _revertTo, _slotAt);
    }

    function _revertTo(uint256 point) internal {
        _vm.revertToState(point);
    }

    function _slotAt(address proxy, uint256 blockNumber) internal view returns (bytes32) {
        Change memory change = _history[proxy];
        return blockNumber < change.changedAt ? change.before : change.afterwards;
    }
}

contract DeploymentCheckLibTest is Test {
    address private constant MULTISIG = 0x9bABfC1A1952a6ed2caC1922BFfE80c0506364a2;
    string private constant REASON = "the batch resets it";

    address private harness;
    address private poolImplementation;
    address private tokenImplementation;
    address private pauser;
    address private pool;
    address private token;
    address private outsideToken;
    address private alice = makeAddr("alice");
    address private bob = makeAddr("bob");

    function setUp() public {
        vm.roll(100);
        harness = address(new CheckHarness());
        poolImplementation = address(new CheckPool());
        tokenImplementation = address(new CheckToken());
        pauser = address(new HarborPauser_v1());
        pool = address(new BaoERC1967Proxy(poolImplementation, ""));
        token = address(new BaoERC1967Proxy(tokenImplementation, ""));
        outsideToken = address(new CheckToken());
    }

    function _line(string memory head, string memory rest) private pure returns (string memory) {
        return string.concat(head, "\t", rest, "\n");
    }

    function _view(
        string memory contractType,
        string memory signature,
        string memory rest
    ) private pure returns (string memory) {
        string memory head = string.concat("view\t", contractType, "\t", signature);
        bytes4 selector = bytes4(keccak256(bytes(signature)));
        return _line(string.concat(head, "\t", vm.toString(abi.encodePacked(selector))), rest);
    }

    /// The listing: the pool and the token under GOLD::, the pauser's type, their views (the pool's `stamp()` only when
    /// `withStamp`), and their storage.
    function _listing(bool withStamp) private view returns (string memory listing) {
        listing = string.concat(
            _line("proxy\tGOLD::pool", vm.toString(pool)),
            _line("proxy\tGOLD::token", vm.toString(token)),
            _line(string.concat("implementation\t", vm.toString(poolImplementation)), "CheckPool"),
            _line(string.concat("implementation\t", vm.toString(tokenImplementation)), "CheckToken"),
            _line(string.concat("implementation\t", vm.toString(pauser)), "HarborPauser_v1")
        );
        listing = string.concat(listing, _view("CheckPool", "count()", "none\tuint"));
        if (withStamp) {
            listing = string.concat(listing, _view("CheckPool", "stamp()", "none\tuint"));
        }
        listing = string.concat(
            listing,
            _view("CheckPool", "owner()", "none\taddress"),
            _view("CheckPool", "open()", "none\tbool"),
            _view("CheckPool", "credits(address)", "address\tuint")
        );
        listing = string.concat(
            listing,
            _view("CheckPool", "fails()", "none\tuint"),
            _view("CheckToken", "balanceOf(address)", "address\tuint"),
            _view("CheckToken", "totalSupply()", "none\tuint")
        );
        listing = string.concat(
            listing,
            _line(string.concat("storage\tCheckPool\tcount\t", vm.toString(bytes32(0))), "0\t32\tuint"),
            _line(string.concat("storage\tCheckPool\tstamp\t", vm.toString(bytes32(uint256(1)))), "0\t32\tuint"),
            _line(string.concat("storage\tCheckPool\towner\t", vm.toString(bytes32(uint256(2)))), "0\t20\taddress")
        );
        listing = string.concat(
            listing,
            _line(string.concat("storage\tCheckPool\topen\t", vm.toString(bytes32(uint256(2)))), "20\t1\tbool"),
            _line(
                string.concat("entry\tCheckPool\tcredits[{}]\t", vm.toString(bytes32(uint256(3)))),
                "address\t0\t0\t32\tuint"
            )
        );
        listing = string.concat(
            listing,
            _line(
                string.concat("entry\tCheckToken\tbalanceOf[{}]\t", vm.toString(bytes32(0))),
                "address\t0\t0\t32\tuint"
            ),
            _line(string.concat("storage\tCheckToken\ttotalSupply\t", vm.toString(bytes32(uint256(1)))), "0\t32\tuint")
        );
    }

    /// The listing with the pool's next version, `nextImplementation`, its views and its storage: `total` where the
    /// count was, the old credits' slot as `creditsUnused`, `limit`, and `credits` in a slot of their own.
    function _withTheNextVersion(address nextImplementation) private view returns (string memory listing) {
        listing = string.concat(
            _listing(true),
            _line(string.concat("implementation\t", vm.toString(nextImplementation)), "CheckPoolNext"),
            _view("CheckPoolNext", "total()", "none\tuint"),
            _view("CheckPoolNext", "limit()", "none\tuint")
        );
        listing = string.concat(
            listing,
            _view("CheckPoolNext", "owner()", "none\taddress"),
            _view("CheckPoolNext", "credits(address)", "address\tuint"),
            _line(string.concat("storage\tCheckPoolNext\ttotal\t", vm.toString(bytes32(0))), "0\t32\tuint")
        );
        listing = string.concat(
            listing,
            _line(string.concat("storage\tCheckPoolNext\towner\t", vm.toString(bytes32(uint256(2)))), "0\t20\taddress"),
            _line(
                string.concat("entry\tCheckPoolNext\tcreditsUnused[{}]\t", vm.toString(bytes32(uint256(3)))),
                "address\t0\t0\t32\tuint"
            ),
            _line(string.concat("storage\tCheckPoolNext\tlimit\t", vm.toString(bytes32(uint256(4)))), "0\t32\tuint")
        );
        listing = string.concat(
            listing,
            _line(
                string.concat("entry\tCheckPoolNext\tcredits[{}]\t", vm.toString(bytes32(uint256(5)))),
                "address\t0\t0\t32\tuint"
            )
        );
    }

    function _named(address implementation, string memory contractType) private pure returns (string memory) {
        return string.concat(vm.toString(implementation), " (", contractType, ")");
    }

    function _reverted(uint256 stamp) private pure returns (string memory) {
        return string.concat("reverted ", vm.toString(abi.encodeWithSelector(CheckPool.Empty.selector, stamp)));
    }

    function _pointCheck(
        string memory listing,
        DeploymentCheckLib.Claim[] memory claims,
        DeploymentCheckLib.Transfer[] memory transfers,
        string memory folder
    ) private pure returns (DeploymentCheckLib.PointCheck memory) {
        address[] memory accounts = new address[](1);
        accounts[0] = MULTISIG;
        return
            DeploymentCheckLib.PointCheck(
                listing,
                "GOLD::",
                new address[](0),
                claims,
                accounts,
                transfers,
                new DeploymentCheckLib.RoleUpdate[](0),
                string.concat("tmp/check/at/", folder)
            );
    }

    /// A role update as the check's failures write it.
    function _shown(DeploymentCheckLib.RoleUpdate memory update) private pure returns (string memory) {
        return
            string.concat(
                vm.toString(update.contractAddress),
                "\t",
                vm.toString(update.holder),
                "\t",
                vm.toString(update.roles)
            );
    }

    function _claims(
        DeploymentCheckLib.Claim memory a,
        DeploymentCheckLib.Claim memory b,
        DeploymentCheckLib.Claim memory c
    ) private pure returns (DeploymentCheckLib.Claim[] memory claims) {
        claims = new DeploymentCheckLib.Claim[](3);
        (claims[0], claims[1], claims[2]) = (a, b, c);
    }

    function _none() private pure returns (DeploymentCheckLib.Claim[] memory) {
        return new DeploymentCheckLib.Claim[](0);
    }

    function _noTransfers() private pure returns (DeploymentCheckLib.Transfer[] memory) {
        return new DeploymentCheckLib.Transfer[](0);
    }

    function _transfers(
        DeploymentCheckLib.Transfer memory a
    ) private pure returns (DeploymentCheckLib.Transfer[] memory transfers) {
        transfers = new DeploymentCheckLib.Transfer[](1);
        transfers[0] = a;
    }

    function _transfers(
        DeploymentCheckLib.Transfer memory a,
        DeploymentCheckLib.Transfer memory b
    ) private pure returns (DeploymentCheckLib.Transfer[] memory transfers) {
        transfers = new DeploymentCheckLib.Transfer[](2);
        (transfers[0], transfers[1]) = (a, b);
    }

    function _shown(DeploymentCheckLib.Transfer memory transfer) private pure returns (string memory) {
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

    function _expectFailure(string memory report) private {
        vm.expectRevert(abi.encodeWithSelector(DeploymentCheckLib.ClaimsFailed.selector, report));
    }

    /// The pool's count moved from `from` to `to`, each a point.
    function _countMoved(uint256 from, uint256 to) private returns (uint256 referencePoint, uint256 checked) {
        CheckPool(pool).setCount(from);
        referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(to);
        checked = vm.snapshotState();
    }

    // ── the readings ──────────────────────────────────────────────────────────────────────────────

    function test_checkAt_aChangeItsClaimsCoverPasses() public {
        // The pool's count, read as its view, as the view that returns it, and as its storage, each claimed.
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(7)),
            DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(7)),
            DeploymentCheckLib.becomes("GOLD::pool", "fails()", "7")
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "covered"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_anUnclaimedChangeFails() public {
        // The storage value that differs between the points and no claim covers is listed. The views that read it may
        // differ unclaimed.
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);

        _expectFailure("unclaimed: GOLD::pool\tcount\t5 -> 7");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "unclaimed"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_anUnclaimedViewChangeDoesNotFail() public {
        // A view of the block's time moves between the points with nothing written. It needs no claim, and the changes
        // file writes it as an unclaimed view's, over a marker this run puts there first.
        string memory folder = "tmp/check/at/unclaimed-view";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/changes.tsv"), "marker");
        vm.warp(1_700_000_000);
        uint256 referencePoint = vm.snapshotState();
        vm.warp(1_700_000_600);
        uint256 checked = vm.snapshotState();
        string memory listing = string.concat(_listing(true), _view("CheckPool", "clock()", "none\tuint"));

        CheckHarness(harness).checkAt(
            _pointCheck(listing, _none(), _noTransfers(), "unclaimed-view"),
            referencePoint,
            checked,
            _noTransfers()
        );

        string memory changes = vm.readFile(string.concat(folder, "/changes.tsv"));
        assertEq(changes, "GOLD::pool\tclock()\t1700000000\t1700000600\tunclaimed view\n", "the changes file");
    }

    function test_checkAt_aClaimCoveringNothingFails() public {
        // A claim of a change the points do not differ by fails: here they are the same state.
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](1);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(5));

        _expectFailure("claimed nothing: GOLD::pool\tcount()");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "claimed-nothing"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_aWrongValueFails() public {
        // A claim whose value the change does not end with fails, naming both.
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(8)),
            DeploymentCheckLib.changes("GOLD::pool", "count", REASON),
            DeploymentCheckLib.changes("GOLD::pool", "fails()", REASON)
        );

        _expectFailure("wrong: GOLD::pool\tcount(): expected 8, found 5 -> 7");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "wrong"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_increasesByIsMeasuredFromTheReference() public {
        // An increase is the value at the point checked less the value at the reference; another amount fails.
        (uint256 referencePoint, uint256 checked) = _countMoved(3, 5);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.increasesBy("GOLD::pool", "count()", 2),
            DeploymentCheckLib.increasesBy("GOLD::pool", "count", 2),
            DeploymentCheckLib.increasesBy("GOLD::pool", "fails()", 2)
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "increases"),
            referencePoint,
            checked,
            _noTransfers()
        );

        claims[0] = DeploymentCheckLib.increasesBy("GOLD::pool", "count()", 3);
        _expectFailure("wrong: GOLD::pool\tcount(): expected an increase by 3, found 3 -> 5");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "increases-wrong"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_theBlockTimeIsTheCheckedPoints() public {
        // The time the claim names is the point checked's, not the reference's.
        vm.warp(1_700_000_000);
        uint256 referencePoint = vm.snapshotState();
        vm.warp(1_700_000_600);
        CheckPool(pool).touch();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp()"),
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp"),
            DeploymentCheckLib.reverts(
                "GOLD::pool",
                "fails()",
                abi.encodeWithSelector(CheckPool.Empty.selector, 1_700_000_600)
            )
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "block-time"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_aStorageOnlyChangeIsAChange() public {
        // The stamp, with no view in the listing to read it, still differs in storage.
        CheckPool(pool).setCount(1);
        vm.warp(1_700_000_000);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).touch();
        uint256 checked = vm.snapshotState();

        _expectFailure("unclaimed: GOLD::pool\tstamp\t0 -> 1700000000");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(false), _none(), _noTransfers(), "storage-only"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_writesTheReadingsAtBothPointsAndTheChanges() public {
        // Each file is written over a marker this run puts there first, so what is read back is this run's.
        string memory folder = "tmp/check/at/files";
        vm.createDir(folder, true);
        string[3] memory names = ["before.tsv", "after.tsv", "changes.tsv"];
        for (uint256 i = 0; i < names.length; ++i) {
            vm.writeFile(string.concat(folder, "/", names[i]), "marker");
        }
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(7)),
            DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(7)),
            DeploymentCheckLib.becomes("GOLD::pool", "fails()", "7")
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "files"),
            referencePoint,
            checked,
            _noTransfers()
        );

        assertTrue(vm.contains(vm.readFile(string.concat(folder, "/before.tsv")), "GOLD::pool\tcount()\t5"));
        assertTrue(vm.contains(vm.readFile(string.concat(folder, "/after.tsv")), "GOLD::pool\tcount()\t7"));
        assertTrue(
            vm.contains(vm.readFile(string.concat(folder, "/changes.tsv")), "GOLD::pool\tcount()\t5\t7\tbecomes 7")
        );
        for (uint256 i = 0; i < names.length; ++i) {
            assertFalse(vm.contains(vm.readFile(string.concat(folder, "/", names[i])), "marker"), names[i]);
        }
    }

    function test_checkAt_readsAWrittenSlotNoLayoutNamesAtBothPoints() public {
        // A slot the execution wrote that no layout names is read at both points by its slot, its change claimed like
        // any other's.
        string memory folder = "tmp/check/at/written-slot";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/before.tsv"), "marker");
        vm.writeFile(string.concat(folder, "/after.tsv"), "marker");
        bytes32 unnamed = bytes32(uint256(99));
        vm.store(pool, unnamed, bytes32(uint256(1)));
        uint256 referencePoint = vm.snapshotState();
        vm.store(pool, unnamed, bytes32(uint256(2)));
        uint256 checked = vm.snapshotState();
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](1);
        written[0] = DeploymentSnapLib.Slot(pool, unnamed);
        string memory label = string.concat("slot ", vm.toString(unnamed));
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](1);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", label, vm.toString(bytes32(uint256(2))));

        CheckHarness(harness).checkAtWritten(
            _pointCheck(_listing(true), claims, _noTransfers(), "written-slot"),
            referencePoint,
            checked,
            written
        );

        string memory line = string.concat("GOLD::pool\t", label, "\t");
        string memory before = vm.readFile(string.concat(folder, "/before.tsv"));
        string memory afterwards = vm.readFile(string.concat(folder, "/after.tsv"));
        assertTrue(vm.contains(before, string.concat(line, vm.toString(bytes32(uint256(1))))));
        assertTrue(vm.contains(afterwards, string.concat(line, vm.toString(bytes32(uint256(2))))));
    }

    function test_checkAt_writesTheBlockChecked() public {
        // The block checked, its number and its time, is written beside the readings.
        string memory folder = "tmp/check/at/block-checked";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/after-block.tsv"), "marker");
        uint256 referencePoint = vm.snapshotState();
        vm.roll(4321);
        vm.warp(8765);
        uint256 checked = vm.snapshotState();

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "block-checked"),
            referencePoint,
            checked,
            _noTransfers()
        );

        assertEq(vm.readFile(string.concat(folder, "/after-block.tsv")), "4321\t8765\n");
    }

    // ── the claim forms ───────────────────────────────────────────────────────────────────────────

    function test_checkAt_becomesStatesEachTypedValue() public {
        // Each typed form of `becomes` states the value as the read writes it: a number, an address, a bool, and the
        // text itself.
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).setOpen(true);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](7);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(5));
        claims[1] = DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(5));
        claims[2] = DeploymentCheckLib.becomes("GOLD::pool", "fails()", "5");
        claims[3] = DeploymentCheckLib.becomes("GOLD::pool", "owner()", alice);
        claims[4] = DeploymentCheckLib.becomes("GOLD::pool", "owner", alice);
        claims[5] = DeploymentCheckLib.becomes("GOLD::pool", "open()", true);
        claims[6] = DeploymentCheckLib.becomes("GOLD::pool", "open", true);

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "typed"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_revertsChecksTheWholeRevertData() public {
        // A view that reverts at the point checked, with its error and its argument; the same error with another
        // argument fails.
        vm.warp(1_000);
        CheckPool(pool).touch();
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(0);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.reverts(
                "GOLD::pool",
                "fails()",
                abi.encodeWithSelector(CheckPool.Empty.selector, 1_000)
            ),
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(0)),
            DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(0))
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "reverts"),
            referencePoint,
            checked,
            _noTransfers()
        );

        claims[0] = DeploymentCheckLib.reverts(
            "GOLD::pool",
            "fails()",
            abi.encodeWithSelector(CheckPool.Empty.selector, 999)
        );
        _expectFailure(
            string.concat("wrong: GOLD::pool\tfails(): expected ", _reverted(999), ", found 5 -> ", _reverted(1_000))
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "reverts-wrong"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_changesTakesAReason() public {
        // A change whose value is not stated passes with the reason it changes, which the changes file writes.
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);
        string memory folder = "tmp/check/at/changes";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/changes.tsv"), "marker");
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](1);
        claims[0] = DeploymentCheckLib.changes("GOLD::pool", "*", REASON);

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "changes"),
            referencePoint,
            checked,
            _noTransfers()
        );

        string memory changes = vm.readFile(string.concat(folder, "/changes.tsv"));
        assertTrue(vm.contains(changes, string.concat("GOLD::pool\tcount\t5\t7\tchanges: ", REASON)), "the reason");
        assertFalse(vm.contains(changes, "marker"), "written by this run");
    }

    function test_checkAt_aPatternClaimsEveryChangeItMatches() public {
        // `*` in the contract key and the label: a claim matching two changes, three matching one each, and one
        // matching none, which fails.
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](5);
        claims[0] = DeploymentCheckLib.changes("GOLD::*", "count*", REASON);
        claims[1] = DeploymentCheckLib.changes("*::pool", "owner()", REASON);
        claims[2] = DeploymentCheckLib.changes("*", "fails()", REASON);
        claims[3] = DeploymentCheckLib.changes("GOLD::pool", "owner", REASON);
        claims[4] = DeploymentCheckLib.changes("GOLD::token", "*", REASON);

        _expectFailure("claimed nothing: GOLD::token\t*");
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "patterns"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    // ── the pauses ────────────────────────────────────────────────────────────────────────────────

    function test_checkAt_aProxyPausedBetweenThePointsIsReadOnItsEarlierImplementation() public {
        // The pool runs its own implementation at the reference and the pauser at the point checked. Its views answer
        // at both, read on that implementation, and its reading before the pause appears, at the block the slot's
        // history gives.
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        vm.roll(110);
        CheckPool(pool).upgradeTo(pauser);
        CheckHarness(harness).setHistory(pool, poolImplementation, pauser, 110);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](2);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation",
            _named(pauser, "HarborPauser_v1")
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation before the pause",
            string.concat(_named(poolImplementation, "CheckPool"), ", paused at block 110")
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "paused-between"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_aProxyUnpausedBetweenThePointsLosesItsReadingBeforeThePause() public {
        // The pool runs the pauser at the reference, paused at block 100, and its own implementation at the point
        // checked: its reading before the pause goes.
        CheckPool(pool).upgradeTo(pauser);
        CheckHarness(harness).setHistory(pool, poolImplementation, pauser, 100);
        uint256 referencePoint = vm.snapshotState();
        vm.roll(110);
        vm.startPrank(MULTISIG);
        HarborPauser_v1(pool).upgradeToAndCall(poolImplementation, "");
        vm.stopPrank();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](2);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation",
            _named(poolImplementation, "CheckPool")
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation before the pause",
            DeploymentCheckLib.NONE
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "unpaused-between"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_aProxyPausedAtBothPointsReadsTheSame() public {
        // The pool runs the pauser at both points, paused at block 100: it is read on the same implementation at
        // both, and nothing differs.
        CheckPool(pool).setCount(5);
        CheckPool(pool).upgradeTo(pauser);
        CheckHarness(harness).setHistory(pool, poolImplementation, pauser, 100);
        uint256 referencePoint = vm.snapshotState();
        vm.roll(110);
        uint256 checked = vm.snapshotState();

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "paused-at-both"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    // ── a change of implementation ────────────────────────────────────────────────────────────────

    function test_checkAt_aProxyWhoseTypeChangesIsReadByBothLayouts() public {
        // The pool moves to its next version between the points, and the upgrade writes nothing else. Its storage is
        // read by both versions' layouts at both points, so a field of one layout only, a renamed one and a moved one
        // each read the same at both: only the implementation is claimed. Its views are each version's own. The owner,
        // which both layouts define alike, is read once.
        address next = address(new CheckPoolNext());
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).credit(alice, 3);
        string memory folder = "tmp/check/at/next-version";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/before.tsv"), "marker");
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).upgradeTo(next);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](1);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", "ERC-1967 implementation", _named(next, "CheckPoolNext"));

        CheckHarness(harness).checkAt(
            _pointCheck(_withTheNextVersion(next), claims, _noTransfers(), "next-version"),
            referencePoint,
            checked,
            _noTransfers()
        );

        string memory owner = string.concat("GOLD::pool\towner\t", vm.toString(alice), "\n");
        string memory before = vm.readFile(string.concat(folder, "/before.tsv"));
        assertEq(vm.split(before, owner).length, 2, "the owner read once");
        assertFalse(vm.contains(before, "marker"), "written by this run");
    }

    function test_checkAt_aWriteToAFieldOfTheNewLayoutIsAChange() public {
        // After the upgrade the next version sets its limit and credits alice in its own slot: each is read at both
        // points under the label its layout gives, the moved credits marked with their type.
        address next = address(new CheckPoolNext());
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).credit(alice, 3);
        string memory folder = "tmp/check/at/next-version-written";
        vm.createDir(folder, true);
        vm.writeFile(string.concat(folder, "/changes.tsv"), "marker");
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).upgradeTo(next);
        CheckPoolNext(pool).setLimit(9);
        CheckPoolNext(pool).credit(alice, 4);
        uint256 checked = vm.snapshotState();
        string memory atAlice = vm.toString(alice);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", "ERC-1967 implementation", _named(next, "CheckPoolNext")),
            DeploymentCheckLib.becomes("GOLD::pool", "limit", uint256(9)),
            DeploymentCheckLib.becomes(
                "GOLD::pool",
                string.concat("credits[", atAlice, "] (CheckPoolNext)"),
                uint256(4)
            )
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_withTheNextVersion(next), claims, _noTransfers(), "next-version-written"),
            referencePoint,
            checked,
            _noTransfers()
        );

        string memory changes = vm.readFile(string.concat(folder, "/changes.tsv"));
        assertTrue(vm.contains(changes, "GOLD::pool\tlimit\t0\t9\tbecomes 9"), "the limit, read at both points");
        assertTrue(
            vm.contains(changes, string.concat("GOLD::pool\tcredits[", atAlice, "] (CheckPoolNext)\t0\t4\tbecomes 4")),
            "the moved credits, under their type"
        );
    }

    // ── the addresses read at, and where the check ends ───────────────────────────────────────────

    function test_checkAt_readsAtTheAddressesTheViewsReturnAtEitherPoint() public {
        // The pool's owner is alice at the reference and bob at the point checked, and each is credited between the
        // points: the entries of both are read at both points, so each claim claims its change.
        CheckPool(pool).setOwner(alice);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setOwner(bob);
        CheckPool(pool).credit(alice, 3);
        CheckPool(pool).credit(bob, 2);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](6);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", "owner()", bob);
        claims[1] = DeploymentCheckLib.becomes("GOLD::pool", "owner", bob);
        claims[2] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            string.concat("credits(", vm.toString(alice), ")"),
            uint256(3)
        );
        claims[3] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            string.concat("credits[", vm.toString(alice), "]"),
            uint256(3)
        );
        claims[4] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            string.concat("credits(", vm.toString(bob), ")"),
            uint256(2)
        );
        claims[5] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            string.concat("credits[", vm.toString(bob), "]"),
            uint256(2)
        );

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "returned"),
            referencePoint,
            checked,
            _noTransfers()
        );
    }

    function test_checkAt_endsAtThePointChecked() public {
        // The reads move between the points: the caller continues at the point checked.
        (uint256 referencePoint, uint256 checked) = _countMoved(5, 7);
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](1);
        claims[0] = DeploymentCheckLib.changes("GOLD::pool", "*", REASON);

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _noTransfers(), "ends"),
            referencePoint,
            checked,
            _noTransfers()
        );

        assertEq(CheckPool(pool).count(), 7, "the point checked's count");
    }

    // ── the transfers ─────────────────────────────────────────────────────────────────────────────

    function test_checkAt_expectedTransfersFoundPass() public {
        // None expected and none found; one; and two, beside one of an outside token between outside parties, which is
        // not checked.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Transfer memory paid = DeploymentCheckLib.Transfer(token, pool, MULTISIG, 3);
        DeploymentCheckLib.Transfer memory refunded = DeploymentCheckLib.Transfer(token, MULTISIG, bob, 2);
        DeploymentCheckLib.Transfer memory outside = DeploymentCheckLib.Transfer(outsideToken, alice, bob, 9);
        DeploymentCheckLib.Transfer[] memory found = new DeploymentCheckLib.Transfer[](3);
        (found[0], found[1], found[2]) = (paid, outside, refunded);

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "transfers-none"),
            referencePoint,
            checked,
            _noTransfers()
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _transfers(paid), "transfers-one"),
            referencePoint,
            checked,
            _transfers(paid)
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _transfers(paid, refunded), "transfers-several"),
            referencePoint,
            checked,
            found
        );
    }

    function test_checkAt_readsTheBalancesOfEachTransfersParties() public {
        // The token is minted to bob between the points. Bob is no address the check names, nor one a view returns:
        // his balance is read, view and entry, because a transfer found names him.
        uint256 referencePoint = vm.snapshotState();
        CheckToken(token).mint(bob, 5);
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Transfer memory minted = DeploymentCheckLib.Transfer(token, address(0), bob, 5);
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](4);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::token",
            string.concat("balanceOf(", vm.toString(bob), ")"),
            uint256(5)
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::token",
            string.concat("balanceOf[", vm.toString(bob), "]"),
            uint256(5)
        );
        claims[2] = DeploymentCheckLib.becomes("GOLD::token", "totalSupply()", uint256(5));
        claims[3] = DeploymentCheckLib.becomes("GOLD::token", "totalSupply", uint256(5));

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), claims, _transfers(minted), "parties"),
            referencePoint,
            checked,
            _transfers(minted)
        );
    }

    function test_checkAt_anExpectedTransferNotFoundFails() public {
        // A transfer the check expects that the execution did not log fails, naming it.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Transfer memory paid = DeploymentCheckLib.Transfer(token, pool, MULTISIG, 3);
        DeploymentCheckLib.Transfer memory refunded = DeploymentCheckLib.Transfer(token, MULTISIG, bob, 2);

        _expectFailure(string.concat("expected, not transferred: ", _shown(refunded)));
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _transfers(paid, refunded), "transfer-missing"),
            referencePoint,
            checked,
            _transfers(paid)
        );
    }

    function test_checkAt_aRoleUpdateLoggedNotExpectedFails() public {
        // A role update a proxy under the prefix logged, which the check does not expect, fails, named.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.RoleUpdate[] memory found = new DeploymentCheckLib.RoleUpdate[](1);
        found[0] = DeploymentCheckLib.RoleUpdate(pool, alice, 3);

        _expectFailure(string.concat("roles updated, not expected: ", _shown(found[0])));
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "role-update-unexpected"),
            referencePoint,
            checked,
            found
        );
    }

    function test_checkAt_aRoleUpdateExpectedNotLoggedFails() public {
        // A role update the check expects, which no proxy logged, fails, named.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.PointCheck memory check = _pointCheck(
            _listing(true),
            _none(),
            _noTransfers(),
            "role-update-missing"
        );
        check.roleUpdates = new DeploymentCheckLib.RoleUpdate[](1);
        check.roleUpdates[0] = DeploymentCheckLib.RoleUpdate(pool, alice, 3);

        _expectFailure(string.concat("expected, roles not updated: ", _shown(check.roleUpdates[0])));
        CheckHarness(harness).checkAt(check, referencePoint, checked, new DeploymentCheckLib.RoleUpdate[](0));
    }

    function test_checkAt_expectedRoleUpdatesLoggedPass() public {
        // Two role updates expected, each logged once, pass: matched by contract, holder and roles, in any order. A
        // role update a contract outside the prefix logged is not the check's.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.PointCheck memory check = _pointCheck(
            _listing(true),
            _none(),
            _noTransfers(),
            "role-updates"
        );
        check.roleUpdates = new DeploymentCheckLib.RoleUpdate[](2);
        check.roleUpdates[0] = DeploymentCheckLib.RoleUpdate(pool, alice, 3);
        check.roleUpdates[1] = DeploymentCheckLib.RoleUpdate(pool, bob, 1);
        DeploymentCheckLib.RoleUpdate[] memory found = new DeploymentCheckLib.RoleUpdate[](3);
        found[0] = DeploymentCheckLib.RoleUpdate(outsideToken, alice, 7);
        found[1] = DeploymentCheckLib.RoleUpdate(pool, bob, 1);
        found[2] = DeploymentCheckLib.RoleUpdate(pool, alice, 3);

        CheckHarness(harness).checkAt(check, referencePoint, checked, found);
    }

    function test_checkAt_aTransferFoundNotExpectedFails() public {
        // One out of a proxy under the prefix, one into the multisig, one of a token under the prefix between outside
        // parties, and one expected once and found twice.
        uint256 referencePoint = vm.snapshotState();
        uint256 checked = vm.snapshotState();
        DeploymentCheckLib.Transfer memory fromThePool = DeploymentCheckLib.Transfer(token, pool, alice, 4);
        DeploymentCheckLib.Transfer memory toTheMultisig = DeploymentCheckLib.Transfer(outsideToken, bob, MULTISIG, 6);
        DeploymentCheckLib.Transfer memory ourTokenMinted = DeploymentCheckLib.Transfer(token, address(0), bob, 8);
        DeploymentCheckLib.Transfer[] memory found = new DeploymentCheckLib.Transfer[](3);
        (found[0], found[1], found[2]) = (fromThePool, toTheMultisig, ourTokenMinted);

        _expectFailure(
            string.concat(
                "transferred, not expected: ",
                _shown(fromThePool),
                "\ntransferred, not expected: ",
                _shown(toTheMultisig),
                "\ntransferred, not expected: ",
                _shown(ourTokenMinted)
            )
        );
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _noTransfers(), "transfer-unexpected"),
            referencePoint,
            checked,
            found
        );

        _expectFailure(string.concat("transferred, not expected: ", _shown(fromThePool)));
        CheckHarness(harness).checkAt(
            _pointCheck(_listing(true), _none(), _transfers(fromThePool), "transfer-twice"),
            referencePoint,
            checked,
            _transfers(fromThePool, fromThePool)
        );
    }
}
