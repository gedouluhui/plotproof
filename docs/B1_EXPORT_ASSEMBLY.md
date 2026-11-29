# B1.5 assembly: from a live figure to a class-scoped report

Status: preview assembly, 2026-11-19. Governed by `CA1` for capture and by the frozen
B0 preregistration (§2 input contract, §4 evidence levels, §7.1 alignment) for the
rules. This document records what the assembly does, which decisions it forced, and
what it deliberately refuses to claim.

## Why an assembly layer exists

The core (`plotproof/core.py`) takes typed facts and returns a `CoreResult`. It never
opens a file and never touches Matplotlib. The capture layer (`CA1`) produces a real
save plus draw-order events. The reader (`pdf_input.py`) produces page geometry and one
`PdfChar` per extracted character. Nothing joined them, so no figure could be checked
end to end.

`plotproof/export.py` is that join. It is deliberately thin: it converts facts and makes
fail-closed decisions; it does not add a rule.

## Decisions that had to be made

1. **Source IDs must come from capture, not from a second traversal.** A save can
   register artists that a later walk does not see in the same order (tick labels get
   their text during draw; layout creates artists). `CapturedPdf.source_artists` exposes
   the registered objects in ID order, so assembly pairs each source with the exact
   object that produced it. Pairing by position in a fresh traversal produced visibly
   wrong boxes during development and is kept only as an explicit fallback that records
   `source_inventory_mismatch`.

2. **Text event boxes are PDF points.** `DrawEvent.bbox_pdf` is named for what it holds.
   The record needs a display-space box, so assembly uses
   `CapturedPdf.to_source_display`. Treating the event box as display pixels scaled every
   unit by 72/dpi a second time and produced `low_overlap` for every unit.

3. **Tick labels are resolved by identity over the figure's axes.** `Text.axes` is not
   populated for tick labels after a save. Without the tick term, out-of-view tick labels
   stay in the unit set with stale extents and depress coverage (measured: 3 of 18 units
   on a clean sample, ratio 0.78 instead of 1.00).

4. **Alpha is the renderer's, not the product of the getters.** The CA1 counterexample
   shows a forced-alpha fill rendering at 0.6 while the getters multiply to 0.36. Filled
   records therefore carry `facecolor_alpha = event.alpha.effective` with
   `artist_alpha = 1.0`, exactly the normalized-factor form CA1 sanctions.

5. **A patch that emits several painted pieces is not collapsed.** It is recorded as a
   capture limit (`multi_path_fill_unsupported`) instead of being reduced to its bounding
   rectangle, which could invent an occluder.

6. **Paint limits are scoped, not global.** An image or collection means the painted
   inventory is incomplete, so D2 cannot be assessed. It does not invalidate D1 or D3,
   which use character boxes and the page rectangle, not occluder geometry. The report
   lists `assessed` and `not_assessed` explicitly, and the state is recomputed over the
   assessed classes only. Hard limits (invalid geometry, ambiguous crop origin,
   non-rectangular clip, wrapped text) are still `ERROR`.

## Fail-closed CLI and paired publication

The CLI places loading, factory execution, checking, serialization and publication behind a
structured error boundary. Exit 2 emits `{"status":"ERROR","error":{"code":"...","message":"..."}}`
on stdout without tracebacks, arbitrary exception text or private absolute paths. User
`SystemExit` is structured during import/factory/check execution; `KeyboardInterrupt` is not caught.
User import/factory/check stdout and stderr are discarded at Python and OS-fd level, including inherited child handles. Safe `--json`/`--html` destinations receive
the error JSON and a minimal escaped ERROR page as a pair when possible; preflight/argument
failures remain stdout-only so they cannot overwrite a refused alias.

Before loading/checking, all output destinations are preflighted. Symlinks, non-files, aliases
of the input module (resolved paths and `samefile`, including hardlinks), and JSON/HTML aliases
are refused, including ambiguous Windows trailing-dot/space/reserved components. Existing files require explicit `--force`. Backup names are reserved during preflight,
so an output cannot collide with another output's recovery path. All report text is staged first;
existing targets are copied to `<target>.plotproof-backup`, then atomically replaced per file in
order. Ordinary publication failure rolls back all published targets. Successful rollback removes
backups; rollback failure retains and reports only backups that still exist and raises `OUTPUT_ROLLBACK_FAILED`.
This is recoverable ordinary-failure behavior, **not crash atomicity**. Demo preflights and stages
both controls together, requires clean PASS plus clipped FAIL before publication, and uses the same force/backup/rollback mechanism.

## D3 complexity budget and union geometry

`check_figure` and pure `check_core` accept optional positive integer `max_d3_work`, default
1,000,000; the CLI exposes `--max-d3-work`. Validation happens before capture/accounting.
After alignment, `estimate_d3_work` computes in O(n + fills):

```text
pairs = n*(n-1)/2
operand_work = (n-1)*sum(c_i)
intersection_work = (sum(c_i)^2-sum(c_i^2))/2
union_sort_work = (n-1)*sum(sort_work(c_i) + 2*sort_work(2*c_i))
cut_union_work = pairs*(sort_work(max(c_i)^2) + 2*sort_work(2*max(c_i)^2))
fill_work = pairs*(fill_count + sort_work(fill_count))
estimated_work = pairs + operand_work + intersection_work + union_sort_work
                 + cut_union_work + fill_work + 32*pairs
```

`c_i` is the aligned character-box count, or one for an unaligned source box. The estimate is a
declared operation budget, not a runtime prediction. An estimate strictly greater than the limit
skips the entire D3 pair loop and records components, pair count, limit, formula and reason in
`complexity_budget`. Equality executes D3. D1/D2 results remain, D3 is removed from `assessed` and
added to `not_assessed`, and `_state` returns UNKNOWN unless ERROR or a high-confidence FAIL
correctly dominates. D4 remains assessed with bounded local cmap evidence; unavailable
font provenance is explicit UNKNOWN evidence rather than a missing-glyph claim.

`geometry.union_area` uses exact rational coordinate compression plus a range-add/covered-length segment tree,
O(m log m). Rational coordinates prevent mixed-scale underflow and intermediate overflow; unrepresentable
or underflow-to-zero nonzero area raises instead of returning false finite evidence.
Independent integer/fractional cell oracles, duplicates, touching boxes, extreme finite coordinates,
randomized inputs and an operation-count regression protect the replacement.

## What the assembly does not do

- Font cmap collection is bounded to renderer-selected local files and hash-bound in the
  report. Missing, malformed or over-budget provenance makes D4 UNKNOWN; it never becomes
  a missing-glyph PASS.
- No image/collection geometry, so D2 is skipped whenever one is painted.
- No claim of a §11 report: the fields are a subset, and no benchmark sample is touched.

## Verification

`tests/test_export.py` (6 tests) exercises the real save, the real reader and the real
core:

- a clean bar chart reaches `PASS` with coverage 1.0 and no findings;
- an annotation that starts inside the page and runs past the right edge produces exactly
  one high-confidence D1 finding whose reported box extends past the page width;
- a figure with an added rectangle reports `D2_occluded_text` as not assessed;
- the report serialises to JSON and the HTML contains no script;
- a figure without an Agg canvas raises `CheckError` instead of guessing;
- the demo CLI writes both reports and returns 0.

Task 4 adds `tests/test_cli_errors.py`, `tests/test_output_alias.py`,
`tests/test_complexity_budget.py`, and independent geometry sweep regressions. These exercise the
real CLI/publication/core paths; fault injection is limited to ordinary filesystem failures.
The final 0.1.0a3 gate ran **432 tests with two Windows privilege skips**. The benchmark
manifest passed with 228 samples (114 holdout), and the real demo returned clean `PASS` and
clipped `FAIL` before publishing both reports. The suite includes strict CLI/publication,
Windows alias, low-level output, complexity-budget and exact-geometry regressions. These are
regression and fixture checks, not a holdout detector result; the holdout remains unopened.
