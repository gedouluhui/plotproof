"""Shared validation, sealing and metrics for the PlotProof holdout.

This module is deliberately stdlib-only at import time. The pinned scientific
stack is imported only when recording or validating an execution environment.
"""

from __future__ import annotations

import json
import math
import sys
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CLASSES = ("clipped_text", "occluded_text", "overlapping_text", "missing_glyph")

# The sealed pipeline reads the v3 preregistration. benchmark/manifest.json is the
# superseded v2 freeze: it is retained byte-for-byte as the record of the burned
# holdout and is never used to generate, seal or execute a fixture again.
MANIFEST_PATH = ROOT / "benchmark" / "manifest-v3.json"

# A seal can only be confirmatory when a human reviewed every PDF label. The
# machine tier exists so the pipeline can be smoke-tested without pretending a
# review happened; anything sealed that way is non-confirmatory by construction.
SEAL_STATUS_HUMAN = "human_reviewed"
SEAL_STATUS_MACHINE = "machine_sealed_unreviewed"
SEAL_STATUSES = (SEAL_STATUS_HUMAN, SEAL_STATUS_MACHINE)
CONFIRMATORY_SEAL_STATUSES = (SEAL_STATUS_HUMAN,)

BURN_MARKER = "BURNED"
BURN_STATUS_PRE_SEAL = "BURNED_FOR_CONFIRMATORY_USE"
BURN_STATUS_CONSUMED = "BURNED_BY_SINGLE_PIPELINE_RUN"

FONT_PATH = ROOT / ".fonts" / "NotoSansCJKsc-Regular.otf"
FONT_SHA256 = "2c76254f6fc379fddfce0a7e84fb5385bb135d3e399294f6eeb6680d0365b74b"
EXPECTED_ENVIRONMENT = {
    "python": "3.12.3",
    "matplotlib": "3.10.8",
    "pypdfium2": "5.8.0",
    "pdfium": "149.0.7825.0",
    "numpy": "2.4.6",
    "fonttools": "4.61.1",
    "pillow": "12.2.0",
    "cjk_font_sha256": FONT_SHA256,
}
CODE_FILES = (
    "benchmark/manifest-v3.json",
    "benchmark/holdout.py",
    "benchmark/generate_holdout.py",
    "benchmark/run_holdout.py",
)
MANIFEST_KEY = MANIFEST_PATH.relative_to(ROOT).as_posix()
VARIANT_CLASSES = {
    "clip": "clipped_text",
    "occlude": "occluded_text",
    "overlap": "overlapping_text",
    "missing_glyph": "missing_glyph",
}


class HoldoutError(ValueError):
    """A sealed-holdout precondition failed."""

    def __init__(self, code: str, message: str):
        self.code = code
        self.message = message
        super().__init__(message)


def emit_error(error: HoldoutError) -> int:
    print(json.dumps({"status": "ERROR", "error": {
        "code": error.code, "message": error.message,
    }}, indent=2))
    return 2


def require_windows(platform_name: str | None = None) -> None:
    if (platform_name or sys.platform) != "win32":
        raise HoldoutError("PLATFORM_NOT_PINNED",
                           "The sealed holdout must run on Windows (win32).")


def sha256_file(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_json(value: Any) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def write_json(path: Path, value: Any) -> None:
    path.write_bytes(canonical_json(value))


def pinned_environment() -> dict[str, str]:
    """Record the complete runtime identity used by generation and execution."""
    import platform

    import fontTools
    import matplotlib
    import numpy
    import PIL
    import pypdfium2

    return {
        "python": platform.python_version(),
        "matplotlib": matplotlib.__version__,
        "pypdfium2": str(pypdfium2.PYPDFIUM_INFO),
        "pdfium": str(pypdfium2.PDFIUM_INFO),
        "numpy": numpy.__version__,
        "fonttools": fontTools.__version__,
        "pillow": PIL.__version__,
        "cjk_font_sha256": sha256_file(FONT_PATH) if FONT_PATH.is_file() else "missing",
    }


def validate_environment(environment: dict[str, str], *,
                         platform_name: str | None = None) -> None:
    require_windows(platform_name)
    if environment != EXPECTED_ENVIRONMENT:
        differences = {
            key: {"expected": EXPECTED_ENVIRONMENT.get(key), "actual": environment.get(key)}
            for key in sorted(set(EXPECTED_ENVIRONMENT) | set(environment))
            if environment.get(key) != EXPECTED_ENVIRONMENT.get(key)
        }
        raise HoldoutError("ENVIRONMENT_NOT_PINNED",
                           "holdout environment is not the frozen Windows runtime: "
                           + json.dumps(differences, sort_keys=True))


def code_fingerprint() -> dict[str, str]:
    """Hash detector, generator, evaluator and manifest source bytes."""
    paths = [ROOT / relative for relative in CODE_FILES]
    paths.extend(sorted((ROOT / "plotproof").glob("*.py")))
    return {path.relative_to(ROOT).as_posix(): sha256_file(path) for path in paths}


def expand_samples(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    """Return sample records, expanding a preregistration declaration if needed.

    A v2-style manifest lists every sample explicitly. A v3-style preregistration
    declares templates, variants and seeds and materializes the same records here,
    so the declared fixture list stays the single source of truth.
    """
    if isinstance(manifest.get("samples"), list):
        return list(manifest["samples"])
    seeds = manifest["seeds"]
    records: list[dict[str, Any]] = []
    for template in manifest["templates"]:
        for variant in manifest["variants"]:
            for seed in seeds["clean"] if variant == "clean" else seeds["defect"]:
                records.append({
                    "id": f"{template['id']}.{variant}.s{seed}",
                    "template_id": template["id"],
                    "family": template["family"],
                    "split": template["split"],
                    "variant": variant,
                    "seed": seed,
                    "target_role": template["target_role"],
                    "defect_class": None if variant == "clean" else VARIANT_CLASSES[variant],
                    "expected_state": "PASS" if variant == "clean" else "FAIL",
                })
    for counter in manifest["counterexamples"]:
        records.append({
            "id": f"{counter['id']}.counterexample",
            "counterexample_id": counter["id"],
            "family": counter["family"],
            "split": counter["split"],
            "variant": "counterexample",
            "seed": None,
            "target_role": None,
            "defect_class": None,
            "expected_state": counter["expected_state"],
        })
    return records


def holdout_sample_ids(manifest: dict[str, Any]) -> list[str]:
    sample_ids = sorted(str(item["id"]) for item in expand_samples(manifest)
                        if item.get("split") == "holdout")
    if len(sample_ids) != 114 or len(set(sample_ids)) != 114:
        raise HoldoutError("HOLDOUT_PLAN_INVALID",
                           "frozen manifest must contain exactly 114 unique holdout samples")
    return sample_ids


def wilson_interval(successes: int, total: int) -> tuple[float, float] | None:
    if total == 0:
        return None
    if not 0 <= successes <= total:
        raise ValueError("successes must be between zero and total")
    z = 1.96
    proportion = successes / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = z * math.sqrt(proportion * (1 - proportion) / total
                           + z * z / (4 * total * total)) / denominator
    return max(0.0, center - margin), min(1.0, center + margin)


def _proportion(numerator: int, denominator: int) -> dict[str, Any]:
    interval = wilson_interval(numerator, denominator)
    return {
        "numerator": numerator,
        "denominator": denominator,
        "estimate": None if denominator == 0 else numerator / denominator,
        "wilson_95": None if interval is None else list(interval),
    }


def _iou(a: Any, b: Any) -> float:
    if not isinstance(a, (list, tuple)) or not isinstance(b, (list, tuple)):
        return 0.0
    if len(a) != 4 or len(b) != 4:
        return 0.0
    x0, y0 = max(float(a[0]), float(b[0])), max(float(a[1]), float(b[1]))
    x1, y1 = min(float(a[2]), float(b[2])), min(float(a[3]), float(b[3]))
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    area_a = max(0.0, float(a[2]) - float(a[0])) * max(0.0, float(a[3]) - float(a[1]))
    area_b = max(0.0, float(b[2]) - float(b[0])) * max(0.0, float(b[3]) - float(b[1]))
    union = area_a + area_b - intersection
    return intersection / union if union > 0 else 0.0


def _finding_key(finding: dict[str, Any]) -> tuple[Any, ...]:
    related = finding.get("related_source_object_id")
    source = finding.get("source_object_id")
    if finding.get("defect_class") == "overlapping_text" and source is not None and related is not None:
        source, related = sorted((source, related))
    box = finding.get("box_pdf_points")
    rounded = tuple(round(float(value), 1) for value in box) if isinstance(box, (list, tuple)) else None
    return (finding.get("sample_id"), finding.get("defect_class"), source, related,
            finding.get("rule_id"), rounded)


def summarize_outcomes(labels: list[dict[str, Any]],
                       outcomes: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute preregistered pooled and per-class metrics from raw outcomes."""
    references = [item for item in labels if item.get("expected_state") == "FAIL"]
    by_sample: dict[str, list[dict[str, Any]]] = {}
    for reference in references:
        by_sample.setdefault(str(reference["sample_id"]), []).append(reference)
    matched_references: set[tuple[Any, ...]] = set()
    predicted_counts = {name: 0 for name in CLASSES}
    true_positive_counts = {name: 0 for name in CLASSES}
    false_positive_counts = {name: 0 for name in CLASSES}
    seen_findings: set[tuple[Any, ...]] = set()
    false_pass_counts = {name: 0 for name in CLASSES}
    reference_counts = {name: 0 for name in CLASSES}
    decidable_reference_counts = {name: 0 for name in CLASSES}
    decidable_tp_counts = {name: 0 for name in CLASSES}
    for reference in references:
        name = reference.get("defect_class")
        if name in reference_counts:
            reference_counts[name] += 1

    outcome_by_id = {str(item["sample_id"]): item for item in outcomes}
    if len(outcome_by_id) != len(outcomes) or set(outcome_by_id) != {str(x["sample_id"]) for x in labels}:
        raise HoldoutError("OUTCOMES_INVALID",
                           "raw outcomes must contain each sealed sample exactly once")

    for label in labels:
        sample_id = str(label["sample_id"])
        outcome = outcome_by_id[sample_id]
        state = outcome.get("state")
        if state not in {"PASS", "FAIL", "UNKNOWN", "ERROR"}:
            raise HoldoutError("OUTCOMES_INVALID", f"sample {sample_id}: invalid state {state!r}")
        name = label.get("defect_class")
        if label.get("expected_state") == "FAIL":
            if state == "PASS" and name in false_pass_counts:
                false_pass_counts[name] += 1
            if state in {"PASS", "FAIL"} and name in decidable_reference_counts:
                decidable_reference_counts[name] += 1
        for finding in outcome.get("findings", []):
            if finding.get("confidence") != "high":
                continue
            key = _finding_key({**finding, "sample_id": sample_id})
            if key in seen_findings:
                continue
            seen_findings.add(key)
            predicted = finding.get("defect_class")
            if predicted not in predicted_counts:
                continue
            predicted_counts[predicted] += 1
            candidates = [reference for reference in by_sample.get(sample_id, [])
                          if reference.get("defect_class") == predicted
                          and (str(reference["sample_id"]), predicted,
                               reference.get("source_object_id"),
                               reference.get("related_source_object_id")) not in matched_references]
            source = finding.get("source_object_id")
            related = finding.get("related_source_object_id")
            match = None
            for reference in candidates:
                ref_source = reference.get("source_object_id")
                ref_related = reference.get("related_source_object_id")
                if predicted == "overlapping_text":
                    if source is not None and related is not None and ref_source is not None and ref_related is not None:
                        if sorted((source, related)) == sorted((ref_source, ref_related)):
                            match = reference
                            break
                elif related is None and ref_related is None:
                    if source is not None and source == ref_source:
                        match = reference
                        break
                    if source is None and _iou(finding.get("box_pdf_points"),
                                               reference.get("source_bbox_pdf_points")) >= 0.50:
                        match = reference
                        break
            if match is None:
                false_positive_counts[predicted] += 1
            else:
                true_positive_counts[predicted] += 1
                matched_references.add((str(match["sample_id"]), predicted,
                                        match.get("source_object_id"),
                                        match.get("related_source_object_id")))
                if state in {"PASS", "FAIL"}:
                    decidable_tp_counts[predicted] += 1

    def class_row(name: str) -> dict[str, Any]:
        tp = true_positive_counts[name]
        return {
            "precision": _proportion(tp, predicted_counts[name]),
            "recall": _proportion(tp, reference_counts[name]),
            "conditional_recall": _proportion(decidable_tp_counts[name],
                                               decidable_reference_counts[name]),
            "false_pass_rate": _proportion(false_pass_counts[name], reference_counts[name]),
            "true_positives": tp,
            "false_positives": false_positive_counts[name],
            "references": reference_counts[name],
            "false_passes": false_pass_counts[name],
        }

    states = [item.get("state") for item in outcomes]
    total = len(outcomes)
    expected_defects = len(references)
    expected_clean = [item for item in labels if item.get("expected_state") != "FAIL"]
    clean_fail = sum(outcome_by_id[str(item["sample_id"])].get("state") == "FAIL"
                     for item in expected_clean)
    clean_pass = sum(outcome_by_id[str(item["sample_id"])].get("state") == "PASS"
                     for item in expected_clean)
    coverage_values = []
    zero_unit_samples = 0
    for item in outcomes:
        report = item.get("report") or {}
        total_units = report.get("source_units_total")
        ratio = (report.get("coverage") or {}).get("ratio")
        if total_units == 0:
            zero_unit_samples += 1
        if isinstance(total_units, int) and total_units > 0 and isinstance(ratio, (int, float)):
            coverage_values.append(float(ratio))
    alignment_coverage = {
        "numerator": sum(coverage_values),
        "denominator": len(coverage_values),
        "estimate": (sum(coverage_values) / len(coverage_values)
                     if coverage_values else None),
        "wilson_95": None,
        "aggregation": "macro_mean_per_sample",
    }
    total_tp = sum(true_positive_counts.values())
    return {
        "pooled": {
            "precision": _proportion(total_tp, sum(predicted_counts.values())),
            "recall": _proportion(total_tp, expected_defects),
            "conditional_recall": _proportion(sum(decidable_tp_counts.values()),
                                               sum(decidable_reference_counts.values())),
            "false_pass_rate": _proportion(sum(false_pass_counts.values()), expected_defects),
            "unknown_rate": _proportion(states.count("UNKNOWN"), total),
            "error_rate": _proportion(states.count("ERROR"), total),
            "clean_or_legal_pass_rate": _proportion(clean_pass, len(expected_clean)),
            "clean_or_legal_pass_count": clean_pass,
            "clean_or_legal_fail_count": clean_fail,
            "alignment_coverage": alignment_coverage,
            "zero_unit_samples": zero_unit_samples,
            "state_counts": {state: states.count(state)
                             for state in ("PASS", "FAIL", "UNKNOWN", "ERROR")},
        },
        "per_class": {name: class_row(name) for name in CLASSES},
    }


def _safe_artifact(root: Path, relative: Any) -> Path:
    if not isinstance(relative, str) or not relative:
        raise HoldoutError("SEAL_INVALID", "artifact path must be a non-empty string")
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts:
        raise HoldoutError("SEAL_INVALID", f"unsafe artifact path: {relative!r}")
    target = (root / path).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        raise HoldoutError("SEAL_INVALID", f"artifact escapes holdout directory: {relative!r}") from None
    return target


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    """Read the frozen v3 preregistration (or an explicit path)."""
    target = Path(path) if path is not None else MANIFEST_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def read_burn_marker(holdout_dir: Path) -> dict[str, str] | None:
    """Return the parsed BURNED record, or None when no marker exists."""
    path = holdout_dir / BURN_MARKER
    if not path.is_file():
        return None
    record: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            record[key.strip()] = value.strip()
    return record


def write_burn_marker(holdout_dir: Path, *, status: str, cause: str,
                      consequence: str) -> dict[str, str]:
    """Write the one-shot marker that makes every later run refuse this holdout."""
    record = {
        "status": status,
        "rule": "B0_PREREGISTRATION_SECTION_6.6",
        "manifest": MANIFEST_PATH.relative_to(ROOT).as_posix(),
        "manifest_sha256": sha256_file(MANIFEST_PATH),
        "cause": " ".join(cause.split()),
        "detected_at_utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "consequence": " ".join(consequence.split()),
        "threshold_tuning_after_detection": "none",
    }
    lines = [f"{key}={value}" for key, value in record.items()]
    (holdout_dir / BURN_MARKER).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return record


def confirmatory_verdict(seal: dict[str, Any], gate_results: dict[str, Any],
                         burn: dict[str, str] | None) -> dict[str, Any]:
    """Decide, fail-closed, whether a run may be described as a confirmatory result."""
    reasons: list[str] = []
    status = seal.get("label_review_status")
    if status not in CONFIRMATORY_SEAL_STATUSES:
        reasons.append(
            f"seal label_review_status is {status!r}; no human PDF label review was recorded, "
            "so labels are machine-generated and unverified")
    if not seal.get("reviewed_by"):
        reasons.append("no named human reviewer is bound in the seal")
    unimplemented = gate_results.get("not_implemented") or []
    if unimplemented:
        reasons.append("preregistered gates are not implemented: " + ", ".join(unimplemented))
    if gate_results.get("all_pass") is not True:
        reasons.append("the aggregate gate verdict is not a pass")
    if burn is not None:
        reasons.append(f"the holdout is marked {burn.get('status', 'BURNED')}")
    confirmatory = not reasons
    return {
        "confirmatory": confirmatory,
        "result_label": "CONFIRMATORY" if confirmatory else "NONCONFIRMATORY",
        "nonconfirmatory_reasons": reasons,
    }


def validate_review_log(review_log: Any, expected_ids: set[str]) -> None:
    """Validate correction metadata without accepting any label text."""
    if not isinstance(review_log, list):
        raise HoldoutError("LABEL_REVIEW_INVALID", "label review log must contain an array")
    required = {"sample_id", "old_label_sha256", "new_label_sha256", "reason_code", "at_utc"}
    for entry in review_log:
        if not isinstance(entry, dict) or set(entry) != required:
            raise HoldoutError("LABEL_REVIEW_INVALID",
                               "label review log entries must contain correction metadata only")
        if entry["sample_id"] not in expected_ids:
            raise HoldoutError("LABEL_REVIEW_INVALID", "review log references an unknown sample")
        for key in ("old_label_sha256", "new_label_sha256"):
            value = entry[key]
            if (not isinstance(value, str) or len(value) != 64
                    or any(char not in "0123456789abcdef" for char in value)):
                raise HoldoutError("LABEL_REVIEW_INVALID", f"review log {key} must be a SHA-256")
        if not isinstance(entry["reason_code"], str) or not entry["reason_code"].strip():
            raise HoldoutError("LABEL_REVIEW_INVALID", "review log reason_code must be non-empty")
        try:
            timestamp = datetime.fromisoformat(entry["at_utc"].replace("Z", "+00:00"))
        except (TypeError, ValueError):
            raise HoldoutError("LABEL_REVIEW_INVALID", "review log at_utc must be an ISO timestamp") from None
        if timestamp.tzinfo is None:
            raise HoldoutError("LABEL_REVIEW_INVALID", "review log at_utc must include a timezone")


def validate_seal(seal: dict[str, Any], holdout_dir: Path, manifest: dict[str, Any],
                  code_hashes: dict[str, str], environment: dict[str, str], *,
                  platform_name: str | None = None) -> list[dict[str, Any]]:
    """Verify every sealed identity before any detector code is invoked."""
    validate_environment(environment, platform_name=platform_name)
    if type(seal.get("schema_version")) is not int or seal.get("schema_version") != 1:
        raise HoldoutError("SEAL_INVALID", "seal schema_version must be 1")
    if seal.get("label_review_status") != "human_reviewed":
        raise HoldoutError("LABEL_REVIEW_REQUIRED",
                           "sealed holdout requires a logged human PDF label-review session")
    manifest_keys = sorted(key for key in code_hashes
                           if key.startswith("benchmark/manifest") and key.endswith(".json"))
    if len(manifest_keys) != 1:
        raise HoldoutError("SEAL_INVALID",
                           "code fingerprint must bind exactly one frozen manifest")
    if seal.get("manifest_sha256") != code_hashes[manifest_keys[0]]:
        raise HoldoutError("CODE_CHANGED", "seal manifest hash disagrees with code fingerprint")
    if seal.get("code_sha256") != code_hashes:
        raise HoldoutError("CODE_CHANGED", "sealed detector/evaluator source bytes have changed")
    if seal.get("environment") != environment:
        raise HoldoutError("ENVIRONMENT_NOT_PINNED", "seal environment differs from this runtime")

    labels_path = holdout_dir / "labels.json"
    if not labels_path.is_file():
        raise HoldoutError("LABELS_MISSING", "sealed labels.json is missing")
    if seal.get("labels_sha256") != sha256_file(labels_path):
        raise HoldoutError("LABELS_CHANGED", "sealed labels sha256 does not match labels.json")
    review_log_path = holdout_dir / "label_review_log.json"
    if not review_log_path.is_file():
        raise HoldoutError("LABEL_REVIEW_MISSING", "sealed label review log is missing")
    if seal.get("label_review_log_sha256") != sha256_file(review_log_path):
        raise HoldoutError("LABEL_REVIEW_CHANGED",
                           "sealed label review log sha256 does not match label_review_log.json")
    review_log = json.loads(review_log_path.read_text(encoding="utf-8"))
    labels = json.loads(labels_path.read_text(encoding="utf-8"))
    if not isinstance(labels, list):
        raise HoldoutError("LABELS_INVALID", "labels.json must contain an array")
    label_ids = [str(item.get("sample_id")) for item in labels]
    expected_ids = holdout_sample_ids(manifest)
    validate_review_log(review_log, set(expected_ids))
    if len(label_ids) != len(set(label_ids)) or sorted(label_ids) != expected_ids:
        raise HoldoutError("LABELS_INVALID", "labels sample IDs do not exactly match the seal plan")

    samples = seal.get("samples")
    if not isinstance(samples, list):
        raise HoldoutError("SEAL_INVALID", "seal samples must be an array")
    sealed_ids = [str(item.get("id")) for item in samples]
    if len(sealed_ids) != len(set(sealed_ids)) or sorted(sealed_ids) != expected_ids:
        raise HoldoutError("SEAL_INVALID", "seal sample IDs do not exactly match the frozen holdout")
    allowed_keys = {"id", "pdf", "sha256", "size", "source", "source_sha256"}
    for item in samples:
        if set(item) != allowed_keys:
            raise HoldoutError("SEAL_INVALID", "seal sample records may not contain labels or extra keys")
        pdf = _safe_artifact(holdout_dir, item["pdf"])
        source = _safe_artifact(holdout_dir, item["source"])
        if not pdf.is_file() or pdf.stat().st_size != item["size"]:
            raise HoldoutError("SAMPLE_CHANGED", f"sample {item['id']}: PDF size mismatch")
        if sha256_file(pdf) != item["sha256"]:
            raise HoldoutError("SAMPLE_CHANGED", f"sample {item['id']}: PDF sha256 mismatch")
        if not source.is_file() or sha256_file(source) != item["source_sha256"]:
            raise HoldoutError("SAMPLE_CHANGED", f"sample {item['id']}: source sha256 mismatch")
    return labels
