# TODO — csv2fmt

> Derived from `PLAN.md`. Check off items as implemented.

---

## Phase 1: Scaffold

- [ ] **Rename `main.py` → `csv2fmt.py`** or replace with proper single-file skeleton
- [ ] **CLI / `main()`** — argparse setup with all options:
  - `-d` / `--delimiter` (default `,`)
  - `-q` / `--quotechar` (default `"`)
  - `-l` / `--line-terminator` (default `\r\n`)
  - `-H` / `--has-header` (default `false`)
  - `--max-rows` (default `0` = unlimited)
  - `--varchar-multiplier` (default `1.5`)
  - `--min-varchar-len` (default `50`)
  - `--encoding` (default `utf-8`)
  - `-v` / `--verbose`
  - positional `csv_file`
  - Exit 2 on bad args (argparse handles this)

---

## Phase 2: Type system & validators

- [ ] **Define `SqlType` enum** with all candidates in priority chain:
  `SQLBIT > SQLTINYINT > SQLSMALLINT > SQLINT > SQLBIGINT > SQLDECIMAL > SQLFLT8 > SQLDATETIME2 > SQLDATE > SQLTIME > SQLVARYCHAR`
- [ ] **Type validator functions** (each returns `bool`):
  - [ ] `SQLBIT` — `{0,1,true,false,yes,no}` (case-insensitive)
  - [ ] `SQLTINYINT` — int in [0,255], no leading zeros except `"0"`
  - [ ] `SQLSMALLINT` — int in [-32768,32767], no leading zeros
  - [ ] `SQLINT` — int in [-2^31, 2^31−1], no leading zeros
  - [ ] `SQLBIGINT` — int in [-2^63, 2^63−1], no leading zeros, len < 20
  - [ ] `SQLDECIMAL` — valid decimal regex (sign, digits, optional dot)
  - [ ] `SQLFLT8` — `float()` succeeds (only reached if DECIMAL eliminated)
  - [ ] `SQLDATETIME2` / `SQLDATE` / `SQLTIME` — delegated to date detector (Phase 4)

---

## Phase 3: ColumnProfile

- [ ] **`ColumnProfile` dataclass** with fields:
  - `name: str`
  - `candidates: set[SqlType]` (starts with all)
  - `has_nulls: bool` (default `False`)
  - `max_byte_length: int` (for VARCHAR fallback)
  - `max_precision: int` / `max_scale: int` (DECIMAL tracking)
  - `date_samples: list[str]` (up to ~100 non-null values for batch date detection)
- [ ] **`validate(value: str)` method** — value stripping, null tracking, candidate elimination
- [ ] **`final_type() -> tuple[SqlType, dict]` method** — pick surviving candidate, return type + XML attributes (LENGTH, PRECISION, SCALE, NULLABLE)
- [ ] **VARCHAR MAX_LENGTH rounding** — ceiling to nearest boundary:
  `50, 100, 255, 500, 1000, 4000, 8000`

---

## Phase 4: Date detection

- [ ] **`detect_date_type(samples: list[str]) -> SqlType | None`**
  - Try patterns in order: `YYYY-MM-DD`, `YYYY-MM-DD HH:MM:SS`, `YYYY-MM-DD HH:MM:SS.fff`, ISO 8601, `HH:MM:SS`, `HH:MM:SS.fff`
  - First pattern where **all** samples match → return corresponding `SqlType`
  - If no pattern matches all → return `None` (column falls through to other candidates)
  - Prefer most specific: `SQLDATETIME2` > `SQLDATE` > `SQLTIME`

---

## Phase 5: CSV scanning

- [ ] **`scan_csv()`** — open file with `csv.reader`, handle encoding, extract headers
  - Respect `--has-header` (first row = header names, or auto-generate `col001`…`colNNN`)
  - Yield rows; apply `--max-rows` cap
  - Strip quotes and whitespace from each cell
  - For each column, call `ColumnProfile.validate(value)`

---

## Phase 6: XML emission

- [ ] **`emit_fmt()`** — take profiles and write complete XML to stdout
  - Generate `<FIELD>` elements (always `xsi:type="CharTerm"`)
  - Last field uses `line_terminator`; others use delimiter
  - Compute `MAX_LENGTH` for each field
  - `<COLUMN>` elements with `SOURCE`, `NAME`, `xsi:type`, and optional `LENGTH`/`PRECISION`/`SCALE`/`NULLABLE`
  - `COLLATION="SQL_Latin1_General_CP1_CI_AS"` on string columns
  - Sanitize header names: spaces → underscores, strip special chars

---

## Phase 7: Polish & edge cases

- [ ] Wire all phases into `main()`: parse → scan → finalize → emit
- [ ] `--verbose` mode: per-column type-decision trace to stderr
- [ ] Handle edge cases from PLAN.md:
  - All-empty column → `SQLVARYCHAR`, NULLABLE
  - Leading zeros → eliminate integers, fall to VARCHAR
  - Very long number strings (≥20 digits) → skip int parse
  - Scientific notation → eliminate DECIMAL, fall to FLT8
  - Currency symbols → eliminate numeric, fall to VARCHAR
  - Quoted fields with embedded delimiters (handled by `csv` module)
  - BOM files via `--encoding utf-8-sig`
  - Empty file / single column
- [ ] Run `uvx ruff check csv2fmt.py` and `uvx ruff format csv2fmt.py`

---

## Phase 8: Tests (future / v2)

- [ ] Fixture CSV files under `tests/fixtures/`:
  - all ints, mixed int + null, leading zeros, all dates, mixed types
- [ ] Unit tests for each type validator
- [ ] Integration tests: CSV → stdout XML comparison
- [ ] `uv run pytest` pass

---

## Phase 9: Packaging & docs (future / v2)

- [ ] Fill in `README.md` with usage examples
- [ ] Entry point in `pyproject.toml`
- [ ] `pip install` support
