# pyright: reportMissingImports=false
import json
import re
from pathlib import Path

import pandas as pd  # type: ignore[reportMissingImports]

from bao_base import forge_tables, log
from bao_base.forge_sizes import BUILD

GAS_PER_BYTE = 200
INITCODE_AVG_GAS_PER_BYTE = 10  # Half of the init bytes are assumed zero (4 gas) and half non-zero (16 gas).
USD_PER_GAS = 0.10 / 1_000  # $0.10 per 1k gas


_QUALIFIED_CELL = re.compile(r"^\S+ \((?P<path>.+\.sol)\)$")


def get_contract_source_path(contract_name: str) -> str:
    """The source path of the contract a row of the size table names.

    `forge build --sizes` appends " (path)" to the Contract column ONLY where the bare name is
    ambiguous - two contracts of one name, ours and a dependency's, say. Where it is present it is the
    answer outright: the parenthesised string is not an artifact filename, so no artifact lookup finds it.

    A bare name is looked up in the sizes build's own artifacts, BUILD, which that build empties before it
    compiles: artifacts other builds left in out/ belong to sources that may since have moved or gone. The
    artifact is at BUILD/**/{SourceFile}.sol/{ContractName}.json, and its metadata names the source. A bare
    name with no artifact there, or more than one, stops the extract.
    """
    qualified = _QUALIFIED_CELL.match(contract_name)
    if qualified:
        return qualified.group("path")
    matches = sorted(Path(BUILD).glob(f"**/*.sol/{contract_name}.json"))
    if len(matches) != 1:
        raise LookupError(
            f"{contract_name}: {len(matches)} artifacts in {BUILD}, expected 1: {[str(match) for match in matches]}"
        )
    artifact = json.loads(matches[0].read_text())
    return next(iter(artifact["metadata"]["settings"]["compilationTarget"]))


def is_excluded_contract(contract_name: str) -> bool:
    """Check if contract source is from a non-deployable directory.

    Excluded: lib/, test/ (except test/_sizes/), script/verify/.
    test/_sizes/ contains Fake* contracts that measure abstract contract sizes.
    """
    source_path = get_contract_source_path(contract_name)
    if source_path.startswith("test/_sizes/"):
        return False
    return (
        source_path.startswith("lib/")
        or source_path.startswith("test/")
        or ("/verify/" in source_path and source_path.startswith("script/"))
    )


def toNamedDataFrame(input_data: str) -> tuple[pd.DataFrame, str]:
    """
    Parse the table from the input data.
    """
    # Extract the header line
    header_match = re.search(r"^\| Contract\s+\|.+\|$", input_data, re.MULTILINE)
    if not header_match:
        raise ValueError("Input data does not contain a valid table header.")
    header_line = header_match.group(0)
    header = [col.strip() for col in re.split(r"\s*\|\s*", header_line.strip("| "))]

    # Extract rows containing 'src/' and clean them
    rows_match = re.findall(r"^\|\s*[A-Za-z0-9$_]+\s*\|\s*[0-9]+.+\|$", input_data, re.MULTILINE)
    if not rows_match:
        raise ValueError("Input data does not contain valid table rows.")

    data: list[list[str]] = []
    for row_line in rows_match:
        # Split by '|' separator and strip whitespace from each cell
        columns = [col.strip() for col in re.split(r"\s+\|\s+", row_line.strip("| "))]
        data.append(columns)

    # Create the DataFrame using the cleaned and validated data
    df = pd.DataFrame(data, columns=header)

    # Filter out contracts from non-deployable directories
    df = df[~df["Contract"].apply(is_excluded_contract)]

    df["Runtime Size (B)"] = [int(value.replace(",", "")) for value in df["Runtime Size (B)"]]
    df["Runtime Margin (B)"] = [int(value.replace(",", "")) for value in df["Runtime Margin (B)"]]
    df["Initcode Size (B)"] = [int(value.replace(",", "")) for value in df["Initcode Size (B)"]]

    if "Initcode Margin (B)" in df.columns:
        df = df.drop(columns=["Initcode Margin (B)"])

    # columns_to_format = ["Runtime Size (B)"]
    # df[columns_to_format] = df[columns_to_format].map(lambda x: f"{x:>8}")

    deploy_gas = df["Runtime Size (B)"] * GAS_PER_BYTE + df["Initcode Size (B)"] * INITCODE_AVG_GAS_PER_BYTE
    df["Deploy Gas"] = [int(value) for value in deploy_gas]
    df["Deploy Cost ($)"] = df["Deploy Gas"] * USD_PER_GAS

    ordered_columns = [
        "Contract",
        "Runtime Size (B)",
        "Runtime Margin (B)",
        "Initcode Size (B)",
        "Deploy Gas",
        "Deploy Cost ($)",
    ]
    df = df.loc[:, ordered_columns].copy()

    return df, ""


@log.entry_point
def main() -> None:
    forge_tables.process(toNamedDataFrame, floatfmt=".2f", intfmt=",")


if __name__ == "__main__":
    main()
