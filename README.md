# csv2fmt — CSV to SQL Server XML Format File

Generate a SQL Server XML format file (`.fmt`) from a CSV — scans every row,
infers the **smallest fitting SQL data type** for each column, and writes the
result to stdout. Compatible with `OPENROWSET(BULK ...)`, `BULK INSERT`, and
`bcp`.

## Quick start

```bash
# Clone and cd into the repo
git clone ... && cd csv2fmt

# One-off run (Python 3.14+ required)
uv run python csv2fmt.py data.csv > data.fmt

# With a header row and verbose type trace
uv run python csv2fmt.py data.csv -H -v 2>debug.log > data.fmt
```

**Requirements:** Python ≥ 3.14 and [uv](https://docs.astral.sh/uv/). No PyPI
dependencies — stdlib only.

## Usage

```
csv2fmt [OPTIONS] <csv_file>
```

| Option | Default | Description |
|--------|---------|-------------|
| `-d`, `--delimiter` | `,` | Field delimiter (supports `\t`, `\\`, `\xNN`, etc.) |
| `-q`, `--quotechar` | `"` | Quote character (supports escapes) |
| `-l`, `--line-terminator` | `\r\n` | Row terminator (use `\n` for Unix files) |
| `-H`, `--has-header` | `false` | First row is a header (used as `COLUMN` NAME) |
| `--max-rows N` | `0` (all) | Scan only the first N data rows |
| `--varchar-multiplier X` | `1.5` | Multiply observed max length for VARCHAR safety margin |
| `--min-varchar-len N` | `50` | Floor VARCHAR length in bytes |
| `--encoding` | `utf-8` | File encoding (`utf-8-sig` for BOM files) |
| `-v`, `--verbose` | `false` | Print per-column type-decision trace to stderr |

## Examples

```bash
# TSV file (tab-delimited)
csv2fmt data.tsv -d $'\t'

# Pipe-delimited, Unix line endings
csv2fmt data.psv -d '|' -l '\n'

# With header row — column names come from the header
csv2fmt employees.csv -H

# Tight VARCHAR headroom (1.2×)
csv2fmt data.csv --varchar-multiplier 1.2

# Large file — scan only first 10 000 rows for speed
csv2fmt giant.csv --max-rows 10000

# Excel-exported CSV with BOM
csv2fmt export.csv -H --encoding utf-8-sig

# Debug type inference decisions
csv2fmt mystery.csv -H -v 2>trace.log > out.fmt
```

## What it does

1. **Scan** every cell in the CSV.
2. **Eliminate** type candidates as soon as a value fails validation
   (e.g. `abc` kills `SQLINT`, leading zeros kill all integer types).
3. **Pick** the first surviving candidate in priority order:

   ```
   SQLBIT > SQLTINYINT > SQLSMALLINT > SQLINT > SQLBIGINT >
   SQLDECIMAL > SQLFLT8 > SQLDATETIME2 > SQLDATE > SQLTIME > SQLVARYCHAR
   ```

4. **Emit** a standard Microsoft XML format file to stdout.

Empty cells are treated as `NULL` and tracked separately — the column gets
`NULLABLE="YES"` if any null is seen.

## Output

xml2fmt writes a `<BCPFORMAT>` document with a `<RECORD>` section (describes
the raw file layout) and a `<ROW>` section (maps each field to a SQL column):

```xml
<?xml version="1.0"?>
<BCPFORMAT
    xmlns="http://schemas.microsoft.com/sqlserver/2004/bulkload/format"
    xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
    <RECORD>
        <FIELD ID="1" xsi:type="CharTerm" TERMINATOR="," MAX_LENGTH="12" />
        <FIELD ID="2" xsi:type="CharTerm" TERMINATOR="\r\n" MAX_LENGTH="50"
               COLLATION="SQL_Latin1_General_CP1_CI_AS" />
    </RECORD>
    <ROW>
        <COLUMN SOURCE="1" NAME="id" xsi:type="SQLINT" />
        <COLUMN SOURCE="2" NAME="name" xsi:type="SQLVARYCHAR" LENGTH="50"
                NULLABLE="YES" />
    </ROW>
</BCPFORMAT>
```

Use the generated file directly in SQL Server:

```sql
BULK INSERT MyTable
FROM '/path/to/data.csv'
WITH (FORMATFILE = '/path/to/data.fmt');
```

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success — XML written to stdout |
| `1` | Fatal user error (file missing, bad encoding, etc.) — message on stderr |
| `2` | CLI argument error (handled by argparse) |

## Project layout

```
csv2fmt.py          # Single-file implementation — everything in one script
PLAN.md             # Detailed design doc, algorithm, and output schema
TODO.md             # Implementation checklist
AGENTS.md           # Agent rules (tooling, conventions, error handling)
tests/              # Test suite (future / v2)
pyproject.toml      # Project metadata and build config
```
