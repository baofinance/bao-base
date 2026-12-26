import textwrap

from bao_base import extract_gas


def sample_table_basic() -> str:
    """Standard gas table with simple function names."""
    return textwrap.dedent(
        """\
        | src/minter/Minter_v3.sol:Minter_v3 Contract |                 |        |        |        |         |
        | Function Name                                | Min             | Avg    | Median | Max    | # Calls |
        | mintPeggedToken                               | 50000           | 60000  | 55000  | 80000  | 100     |
        | collateralRatio                               | 1000            | 1200   | 1100   | 1500   | 50      |"""
    )


def sample_table_with_digits() -> str:
    """Gas table with function names containing digits (e.g. pack64, unpack64)."""
    return textwrap.dedent(
        """\
        | src/minter/library/StringPacking_v1.sol:StringPacking_v1 Contract |                 |       |        |       |         |
        | Deployment Cost                                                   | Deployment Size |       |        |       |         |
        | 243910                                                            | 1270            |       |        |       |         |
        | Function Name                                                     | Min             | Avg   | Median | Max   | # Calls |
        | pack64                                                            | 597             | 849   | 842    | 937   | 805     |
        | unpack64                                                          | 13657           | 14819 | 15382  | 15796 | 7       |"""
    )


def sample_table_with_overloads() -> str:
    """Gas table with overloaded functions showing full signatures."""
    return textwrap.dedent(
        """\
        | src/minter/Minter_v3.sol:Minter_v3 Contract |                 |        |        |        |         |
        | Function Name                                | Min             | Avg    | Median | Max    | # Calls |
        | mintPeggedToken(uint256,address,uint256)      | 15334           | 92592  | 95155  | 191101 | 25271   |
        | mintPeggedToken(uint256,address,uint256,uint256) | 36904        | 119840 | 125106 | 125114 | 67      |
        | mintPeggedTokenDryRun(uint256)                | 28000           | 30000  | 29000  | 35000  | 100     |
        | mintPeggedTokenDryRun(uint256,uint256)        | 30000           | 32000  | 31000  | 37000  | 50      |"""
    )


def sample_table_with_dollar() -> str:
    """Gas table with function names containing $ (valid Solidity identifier)."""
    return textwrap.dedent(
        """\
        | src/test/Mock.sol:Mock Contract |                 |       |        |       |         |
        | Function Name                   | Min             | Avg   | Median | Max   | # Calls |
        | $special                        | 100             | 200   | 150    | 300   | 10      |
        | _internal                       | 500             | 600   | 550    | 700   | 20      |"""
    )


def sample_table_excluded_path() -> str:
    """Gas table from an excluded path (test file)."""
    return textwrap.dedent(
        """\
        | test/SomeTest.t.sol:SomeTest Contract |                 |       |        |       |         |
        | Function Name                         | Min             | Avg   | Median | Max   | # Calls |
        | setUp                                 | 1000            | 1000  | 1000   | 1000  | 1       |"""
    )


def test_basic_table():
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_basic())
    assert result is not None
    df, path = result
    assert path == "src/minter/Minter_v3.sol:Minter_v3"
    assert len(df) == 2
    assert "mintPeggedToken" in df["function name"].values
    assert "collateralRatio" in df["function name"].values


def test_function_names_with_digits():
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_with_digits())
    assert result is not None
    df, path = result
    assert "StringPacking_v1" in path
    assert len(df) == 2
    assert "pack64" in df["function name"].values
    assert "unpack64" in df["function name"].values


def test_function_names_with_dollar_and_underscore():
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_with_dollar())
    assert result is not None
    df, _ = result
    assert len(df) == 2
    assert "$special" in df["function name"].values
    assert "_internal" in df["function name"].values


def test_excluded_path_returns_none():
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_excluded_path())
    assert result is None


def sample_table_of(file: str, contract: str) -> str:
    """Gas table of one function, `deposit`, for the contract of a file."""
    return textwrap.dedent(
        f"""\
        | {file}:{contract} Contract |                 |        |        |        |         |
        | Function Name | Min             | Avg    | Median | Max    | # Calls |
        | deposit       | 100000          | 200000 | 150000 | 462711 | 12      |"""
    )


def test_a_contract_under_script_is_left_out():
    """A contract under script/ runs in a script or in a test, where no gas is paid: its table is left out."""
    table = sample_table_of(
        "script/config/markets/ConfigMarket_BTC_fxUSD_mainnet.sol", "ConfigMarket_BTC_fxUSD_mainnet"
    )
    assert extract_gas.toNamedDataFrame(table) is None


def test_a_mock_is_kept_under_its_own_name():
    """forge files a call under the contract that was deployed. The calls the tests make to a mock derived from a
    contract of src/ are in the mock's table, so that table is kept, under the mock's name."""
    result = extract_gas.toNamedDataFrame(sample_table_of("test/mocks/MockStabilityPool.sol", "MockStabilityPool"))
    assert result is not None
    df, path = result
    assert path == "test/mocks/MockStabilityPool.sol:MockStabilityPool"
    assert list(df["function name"]) == ["deposit"]
    assert list(df["max"]) == [462711]


def test_overloaded_function_signatures():
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_with_overloads())
    assert result is not None
    df, path = result
    assert "Minter_v3" in path
    assert len(df) == 4
    assert "mintPeggedToken(uint256,address,uint256)" in df["function name"].values
    assert "mintPeggedToken(uint256,address,uint256,uint256)" in df["function name"].values
    assert "mintPeggedTokenDryRun(uint256)" in df["function name"].values
    assert "mintPeggedTokenDryRun(uint256,uint256)" in df["function name"].values


def test_deployment_cost_rows_excluded():
    """Deployment cost rows (starting with digits) should not appear as function rows."""
    module = extract_gas
    result = module.toNamedDataFrame(sample_table_with_digits())
    assert result is not None
    df, _ = result
    # "243910" is a deployment cost, not a function name
    assert "243910" not in df["function name"].values
    # "Deployment Cost" is a header, not a function
    assert "Deployment Cost" not in df["function name"].values


def sample_invariant_call_summary_table() -> str:
    """Invariant-test call summary table forge emits alongside gas tables.

    It is a bordered `|...|` table like a gas report, but its columns are
    Contract/Selector/Calls/Reverts/Discards and it carries no
    `file:contract` header - so it is not a gas table and must be skipped.
    """
    return textwrap.dedent(
        """\
        | Contract                      | Selector           | Calls | Reverts | Discards |
        | StabilityPoolInvariantHandler | checkpointActor    | 901   | 0       | 0        |
        | StabilityPoolInvariantHandler | claimRewards       | 921   | 0       | 0        |
        | StabilityPoolInvariantHandler | deposit            | 934   | 0       | 0        |"""
    )


def test_invariant_call_summary_table_returns_none():
    """A forge invariant call-summary table is not a gas table and must be skipped, not raise."""
    module = extract_gas
    result = module.toNamedDataFrame(sample_invariant_call_summary_table())
    assert result is None


def test_mixed_stream_skips_invariant_and_keeps_gas_table():
    """End-to-end: a log holding an invariant summary and a gas table yields only the gas table."""
    from bao_base import forge_tables

    log = "\n".join(
        [
            "Ran 1 test for test/invariant/StabilityPoolInvariant.t.sol:StabilityPoolInvariant",
            "[PASS] invariant_solvency() (runs: 256, calls: 128000, reverts: 0)",
            "",
            "╭-------------------------------+--------------------+-------+---------+----------╮",
            "| Contract                      | Selector           | Calls | Reverts | Discards |",
            "+=================================================================================+",
            "| StabilityPoolInvariantHandler | deposit            | 934   | 0       | 0        |",
            "|-------------------------------+--------------------+-------+---------+----------|",
            "| StabilityPoolInvariantHandler | claimRewards       | 921   | 0       | 0        |",
            "╰-------------------------------+--------------------+-------+---------+----------╯",
            "",
            "╭-----------------------------------------------+-----------------+-------+--------+--------+---------╮",
            "| src/minter/Minter_v3.sol:Minter_v3 Contract   |                 |       |        |        |         |",
            "+=====================================================================================================+",
            "| Function Name                                 | Min             | Avg   | Median | Max    | # Calls |",
            "|-----------------------------------------------+-----------------+-------+--------+--------+---------|",
            "| mintPeggedToken                               | 50000           | 60000 | 55000  | 80000  | 100     |",
            "╰-----------------------------------------------+-----------------+-------+--------+--------+---------╯",
        ]
    )

    module = extract_gas
    parsed = [module.toNamedDataFrame(table) for table in forge_tables.extract(log)]
    kept = [result for result in parsed if result is not None]

    assert len(kept) == 1
    df, path = kept[0]
    assert path == "src/minter/Minter_v3.sol:Minter_v3"
    assert "mintPeggedToken" in df["function name"].values
