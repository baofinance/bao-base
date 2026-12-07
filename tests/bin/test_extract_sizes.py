import importlib.util
import json
import pathlib

import pandas as pd
import pytest


def load_module():
    module_path = pathlib.Path(__file__).resolve().parents[2] / "bin" / "extract-sizes.py"
    spec = importlib.util.spec_from_file_location("extract_sizes", module_path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)  # type: ignore[attr-defined]
    return module


def sample_table() -> str:
    return """
| Contract | Runtime Size (B) | Runtime Margin (B) | Initcode Size (B) | Initcode Margin (B) |
| MinimalStub | 1,828 | 23 | 2,295 | 500 |
| OzStyleStub | 4,350 | 50 | 4,454 | 600 |
""".strip()


def test_deploy_cost_includes_init_and_is_last_column(tmp_path, monkeypatch):
    module = load_module()
    _artifact(tmp_path, "out/_sizes/MinimalStub.sol/MinimalStub.json", "src/MinimalStub.sol")
    _artifact(tmp_path, "out/_sizes/OzStyleStub.sol/OzStyleStub.json", "src/OzStyleStub.sol")
    monkeypatch.chdir(tmp_path)
    df, path = module.toNamedDataFrame(sample_table())

    assert path == ""
    expected_columns = [
        "Contract",
        "Runtime Size (B)",
        "Runtime Margin (B)",
        "Initcode Size (B)",
        "Deploy Gas",
        "Deploy Cost ($)",
    ]
    assert list(df.columns) == expected_columns

    runtime_minimal = 1828
    init_minimal = 2295
    expected_gas_minimal = runtime_minimal * module.GAS_PER_BYTE + init_minimal * module.INITCODE_AVG_GAS_PER_BYTE
    deploy_cost_col = "Deploy Cost ($)"
    assert df.loc[0, "Deploy Gas"] == expected_gas_minimal

    expected_cost_minimal = expected_gas_minimal * module.USD_PER_GAS
    assert df.loc[0, deploy_cost_col] == expected_cost_minimal

    # Ensure we keep numerical types for downstream aggregation
    assert pd.api.types.is_integer_dtype(df["Initcode Size (B)"])  # type: ignore[arg-type]
    assert pd.api.types.is_integer_dtype(df["Deploy Gas"])  # type: ignore[arg-type]
    assert pd.api.types.is_float_dtype(df[deploy_cost_col])  # type: ignore[arg-type]


def test_is_excluded_filters_test_contracts(monkeypatch):
    module = load_module()

    def mock_path(name):
        paths = {
            "Array": "test/Array.sol",
            "Clog": "test/Useful.sol",
            "Useful": "test/Useful.sol",
            "FakeStabilityPool": "test/_sizes/FakeContracts.sol",
            "StabilityPool_v3": "src/minter/StabilityPool_v3.sol",
            "Minter_v3": "src/minter/Minter_v3.sol",
            "SomeLib": "lib/openzeppelin/Token.sol",
            "SomeVerify": "script/verify/sp-v2-upgrade/SomeTest.sol",
        }
        return paths[name]

    monkeypatch.setattr(module, "get_contract_source_path", mock_path)

    # test/ contracts excluded
    assert module.is_excluded_contract("Array") is True
    assert module.is_excluded_contract("Clog") is True
    assert module.is_excluded_contract("Useful") is True

    # test/_sizes/ contracts kept (Fake* for measuring abstract sizes)
    assert module.is_excluded_contract("FakeStabilityPool") is False

    # src/ contracts kept
    assert module.is_excluded_contract("StabilityPool_v3") is False
    assert module.is_excluded_contract("Minter_v3") is False

    # lib/ contracts excluded
    assert module.is_excluded_contract("SomeLib") is True

    # script/verify/ excluded
    assert module.is_excluded_contract("SomeVerify") is True


def _artifact(folder: pathlib.Path, artifact_path: str, source: str) -> None:
    """Write an artifact at `folder`/`artifact_path` whose metadata names `source` as its compilation target, as
    forge writes it."""
    path = folder / artifact_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"metadata": {"settings": {"compilationTarget": {source: path.stem}}}}))


def test_the_source_comes_from_the_sizes_build_not_from_other_builds(tmp_path, monkeypatch):
    """A contract's source is read from the sizes build's artifact, whatever artifacts of that name other builds
    left in out/."""
    module = load_module()
    _artifact(tmp_path, "out/Old.t.sol/Moved.json", "script/verify/old/Old.t.sol")
    _artifact(tmp_path, "out/_campaign/Moved.sol/Moved.json", "test/harness/Moved.sol")
    _artifact(tmp_path, "out/_sizes/Moved.sol/Moved.json", "script/src/Moved.sol")
    monkeypatch.chdir(tmp_path)

    assert module.get_contract_source_path("Moved") == "script/src/Moved.sol"
    assert module.is_excluded_contract("Moved") is False


def test_an_artifact_outside_the_sizes_build_is_not_read(tmp_path, monkeypatch):
    """A contract with no artifact in the sizes build stops the extract, naming the contract, even when another
    build left an artifact of that name in out/."""
    module = load_module()
    _artifact(tmp_path, "out/Old.t.sol/Moved.json", "script/verify/old/Old.t.sol")
    (tmp_path / "out" / "_sizes").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    with pytest.raises(LookupError, match=r"Moved: 0 artifacts in out/_sizes"):
        module.get_contract_source_path("Moved")


def test_a_bare_name_with_two_artifacts_stops_the_extract(tmp_path, monkeypatch):
    """Two artifacts of one bare name in the sizes build stop the extract, naming both, rather than one being
    picked."""
    module = load_module()
    _artifact(tmp_path, "out/_sizes/A.sol/Twin.json", "src/A.sol")
    _artifact(tmp_path, "out/_sizes/B.sol/Twin.json", "script/verify/b/B.sol")
    monkeypatch.chdir(tmp_path)

    with pytest.raises(LookupError, match=r"Twin: 2 artifacts in out/_sizes.*A\.sol.*B\.sol"):
        module.get_contract_source_path("Twin")


if __name__ == "__main__":
    raise SystemExit("Run this test with pytest or python -m pytest")


def test_a_qualified_contract_cell_yields_its_path_without_a_lookup():
    """forge appends " (path)" to the Contract column only when the bare name is ambiguous. The path
    is then the answer outright - and the artifact lookup cannot help anyway, because the
    parenthesised string is not an artifact filename, so it finds nothing and the row escapes the
    lib/test exclusion it should have been caught by.
    """
    module = load_module()

    assert (
        module.get_contract_source_path("Aggregator_USDE_BTC (src/aggregators/megaeth/Aggregator_USDE_BTC.sol)")
        == "src/aggregators/megaeth/Aggregator_USDE_BTC.sol"
    )


def test_a_qualified_library_contract_is_still_excluded():
    """The exclusion is what the path is read for: a lib/ contract that happens to share its name with
    one of ours must not be counted as deployable."""
    module = load_module()

    assert module.is_excluded_contract("UUPSUpgradeable (lib/solady/src/utils/UUPSUpgradeable.sol)") is True
