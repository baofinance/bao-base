// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {ERC1967ProxyLeftUninitialized} from "@bao-test/mocks/ERC1967ProxyLeftUninitialized.sol";
import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {WellKnownAddress} from "@bao-script/deployment/FactoryDeployer.sol";
import {DeploymentCheckLib} from "@bao-script/snap/DeploymentCheckLib.sol";
import {DeploymentSnapLib} from "@bao-script/snap/DeploymentSnapLib.sol";

/// A pool a check reads: values its views and its storage both show, and one view that reverts when it is empty.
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

    function setOwner(address to) external {
        owner = to;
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

/// A token whose balances a check reads.
contract CheckToken {
    mapping(address => uint256) public balanceOf;
    uint256 public totalSupply;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
    }
}

/// Calls the library externally, the points snapshots of the test's state.
contract CheckHarness {
    Vm private constant _vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

    /// The check at two points, the execution having moved tokens between or updated the roles of `parties` and
    /// written `written`.
    function checkAt(
        DeploymentCheckLib.PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        address[] memory parties,
        DeploymentSnapLib.Slot[] memory written
    ) external {
        DeploymentCheckLib.Execution memory execution = DeploymentCheckLib.Execution(parties, written);
        DeploymentCheckLib.checkAt(check, referencePoint, checked, execution, _revertTo);
    }

    function _revertTo(uint256 point) internal {
        _vm.revertToState(point);
    }
}

contract DeploymentCheckLibTest is Test {
    string private constant FOLDERS = "tmp/check/at/";

    address private harness;
    address private poolImplementation;
    address private tokenImplementation;
    address private pauser;
    address private pool;
    address private token;
    address private alice = makeAddr("alice");
    address private bob = makeAddr("bob");

    function setUp() public {
        vm.roll(100);
        harness = address(new CheckHarness());
        poolImplementation = address(new CheckPool());
        tokenImplementation = address(new CheckToken());
        pauser = address(new HarborPauser_v1());
        pool = address(new ERC1967ProxyLeftUninitialized(poolImplementation));
        token = address(new ERC1967ProxyLeftUninitialized(tokenImplementation));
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

    /// The listing: the pool and the token under GOLD::, the pauser by a type the build lacks, as a pauser no longer
    /// in the source is listed, their views, and their storage.
    function _listing() private view returns (string memory listing) {
        listing = string.concat(
            _line("proxy\tGOLD::pool", vm.toString(pool)),
            _line("proxy\tGOLD::token", vm.toString(token)),
            _line(string.concat("implementation\t", vm.toString(poolImplementation)), "CheckPool"),
            _line(string.concat("implementation\t", vm.toString(tokenImplementation)), "CheckToken"),
            _line(string.concat("implementation\t", vm.toString(pauser)), "BaoPauser_v1"),
            "absent\tBaoPauser_v1\n"
        );
        listing = string.concat(
            listing,
            _view("CheckPool", "count()", "none\tuint"),
            _view("CheckPool", "stamp()", "none\tuint"),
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
            _listing(),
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

    /// The check of the proxies under GOLD:: by `listing`, its files in a folder of its own, `name`, each file written
    /// over a marker first, so what a test reads back is this run's.
    function _pointCheck(
        string memory listing,
        string memory name
    ) private returns (DeploymentCheckLib.PointCheck memory) {
        string memory folder = string.concat(FOLDERS, name);
        vm.createDir(folder, true);
        string[5] memory files = ["before.tsv", "after.tsv", "after-block.tsv", "names.tsv", "implementations.tsv"];
        for (uint256 i = 0; i < files.length; ++i) {
            vm.writeFile(string.concat(folder, "/", files[i]), "marker");
        }
        return DeploymentCheckLib.PointCheck(listing, "GOLD::", new address[](0), new WellKnownAddress[](0), folder);
    }

    /// The check at the two points, with no execution.
    function _check(DeploymentCheckLib.PointCheck memory check, uint256 referencePoint, uint256 checked) private {
        CheckHarness(harness).checkAt(
            check,
            referencePoint,
            checked,
            new address[](0),
            new DeploymentSnapLib.Slot[](0)
        );
    }

    /// The file `file` of the check named `name`.
    function _file(string memory name, string memory file) private view returns (string memory) {
        return vm.readFile(string.concat(FOLDERS, name, "/", file));
    }

    /// Whether `text` holds the line of `contractKey`, `label` and `value`.
    function _holds(
        string memory text,
        string memory contractKey,
        string memory label,
        string memory value
    ) private pure returns (bool) {
        return vm.contains(string.concat("\n", text), string.concat("\n", contractKey, "\t", label, "\t", value, "\n"));
    }

    // ── the readings ──────────────────────────────────────────────────────────────────────────────

    function test_checkAt_writesTheReadingsAtBothPoints() public {
        // The pool's count moves from 5 to 7: the readings at each point are written, a reading a line, the view and
        // the storage alike. Nothing judges the change: the reviewer's approved file does.
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(7);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_listing(), "files"), referencePoint, checked);

        string memory before = _file("files", "before.tsv");
        string memory afterwards = _file("files", "after.tsv");
        assertTrue(_holds(before, "GOLD::pool", "count()", "5"), "the view before");
        assertTrue(_holds(before, "GOLD::pool", "count", "5"), "the storage before");
        assertTrue(_holds(afterwards, "GOLD::pool", "count()", "7"), "the view after");
        assertTrue(_holds(afterwards, "GOLD::pool", "count", "7"), "the storage after");
        assertFalse(vm.contains(before, "marker"), "before.tsv written by this run");
        assertFalse(vm.contains(afterwards, "marker"), "after.tsv written by this run");
    }

    function test_checkAt_writesTheNamesTheCheckKnows() public {
        // Each address the check knows a name for is written beside the readings, a name and an address a line, for
        // the runner to propose; with none, the file is written empty.
        DeploymentCheckLib.PointCheck memory check = _pointCheck(_listing(), "names");
        check.named = new WellKnownAddress[](2);
        check.named[0] = WellKnownAddress({addr: address(0xA11CE), label: "alice"});
        check.named[1] = WellKnownAddress({addr: address(0xB0B), label: "bob"});
        DeploymentCheckLib.PointCheck memory one = _pointCheck(_listing(), "one-name");
        one.named = new WellKnownAddress[](1);
        one.named[0] = check.named[1];
        uint256 point = vm.snapshotState();

        _check(check, point, point);
        _check(one, point, point);
        _check(_pointCheck(_listing(), "no-names"), point, point);

        assertEq(
            _file("names", "names.tsv"),
            string.concat("alice\t", vm.toString(address(0xA11CE)), "\nbob\t", vm.toString(address(0xB0B)), "\n"),
            "each name and its address"
        );
        assertEq(_file("one-name", "names.tsv"), string.concat("bob\t", vm.toString(address(0xB0B)), "\n"), "one name");
        assertEq(_file("no-names", "names.tsv"), "", "no name");
    }

    function test_checkAt_readsAWrittenSlotNoLayoutNamesAtBothPoints() public {
        // A slot the execution wrote that no layout names is read at both points by its slot.
        bytes32 unnamed = bytes32(uint256(99));
        vm.store(pool, unnamed, bytes32(uint256(1)));
        uint256 referencePoint = vm.snapshotState();
        vm.store(pool, unnamed, bytes32(uint256(2)));
        uint256 checked = vm.snapshotState();
        DeploymentSnapLib.Slot[] memory written = new DeploymentSnapLib.Slot[](1);
        written[0] = DeploymentSnapLib.Slot(pool, unnamed);

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(), "written-slot"),
            referencePoint,
            checked,
            new address[](0),
            written
        );

        string memory label = string.concat("slot ", vm.toString(unnamed));
        string memory before = _file("written-slot", "before.tsv");
        string memory afterwards = _file("written-slot", "after.tsv");
        assertTrue(_holds(before, "GOLD::pool", label, vm.toString(bytes32(uint256(1)))), "before");
        assertTrue(_holds(afterwards, "GOLD::pool", label, vm.toString(bytes32(uint256(2)))), "after");
    }

    function test_checkAt_writesTheBlockChecked() public {
        // The block checked, its number and its time, is written beside the readings.
        uint256 referencePoint = vm.snapshotState();
        vm.roll(4321);
        vm.warp(8765);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_listing(), "block-checked"), referencePoint, checked);

        assertEq(_file("block-checked", "after-block.tsv"), "4321\t8765\n");
    }

    // ── a change of implementation ────────────────────────────────────────────────────────────────

    function test_checkAt_aProxyWhoseTypeChangesIsReadByBothLayouts() public {
        // The pool moves to its next version between the points. Its storage is read by both versions' layouts at
        // both points, so a field of one layout only, a renamed one and a moved one each read the same at both. Its
        // views are each version's own. The owner, which both layouts define alike, is read once.
        address next = address(new CheckPoolNext());
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).credit(alice, 3);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).upgradeTo(next);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_withTheNextVersion(next), "next-version"), referencePoint, checked);

        string memory before = _file("next-version", "before.tsv");
        string memory afterwards = _file("next-version", "after.tsv");
        string memory owner = string.concat("GOLD::pool\towner\t", vm.toString(alice), "\n");
        assertEq(vm.split(before, owner).length, 2, "the owner read once");
        assertTrue(_holds(before, "GOLD::pool", "count", "5"), "the count, by the version before");
        assertTrue(_holds(afterwards, "GOLD::pool", "count", "5"), "the count, read after too");
        assertTrue(_holds(before, "GOLD::pool", "total", "5"), "the total, by the next version, read before too");
        assertTrue(_holds(before, "GOLD::pool", "count()", "5"), "the version before's view");
        assertTrue(_holds(afterwards, "GOLD::pool", "total()", "5"), "the next version's view");
    }

    function test_checkAt_aWriteToAFieldOfTheNewLayoutIsReadAtBothPoints() public {
        // After the upgrade the next version sets its limit and credits alice in its own slot: each is read at both
        // points under the label its layout gives, the moved credits marked with their type.
        address next = address(new CheckPoolNext());
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).credit(alice, 3);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).upgradeTo(next);
        CheckPoolNext(pool).setLimit(9);
        CheckPoolNext(pool).credit(alice, 4);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_withTheNextVersion(next), "next-version-written"), referencePoint, checked);

        string memory before = _file("next-version-written", "before.tsv");
        string memory afterwards = _file("next-version-written", "after.tsv");
        string memory moved = string.concat("credits[", vm.toString(alice), "] (CheckPoolNext)");
        assertTrue(_holds(before, "GOLD::pool", "limit", "0"), "the limit before");
        assertTrue(_holds(afterwards, "GOLD::pool", "limit", "9"), "the limit after");
        assertTrue(_holds(before, "GOLD::pool", moved, "0"), "the moved credits before, under their type");
        assertTrue(_holds(afterwards, "GOLD::pool", moved, "4"), "the moved credits after, under their type");
    }

    function test_checkAt_aProxyOnATypeTheBuildLacksIsReadByTheOtherPointsLayout() public {
        // The pool goes onto a pauser the build lacks between the points, as GOLD's contracts did. At the point
        // checked it answers no view the listing names, and its storage is read by the layout of its type at the
        // reference.
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        vm.store(pool, ERC1967Utils.IMPLEMENTATION_SLOT, bytes32(uint256(uint160(pauser))));
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_listing(), "pauser"), referencePoint, checked);

        string memory afterwards = _file("pauser", "after.tsv");
        string memory implementation = string.concat(vm.toString(pauser), " (BaoPauser_v1)");
        assertTrue(_holds(afterwards, "GOLD::pool", "ERC-1967 implementation", implementation), "the pauser");
        assertTrue(_holds(afterwards, "GOLD::pool", "count", "5"), "the storage, by the reference's layout");
        assertFalse(vm.contains(afterwards, "GOLD::pool\tcount()"), "no view");
        assertTrue(_holds(_file("pauser", "before.tsv"), "GOLD::pool", "count()", "5"), "the view at the reference");
    }

    // ── the addresses read at, and where the check ends ───────────────────────────────────────────

    function test_checkAt_readsAtTheAddressesTheViewsReturnAtEitherPoint() public {
        // The pool's owner is alice at the reference and bob at the point checked, and each is credited between the
        // points: the entries of both are read at both points.
        CheckPool(pool).setOwner(alice);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setOwner(bob);
        CheckPool(pool).credit(alice, 3);
        CheckPool(pool).credit(bob, 2);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_listing(), "returned"), referencePoint, checked);

        string memory before = _file("returned", "before.tsv");
        string memory afterwards = _file("returned", "after.tsv");
        string memory atAlice = string.concat("credits[", vm.toString(alice), "]");
        string memory atBob = string.concat("credits[", vm.toString(bob), "]");
        assertTrue(_holds(before, "GOLD::pool", atBob, "0"), "bob's entry, returned after, read before");
        assertTrue(_holds(afterwards, "GOLD::pool", atBob, "2"), "bob's entry after");
        assertTrue(_holds(before, "GOLD::pool", atAlice, "0"), "alice's entry before");
        assertTrue(_holds(afterwards, "GOLD::pool", atAlice, "3"), "alice's entry, returned before, read after");
    }

    function test_checkAt_readsAtEachPartyOfTheExecution() public {
        // The token is minted to bob between the points. Bob is no address the check names, nor one a view returns:
        // his balance is read, view and entry, because he is a party of the execution.
        uint256 referencePoint = vm.snapshotState();
        CheckToken(token).mint(bob, 5);
        uint256 checked = vm.snapshotState();
        address[] memory parties = new address[](1);
        parties[0] = bob;

        CheckHarness(harness).checkAt(
            _pointCheck(_listing(), "parties"),
            referencePoint,
            checked,
            parties,
            new DeploymentSnapLib.Slot[](0)
        );

        string memory afterwards = _file("parties", "after.tsv");
        string memory atBob = vm.toString(bob);
        assertTrue(_holds(afterwards, "GOLD::token", string.concat("balanceOf(", atBob, ")"), "5"), "the view");
        assertTrue(_holds(afterwards, "GOLD::token", string.concat("balanceOf[", atBob, "]"), "5"), "the entry");
    }

    function test_checkAt_endsAtThePointChecked() public {
        // The reads move between the points: the caller continues at the point checked.
        CheckPool(pool).setCount(5);
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).setCount(7);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_listing(), "ends"), referencePoint, checked);

        assertEq(CheckPool(pool).count(), 7, "the point checked's count");
    }

    function test_checkAt_aProxyCreatedAfterTheReferenceIsReadOnlyAtThePointChecked() public {
        // A deploy creates a pool after the reference: it holds no code there, so it has no readings there, which the
        // runner shows as absent; at the point checked it is read as any other.
        uint256 referencePoint = vm.snapshotState();
        address created = address(new ERC1967ProxyLeftUninitialized(poolImplementation));
        CheckPool(created).setCount(9);
        uint256 checked = vm.snapshotState();
        string memory listing = string.concat(_listing(), _line("proxy\tGOLD::created", vm.toString(created)));

        _check(_pointCheck(listing, "created"), referencePoint, checked);

        assertFalse(vm.contains(_file("created", "before.tsv"), "GOLD::created"), "no reading before");
        assertTrue(_holds(_file("created", "after.tsv"), "GOLD::created", "count()", "9"), "the view after");
    }

    // ── the implementations' names ────────────────────────────────────────────────────────────────

    function test_checkAt_namesAnImplementationByTheKeysOfTheProxiesItReadsRunningIt() public {
        // Two pools under GOLD:: and one under SILVER:: run one implementation. The check names it by the keys of the
        // proxies it reads running it, with `*` in each field where they differ: the SILVER:: pool, which it does not
        // read, takes no part, so the name is CheckPool(GOLD::*::pool), not CheckPool(*::*::pool).
        address first = address(new ERC1967ProxyLeftUninitialized(poolImplementation));
        address second = address(new ERC1967ProxyLeftUninitialized(poolImplementation));
        address outside = address(new ERC1967ProxyLeftUninitialized(poolImplementation));
        string memory listing = string.concat(
            _line("proxy\tGOLD::a::pool", vm.toString(first)),
            _line("proxy\tGOLD::b::pool", vm.toString(second)),
            _line("proxy\tSILVER::a::pool", vm.toString(outside)),
            _line(string.concat("implementation\t", vm.toString(poolImplementation)), "CheckPool")
        );
        uint256 point = vm.snapshotState();

        _check(_pointCheck(listing, "shared"), point, point);

        assertEq(
            _file("shared", "implementations.tsv"),
            string.concat("CheckPool(GOLD::*::pool)\t", vm.toString(poolImplementation), "\n"),
            "the implementation, by the keys of the proxies under the prefix running it"
        );
    }

    function test_checkAt_namesTheImplementationsRunAtEitherPoint() public {
        // The pool moves to its next version between the points. The version it runs at the reference and the one it
        // runs at the point checked are each named by its key, the token's by the token's, a name and an address a
        // line, those run at the reference first.
        address next = address(new CheckPoolNext());
        uint256 referencePoint = vm.snapshotState();
        CheckPool(pool).upgradeTo(next);
        uint256 checked = vm.snapshotState();

        _check(_pointCheck(_withTheNextVersion(next), "upgraded"), referencePoint, checked);

        assertEq(
            _file("upgraded", "implementations.tsv"),
            string.concat(
                string.concat("CheckPool(GOLD::pool)\t", vm.toString(poolImplementation), "\n"),
                string.concat("CheckToken(GOLD::token)\t", vm.toString(tokenImplementation), "\n"),
                string.concat("CheckPoolNext(GOLD::pool)\t", vm.toString(next), "\n")
            ),
            "each implementation, by the key of the proxy running it at either point"
        );
    }
}
