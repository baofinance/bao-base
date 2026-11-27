// SPDX-License-Identifier: MIT
pragma solidity >=0.8.28 <0.9.0;

import {Test} from "forge-std/Test.sol";
import {Vm} from "forge-std/Vm.sol";
import {IERC20} from "@openzeppelin/contracts/token/ERC20/IERC20.sol";
import {ERC1967Utils} from "@openzeppelin/contracts/proxy/ERC1967/ERC1967Utils.sol";
import {BaoForkTest} from "@bao-test/BaoForkTest.sol";
import {BaoForkBlocks} from "@bao-script/BaoForkBlocks.sol";
import {BaoERC1967Proxy} from "@bao/BaoERC1967Proxy.sol";
import {HarborPauser_v1} from "@bao/HarborPauser_v1.sol";
import {DeploymentSnapLib} from "@bao-test/snap/DeploymentSnapLib.sol";
import {DeploymentCheckLib} from "@bao-test/snap/DeploymentCheckLib.sol";

/// A pool a batch changes: values its views and its storage both show, one view that reverts when it is empty, and one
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

    function bump(uint256 by) external {
        count += by;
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

/// A one-shot implementation that empties the pool and pauses it: it declares none of the storage it writes.
contract CheckPoolEmptier {
    function emptyAndPause(address pauser) external {
        assembly ("memory-safe") {
            sstore(0, 0)
        }
        ERC1967Utils.upgradeToAndCall(pauser, "");
    }
}

/// A token that logs each transfer, and can be made to log a mint as one less than it is.
contract CheckToken {
    event Transfer(address indexed from, address indexed to, uint256 value);

    mapping(address => uint256) public balanceOf;
    uint256 public totalSupply;

    function mint(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
        emit Transfer(address(0), to, amount);
    }

    function transfer(address to, uint256 amount) external returns (bool) {
        balanceOf[msg.sender] -= amount;
        balanceOf[to] += amount;
        emit Transfer(msg.sender, to, amount);
        return true;
    }

    function mintMislogged(address to, uint256 amount) external {
        balanceOf[to] += amount;
        totalSupply += amount;
        emit Transfer(address(0), to, amount - 1);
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
    uint256 public historyReads;

    function setHistory(address proxy, address before, address afterwards, uint256 changedAt) external {
        _history[proxy] = Change(bytes32(uint256(uint160(before))), bytes32(uint256(uint160(afterwards))), changedAt);
    }

    function begin() external returns (uint256) {
        return DeploymentCheckLib.begin();
    }

    function transactions(string memory list) external pure returns (bytes32[] memory) {
        return DeploymentCheckLib.transactions(list);
    }

    function end(DeploymentCheckLib.Check memory check) external returns (Vm.Log[] memory) {
        return DeploymentCheckLib.end(check, _slotAt);
    }

    /// The check at two points, the points snapshots of the test's state.
    function checkAt(
        DeploymentCheckLib.PointCheck memory check,
        uint256 referencePoint,
        uint256 checked,
        DeploymentCheckLib.Transfer[] memory found
    ) external {
        DeploymentCheckLib.checkAt(check, referencePoint, checked, found, _revertTo, _slotAt);
    }

    function _revertTo(uint256 point) internal {
        _vm.revertToState(point);
    }

    function _slotAt(address proxy, uint256 blockNumber) internal returns (bytes32) {
        ++historyReads;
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
    address private emptier;
    address private pauser;
    address private pool;
    address private token;
    address private silver;
    address private outsideToken;
    address private alice = makeAddr("alice");
    address private bob = makeAddr("bob");
    address private carol = makeAddr("carol");
    address private dave = makeAddr("dave");

    function setUp() public {
        vm.roll(100);
        harness = address(new CheckHarness());
        poolImplementation = address(new CheckPool());
        tokenImplementation = address(new CheckToken());
        emptier = address(new CheckPoolEmptier());
        pauser = address(new HarborPauser_v1());
        pool = address(new BaoERC1967Proxy(poolImplementation, ""));
        token = address(new BaoERC1967Proxy(tokenImplementation, ""));
        silver = address(new BaoERC1967Proxy(poolImplementation, ""));
        outsideToken = address(new CheckToken());
    }

    // ── the listing, the check, and what it reports ───────────────────────────────────────────────

    function _line(string memory head, string memory rest) private pure returns (string memory) {
        return string.concat(head, "\t", rest, "\n");
    }

    function _proxies() private view returns (string memory) {
        string memory proxies = string.concat(
            _line("proxy\tGOLD::pool", vm.toString(pool)),
            _line("proxy\tGOLD::token", vm.toString(token)),
            _line("proxy\tSILVER::pool", vm.toString(silver))
        );
        return
            string.concat(
                proxies,
                _line(string.concat("implementation\t", vm.toString(poolImplementation)), "CheckPool"),
                _line(string.concat("implementation\t", vm.toString(tokenImplementation)), "CheckToken"),
                _line(string.concat("implementation\t", vm.toString(emptier)), "CheckPoolEmptier"),
                _line(string.concat("implementation\t", vm.toString(pauser)), "HarborPauser_v1")
            );
    }

    /// A `view` line, its selector from its signature; `rest` is its argument and its outputs.
    function _view(
        string memory contractType,
        string memory signature,
        string memory rest
    ) private pure returns (string memory) {
        string memory head = string.concat("view\t", contractType, "\t", signature);
        bytes4 selector = bytes4(keccak256(bytes(signature)));
        return _line(string.concat(head, "\t", vm.toString(abi.encodePacked(selector))), rest);
    }

    function _views() private pure returns (string memory views) {
        views = _view("CheckPool", "count()", "none\tuint");
        views = string.concat(views, _view("CheckPool", "stamp()", "none\tuint"));
        views = string.concat(views, _view("CheckPool", "owner()", "none\taddress"));
        views = string.concat(views, _view("CheckPool", "open()", "none\tbool"));
        views = string.concat(views, _view("CheckPool", "credits(address)", "address\tuint"));
        views = string.concat(views, _view("CheckPool", "fails()", "none\tuint"));
        views = string.concat(views, _view("CheckToken", "balanceOf(address)", "address\tuint"));
        views = string.concat(views, _view("CheckToken", "totalSupply()", "none\tuint"));
    }

    function _storage() private pure returns (string memory lines) {
        lines = _line(string.concat("storage\tCheckPool\tcount\t", vm.toString(bytes32(0))), "0\t32\tuint");
        lines = string.concat(
            lines,
            _line(string.concat("storage\tCheckPool\tstamp\t", vm.toString(bytes32(uint256(1)))), "0\t32\tuint")
        );
        lines = string.concat(
            lines,
            _line(string.concat("storage\tCheckPool\towner\t", vm.toString(bytes32(uint256(2)))), "0\t20\taddress")
        );
        lines = string.concat(
            lines,
            _line(string.concat("storage\tCheckPool\topen\t", vm.toString(bytes32(uint256(2)))), "20\t1\tbool")
        );
        lines = string.concat(
            lines,
            _line(
                string.concat("entry\tCheckPool\tcredits[{}]\t", vm.toString(bytes32(uint256(3)))),
                "address\t0\t0\t32\tuint"
            )
        );
        lines = string.concat(
            lines,
            _line(
                string.concat("entry\tCheckToken\tbalanceOf[{}]\t", vm.toString(bytes32(0))),
                "address\t0\t0\t32\tuint"
            )
        );
        lines = string.concat(
            lines,
            _line(string.concat("storage\tCheckToken\ttotalSupply\t", vm.toString(bytes32(uint256(1)))), "0\t32\tuint")
        );
    }

    function _check(
        uint256 before,
        DeploymentCheckLib.Claim[] memory claims,
        string memory folder
    ) private view returns (DeploymentCheckLib.Check memory) {
        return
            DeploymentCheckLib.Check(
                before,
                string.concat(_proxies(), _views(), _storage()),
                "GOLD::",
                new address[](0),
                new DeploymentSnapLib.Implementation[](0),
                claims,
                string.concat("tmp/check/", folder)
            );
    }

    function _claims(DeploymentCheckLib.Claim memory a) private pure returns (DeploymentCheckLib.Claim[] memory c) {
        c = new DeploymentCheckLib.Claim[](1);
        c[0] = a;
    }

    function _claims(
        DeploymentCheckLib.Claim memory a,
        DeploymentCheckLib.Claim memory b,
        DeploymentCheckLib.Claim memory d
    ) private pure returns (DeploymentCheckLib.Claim[] memory c) {
        c = new DeploymentCheckLib.Claim[](3);
        (c[0], c[1], c[2]) = (a, b, d);
    }

    function _none() private pure returns (DeploymentCheckLib.Claim[] memory) {
        return new DeploymentCheckLib.Claim[](0);
    }

    /// The pool's changes are claimed as changing for a stated reason.
    function _poolChanges() private pure returns (DeploymentCheckLib.Claim memory) {
        return DeploymentCheckLib.changes("GOLD::pool", "*", REASON);
    }

    function _expectFailure(string memory report) private {
        vm.expectRevert(abi.encodeWithSelector(DeploymentCheckLib.ClaimsFailed.selector, report));
    }

    function _reverted(uint256 stamp) private pure returns (string memory) {
        return string.concat("reverted ", vm.toString(abi.encodeWithSelector(CheckPool.Empty.selector, stamp)));
    }

    function _named(address implementation, string memory contractType) private pure returns (string memory) {
        return string.concat(vm.toString(implementation), " (", contractType, ")");
    }

    /// The label of an address view at `key`.
    function _called(string memory name, address key) private pure returns (string memory) {
        return string.concat(name, "(", vm.toString(key), ")");
    }

    /// The label of a mapping's entry at `key`.
    function _entryOf(string memory name, address key) private pure returns (string memory) {
        return string.concat(name, "[", vm.toString(key), "]");
    }

    // ── what fails ────────────────────────────────────────────────────────────────────────────────

    function test_aChangeNoClaimCoversFails() public {
        // The storage value nothing claims is listed. The views that read it may differ unclaimed.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);
        DeploymentCheckLib.Check memory check = _check(before, _none(), "unclaimed");

        _expectFailure("unclaimed: GOLD::pool\tcount\t0 -> 5");
        CheckHarness(harness).end(check);
    }

    function test_aClaimThatClaimsNothingFails() public {
        // A claim of a change the batch did not make fails: here the batch changes nothing.
        uint256 before = CheckHarness(harness).begin();
        DeploymentCheckLib.Check memory check = _check(
            before,
            _claims(DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(5))),
            "claimed-nothing"
        );

        _expectFailure("claimed nothing: GOLD::pool\tcount()");
        CheckHarness(harness).end(check);
    }

    // ── what claims say ───────────────────────────────────────────────────────────────────────────

    function test_becomesChecksTheValue() public {
        // Each typed form of `becomes` states the value as the read writes it: a number, an address, a bool, and the
        // text itself. A value the change does not end with fails, naming both.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        CheckPool(pool).setOpen(true);
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](7);
        claims[0] = DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(5));
        claims[1] = DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(5));
        claims[2] = DeploymentCheckLib.becomes("GOLD::pool", "fails()", "5");
        claims[3] = DeploymentCheckLib.becomes("GOLD::pool", "owner()", alice);
        claims[4] = DeploymentCheckLib.becomes("GOLD::pool", "owner", alice);
        claims[5] = DeploymentCheckLib.becomes("GOLD::pool", "open()", true);
        claims[6] = DeploymentCheckLib.becomes("GOLD::pool", "open", true);
        CheckHarness(harness).end(_check(before, claims, "becomes"));

        before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(6);
        claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(7)),
            DeploymentCheckLib.changes("GOLD::pool", "count", REASON),
            DeploymentCheckLib.changes("GOLD::pool", "fails()", REASON)
        );
        DeploymentCheckLib.Check memory check = _check(before, claims, "becomes-wrong");

        _expectFailure("wrong: GOLD::pool\tcount(): expected 7, found 5 -> 6");
        CheckHarness(harness).end(check);
    }

    function test_becomesTheBlockTime() public {
        // A value the batch sets to the time of its block.
        vm.warp(1_700_000_000);
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).touch();
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp()"),
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp"),
            DeploymentCheckLib.reverts(
                "GOLD::pool",
                "fails()",
                abi.encodeWithSelector(CheckPool.Empty.selector, 1_700_000_000)
            )
        );

        CheckHarness(harness).end(_check(before, claims, "block-time"));
    }

    function test_increasesBy() public {
        // A value that goes up by a stated amount; another amount fails.
        CheckPool(pool).setCount(3);
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).bump(2);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.increasesBy("GOLD::pool", "count()", 2),
            DeploymentCheckLib.increasesBy("GOLD::pool", "count", 2),
            DeploymentCheckLib.increasesBy("GOLD::pool", "fails()", 2)
        );
        CheckHarness(harness).end(_check(before, claims, "increases"));

        before = CheckHarness(harness).begin();
        CheckPool(pool).bump(2);
        claims = _claims(
            DeploymentCheckLib.increasesBy("GOLD::pool", "count()", 3),
            DeploymentCheckLib.increasesBy("GOLD::pool", "count", 2),
            DeploymentCheckLib.increasesBy("GOLD::pool", "fails()", 2)
        );
        DeploymentCheckLib.Check memory check = _check(before, claims, "increases-wrong");

        _expectFailure("wrong: GOLD::pool\tcount(): expected an increase by 3, found 5 -> 7");
        CheckHarness(harness).end(check);
    }

    function test_revertsChecksTheWholeRevertData() public {
        // A view that reverts after the batch, with its error and its argument; the same error with another argument
        // fails.
        vm.warp(1_000);
        CheckPool(pool).touch();
        CheckPool(pool).setCount(5);
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(0);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.reverts(
                "GOLD::pool",
                "fails()",
                abi.encodeWithSelector(CheckPool.Empty.selector, 1_000)
            ),
            DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(0)),
            DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(0))
        );
        CheckHarness(harness).end(_check(before, claims, "reverts"));

        vm.warp(2_000);
        before = CheckHarness(harness).begin();
        CheckPool(pool).touch();
        claims = _claims(
            DeploymentCheckLib.reverts(
                "GOLD::pool",
                "fails()",
                abi.encodeWithSelector(CheckPool.Empty.selector, 1_000)
            ),
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp()"),
            DeploymentCheckLib.becomesTheBlockTime("GOLD::pool", "stamp")
        );
        DeploymentCheckLib.Check memory check = _check(before, claims, "reverts-wrong");

        _expectFailure(
            string.concat(
                "wrong: GOLD::pool\tfails(): expected ",
                _reverted(1_000),
                ", found ",
                _reverted(1_000),
                " -> ",
                _reverted(2_000)
            )
        );
        CheckHarness(harness).end(check);
    }

    function test_changesTakesAReason() public {
        // A change whose value is not stated, with the reason it changes.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);

        CheckHarness(harness).end(_check(before, _claims(_poolChanges()), "changes"));
    }

    function test_aPatternClaimsEveryChangeItMatches() public {
        // `*` in the contract key and the label: a claim matching two changes, three matching one each, and one
        // matching none, which fails.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);
        CheckPool(pool).setOwner(alice);
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](5);
        claims[0] = DeploymentCheckLib.changes("GOLD::*", "count*", REASON);
        claims[1] = DeploymentCheckLib.changes("*::pool", "owner()", REASON);
        claims[2] = DeploymentCheckLib.changes("*", "fails()", REASON);
        claims[3] = DeploymentCheckLib.changes("GOLD::pool", "owner", REASON);
        claims[4] = DeploymentCheckLib.changes("GOLD::token", "*", REASON);
        DeploymentCheckLib.Check memory check = _check(before, claims, "patterns");

        _expectFailure("claimed nothing: GOLD::token\t*");
        CheckHarness(harness).end(check);
    }

    // ── what changes ──────────────────────────────────────────────────────────────────────────────

    function test_aReadingThatAppearsOrGoesIsAChange() public {
        // A proxy the batch pauses gains a reading of its implementation before the pause; one it unpauses loses it.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).upgradeTo(pauser);
        string memory pausedByTheBatch = string.concat(
            _named(poolImplementation, "CheckPool"),
            ", paused by the batch"
        );
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](2);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation",
            _named(pauser, "HarborPauser_v1")
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation before the pause",
            pausedByTheBatch
        );
        CheckHarness(harness).end(_check(before, claims, "appears"));

        CheckHarness(harness).setHistory(pool, poolImplementation, pauser, block.number);
        vm.roll(block.number + 10);
        before = CheckHarness(harness).begin();
        vm.startPrank(MULTISIG);
        HarborPauser_v1(pool).upgradeToAndCall(poolImplementation, "");
        vm.stopPrank();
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

        CheckHarness(harness).end(_check(before, claims, "goes"));
    }

    function test_storageChangesComeFromTheDiffForEveryListedProxy() public {
        // A proxy outside the prefix has no views read, but its storage changes are the batch's and are claimed.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(silver).setCount(4);

        CheckHarness(harness).end(
            _check(before, _claims(DeploymentCheckLib.becomes("SILVER::pool", "count", uint256(4))), "every-proxy")
        );
    }

    function test_aProxyTheBatchPausedIsReadOnItsImplementationBeforeThePause() public {
        // The batch's own write gives the implementation before the pause: its views answer as before, and the slot's
        // history is not read.
        CheckPool(pool).setCount(5);
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).upgradeTo(pauser);
        string memory pausedByTheBatch = string.concat(
            _named(poolImplementation, "CheckPool"),
            ", paused by the batch"
        );
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](2);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation",
            _named(pauser, "HarborPauser_v1")
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation before the pause",
            pausedByTheBatch
        );

        CheckHarness(harness).end(_check(before, claims, "paused-by-the-batch"));

        assertEq(CheckHarness(harness).historyReads(), 0);
    }

    function test_aProxyPausedThroughAnotherImplementationIsReadAsBeforeTheBatch() public {
        // The batch runs the pool on a one-shot implementation that declares none of the storage it writes, which
        // empties it and pauses it. After the batch the pool is read as it was before, so the two reads compare the
        // same views, and the emptying's write is named by the pool's own layout.
        CheckPool(pool).setCount(5);
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).upgradeTo(emptier);
        CheckPoolEmptier(pool).emptyAndPause(pauser);
        string memory pausedByTheBatch = string.concat(
            _named(poolImplementation, "CheckPool"),
            ", paused by the batch"
        );
        DeploymentCheckLib.Claim[] memory claims = new DeploymentCheckLib.Claim[](5);
        claims[0] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation",
            _named(pauser, "HarborPauser_v1")
        );
        claims[1] = DeploymentCheckLib.becomes(
            "GOLD::pool",
            "ERC-1967 implementation before the pause",
            pausedByTheBatch
        );
        claims[2] = DeploymentCheckLib.becomes("GOLD::pool", "count()", uint256(0));
        claims[3] = DeploymentCheckLib.becomes("GOLD::pool", "count", uint256(0));
        claims[4] = DeploymentCheckLib.reverts(
            "GOLD::pool",
            "fails()",
            abi.encodeWithSelector(CheckPool.Empty.selector, 0)
        );

        CheckHarness(harness).end(_check(before, claims, "paused-through-an-emptier"));

        assertEq(CheckHarness(harness).historyReads(), 0);
    }

    function test_readsViewsAtTheAddressesTheBatchWroteAndPaid() public {
        // An address the batch wrote an entry for, and one it paid, are read at by the address views, before and
        // after: neither is known otherwise.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).credit(carol, 3);
        CheckToken(token).mint(dave, 1);
        DeploymentCheckLib.Claim[] memory claims = _claims(
            DeploymentCheckLib.becomes("GOLD::pool", _called("credits", carol), uint256(3)),
            DeploymentCheckLib.becomes("GOLD::pool", _entryOf("credits", carol), uint256(3)),
            DeploymentCheckLib.becomes("GOLD::token", _called("balanceOf", dave), uint256(1))
        );

        CheckHarness(harness).end(_check(before, claims, "known"));
    }

    function test_endsAtTheStateAfterTheBatch() public {
        // The reads revert the fork to before the batch and back: the caller continues after the batch.
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);

        CheckHarness(harness).end(_check(before, _claims(_poolChanges()), "ends-after"));

        assertEq(CheckPool(pool).count(), 5);
    }

    // ── the transfer rule ─────────────────────────────────────────────────────────────────────────

    function test_transfersClaimTheBalancesAndSupplyTheyExplain() public {
        // A mint and a transfer: the parties' balances and the supply, in views and in storage, move by exactly the
        // logs, so the rule claims them all. The check gives the batch's logs back.
        uint256 before = CheckHarness(harness).begin();
        CheckToken(token).mint(alice, 10);
        vm.startPrank(alice);
        CheckToken(token).transfer(bob, 4);
        vm.stopPrank();

        Vm.Log[] memory logs = CheckHarness(harness).end(_check(before, _none(), "transfers"));

        assertEq(logs.length, 2);
    }

    function test_aTokenThatMovesOtherThanItsTransfersFails() public {
        // A mint logged as one less than it is: the supply and the balance moved by 10, the logs say 9.
        uint256 before = CheckHarness(harness).begin();
        CheckToken(token).mintMislogged(alice, 10);
        DeploymentCheckLib.Check memory check = _check(before, _none(), "mislogged");

        string memory head = string.concat("transfers: ", vm.toString(token));
        _expectFailure(
            string.concat(
                string.concat(head, " totalSupply() moved by 10, its transfers by 9\n"),
                string.concat(head, " ", _called("balanceOf", alice), " moved by 10, its transfers by 9")
            )
        );
        CheckHarness(harness).end(check);
    }

    function test_aTokenOutsideTheListingIsCheckedThroughItsViews() public {
        // A token no proxy of the listing is: its storage is not claimed, but its views must move by its logs.
        uint256 before = CheckHarness(harness).begin();
        CheckToken(outsideToken).mint(bob, 3);
        CheckHarness(harness).end(_check(before, _none(), "outside-token"));

        before = CheckHarness(harness).begin();
        CheckToken(outsideToken).mintMislogged(alice, 10);
        DeploymentCheckLib.Check memory check = _check(before, _none(), "outside-token-mislogged");

        string memory head = string.concat("transfers: ", vm.toString(outsideToken));
        _expectFailure(
            string.concat(
                string.concat(head, " totalSupply() moved by 10, its transfers by 9\n"),
                string.concat(head, " ", _called("balanceOf", alice), " moved by 10, its transfers by 9")
            )
        );
        CheckHarness(harness).end(check);
    }

    // ── the batch's transactions, as run-verify gives them ────────────────────────────────────────

    function test_transactionsAreReadFromACommaSeparatedList() public view {
        // None, one, and two in the order listed; the names the runner gives them under are its.
        bytes32 first = keccak256("first");
        bytes32 second = keccak256("second");
        assertEq(CheckHarness(harness).transactions("").length, 0);
        bytes32[] memory one = CheckHarness(harness).transactions(vm.toString(first));
        assertEq(one.length, 1);
        assertEq(one[0], first);
        bytes32[] memory two = CheckHarness(harness).transactions(
            string.concat(vm.toString(first), ",", vm.toString(second))
        );
        assertEq(two.length, 2);
        assertEq(two[0], first);
        assertEq(two[1], second);
        assertEq(DeploymentCheckLib.LISTING, "BAO_CHECK_LISTING");
        assertEq(DeploymentCheckLib.FOLDER, "BAO_CHECK_FOLDER");
        assertEq(DeploymentCheckLib.TRANSACTIONS, "_TRANSACTIONS");
    }

    function test_anEntryNotA32ByteHashStopsTheList() public {
        // Too short, a character not hex, no `0x`, and an empty entry between two hashes.
        string memory hash = vm.toString(keccak256("first"));
        string[4] memory wrong = [
            "0x1234",
            "0xg111111111111111111111111111111111111111111111111111111111111111",
            vm.replace(hash, "0x", "00"),
            ""
        ];
        for (uint256 i = 0; i < wrong.length; ++i) {
            string memory list = string.concat(hash, ",", wrong[i]);
            vm.expectRevert(abi.encodeWithSelector(DeploymentCheckLib.NotATransactionHash.selector, wrong[i]));
            CheckHarness(harness).transactions(list);
        }
    }

    // ── the files ─────────────────────────────────────────────────────────────────────────────────

    function test_writesTheReadsTheChangesAndTheOutsideWrites() public {
        // The reads before and after, the changes with what claims each, and the writes outside the listing, each a
        // line; each file first holds a marker this run must replace.
        string memory folder = "tmp/check/files";
        string[4] memory files = ["before.tsv", "after.tsv", "changes.tsv", "outside.tsv"];
        vm.createDir(folder, true);
        for (uint256 i = 0; i < files.length; ++i) {
            vm.writeFile(string.concat(folder, "/", files[i]), "marker\n");
        }
        uint256 before = CheckHarness(harness).begin();
        CheckPool(pool).setCount(5);
        CheckToken(outsideToken).mint(bob, 1);

        CheckHarness(harness).end(_check(before, _claims(_poolChanges()), "files"));

        string memory reasoned = string.concat("changes: ", REASON);
        assertTrue(vm.contains(vm.readFile(string.concat(folder, "/before.tsv")), "GOLD::pool\tcount()\t0\n"));
        assertTrue(vm.contains(vm.readFile(string.concat(folder, "/after.tsv")), "GOLD::pool\tcount()\t5\n"));
        string memory changed = vm.readFile(string.concat(folder, "/changes.tsv"));
        assertTrue(vm.contains(changed, string.concat("GOLD::pool\tcount()\t0\t5\t", reasoned, "\n")));
        assertTrue(vm.contains(changed, string.concat("GOLD::pool\tcount\t0\t5\t", reasoned, "\n")));
        string memory supplyWrite = string.concat(
            vm.toString(outsideToken),
            "\t",
            vm.toString(bytes32(uint256(1))),
            "\t",
            vm.toString(bytes32(0)),
            "\t",
            vm.toString(bytes32(uint256(1)))
        );
        assertTrue(vm.contains(vm.readFile(string.concat(folder, "/outside.tsv")), supplyWrite));
        for (uint256 i = 0; i < files.length; ++i) {
            assertFalse(vm.contains(vm.readFile(string.concat(folder, "/", files[i])), "marker"));
        }
    }
}

/// The check at two points, each read and nothing executed: the readings of the proxies under the prefix, views and
/// storage, compared between a reference point and the point checked, every change claimed; and the transfers found,
/// each into or out of a proxy under the prefix or an account, expected. The points are snapshots of the test's state.
contract DeploymentCheckLibAtTwoPointsTest is Test {
    address private constant MULTISIG = 0x9bABfC1A1952a6ed2caC1922BFfE80c0506364a2;
    string private constant REASON = "the batch resets it";

    address private harness;
    address private poolImplementation;
    address private tokenImplementation;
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

    /// The listing: the pool and the token under GOLD::, their views (the pool's `stamp()` only when `withStamp`), and
    /// their storage.
    function _listing(bool withStamp) private view returns (string memory listing) {
        listing = string.concat(
            _line("proxy\tGOLD::pool", vm.toString(pool)),
            _line("proxy\tGOLD::token", vm.toString(token)),
            _line(string.concat("implementation\t", vm.toString(poolImplementation)), "CheckPool"),
            _line(string.concat("implementation\t", vm.toString(tokenImplementation)), "CheckToken")
        );
        listing = string.concat(listing, _view("CheckPool", "count()", "none\tuint"));
        if (withStamp) {
            listing = string.concat(listing, _view("CheckPool", "stamp()", "none\tuint"));
        }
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
            _line(
                string.concat("entry\tCheckToken\tbalanceOf[{}]\t", vm.toString(bytes32(0))),
                "address\t0\t0\t32\tuint"
            ),
            _line(string.concat("storage\tCheckToken\ttotalSupply\t", vm.toString(bytes32(uint256(1)))), "0\t32\tuint")
        );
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
                string.concat("tmp/check/at/", folder)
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

/// A batch where it ran: two mined USDT transfers by one sender, the second spending from what the first left,
/// replayed in turn on a fork made at the first.
contract DeploymentCheckLibReplayTest is BaoForkTest, BaoForkBlocks {
    bytes32 private constant FIRST = USDT_TRANSFERS;
    bytes32 private constant SECOND = 0x56789792fc43c17027bd7d9bf2a4a4d5cc7f8290a36bcdd84f82ba2e8cee395b;
    address private constant USDT = 0xdAC17F958D2ee523a2206206994597C13D831ec7;
    address private constant SENDER = 0x46a87250486D95402EE3881FF660b3A11e5F2089;
    address private constant FIRST_RECIPIENT = 0x36E57be043A9DC8a765b7bF55885229F4a28D6fE;
    address private constant SECOND_RECIPIENT = 0x600377b617a82FC6A4b6f2d2199882e5Bd975037;
    uint256 private constant FIRST_AMOUNT = 1_400_000_000;
    uint256 private constant SECOND_AMOUNT = 3_000_000_000;

    function test_replayAppliesEachMinedTransactionInTurn() public {
        // Each transfer as the chain ran it, in order: its log, and the balances it moved.
        createSelectForkAtTransaction("mainnet", FIRST);
        uint256 sender = IERC20(USDT).balanceOf(SENDER);
        uint256 first = IERC20(USDT).balanceOf(FIRST_RECIPIENT);
        uint256 second = IERC20(USDT).balanceOf(SECOND_RECIPIENT);
        bytes32[] memory batch = new bytes32[](2);
        (batch[0], batch[1]) = (FIRST, SECOND);
        vm.recordLogs();

        DeploymentCheckLib.replay(batch);

        Vm.Log[] memory logs = vm.getRecordedLogs();
        assertEq(logs.length, 2);
        address[2] memory recipients = [FIRST_RECIPIENT, SECOND_RECIPIENT];
        uint256[2] memory amounts = [FIRST_AMOUNT, SECOND_AMOUNT];
        for (uint256 i = 0; i < logs.length; ++i) {
            assertEq(logs[i].emitter, USDT);
            assertEq(logs[i].topics[0], DeploymentCheckLib.TRANSFER);
            assertEq(logs[i].topics[1], bytes32(uint256(uint160(SENDER))));
            assertEq(logs[i].topics[2], bytes32(uint256(uint160(recipients[i]))));
            assertEq(abi.decode(logs[i].data, (uint256)), amounts[i]);
        }
        assertEq(IERC20(USDT).balanceOf(SENDER), sender - FIRST_AMOUNT - SECOND_AMOUNT);
        assertEq(IERC20(USDT).balanceOf(FIRST_RECIPIENT), first + FIRST_AMOUNT);
        assertEq(IERC20(USDT).balanceOf(SECOND_RECIPIENT), second + SECOND_AMOUNT);
    }
}
