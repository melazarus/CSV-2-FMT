# PLAN: csv2fmt — CSV to SQL Server XML Format File Generator

## Overview

A Python CLI tool that reads a CSV file, scans every row to infer the **smallest fitting SQL data type** for each column, and outputs an **XML format file** (`.fmt`) to stdout — suitable for `OPENROWSET(BULK ...)`, `BULK INSERT`, or `bcp`.

---

## CLI Interface

```
csv2fmt [OPTIONS] <csv_file>
```

### Required argument

| Argument | Description |
|----------|-------------|
| `csv_file` | Path to the CSV file to analyze |

### Options

| Option | Default | Description |
|--------|---------|-------------|
| `-d`, `--delimiter` | `,` | Field delimiter character (e.g. `,`, `\t`, `\|`) |
| `-q`, `--quotechar` | `"` | Text qualifier / quote character |
| `-l`, `--line-terminator` | `\r\n` | Row terminator in the data file |
| `-H`, `--has-header` | `false` | Treat the first row as a header; use its values for `NAME` in `<COLUMN>`. When absent, the first row is treated as data and names are auto-generated (`col001`, `col002`, …). |
| `--date-formats` | `ISO` only (v1) | Comma-separated list of date format hints to try (future) |
| `--max-rows` | `0` (all) | Cap rows scanned for type inference (0 = unlimited) |
| `--varchar-multiplier` | `1.5` | Multiplier on observed max length when writing `MAX_LENGTH` for `VARYCHAR` columns |
| `--min-varchar-len` | `50` | Floor length for varchar columns (in case all values are very short, e.g. single-char flags) |
| `--encoding` | `utf-8` | File encoding passed to Python's `open()`. Use `utf-8-sig` for BOM files. |
| `-v`, `--verbose` | `false` | Print per-column type-decision trace to stderr |

### Example invocations

```bash
csv2fmt data.csv
csv2fmt data.tsv -d $'\t'
csv2fmt data.csv --varchar-multiplier 2.0 --min-varchar-len 100
csv2fmt data.csv -v 2>debug.log > data.fmt
```

---

## Type Inference Algorithm

### 1. Per-column candidate set

Each column starts with a **candidate set**. A candidate is eliminated as soon as any row value fails to validate against it.

| Category | Candidate types |
|----------|-----------------|
| Boolean | `SQLBIT` |
| Integer (narrow→wide) | `SQLTINYINT` → `SQLSMALLINT` → `SQLINT` → `SQLBIGINT` |
| Fixed-point | `SQLDECIMAL` |
| Float | `SQLFLT8` |
| Date/Time | `SQLDATETIME2` → `SQLDATE` → `SQLTIME` |
| Fallback | `SQLVARYCHAR` (never eliminated) |

### 2. Scanning loop

For every row, for every column:

1. **Unquote** the value (strip the quote character if present)
2. **Strip leading/trailing whitespace** (configurable? → v1: always strip)
3. If value is **empty** or consists only of whitespace → skip type validation for this cell (it's `NULL`-able). Track `has_nulls = true` for the column.
4. For each remaining candidate type, attempt to **parse/validate** the value:

| Candidate | Validation |
|-----------|------------|
| `SQLBIT` | value in `{0, 1, true, false, yes, no}` (case-insensitive) |
| `SQLTINYINT` | int in [0, 255] |
| `SQLSMALLINT` | int in [-32768, 32767] |
| `SQLINT` | int in [-2³¹, 2³¹−1] |
| `SQLBIGINT` | int in [-2⁶³, 2⁶³−1] |
| `SQLDECIMAL` | valid decimal string; track max precision & scale across all rows |
| `SQLFLT8` | float (Python `float()` succeeds) — **only if DECIMAL eliminated** (different branch) |
| `SQLDATETIME2` | matches any known date/time pattern below |
| `SQLDATE` | date-only pattern |
| `SQLTIME` | time-only pattern |
| `SQLVARYCHAR` | always passes; track max length in bytes |

### 3. Date/Time format detection (v1)

Try these patterns in order. The first pattern that **matches all non-null values in the column** wins with that type.

| Pattern examples | Maps to |
|------------------|---------|
| `YYYY-MM-DD` | `SQLDATE` |
| `YYYY-MM-DD HH:MM:SS` / `YYYY-MM-DD HH:MM:SS.fff` | `SQLDATETIME2` |
| `YYYY-MM-DDTHH:MM:SS` / ISO 8601 | `SQLDATETIME2` |
| `HH:MM:SS` / `HH:MM:SS.fff` | `SQLTIME` |
| `MM/DD/YYYY` / `DD/MM/YYYY` (future) | (v2+) |

If multiple date patterns match a column, prefer the most specific (datetime over date over time).

### 4. Final type selection (after all rows)

Pick the **first remaining candidate** in priority order:

```
SQLBIT > SQLTINYINT > SQLSMALLINT > SQLINT > SQLBIGINT > SQLDECIMAL > SQLFLT8 > SQLDATETIME2 > SQLDATE > SQLTIME > SQLVARYCHAR
```

**Special cases:**

- If `SQLDECIMAL` survives: emit it with calculated `PRECISION` and `SCALE` attributes.
- If `SQLVARYCHAR` is chosen: compute `MAX_LENGTH` as:
  ```
  max_len = max(observed_max_byte_len * varchar_multiplier, min_varchar_len)
  ```
  Round up to nearest reasonable boundary (e.g. 50, 100, 255, 500, 1000, 4000, 8000).

- If the column had `has_nulls` → add `NULLABLE="YES"` to the `<COLUMN>` element.

### 5. Edge cases

| Scenario | Behavior |
|----------|----------|
| All values empty | Falls back to `SQLVARYCHAR(min_varchar_len)`, `NULLABLE="YES"` |
| Mixed integers + empty | Empty treated as NULL; narrowest int type chosen |
| Leading zeros (e.g. `00123`) | Eliminates integer types → falls to `SQLVARYCHAR` (preserves leading zeros) |
| Very long number strings | If ≥ 20 digits → eliminate integer candidates early (before trying parse) |
| Scientific notation (`1.5e3`) | Eliminates DECIMAL → falls to `SQLFLT8` |
| Currency symbols (`$1.23`) | Eliminates numeric → falls to `SQLVARYCHAR` (v1; v2 could add `SQLMONEY`) |
| Quoted field containing delimiter (`"a,b"`) | Handled by Python `csv` module; quotes stripped before type validation |
| BOM in file | Handled via `--encoding utf-8-sig` |
| Multi-line quoted fields | Handled by Python `csv` module |

---

## Output: XML Format File Structure

The tool writes an XML format file to `stdout` conforming to the Microsoft schema:

```xml
<?xml version="1.0"?>
<BCPFORMAT
    xmlns="http://schemas.microsoft.com/sqlserver/2004/bulkload/format"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">

    <RECORD>
        <FIELD ID="1" xsi:type="CharTerm" TERMINATOR="\t" MAX_LENGTH="12" />
        <FIELD ID="2" xsi:type="CharTerm" TERMINATOR="\t" MAX_LENGTH="50"
               COLLATION="SQL_Latin1_General_CP1_CI_AS" />
        <FIELD ID="3" xsi:type="CharTerm" TERMINATOR="\r\n" MAX_LENGTH="30"
               COLLATION="SQL_Latin1_General_CP1_CI_AS" />
    </RECORD>

    <ROW>
        <COLUMN SOURCE="1" NAME="DepartmentID" xsi:type="SQLINT" />
        <COLUMN SOURCE="2" NAME="Name" xsi:type="SQLVARYCHAR" LENGTH="50"
                NULLABLE="YES" />
        <COLUMN SOURCE="3" NAME="ModifiedDate" xsi:type="SQLDATETIME2" />
    </ROW>
</BCPFORMAT>
```

### FIELD element rules
- Always `xsi:type="CharTerm"` (CSV data is character-delimited)
- `TERMINATOR` = delimiter for all except the last field, which uses `line_terminator`
- `MAX_LENGTH` = computed max length for that column (used as safety bound)
- `COLLATION` = `"SQL_Latin1_General_CP1_CI_AS"` (default; configurable in v2)

### COLUMN element rules
- `SOURCE` = matches `<FIELD ID>`
- `NAME` = header value (sanitized: spaces→underscores, special chars stripped) or `colNNN` if no header
- `xsi:type` = inferred SQL type
- `LENGTH` = only for string types (`SQLVARYCHAR`, `SQLCHAR`, `SQLNCHAR`, `SQLNVARCHAR`, `SQLBINARY`, `SQLVARYBIN`)
- `PRECISION` / `SCALE` = only for `SQLDECIMAL` / `SQLNUMERIC`
- `NULLABLE` = `"YES"` if any empty/whitespace-only value seen

---

## Implementation Plan

### File structure

```
csv2fmt.py               # Single-file implementation — everything in one script
```

### Internal organization (sections within csv2fmt.py)

| Section | Role |
|---------|------|
| CLI / `main()` | Parse args, orchestrate: read → scan → infer → emit |
| `scan_csv()` | Open CSV with `csv.reader`, yield rows, handle encoding/quoting, extract headers |
| `ColumnProfile` | Dataclass + `validate()` + `final_type()` — candidate set narrowing |
| `detect_date_type()` | Try patterns against all non-null values; return `SQLDATE`, `SQLDATETIME2`, `SQLTIME`, or `None` |
| `emit_fmt()` | Take list of `ColumnProfile` and write complete XML format file to stdout |

### ColumnProfile state machine

```
class ColumnProfile:
    name: str                    # header or "colNNN"
    candidates: Set[SqlType]     # remaining candidate types
    has_nulls: bool              # any empty cell seen
    max_byte_length: int         # max raw byte length (for VARCHAR fallback)
    # Decimal tracking (only if SQLDECIMAL remains a candidate)
    max_precision: int           # max total digits
    max_scale: int               # max fractional digits
    # Date tracking
    date_samples: List[str]      # collected non-null date values (up to N)
```

### Phases

1. **Parse args** → config dict
2. **Scan CSV** → for each row, for each column, call `column.validate(value)`
3. **Finalize** → for each column, call `column.final_type()` → `(xsi_type, attributes)`
4. **Emit** → write XML to stdout

### Type narrowing in detail

`validate(value)` pseudocode:

```
def validate(value: str) -> None:
    value = value.strip()
    if not value:
        self.has_nulls = True
        return  # skip type validation for NULL

    # Track raw byte length
    self.max_byte_length = max(self.max_byte_length, len(value.encode('utf-8')))

    for t in list(self.candidates):
        if not TYPE_VALIDATORS[t](value, self):
            self.candidates.discard(t)
```

Type validators (each returns `bool`):

- `SQLBIT`: `value.lower() in {'0','1','true','false','yes','no'}`
- `SQLTINYINT`: `value.isdigit() and 0 <= int(value) <= 255` — but also check no leading zeros unless value is "0"
- `SQLSMALLINT`: int in [-32768, 32767], no leading zeros
- `SQLINT`: int in [-2**31, 2**31-1], no leading zeros
- `SQLBIGINT`: int in [-2**63, 2**63-1], no leading zeros, length < 20
- `SQLDECIMAL`: valid decimal (regex), update precision/scale trackers
- `SQLFLT8`: `float(value)` succeeds, value not in scientific notation (or is in scientific notation → eliminate DECIMAL)
- `SQLDATETIME/DATE/TIME`: delegated to `dateparser` (batch detection, not per-value)

**Performance note:** scanning every row, every column, every candidate is O(rows × cols × candidates). For large files, this is fine because:
- Candidates are eliminated quickly (most columns narrow to 1-2 candidates within first ~100 rows)
- `SQLVARYCHAR` is last-resort and cheap (just track length)
- The `--max-rows` option provides a safety valve

### Date detection approach

Instead of per-value validation (which would be slow and format-dependent), the date detector works in two passes:

1. **Collect** up to ~100 non-null sample values per column during scanning
2. **At finalize time**, try each date pattern against all samples. The first pattern where **every sample matches** determines the type.

---

## Tests (future / v2)

- Unit tests for each type validator
- Fixture CSV files with edge cases:
  - All integers → SQLINT
  - Mixed int + null → SQLINT NULLABLE
  - Leading zeros → SQLVARYCHAR
  - All dates → SQLDATETIME2
  - Mixed types in column → SQLVARYCHAR
  - Empty file
  - Single column
  - Unicode content

---

## Dependencies

**None** beyond Python stdlib (`csv`, `argparse`, `xml.etree.ElementTree`, `re`, `datetime`, `sys`).

---

## Open Questions for later

1. **`SQLMONEY` support?** Detect `$` prefix and 4 decimal places? (v2)
2. **`SQLNCHAR` / Unicode detection?** If column contains non-ASCII → use `NCharTerm` + `SQLNVARCHAR`? Adds complexity; v1 uses `SQLVARYCHAR` + `SQL_Latin1_General_CP1_CI_AS`.
3. **Configurable collation?** v2 option.
4. **`--sample-only` mode?** Only scan first N rows instead of all? Covered by `--max-rows`.
5. **Multiple date format detection?** Mix of `MM/DD/YYYY` and `DD/MM/YYYY` in same CSV — ambiguous, fall back to VARCHAR. v2 could add `--date-format` hint.
6. **Packaging?** `pip install csv2fmt` or `pyproject.toml` with entry point? (v2)
