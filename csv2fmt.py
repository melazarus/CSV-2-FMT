#!/usr/bin/env python3
"""csv2fmt — CSV to SQL Server XML Format File Generator.

Scans a CSV file, infers the smallest fitting SQL data type for each column,
and outputs an XML format file (.fmt) to stdout — suitable for
OPENROWSET(BULK ...), BULK INSERT, or bcp.
"""

from __future__ import annotations

import argparse
import csv
import logging
import re
import sys
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from collections.abc import Callable, Iterator
from typing import TextIO

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

VARCHAR_BOUNDARIES: tuple[int, ...] = (50, 100, 255, 500, 1000, 4000, 8000)
MAX_DATE_SAMPLES: int = 100
COLLATION: str = "SQL_Latin1_General_CP1_CI_AS"

# ---------------------------------------------------------------------------
# SqlType enum — ordered by priority (lower value = higher priority)
# ---------------------------------------------------------------------------


class SqlType(IntEnum):
    """SQL type candidates in priority order.

    Priority chain (first surviving candidate wins):
    SQLBIT > SQLTINYINT > SQLSMALLINT > SQLINT > SQLBIGINT >
    SQLDECIMAL > SQLFLT8 > SQLDATETIME2 > SQLDATE > SQLTIME > SQLVARYCHAR
    """

    SQLBIT = 0
    SQLTINYINT = 1
    SQLSMALLINT = 2
    SQLINT = 3
    SQLBIGINT = 4
    SQLDECIMAL = 5
    SQLFLT8 = 6
    SQLDATETIME2 = 7
    SQLDATE = 8
    SQLTIME = 9
    SQLVARYCHAR = 10


# All type candidates (the full initial set for each column).
ALL_CANDIDATES: set[SqlType] = set(SqlType)

# Date/time types (deferred validation — handled by detect_date_type).
_DATE_TYPES: set[SqlType] = {SqlType.SQLDATETIME2, SqlType.SQLDATE, SqlType.SQLTIME}

# String types that get COLLATION on FIELD elements and LENGTH on COLUMN.
_STRING_TYPES: set[SqlType] = {SqlType.SQLVARYCHAR}

# Decimal regex: optional sign, digits, optional fractional part.
_DECIMAL_RE: re.Pattern[str] = re.compile(r"^-?\d+(?:\.\d+)?$")

logger = logging.getLogger("csv2fmt")

# ---------------------------------------------------------------------------
# Validation helpers
# ---------------------------------------------------------------------------


def _strip_sign(value: str) -> str:
    """Remove a single leading minus sign, if present."""
    return value[1:] if value.startswith("-") else value


def _has_leading_zeros(value: str, *, is_decimal: bool = False) -> bool:
    """Check whether *value* has semantically meaningful leading zeros.

    For integers the whole string is checked.
    For decimals only the integer part (left of the dot) is checked, so
    ``"0.123"`` is fine while ``"00123"`` / ``"001.45"`` are not.
    """
    if is_decimal:
        int_part = _strip_sign(value).split(".")[0]
        return len(int_part) > 1 and int_part[0] == "0"

    # Integer path — value has already passed .isdigit() but may have a sign.
    s = _strip_sign(value)
    return len(s) > 1 and s[0] == "0"


def _round_up_varchar(length: int) -> int:
    """Round *length* up to the nearest VARCHAR boundary."""
    for boundary in VARCHAR_BOUNDARIES:
        if length <= boundary:
            return boundary
    return length  # above the largest boundary, keep as-is


def _sanitize_name(name: str) -> str:
    """Sanitize a header name for use as a SQL column NAME.

    Replaces whitespace with underscores and strips non-alphanumeric /
    underscore characters.
    """
    sanitised = re.sub(r"\s+", "_", name.strip())
    sanitised = re.sub(r"[^\w]", "", sanitised)
    return sanitised


# ---------------------------------------------------------------------------
# Per-type validators
#
# Each validator receives the *stripped, non-empty* cell value and the
# owning ColumnProfile.  Returns True if the value is valid for this type.
# ---------------------------------------------------------------------------


def _validate_bit(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    return value.lower() in {"0", "1", "true", "false", "yes", "no"}


def _validate_tinyint(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    if not _strip_sign(value).isdigit():
        return False
    if _has_leading_zeros(value):
        return False
    try:
        n = int(value)
    except ValueError:
        return False
    return 0 <= n <= 255


def _validate_smallint(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    if not _strip_sign(value).isdigit():
        return False
    if _has_leading_zeros(value):
        return False
    try:
        n = int(value)
    except ValueError:
        return False
    return -32768 <= n <= 32767


def _validate_int(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    if not _strip_sign(value).isdigit():
        return False
    if _has_leading_zeros(value):
        return False
    try:
        n = int(value)
    except ValueError:
        return False
    return -(2**31) <= n <= 2**31 - 1


def _validate_bigint(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    # Skip early if the numeric portion is suspiciously long for an integer.
    digits = _strip_sign(value)
    if len(digits) >= 20:
        return False
    if not digits.isdigit():
        return False
    if _has_leading_zeros(value):
        return False
    try:
        n = int(value)
    except ValueError:
        return False
    return -(2**63) <= n <= 2**63 - 1


def _validate_decimal(value: str, profile: ColumnProfile) -> bool:
    if not _DECIMAL_RE.match(value):
        return False
    if _has_leading_zeros(value, is_decimal=True):
        return False
    # Track precision & scale.
    stripped = _strip_sign(value)
    if "." in stripped:
        int_part, frac_part = stripped.split(".")
        prec = len(int_part) + len(frac_part)
        scale = len(frac_part)
    else:
        prec = len(stripped)
        scale = 0
    profile.max_precision = max(profile.max_precision, prec)
    profile.max_scale = max(profile.max_scale, scale)
    return True


def _validate_float(value: str, profile: ColumnProfile) -> bool:  # noqa: ARG001
    # Leading zeros (e.g. "00123") indicate a non-numeric identifier —
    # eliminate FLT8 so the column falls through to SQLVARYCHAR.
    if _has_leading_zeros(value, is_decimal=True):
        return False
    try:
        float(value)
    except ValueError:
        return False
    return True


# Validator callable signature.
ValidatorFn = Callable[[str, "ColumnProfile"], bool]

# Map: SqlType → validator callable (or None for deferred / always-pass).
_TYPE_VALIDATORS: dict[SqlType, ValidatorFn | None] = {
    SqlType.SQLBIT: _validate_bit,
    SqlType.SQLTINYINT: _validate_tinyint,
    SqlType.SQLSMALLINT: _validate_smallint,
    SqlType.SQLINT: _validate_int,
    SqlType.SQLBIGINT: _validate_bigint,
    SqlType.SQLDECIMAL: _validate_decimal,
    SqlType.SQLFLT8: _validate_float,
    # Date/time types have no per-value validator — handled in batch at finalize.
    SqlType.SQLDATETIME2: None,
    SqlType.SQLDATE: None,
    SqlType.SQLTIME: None,
    SqlType.SQLVARYCHAR: None,  # never eliminated
}

# ---------------------------------------------------------------------------
# Date detection
# ---------------------------------------------------------------------------

# Patterns tried in order.  Each entry is (compiled_regex, SqlType).
# The first pattern where **all** non-null samples match wins.
_DATE_PATTERNS: list[tuple[re.Pattern[str], SqlType]] = [
    # YYYY-MM-DD HH:MM:SS.fff (fractional seconds, 1-7 digits)
    (
        re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}\.\d{1,7}$"),
        SqlType.SQLDATETIME2,
    ),
    # YYYY-MM-DD HH:MM:SS
    (
        re.compile(r"^\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}$"),
        SqlType.SQLDATETIME2,
    ),
    # YYYY-MM-DD (date only)
    (
        re.compile(r"^\d{4}-\d{2}-\d{2}$"),
        SqlType.SQLDATE,
    ),
    # HH:MM:SS.fff
    (
        re.compile(r"^\d{2}:\d{2}:\d{2}\.\d{1,7}$"),
        SqlType.SQLTIME,
    ),
    # HH:MM:SS
    (
        re.compile(r"^\d{2}:\d{2}:\d{2}$"),
        SqlType.SQLTIME,
    ),
]


def detect_date_type(samples: list[str]) -> SqlType | None:
    """Try date/time patterns against *samples*.

    Returns the first matching ``SqlType``, or ``None`` if no pattern
    matches all samples.
    """
    if not samples:
        return None
    for pattern, stype in _DATE_PATTERNS:
        if all(pattern.match(s) for s in samples):
            return stype
    return None


# ---------------------------------------------------------------------------
# ColumnProfile
# ---------------------------------------------------------------------------


@dataclass
class ColumnProfile:
    """Tracks type-inference state for a single CSV column."""

    name: str
    candidates: set[SqlType] = field(default_factory=lambda: set(ALL_CANDIDATES))
    has_nulls: bool = False
    max_byte_length: int = 0
    max_precision: int = 0
    max_scale: int = 0
    date_samples: list[str] = field(default_factory=list)

    def validate(self, value: str) -> None:
        """Validate a single cell value against remaining candidates."""
        value = value.strip()

        if not value:
            self.has_nulls = True
            return

        # Track raw byte length for every non-null value.
        byte_len = len(value.encode("utf-8"))
        if byte_len > self.max_byte_length:
            self.max_byte_length = byte_len

        # Collect date samples (deferred validation).
        if len(self.date_samples) < MAX_DATE_SAMPLES:
            self.date_samples.append(value)

        # Validate against each remaining candidate.
        for stype in list(self.candidates):
            validator = _TYPE_VALIDATORS.get(stype)
            if validator is None:
                # No per-value validator (SQLVARYCHAR or date types).
                continue
            if not validator(value, self):
                self.candidates.discard(stype)

    def resolve_type(
        self, *, varchar_multiplier: float, min_varchar_len: int
    ) -> tuple[SqlType, dict[str, str | None]]:
        """Determine the final SQL type and its XML attributes.

        Returns ``(sql_type, attributes_dict)``.
        """
        # --- all-null column → force SQLVARYCHAR ---
        if self.max_byte_length == 0:
            attrs: dict[str, str | None] = {
                "NULLABLE": "YES",
                "LENGTH": str(_round_up_varchar(min_varchar_len)),
            }
            return SqlType.SQLVARYCHAR, attrs

        # --- resolve date types in batch ---
        date_result = detect_date_type(self.date_samples)
        if date_result is not None:
            # Keep only the winning date type; discard the others.
            for dt in _DATE_TYPES:
                if dt != date_result:
                    self.candidates.discard(dt)
        else:
            # No date pattern matched — eliminate all date types.
            self.candidates -= _DATE_TYPES

        # --- pick first surviving candidate by priority ---
        chosen = min(self.candidates, key=lambda t: t.value)

        attrs = {}
        if self.has_nulls:
            attrs["NULLABLE"] = "YES"

        if chosen == SqlType.SQLDECIMAL:
            attrs["PRECISION"] = str(self.max_precision)
            attrs["SCALE"] = str(self.max_scale)
        elif chosen == SqlType.SQLVARYCHAR:
            raw_len = max(
                int(self.max_byte_length * varchar_multiplier),
                min_varchar_len,
            )
            rounded = _round_up_varchar(raw_len)
            attrs["LENGTH"] = str(rounded)

        return chosen, attrs


# ---------------------------------------------------------------------------
# CSV scanning
# ---------------------------------------------------------------------------


def scan_csv(
    path: Path,
    *,
    delimiter: str,
    quotechar: str,
    has_header: bool,
    max_rows: int,
    encoding: str,
) -> list[ColumnProfile]:
    """Scan *path* and return a ``ColumnProfile`` for each column."""
    with path.open("r", encoding=encoding, newline="") as fh:
        reader = csv.reader(fh, delimiter=delimiter, quotechar=quotechar)

        # --- first row determines column count ---
        try:
            first_row = next(reader)
        except StopIteration:
            logger.warning("Input file is empty — no columns to profile.")
            return []

        num_cols = len(first_row)

        if has_header:
            headers = [
                _sanitize_name(h) or f"col{i + 1:03d}" for i, h in enumerate(first_row)
            ]
            profiles = [ColumnProfile(name=h) for h in headers]
            # Remaining rows are all data.
            remaining: int | None
            remaining = max_rows if max_rows > 0 else None
            _process_rows(reader, profiles, remaining)
        else:
            headers = [f"col{i + 1:03d}" for i in range(num_cols)]
            profiles = [ColumnProfile(name=h) for h in headers]
            # The first row we already read IS data — process it, then the rest.
            _process_row(first_row, profiles)
            if max_rows <= 0:
                remaining = None
            elif max_rows == 1:
                return profiles  # already consumed the only allowed row
            else:
                remaining = max_rows - 1
            _process_rows(reader, profiles, remaining)

    return profiles


def _process_row(row: list[str], profiles: list[ColumnProfile]) -> None:
    """Validate one row against all column profiles."""
    num_cols = len(profiles)
    cells = row[:num_cols]
    if len(cells) < num_cols:
        cells.extend([""] * (num_cols - len(cells)))
    for i, cell in enumerate(cells):
        profiles[i].validate(cell)


def _process_rows(
    reader: Iterator[list[str]],
    profiles: list[ColumnProfile],
    max_rows: int | None,
) -> None:
    """Iterate *reader* and validate each row against *profiles*.

    Pass *max_rows=None* for unlimited rows.
    """
    row_count = 0
    for row in reader:
        if max_rows is not None and row_count >= max_rows:
            break
        row_count += 1
        _process_row(row, profiles)


# ---------------------------------------------------------------------------
# XML emission
# ---------------------------------------------------------------------------


def emit_fmt(
    resolved: list[tuple[int, ColumnProfile, SqlType, dict[str, str | None]]],
    *,
    delimiter: str,
    line_terminator: str,
    varchar_multiplier: float,
    min_varchar_len: int,
    file: TextIO = sys.stdout,
) -> None:
    """Write the complete XML format file to *file* (default stdout).

    *resolved* must already contain finalised ``(index, profile, type, attrs)``
    tuples — typically computed once by the caller via ``ColumnProfile.resolve_type()``.
    """

    # Pre-compute FIELD MAX_LENGTH for each column.
    field_max_lengths: dict[int, int] = {}
    for idx, prof, stype, _attrs in resolved:
        if stype == SqlType.SQLVARYCHAR:
            raw = max(
                int(prof.max_byte_length * varchar_multiplier),
                min_varchar_len,
            )
            field_max_lengths[idx] = _round_up_varchar(raw)
        else:
            field_max_lengths[idx] = max(prof.max_byte_length, 1)

    lines: list[str] = []
    lines.append('<?xml version="1.0"?>')
    lines.append(
        "<BCPFORMAT"
        ' xmlns="http://schemas.microsoft.com/sqlserver/2004/bulkload/format"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
    )
    lines.append("    <RECORD>")

    last_index = len(resolved)
    for idx, prof, stype, _attrs in resolved:
        term = line_terminator if idx == last_index else delimiter
        max_len = field_max_lengths[idx]
        is_str = stype in _STRING_TYPES

        field_attrs = f' ID="{idx}" xsi:type="CharTerm" TERMINATOR="{_xml_escape(term)}" MAX_LENGTH="{max_len}"'
        if is_str:
            field_attrs += f' COLLATION="{COLLATION}"'
        lines.append(f"        <FIELD{field_attrs} />")

    lines.append("    </RECORD>")
    lines.append("    <ROW>")

    for idx, prof, stype, attrs in resolved:
        col_attrs = f' SOURCE="{idx}" NAME="{_xml_escape(prof.name)}" xsi:type="{stype.name}"'
        if stype == SqlType.SQLVARYCHAR and "LENGTH" in attrs:
            col_attrs += f' LENGTH="{attrs["LENGTH"]}"'
        if stype == SqlType.SQLDECIMAL:
            col_attrs += f' PRECISION="{attrs["PRECISION"]}" SCALE="{attrs["SCALE"]}"'
        if "NULLABLE" in attrs:
            col_attrs += f' NULLABLE="{attrs["NULLABLE"]}"'
        lines.append(f"        <COLUMN{col_attrs} />")

    lines.append("    </ROW>")
    lines.append("</BCPFORMAT>")

    file.write("\n".join(lines) + "\n")


def _xml_escape(s: str) -> str:
    """XML-escape a string for use in an attribute value."""
    return (
        s.replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\r", "&#xD;")
        .replace("\n", "&#xA;")
        .replace("\t", "&#x9;")
    )


# ---------------------------------------------------------------------------
# CLI / main
# ---------------------------------------------------------------------------


def _decode_escape(s: str) -> str:
    """Decode common escape sequences like \\t, \\n, \\r in a string."""
    return s.encode("utf-8").decode("unicode_escape")


class _HelpFormatter(
    argparse.RawDescriptionHelpFormatter,
    argparse.ArgumentDefaultsHelpFormatter,
):
    """Formatter that preserves raw description/epilog formatting while
    automatically appending ``(default: …)`` to each option's help text."""


def _build_parser() -> argparse.ArgumentParser:
    """Build the argument parser."""
    parser = argparse.ArgumentParser(
        prog="csv2fmt",
        description=(
            "Generate a SQL Server XML format file from a CSV. "
            "Scans every row to infer the smallest fitting SQL data type "
            "for each column and writes an XML format file (.fmt) to stdout "
            "suitable for OPENROWSET(BULK ...), BULK INSERT, or bcp."
        ),
        formatter_class=_HelpFormatter,
        epilog=(
            "Examples:\n"
            "  csv2fmt data.csv\n"
            "  csv2fmt data.tsv -d $'\\t'\n"
            "  csv2fmt data.csv --varchar-multiplier 2.0 --min-varchar-len 100\n"
            "  csv2fmt data.csv -v 2>debug.log > data.fmt\n"
            "  csv2fmt data.csv -H --encoding utf-8-sig -l \\n"
        ),
    )
    parser.add_argument(
        "csv_file",
        type=Path,
        help="Path to the CSV file to analyze.",
    )
    parser.add_argument(
        "-d",
        "--delimiter",
        default=",",
        help=(
            "Field delimiter character. Supports escape sequences such as "
            "\\t (tab), \\\\ (backslash), and \\xNN (hex)."
        ),
    )
    parser.add_argument(
        "-q",
        "--quotechar",
        default='"',
        help=(
            "Text qualifier / quote character used to enclose fields "
            "that may contain the delimiter or line breaks. "
            "Supports escape sequences like --delimiter."
        ),
    )
    parser.add_argument(
        "-l",
        "--line-terminator",
        default="\\r\\n",
        help=(
            "Row terminator sequence in the data file. "
            "Use \\n for Unix-style endings, \\r\\n for Windows. "
            "The last FIELD element in each RECORD uses this terminator "
            "instead of the field delimiter."
        ),
    )
    parser.add_argument(
        "-H",
        "--has-header",
        action="store_true",
        help=(
            "Treat the first row as a header row. CSV headers are sanitized "
            "(spaces replaced with underscores, special chars stripped) and "
            "used as COLUMN NAME values in the output. When absent, the first "
            "row is treated as data and names are auto-generated (col001, "
            "col002, …)."
        ),
    )
    parser.add_argument(
        "--max-rows",
        type=int,
        default=0,
        metavar="N",
        help=(
            "Maximum number of data rows to scan for type inference. "
            "Set to 0 (the default) to scan all rows — this produces the "
            "most accurate type widths but can be slow on very large files. "
            "Set to a positive integer (e.g. 10000) for a quick estimate."
        ),
    )
    parser.add_argument(
        "--varchar-multiplier",
        type=float,
        default=1.5,
        metavar="X",
        help=(
            "Safety multiplier applied to the observed maximum byte length "
            "of VARCHAR columns. A value of 1.5 means the emitted MAX_LENGTH "
            "will be at least 1.5× the longest value seen, giving headroom "
            "for future data. Common values: 1.2 (tight), 2.0 (generous)."
        ),
    )
    parser.add_argument(
        "--min-varchar-len",
        type=int,
        default=50,
        metavar="N",
        help=(
            "Minimum VARCHAR column length in bytes. Acts as a floor when "
            "all observed values are very short (e.g. single-character status "
            "codes). The actual emitted LENGTH is then rounded up to the "
            "nearest boundary: 50, 100, 255, 500, 1000, 4000, or 8000."
        ),
    )
    parser.add_argument(
        "--encoding",
        default="utf-8",
        help=(
            "Character encoding used to open the CSV file. "
            "Use 'utf-8-sig' if the file has a UTF-8 BOM (common with "
            "CSV files exported from Excel on Windows). "
            "Any encoding accepted by Python's open() is valid."
        ),
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help=(
            "Print a per-column type-decision trace to stderr. "
            "Each line shows the resolved SQL type and attributes "
            "(NULLABLE, LENGTH, PRECISION/SCALE) for every column. "
            "Useful for auditing the inference results before "
            "redirecting stdout to a format file."
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """Entry point: parse args, scan CSV, emit XML format file."""
    parser = _build_parser()
    args = parser.parse_args(argv)

    # Configure logging.
    if args.verbose:
        logging.basicConfig(
            level=logging.INFO,
            format="%(message)s",
            stream=sys.stderr,
        )

    # Validate input file.
    csv_path: Path = args.csv_file
    if not csv_path.is_file():
        print(f"csv2fmt: error: file not found: {csv_path}", file=sys.stderr)
        sys.exit(1)

    # Decode escape sequences in delimiter, quotechar, line-terminator.
    delimiter = _decode_escape(args.delimiter)
    quotechar = _decode_escape(args.quotechar)
    line_terminator = _decode_escape(args.line_terminator)

    # Validate single-character constraint for delimiter and quotechar.
    for name, value in ("delimiter", delimiter), ("quotechar", quotechar):
        if len(value) != 1:
            print(
                f"csv2fmt: error: --{name} must be a single character, "
                f"got {value!r}",
                file=sys.stderr,
            )
            sys.exit(2)

    # Scan.
    profiles = scan_csv(
        csv_path,
        delimiter=delimiter,
        quotechar=quotechar,
        has_header=args.has_header,
        max_rows=args.max_rows,
        encoding=args.encoding,
    )

    if not profiles:
        # Empty file — output minimal valid XML.
        print(
            "csv2fmt: warning: empty input file, producing empty format",
            file=sys.stderr,
        )
        _emit_empty_fmt(line_terminator)
        return

    # Resolve final types once (mutates profiles — must happen before emission).
    resolved: list[tuple[int, ColumnProfile, SqlType, dict[str, str | None]]] = []
    for i, prof in enumerate(profiles, start=1):
        stype, attrs = prof.resolve_type(
            varchar_multiplier=args.varchar_multiplier,
            min_varchar_len=args.min_varchar_len,
        )
        resolved.append((i, prof, stype, attrs))

    # Verbose trace.
    if args.verbose:
        for idx, prof, stype, attrs in resolved:
            parts = [f'Column "{prof.name}": {stype.name}']
            if "NULLABLE" in attrs:
                parts.append("NULLABLE")
            if "LENGTH" in attrs:
                parts.append(f"LENGTH={attrs['LENGTH']}")
            if "PRECISION" in attrs:
                parts.append(f"PRECISION={attrs['PRECISION']}")
                parts.append(f"SCALE={attrs['SCALE']}")
            logger.info(" ".join(parts))

    # Emit.
    emit_fmt(
        resolved,
        delimiter=delimiter,
        line_terminator=line_terminator,
        varchar_multiplier=args.varchar_multiplier,
        min_varchar_len=args.min_varchar_len,
    )


def _emit_empty_fmt(line_terminator: str) -> None:
    """Emit a minimal (no-column) format file for an empty input."""
    print('<?xml version="1.0"?>')
    print(
        "<BCPFORMAT"
        ' xmlns="http://schemas.microsoft.com/sqlserver/2004/bulkload/format"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
    )
    print("    <RECORD />")
    print("    <ROW />")
    print("</BCPFORMAT>")


if __name__ == "__main__":
    main()
