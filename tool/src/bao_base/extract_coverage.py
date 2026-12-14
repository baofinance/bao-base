# pyright: reportGeneralTypeIssues=false
import re

import pandas as pd

from bao_base import forge_tables, log

# What forge prints for a column with nothing to measure - a file with no branches, say. It is
# neither covered nor uncovered, and forge's earlier "100.00% (0/0)" claimed full coverage of it.
NOT_MEASURED = "N/A"


def toNamedDataFrame(input_data: str) -> tuple[pd.DataFrame, str] | None:
    """
    Parse the coverage summary table from the input data, or return None if the
    input is not the coverage table.

    process() feeds every "|...|" table in the forge log through here (compiler
    output, invariant call-summary tables, etc.), so a block that is not the
    coverage summary is skipped by returning None. Identification is by the
    coverage summary's own columns - a bare "| File |" header is not enough.
    """
    # Extract the header line - must be the coverage summary's exact columns
    header_match = re.search(
        r"^\| File\s+\| % Lines\s+\| % Statements\s+\| % Branches\s+\| % Funcs\s+\|$",
        input_data,
        re.MULTILINE,
    )
    if not header_match:
        return None
    header_line = header_match.group(0)
    header = [col.strip() for col in re.split(r"\s+\|\s+", header_line.strip("| "))]

    # Extract rows containing 'src/' and clean them
    rows_match = re.findall(r"^\| (?:(?:src|script)/|Total\b).+\|$", input_data, re.MULTILINE)
    if not rows_match:
        raise ValueError("Input data does not contain valid table rows.")

    data: list[list[str]] = []
    for row_line in rows_match:
        # Split by '|' separator and strip whitespace from each cell
        columns = [col.strip() for col in re.split(r"\s+\|\s+", row_line.strip("| "))]

        # Ignore Foundry script stubs (*.s.sol) to keep focus on deployable code coverage
        if columns and columns[0].endswith(".s.sol"):
            continue

        # Ignore one-shot verification scripts (script/*/verify/)
        if columns and "/verify/" in columns[0] and columns[0].startswith("script/"):
            continue

        # Ignore duplicate paths from relative resolution (e.g. src/../script/src/)
        if columns and "/../" in columns[0]:
            continue

        data.append(columns)

    # forge's own Total counts every file it measured, including the *.s.sol, script/*/verify/ and test
    # rows filtered out above. It therefore does not add up to the rows shown, and - worse for a regression
    # check - it moves when coverage changes in a file the report does not contain, failing the diff while
    # every visible row is identical. Recompute it from what the report actually holds.
    data = [row for row in data if row and row[0] != "Total"]

    totals: list[str] = ["Total"]
    for column in range(1, len(header)):
        covered = measured = 0
        for row in data:
            counts = re.search(r"\((\d+)/(\d+)\)", row[column])
            if counts:
                covered += int(counts.group(1))
                measured += int(counts.group(2))
        # With nothing measured there is no percentage to state, so the Total says so in forge's own
        # words rather than claiming full coverage of nothing. Formatting is left to the one cell
        # formatter below, which sees this row exactly as it sees forge's.
        if measured:
            totals.append(f"{100.0 * covered / measured:.2f}% ({covered}/{measured})")
        else:
            totals.append(f"{NOT_MEASURED} ({covered}/{measured})")
    data.append(totals)

    # Create the DataFrame using the cleaned and validated data
    df = pd.DataFrame(data, columns=header)

    # format the data to show xxx% (nn/mm), with asterisk and padding for <100%
    def _format_coverage_cell(raw: str) -> str:
        raw = raw.strip()
        count_match = re.search(r"\((\d+/\d+)\)", raw)
        suffix = f" {count_match.group(0)}" if count_match else ""

        match = re.search(r"(\d+(?:\.\d+)?)%", raw)
        if not match:
            # Nothing measured: its own marker, so the cell is read as neither a shortfall nor full
            # coverage. Marker and value together are the width of the ✓/X forms below, so every
            # marker in the column lines up.
            return f"-  {NOT_MEASURED}{suffix}" if raw.startswith(NOT_MEASURED) else raw

        percent_value = float(match.group(1))
        percent = f"{percent_value:2.0f}"

        if percent == "100":
            marker = "✓"
            spacer = " "
        else:
            marker = "X"
            spacer = "  "

        return f"{marker}{spacer}{percent}%{suffix}"

    for column in df.columns[1:5]:
        df[column] = df[column].map(_format_coverage_cell)

    # Create a pandas DataFrame
    return df, ""


@log.entry_point
def main() -> None:
    forge_tables.process(toNamedDataFrame, floatfmt=".3e", intfmt=",")


if __name__ == "__main__":
    main()
