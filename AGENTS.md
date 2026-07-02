# Agent Rules — csv2fmt

> CSV to SQL Server XML format file generator.
> **Design:** `PLAN.md` — full design, algorithm, and output schema.
> **Tasks:** `TODO.md` — implementation checklist.
> Always consult both before starting work.

## Tooling

- **Runtime:** Python via `uv`. `.python-version` pins the version.
  - `uv run python csv2fmt.py [ARGS]`
  - `uv run pytest`
- **Lint/format:** `ruff` (not a project dep; run via `uvx`):
  - `uvx ruff format csv2fmt.py` and `uvx ruff check csv2fmt.py` (default config)

## Project structure

Single file: `csv2fmt.py`. Tests under `tests/`, fixtures under `examples/` or `tests/fixtures/`, bugs as `bugs/BUG-NNN.md`. No sub-packages, `src/` layouts, or extra modules.

## Code conventions

- **Types:** Every function/method gets full annotations. `from __future__ import annotations` at top. Prefer `| None` over `Optional`.
- **Functions:** Keep under ~40 lines. Extract helpers. Return early, avoid deep nesting.
- **Naming:** `snake_case` (functions/vars), `PascalCase` (classes/type aliases/TypedDict), `UPPER_SNAKE` (module constants).
- **Docstrings:** Every public function/class. Google-style or NumPy-style — pick one, stay consistent.
- **No dead code** — no commented-out blocks. Never write to stdout except the XML output. Diagnostics go to stderr via `logging` or `print(..., file=sys.stderr)`.

## Dependencies

**Python stdlib only.** Prefer `csv`, `argparse`, `xml.etree.ElementTree`, `re`, `datetime`, `sys`, `logging`, `pathlib`, `io`. Zero PyPI packages; third-party features go in v2+.

## Error handling

| Case | Exit code | Output |
|------|-----------|--------|
| Fatal user error (file missing, bad encoding, etc.) | `1` | Message to **stderr** |
| CLI argument error | `2` | Let `argparse` handle |
| `--verbose` type-trace | — | **stderr** only |
| XML format file | — | **stdout** exclusively |

Use context managers / `try`/`finally` for file handles. Don't swallow errors.

## When making changes

1. Re-read the relevant section of `PLAN.md`.
2. Verify no single-file or zero-dep violations.
3. Edit `csv2fmt.py` only (unless tests/docs).
4. Run `uvx ruff check csv2fmt.py` and fix issues.
5. Commit with a short but descriptive message (e.g. `fix: correct SQLBIT validation for uppercase values`).
