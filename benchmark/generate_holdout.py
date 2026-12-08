#!/usr/bin/env python3
"""Generate, review and then seal the deterministic frozen-manifest holdout.

Generation uses the real CA1 PDF capture path but never invokes check_figure or
any defect rule. It writes unreviewed labels and generation.json, never a seal.
A separate --seal-reviewed step requires an explicit human reviewer and binds
the review-log hash; the seal contains sample identities and hashes only.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from benchmark.holdout import (
    FONT_PATH,
    MANIFEST_KEY,
    ROOT,
    HoldoutError,
    canonical_json,
    code_fingerprint,
    emit_error,
    expand_samples,
    holdout_sample_ids,
    load_manifest,
    pinned_environment,
    sha256_file,
    validate_environment,
    validate_review_log,
    validate_seal,
    write_json,
)


@dataclass
class BuiltSample:
    figure: Any
    target: Any
    related: Any
    save_kwargs: dict[str, Any]
    injection: dict[str, Any]


def _template(manifest: dict[str, Any], sample: dict[str, Any]) -> dict[str, Any]:
    if sample.get("variant") == "counterexample":
        return {}
    return next(item for item in manifest["templates"] if item["id"] == sample["template_id"])


def _counter(manifest: dict[str, Any], sample: dict[str, Any]) -> dict[str, Any]:
    if sample.get("variant") != "counterexample":
        return {}
    return next(item for item in manifest["counterexamples"]
                if item["id"] == sample["counterexample_id"])


def _font_properties(cjk: bool = False):
    from matplotlib.font_manager import FontProperties

    return FontProperties(fname=str(FONT_PATH)) if cjk else FontProperties(family="DejaVu Sans")


def _labels(ax, *, xlabel: str = "X value", ylabel: str = "Y value",
            right: bool = False) -> None:
    ax.set_xlabel(xlabel, rotation=0, labelpad=4.0)
    ax.set_ylabel(ylabel, rotation=0, labelpad=4.0,
                  ha="left" if right else "right")


def _line(ax, seed: int, *, multi: int = 1, log: bool = False,
          dates: bool = False, dense: bool = False, twin: bool = False,
          scientific: bool = False) -> None:
    import numpy as np
    from matplotlib.ticker import FuncFormatter, ScalarFormatter

    if dates:
        x = [datetime(2024, 1, 1) + timedelta(days=index) for index in range(8)]
        y = np.array([2, 4, 3, 6, 5, 8, 7, 9], dtype=float) + seed / 10
        ax.plot(x, y, marker="o")
        ax.tick_params(axis="x", rotation=0)
    else:
        x = np.linspace(0, 10, 40 if dense else 30)
        for series in range(multi):
            y = np.sin(x * (0.5 + series * 0.2) + series) + seed / 10 + series
            ax.plot(x, y, label=f"Series {series + 1}")
        if log:
            ax.set_yscale("log")
            ax.yaxis.set_major_formatter(FuncFormatter("{:g}".format))
        if scientific:
            ax.set_ylim(0, 5000)
            ax.yaxis.set_major_formatter(ScalarFormatter(useMathText=False))
            ax.ticklabel_format(axis="y", style="sci", scilimits=(3, 3), useMathText=False)
        if dense:
            ax.set_xticks(list(range(40)))
            ax.set_xlim(-0.5, 39.5)
            ax.xaxis.set_minor_locator(__import__("matplotlib").ticker.MultipleLocator(0.25))
            ax.xaxis.set_major_formatter(FuncFormatter("{:d}".format))
            ax.tick_params(axis="x", rotation=0)
    if twin:
        twin_ax = ax.twinx()
        twin_ax.plot(x, np.cos(x) + 2, color="tab:orange", label="Right series")
        twin_ax.set_ylabel("Right value", rotation=0, labelpad=4.0, ha="left")
    if multi > 1 or twin:
        ax.legend(loc="upper left", frameon=True)


def _chart(fig: Any, template: dict[str, Any], seed: int) -> Any:
    import numpy as np
    from matplotlib.ticker import FuncFormatter

    tid = template["id"]
    family = template["family"]
    if tid == "H11":
        axes = fig.subplots(1, 2)
        for index, ax in enumerate(axes):
            x = np.linspace(0, 4, 20)
            ax.plot(x, np.sin(x + index), label=f"Panel {index + 1}")
            ax.set_xlabel("Shared X", rotation=0, labelpad=4.0)
            ax.legend(loc="upper right")
        fig.supylabel("Shared Y", rotation=0, ha="left")
        return axes[0]
    ax = fig.subplots()
    x = np.arange(6)
    line_like = (family.startswith("line") or family in {"log_scale", "datetime_axis"}
                 or tid in {"H05", "H07", "H08", "H09", "H10"})
    if line_like:
        _line(ax, seed, multi=3 if tid == "D02" else 1,
              log=family == "log_scale" or tid == "D11",
              dates=family == "datetime_axis" or tid == "D12", dense=tid == "H07",
              twin=tid == "H05", scientific=tid == "H09")
        if tid == "H10":
            ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.18), frameon=True)
        _labels(ax, right=tid == "H05")
        if tid == "H05":
            ax.set_ylabel("Left value", rotation=0, labelpad=4.0, ha="right")
    elif family in {"bar_vertical", "bar_grouped", "bar_stacked"} or tid == "H12":
        values = (np.array([-9000, -5000, 0, 5000, 9000, 2000], dtype=float) + seed / 10
                  if tid == "H12" else np.array([3, 6, 4, 8, 5, 7]) + seed / 10)
        if tid == "D04":
            ax.bar(x - 0.2, values, width=0.4, label="Group A")
            ax.bar(x + 0.2, values - 1, width=0.4, label="Group B")
            ax.legend()
        elif tid == "H02":
            bottom = np.zeros(6)
            for index in range(3):
                heights = values / (index + 2)
                ax.bar(x, heights, bottom=bottom, label=f"Stack {index + 1}")
                bottom += heights
            ax.legend()
        else:
            bars = ax.bar(x, values)
            ax.bar_label(bars, padding=2)
        _labels(ax)
    elif family == "bar_horizontal":
        values = np.array([8, 6, 10, 7, 9, 5]) + seed / 10
        bars = ax.barh(np.arange(6), values)
        ax.set_yticks(np.arange(6), ["Long category A", "Long category B", "Category C",
                                      "Category D", "Category E", "Category F"], rotation=0)
        ax.bar_label(bars, padding=2)
        _labels(ax, xlabel="Value", ylabel="Category")
    elif family == "scatter":
        ax.scatter(x, values := np.array([3, 6, 4, 8, 5, 7]) + seed / 10,
                   label="Points")
        for index in range(3):
            ax.annotate(f"P{index}", (x[index], values[index]), xytext=(5, 5),
                        textcoords="offset points")
        ax.grid(True)
        ax.legend()
        _labels(ax)
    elif family == "histogram":
        ax.hist(np.sin(np.linspace(0, 20, 200)) * 3 + seed, bins=12)
        _labels(ax, ylabel="Count")
    elif family in {"box", "boxplot", "violin"} or family.startswith("violin"):
        data = [np.sin(np.linspace(0, 5, 40)) * (index + 1) + seed for index in range(4)]
        if family.startswith("box"):
            ax.boxplot(data, tick_labels=["A", "B", "C", "D"])
        else:
            ax.violinplot(data, showmedians=True)
            ax.set_xticks([1, 2, 3, 4], ["A", "B", "C", "D"])
        _labels(ax)
    elif family in {"heatmap", "contour"}:
        grid = np.sin(np.linspace(0, 3, 30))[:, None] + np.cos(np.linspace(0, 3, 30))[None, :]
        if family == "heatmap":
            image = ax.imshow(grid, origin="lower", aspect="auto")
        else:
            image = ax.contourf(grid, levels=12)
        colorbar = fig.colorbar(image, ax=ax, orientation="horizontal", pad=0.2)
        colorbar.ax.set_xlabel("Color value", rotation=0, labelpad=4.0)
        _labels(ax)
    elif family == "pie":
        ax.pie([4, 6, 3, 5], labels=["A", "B", "C", "D"], autopct="%1.0f%%")
    elif family == "errorbar":
        ax.errorbar(x, np.array([3, 6, 4, 8, 5, 7]) + seed / 10,
                    yerr=np.linspace(0.2, 0.6, 6), capsize=4, label="Mean")
        ax.legend()
        _labels(ax)
    elif family in {"area", "area_stacked"}:
        x_area = np.linspace(0, 8, 30)
        first = 1 + np.sin(x_area)
        second = 1 + np.cos(x_area)
        ax.stackplot(x_area, first, second, labels=["Area A", "Area B"])
        ax.legend()
        _labels(ax)
    else:
        raise HoldoutError("TEMPLATE_UNSUPPORTED", f"no generator for template {tid}")
    if tid == "H12":
        ax.set_ylim(-10000, 10000)
        ax.set_yticks([-10000, -5000, 0, 5000, 10000])
        ax.yaxis.set_major_formatter(FuncFormatter("{:,}".format))
        ax.tick_params(axis="y", rotation=0)
    return ax


def _counter_figure(fig: Any, counter: dict[str, Any]) -> tuple[Any, Any, dict[str, Any]]:
    import numpy as np
    from matplotlib.patches import Rectangle

    cid = counter["id"]
    ax = fig.subplots()
    target = None
    related = None
    injection: dict[str, Any] = {"kind": "legal_counterexample", "counterexample_id": cid}
    if cid in {"L02", "L08"}:
        ax.plot(np.linspace(0, 1, 50), np.sin(np.linspace(0, 8, 50)), label="Data")
        ax.legend(loc="center", frameon=cid == "L02")
        target = ax.text(0.02, 0.02, "Corner note", transform=ax.transAxes)
    elif cid == "L07":
        ax.imshow(np.arange(16).reshape(4, 4), origin="lower")
        target = ax.text(1.5, 1.5, "White label", color="white", ha="center")
    elif cid == "L09":
        image = ax.imshow(np.arange(16).reshape(4, 4), origin="lower")
        colorbar = fig.colorbar(image, ax=ax, orientation="horizontal", pad=0.25)
        colorbar.ax.set_xlabel("Value", rotation=0, labelpad=4.0)
        target = colorbar.ax.xaxis.label
    elif cid == "L11":
        target = fig.text(1.02, 0.5, "Tight page keeps this annotation",
                          ha="left", va="center", clip_on=False)
        return target, None, injection
    else:
        _labels(ax)
        if cid == "L01":
            target = ax.text(0.5, 0.5, "White background", ha="center",
                             bbox={"facecolor": "white", "edgecolor": "none", "pad": 3})
        elif cid == "L03":
            target = ax.text(0.30, 0.50, "I I", ha="left")
            related = ax.text(0.325, 0.50, "I I", ha="left")
        elif cid == "L04":
            target = ax.text(0.5, 0.5, "Rotated legal text", rotation=45, ha="center")
        elif cid == "L05":
            target = fig.text(0.995, 0.5, "Near edge", ha="right", va="center", clip_on=False)
        elif cid == "L06":
            target = ax.text(0.5, 0.5, "Semi-transparent cover", ha="center", va="center")
            fig.canvas.draw()
            box = target.get_window_extent(fig.canvas.get_renderer()).expanded(1.1, 1.3)
            related = Rectangle((box.x0 / fig.bbox.width, box.y0 / fig.bbox.height),
                                box.width / fig.bbox.width, box.height / fig.bbox.height,
                                transform=fig.transFigure, facecolor="black",
                                alpha=0.5, edgecolor="none", zorder=100)
            fig.add_artist(related)
        elif cid == "L10":
            target = ax.text(-0.08, 0.5, "Outside axes, inside page",
                             transform=ax.transAxes, clip_on=False, ha="left")
        elif cid == "L12":
            target = ax.text(0.5, 0.5, "Line one\nLine two\nLine three",
                             ha="center", va="center", linespacing=1.4)
        else:
            raise HoldoutError("COUNTEREXAMPLE_UNSUPPORTED", f"no generator for {cid}")
    return target, related, injection


def build_sample(sample: dict[str, Any], manifest: dict[str, Any]) -> BuiltSample:
    """Build one live figure solely from a frozen sample record."""
    import matplotlib as mpl
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from matplotlib.font_manager import fontManager
    from matplotlib.patches import Rectangle

    if not FONT_PATH.is_file():
        raise HoldoutError("FONT_UNAVAILABLE", f"required CJK fixture font is missing: {FONT_PATH}")
    fontManager.addfont(str(FONT_PATH))
    template = _template(manifest, sample)
    counter = _counter(manifest, sample)
    save_kwargs = {"bbox_inches": None, "pad_inches": 0.1, "transparent": False}
    if counter.get("save_override"):
        save_kwargs = {"bbox_inches": counter["save_override"]["bbox_inches"],
                       "pad_inches": 0.1, "transparent": False}
    with mpl.rc_context({
        "backend": "Agg",
        "figure.dpi": 100,
        "figure.figsize": [10.0, 6.0],
        "font.size": 10.0,
        "font.family": "DejaVu Sans",
        "axes.unicode_minus": False,
        "pdf.fonttype": 42,
        "savefig.transparent": False,
        "savefig.pad_inches": 0.1,
    }):
        fig = Figure(figsize=(10, 6), dpi=100, layout="constrained")
        FigureCanvasAgg(fig)
        if counter:
            target, related, injection = _counter_figure(fig, counter)
        else:
            ax = _chart(fig, template, int(sample["seed"]))
            tid = template["id"]
            variant = sample["variant"]
            title = f"{tid} benchmark title"
            if variant == "clip":
                title = f"{tid} clipped target title"
            elif variant == "occlude":
                title = f"{tid} occluded target title"
            elif variant == "overlap":
                title = f"{tid} overlapping target"
            elif variant == "missing_glyph":
                title = f"{tid} Trend \U00020000 chart"
            cjk = tid in {"H08", "H12"}
            target = (fig.suptitle(title, fontproperties=_font_properties(cjk), fontsize=14)
                      if tid == "H11" else
                      ax.set_title(title, fontproperties=_font_properties(cjk), fontsize=14,
                                   pad=8))
            if cjk:
                if tid == "H08":
                    ax.set_xlabel("时间 Time", fontproperties=_font_properties(True),
                                  rotation=0, labelpad=4.0)
                else:
                    ax.set_ylabel("数值 Units", fontproperties=_font_properties(True),
                                  rotation=0, labelpad=4.0, ha="right")
            related = None
            injection = {"kind": variant, "defect_class": sample.get("defect_class"),
                         "target_role": sample.get("target_role")}
            if variant == "clip":
                if tid == "H11":
                    target.set_ha("right")
                    target.set_x(1.08)
                else:
                    target.set_ha("right")
                    target.set_position((1.25, 1.0))
                target.set_clip_on(False)
            elif variant in {"occlude", "overlap"}:
                fig.canvas.draw()
                box = target.get_window_extent(fig.canvas.get_renderer())
                if variant == "occlude":
                    related = Rectangle(
                        ((box.x0 - 1) / fig.bbox.width, (box.y0 - 1) / fig.bbox.height),
                        (box.width + 2) / fig.bbox.width, (box.height + 2) / fig.bbox.height,
                        transform=fig.transFigure, facecolor="black", edgecolor="none", zorder=100)
                    fig.add_artist(related)
                else:
                    related = fig.text(box.x0 / fig.bbox.width, box.y0 / fig.bbox.height,
                                       f"{tid} target overlap", ha="left", va="bottom",
                                       fontsize=14, transform=fig.transFigure, zorder=100)
        return BuiltSample(fig, target, related, save_kwargs, injection)


def close_built(built: BuiltSample) -> None:
    built.figure.clear()


def _jsonable(value: Any) -> Any:
    if hasattr(value, "__dataclass_fields__"):
        return {key: _jsonable(item) for key, item in asdict(value).items()}
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, Path):
        return value.as_posix()
    return value


def _coverage(box: Any, target: Any) -> float:
    x0, y0 = max(box.x0, target.x0), max(box.y0, target.y0)
    x1, y1 = min(box.x1, target.x1), min(box.y1, target.y1)
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    return intersection / target.area if target.area > 0 else 0.0


def _validate_injection(built: BuiltSample, captured: Any) -> None:
    """Reject unreachable source-geometry mutations before writing the seal."""
    sources = captured.sources
    artists = captured.source_artists
    target_id = next((source.source_object_id for artist, source in zip(artists, sources, strict=False)
                      if artist is built.target), None)
    if target_id is None:
        raise HoldoutError("INJECTION_UNREACHABLE", "target artist is absent from capture inventory")
    related_id = None
    if built.related is not None:
        related_id = next((source.source_object_id for artist, source in zip(artists, sources, strict=False)
                           if artist is built.related), None)
    built.injection.update({"target_source_object_id": target_id,
                            "related_source_object_id": related_id,
                            "operand_status": "source_geometry_validated"})
    events = {event.source_object_id: event for event in captured.events
              if event.source_object_id is not None}
    target_event = events.get(target_id)
    if target_event is None or target_event.bbox_pdf is None:
        raise HoldoutError("INJECTION_UNREACHABLE", "target has no captured PDF geometry")
    built.injection["target_bbox_pdf_points"] = list(target_event.bbox_pdf.as_tuple())
    kind = built.injection.get("kind")
    if kind == "clip":
        box = target_event.bbox_pdf
        outside = max(0.0, -box.x0) + max(0.0, box.x1 - 720.0)
        if outside <= 0:
            raise HoldoutError("INJECTION_UNREACHABLE", "clip target does not cross the page boundary")
    elif kind == "occlude":
        related_event = events.get(related_id)
        if related_event is None or related_event.bbox_pdf is None:
            raise HoldoutError("INJECTION_UNREACHABLE", "occluder has no captured PDF geometry")
        coverage = _coverage(related_event.bbox_pdf, target_event.bbox_pdf)
        built.injection["source_bbox_coverage"] = coverage
        if related_event.sequence <= target_event.sequence or coverage < 0.90:
            raise HoldoutError("INJECTION_UNREACHABLE",
                               "occluder must be later and cover at least 90% of the target")
    elif kind == "overlap":
        related_event = events.get(related_id)
        if related_event is None or related_event.bbox_pdf is None:
            raise HoldoutError("INJECTION_UNREACHABLE", "overlap partner has no captured PDF geometry")
        a, b = target_event.bbox_pdf, related_event.bbox_pdf
        intersection = max(0.0, min(a.x1, b.x1) - max(a.x0, b.x0)) * max(
            0.0, min(a.y1, b.y1) - max(a.y0, b.y0))
        ratio = intersection / min(a.area, b.area) if min(a.area, b.area) > 0 else 0.0
        built.injection["source_bbox_overlap_ratio"] = ratio
        if ratio < 0.50:
            raise HoldoutError("INJECTION_UNREACHABLE",
                               "overlap partner covers less than 50% of the smaller source bbox")
    elif kind == "missing_glyph":
        occurrences = sum((source.text or "").count("\U00020000") for source in sources)
        warning = any("131072" in item.message for item in captured.warnings)
        if occurrences != 1 or not warning:
            raise HoldoutError("INJECTION_UNREACHABLE",
                               "U+20000 must occur once and emit a save-scoped warning")


def generate_one(sample: dict[str, Any], manifest: dict[str, Any],
                 output_dir: Path) -> dict[str, Any]:
    """Capture one deterministic input and return its seal entry and label."""
    from plotproof.capture import CaptureError, capture_pdf

    built = build_sample(sample, manifest)
    try:
        try:
            captured = capture_pdf(built.figure, **built.save_kwargs)
        except CaptureError as error:
            raise HoldoutError("CAPTURE_FAILED", f"sample {sample['id']}: {error}") from None
        _validate_injection(built, captured)
        sample_id = str(sample["id"])
        samples_dir = output_dir / "samples"
        samples_dir.mkdir(parents=True, exist_ok=True)
        pdf_path = samples_dir / f"{sample_id}.pdf"
        source_path = samples_dir / f"{sample_id}.source.json"
        pdf_path.write_bytes(captured.pdf_bytes)
        source_document = {
            "schema_version": 1,
            "sample_id": sample_id,
            "capture_revision": captured.capture_revision,
            "input_sha256": captured.input_sha256,
            "original_dpi": captured.original_dpi,
            "bbox_inches": captured.bbox_inches,
            "pad_inches": captured.pad_inches,
            "transparent": captured.transparent,
            "origin_display": captured.origin_display,
            "save_tight_bbox_inches": captured.save_tight_bbox_inches,
            "sources": _jsonable(captured.sources),
            "events": _jsonable(captured.events),
            "warnings": _jsonable(captured.warnings),
            "capture_issues": list(captured.capture_issues),
            "injection": built.injection,
            "label_review_status": "machine_generated_unreviewed",
        }
        source_path.write_bytes(canonical_json(source_document))
        target_id = built.injection["target_source_object_id"]
        target_event = next(event for event in captured.events
                            if event.source_object_id == target_id)
        label = {
            "sample_id": sample_id,
            "expected_state": sample["expected_state"],
            "defect_class": sample.get("defect_class"),
            "source_object_id": target_id if sample["expected_state"] == "FAIL" else None,
            "related_source_object_id": (built.injection["related_source_object_id"]
                                         if sample["expected_state"] == "FAIL" else None),
            "source_bbox_pdf_points": (list(target_event.bbox_pdf.as_tuple())
                                       if sample["expected_state"] == "FAIL" else None),
        }
        return {
            "id": sample_id,
            "pdf": f"samples/{sample_id}.pdf",
            "sha256": sha256_file(pdf_path),
            "size": pdf_path.stat().st_size,
            "source": f"samples/{sample_id}.source.json",
            "source_sha256": sha256_file(source_path),
            "label": label,
        }
    finally:
        close_built(built)


def generate_all(output_dir: Path) -> dict[str, Any]:
    """Generate all inputs and unreviewed labels, but never create a seal."""
    validate_environment(pinned_environment())
    manifest = load_manifest()
    records = [item for item in expand_samples(manifest) if item.get("split") == "holdout"]
    records.sort(key=lambda item: item["id"])
    if [item["id"] for item in records] != holdout_sample_ids(manifest):
        raise HoldoutError("HOLDOUT_PLAN_INVALID", "generator plan differs from frozen holdout IDs")
    # Fail before writing anything: a half-generated fixture set must never exist.
    for sample in records:
        close_built(build_sample(sample, manifest))
    if output_dir.exists() and any(output_dir.iterdir()):
        raise HoldoutError("OUTPUT_NOT_EMPTY",
                           "holdout output directory already exists and is not empty")
    output_dir.mkdir(parents=True, exist_ok=True)
    seal_samples = []
    labels = []
    for index, sample in enumerate(records, 1):
        generated = generate_one(sample, manifest, output_dir)
        seal_samples.append({key: value for key, value in generated.items() if key != "label"})
        labels.append(generated["label"])
        print(f"generated {index}/{len(records)} {sample['id']}", flush=True)
    labels_path = output_dir / "labels.json"
    write_json(labels_path, labels)
    review_log = output_dir / "label_review_log.json"
    write_json(review_log, [])
    code = code_fingerprint()
    revision = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, check=True,
                              capture_output=True, text=True).stdout.strip()
    generation = {
        "schema_version": 1,
        "generated_at_utc": datetime.now().astimezone().isoformat(),
        "revision": revision,
        "manifest_sha256": code[MANIFEST_KEY],
        "labels_sha256": sha256_file(labels_path),
        "label_review_log_sha256": sha256_file(review_log),
        "label_review_status": "machine_generated_unreviewed",
        "protocol_limitations": [
            "No independent custodian or human PDF label-review session is claimed.",
            "Synthetic templates measure cross-template generalization, not real-world accuracy.",
        ],
        "generator_sha256": code["benchmark/generate_holdout.py"],
        "evaluator_sha256": code["benchmark/run_holdout.py"],
        "code_sha256": code,
        "environment": pinned_environment(),
        "samples": seal_samples,
    }
    write_json(output_dir / "generation.json", generation)
    return generation


def seal_existing(holdout_dir: Path, review_log_path: Path, reviewed_by: str) -> dict[str, Any]:
    """Seal generated evidence only after an explicit human-review attestation."""
    reviewer = reviewed_by.strip()
    if not reviewer:
        raise HoldoutError("LABEL_REVIEW_REQUIRED", "a non-empty human reviewer is required")
    generation_path = holdout_dir / "generation.json"
    if not generation_path.is_file():
        raise HoldoutError("GENERATION_MISSING", "generation.json is missing; run --generate-only first")
    if (holdout_dir / "seal.json").exists():
        raise HoldoutError("SEAL_EXISTS", "holdout seal already exists; use a new output directory")
    generation = json.loads(generation_path.read_text(encoding="utf-8"))
    if generation.get("label_review_status") != "machine_generated_unreviewed":
        raise HoldoutError("GENERATION_INVALID", "generation.json is not an unreviewed generation record")
    if not review_log_path.is_file():
        raise HoldoutError("LABEL_REVIEW_MISSING", "label review log is missing")
    review_log = json.loads(review_log_path.read_text(encoding="utf-8"))
    manifest = load_manifest()
    validate_review_log(review_log, set(holdout_sample_ids(manifest)))
    code = code_fingerprint()
    environment = pinned_environment()
    if generation.get("code_sha256") != code:
        raise HoldoutError("CODE_CHANGED", "detector/evaluator source bytes changed after generation")
    if generation.get("environment") != environment:
        raise HoldoutError("ENVIRONMENT_NOT_PINNED", "runtime changed after generation")
    labels_path = holdout_dir / "labels.json"
    if generation.get("labels_sha256") != sha256_file(labels_path):
        raise HoldoutError("LABELS_CHANGED", "labels changed after generation")
    canonical_review = holdout_dir / "label_review_log.json"
    if review_log_path.resolve() != canonical_review.resolve():
        canonical_review.write_bytes(canonical_json(review_log))
    seal = dict(generation)
    seal.update({
        "sealed_at_utc": datetime.now(UTC).isoformat(),
        "label_review_status": "human_reviewed",
        "reviewed_by": reviewer,
        "label_review_log_sha256": sha256_file(canonical_review),
    })
    validate_seal(seal, holdout_dir, manifest, code, environment)
    write_json(holdout_dir / "seal.json", seal)
    return seal


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path,
                        default=Path(__file__).resolve().parent / "holdout")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--generate-only", action="store_true",
                      help="generate PDFs, source evidence and unreviewed labels; do not seal")
    mode.add_argument("--seal-reviewed", action="store_true",
                      help="seal existing generation after the logged human PDF review")
    parser.add_argument("--reviewed-by", help="non-empty human label reviewer identity")
    args = parser.parse_args()
    try:
        if args.seal_reviewed:
            if not args.reviewed_by:
                raise HoldoutError("LABEL_REVIEW_REQUIRED", "--seal-reviewed requires --reviewed-by")
            seal = seal_existing(args.output_dir, args.output_dir / "label_review_log.json",
                                 args.reviewed_by)
            print(f"HOLDOUT SEALED: {len(seal['samples'])} samples")
        else:
            if (args.output_dir / "seal.json").exists():
                raise HoldoutError("SEAL_EXISTS",
                                   "holdout seal already exists; use a new output directory")
            generation = generate_all(args.output_dir)
            print(f"HOLDOUT GENERATED (UNREVIEWED): {len(generation['samples'])} samples")
        return 0
    except (HoldoutError, OSError, ValueError) as error:
        if isinstance(error, HoldoutError):
            return emit_error(error)
        return emit_error(HoldoutError("GENERATION_FAILED", str(error)))


if __name__ == "__main__":
    raise SystemExit(main())
