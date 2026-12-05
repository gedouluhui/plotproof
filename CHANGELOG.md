# Changelog


## 0.1.0a4 — 2026-11-30

- Align public governance, bilingual quickstarts, issue templates, and documentation validation.
- Make CLI failures structured and fail closed, add explicit `--force` and rollback-safe paired
  report publication, and apply the same overwrite policy to demo evidence.
- Add the optional positive `max_d3_work` budget (default 1,000,000 declared operations) to the
  library and CLI. Over-budget runs skip all D3 pairs, mark D3 not assessed, emit a transparent
  `complexity_budget` record, and remain UNKNOWN unless ERROR/high-confidence FAIL dominates.
- Replace rectangle-union strip rescans with an exact O(m log m) coordinate-compressed segment-tree
  sweep, scale extreme axes independently, reject unrepresentable union areas, and pin all external CI Actions to full commit SHAs.
- Prevent alias-error overwrites and backup-name collisions, publish paired error evidence, suppress user stdout/stderr,
  structure argparse/check `SystemExit` failures, validate both demo controls, and report only remaining recovery backups.
- Include fill sorting/scanning and the exact m/2m/2m union-sort passes in the D3 estimate.
- Reject ambiguous Windows output components, isolate user output at OS-fd level, preserve rollback recovery names, and use an exact rational union sweep that cannot underflow mixed-scale evidence to false zero.
- Collect bounded local Unicode-cmap evidence for renderer-selected fonts, bind font files by SHA-256, and assess D4 without turning unavailable provenance into a missing-glyph pass.

## Unreleased

- Add a deterministic frozen-manifest holdout generator with pre-execution sample ID, PDF,
  source, label, code and runtime hashes; the seal excludes labels and records the lack of an
  independent custodian or human PDF-review session.
- Add a one-shot Windows-only holdout runner that refuses changed code/input/runtime evidence,
  retains full raw reports, and publishes pooled/per-class precision, recall, false-PASS,
  UNKNOWN and ERROR rates with 95% Wilson intervals. No detector threshold tuning is exposed.
- Correct package metadata to describe bounded local font-cmap evidence and run CI on `v*` tags.
- Record that v3 TDD exercised `H01.clean.s1` before sealing, burning the current manifest under
  B0 §6.6; add a fail-closed `BURNED` guard and make no holdout accuracy claim.

## 0.1.0a3 — 2026-11-29

- Add structured CLI errors, explicit force semantics, paired rollback-safe reports, OS-fd output isolation and strict Windows output-component checks.
- Replace rectangle-union rescans with an exact rational coordinate-compressed segment-tree sweep; reject unrepresentable areas and account for fill and union sorting in the D3 work budget.
- Validate clean and clipped demo controls before publication and preserve named recovery evidence on failed rollback.
- Reject positive exact union areas that underflow binary64, count full aligned witness/background scans in D3 work, and refuse destination identity changes after preflight.
- Remove partial backup copies after copy failures.
- Verify 432 tests with two Windows privilege skips, the 228-sample manifest and real demo outputs. D4 remains unassessed and no holdout accuracy is claimed.

## 0.1.0a2 — 2026-11-19

Fixes what a fresh install would have hit.

### Fixed

- `pypdfium2` is pinned to `5.8.0`, the interface the bounded reader and its protocol
  validation were written and verified against. A fresh install resolved 5.15.2, whose
  version objects and character-box behaviour differ, and every PDF read failed with
  `PDF worker returned invalid evidence`.
- `.gitattributes` forces LF for text files. A fresh Windows checkout converted the
  sources to CRLF, so two core mutation anchors could not be found and the mutation suite
  failed on CI while passing locally.

### Not changed

- Rules, thresholds, report schema, CLI and the assessed classes are unchanged from
  0.1.0a1. The 0.1.0a1 release is withdrawn because its wheel declared an open
  `pypdfium2` range and could install the incompatible version.


## 0.1.0a1 — 2026-11-19

First installable preview. Not a certified detector: no holdout run, no accuracy
figure, and `D4_missing_glyph` is never assessed.

### Added

- `plotproof.check_figure(fig)` — captures the figure's real save, reads the exported
  PDF in an owned process, and returns a class-scoped report.
- `plotproof` CLI with `demo` (clean and deliberately clipped samples) and `check`
  (a Python file exposing `figure()`), plus offline JSON and script-free HTML reports.
- Assembly layer (`plotproof/export.py`): source records from the CA1 capture inventory,
  filled records from real painted paths, and a page-origin-aware transform.
- Capture exposes the live source artists in ID order so assembly never has to guess
  which object produced a source ID.

### Changed

- The package is installable (`pyproject.toml`, console script) and pins
  Matplotlib 3.10.8, the runtime the capture layer is version-checked against.
- README rewritten around what is actually assessed, with the B0 design record kept as
  a pointer rather than the front page.

### Limits (unchanged by this release)

- D2 is assessed only when no image or collection was painted.
- Rotated text, mathtext, TeX, wrapped text, rasterized text and path effects force
  `UNKNOWN` or `ERROR`; they are never silently passed.
- The reader's POSIX path is not exercised by the release build.
