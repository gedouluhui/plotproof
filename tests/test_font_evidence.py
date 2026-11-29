"""Local cmap evidence from the fonts selected by the real PDF text renderer."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from importlib import import_module, util
from pathlib import Path
import struct

from fontTools import subset
from fontTools.ttLib import TTFont
import matplotlib as mpl
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.font_manager import FontProperties, findfont
import pytest

from _core_fixtures import module, text_record, pdf_chars, Rect, Transform
from plotproof.capture import capture_pdf
from plotproof.core import check_core
from plotproof.evidence import SaveWarning


def font_module():
    assert util.find_spec('plotproof.font_evidence') is not None, 'font cmap collector missing'
    return import_module('plotproof.font_evidence')


def dejavu(style='normal'):
    return Path(findfont(FontProperties(family=['DejaVu Sans'], style=style),
                         fallback_to_default=False, rebuild_if_missing=False))


def subset_font(destination: Path, text: str, family: str | None = None):
    options = subset.Options()
    options.name_IDs = ['*']
    options.name_languages = ['*']
    font = TTFont(dejavu())
    try:
        subsetter = subset.Subsetter(options=options)
        subsetter.populate(text=text)
        subsetter.subset(font)
        if family is not None:
            names = font['name']
            for record in names.names:
                if record.nameID in (1, 16):
                    record.string = family.encode(record.getEncoding())
                elif record.nameID in (4, 17):
                    record.string = (family + ' Regular').encode(record.getEncoding())
                elif record.nameID == 6:
                    record.string = family.replace(' ', '').encode(record.getEncoding())
        font.save(destination)
    finally:
        font.close()
    return destination


def glyph_id(path, codepoint):
    from matplotlib.ft2font import FT2Font
    font = FT2Font(str(path))
    return font.get_char_index(codepoint)


def use(uid, codepoint, path, glyph_id):
    return font_module().FontUse(uid, codepoint, 'Test Sans', str(path), glyph_id)


def collect(records, uses, warnings=(), **limits):
    return font_module().collect_font_evidence(records, uses, warnings, limits=limits)


def test_present_glyph_has_hash_bound_cmap_evidence():
    path = dejavu()
    result = collect((text_record(text='A'),), (use(1, 65, path, 36),))
    glyph = result.glyphs[1][0]
    assert result.issues == () and result.unknown_objects == ()
    assert glyph.coverage == 'covered'
    assert glyph.fonts[0].glyph_id == 36
    assert glyph.fonts[0].file_id == 'sha256:' + sha256(path.read_bytes()).hexdigest()
    assert glyph.fonts[0].cmap_status == 'known'
    assert result.summary['status'] == 'complete'
    assert result.summary['covered'] == 1


def test_missing_glyph_requires_cmap_and_save_warning_not_extracted_character():
    path = dejavu()
    warning = SaveWarning('UserWarning',
        'Glyph 131072 (test character) missing from font(s) Test Sans.')
    missing = collect((text_record(text='A\U00020000'),),
                      (use(1, 65, path, 36), use(1, 0x20000, path, 0)), (warning,))
    glyph = missing.glyphs[1][1]
    assert glyph.coverage == 'missing' and glyph.proven_missing
    assert glyph.fonts[0].glyph_id is None and glyph.fonts[0].cmap_status == 'known'
    record = text_record(text='A\U00020000')
    chars = pdf_chars(record.text)
    failed = check_core(records=(record,), chars=chars, fills=(), glyphs=missing.glyphs,
                        transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000),
                        source_units_total=1)
    assert failed.overall_state == 'FAIL'
    assert [(f.rule_id, f.confidence) for f in failed.findings] == [('D4', 'high')]
    assert failed.findings[0].evidence['assessment'] == 'missing'
    # The identical extracted code point without cmap/warning proof is not D4 evidence.
    no_warning = collect((record,), (use(1, 65, path, 36), use(1, 0x20000, path, 0)))
    clean = check_core(records=(record,), chars=chars, fills=(), glyphs=no_warning.glyphs,
                       transform=Transform(72, 0, 0), page=Rect(0, 0, 1000, 1000),
                       source_units_total=1)
    assert clean.overall_state == 'UNKNOWN'
    assert [(f.rule_id, f.confidence) for f in clean.findings] == [('D4', 'medium')]
    assert clean.findings[0].evidence['assessment'] == 'missing'


def test_subset_font_uses_its_remapped_cmap_and_absent_codepoint(tmp_path):
    path = subset_font(tmp_path / 'subset.ttf', 'A')
    font = TTFont(path)
    try:
        cmap = font.getBestCmap()
        expected = font.getGlyphID(cmap[65])
        assert set(cmap) == {65} and expected > 0
    finally:
        font.close()
    result = collect((text_record(text='AB'),),
                     (use(1, 65, path, expected), use(1, 66, path, 0)))
    assert [g.coverage for g in result.glyphs[1]] == ['covered', 'missing']
    assert result.glyphs[1][0].fonts[0].glyph_id == expected
    assert result.glyphs[1][1].fonts[0].glyph_id is None
    assert result.summary['font_files'] == 1


def test_capture_records_actual_fallback_font_per_rendered_codepoint(tmp_path):
    from matplotlib import font_manager
    base = subset_font(tmp_path / 'base.ttf', 'A', 'PlotProof Base')
    fallback = subset_font(tmp_path / 'fallback.ttf', 'B', 'PlotProof Fallback')
    font_manager.fontManager.addfont(str(base))
    font_manager.fontManager.addfont(str(fallback))
    fig = Figure(figsize=(3, 1), dpi=100)
    FigureCanvasAgg(fig)
    fig.text(.1, .5, 'AB', fontproperties=FontProperties(
        family=['PlotProof Base', 'PlotProof Fallback'], size=16))
    with mpl.rc_context({'pdf.fonttype': 42, 'pdf.use14corefonts': False}):
        captured = capture_pdf(fig)
    by_cp = {item.codepoint: item for item in captured.font_uses if item.selected}
    assert by_cp[65].path == str(base.resolve())
    assert by_cp[66].path == str(fallback.resolve())
    records = (text_record(text='AB'),)
    result = collect(records, captured.font_uses, captured.warnings)
    assert [g.coverage for g in result.glyphs[1]] == ['covered', 'covered']
    assert len({next(f.file_id for f in g.fonts if f.renderer_glyph_id is not None)
                for g in result.glyphs[1]}) == 2
    assert result.issues == ()


def test_unknown_font_is_explicit_d4_unknown_never_missing(tmp_path):
    absent = tmp_path / 'deleted.ttf'
    warning = SaveWarning('UserWarning',
        'Glyph 131072 (test character) missing from font(s) Test Sans.')
    result = collect((text_record(text='\U00020000'),),
                     (use(1, 0x20000, absent, 0),), (warning,))
    glyph = result.glyphs[1][0]
    assert glyph.coverage == 'unknown' and not glyph.proven_missing
    assert glyph.fonts[0].file_id is None
    assert glyph.fonts[0].cmap_status == 'unknown'
    assert glyph.fonts[0].reason == 'font_unavailable'
    assert result.summary['status'] == 'unavailable'
    record = text_record(text='\U00020000')
    checked = check_core(records=(record,), chars=pdf_chars(record.text), fills=(),
                         glyphs=result.glyphs, transform=Transform(72, 0, 0),
                         page=Rect(0, 0, 1000, 1000), source_units_total=1)
    assert checked.overall_state == 'UNKNOWN'
    assert [(f.rule_id, f.confidence) for f in checked.findings] == [('D4', 'medium')]
    assert checked.findings[0].evidence['assessment'] == 'unknown'
    assert checked.findings[0].evidence['reasons'] == ('font_unavailable',)


def test_missing_capture_provenance_is_unknown_for_each_source_codepoint(tmp_path):
    records = (text_record(1, 'AB'), text_record(2, 'C'))
    result = collect(records, (use(2, 67, dejavu(), glyph_id(dejavu(), 67)),))
    assert [g.coverage for g in result.glyphs[1]] == ['unknown', 'unknown']
    assert result.glyphs[1][0].fonts[0].reason == 'font_provenance_unavailable'
    assert result.glyphs[2][0].coverage == 'covered'
    assert result.summary['status'] == 'partial'
    assert result.unknown_objects == ()


def test_multiple_fonts_and_repeated_codepoints_are_bound_to_source_ids():
    regular, italic = dejavu(), dejavu('italic')
    records = (text_record(1, 'AA'), text_record(2, 'A'))
    uses = (use(1, 65, regular, 36), use(1, 65, italic, 36), use(2, 65, regular, 36))
    result = collect(records, uses)
    assert len(result.glyphs[1]) == len(result.glyphs[2]) == 1
    assert len(result.glyphs[1][0].fonts) == 2
    assert len(result.glyphs[2][0].fonts) == 1
    assert len({f.file_id for f in result.glyphs[1][0].fonts}) == 2
    assert result.summary['font_files'] == 2


def test_format4_range_offset_cannot_point_back_into_segment_arrays():
    module = font_module()
    data = struct.pack('>HHHHHHH', 4, 32, 0, 4, 4, 1, 0)
    data += struct.pack('>HH', 65, 0xFFFF) + struct.pack('>H', 0)
    data += struct.pack('>HH', 65, 0xFFFF)
    data += struct.pack('>HH', 0, 1)
    data += struct.pack('>HH', 2, 0)
    with pytest.raises(module._CmapMalformed):
        module._parse_cmap(data, 0, len(data), 4, 100)


def test_malformed_cmap_is_unknown_and_does_not_call_fonttools_parser(tmp_path, monkeypatch):
    source = dejavu().read_bytes()
    num_tables = struct.unpack_from('>H', source, 4)[0]
    cmap_offset = None
    for index in range(num_tables):
        entry = 12 + 16 * index
        if source[entry:entry + 4] == b'cmap':
            cmap_offset = struct.unpack_from('>I', source, entry + 8)[0]
            break
    assert cmap_offset is not None
    record_count = struct.unpack_from('>H', source, cmap_offset + 2)[0]
    selected = None
    for index in range(record_count):
        platform, encoding, relative = struct.unpack_from('>HHI', source, cmap_offset + 4 + 8 * index)
        if (platform, encoding) == (3, 10):
            selected = cmap_offset + relative
            break
    assert selected is not None
    malformed = bytearray(source)
    struct.pack_into('>H', malformed, selected, 0xFFFF)
    path = tmp_path / 'malformed.ttf'
    path.write_bytes(malformed)

    import fontTools.ttLib
    monkeypatch.setattr(fontTools.ttLib, 'TTFont',
                        lambda *a, **k: pytest.fail('malformed cmap reached fontTools'))
    result = collect((text_record(text='A'),), (use(1, 65, path, 36),))
    glyph = result.glyphs[1][0]
    assert glyph.coverage == 'unknown' and not glyph.proven_missing
    assert glyph.fonts[0].cmap_status == 'unknown'
    assert glyph.fonts[0].reason == 'malformed_cmap'
    assert 'malformed_cmap' in result.issues


@pytest.mark.parametrize('limits,reason', [
    ({'max_files': 0}, 'invalid_font_limits'),
    ({'max_file_bytes': 1}, 'font_byte_limit'),
    ({'max_total_bytes': 1}, 'font_total_byte_limit'),
    ({'max_cmap_entries': 1}, 'cmap_entry_limit'),
    ({'max_codepoints': 1}, 'font_codepoint_limit'),
])
def test_font_resource_limits_fail_unknown_not_missing(tmp_path, limits, reason):
    path = dejavu()
    uses = (use(1, 65, path, 36), use(1, 66, path, 37))
    if reason == 'invalid_font_limits':
        with pytest.raises(ValueError, match='max_files'):
            collect((text_record(text='AB'),), uses, **limits)
        return
    result = collect((text_record(text='AB'),), uses, **limits)
    assert reason in result.issues
    assert result.summary['status'] != 'complete'
    assert all(not glyph.proven_missing for evidence in result.glyphs.values() for glyph in evidence)
    if reason == 'font_codepoint_limit':
        assert result.unknown_objects
    else:
        assert any(g.coverage == 'unknown' for evidence in result.glyphs.values() for g in evidence)


def test_font_file_count_limit_marks_unread_additional_font_unknown():
    first, second = dejavu(), dejavu('italic')
    result = collect((text_record(text='A'),),
                     (use(1, 65, first, 36), use(1, 65, second, 36)), max_files=1)
    assert 'font_file_limit' in result.issues
    glyph = result.glyphs[1][0]
    assert glyph.coverage == 'unknown'
    assert {font.cmap_status for font in glyph.fonts} == {'known', 'unknown'}


def test_renderer_cmap_disagreement_is_unknown_not_missing():
    path = dejavu()
    result = collect((text_record(text='A'),), (use(1, 65, path, 0),))
    glyph = result.glyphs[1][0]
    assert glyph.coverage == 'unknown'
    assert glyph.fonts[0].cmap_status == 'unknown'
    assert glyph.fonts[0].reason == 'renderer_cmap_mismatch'
    assert 'renderer_cmap_mismatch' in result.issues
