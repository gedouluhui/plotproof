"""Contract tests for the deterministic sealed-holdout command line tools."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
from benchmark import generate_holdout as generator
from benchmark import holdout
from benchmark import run_holdout as runner

ROOT = Path(__file__).resolve().parents[1]


def run_tool(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(ROOT / "benchmark" / name), *args],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        timeout=30,
    )


@pytest.mark.parametrize("name", ["generate_holdout.py", "run_holdout.py"])
def test_holdout_tool_exposes_help(name: str) -> None:
    result = run_tool(name, "--help")
    assert result.returncode == 0, result.stderr
    assert "holdout" in result.stdout.lower()


def test_runner_checks_platform_before_reading_a_seal(tmp_path: Path) -> None:
    result = run_tool("run_holdout.py", "--holdout-dir", str(tmp_path))
    assert result.returncode == 2
    if os.name == "nt":
        assert '"status": "ERROR"' in result.stdout
        assert "seal.json" in result.stdout
    else:
        assert "Windows" in result.stdout


def test_generator_rejects_an_existing_seal_without_force(tmp_path: Path) -> None:
    (tmp_path / "seal.json").write_text("{}\n", encoding="utf-8")
    result = run_tool("generate_holdout.py", "--generate-only", "--output-dir", str(tmp_path))
    assert result.returncode == 2
    assert "already exists" in result.stdout


def test_generator_help_exposes_two_phase_review_sealing() -> None:
    result = run_tool("generate_holdout.py", "--help")
    assert "--generate-only" in result.stdout
    assert "--seal-reviewed" in result.stdout
    assert "--reviewed-by" in result.stdout


def test_seal_requires_an_explicit_nonempty_reviewer(tmp_path: Path) -> None:

    holdout.write_json(tmp_path / "review.json", [])
    generation = {
        "schema_version": 1,
        "generated_at_utc": "2026-11-30T00:00:00+00:00",
        "revision": "test-revision",
        "manifest_sha256": holdout.sha256_file(ROOT / "benchmark" / "manifest.json"),
        "labels_sha256": "0" * 64,
        "label_review_log_sha256": holdout.sha256_file(tmp_path / "review.json"),
        "label_review_status": "machine_generated_unreviewed",
        "code_sha256": {},
        "environment": dict(holdout.EXPECTED_ENVIRONMENT),
        "samples": [],
        "protocol_limitations": [],
    }
    holdout.write_json(tmp_path / "generation.json", generation)
    holdout.write_json(tmp_path / "review.json", [])
    with pytest.raises(holdout.HoldoutError, match="reviewer"):
        generator.seal_existing(tmp_path, tmp_path / "review.json", "  ")


def test_holdout_plan_is_exactly_the_frozen_114_samples() -> None:
    import json

    manifest = json.loads((ROOT / "benchmark" / "manifest.json").read_text(encoding="utf-8"))
    sample_ids = holdout.holdout_sample_ids(manifest)
    assert len(sample_ids) == 114
    assert len(set(sample_ids)) == 114
    assert sample_ids == sorted(sample_ids)
    assert sample_ids[0] == "H01.clean.s1"
    assert sample_ids[-1] == "L12.counterexample"


def test_wilson_interval_matches_known_binomial_bounds() -> None:
    low, high = holdout.wilson_interval(1, 2)
    assert low == pytest.approx(0.09452865480086614)
    assert high == pytest.approx(0.9054713451991339)
    assert holdout.wilson_interval(0, 0) is None


def test_summary_publishes_class_metrics_false_pass_and_rates() -> None:
    labels = [
        {"sample_id": "a", "expected_state": "PASS", "defect_class": None},
        {"sample_id": "b", "expected_state": "FAIL", "defect_class": "clipped_text",
         "source_object_id": 1, "related_source_object_id": None},
        {"sample_id": "c", "expected_state": "FAIL", "defect_class": "occluded_text",
         "source_object_id": 1, "related_source_object_id": None},
        {"sample_id": "d", "expected_state": "FAIL", "defect_class": "overlapping_text",
         "source_object_id": 1, "related_source_object_id": None},
    ]
    outcomes = [
        {"sample_id": "a", "state": "PASS", "findings": []},
        {"sample_id": "b", "state": "FAIL", "findings": [
            {"defect_class": "clipped_text", "source_object_id": 1,
             "related_source_object_id": None, "confidence": "high", "rule_id": "D1",
             "box_pdf_points": [0, 0, 1, 1]},
        ]},
        {"sample_id": "c", "state": "UNKNOWN", "findings": []},
        {"sample_id": "d", "state": "PASS", "findings": [
            {"defect_class": "clipped_text", "source_object_id": 2,
             "related_source_object_id": None, "confidence": "high", "rule_id": "D1",
             "box_pdf_points": [0, 0, 1, 1]},
        ]},
    ]
    summary = holdout.summarize_outcomes(labels, outcomes)
    pooled = summary["pooled"]
    assert pooled["precision"]["estimate"] == pytest.approx(0.5)
    assert pooled["recall"]["estimate"] == pytest.approx(1 / 3)
    assert pooled["false_pass_rate"]["estimate"] == pytest.approx(1 / 3)
    assert pooled["unknown_rate"]["estimate"] == pytest.approx(0.25)
    assert pooled["error_rate"]["estimate"] == 0.0
    assert summary["per_class"]["clipped_text"]["precision"]["numerator"] == 1
    assert summary["per_class"]["clipped_text"]["precision"]["denominator"] == 2
    assert summary["per_class"]["occluded_text"]["recall"]["estimate"] == 0.0
    assert summary["per_class"]["overlapping_text"]["precision"]["estimate"] is None


def test_summary_reports_coverage_and_clean_pass_gate_inputs() -> None:
    labels = [{"sample_id": "a", "expected_state": "PASS", "defect_class": None}]
    outcomes = [{"sample_id": "a", "state": "PASS", "findings": [],
                 "report": {"coverage": {"ratio": 0.95}, "source_units_total": 20}}]
    summary = holdout.summarize_outcomes(labels, outcomes)
    assert summary["pooled"]["alignment_coverage"]["estimate"] == pytest.approx(0.95)
    assert summary["pooled"]["alignment_coverage"]["denominator"] == 1
    assert summary["pooled"]["zero_unit_samples"] == 0
    assert summary["pooled"]["clean_or_legal_pass_count"] == 1


def test_pinned_environment_rejects_wrong_platform_and_versions() -> None:
    environment = dict(holdout.EXPECTED_ENVIRONMENT)
    holdout.validate_environment(environment, platform_name="win32")
    with pytest.raises(holdout.HoldoutError, match="Windows"):
        holdout.validate_environment(environment, platform_name="linux")
    changed = dict(environment, matplotlib="3.10.7")
    with pytest.raises(holdout.HoldoutError, match="matplotlib"):
        holdout.validate_environment(changed, platform_name="win32")


def test_seal_validation_detects_pdf_tampering_and_label_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json

    # seal_existing refuses to run outside the frozen Windows runtime. That gate has its
    # own coverage; here we exercise the seal's tamper checks, so pin the runtime view.
    monkeypatch.setattr(generator, 'validate_environment', lambda env: None)
    monkeypatch.setattr(holdout, 'require_windows', lambda platform_name=None: None)
    monkeypatch.setattr(generator, 'pinned_environment',
                        lambda: dict(holdout.EXPECTED_ENVIRONMENT))
    manifest = holdout.load_manifest()
    sample_ids = holdout.holdout_sample_ids(manifest)
    sample_id = sample_ids[0]
    (tmp_path / "samples").mkdir()
    samples = []
    labels = []
    for item_id in sample_ids:
        pdf = tmp_path / "samples" / f"{item_id}.pdf"
        source = tmp_path / "samples" / f"{item_id}.source.json"
        pdf.write_bytes(b"%PDF-test")
        source.write_text("{}\n", encoding="utf-8")
        samples.append({
            "id": item_id,
            "pdf": f"samples/{item_id}.pdf",
            "sha256": holdout.sha256_file(pdf),
            "size": pdf.stat().st_size,
            "source": f"samples/{item_id}.source.json",
            "source_sha256": holdout.sha256_file(source),
        })
        labels.append({"sample_id": item_id, "expected_state": "PASS", "defect_class": None})
    labels_path = tmp_path / "labels.json"
    labels_path.write_text(json.dumps(labels), encoding="utf-8")
    review_log_path = tmp_path / "label_review_log.json"
    review_log_path.write_text("[]\n", encoding="utf-8")
    manifest_hash = holdout.sha256_file(holdout.MANIFEST_PATH)
    code = {holdout.MANIFEST_KEY: manifest_hash}
    seal = {
        "schema_version": 1,
        "manifest_sha256": manifest_hash,
        "labels_sha256": holdout.sha256_file(labels_path),
        "label_review_log_sha256": holdout.sha256_file(review_log_path),
        "label_review_status": "human_reviewed",
        "code_sha256": code,
        "environment": dict(holdout.EXPECTED_ENVIRONMENT),
        "samples": samples,
    }
    holdout.validate_seal(seal, tmp_path, manifest, code,
                          dict(holdout.EXPECTED_ENVIRONMENT), platform_name="win32")
    assert "expected_state" not in json.dumps(seal)
    generation = {
        "schema_version": 1,
        "generated_at_utc": "2026-11-30T00:00:00+00:00",
        "revision": "test-revision",
        "manifest_sha256": manifest_hash,
        "labels_sha256": holdout.sha256_file(labels_path),
        "label_review_log_sha256": holdout.sha256_file(review_log_path),
        "label_review_status": "machine_generated_unreviewed",
        "code_sha256": holdout.code_fingerprint(),
        "environment": dict(holdout.EXPECTED_ENVIRONMENT),
        "samples": samples,
        "protocol_limitations": [],
    }
    write_json = holdout.write_json
    write_json(tmp_path / "generation.json", generation)
    review_log_path.write_text(json.dumps([{
        "sample_id": sample_id, "old_label_sha256": "a" * 64, "new_label_sha256": "b" * 64,
        "reason_code": "reviewed", "at_utc": "2026-11-30T00:00:00Z",
    }]), encoding="utf-8")
    reviewed_seal = generator.seal_existing(tmp_path, review_log_path, "test-reviewer")
    assert reviewed_seal["label_review_status"] == "human_reviewed"
    assert reviewed_seal["reviewed_by"] == "test-reviewer"
    assert (tmp_path / "seal.json").is_file()
    unreviewed = dict(seal, label_review_status="machine_generated_unreviewed")
    with pytest.raises(holdout.HoldoutError, match="human"):
        holdout.validate_seal(unreviewed, tmp_path, manifest, code,
                              dict(holdout.EXPECTED_ENVIRONMENT), platform_name="win32")
    (tmp_path / "samples" / f"{sample_id}.pdf").write_bytes(b"%PDF-evil")
    with pytest.raises(holdout.HoldoutError, match="sha256"):
        holdout.validate_seal(seal, tmp_path, manifest, code,
                              dict(holdout.EXPECTED_ENVIRONMENT), platform_name="win32")
    (tmp_path / "samples" / f"{sample_id}.pdf").write_bytes(b"%PDF-test")
    review_log_path.write_text('[{"sample_id": "tampered"}]\n', encoding="utf-8")
    with pytest.raises(holdout.HoldoutError, match="label review"):
        holdout.validate_seal(seal, tmp_path, manifest, code,
                              dict(holdout.EXPECTED_ENVIRONMENT), platform_name="win32")
    review_log_path.write_text("[]\n", encoding="utf-8")
    labels_path.write_text("[]\n", encoding="utf-8")
    with pytest.raises(holdout.HoldoutError, match="labels"):
        holdout.validate_seal(seal, tmp_path, manifest, code,
                              dict(holdout.EXPECTED_ENVIRONMENT), platform_name="win32")


def _frozen_manifest() -> dict:
    import json

    return json.loads((ROOT / "benchmark" / "manifest.json").read_text(encoding="utf-8"))


def _sample(manifest: dict, sample_id: str) -> dict:
    return next(item for item in manifest["samples"] if item["id"] == sample_id)


def test_generator_builds_each_variant_from_its_frozen_record() -> None:
    manifest = _frozen_manifest()
    for sample_id in ("D01.clean.s1", "D01.clip.s1", "D01.occlude.s1",
                      "D01.overlap.s1", "D01.missing_glyph.s1"):
        built = generator.build_sample(_sample(manifest, sample_id), manifest)
        assert built.figure.get_size_inches().tolist() == [10.0, 6.0]
        assert built.target.get_text()
        assert built.target.get_rotation() == 0
        if ".missing_glyph." in sample_id:
            assert built.target.get_text().count("\U00020000") == 1
        generator.close_built(built)


@pytest.mark.skipif(os.environ.get("PLOTPROOF_HOLDOUT_SMOKE") != "1",
                    reason="opening a holdout fixture is a separate logged smoke procedure")
def test_generator_pins_tight_bbox_counterexample() -> None:
    built = generator.build_sample(_sample(_frozen_manifest(), "L11.counterexample"),
                                   _frozen_manifest())
    assert built.save_kwargs == {"bbox_inches": "tight", "pad_inches": 0.1,
                                 "transparent": False}
    generator.close_built(built)


def test_every_frozen_dev_figure_can_be_built() -> None:
    manifest = _frozen_manifest()
    sample_ids = sorted(item["id"] for item in manifest["samples"] if item["split"] == "dev")
    assert len(sample_ids) == 114
    for sample_id in sample_ids:
        built = generator.build_sample(_sample(manifest, sample_id), manifest)
        assert built.figure.axes
        generator.close_built(built)


@pytest.mark.skipif(os.environ.get("PLOTPROOF_HOLDOUT_SMOKE") != "1",
                    reason="opening holdout fixtures is a separate logged smoke procedure")
def test_every_frozen_holdout_figure_can_be_built() -> None:
    manifest = _frozen_manifest()
    for sample_id in holdout.holdout_sample_ids(manifest):
        built = generator.build_sample(_sample(manifest, sample_id), manifest)
        assert built.figure.axes
        generator.close_built(built)


@pytest.mark.parametrize("variant", ["clip", "occlude", "overlap", "missing_glyph"])
def test_each_defect_injection_is_reachable_before_sealing(tmp_path: Path, variant: str) -> None:
    manifest = _frozen_manifest()
    generated = generator.generate_one(_sample(manifest, f"D01.{variant}.s1"),
                                       manifest, tmp_path)
    assert generated["label"]["defect_class"] is not None
    assert generated["label"]["source_object_id"] is not None


def test_generation_writes_hashable_pdf_and_source_without_detector_report(tmp_path: Path) -> None:
    sample = _sample(_frozen_manifest(), "D01.clean.s1")
    first = generator.generate_one(sample, _frozen_manifest(), tmp_path)
    second = generator.generate_one(sample, _frozen_manifest(), tmp_path)
    assert first["sha256"] == second["sha256"]
    assert first["source_sha256"] == second["source_sha256"]
    assert first["label"]["expected_state"] == "PASS"
    source = __import__("json").loads(
        (tmp_path / first["source"]).read_text(encoding="utf-8"))
    assert source["sample_id"] == sample["id"]
    assert source["capture_revision"] == "CA1"
    assert not (tmp_path / "report.json").exists()


def test_worker_returns_a_hash_bound_raw_outcome(tmp_path: Path) -> None:
    manifest = _frozen_manifest()
    sample = _sample(manifest, "D01.clean.s1")
    generated = generator.generate_one(sample, manifest, tmp_path)
    outcome = runner.evaluate_sample(sample, generated["sha256"])
    assert outcome["sample_id"] == sample["id"]
    assert outcome["input_sha256"] == generated["sha256"]
    assert outcome["state"] in {"PASS", "FAIL", "UNKNOWN", "ERROR"}
    assert "report" in outcome
    assert outcome["elapsed_ms"] >= 0


def test_worker_turns_a_sealed_hash_mismatch_into_error() -> None:
    sample = _sample(_frozen_manifest(), "D01.clean.s1")
    outcome = runner.evaluate_sample(sample, "0" * 64)
    assert outcome["state"] == "ERROR"
    assert outcome["error"]["code"] == "SEALED_INPUT_MISMATCH"


def test_worker_builds_from_a_label_free_sample_record(monkeypatch: pytest.MonkeyPatch) -> None:
    sample = _sample(_frozen_manifest(), "D01.clean.s1")
    seen = {}
    built = generator.BuiltSample(object(), object(), None, {}, {})

    def capture_build(candidate, manifest):
        seen.update(candidate)
        return built

    monkeypatch.setattr(generator, "build_sample", capture_build)
    monkeypatch.setattr(runner, "build_sample", capture_build)
    monkeypatch.setattr(runner, "_load_manifest", lambda: {"samples": [sample]})
    monkeypatch.setattr(runner, "close_built", lambda value: None)
    monkeypatch.setattr("plotproof.check_figure", lambda *args, **kwargs: (_ for _ in ()).throw(
        runner.CheckError("stop-after-build")))
    outcome = runner.evaluate_sample(sample, "0" * 64)
    assert outcome["state"] == "ERROR"
    assert "expected_state" not in seen
    assert "defect_class" not in seen
    assert "split" not in seen
    assert seen["id"] == sample["id"]


def test_review_log_rejects_label_text_and_malformed_entries(tmp_path: Path) -> None:
    review = [{
        "sample_id": "H01.clean.s1", "old_label_sha256": "a" * 64,
        "new_label_sha256": "b" * 64, "reason_code": "corrected",
        "at_utc": "2026-11-30T00:00:00Z", "label_text": "secret answer",
    }]
    holdout.write_json(tmp_path / "label_review_log.json", review)
    with pytest.raises(holdout.HoldoutError, match="review log"):
        holdout.validate_review_log(review, {"H01.clean.s1"})


def test_runner_rejects_worker_protocol_with_wrong_hash_or_state(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args[0], 0, json.dumps({
            "sample_id": "D01.clean.s1", "state": "PASS",
            "input_sha256": "0" * 64, "findings": [],
        }), "")

    monkeypatch.setattr(runner.subprocess, "run", fake_run)
    outcome = runner._run_worker("D01.clean.s1", "1" * 64, 10)
    assert outcome["state"] == "ERROR"
    assert outcome["error"]["code"] == "WORKER_PROTOCOL"


def test_runner_refuses_to_reuse_a_predictions_file(tmp_path: Path) -> None:
    (tmp_path / "predictions.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(holdout.HoldoutError, match="predictions"):
        runner.ensure_first_run(tmp_path)


@pytest.mark.skipif(os.name != "nt", reason="sealed execution is Windows-only")
def test_runner_refuses_a_burned_holdout_before_unsealing(tmp_path: Path) -> None:
    (tmp_path / "BURNED").write_text("pre-seal detector exposure\n", encoding="utf-8")
    with pytest.raises(holdout.HoldoutError, match="burned"):
        runner.execute(tmp_path)


def test_package_description_acknowledges_font_evidence() -> None:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    description = next(line for line in text.splitlines() if line.startswith("description ="))
    assert "no font evidence" not in description.lower()
    assert "font" in description.lower()


def test_ci_runs_on_version_tags() -> None:
    text = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    trigger = text.split("jobs:", 1)[0]
    assert "tags:" in trigger
    assert "v*" in trigger


def test_gate_verdict_fails_closed_while_preregistered_gates_are_unimplemented() -> None:
    labels = [{"sample_id": "a", "expected_state": "FAIL", "defect_class": "clipped_text",
               "source_object_id": 1, "related_source_object_id": None}]
    outcomes = [{"sample_id": "a", "state": "FAIL", "findings": [{
        "defect_class": "clipped_text", "source_object_id": 1,
        "related_source_object_id": None, "confidence": "high", "rule_id": "D1",
        "box_pdf_points": [0, 0, 1, 1],
    }], "report": {"coverage": {"ratio": 1.0}, "source_units_total": 1}}]
    verdict = runner._gate_results(holdout.summarize_outcomes(labels, outcomes))
    assert verdict["all_pass"] is False
    assert "baseline_B_delta_gate" in verdict["not_implemented"]
    assert "template_cluster_bootstrap" in verdict["not_implemented"]


def test_markdown_report_publishes_intervals_and_limitations() -> None:
    labels = [{"sample_id": "a", "expected_state": "PASS", "defect_class": None}]
    outcomes = [{"sample_id": "a", "state": "PASS", "findings": []}]
    summary = holdout.summarize_outcomes(labels, outcomes)
    text = runner.render_markdown(summary, {"label_review_status": "machine_generated_unreviewed"})
    assert "clipped_text" in text
    assert "Wilson 95%" in text
    assert "False-PASS" in text
    assert "UNKNOWN rate" in text
    assert "ERROR rate" in text
    assert "machine_generated_unreviewed" in text
    assert "No independent custodian" in text
