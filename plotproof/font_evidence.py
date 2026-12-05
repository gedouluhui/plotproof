"""Bounded, local Unicode-cmap evidence for renderer-selected font files.

Capture supplies file paths and FreeType glyph IDs; this module never resolves a
font by family name and never treats PDF text extraction as glyph evidence.
"""
from __future__ import annotations

import struct
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path

from .evidence import FontGlyph, GlyphEvidence, SaveWarning, TextRecord, integer_id
from .units import AccountingError

_MAX_FILES = 64
_MAX_FILE_BYTES = 32 * 1024 * 1024
_MAX_TOTAL_BYTES = 128 * 1024 * 1024
_MAX_CMAP_ENTRIES = 1_000_000
_MAX_CODEPOINTS = 200_000
_CMAP_PREFERENCES = ((3, 10), (0, 6), (0, 4), (3, 1),
                     (0, 3), (0, 2), (0, 1), (0, 0))
_SFNT_SIGNATURES = {b'\x00\x01\x00\x00', b'OTTO', b'true', b'typ1'}


@dataclass(frozen=True)
class FontUse:
    source_object_id: int
    codepoint: int
    family: str
    path: str
    renderer_glyph_id: int
    selected: bool = True

    def __post_init__(self) -> None:
        integer_id(self.source_object_id, 'source_object_id')
        integer_id(self.codepoint, 'codepoint')
        if self.codepoint > 0x10FFFF or 0xD800 <= self.codepoint <= 0xDFFF:
            raise ValueError('invalid Unicode code point')
        if not isinstance(self.family, str) or not self.family:
            raise ValueError('font family must be a nonempty string')
        if not isinstance(self.path, str) or not Path(self.path).is_absolute():
            raise ValueError('font path must be an absolute local path')
        integer_id(self.renderer_glyph_id, 'renderer_glyph_id')
        if type(self.selected) is not bool:
            raise TypeError('selected must be a boolean')


@dataclass(frozen=True)
class FontLimits:
    max_files: int = _MAX_FILES
    max_file_bytes: int = _MAX_FILE_BYTES
    max_total_bytes: int = _MAX_TOTAL_BYTES
    max_cmap_entries: int = _MAX_CMAP_ENTRIES
    max_codepoints: int = _MAX_CODEPOINTS

    def __post_init__(self) -> None:
        ceilings = {'max_files': _MAX_FILES, 'max_file_bytes': _MAX_FILE_BYTES,
                    'max_total_bytes': _MAX_TOTAL_BYTES,
                    'max_cmap_entries': _MAX_CMAP_ENTRIES,
                    'max_codepoints': _MAX_CODEPOINTS}
        for name, ceiling in ceilings.items():
            value = getattr(self, name)
            if type(value) is not int or not 0 < value <= ceiling:
                raise ValueError(f'{name} must be an integer in [1, {ceiling}]')


@dataclass(frozen=True)
class FontCollection:
    glyphs: dict[int, tuple[GlyphEvidence, ...]]
    issues: tuple[str, ...]
    unknown_objects: tuple[dict, ...]
    summary: dict

    def to_dict(self) -> dict:
        return {'glyphs': {str(uid): [dict(g.__dict__) for g in evidence]
                           for uid, evidence in self.glyphs.items()},
                'issues': self.issues, 'unknown_objects': self.unknown_objects,
                'summary': self.summary}


class _CmapLimit(ValueError):
    pass


class _CmapMalformed(ValueError):
    pass


@dataclass(frozen=True)
class _Cmap:
    kind: str
    length: int
    entries: int
    segments: tuple = ()
    groups: tuple = ()
    glyphs: bytes = b''

    def get(self, codepoint: int) -> int | None:
        if self.kind == 0:
            return self.glyphs[codepoint] if codepoint < 256 else None
        if self.kind == '6':
            first, count = self.segments
            index = codepoint - first
            return struct.unpack_from('>H', self.glyphs, 2 * index)[0] if 0 <= index < count else None
        if self.kind == '10':
            first, count = self.segments
            index = codepoint - first
            return struct.unpack_from('>H', self.glyphs, 2 * index)[0] if 0 <= index < count else None
        if self.kind in ('12', '13'):
            for start, end, glyph in self.groups:
                if codepoint < start:
                    break
                if codepoint <= end:
                    return glyph if self.kind == '13' else glyph + codepoint - start
            return None
        # Format 4: (end, start, delta, range-offset field position, range offset).
        for end, start, delta, position, offset in self.segments:
            if codepoint > end:
                continue
            if codepoint < start:
                return None
            if offset == 0:
                return (codepoint + delta) & 0xFFFF
            address = position + offset + 2 * (codepoint - start)
            glyph = struct.unpack_from('>H', self.glyphs, address)[0]
            return (glyph + delta) & 0xFFFF if glyph else 0
        return None


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from('>H', data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from('>I', data, offset)[0]


def _parse_cmap(data: bytes, offset: int, length: int, fmt: int,
                max_entries: int) -> _Cmap:
    if length < 4 or offset < 0 or offset + length > len(data):
        raise _CmapMalformed('subtable bounds')
    table = memoryview(data)[offset:offset + length]
    if fmt == 0:
        if length != 262:
            raise _CmapMalformed('format 0 length')
        return _Cmap('0', length, 256, glyphs=bytes(table[6:262]))
    if fmt == 6:
        if length < 10:
            raise _CmapMalformed('format 6 header')
        first, count = _u16(data, offset + 6), _u16(data, offset + 8)
        if length != 10 + 2 * count:
            raise _CmapMalformed('format 6 length')
        return _Cmap('6', length, count, segments=(first, count), glyphs=bytes(table[10:]))
    if fmt == 10:
        if length < 20:
            raise _CmapMalformed('format 10 header')
        first, count = _u32(data, offset + 8), _u32(data, offset + 12)
        if length != 20 + 2 * count:
            raise _CmapMalformed('format 10 length')
        return _Cmap('10', length, count, segments=(first, count), glyphs=bytes(table[20:]))
    if fmt == 4:
        if length < 16 or length % 2:
            raise _CmapMalformed('format 4 header')
        count = _u16(data, offset + 6)
        if count == 0 or count % 2 or length < 16 + 8 * (count // 2):
            raise _CmapMalformed('format 4 segments')
        count //= 2
        ends = offset + 14
        starts = ends + 2 * count + 2
        deltas = starts + 2 * count
        ranges = deltas + 2 * count
        glyph_array = ranges + 2 * count
        segments = []
        entries = 0
        previous_end = -1
        for index in range(count):
            end, start = _u16(data, ends + 2 * index), _u16(data, starts + 2 * index)
            if start > end or end <= previous_end or end > 0xFFFF:
                raise _CmapMalformed('format 4 ordering')
            previous_end = end
            entries += end - start + 1
            if entries > max_entries:
                raise _CmapLimit('entry count')
            position = ranges + 2 * index
            delta, relative = _u16(data, deltas + 2 * index), _u16(data, position)
            if relative:
                address = position + relative
                span = address + 2 * (end - start + 1)
                if relative % 2 or address < glyph_array or span > offset + length:
                    raise _CmapMalformed('format 4 glyph array')
            segments.append((end, start, delta, position, relative))
        if segments[-1][0] != 0xFFFF:
            raise _CmapMalformed('format 4 sentinel')
        return _Cmap('4', length, entries, segments=tuple(segments), glyphs=bytes(table))
    if fmt in (12, 13):
        if length < 16:
            raise _CmapMalformed('format 12/13 header')
        declared, count = _u32(data, offset + 4), _u32(data, offset + 12)
        if declared != length or length != 16 + 12 * count:
            raise _CmapMalformed('format 12/13 length')
        groups = []
        entries = 0
        previous_end = -1
        for index in range(count):
            start, end, glyph = struct.unpack_from('>III', data, offset + 16 + 12 * index)
            if start > end or end > 0x10FFFF or start <= previous_end:
                raise _CmapMalformed('format 12/13 ordering')
            previous_end = end
            entries += end - start + 1
            if entries > max_entries:
                raise _CmapLimit('entry count')
            groups.append((start, end, glyph))
        return _Cmap(str(fmt), length, entries, groups=tuple(groups))
    raise _CmapMalformed('unsupported format')


def _font_cmap(data: bytes, max_entries: int) -> tuple[_Cmap, int]:
    if len(data) < 12 or data[:4] not in _SFNT_SIGNATURES:
        raise _CmapMalformed('SFNT header')
    count = _u16(data, 4)
    if count == 0 or count > 4096 or 12 + 16 * count > len(data):
        raise _CmapMalformed('table directory')
    cmap_table: tuple[int, int] | None = None
    maxp = None
    for index in range(count):
        entry = 12 + 16 * index
        tag = data[entry:entry + 4]
        offset, length = _u32(data, entry + 8), _u32(data, entry + 12)
        if offset > len(data) or length > len(data) - offset:
            raise _CmapMalformed('table bounds')
        if tag == b'cmap':
            if cmap_table is not None:
                raise _CmapMalformed('duplicate cmap')
            cmap_table = offset, length
        elif tag == b'maxp':
            maxp = offset, length
    if cmap_table is None:
        raise _CmapMalformed('cmap absent')
    if maxp is None or maxp[1] < 6:
        raise _CmapMalformed('maxp absent')
    num_glyphs = _u16(data, maxp[0] + 4)
    if num_glyphs == 0:
        raise _CmapMalformed('empty font')
    offset, length = cmap_table
    if length < 4 or _u16(data, offset) != 0:
        raise _CmapMalformed('cmap header')
    count = _u16(data, offset + 2)
    if count == 0 or count > 4096 or 4 + 8 * count > length:
        raise _CmapMalformed('cmap records')
    records: dict[tuple[int, int], int] = {}
    for index in range(count):
        platform, encoding, relative = struct.unpack_from('>HHI', data, offset + 4 + 8 * index)
        if relative > length - 4:
            raise _CmapMalformed('cmap subtable offset')
        records.setdefault((platform, encoding), relative)
    for key in _CMAP_PREFERENCES:
        if key in records:
            relative = records[key]
            fmt = _u16(data, offset + relative)
            if fmt in (12, 13):
                size = _u32(data, offset + relative + 4)
            elif fmt == 14:
                size = _u32(data, offset + relative + 2)
            else:
                size = _u16(data, offset + relative + 2)
            if size < 4 or size > length - relative:
                raise _CmapMalformed('cmap subtable length')
            cmap = _parse_cmap(data, offset + relative, size, fmt, max_entries)
            if cmap.kind in ('12', '13'):
                if any(glyph >= num_glyphs or (cmap.kind == '12' and glyph + end - start >= num_glyphs)
                       for start, end, glyph in cmap.groups):
                    raise _CmapMalformed('glyph ID out of range')
            return cmap, num_glyphs
    raise _CmapMalformed('Unicode cmap absent')


@dataclass
class _FileEvidence:
    file_id: str | None = None
    cmap: _Cmap | None = None
    num_glyphs: int | None = None
    reason: str | None = None


def _read_file(path: Path, limits: FontLimits, total_bytes: int) -> tuple[bytes | None, int, str | None]:
    try:
        stat = path.stat()
        if not path.is_file():
            return None, total_bytes, 'font_unavailable'
        if stat.st_size > limits.max_file_bytes:
            return None, total_bytes, 'font_byte_limit'
        if total_bytes + stat.st_size > limits.max_total_bytes:
            return None, total_bytes, 'font_total_byte_limit'
        with path.open('rb') as stream:
            data = stream.read(limits.max_file_bytes + 1)
    except (OSError, ValueError):
        return None, total_bytes, 'font_unavailable'
    if len(data) > limits.max_file_bytes:
        return None, total_bytes, 'font_byte_limit'
    if total_bytes + len(data) > limits.max_total_bytes:
        return None, total_bytes, 'font_total_byte_limit'
    return data, total_bytes + len(data), None


def _limits(value: FontLimits | Mapping[str, int] | None) -> FontLimits:
    if value is None:
        return FontLimits()
    if isinstance(value, FontLimits):
        return value
    if isinstance(value, Mapping):
        return FontLimits(**dict(value))
    raise ValueError('font limits must be FontLimits, a mapping, or None')


def collect_font_evidence(records: Sequence[TextRecord], uses: Sequence[FontUse],
                          warnings: Sequence[SaveWarning] = (), *,
                          limits: FontLimits | Mapping[str, int] | None = None) -> FontCollection:
    """Map source code points to hash-bound cmap IDs for renderer-selected fonts."""
    limits = _limits(limits)
    warnings = tuple(warnings)
    by_id = {record.source_object_id: record for record in records}
    if len(by_id) != len(records):
        raise AccountingError('duplicate text source ID in font collection')
    requested: dict[tuple[int, int], list[FontUse]] = {}
    for record in records:
        if not record.is_unit:
            continue
        for codepoint in sorted({ord(char) for char in record.text if not char.isspace()}):
            requested[record.source_object_id, codepoint] = []
    all_requested = set(requested)
    issues: set[str] = set()
    unknown_objects: list[dict] = []
    if len(requested) > limits.max_codepoints:
        issues.add('font_codepoint_limit')
        keys = sorted(requested, key=lambda key: (key[0], key[1]))
        for uid, _ in keys[limits.max_codepoints:]:
            if not any(item['source_object_id'] == uid for item in unknown_objects):
                unknown_objects.append({'source_object_id': uid, 'reason': 'font_codepoint_limit'})
        requested = {key: [] for key in keys[:limits.max_codepoints]}
    seen_uses = set()
    for use in uses:
        key = use.source_object_id, use.codepoint
        if use.source_object_id not in by_id:
            raise AccountingError('font use references an unknown text ID')
        if key not in all_requested:
            if by_id[use.source_object_id].is_unit:
                raise AccountingError('font use references an unknown text code point')
            continue
        if key not in requested:
            continue
        identity = (use.source_object_id, use.codepoint, use.family, use.path,
                    use.renderer_glyph_id, use.selected)
        if identity not in seen_uses:
            seen_uses.add(identity)
            requested[key].append(use)

    files: dict[str, _FileEvidence] = {}
    file_order: list[str] = []
    total_bytes = 0

    def load(path: str) -> _FileEvidence:
        nonlocal total_bytes
        if path in files:
            return files[path]
        if len(file_order) >= limits.max_files:
            evidence = _FileEvidence(reason='font_file_limit')
            issues.add('font_file_limit')
            files[path] = evidence
            return evidence
        file_order.append(path)
        data, total_bytes, reason = _read_file(Path(path), limits, total_bytes)
        if reason is not None or data is None:
            issue = reason or 'font_unavailable'
            issues.add(issue)
            evidence = _FileEvidence(reason=issue)
        else:
            file_id = 'sha256:' + sha256(data).hexdigest()
            try:
                cmap, num_glyphs = _font_cmap(data, limits.max_cmap_entries)
                evidence = _FileEvidence(file_id, cmap, num_glyphs)
            except _CmapLimit:
                reason = 'cmap_entry_limit'
                issues.add(reason)
                evidence = _FileEvidence(file_id=file_id, reason=reason)
            except (_CmapMalformed, struct.error, OverflowError):
                reason = 'malformed_cmap'
                issues.add(reason)
                evidence = _FileEvidence(file_id=file_id, reason=reason)
        files[path] = evidence
        return evidence

    glyphs: dict[int, list[GlyphEvidence]] = {}
    counts = {'covered': 0, 'missing': 0, 'unknown': 0}
    for (uid, codepoint), font_uses in sorted(requested.items()):
        fonts = []
        reasons = []
        if not font_uses:
            reasons.append('font_provenance_unavailable')
            fonts.append(FontGlyph('unknown', None, None, 'unknown',
                                   'font_provenance_unavailable'))
        for use in font_uses:
            file = load(use.path)
            if file.reason is not None:
                fonts.append(FontGlyph(use.family, file.file_id, None, 'unknown',
                                       file.reason, use.renderer_glyph_id))
                continue
            cmap, num_glyphs = file.cmap, file.num_glyphs
            if cmap is None or num_glyphs is None:
                fonts.append(FontGlyph(use.family, file.file_id, None, 'unknown',
                                       'font_evidence_incomplete', use.renderer_glyph_id))
                issues.add('font_evidence_incomplete')
                continue
            glyph_id = cmap.get(codepoint)
            if glyph_id is not None and glyph_id >= num_glyphs:
                fonts.append(FontGlyph(use.family, file.file_id, glyph_id, 'unknown',
                                       'renderer_cmap_mismatch', use.renderer_glyph_id))
                issues.add('renderer_cmap_mismatch')
                continue
            if use.selected and (glyph_id or 0) != use.renderer_glyph_id:
                fonts.append(FontGlyph(use.family, file.file_id, glyph_id, 'unknown',
                                       'renderer_cmap_mismatch', use.renderer_glyph_id))
                issues.add('renderer_cmap_mismatch')
            else:
                fonts.append(FontGlyph(use.family, file.file_id, glyph_id, 'known',
                                       None, use.renderer_glyph_id if use.selected else None))
        glyph = GlyphEvidence(codepoint, tuple(fonts), warnings, tuple(reasons))
        glyphs.setdefault(uid, []).append(glyph)
        counts[glyph.coverage] += 1
    total = sum(counts.values())
    if total == 0:
        status = 'empty'
    elif counts['unknown'] == 0 and not issues:
        status = 'complete'
    elif counts['covered'] + counts['missing'] == 0:
        status = 'unavailable'
    else:
        status = 'partial'
    file_rows = []
    for path in file_order:
        file = files[path]
        families = sorted({use.family for use in uses if use.path == path})
        file_rows.append({'file_id': file.file_id, 'families': tuple(families),
                          'cmap_entries': None if file.cmap is None else file.cmap.entries,
                          'status': 'known' if file.reason is None else 'unknown',
                          'reason': file.reason})
    summary = {'status': status, 'codepoints': total, **counts,
               'font_files': len(file_order), 'files': tuple(file_rows),
               'issues': tuple(sorted(issues)), 'limits': asdict(limits)}
    return FontCollection({uid: tuple(items) for uid, items in glyphs.items()},
                          tuple(sorted(issues)), tuple(unknown_objects), summary)
