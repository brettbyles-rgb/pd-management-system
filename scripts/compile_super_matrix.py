"""Compile the scored Super matrix worksheet for the Explorer test release."""
import argparse
import json
from pathlib import Path

from openpyxl import load_workbook


def compile_matrix(path):
    book = load_workbook(path, read_only=True, data_only=False)
    try:
        rows = list(book["Super matrix"].values)
    finally:
        book.close()
    codes = [str(value).strip() for value in rows[1][3:]]
    if not codes or len(set(codes)) != len(codes) or not all(code.isdecimal() for code in codes):
        raise ValueError("Column codes must be unique framework IDs")
    if [str(row[0]).strip() for row in rows[3:]] != codes:
        raise ValueError("Row and column codes must match in the same order")
    ratings = {code: {} for code in codes}
    for i, row in enumerate(rows[3:]):
        for j, value in enumerate(row[3:]):
            if value is None:
                continue
            if j <= i or str(value) not in {"1", "2"}:
                raise ValueError(f"Unexpected rating at {codes[i]} / {codes[j]}: {value!r}")
            ratings[codes[i]][codes[j]] = int(value)
    return ratings


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workbook", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.write_text(json.dumps(compile_matrix(args.workbook), indent=2) + "\n", encoding="utf-8")
