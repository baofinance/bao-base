# test-setenv

No test calls `vm.setEnv`. The tests are the files in `test/` and the `.t.sol` files in `script/`.

## Why

forge runs tests in parallel in one process, so `vm.setEnv` changes the variable for every test running at the time.

## What a failure costs

A test reads another test's value, and passes or fails by the order the tests run in.

## The fix

Read the variable through a `virtual` function, and override the function in the test.

## The line named

The call.

## Exempting a line

Write a directive on the line above the call, with the reason no other test can read the variable:

```solidity
// bao-validate-disable-next-line test-setenv <reason>
```

[validate-directives.md](validate-directives.md) gives the directive's forms.
