"""Internal immutable evidence records; collectors, not these types, attest provenance."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass

from .geometry import Rect, finite_number


def integer_id(value: int, name: str) -> None:
    if type(value) is not int or value < 0:
        raise ValueError(f'{name} must be a nonnegative integer')


def alpha(value: float) -> float:
    result = finite_number(value, 'alpha')
    if not 0 <= result <= 1:
        raise ValueError('alpha must be in [0, 1]')
    return result


@dataclass(frozen=True)
class TextRecord:
    source_object_id: int
    text: str
    bbox_display: Rect
    font_size_pt: float
    text_alpha: float
    artist_alpha: float
    visible: bool
    rotation: float
    clip_box_display: Rect | None
    tick_location: float | None
    view_limits: tuple[float, float] | None
    is_unit: bool
    exclusion_reason: str | None
    paint_order: int | None
    background_patch_id: int | None

    def __post_init__(self) -> None:
        integer_id(self.source_object_id, 'source_object_id')
        if not isinstance(self.text, str):
            raise TypeError('text must be a string')
        if type(self.visible) is not bool or type(self.is_unit) is not bool:
            raise TypeError('visible and is_unit must be booleans')
        if not isinstance(self.bbox_display, Rect):
            raise TypeError('bbox_display must be a Rect')
        if self.clip_box_display is not None and not isinstance(self.clip_box_display, Rect):
            raise TypeError('clip_box_display must be a Rect or None')
        object.__setattr__(self, 'font_size_pt', finite_number(self.font_size_pt, 'font_size_pt'))
        if self.font_size_pt <= 0:
            raise ValueError('font_size_pt must be positive')
        object.__setattr__(self, 'rotation', finite_number(self.rotation, 'rotation'))
        for name in ('text_alpha', 'artist_alpha'):
            object.__setattr__(self, name, alpha(getattr(self, name)))
        for name in ('paint_order', 'background_patch_id'):
            if getattr(self, name) is not None:
                integer_id(getattr(self, name), name)
        tick_location, view_limits = self.tick_location, self.view_limits
        if (tick_location is None) != (view_limits is None):
            raise ValueError('tick location and view limits must both be present or absent')
        if tick_location is not None and view_limits is not None:
            object.__setattr__(self, 'tick_location', finite_number(tick_location, 'tick_location'))
            if len(view_limits) != 2:
                raise ValueError('view_limits must have two endpoints')
            object.__setattr__(self, 'view_limits', tuple(finite_number(x, 'view_limit') for x in view_limits))


@dataclass(frozen=True)
class PdfChar:
    text: str
    box: Rect

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or len(self.text) != 1:
            raise ValueError('PdfChar requires one Unicode character')
        if not isinstance(self.box, Rect):
            raise TypeError('PdfChar box must be a Rect')


@dataclass(frozen=True)
class SaveWarning:
    category: str
    message: str


@dataclass(frozen=True)
class FontGlyph:
    family: str
    file_id: str | None
    glyph_id: int | None
    cmap_status: str = 'known'
    reason: str | None = None
    renderer_glyph_id: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.family, str) or not self.family:
            raise ValueError('font family must be a nonempty string')
        if self.file_id is not None and not isinstance(self.file_id, str):
            raise TypeError('file_id must be a string or None')
        if self.cmap_status not in ('known', 'unknown'):
            raise ValueError('cmap_status must be known or unknown')
        if self.reason is not None and (not isinstance(self.reason, str) or not self.reason):
            raise ValueError('font reason must be a nonempty string or None')
        for name in ('glyph_id', 'renderer_glyph_id'):
            value = getattr(self, name)
            if value is not None:
                integer_id(value, name)

    @property
    def missing(self) -> bool:
        return (self.cmap_status == 'known' and self.file_id is not None
                and (self.glyph_id is None or self.glyph_id == 0))


_WARNING = re.compile(r'^Glyph (\d+)\s+\([^\n]*\) missing from font\(s\) (.+)\.$')


@dataclass(frozen=True)
class GlyphEvidence:
    codepoint: int
    fonts: tuple[FontGlyph, ...]
    warnings: tuple[SaveWarning, ...]
    reasons: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        integer_id(self.codepoint, 'codepoint')
        if self.codepoint > 0x10FFFF or 0xD800 <= self.codepoint <= 0xDFFF:
            raise ValueError('invalid Unicode code point')
        object.__setattr__(self, 'fonts', tuple(self.fonts))
        object.__setattr__(self, 'warnings', tuple(self.warnings))
        object.__setattr__(self, 'reasons', tuple(dict.fromkeys(self.reasons)))
        if not all(isinstance(reason, str) and reason for reason in self.reasons):
            raise ValueError('glyph reasons must be nonempty strings')

    @property
    def coverage(self) -> str:
        """Cmap assessment independent of warning attribution and alignment."""
        if not self.fonts or any(font.cmap_status != 'known' for font in self.fonts):
            return 'unknown'
        if any(font.glyph_id is not None and font.glyph_id > 0 for font in self.fonts):
            return 'covered'
        if all(font.missing for font in self.fonts):
            return 'missing'
        return 'unknown'

    @property
    def unknown_reasons(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self.reasons,
            *(font.reason for font in self.fonts if font.reason is not None))))

    @property
    def codepoint_warnings(self) -> tuple[SaveWarning, ...]:
        return tuple(w for w in self.warnings if (m := _WARNING.fullmatch(w.message))
                     and int(m.group(1)) == self.codepoint)

    @property
    def naming_warnings(self) -> tuple[SaveWarning, ...]:
        result = []
        families = {font.family for font in self.fonts}
        for warning in self.codepoint_warnings:
            match = _WARNING.fullmatch(warning.message)
            if match is None:  # codepoint_warnings already proved the shape
                continue
            text = match.group(2)
            if text.startswith('['):
                try:
                    names = ast.literal_eval(text)
                except (SyntaxError, ValueError):
                    continue
                if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                    continue
            else:
                names = [name.strip().strip("'\"") for name in text.split(',')]
            if families.intersection(names):
                result.append(warning)
        return tuple(result)

    @property
    def proven_missing(self) -> bool:
        return bool(self.fonts and all(font.missing for font in self.fonts) and self.naming_warnings)
