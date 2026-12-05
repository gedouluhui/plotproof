#!/usr/bin/env python3
"""Verify, unseal and execute the frozen PlotProof holdout exactly once.

The runner has no threshold, rule or sample-selection options. It verifies the
manifest, labels, code bytes, environment and every input hash before logging
the unseal. Full per-sample reports are retained in raw_outcomes.jsonl.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.generate_holdout import build_sample, close_built
from benchmark.holdout import (
    ROOT,
    HoldoutError,
    canonical_json,
    code_fingerprint,
    emit_error,
    expand_samples,
    load_manifest,
    pinned_environment,
    require_windows,
    sha256_file,
    summarize_outcomes,
    validate_seal,
    write_json,
)


def evaluate_sample(sample: dict[str, Any], expected_sha256: str) -> dict[str, Any]:
    """Worker entry point: run the unchanged detector and bind its raw report."""
    start = time.perf_counter()
    # The detector receives only rendering coordinates, never split/answer fields.
    build_record = {key: sample[key] for key in
                    ("id", "template_id", "counterexample_id", "variant", "seed", "target_role")
                    if key in sample}
    built = build_sample(build_record, _load_manifest())
    try:
        from plotproof import CheckError, check_figure

        try:
            report = check_figure(built.figure, **built.save_kwargs).to_dict()
        except CheckError as error:
            return {
                "sample_id": sample["id"],
                "state": "ERROR",
                "input_sha256": None,
                "findings": [],
                "report": None,
                "error": {"code": "CHECK_FAILED", "message": str(error)},
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
            }
        if report.get("input_sha256") != expected_sha256:
            return {
                "sample_id": sample["id"],
                "state": "ERROR",
                "input_sha256": report.get("input_sha256"),
                "findings": [],
                "report": report,
                "error": {"code": "SEALED_INPUT_MISMATCH",
                          "message": "detector input hash differs from the sealed PDF"},
                "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
            }
        return {
            "sample_id": sample["id"],
            "state": report["state"],
            "input_sha256": report["input_sha256"],
            "findings": report["findings"],
            "report": report,
            "error": None,
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
        }
    except Exception as error:
        return {
            "sample_id": sample["id"],
            "state": "ERROR",
            "input_sha256": None,
            "findings": [],
            "report": None,
            "error": {"code": "WORKER_INTERNAL", "message": f"{type(error).__name__}: {error}"},
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
        }
    finally:
        close_built(built)


def _load_manifest() -> dict[str, Any]:
    return load_manifest()


def _worker(sample_id: str, expected_sha256: str) -> int:
    sample = next((item for item in expand_samples(_load_manifest())
                   if item["id"] == sample_id), None)
    if sample is None or sample.get("split") != "holdout":
        return emit_error(HoldoutError("SAMPLE_INVALID", "worker sample is not in the frozen holdout"))
    outcome = evaluate_sample(sample, expected_sha256)
    sys.stdout.write(canonical_json(outcome).decode("utf-8"))
    return 0


def _run_worker(sample_id: str, expected_sha256: str, timeout: float) -> dict[str, Any]:
    start = time.perf_counter()
    try:
        completed = subprocess.run(
            [sys.executable, str(Path(__file__).resolve()), "_worker", sample_id, expected_sha256],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=dict(os.environ, PYTHONIOENCODING="utf-8", MPLBACKEND="Agg"),
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {
            "sample_id": sample_id,
            "state": "ERROR",
            "input_sha256": None,
            "findings": [],
            "report": None,
            "error": {"code": "WORKER_TIMEOUT", "message": f"worker exceeded {timeout:g} seconds"},
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
        }
    if completed.returncode != 0:
        return {
            "sample_id": sample_id,
            "state": "ERROR",
            "input_sha256": None,
            "findings": [],
            "report": None,
            "error": {"code": "WORKER_EXIT", "message": completed.stderr.strip()
                      or f"worker exited {completed.returncode}"},
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
        }
    try:
        outcome = json.loads(completed.stdout)
    except json.JSONDecodeError:
        outcome = None
    if (not isinstance(outcome, dict) or outcome.get("sample_id") != sample_id
            or outcome.get("state") not in {"PASS", "FAIL", "UNKNOWN", "ERROR"}
            or (outcome.get("state") != "ERROR" and outcome.get("input_sha256") != expected_sha256)
            or not isinstance(outcome.get("findings"), list)):
        return {
            "sample_id": sample_id,
            "state": "ERROR",
            "input_sha256": None,
            "findings": [],
            "report": None,
            "error": {"code": "WORKER_PROTOCOL", "message": "worker returned invalid JSON evidence"},
            "elapsed_ms": round((time.perf_counter() - start) * 1000, 3),
        }
    outcome["worker_elapsed_ms"] = round((time.perf_counter() - start) * 1000, 3)
    return outcome


def ensure_first_run(holdout_dir: Path) -> None:
    if (holdout_dir / "predictions.jsonl").exists():
        raise HoldoutError("ALREADY_RUN",
                           "holdout predictions.jsonl already exists; a rerun requires a new seal")


def _append_jsonl(path: Path, value: dict[str, Any]) -> None:
    with path.open("ab") as handle:
        handle.write(canonical_json(value))
        handle.flush()
        os.fsync(handle.fileno())


def _record_unseal(holdout_dir: Path, seal: dict[str, Any], seal_hash: str) -> None:
    path = holdout_dir / "unseal.json"
    document = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "schema_version": 1, "attempts": [],
    }
    document["attempts"].append({
        "at_utc": datetime.now(UTC).isoformat(),
        "seal_sha256": seal_hash,
        "environment": pinned_environment(),
        "code_sha256": code_fingerprint(),
        "threshold_tuning_performed": False,
    })
    write_json(path, document)


def _metric_text(metric: dict[str, Any]) -> str:
    if metric["estimate"] is None:
        return "undefined (n=0)"
    interval = metric["wilson_95"]
    return (f"{metric['estimate']:.4f} ({metric['numerator']}/{metric['denominator']}; "
            f"Wilson 95% {interval[0]:.4f}–{interval[1]:.4f})")


def _mean_text(metric: dict[str, Any]) -> str:
    if metric["estimate"] is None:
        return "undefined (n=0)"
    return f"{metric['estimate']:.4f} (mean over {metric['denominator']} samples)"


def render_markdown(summary: dict[str, Any], seal: dict[str, Any]) -> str:
    pooled = summary["pooled"]
    lines = [
        "# PlotProof sealed holdout result",
        "",
        f"- Label review status: `{seal.get('label_review_status', 'unknown')}`",
        f"- Frozen revision: `{seal.get('revision', 'unknown')}`",
        "- Threshold tuning after unsealing: **none**",
        "- Intervals: two-sided 95% Wilson score intervals; descriptive only.",
        "",
        "## Pooled metrics",
        "",
        "| Metric | Estimate (count; Wilson 95%) |",
        "|---|---:|",
    ]
    for key, title in (
        ("precision", "High-confidence precision"),
        ("recall", "End-to-end recall"),
        ("conditional_recall", "Conditional-on-decidable recall"),
        ("false_pass_rate", "False-PASS rate (expected FAIL observed PASS)"),
        ("unknown_rate", "UNKNOWN rate"),
        ("error_rate", "ERROR rate"),
        ("clean_or_legal_pass_rate", "Clean/legal PASS rate"),
    ):
        lines.append(f"| {title} | {_metric_text(pooled[key])} |")
    lines.extend([
        "",
        f"Clean/legal high-confidence FAIL count: **{pooled['clean_or_legal_fail_count']}**",
        f"Clean/legal PASS count: **{pooled['clean_or_legal_pass_count']}/{pooled['clean_or_legal_pass_rate']['denominator']}**",
        f"Macro alignment coverage: **{_mean_text(pooled['alignment_coverage'])}**; zero-unit samples: {pooled['zero_unit_samples']}",
        "",
        "State counts: " + ", ".join(f"{key}={value}" for key, value in pooled["state_counts"].items()),
        "",
        "## Per-class metrics",
        "",
        "Class-level intervals are wide and descriptive; the pooled gate is binding.",
        "",
        "| Class | Precision | Recall | Conditional recall | False-PASS rate | TP / FP / references |",
        "|---|---:|---:|---:|---:|---:|",
    ])
    for name, row in summary["per_class"].items():
        lines.append(
            f"| `{name}` | {_metric_text(row['precision'])} | {_metric_text(row['recall'])} | "
            f"{_metric_text(row['conditional_recall'])} | {_metric_text(row['false_pass_rate'])} | "
            f"{row['true_positives']} / {row['false_positives']} / {row['references']} |")
    lines.extend(["", "## Protocol limitations", ""])
    for limitation in seal.get("protocol_limitations", []):
        lines.append(f"- {limitation}")
    lines.extend([
        "- No independent custodian or human PDF label-review session is claimed.",
        "- The seal is a procedural hash commitment, not access control or independent annotation.",
        "- Synthetic templates and shared fonts do not establish real-world accuracy.",
        "- The B0 baseline-B delta gate and template-cluster bootstrap are not implemented; all_pass fails closed.",
        "- Full reports: `raw_outcomes.jsonl`; minimal predictions: `predictions.jsonl`.",
        "",
    ])
    return "\n".join(lines)


def _gate_results(summary: dict[str, Any]) -> dict[str, Any]:
    pooled = summary["pooled"]
    gates = {
        "precision_ge_0_95": (pooled["precision"]["estimate"] is not None
                              and pooled["precision"]["estimate"] >= 0.95),
        "recall_ge_0_80": (pooled["recall"]["estimate"] is not None
                          and pooled["recall"]["estimate"] >= 0.80),
        "unknown_rate_le_0_20": pooled["unknown_rate"]["estimate"] <= 0.20,
        "error_rate_le_0_05": pooled["error_rate"]["estimate"] <= 0.05,
        "clean_or_legal_fail_count_zero": pooled["clean_or_legal_fail_count"] == 0,
        "clean_or_legal_pass_rate_ge_16_18": (pooled["clean_or_legal_pass_count"] >= 16
                                              and pooled["clean_or_legal_pass_rate"]["denominator"] == 18),
        "alignment_coverage_ge_0_90": (pooled["alignment_coverage"]["estimate"] is not None
                                       and pooled["alignment_coverage"]["estimate"] >= 0.90),
        "false_pass_rate_zero": pooled["false_pass_rate"]["estimate"] == 0.0,
    }
    return {
        "implemented_subset_only": True,
        "not_implemented": ["baseline_B_delta_gate", "template_cluster_bootstrap"],
        "gates": gates,
        "all_pass": False,
    }


def execute(holdout_dir: Path, *, timeout: float = 180.0) -> dict[str, Any]:
    require_windows()
    if (holdout_dir / "BURNED").exists():
        raise HoldoutError("HOLDOUT_BURNED",
                           "holdout is burned for confirmatory use; see BURNED and B0 section 6.6")
    if not (holdout_dir / "seal.json").is_file():
        raise HoldoutError("SEAL_MISSING", "holdout seal.json is missing")
    seal = json.loads((holdout_dir / "seal.json").read_text(encoding="utf-8"))
    manifest = _load_manifest()
    environment = pinned_environment()
    code = code_fingerprint()
    labels = validate_seal(seal, holdout_dir, manifest, code, environment)
    ensure_first_run(holdout_dir)
    seal_hash = sha256_file(holdout_dir / "seal.json")
    _record_unseal(holdout_dir, seal, seal_hash)
    outcomes = []
    sealed_by_id = {item["id"]: item for item in seal["samples"]}
    for index, sample_id in enumerate(sorted(sealed_by_id), 1):
        outcome = _run_worker(sample_id, sealed_by_id[sample_id]["sha256"], timeout)
        outcomes.append(outcome)
        prediction = {key: outcome.get(key) for key in
                      ("sample_id", "state", "input_sha256", "findings", "error", "elapsed_ms")}
        _append_jsonl(holdout_dir / "predictions.jsonl", prediction)
        _append_jsonl(holdout_dir / "raw_outcomes.jsonl", outcome)
        print(f"evaluated {index}/{len(sealed_by_id)} {sample_id}: {outcome['state']}",
              file=sys.stderr, flush=True)
    summary = summarize_outcomes(labels, outcomes)
    results = {
        "schema_version": 1,
        "completed_at_utc": datetime.now(UTC).isoformat(),
        "seal_sha256": seal_hash,
        "revision": seal["revision"],
        "environment": environment,
        "code_sha256": code,
        "label_review_status": seal["label_review_status"],
        "protocol_limitations": seal["protocol_limitations"],
        "threshold_tuning_performed": False,
        "metrics": summary,
        "gate_results": _gate_results(summary),
        "raw_outcomes": "raw_outcomes.jsonl",
        "predictions": "predictions.jsonl",
    }
    write_json(holdout_dir / "results.json", results)
    (holdout_dir / "summary.md").write_text(render_markdown(summary, seal), encoding="utf-8")
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--holdout-dir", type=Path,
                        default=Path(__file__).resolve().parent / "holdout")
    parser.add_argument("--worker-timeout", type=float, default=180.0,
                        help="per-sample subprocess timeout in seconds (not a detector threshold)")
    args = parser.parse_args()
    try:
        if args.worker_timeout <= 0:
            raise HoldoutError("INVALID_TIMEOUT", "worker timeout must be positive")
        results = execute(args.holdout_dir, timeout=args.worker_timeout)
        print(json.dumps({"status": "OK", "results": "results.json",
                          "all_gates_pass": results["gate_results"]["all_pass"]}, indent=2))
        return 0
    except (HoldoutError, OSError, ValueError, json.JSONDecodeError) as error:
        if isinstance(error, HoldoutError):
            return emit_error(error)
        return emit_error(HoldoutError("RUN_FAILED", str(error)))


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "_worker":
        if len(sys.argv) != 4:
            return_code = emit_error(HoldoutError("WORKER_ARGUMENTS", "usage: run_holdout.py _worker ID SHA256"))
        else:
            return_code = _worker(sys.argv[2], sys.argv[3])
        raise SystemExit(return_code)
    raise SystemExit(main())
