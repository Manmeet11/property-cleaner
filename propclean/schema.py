"""Reading an uploaded file and mapping its columns.

This is the first gate against a bad import: if a file can't be read, has
duplicate headers, or lacks a required column, the whole file is refused
before anything is written.
"""
from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from .rules import Rules, alias_key


class SchemaError(ValueError):
    """The file can't be imported as-is. The message is shown to the user."""


@dataclass
class ColumnMapping:
    mapping: dict[str, str]                      # header in file -> standard field
    unknown: list[str] = field(default_factory=list)    # headers we don't recognise (kept in raw data)
    missing_required: list[str] = field(default_factory=list)
    conflicts: dict[str, list[str]] = field(default_factory=dict)  # field -> headers that all map to it

    @property
    def ok(self) -> bool:
        return not self.missing_required and not self.conflicts

    def problems(self) -> list[str]:
        out = [f"Missing required column '{c}'." for c in self.missing_required]
        out += [f"Columns {hs} all mean '{f}'; keep only one." for f, hs in self.conflicts.items()]
        return out


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise SchemaError("The file isn't readable text. Is it a CSV?")


def read_csv(src: str | Path | bytes | IO) -> tuple[list[str], list[dict[str, str]]]:
    """Read a CSV as text only (never let a library turn ZIP 02108 into 2108).

    Returns the header list and rows as {header: raw string}. Fully blank
    rows are dropped.
    """
    if isinstance(src, (str, Path)):
        text = _decode(Path(src).read_bytes())
    elif isinstance(src, bytes):
        text = _decode(src)
    else:
        content = src.read()
        text = _decode(content) if isinstance(content, bytes) else content

    if not text.strip():
        raise SchemaError("The file is empty.")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel

    reader = csv.reader(io.StringIO(text), dialect)
    try:
        headers = [h.strip() for h in next(reader)]
    except StopIteration:
        raise SchemaError("The file has no header row.") from None
    dupes = sorted({h for h in headers if headers.count(h) > 1})
    if dupes:
        raise SchemaError(f"Duplicate column headers: {dupes}.")

    rows = []
    for values in reader:
        if not any(v.strip() for v in values):
            continue
        values = values + [""] * (len(headers) - len(values))
        rows.append(dict(zip(headers, values)))
    return headers, rows


def map_columns(headers: list[str], rules: Rules) -> ColumnMapping:
    mapping: dict[str, str] = {}
    unknown: list[str] = []
    by_field: dict[str, list[str]] = {}
    for header in headers:
        canonical = rules.column_aliases.get(alias_key(header))
        if canonical is None:
            unknown.append(header)
            continue
        mapping[header] = canonical
        by_field.setdefault(canonical, []).append(header)

    conflicts = {f: hs for f, hs in by_field.items() if len(hs) > 1}
    missing = [c for c in rules.required_columns if c not in by_field]
    return ColumnMapping(mapping, unknown, missing, conflicts)


def to_canonical_rows(rows: list[dict[str, str]], mapping: ColumnMapping) -> list[dict[str, str]]:
    """Rename columns to standard field names. Unknown columns are dropped here
    (the raw rows, stored separately, keep everything)."""
    return [{mapping.mapping[h]: v for h, v in row.items() if h in mapping.mapping} for row in rows]
