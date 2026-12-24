"""CSV output that is safe to open in a spreadsheet, and file names that are safe on any disk.

Values come from the traffic, which an adversary writes: a "wallet address" such as ``=HYPERLINK(...)`` would be run
as a formula by Excel or LibreOffice. Text that a spreadsheet would treat as a formula is therefore prefixed with an
apostrophe, the usual way to mark a cell as text. Numbers are written unchanged.
"""

from __future__ import annotations

import csv
from typing import IO, Any, Iterable

FORMULA_START = ("=", "+", "-", "@", "\t", "\r", "\n")


def safe_name(value: str, length: int = 40) -> str:
    """An identifier from the traffic as (part of) a file name: ``N/A`` must not become a folder."""
    return "".join(char if char.isascii() and char.isalnum() else "-" for char in str(value))[:length] or "-"


def safe_cell(value: Any) -> Any:
    return f"'{value}" if isinstance(value, str) and value.startswith(FORMULA_START) else value


def write_csv(handle: IO[str], header: list[str], rows: Iterable[Iterable[Any]]) -> None:
    writer = csv.writer(handle)
    writer.writerow(header)
    writer.writerows([safe_cell(value) for value in row] for row in rows)


__all__ = ["safe_cell", "safe_name", "write_csv"]
