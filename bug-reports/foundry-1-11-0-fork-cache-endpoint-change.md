> **Status.** Fixed on main, not yet released,
Filed as https://github.com/foundry-rs/foundry/issues/19831 on 2026-12-29,
and closed the same day by https://github.com/foundry-rs/foundry/pull/19844 (b6ef3459a).
Found on forge 1.11.0, which still has the bug. The text below is the body as filed.

### Component

Forge

### Have you ensured that all of these are up to date?

- [x] Foundry
- [x] Foundryup

### What version of Foundry are you on?

forge Version: 1.11.0, Commit SHA: a85487150c92bfc121bd8e574288c60373253c0c

### What version of Foundryup are you on?

2.0.0

### What command(s) is the bug in?

forge test, forge coverage

### Operating System

Linux

### Describe the bug

forge caches the state of a pinned fork block in one file per chain and block number. When the fork's endpoint URL
changes, forge ignores the file and then writes the new endpoint's state over it. Changing back finds the first
endpoint's state gone, and fetches it all again.

Any difference in the URL does it: another provider, another API key at the same provider, or `localhost` for
`127.0.0.1`. `forge test` and `forge coverage` share the files, so a change of endpoint in one drops the state the other
fetched. Nothing says so in the output of either. The only trace is a warning in the log, `non-matching block metadata`,
which `RUST_LOG=cache=warn` shows.

The cost is highest where a fork replays a block's transactions, as `vm.createFork(url, txHash)` does: their state is
read one request at a time. Two providers in turn, each refusing part of the requests with HTTP 429, made a suite of
ours look hung. With its state cached the suite takes 2 seconds. After the change of endpoint it did not finish in 100
seconds.

## Cause

#16131 and foundry-rs/foundry-core#157 gave a cached block an identity: its hash, and a hash of the endpoint's URL,
headers and JWT. That the endpoint is part of it is intended: #15897 asks that "cache provenance must include the
endpoint", and the test `exact_fork_identity_invalidates_cache_metadata` pins it.

The identity is written inside the file, and is not in the file's name:

- `create_backend` (`crates/evm/core/src/fork/multi.rs`) names the file by the block number alone:
  `fork.chain_cache_dir(..).map(|dir| dir.join(number.to_string()))`.
- `BlockchainDb::new_db` (`crates/fork-db/src/cache.rs`) loads that file, finds another `source_id`, and starts an empty
  cache at the same path. The next flush replaces the file.

So the caches of two endpoints are kept apart when they are read, but share one file, which holds the last one used.

The comment above `impl PartialEq for BlockchainDbMeta` still describes the earlier behavior: "ignore hosts to not
invalidate the cache when different endpoints are used, as it's commonly the case for http vs ws endpoints". `hosts` is
ignored, and `source_id`, compared in the same function, invalidates the cache for exactly that case.

## Minimal reproduction

One `anvil`, reached by two URLs, and a test that reads 100 slots at a pinned block. The cache is kept in the project
(`rpc_storage_caching.path`), so the reproduction leaves your own alone. forge's log counts the requests.

```bash
mkdir -p repro/src repro/test && cd repro

cat > foundry.toml <<'EOF'
[profile.default]
src = "src"
test = "test"

[profile.default.rpc_storage_caching]
chains = "all"
endpoints = "all"
path = "rpc-cache"

[rpc_endpoints]
node = "${NODE_URL}"
EOF

cat > test/Read.t.sol <<'EOF'
// SPDX-License-Identifier: MIT
pragma solidity ^0.8.20;

interface Vm {
    function createSelectFork(string calldata urlOrAlias, uint256 blockNumber) external returns (uint256);
    function load(address target, bytes32 slot) external view returns (bytes32);
}

Vm constant vm = Vm(address(uint160(uint256(keccak256("hevm cheat code")))));

contract Read {
    function testRead() public {
        vm.createSelectFork("node", 3);
        for (uint256 i = 0; i < 100; ++i) vm.load(address(0x1234), bytes32(i));
    }
}
EOF

anvil --port 18545 --chain-id 1 --silent &
sleep 2
cast rpc --rpc-url http://127.0.0.1:18545 anvil_setCode 0x0000000000000000000000000000000000001234 0x00
cast rpc --rpc-url http://127.0.0.1:18545 anvil_mine 0x5

for url in http://127.0.0.1:18545 http://127.0.0.1:18545 http://localhost:18545 http://localhost:18545 http://127.0.0.1:18545; do
    NODE_URL=$url RUST_LOG=alloy_rpc_client=trace,cache=warn forge test > run.log 2>&1
    echo "$url reads: $(grep -c '"method":"eth_getStorageAt"' run.log), dropped: $(grep -c 'non-matching block metadata' run.log), files: $(find rpc-cache -type f | wc -l)"
done
kill %1
```

| run | URL | storage reads | `non-matching block metadata` | cache files |
|---|---|---|---|---|
| 1 | `http://127.0.0.1:18545` | 101 | 0 | 1 |
| 2 | the same | 0 | 0 | 1 |
| 3 | `http://localhost:18545` | 101 | 1 | 1 |
| 4 | the same | 0 | 0 | 1 |
| 5 | `http://127.0.0.1:18545` | 101 | 1 | 1 |

The table is the same with `forge coverage` in place of `forge test` in runs 2 to 4.

Run 5 is the defect: the state run 1 fetched from that URL, at that block, was valid, and run 3 destroyed it.

## Expected

Run 5 makes no storage read. The state cached from an endpoint stays until `forge cache clean` removes it, whichever
endpoints are used in between.

## Suggested change

Give each endpoint its own file, as `anvil` does. `NodeConfig::block_cache_path_for_rpc` (`crates/anvil/src/config.rs`)
keeps a block's state in `<chain>/<block>/storage-<hash of the URL>.json`, and `forge cache ls` already counts the files
of such a folder (`Config::get_cached_block`, `crates/config/src/lib.rs`).

In `create_backend`, the path would be `<chain>/<block>/` and a name holding `source_id`. The identity check stays as it
is, and no state crosses from one endpoint to another. Two places need care: a file an earlier forge left at
`<chain>/<block>`, where the folder goes; and `previous_cache_file` (`crates/evm/core/src/fork/prefetch.rs`), which
looks at files alone.

Without that change, a line in the output would help: "the cached state of block N came from another endpoint; fetching
it again".
