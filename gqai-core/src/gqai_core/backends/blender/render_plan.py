"""Aperture 1.0 Blender VSE execution runtime."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import random
import struct
import subprocess
import sys
import time
import wave

import bpy


WHITE = (0.96, 0.97, 1.0, 1.0)
YELLOW = (1.0, 0.78, 0.04, 1.0)
CYAN = (0.08, 0.78, 1.0, 1.0)
BLACK = (0.0, 0.0, 0.0, 1.0)


def cli_args() -> argparse.Namespace:
    argv = sys.argv[sys.argv.index("--") + 1 :] if "--" in sys.argv else []
    parser = argparse.ArgumentParser(description="Render a versioned EditingPlan with Blender VSE")
    parser.add_argument("plan", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--project-root", type=Path, required=True)
    return parser.parse_args(argv)


def read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def resolve_asset(project_root: Path, uri: str) -> Path:
    candidate = (project_root / Path(uri)).resolve()
    root = project_root.resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"asset leaves project root: {uri}") from exc
    if not candidate.is_file():
        raise FileNotFoundError(candidate)
    return candidate


def validate_plan(plan: dict, capabilities: dict) -> None:
    if plan.get("schema") not in {"blender-validation-1.0", "blender-frame-plan-1.1",
                                   "aperture-render-ir-1.0"}:
        raise ValueError("unsupported plan schema")
    forbidden = {"alignment", "anchor", "anchors", "semantic_event", "semantic_events",
                 "token_ids", "sentence_ids"}
    def reject_semantics(value, path="plan"):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in forbidden:
                    raise ValueError(f"semantic field leaked into renderer IR: {path}.{key}")
                reject_semantics(child, f"{path}.{key}")
        elif isinstance(value, list):
            for index, child in enumerate(value):
                reject_semantics(child, f"{path}[{index}]")
    reject_semantics(plan)
    duration = int(plan["project"]["duration_frames"])
    registry = capabilities["effects"]
    previous_end = 0
    for effect in plan["effects"]:
        effect_id = effect["effect_id"]
        if effect_id not in registry:
            raise ValueError(f"unknown effect_id: {effect_id}")
        actual = set(effect.get("params", {}))
        required = set(registry[effect_id])
        if actual != required:
            raise ValueError(f"parameter mismatch for {effect_id}: expected {sorted(required)}, got {sorted(actual)}")
        start, end = map(int, effect["range"])
        if start < previous_end or start < 0 or end <= start or end > duration:
            raise ValueError(f"invalid frame range for {effect_id}: {effect['range']}")
        for reveal in effect["params"].get("reveal_frames", []):
            if not start <= int(reveal) < end:
                raise ValueError(f"reveal frame outside {effect_id}: {reveal}")
        previous_end = end
    previous_subtitle_end = 0
    for item in plan.get("subtitles", []):
        start, end = map(int, item["range"])
        text = str(item.get("text", "")).strip()
        if start < previous_subtitle_end or start < 0 or end <= start or end > duration:
            raise ValueError(f"invalid subtitle frame range: {item['range']}")
        if not text:
            raise ValueError("subtitle text must not be empty")
        previous_subtitle_end = end


def load_font() -> bpy.types.VectorFont | None:
    for path in (Path("C:/Windows/Fonts/msyhbd.ttc"), Path("C:/Windows/Fonts/msyh.ttc")):
        if path.is_file():
            return bpy.data.fonts.load(str(path), check_existing=True)
    return None


def load_display_font() -> bpy.types.VectorFont | None:
    """Load the closest installed candidate found by the independent font scan."""
    for path in (Path("C:/Windows/Fonts/simkai.ttf"), Path("C:/Windows/Fonts/STKAITI.TTF")):
        if path.is_file():
            return bpy.data.fonts.load(str(path), check_existing=True)
    return load_font()


def load_typography_font(font_id: str | None, project_root: Path) -> bpy.types.VectorFont | None:
    """Resolve a measured font id through a restricted local font registry."""
    candidates = {
        "kaiti": ("C:/Windows/Fonts/simkai.ttf", "C:/Windows/Fonts/STKAITI.TTF"),
        "fangsong": ("C:/Windows/Fonts/simfang.ttf", "C:/Windows/Fonts/STFANGSO.TTF"),
        "simsun": ("C:/Windows/Fonts/simsun.ttc", "C:/Windows/Fonts/simsunb.ttf"),
        "simhei": ("C:/Windows/Fonts/simhei.ttf",),
        "yahei": ("C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/msyhbd.ttc"),
    }
    values = list(candidates.get(str(font_id), ()))
    if font_id == "kaiti":
        values.insert(0, str(project_root / "runtime/fonts/kaiti-compatible.ttf"))
    for value in values:
        path = Path(value)
        if path.is_file():
            return bpy.data.fonts.load(str(path), check_existing=True)
    return load_display_font()


def clear_editor(scene: bpy.types.Scene):
    editor = scene.sequence_editor_create()
    for strip in list(editor.strips):
        editor.strips.remove(strip)
    return editor


def add_color(strips, name: str, channel: int, start: int, end: int, color):
    strip = strips.new_effect(
        name=name,
        type="COLOR",
        channel=channel,
        frame_start=start + 1,
        length=end - start,
    )
    strip.color = tuple(color[:3])
    return strip


def add_text(
    strips,
    font,
    name: str,
    text: str,
    channel: int,
    start: int,
    end: int,
    location,
    font_size: int,
    color=WHITE,
    align_x="CENTER",
    style=None,
):
    strip = strips.new_effect(
        name=name,
        type="TEXT",
        channel=channel,
        frame_start=start + 1,
        length=end - start,
    )
    strip.text = text
    strip.font_size = int(font_size)
    style = style or {}
    strip.color = tuple(style.get("fill", color))
    strip.location = tuple(location)
    strip.alignment_x = align_x
    strip.anchor_x = "CENTER"
    strip.anchor_y = "CENTER"
    strip.use_bold = bool(style.get("bold", True))
    strip.use_outline = True
    strip.outline_width = float(style.get("outline_width", 0.045))
    strip.outline_color = tuple(style.get("outline", (0.01, 0.01, 0.015, 0.92)))
    strip.use_shadow = True
    strip.shadow_color = tuple(style.get("shadow", (0.0, 0.0, 0.0, 0.55)))
    if font is not None:
        strip.font = font
    return strip


def add_aligned_video(strips, source: Path, name: str, channel: int, start: int, end: int):
    strip = strips.new_movie(
        name=name,
        filepath=str(source),
        channel=channel,
        frame_start=1,
    )
    strip.frame_offset_start = start
    strip.frame_final_duration = end - start
    expected = (start + 1, end + 1)
    actual = (int(strip.frame_final_start), int(strip.frame_final_end))
    if actual != expected:
        raise RuntimeError(f"frame alignment failed for {name}: expected {expected}, got {actual}")
    return strip


def fade_alpha(strip, start: int, frames: int, low=0.0, high=1.0):
    strip.blend_alpha = low
    strip.keyframe_insert(data_path="blend_alpha", frame=start + 1)
    strip.blend_alpha = high
    strip.keyframe_insert(data_path="blend_alpha", frame=start + 1 + max(1, frames))


def animate_scale(strip, start: int, points):
    for offset, scale_x, scale_y in points:
        strip.transform.scale_x = float(scale_x)
        strip.transform.scale_y = float(scale_y)
        strip.transform.keyframe_insert(data_path="scale_x", frame=start + 1 + int(offset))
        strip.transform.keyframe_insert(data_path="scale_y", frame=start + 1 + int(offset))


def animate_vertical_offset(strip, start: int, points):
    for offset, value in points:
        strip.transform.offset_y = float(value)
        strip.transform.keyframe_insert(data_path="offset_y", frame=start + 1 + int(offset))


def add_full_frame_image(strips, path: Path, name: str, channel: int, start: int, end: int, alpha=1.0):
    strip = strips.new_image(name=name, filepath=str(path), channel=channel, frame_start=start + 1)
    strip.frame_final_duration = end - start
    strip.blend_type = "ALPHA_OVER"
    strip.blend_alpha = float(alpha)
    return strip


def make_scanlines(path: Path, pitch: int = 4, width=270, height=480) -> None:
    image = bpy.data.images.new("validation_scanlines", width=width, height=height, alpha=True)
    pixels = []
    for y in range(height):
        alpha = 1.0 if y % max(2, int(pitch)) == 0 else 0.0
        for _ in range(width):
            pixels.extend((0.02, 0.55, 0.72, alpha))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_vignette(path: Path, width=270, height=480) -> None:
    image = bpy.data.images.new("validation_vignette", width=width, height=height, alpha=True)
    pixels = []
    for y in range(height):
        ny = (y + 0.5) / height * 2.0 - 1.0
        for x in range(width):
            nx = (x + 0.5) / width * 2.0 - 1.0
            edge = max(0.0, min(1.0, (math.sqrt(nx * nx + ny * ny) - 0.42) / 0.58))
            pixels.extend((0.0, 0.0, 0.0, edge * edge))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_letterbox(path: Path, bar_ratio: float = 0.09,
                   width=270, height=480) -> None:
    image = bpy.data.images.new("doubao_letterbox", width=width, height=height, alpha=True)
    limit = max(1, round(height * float(bar_ratio)))
    pixels = []
    for y in range(height):
        alpha = 1.0 if y < limit or y >= height - limit else 0.0
        for _ in range(width):
            pixels.extend((0.0, 0.0, 0.0, alpha))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_rounded_frame(path: Path, hole, radius_ratio: float = 0.08,
                       width=270, height=480) -> None:
    """Create an opaque black frame with a transparent rounded-rectangle hole."""
    x, y, w, h = map(float, hole)
    left, right = x * width, (x + w) * width
    # Input coordinates are top-origin; image pixel coordinates are bottom-origin.
    bottom, top = (1.0 - y - h) * height, (1.0 - y) * height
    radius = max(1.0, min(w * width, h * height) * float(radius_ratio))
    image = bpy.data.images.new("doubao_rounded_frame", width=width, height=height, alpha=True)
    pixels = []
    for py in range(height):
        for px in range(width):
            cx = min(max(px, left + radius), right - radius)
            cy = min(max(py, bottom + radius), top - radius)
            inside = (left <= px <= right and bottom <= py <= top and
                      (px - cx) ** 2 + (py - cy) ** 2 <= radius ** 2)
            pixels.extend((0.0, 0.0, 0.0, 0.0 if inside else 1.0))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_paper_texture(path: Path, base, strength: float, width=270, height=480) -> None:
    image = bpy.data.images.new("validation_paper", width=width, height=height, alpha=True)
    rng = random.Random(20260915)
    red, green, blue = [float(value) for value in base[:3]]
    amount = float(strength)
    pixels = []
    for y in range(height):
        fiber = math.sin(y * 0.31) * amount * 0.18
        for _ in range(width):
            noise = (rng.random() - 0.5) * amount + fiber
            pixels.extend((max(0.0, min(1.0, red + noise)), max(0.0, min(1.0, green + noise)), max(0.0, min(1.0, blue + noise)), 1.0))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_sweat_overlay(path: Path, position, scale: float, width=270, height=480) -> None:
    """Create a small full-frame RGBA overlay at top-left-normalized coordinates."""
    image = bpy.data.images.new("validation_sweat", width=width, height=height, alpha=True)
    cx = float(position[0]) * width
    cy = (1.0 - float(position[1])) * height
    drop_h = max(8.0, float(scale) * height)
    # The scan measured a narrow 0.08 x 0.13 display-frame bbox.
    drop_w = drop_h * 0.19
    pixels = []
    for y in range(height):
        for x in range(width):
            dx = (x - cx) / drop_w
            dy = (y - cy) / drop_h
            # Pointed top + rounded bottom, sufficient for a readable comedy sweat mark.
            round_part = dx * dx + ((dy + 0.14) / 0.72) ** 2
            pointed = abs(dx) <= max(0.0, 0.58 - dy * 0.72) and -0.78 <= dy <= 0.05
            inside = round_part <= 1.0 or pointed
            if inside:
                highlight = 0.35 if dx < -0.18 and dy > 0.0 else 0.0
                pixels.extend((0.08 + highlight, 0.62 + highlight * 0.55, 1.0, 0.94))
            else:
                pixels.extend((0.0, 0.0, 0.0, 0.0))
    image.pixels = pixels
    image.filepath_raw = str(path)
    image.file_format = "PNG"
    image.save()
    bpy.data.images.remove(image)


def make_impact_sfx(path: Path, fps: int, frequency: int, duration_frames: int) -> None:
    sample_rate = 48000
    count = max(1, round(sample_rate * duration_frames / fps))
    rng = random.Random(20260915)
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(sample_rate)
        for index in range(count):
            seconds = index / sample_rate
            envelope = math.exp(-seconds * 15.0)
            tone = math.sin(2 * math.pi * frequency * seconds) + 0.42 * math.sin(2 * math.pi * frequency * 2.0 * seconds)
            noise = (rng.random() * 2.0 - 1.0) * math.exp(-seconds * 36.0)
            sample = int(32767 * max(-0.9, min(0.9, envelope * 0.55 * tone + noise * 0.15)))
            target.writeframesraw(struct.pack("<h", sample))


def add_circle_mask(strip, name: str, radius: float, pixel_aspect: float):
    mask = bpy.data.masks.new(name=name)
    mask.frame_start = int(strip.frame_final_start)
    mask.frame_end = int(strip.frame_final_end) - 1
    layer = mask.layers.new(name="circle")
    spline = layer.splines.new()
    point_count = 64
    spline.points.add(point_count - 1)
    for index, point in enumerate(spline.points):
        angle = 2.0 * math.pi * index / point_count
        point.co = (0.5 + radius * math.cos(angle), 0.5 + radius * pixel_aspect * math.sin(angle))
        point.handle_type = "VECTOR"
    spline.use_cyclic = True
    spline.use_fill = True
    modifier = strip.modifiers.new(name=f"{name}_modifier", type="MASK")
    modifier.input_mask_type = "ID"
    modifier.input_mask_id = mask


def add_true_display_circle_mask(strip, name: str, center, radius_y: float, pixel_aspect: float):
    """Mask a display-frame circle while compensating Blender's portrait mask aspect."""
    mask = bpy.data.masks.new(name=name)
    mask.frame_start = int(strip.frame_final_start)
    mask.frame_end = int(strip.frame_final_end) - 1
    layer = mask.layers.new(name="circle")
    spline = layer.splines.new()
    point_count = 64
    spline.points.add(point_count - 1)
    cx, cy = float(center[0]), float(center[1])
    for index, point in enumerate(spline.points):
        angle = 2.0 * math.pi * index / point_count
        # Blender applies the portrait aspect correction to X internally. Equal
        # numeric radii therefore produce equal pixel radii here.
        point.co = (cx + radius_y * math.cos(angle), cy + radius_y * math.sin(angle))
        point.handle_type = "VECTOR"
    spline.use_cyclic = True
    spline.use_fill = True
    modifier = strip.modifiers.new(name=f"{name}_modifier", type="MASK")
    modifier.input_mask_type = "ID"
    modifier.input_mask_id = mask


def add_ellipse_mask(strip, name: str, center, radius, pixel_aspect: float, feather_ratio: float = 0.0):
    mask = bpy.data.masks.new(name=name)
    mask.frame_start = int(strip.frame_final_start)
    mask.frame_end = int(strip.frame_final_end) - 1
    layer = mask.layers.new(name="ellipse")
    spline = layer.splines.new()
    point_count = 64
    spline.points.add(point_count - 1)
    for index, point in enumerate(spline.points):
        angle = 2.0 * math.pi * index / point_count
        point.co = (
            float(center[0]) + float(radius[0]) * float(pixel_aspect) * math.cos(angle),
            float(center[1]) + float(radius[1]) * math.sin(angle),
        )
        point.handle_type = "AUTO"
        point.weight = float(feather_ratio) * min(float(radius[0]), float(radius[1]))
    spline.use_cyclic = True
    spline.use_fill = True
    modifier = strip.modifiers.new(name=f"{name}_modifier", type="MASK")
    modifier.input_mask_type = "ID"
    modifier.input_mask_id = mask


def configure_scene(scene: bpy.types.Scene, project: dict, output: Path) -> None:
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = int(project["width"])
    scene.render.resolution_y = int(project["height"])
    scene.render.resolution_percentage = 100
    scene.render.fps = int(project["fps"])
    scene.render.fps_base = 1.0
    scene.frame_start = 1
    scene.frame_end = int(project["duration_frames"])
    scene.render.filepath = str(output)
    scene.render.image_settings.media_type = "VIDEO"
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.ffmpeg.audio_codec = "AAC"
    scene.render.ffmpeg.audio_bitrate = 192
    scene.render.ffmpeg.constant_rate_factor = "MEDIUM"
    scene.render.ffmpeg.ffmpeg_preset = "GOOD"
    scene.render.film_transparent = False
    # Typography colors are measured in display-referred sRGB.  Standard/None
    # preserves those values; AgX compressed the measured pale yellows into a
    # gray-beige even when the plan supplied the correct RGB triplet.
    scene.view_settings.view_transform = "Standard"
    scene.view_settings.look = "None"


def build_timeline(scene, plan: dict, source: Path, audio_source: Path,
                   work_dir: Path, project_root: Path) -> list[dict]:
    editor = clear_editor(scene)
    strips = editor.strips
    font = load_font()
    display_font = load_display_font()
    typography = plan.get("typography", {}).get("styles", {})
    typography_fonts = {
        effect_id: load_typography_font(style.get("font_id"), project_root)
        for effect_id, style in typography.items()
    }
    duration = int(plan["project"]["duration_frames"])
    project_width = float(plan["project"]["width"])
    project_height = float(plan["project"]["height"])
    font_scale = min(project_width / 540.0, project_height / 960.0)
    pixel_aspect = project_width / project_height
    overlay_scale_x = project_width / 270.0
    overlay_scale_y = project_height / 480.0

    base = add_aligned_video(strips, source, "BASE_VIDEO", 1, 0, duration)
    base.blend_type = "REPLACE"
    sound = strips.new_sound(name="SOURCE_AUDIO", filepath=str(audio_source), channel=1, frame_start=1)
    sound.frame_final_duration = duration
    sound.volume = float(plan["audio"]["source_volume"])

    scanline_path = work_dir / "scanlines.png"
    make_scanlines(scanline_path)
    built = []

    for item in plan["effects"]:
        effect_id = item["effect_id"]
        start, end = map(int, item["range"])
        p = item["params"]

        if effect_id in {"DOUBAO_REFERENCE_EVENT@1", "MODEL_REFERENCE_EVENT@1"}:
            kind = str(p["kind"])
            tag = f"DB_{start:04d}"
            layers = list(p["layers"])
            text_layers = [layer for layer in layers if layer.get("type") == "text"]
            text_style = {"fill": tuple(p["fill"]), "bold": True,
                          "outline_width": 0.04,
                          "outline": (0.01, 0.01, 0.01, 0.92)}

            def location(layer):
                value = layer.get("position_norm", [0.5, 0.5])
                return (float(value[0]), 1.0 - float(value[1]))

            visible_offsets = []
            for keyframe in p["keyframes"]:
                if float(keyframe.get("opacity", 1.0)) > 0.5:
                    visible_offsets.append(round(float(keyframe.get("relative_sec", 0)) *
                                                 float(plan["project"]["fps"])))

            if kind in {"handwritten_yellow_keyword_letterbox",
                        "question_mark_letterbox", "gray_hair_effect_letterbox"}:
                letterbox_path = work_dir / "doubao-letterbox.png"
                if not letterbox_path.is_file():
                    make_letterbox(letterbox_path)
                bars = add_full_frame_image(strips, letterbox_path, f"{tag}_LETTERBOX",
                                            4, start, end)
                bars.transform.scale_x = overlay_scale_x
                bars.transform.scale_y = overlay_scale_y

            if kind in {"handwritten_yellow_keyword_letterbox",
                        "gemini_handwritten_keywords_pop"}:
                for index, layer in enumerate(text_layers):
                    reveal = start + (visible_offsets[index] if index < len(visible_offsets) else 0)
                    text = add_text(strips, display_font, f"{tag}_KEYWORD_{index}",
                                    layer["content"], 6 + index, reveal, end,
                                    location(layer), int(p["font_size"]), tuple(p["fill"]),
                                    style={**text_style, "bold": False})
                    text.transform.rotation = math.radians(float(layer.get("rotation_deg", 0)))
                    animate_scale(text, reveal, [(0, 0.72, 0.72), (6, 1.0, 1.0)])

            elif kind == "gemini_question_sticker_pop":
                text_layer = next((layer for layer in text_layers), None)
                card = add_text(strips, font, f"{tag}_QUESTION_CARD",
                                (text_layer or {}).get("content", "?"), 6, start, end,
                                location(text_layer or {"position_norm": [0.5, 0.72]}),
                                int(p["font_size"]), (0.03, 0.03, 0.03, 1.0),
                                style={"fill": (0.03, 0.03, 0.03, 1.0), "bold": True,
                                       "outline_width": 0.12,
                                       "outline": (1.0, 1.0, 1.0, 1.0),
                                       "shadow": (0.0, 0.0, 0.0, 0.65)})
                question_layer = next((layer for layer in layers
                                       if layer.get("type") == "sticker"), None)
                question = add_text(strips, font, f"{tag}_QUESTION_STICKER", "?", 7,
                                    start, end,
                                    location(question_layer or {"position_norm": [0.73, 0.71]}),
                                    round(int(p["font_size"]) * 2.6),
                                    (1.0, 0.88, 0.12, 1.0),
                                    style={"fill": (1.0, 0.88, 0.12, 1.0), "bold": True,
                                           "outline_width": 0.055})
                question.transform.rotation = math.radians(float(
                    (question_layer or {}).get("rotation_deg", 15)))
                animate_scale(card, start, [(0, 0.8, 0.8), (5, 1.0, 1.0)])
                animate_scale(question, start, [(0, 0.55, 0.55), (5, 1.0, 1.0)])

            elif kind == "question_mark_letterbox":
                question_layer = next((layer for layer in layers
                                       if "问号" in layer.get("content", "")), None)
                question = add_text(strips, font, f"{tag}_QUESTION", "?", 6, start, end,
                                    location(question_layer or {"position_norm": [0.63, 0.715]}),
                                    round(int(p["font_size"]) * 3.6),
                                    (0.65, 0.65, 0.65, 0.5),
                                    style={"fill": (0.65, 0.65, 0.65, 0.5), "bold": True,
                                           "outline_width": 0.0})
                fade_alpha(question, start, 6, 0.0, 0.5)

            elif kind == "anti_scam_illustration_bg":
                add_color(strips, f"{tag}_POSTER_BG", 2, start, end, p["background"])
                video = add_aligned_video(strips, source, f"{tag}_POSTER_SPEAKER", 3, start, end)
                video.transform.scale_x = 0.62
                video.transform.scale_y = 0.62
                video.transform.offset_y = -330
                add_text(strips, font, f"{tag}_POSTER_TITLE", "无良机构教学", 5,
                         start, end, (0.5, 0.86), round(72 * font_scale),
                         (0.78, 0.04, 0.04, 1.0))
                add_text(strips, font, f"{tag}_POSTER_SUBTITLE", "学完能挣多少多少", 6,
                         start, end, (0.5, 0.77), round(54 * font_scale), BLACK)
                add_text(strips, font, f"{tag}_POSTER_ICONS", "￥  ￥  ￥    ↗", 7,
                         start, end, (0.5, 0.66), round(62 * font_scale),
                         (0.88, 0.45, 0.05, 1.0))

            elif kind == "gray_hair_effect_letterbox":
                x, y, width, height = map(float, p["face_region"])
                center = (x + width / 2.0, 1.0 - y - height / 2.0)
                hair = add_aligned_video(strips, source, f"{tag}_GRAY_HAIR", 5, start, end)
                hair.color_saturation = 0.0
                hair.color_multiply = 1.32
                hair.blend_type = "ALPHA_OVER"
                add_ellipse_mask(hair, f"{tag}_HAIR_MASK", center,
                                 (width / 2.0, height / 2.0), pixel_aspect,
                                 float(p["face_feather"]))

            elif kind == "crt_scanline_vignette":
                crt_path = work_dir / "doubao-crt-scanlines.png"
                if not crt_path.is_file():
                    make_scanlines(crt_path, 5)
                overlay = add_full_frame_image(strips, crt_path, f"{tag}_SCANLINES",
                                               5, start, end, 0.35)
                overlay.transform.scale_x = overlay_scale_x
                overlay.transform.scale_y = overlay_scale_y
                vignette_path = work_dir / "doubao-vignette.png"
                if not vignette_path.is_file():
                    make_vignette(vignette_path)
                vignette = add_full_frame_image(strips, vignette_path, f"{tag}_VIGNETTE",
                                                6, start, end, 0.55)
                vignette.transform.scale_x = overlay_scale_x
                vignette.transform.scale_y = overlay_scale_y

            elif kind in {"floating_ability_list", "large_bold_keyword_stack"}:
                for index, layer in enumerate(text_layers):
                    reveal_offset = visible_offsets[index] if index < len(visible_offsets) else 0
                    reveal = min(end - 1, start + reveal_offset)
                    color = ((0.97, 0.96, 0.82, 1.0)
                             if kind == "floating_ability_list" or index == len(text_layers) - 1
                             else WHITE)
                    text = add_text(strips, font, f"{tag}_LIST_{index}", layer["content"],
                                    5 + index, reveal, end, location(layer),
                                    int(p["font_size"]), color,
                                    align_x="LEFT" if kind == "floating_ability_list" else "CENTER",
                                    style={"fill": color, "bold": True,
                                           "outline_width": 0.045})
                    animate_scale(text, reveal, [(0, 0.8, 0.8), (6, 1.0, 1.0)])

            elif kind == "rounded_corner_black_frame":
                video_layer = next((layer for layer in layers
                                    if layer.get("type") == "video"), None)
                hole = (video_layer or {}).get("bbox_norm", [0.05, 0.05, 0.90, 0.90])
                frame_path = work_dir / f"{tag}-rounded-frame.png"
                make_rounded_frame(frame_path, hole)
                frame = add_full_frame_image(strips, frame_path, f"{tag}_ROUNDED_FRAME",
                                             5, start, end)
                frame.transform.scale_x = overlay_scale_x
                frame.transform.scale_y = overlay_scale_y
                fade_alpha(frame, start, 6, 0.0, 1.0)

        elif effect_id == "QUESTION_PUNCH_CRT@2":
            text_style = typography.get(effect_id, {})
            effect_font = typography_fonts.get(effect_id, display_font)
            video = add_aligned_video(strips, source, "QUESTION_V2_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["video_scale"])
            video.transform.scale_y = float(p["video_scale"])
            video.transform.offset_x = float(p["video_center"][0])
            video.transform.offset_y = float(p["video_center"][1])

            # Two low-alpha offset copies approximate the independently observed RGB edge split.
            chromatic = float(p["chromatic_offset_px"])
            for index, offset in enumerate((-chromatic, chromatic)):
                ghost = add_aligned_video(strips, source, f"QUESTION_V2_RGB_GHOST_{index}", 4 + index, start, end)
                ghost.transform.scale_x = float(p["video_scale"])
                ghost.transform.scale_y = float(p["video_scale"])
                ghost.transform.offset_x = float(p["video_center"][0]) + offset
                ghost.transform.offset_y = float(p["video_center"][1])
                ghost.blend_type = "ADD"
                ghost.blend_alpha = 0.09

            measured_pitch = max(2, round(float(p["scanline_pitch_px"]) / overlay_scale_x))
            v2_scanline_path = work_dir / f"scanlines-{measured_pitch}.png"
            make_scanlines(v2_scanline_path, measured_pitch)
            overlay = add_full_frame_image(strips, v2_scanline_path, "QUESTION_V2_SCANLINES", 6, start, end, p["scanline_alpha"])
            overlay.transform.scale_x = overlay_scale_x
            overlay.transform.scale_y = overlay_scale_y

            vignette_path = work_dir / "vignette.png"
            if not vignette_path.is_file():
                make_vignette(vignette_path)
            vignette = add_full_frame_image(strips, vignette_path, "QUESTION_V2_VIGNETTE", 7, start, end, p["vignette_opacity"])
            vignette.transform.scale_x = overlay_scale_x
            vignette.transform.scale_y = overlay_scale_y
            add_text(strips, effect_font, "QUESTION_V2_TEXT", p["text"], 8, start, end,
                     p["position"], p["font_size"], (0.827, 0.82, 0.561, 1.0),
                     style=text_style)

        elif effect_id == "CENTERED_INSET_BLACK@2":
            add_color(strips, "INSET_V2_BG", 2, start, end, p["background"])
            video = add_aligned_video(strips, source, "INSET_V2_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["video_scale"])
            video.transform.scale_y = float(p["video_scale"])
            video.transform.offset_x = float(p["video_position"][0])
            video.transform.offset_y = float(p["video_position"][1])

        elif effect_id == "THREE_QUESTION_PAPER_CARD@2":
            text_style = typography.get(effect_id, {})
            effect_font = typography_fonts.get(effect_id, display_font)
            paper_path = work_dir / "paper-texture.png"
            make_paper_texture(paper_path, p["background_base"], p["texture_strength"])
            paper = add_full_frame_image(strips, paper_path, "CARD_V2_PAPER", 2, start, end)
            paper.transform.scale_x = overlay_scale_x
            paper.transform.scale_y = overlay_scale_y
            video = add_aligned_video(strips, source, "CARD_V2_PIP", 3, start, end)
            video.transform.scale_x = float(p["pip_scale"])
            video.transform.scale_y = float(p["pip_scale"])
            video.transform.offset_x = float(p["pip_position"][0])
            video.transform.offset_y = float(p["pip_position"][1])
            # The scan measured a center of [0.5056, 0.6104] and a 372 px
            # diameter. VSE masks use bottom-origin coordinates.
            measured_center = (0.5056, 1.0 - 0.6104)
            measured_radius_y = float(p["circle_radius"]) * float(p["pip_scale"]) * pixel_aspect
            add_true_display_circle_mask(video, "CARD_V2_CIRCLE_MASK", measured_center, measured_radius_y, pixel_aspect)
            for index, (label, reveal, position) in enumerate(zip(p["items"], p["reveal_frames"], p["item_positions"])):
                add_text(strips, effect_font, f"CARD_V2_ITEM_{index}", label, 5 + index,
                         int(reveal), end, position, p["font_size"],
                         (0.886, 0.835, 0.561, 1.0), style=text_style)

        elif effect_id == "UNCERTAINTY_KEYWORD_OVERLAY@2":
            text_style = typography.get(effect_id, {})
            effect_font = typography_fonts.get(effect_id, display_font)
            # Render the same word twice and crop each copy at its measured
            # horizontal centre. The two halves then move away vertically.
            # This preserves the original typography while producing a true
            # top/bottom split instead of separating individual characters.
            top = add_text(strips, effect_font, "KEYWORD_V2_TOP_HALF", p["text"], 6,
                           start, end, p["position"], p["font_size"],
                           (0.878, 0.831, 0.529, 1.0), style=text_style)
            bottom = add_text(strips, effect_font, "KEYWORD_V2_BOTTOM_HALF", p["text"], 7,
                              start, end, p["position"], p["font_size"],
                              (0.878, 0.831, 0.529, 1.0), style=text_style)
            seam_y = max(1, min(project_height - 1,
                                round(float(p["position"][1]) * project_height)))
            # One-pixel overlap avoids an anti-aliased hairline before the
            # halves begin moving.
            top.crop.min_y = max(0, seam_y - 1)
            bottom.crop.max_y = int(max(0, project_height - seam_y - 1))
            scale_points = [
                (0, p["start_scale"], p["start_scale"]),
                (p["animation_frames"], p["peak_scale"], p["peak_scale"]),
                (p["animation_frames"] * 2, p["settle_scale"], p["settle_scale"]),
            ]
            animate_scale(top, start, scale_points)
            animate_scale(bottom, start, scale_points)
            split_frames = int(p["animation_frames"])
            distance = float(p["split_distance_px"])
            animate_vertical_offset(top, start, [(0, 0), (split_frames, distance),
                                                  (split_frames * 2, distance)])
            animate_vertical_offset(bottom, start, [(0, 0), (split_frames, -distance),
                                                     (split_frames * 2, -distance)])

        elif effect_id == "ABILITY_STAGGERED_STACK@2":
            text_style = typography.get(effect_id, {})
            effect_font = typography_fonts.get(effect_id, display_font)
            add_color(strips, "ABILITY_V2_BG", 2, start, end, BLACK)
            video = add_aligned_video(strips, source, "ABILITY_V2_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["video_scale"])
            video.transform.scale_y = float(p["video_scale"])
            video.transform.offset_x = float(p["video_position"][0])
            video.transform.offset_y = float(p["video_position"][1])
            for index, (label, reveal, position) in enumerate(zip(p["items"], p["reveal_frames"], p["item_positions"])):
                add_text(strips, effect_font, f"ABILITY_V2_ITEM_{index}", label, 5 + index,
                         int(reveal), end, position, p["font_size"],
                         (0.867, 0.855, 0.718, 1.0), style=text_style)

        elif effect_id == "LOCAL_FACE_COMEDY_WARP@2":
            add_color(strips, "FACE_V2_BG", 2, start, end, BLACK)
            video = add_aligned_video(strips, source, "FACE_V2_BASE", 3, start, end)
            video.transform.scale_x = float(p["video_scale"])
            video.transform.scale_y = float(p["video_scale"])
            video.transform.offset_x = float(p["video_position"][0])
            video.transform.offset_y = float(p["video_position"][1])

            face = add_aligned_video(strips, source, "FACE_V2_LOCAL_WARP", 4, start, end)
            local_scale_x = float(p["video_scale"]) * float(p["face_scale_x"])
            local_scale_y = float(p["video_scale"]) * float(p["face_scale_y"])
            face.transform.scale_x = local_scale_x
            face.transform.scale_y = local_scale_y
            face.transform.offset_x = float(p["video_position"][0]) + (1.0 - local_scale_x) * (float(p["face_center"][0]) - 0.5) * project_width
            face.transform.offset_y = float(p["video_position"][1]) + (1.0 - local_scale_y) * (float(p["face_center"][1]) - 0.5) * project_height
            face.blend_type = "ALPHA_OVER"
            face.blend_alpha = 1.0
            add_ellipse_mask(face, "FACE_V2_ELLIPSE", p["face_center"], p["face_radius"], pixel_aspect, p["face_feather"])

            sweat_path = work_dir / "comedy-sweat.png"
            make_sweat_overlay(sweat_path, p["sweat_position"], p["sweat_scale"])
            sweat = add_full_frame_image(strips, sweat_path, "FACE_V2_SWEAT", 5, start, end)
            sweat.transform.scale_x = overlay_scale_x
            sweat.transform.scale_y = overlay_scale_y

        elif effect_id == "QUESTION_PUNCH_CRT@1":
            video = add_aligned_video(strips, source, "QUESTION_VIDEO", 3, start, end)
            animate_scale(video, start, [(0, p["start_scale"], p["start_scale"]), (p["animation_frames"], p["peak_scale"], p["peak_scale"]), (p["animation_frames"] * 2, 1.0, 1.0)])
            overlay = strips.new_image(name="CRT_SCANLINES", filepath=str(scanline_path), channel=4, frame_start=start + 1)
            overlay.frame_final_duration = end - start
            overlay.blend_type = "ALPHA_OVER"
            overlay.blend_alpha = float(p["scanline_alpha"])
            add_text(strips, font, "QUESTION_TEXT", p["text"], 5, start, end, p["position"], p["font_size"], YELLOW)

        elif effect_id == "SHRINK_FRAME@1":
            add_color(strips, "SHRINK_BG", 2, start, end, p["background"])
            video = add_aligned_video(strips, source, "SHRINK_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["scale"])
            video.transform.scale_y = float(p["scale"])
            video.transform.offset_x = float(p["position"][0])
            video.transform.offset_y = float(p["position"][1])
            fade_alpha(video, start, p["fade_frames"], 0.3, 1.0)

        elif effect_id == "DYNAMIC_INFO_CARD@1":
            add_color(strips, "CARD_BG", 2, start, end, p["background"])
            video = add_aligned_video(strips, source, "CARD_PIP", 3, start, end)
            video.transform.scale_x = float(p["pip_scale"])
            video.transform.scale_y = float(p["pip_scale"])
            video.transform.offset_x = float(p["pip_position"][0])
            video.transform.offset_y = float(p["pip_position"][1])
            add_circle_mask(video, "CARD_CIRCLE_MASK", float(p["circle_radius"]), pixel_aspect)
            add_text(strips, font, "CARD_TITLE", p["title"], 5, start, end, (0.5, 0.79), round(45 * font_scale), BLACK)
            for index, (text, reveal) in enumerate(zip(p["items"], p["reveal_frames"])):
                add_text(strips, font, f"CARD_ITEM_{index}", f"{index + 1}. {text}", 6 + index, int(reveal), end, (0.5, 0.68 - index * 0.09), round(36 * font_scale), BLACK)

        elif effect_id == "KEYWORD_PUNCH@1":
            text = add_text(strips, font, "KEYWORD_TEXT", p["text"], 6, start, end, p["position"], p["font_size"], YELLOW)
            animate_scale(text, start, [(0, p["start_scale"], p["start_scale"]), (p["animation_frames"], p["peak_scale"], p["peak_scale"]), (p["animation_frames"] * 2, p["settle_scale"], p["settle_scale"])])

        elif effect_id == "FACTOR_LIST@1":
            add_color(strips, "FACTOR_BG", 2, start, end, BLACK)
            video = add_aligned_video(strips, source, "FACTOR_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["video_scale"])
            video.transform.scale_y = float(p["video_scale"])
            video.transform.offset_x = float(p["video_position"][0])
            video.transform.offset_y = float(p["video_position"][1])
            for index, (text, reveal) in enumerate(zip(p["items"], p["reveal_frames"])):
                add_text(strips, font, f"FACTOR_{index}", f"{index + 1}. {text}", 5 + index, int(reveal), end, (p["text_x"], p["text_y"] + index * p["line_gap"]), round(34 * font_scale), WHITE, "LEFT")

        elif effect_id == "FUNNY_FACE@1":
            add_color(strips, "FUNNY_BG", 2, start, end, BLACK)
            video = add_aligned_video(strips, source, "FUNNY_VIDEO", 3, start, end)
            video.transform.scale_x = float(p["scale_x"])
            video.transform.scale_y = float(p["scale_y"])
            video.transform.offset_x = float(p["position"][0])
            video.transform.offset_y = float(p["position"][1])
            fade_alpha(video, start, p["fade_frames"], 0.0, 1.0)
            add_text(strips, font, "FUNNY_LABEL", p["label"], 5, start, end, (0.5, 0.77), round(50 * font_scale), WHITE)
            add_text(strips, font, "FUNNY_ACCENT", p["accent"], 6, start, end, (0.83, 0.28), round(160 * font_scale), CYAN)

        elif effect_id == "TRANSITION_FADE@1":
            video = add_aligned_video(strips, source, "TRANSITION_VIDEO", 4, start, end)
            animate_scale(video, start, [(0, p["from_scale"], p["from_scale"]), (end - start - 1, p["to_scale"], p["to_scale"])])
            fade_alpha(video, start, p["fade_frames"], 0.0, 1.0)

        built.append({"effect_id": effect_id, "start_frame": start, "end_frame_exclusive": end})

    for index, item in enumerate(plan.get("subtitles", [])):
        start, end = map(int, item["range"])
        add_text(
            strips,
            font,
            f"SUBTITLE_{index:02d}",
            str(item["text"]),
            12,
            start,
            end,
            (0.5, 0.285),
            round(23 * font_scale),
            WHITE,
        )

    sfx = plan["audio"].get("generated_sfx") or plan["audio"].get("generated_beep")
    events = plan["audio"].get("sfx_events") or []
    generated_sfx_path = None
    if not events and sfx:
        events = [
            {"trigger_frame": frame, "volume": sfx["volume"],
             "duration_frames": sfx["duration_frames"],
             "fade_in_frames": 0, "fade_out_frames": 0}
            for frame in sfx["trigger_frames"]
        ]
    if events:
        for index, event in enumerate(events):
            frame = int(event["trigger_frame"])
            duration_frames = int(event["duration_frames"])
            fade_in = min(duration_frames - 1, max(0, int(event.get("fade_in_frames", 0))))
            fade_out = min(duration_frames - fade_in, max(0, int(event.get("fade_out_frames", 0))))
            target_volume = float(event["volume"])
            if event.get("asset_uri"):
                sfx_path = resolve_asset(project_root, str(event["asset_uri"]))
                asset_offset = max(0.0, float(event.get("asset_offset_seconds", 0.0)))
                if asset_offset > .001:
                    trimmed_path = work_dir / f"sfx-{index:02d}-matched-window.wav"
                    subprocess.run([
                        "ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
                        "-ss", str(asset_offset), "-i", str(sfx_path),
                        "-t", str(duration_frames / float(plan["project"]["fps"])),
                        "-ac", "2", "-ar", "48000", "-c:a", "pcm_s16le", str(trimmed_path),
                    ], check=True,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    sfx_path = trimmed_path
            else:
                if generated_sfx_path is None:
                    if not sfx:
                        raise ValueError("SFX event has no asset_uri and no generated fallback")
                    generated_sfx_path = work_dir / "impact-sfx.wav"
                    make_impact_sfx(generated_sfx_path, int(plan["project"]["fps"]),
                                    int(sfx["frequency_hz"]), int(sfx["duration_frames"]))
                sfx_path = generated_sfx_path
            sound = strips.new_sound(name=f"SFX_{index}", filepath=str(sfx_path),
                                     channel=2 + index, frame_start=frame + 1)
            sound.frame_final_duration = duration_frames
            if fade_in or fade_out:
                sound.volume = 0.0 if fade_in else target_volume
                sound.keyframe_insert(data_path="volume", frame=frame + 1)
                sound.volume = target_volume
                sound.keyframe_insert(data_path="volume", frame=frame + 1 + fade_in)
                sound.keyframe_insert(data_path="volume",
                                      frame=frame + 1 + duration_frames - fade_out)
                sound.volume = 0.0
                sound.keyframe_insert(data_path="volume", frame=frame + 1 + duration_frames)
            else:
                sound.volume = target_volume

    return built


def main() -> None:
    args = cli_args()
    plan_path = args.plan.resolve()
    output = args.output.resolve()
    project_root = args.project_root.resolve()
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    work_dir = output.parent / f"{output.stem}-work"
    work_dir.mkdir(parents=True, exist_ok=True)

    plan = read_json(plan_path)
    capabilities = read_json(Path(__file__).resolve().with_name("capabilities.json"))
    validate_plan(plan, capabilities)
    source_spec = plan["assets"]["speaker"]
    source = resolve_asset(project_root, source_spec["uri"])
    actual_hash = sha256(source)
    if actual_hash.lower() != source_spec["sha256"].lower():
        raise ValueError(f"source SHA256 mismatch: expected {source_spec['sha256']}, got {actual_hash}")
    audio_spec = plan["assets"].get("voiceover", source_spec)
    audio_source = resolve_asset(project_root, audio_spec["uri"])
    audio_hash = sha256(audio_source)
    if audio_hash.lower() != audio_spec["sha256"].lower():
        raise ValueError(f"audio SHA256 mismatch: expected {audio_spec['sha256']}, got {audio_hash}")

    scene = bpy.context.scene
    configure_scene(scene, plan["project"], output)
    effects = build_timeline(scene, plan, source, audio_source, work_dir, project_root)
    timeline_strips = [
        {
            "name": strip.name,
            "type": strip.type,
            "channel": int(strip.channel),
            "start_frame": int(strip.frame_final_start) - 1,
            "end_frame_exclusive": int(strip.frame_final_end) - 1,
        }
        for strip in scene.sequence_editor.strips
    ]
    blend_path = output.with_suffix(".blend")
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))

    started = time.perf_counter()
    bpy.ops.render.render(animation=True)
    elapsed = round(time.perf_counter() - started, 3)
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError(f"Blender did not create output: {output}")

    report = {
        "schema": "blender-validation-report-1.0",
        "status": "rendered",
        "command_line_only": True,
        "blender_version": bpy.app.version_string,
        "plan": str(plan_path),
        "source": str(source),
        "source_sha256": actual_hash,
        "audio_source": str(audio_source),
        "audio_source_sha256": audio_hash,
        "output": str(output),
        "blend_file": str(blend_path),
        "frames": int(plan["project"]["duration_frames"]),
        "frame_contract": "zero-based half-open [start, end)",
        "effects": effects,
        "timeline_strips": timeline_strips,
        "audio_trigger_frames": (plan["audio"].get("generated_sfx") or plan["audio"].get("generated_beep") or {}).get("trigger_frames", []),
        "sfx_events": plan["audio"].get("sfx_events", []),
        "subtitle_count": len(plan.get("subtitles", [])),
        "typography": plan.get("typography"),
        "render_elapsed_seconds": elapsed,
    }
    output.with_suffix(".blender-report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print("BLENDER_RENDER_COMPLETE " + json.dumps(report, ensure_ascii=False))


if __name__ == "__main__":
    main()
