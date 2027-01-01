"""Commercial display typography owned by Core.

make_text is single-line.  Composition at (x-pad_x, y-baseline) puts the
leftmost filled glyph at x and its font baseline at y.  Shadows/edges may
extend outside the filled glyph.  Question marks retain their input characters and use
Noto glyph fallback; input text/run matching remains unchanged.
No files are written on import or by make_text.
"""
from __future__ import annotations

from functools import lru_cache
import os
import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

AA = 3
# These are a deliberate display-serif / utility-sans pair. We never fall back
# to an arbitrary OS default, which would change the approved visual language.
FONTS = {
    'serif_heavy': ('GQAI_COMMERCIAL_SERIF_FONT', (
        'Source Han Serif SC Heavy (TrueType).ttf', 'SourceHanSerifSC-Heavy.otf',
        'SourceHanSerifCN-Heavy.otf', 'NotoSerifCJKsc-Black.otf',
        'NotoSerifCJK-Bold.ttc')),
    'noto_medium': ('GQAI_COMMERCIAL_SANS_FONT', (
        'Noto Sans SC Medium (TrueType).otf', 'NotoSansCJKsc-Medium.otf',
        'NotoSansCJK-Regular.ttc', 'NotoSansCJKsc-Regular.otf')),
    'noto_bold': ('GQAI_COMMERCIAL_SANS_FONT', (
        'Noto Sans SC Bold (TrueType).otf', 'NotoSansCJKsc-Bold.otf',
        'NotoSansCJK-Bold.ttc', 'NotoSansCJKsc-Medium.otf')),
}


def font_path(face):
    environment = FONTS[face][0]
    return _find_font(face, os.environ.get(environment, '').strip())


@lru_cache(maxsize=32)
def _find_font(face, configured):
    environment, names = FONTS[face]
    if configured:
        path = Path(configured).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f'{environment} font is missing: {path}')
        return path
    roots = [Path(__file__).with_name('fonts'),
        Path(os.environ.get('WINDIR', 'C:/Windows')) / 'Fonts',
        Path('/usr/share/fonts'), Path('/usr/local/share/fonts'),
        Path.home() / '.local/share/fonts', Path.home() / '.fonts']
    for root in roots:
        if not root.is_dir():
            continue
        for name in names:
            exact = root / name
            if exact.is_file():
                return exact.resolve()
            for found in root.rglob(name):
                if found.is_file():
                    return found.resolve()
    raise FileNotFoundError(
        f'Required commercial typeface {face} is missing; install a supported '
        f'Chinese display font or set {environment} to an explicit font file')


STYLE = {
    "body": {"face": "serif_heavy", "fill": "#FFFDF4", "edge_alpha": 210,
             "shadow_alpha": 180, "edge_ratio": .029, "edge_max": 1.65},
    "accent": {"face": "serif_heavy", "fill": "#FFE76B", "edge_alpha": 210,
               "shadow_alpha": 180, "edge_ratio": .029, "edge_max": 1.65},
    "risk": {"face": "serif_heavy", "fill": "#E31B18", "edge_alpha": 210,
             "shadow_alpha": 180, "edge_ratio": .029, "edge_max": 1.65},
    "hero": {"face": "serif_heavy", "fill": "#FFFDF4", "edge_alpha": 222,
             "shadow_alpha": 192, "edge_ratio": .021, "edge_max": 2.2},
    "muted": {"face": "serif_heavy", "fill": "#BBC0C2", "edge_alpha": 84,
              "shadow_alpha": 0, "edge_ratio": .013, "edge_max": .65},
    "aux": {"face": "noto_medium", "fill": "#FFFDF4", "edge_alpha": 118,
            "shadow_alpha": 72, "edge_ratio": .015, "edge_max": .65},
    "outline": {"face": "serif_heavy", "fill": None, "outline_color": "#FFFDF4", "edge_alpha": 255,
                "shadow_alpha": 165, "edge_ratio": .021, "edge_max": 6.0},
    "background": {"face": "serif_heavy", "fill": None, "outline_color": "#AAB0B1", "edge_alpha": 255,
                   "shadow_color": "#AAB0B1", "shadow_alpha": 40, "edge_ratio": .015, "edge_max": 2.2},
}
BLACK = (3, 3, 5)
OUTLINE_WHITE = (255, 253, 244)
__all__ = ["make_text", "resource_manifest", "STYLE", "FONTS", "AA"]


def _rgb(hex_color):
    return tuple(int(hex_color[i:i + 2], 16) for i in (1, 3, 5))


@lru_cache(maxsize=128)
def _loaded_font(path, pixel_size):
    return ImageFont.truetype(path, pixel_size)


def _font(face, pixel_size):
    return _loaded_font(str(font_path(face)), pixel_size)


def verify_glyphs(text, role, size):
    for segment in _segments(text, ((text, role),), role, round(size * AA))[0]:
        font = segment['font']
        missing = bytes(font.getmask(chr(0x10FFFF)))
        for character in segment['text']:
            if character.isspace():
                continue
            mask = font.getmask(character)
            if not mask.getbbox() or bytes(mask) == missing:
                raise ValueError(f'Required glyph {character!r} is missing from '
                                 f'{font_path(segment["face"])}')


def _edge_px(role, size):
    s = STYLE[role]
    floor = .35 if role in ("muted", "aux") else .8
    if role == "outline":
        floor = 1.3
    return min(s["edge_max"], max(floor, size * s["edge_ratio"]))


def _shadow_metrics(role, size):
    if role == "hero":
        return min(2.0, size * .028), min(4.0, size * .05), 1.0
    if role == "outline":
        return min(3.0, size * .02), min(5.0, size * .03), .8
    if role == "background":
        return 0.0, .8, .4
    if role == "aux":
        return 0.0, .8, .4
    if role == "muted":
        return 0.0, 0.0, 0.0
    return min(2.0, size * .04), min(3.2, size * .065), .6


def _opacity(mask, alpha):
    if alpha == 255:
        return mask
    return mask.point([round(v * alpha / 255) for v in range(256)])


def _rgba(mask, color):
    out = Image.new("RGBA", mask.size, color + (0,))
    out.putalpha(mask)
    return out


def _shift(mask, dx, dy):
    shifted = Image.new("L", mask.size)
    shifted.paste(mask, (dx, dy))
    return shifted


def _segments(text, runs, default_role, pixel_size):
    segments = []
    cursor = 0.0
    for run_text, role in runs:
        face = STYLE[role]["face"]
        # Keep ordinary runs grouped so Latin kerning is not lost.
        pieces = []
        for ch in run_text:
            display_ch = ch
            chosen = ("noto_medium" if role == "aux" else "noto_bold") if ch in "?？" else face
            if pieces and pieces[-1][0] == chosen:
                pieces[-1] = (chosen, pieces[-1][1] + display_ch)
            else:
                pieces.append((chosen, display_ch))
        for chosen, piece in pieces:
            font = _font(chosen, pixel_size)
            box = font.getbbox(piece, anchor="ls")
            segments.append({"text": piece, "role": role, "face": chosen,
                             "font": font, "x": cursor, "box": box})
            cursor += float(font.getlength(piece))
    return segments, cursor


@lru_cache(maxsize=512)
def _render(text, size, default_role, runs, font_identity):
    if not text:
        return Image.new("RGBA", (1, 1)), 0.0, 0.0, 0.0
    pixel_size = max(1, round(size * AA))
    segments, advance = _segments(text, runs, default_role, pixel_size)
    ink_boxes = [(s["x"] + s["box"][0], s["box"][1],
                  s["x"] + s["box"][2], s["box"][3])
                 for s in segments if s["box"][2] > s["box"][0]
                 and s["box"][3] > s["box"][1]]
    if not ink_boxes:
        return Image.new("RGBA", (max(1, math.ceil(advance / AA)), 1)), 0.0, 0.0, advance / AA

    # Padding includes the full non-wrapping shadow support and AA filter.
    max_extent = 0.0
    for _, role in runs:
        dx, dy, blur = _shadow_metrics(role, size)
        max_extent = max(max_extent, _edge_px(role, size) + max(abs(dx), abs(dy)) + blur * 3)
    pad = math.ceil((max_extent + 3) * AA)
    left = math.floor(min(b[0] for b in ink_boxes))
    top = math.floor(min(b[1] for b in ink_boxes))
    right = math.ceil(max(b[2] for b in ink_boxes))
    bottom = math.ceil(max(b[3] for b in ink_boxes))
    # Multiples of AA make downsampling an exact 3:1 transformation.
    width = max(AA, math.ceil((right - left + 2 * pad) / AA) * AA)
    height = max(AA, math.ceil((bottom - top + 2 * pad) / AA) * AA)
    dimensions = (width, height)
    origin_x, origin_y = pad - left, pad - top
    masks, rims = {}, {}
    for segment in segments:
        role = segment["role"]
        if role not in masks:
            masks[role] = Image.new("L", dimensions)
            rims[role] = Image.new("L", dimensions)
        position = (origin_x + segment["x"], origin_y)
        ImageDraw.Draw(masks[role]).text(
            position, segment["text"], font=segment["font"], fill=255, anchor="ls")
        ImageDraw.Draw(rims[role]).text(
            position, segment["text"], font=segment["font"], fill=255, anchor="ls",
            stroke_width=max(1, round(_edge_px(role, size) * AA)), stroke_fill=255)

    combined_ink = Image.new("L", dimensions)
    for mask in masks.values():
        combined_ink = ImageChops.lighter(combined_ink, mask)
    shadow = Image.new("L", dimensions)
    dark_rim = Image.new("L", dimensions)
    outline_shells = []
    colored_shadows = []
    for role, mask in masks.items():
        s = STYLE[role]
        rim = ImageChops.subtract(rims[role], mask)
        # Every fill=None role draws hollow glyph contours, including counters.
        is_outline = s["fill"] is None
        shape = rim if is_outline else rims[role]
        if s["shadow_alpha"]:
            dx, dy, blur = _shadow_metrics(role, size)
            layer = _shift(shape, round(dx * AA), round(dy * AA))
            if blur:
                layer = layer.filter(ImageFilter.GaussianBlur(blur * AA))
            layer = _opacity(layer, s["shadow_alpha"])
            if "shadow_color" in s:
                colored_shadows.append((layer, _rgb(s["shadow_color"])))
            else:
                shadow = ImageChops.lighter(shadow, layer)
        if is_outline:
            outline_shells.append((_opacity(rim, s["edge_alpha"]), _rgb(s["outline_color"])))
        else:
            # Every black edge is composed below every fill; colored run seams
            # cannot draw a later black edge over a preceding colored glyph.
            dark_rim = ImageChops.lighter(dark_rim, _opacity(rim, s["edge_alpha"]))

    canvas = Image.new("RGBA", dimensions)
    canvas.alpha_composite(_rgba(shadow, BLACK))
    for layer, color in colored_shadows:
        canvas.alpha_composite(_rgba(layer, color))
    canvas.alpha_composite(_rgba(dark_rim, BLACK))
    for role, mask in masks.items():
        fill = STYLE[role]["fill"]
        if fill is not None:
            canvas.alpha_composite(_rgba(mask, _rgb(fill)))
    for shell, color in outline_shells:
        canvas.alpha_composite(_rgba(shell, color))
    image = canvas.resize((width // AA, height // AA), Image.Resampling.LANCZOS)
    if len(masks) == 1:
        single_style = STYLE[next(iter(masks))]
        if single_style["fill"] is None and single_style.get("shadow_color") == single_style["outline_color"]:
            # Keep a monochrome hollow asset exactly gray through alpha filtering.
            image = _rgba(image.getchannel("A"), _rgb(single_style["outline_color"]))
    # Filled ink left, not the typographic side bearing, aligns to requested x.
    ink_left = combined_ink.getbbox()[0]
    return image, origin_y / AA, ink_left / AA, advance / AA


def make_text(text: str, size: float, role="body", runs=None) -> dict:
    """Return {image: RGBA, baseline, pad_x, advance} for one authored line.

    runs must concatenate to text exactly; each item accepts text and role.
    The caller retains line breaking, punctuation filtering, timing, opacity,
    and frame-boundary validation. Large outline/background words are allowed.
    No automatic condensing, horizontal stretching or line wrapping occurs.
    A caller may mutate the returned image; it is a copy of the cached asset.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")
    if "\n" in text or "\r" in text:
        raise ValueError("make_text is single-line; authored line breaks belong to the caller")
    size = float(size)
    if not math.isfinite(size) or size <= 0:
        raise ValueError("size must be finite and positive")
    if role not in STYLE:
        raise ValueError("Unknown typography role: " + str(role))
    if runs is None:
        keyed_runs = ((text, role),)
    else:
        keyed = []
        for item in runs:
            if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                raise TypeError("Each run must contain a string text")
            run_role = item.get("role", role)
            if run_role not in STYLE:
                raise ValueError("Unknown typography run role: " + str(run_role))
            keyed.append((item["text"], run_role))
        keyed_runs = tuple(keyed)
        if "".join(t for t, _ in keyed_runs) != text:
            raise ValueError("runs must concatenate to text exactly")
    font_identity = tuple((str(font_path(face)), font_path(face).stat().st_mtime_ns)
                          for face in FONTS)
    for run_text, run_role in keyed_runs:
        verify_glyphs(run_text, run_role, size)
    image, baseline, pad_x, advance = _render(text, size, role, keyed_runs, font_identity)
    return {"image": image.copy(), "baseline": baseline,
            "pad_x": pad_x, "advance": advance}


def resource_manifest():
    fonts = {}
    for key in FONTS:
        path = font_path(key)
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1048576), b""):
                digest.update(chunk)
        fonts[key] = {
            "path": str(path), "sha256": digest.hexdigest(),
            "font_name": list(_font(key, 38 * AA).getname()),
            "bytes": path.stat().st_size,
        }
    return {
        "schema": "gqai-commercial-typography-1.0", "antialias_scale": AA,
        "fonts": fonts, "styles": STYLE,
        "placement": "frame.alpha_composite(asset['image'], (round(x-asset['pad_x']), round(y-asset['baseline'])))",
        "question_marks": "preserve ASCII and CJK question-mark characters; Noto font fallback only",
        "source_fidelity": "no text deletion, reordering, wrapping, condensing, timing or speed change",
        "reference_claim": "local available serif approximation; exact reference font identity unverified",
        "material": "flat solid fills, narrow dark contour, attached directional dark back layer; no metallic gradient",
    }
