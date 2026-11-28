"""D3's declared operation budget skips the whole pair loop, never a subset."""
import json
from dataclasses import replace

import pytest

from _core_fixtures import module, text_record, pdf_chars, Rect, Transform
from plotproof import rules
from test_export import bars, figure
from plotproof.export import check_figure


def facts(count):
    records = tuple(text_record(i + 1, chr(97 + i), Rect(10 + i * 20, 10, 20 + i * 20, 20))
                    for i in range(count))
    chars = tuple(module('evidence').PdfChar(r.text, r.bbox_display) for r in records)
    return records, chars


def core(count, budget, fills=()):
    records, chars = facts(count)
    return module('core').check_core(
        records=records, chars=chars, fills=fills, glyphs={},
        transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000),
        source_units_total=count, max_d3_work=budget)


def test_small_budget_skips_all_d3_pairs_and_makes_core_unknown(monkeypatch):
    def forbidden(*args):
        pytest.fail('D3 pair evaluation must be skipped entirely')
    monkeypatch.setattr(rules, '_d3', forbidden)
    result = core(6, 1)
    assert result.overall_state == 'UNKNOWN'
    assert result.coverage['ratio'] == 1
    assert result.findings == ()
    budget = result.to_dict()['complexity_budget']
    assert budget['skipped'] is True
    assert budget['supported_units'] == 6
    assert budget['pair_count'] == 15
    assert budget['limit'] == 1
    assert budget['estimated_work'] > budget['limit']
    assert budget['formula']
    json.dumps(result.to_dict(), allow_nan=False)


def test_estimate_has_transparent_closed_form_components():
    records, chars = facts(4)
    units = module('units').enumerate_units(records, Transform(72, 0, 0), Rect(0, 0, 1000, 1000), 4)
    alignment = module('alignment').align_units(units, chars, {})
    estimate = rules.estimate_d3_work(alignment)
    assert estimate['supported_units'] == 4
    assert estimate['operand_boxes'] == 4
    assert estimate['pair_count'] == 6
    assert estimate['operand_work'] == 12
    assert estimate['intersection_work'] == 12
    assert estimate['witness_work'] == 6
    assert estimate['union_sort_work'] == 108
    assert estimate['cut_union_work'] == 54
    assert estimate['fill_work'] == 0
    assert estimate['background_intersection_work'] == 0
    assert estimate['fixed_overhead'] == 192
    assert estimate['estimated_work'] == 384


def test_fill_scans_are_included_in_d3_budget(monkeypatch):
    fills = tuple(module('occlusion').FilledRecord(
        source_object_id=10_000 + i, box_pdf=Rect(0, 0, 1, 1), artist_class='Patch',
        path_kind='axis_aligned_rectangle', path_is_concave=False, fancybox=None,
        facecolor_alpha=1.0, artist_alpha=1.0, paint_order=i, filled_area=1.0,
        owner_unit_id=None, image_opacity=None) for i in range(2_000))
    records, chars = facts(2)
    alignment = module('alignment').align_units(
        module('units').enumerate_units(records, Transform(72, 0, 0), Rect(0, 0, 1000, 1000), 2), chars, {})
    estimate = rules.estimate_d3_work(alignment, fills)
    assert estimate['fill_count'] == 2_000
    assert estimate['estimated_work'] > 36

    def forbidden(*args):
        pytest.fail('fill-heavy D3 must be skipped when its declared budget is exceeded')

    monkeypatch.setattr(rules, '_d3', forbidden)
    result = core(2, 36, fills)
    assert result.overall_state == 'UNKNOWN'
    assert result.complexity_budget['skipped'] is True


def test_union_sort_work_alone_cannot_exceed_declared_budget(monkeypatch):
    records = (text_record(1, 'aaaaaaaaaa', Rect(10, 10, 110, 20)),
               text_record(2, 'bbbbbbbbbb', Rect(210, 10, 310, 20)))
    chars = pdf_chars('aaaaaaaaaa', x=10) + pdf_chars('bbbbbbbbbb', x=210)
    alignment = module('alignment').align_units(
        module('units').enumerate_units(records, Transform(72, 0, 0), Rect(0, 0, 1000, 1000), 2), chars, {})
    sort_only = 2 * rules._union_sort_work(10) + rules._union_sort_work(100)

    def forbidden(*args):
        pytest.fail('D3 executed even though union sorting alone exceeded its budget')

    monkeypatch.setattr(rules, '_d3', forbidden)
    result = module('core').check_core(
        records=records, chars=chars, fills=(), glyphs={},
        transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000),
        source_units_total=2, max_d3_work=sort_only - 1)
    assert result.overall_state == 'UNKNOWN'
    assert result.complexity_budget['skipped'] is True
    assert result.complexity_budget['estimated_work'] > sort_only - 1


def test_full_aligned_witness_scan_is_included_in_budget():
    records = (text_record(1, 'a' * 100, Rect(10, 10, 110, 20)),
               text_record(2, 'b' * 100, Rect(10, 10, 110, 20)))
    chars = pdf_chars('a' * 100, x=10, width=1) + pdf_chars('b' * 100, x=10, width=1)
    alignment = module('alignment').align_units(
        module('units').enumerate_units(records, Transform(72, 0, 0), Rect(0, 0, 1000, 1000), 2), chars, {})
    estimate = rules.estimate_d3_work(alignment)
    assert estimate['witness_work'] == 10_000
    assert estimate['intersection_work'] == 20_000


def test_budget_boundary_is_inclusive_and_normal_budget_preserves_findings():
    records, chars = facts(2)
    records = (records[0], replace(records[1], bbox_display=Rect(15, 10, 25, 20)))
    chars = (chars[0], replace(chars[1], box=records[1].bbox_display))
    options = dict(records=records, chars=chars, fills=(), glyphs={},
                   transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000), source_units_total=2)
    estimate = rules.estimate_d3_work(module('alignment').align_units(
        module('units').enumerate_units(records, options['transform'], options['page'], 2), chars, {}))
    at_boundary = module('core').check_core(**options, max_d3_work=estimate['estimated_work'])
    assert at_boundary.overall_state == 'FAIL'
    assert [(f.rule_id, f.confidence) for f in at_boundary.findings] == [('D3', 'high')]
    assert at_boundary.complexity_budget is None
    assert core(6, 1_000_000).complexity_budget is None


def test_skipped_d3_does_not_hide_existing_fail_or_error():
    records, chars = facts(3)
    records = (*records, text_record(9, 'x', Rect(-5, 10, 5, 20)))
    chars = (*chars, module('evidence').PdfChar('x', records[-1].bbox_display))
    options = dict(records=records, chars=chars, fills=(), glyphs={},
                   transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000),
                   source_units_total=4, max_d3_work=1)
    failed = module('core').check_core(**options)
    assert failed.overall_state == 'FAIL'
    assert any(f.rule_id == 'D1' for f in failed.findings)
    errored = module('core').check_core(**options, errors=({'stage': 'capture', 'message': 'limited'},))
    assert errored.overall_state == 'ERROR'


def test_export_marks_d3_not_assessed_and_keeps_d4_not_assessed():
    fig = figure()
    bars(fig)
    report = check_figure(fig, max_d3_work=1)
    assert report.state == 'UNKNOWN'
    assert 'D1_clipped_text' in report.assessed
    assert 'D3_overlapping_text' in report.not_assessed
    assert 'D4_missing_glyph' in report.not_assessed
    assert report.complexity_budget['skipped'] is True
    assert not any(f['rule_id'] == 'D3' for f in report.findings)
    assert report.to_dict()['complexity_budget']['estimated_work'] > 1


@pytest.mark.parametrize('budget', [0, -1, True, 1.5, '10'])
def test_invalid_library_budget_fails_before_capture(monkeypatch, budget):
    monkeypatch.setattr('plotproof.export._check_figure',
                        lambda *a, **k: pytest.fail('capture must not run'))
    with pytest.raises(ValueError, match='max_d3_work'):
        check_figure(object(), max_d3_work=budget)


def test_invalid_core_budget_fails_before_accounting():
    with pytest.raises(ValueError, match='max_d3_work'):
        core(0, 0)
