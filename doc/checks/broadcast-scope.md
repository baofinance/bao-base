# broadcast-scope

No config object is created inside a `vm.startBroadcast()` region, or in the call after a `vm.broadcast()`. A config
object is created by `new Config...(...)`, or by a helper named `create...Config...(...)`.

## Why

A deploy script's config objects are inputs the script reads: nothing on chain refers to them. `vm.startBroadcast()`
records every contract the script creates until `vm.stopBroadcast()`, so a config created there is deployed as a real
transaction. A dry run's output does not show it: it shows only in the list of transactions broadcast.

## What a failure costs

A `--broadcast` run deploys each config, and spends gas on contracts only the script reads. One of harbor's deploys
created 17 config contracts this way, for 22M gas.

## The fix

Create the configs before `vm.startBroadcast()`, keep the values they give, and leave only the deployment calls inside
the broadcast.

## The line named

The creation.

## Exempting a line

Write a directive on the line above the creation, with the reason the contract belongs on chain:

```solidity
// bao-validate-disable-next-line broadcast-scope <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
