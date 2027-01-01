"""Materialize a self-contained HyperFrames project from compiled IR."""

from __future__ import annotations

from copy import deepcopy
from html import escape
import json
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any

from ...contracts import atomic_write_json, sha256
from ...composition_contract import composition_source_requirements
from ...image_pipeline import pipeline_source_requirements
from ..remotion.animations import materialize_animations
from ...errors import (
    AssetMismatchError,
    CapabilityMissingError,
    RenderFailedError,
    WorkspacePathError,
)


VENDOR_FILES = {
    "anime.umd.min.js": "node_modules/animejs/dist/bundles/anime.umd.min.js",
    "pixi.min.js": "node_modules/pixi.js/dist/pixi.min.js",
    "pixi-filters.js": "node_modules/pixi-filters/dist/pixi-filters.js",
    "tsparticles.bundle.min.js": "node_modules/tsparticles/tsparticles.bundle.min.js",
    "lottie.min.js": "node_modules/lottie-web/build/player/lottie.min.js",
    "mimotype.css": "mimotype.css",
    "reference-scenes.css": "reference-scenes.css",
}


def _copy_file(source: Path, target: Path) -> None:
    if not source.is_file():
        raise CapabilityMissingError(
            "HyperFrames runtime dependency is incomplete",
            phase="preflight",
            details={"missing": str(source)},
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _link_or_copy(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


def _asset(workspace: Path, uri: str) -> Path:
    candidate = (workspace / Path(uri)).resolve()
    try:
        candidate.relative_to(workspace.resolve())
    except ValueError:
        raise WorkspacePathError(
            "HyperFrames asset escapes GQAI workspace",
            phase="compiling",
            details={"uri": uri, "path": str(candidate)},
        ) from None
    if not candidate.is_file():
        raise WorkspacePathError(
            "HyperFrames asset does not exist",
            phase="compiling",
            details={"uri": uri, "path": str(candidate)},
        )
    return candidate


def _video_audio_attribute(video: Path) -> str:
    ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
    if not ffprobe:
        raise CapabilityMissingError(
            "ffprobe is required to inspect HyperFrames source audio",
            phase="preflight",
            details={"asset": str(video)},
        )
    completed = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=index",
            "-of",
            "csv=p=0",
            str(video),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode:
        raise CapabilityMissingError(
            "ffprobe could not inspect HyperFrames source video",
            phase="preflight",
            details={"asset": str(video), "stderr": completed.stderr[-2000:]},
        )
    return 'data-has-audio="true"' if completed.stdout.strip() else "muted"


def _catalog_snippet(
    cli: Path,
    project_dir: Path,
    effect: dict[str, Any],
    fps: int,
) -> tuple[str, str]:
    name = str(effect["params"]["name"])
    command = [
        str(cli),
        "add",
        name,
        "--dir",
        str(project_dir),
        "--no-clipboard",
        "--json",
    ]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if completed.returncode:
        raise RenderFailedError(
            f"HyperFrames Catalog could not install {name}",
            phase="compiling",
            details={"catalog_item": name, "stderr": completed.stderr[-2000:]},
        )
    try:
        result = json.loads(completed.stdout)
    except json.JSONDecodeError as exc:
        raise RenderFailedError(
            "HyperFrames Catalog returned invalid JSON",
            phase="compiling",
            details={"catalog_item": name, "stdout": completed.stdout[-2000:]},
        ) from exc
    snippet = str(result.get("snippet", ""))
    if not snippet.startswith("<div "):
        raise CapabilityMissingError(
            "catalog components that require source pasting are not executable yet",
            phase="compiling",
            details={"catalog_item": name, "snippet": snippet},
        )
    start, end = effect["range"]
    effect_id = escape(effect["id"], quote=True)
    attrs = (
        f'id="{effect_id}" data-composition-id="gqai-catalog-{effect_id}" '
        f'data-start="{{START}}" data-duration="{(end - start) / fps:.9f}" '
        f'data-track-index="10" '
    )
    return snippet.replace("<div ", f"<div {attrs}", 1), completed.stderr


def _rgba(value: Any) -> str:
    if not isinstance(value, list) or len(value) < 3:
        return "rgba(255,255,255,1)"
    channels = [max(0, min(255, round(float(item) * 255))) for item in value[:3]]
    alpha = max(0.0, min(1.0, float(value[3]) if len(value) > 3 else 1.0))
    return f"rgba({channels[0]},{channels[1]},{channels[2]},{alpha})"


def _index_html(
    plan: dict[str, Any],
    catalog_snippets: list[tuple[dict[str, Any], str]],
    video_audio_attribute: str,
    subject_media: dict[str, Any],
    font_faces: list[str],
) -> str:
    project = plan["project"]
    width = int(project["width"])
    height = int(project["height"])
    fps = int(project["fps"])
    duration = int(project["duration_frames"]) / fps
    transparent_output = any(
        effect.get("adapter") == "matte_glow"
        and effect.get("params", {}).get("background_mode") == "transparent"
        for effect in plan.get("effects", [])
    )
    page_background = "transparent" if transparent_output else "#000"
    base_video_style = ' style="opacity: 0"' if transparent_output else ""
    subtitle_html = []
    for index, subtitle in enumerate(plan.get("subtitles", [])):
        start, end = subtitle["range"]
        subtitle_html.append(
            f'<div id="subtitle-{index}" class="clip gqai-fill-frame gqai-subtitle" '
            f'data-start="{start / fps:.9f}" data-duration="{(end - start) / fps:.9f}" '
            f'data-track-index="30">{escape(str(subtitle["text"]))}</div>'
        )
    catalog_html = []
    for effect, snippet in catalog_snippets:
        start = int(effect["range"][0])
        catalog_html.append(snippet.replace("{START}", f"{start / fps:.9f}"))
    serialized = json.dumps(plan, ensure_ascii=False).replace("</", "<\\/")
    composition_script = ('<script src="./composition.js"></script>'
                          if any(e.get("adapter") == "composition" for e in plan.get("effects", [])) else "")
    pipeline_script = ('<script src="./image-pipeline.js"></script>'
                       if any(e.get('adapter') in {'composition', 'pixi', 'transitions', 'image_pipeline'}
                              for e in plan.get('effects', [])) else '')
    return f"""<!doctype html>
<html lang="zh-CN">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={width}, height={height}" />
    <style>
      * {{ box-sizing: border-box; }}
      html, body {{ margin: 0; width: {width}px; height: {height}px; overflow: hidden; background: {page_background}; }}
      #gqai-root {{ position: relative; width: 100%; height: 100%; overflow: hidden; background: {page_background}; }}
      .clip {{ position: absolute; }}
      .gqai-fill-frame {{ inset: 0; }}
      #gqai-base-video {{ width: 100%; height: 100%; object-fit: cover; }}
      .gqai-runtime-layer {{ position: absolute; inset: 0; pointer-events: none; }}
      .gqai-subtitle {{ display: flex; align-items: flex-end; justify-content: center;
        padding: 0 7% 12%; color: white; font: 700 {max(24, round(width * .042))}px/1.25 sans-serif;
        text-align: center; text-shadow: 0 2px 8px rgba(0,0,0,.95); z-index: 30; }}
      {''.join(font_faces)}
    </style>
    <script src="./vendor/pixi.min.js"></script>
    <script src="./vendor/pixi-filters.js"></script>
    <script src="./vendor/tsparticles.bundle.min.js"></script>
    <script src="./vendor/anime.umd.min.js"></script>
    <script src="./vendor/lottie.min.js"></script>
    <link rel="stylesheet" href="./vendor/mimotype.css" />
    <link rel="stylesheet" href="./vendor/reference-scenes.css" />
  </head>
  <body>
    <div id="gqai-root" data-composition-id="gqai-main" data-start="0"
      data-duration="{duration:.9f}" data-fps="{fps}" data-width="{width}" data-height="{height}"
      data-no-timeline>
      <video id="gqai-base-video" class="clip gqai-fill-frame" data-start="0" data-duration="{duration:.9f}"
        data-track-index="0" {video_audio_attribute}{base_video_style} src="./assets/base-video.mp4" playsinline></video>
      <video id="gqai-subject-video" class="clip gqai-fill-frame {subject_media['css_class']}"
        data-start="{subject_media['start_seconds']:.9f}"
        data-duration="{subject_media['duration_seconds']:.9f}" data-track-index="14"
        muted src="{subject_media['src']}" playsinline></video>
      {''.join(catalog_html)}
      {''.join(subtitle_html)}
      <div id="gqai-dom-layer" class="gqai-runtime-layer"></div>
      <div id="gqai-lottie-layer" class="gqai-runtime-layer"></div>
      <div id="gqai-particles-layer" class="gqai-runtime-layer"></div>
      <div id="gqai-pixi-layer" class="gqai-runtime-layer"></div>
      <canvas id="gqai-transition-layer" class="gqai-runtime-layer"></canvas>
    </div>
    <script id="gqai-plan" type="application/json">{serialized}</script>
    {pipeline_script}
    {composition_script}
    <script src="./gqai-runtime.js"></script>
  </body>
</html>
"""


def build_project(
    plan: dict[str, Any],
    project_dir: Path,
    workspace: Path,
    runtime_root: Path,
    cli: Path,
) -> dict[str, Any]:
    plan = deepcopy(plan)
    project_dir.mkdir(parents=True, exist_ok=False)
    remotion_log = materialize_animations(plan, project_dir)
    atomic_write_json(project_dir / "hyperframes.json", {
        "$schema": "https://hyperframes.heygen.com/schema/hyperframes.json",
        "registry": "https://raw.githubusercontent.com/heygen-com/hyperframes/main/registry",
        "paths": {
            "blocks": "compositions",
            "components": "compositions/components",
            "assets": "assets",
        },
        "media": {"autoProxy": True},
    })
    source_video = _asset(workspace, plan["assets"]["base_video"]["uri"])
    video_audio_attribute = _video_audio_attribute(source_video)
    _link_or_copy(source_video, project_dir / "assets/base-video.mp4")
    project_fps = int(plan["project"]["fps"])
    project_duration = int(plan["project"]["duration_frames"]) / project_fps
    if any(e.get("adapter") in {"composition", "pixi", "transitions", "image_pipeline"} for e in plan.get("effects", [])):
        # Explicit source frames keep custom Canvas drawing independent of the
        # browser's video decoder and HyperFrames' replacement-image timing.
        width, height = plan["project"]["width"], plan["project"]["height"]
        requirements = composition_source_requirements(plan.get("effects", []))
        for effect in plan.get('effects', []):
            pipeline = effect['params'] if effect.get('adapter') == 'image_pipeline' else (
                effect.get('params', {}).get('pipeline'))
            if pipeline:
                for source_id, count in pipeline_source_requirements(pipeline, *effect['range']).items():
                    requirements[source_id] = max(requirements.get(source_id, 0), count)
        frame_sources: dict[str, dict[str, Any]] = {}
        for source_id, count in requirements.items():
            asset = plan.get("assets", {}).get(source_id)
            if not isinstance(asset, dict):
                raise CapabilityMissingError(
                    "composition video source is missing",
                    phase="compiling", details={"source": source_id},
                )
            source = _asset(workspace, str(asset["uri"]))
            frames_dir = project_dir / "assets" / "composition-frames" / source_id
            frames_dir.mkdir(parents=True)
            static = source.suffix.lower() in {'.png', '.jpg', '.jpeg', '.webp', '.bmp', '.tif', '.tiff'}
            required_count = 1 if static else count
            # PNG preserves alpha for masks/cutouts and avoids another lossy encode
            # before filter chains. The project's final codec still owns compression.
            completed = subprocess.run([
                shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-nostdin", "-n",
                "-i", str(source), "-vf", f"fps={project_fps},scale={width}:{height}",
                "-frames:v", str(required_count), "-start_number", "0",
                str(frames_dir / "frame-%06d.png"),
            ], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            actual_count = len(list(frames_dir.glob("frame-*.png")))
            if completed.returncode or actual_count != required_count:
                raise RenderFailedError(
                    "composition source-frame extraction failed", phase="compiling",
                    details={"source": source_id, "stderr": completed.stderr[-2000:],
                             "expected_frames": required_count, "actual_frames": actual_count},
                )
            frame_sources[source_id] = {
                "template": f"./assets/composition-frames/{source_id}/frame-{{frame}}.png",
                "frame_count": required_count, "static": static,
            }
        plan["composition_frames"] = frame_sources
    subject_media: dict[str, Any] = {
        "src": "./assets/base-video.mp4",
        "css_class": "",
        "start_seconds": 0.0,
        "duration_seconds": project_duration,
    }
    font_faces: list[str] = []
    copied_fonts: dict[tuple[str, str], tuple[str, str]] = {}
    copied_tracks: dict[tuple[str, str], str] = {}
    copied_mattes: dict[tuple[str, str], str] = {}
    for effect in plan.get("effects", []):
        if effect.get("adapter") == "vision_track":
            tracks_uri = str(effect.get("params", {}).get("tracks_asset_uri", "")).strip()
            tracks_source = _asset(workspace, tracks_uri)
            expected_tracks_hash = str(effect["params"].get("tracks_asset_sha256", ""))
            actual_tracks_hash = sha256(tracks_source)
            if expected_tracks_hash.lower() != actual_tracks_hash.lower():
                raise AssetMismatchError(
                    "vision tracks asset changed after preflight",
                    phase="compiling",
                    details={"expected": expected_tracks_hash, "actual": actual_tracks_hash, "path": str(tracks_source)},
                )
            tracks_key = (tracks_uri, actual_tracks_hash)
            tracks_name = copied_tracks.get(tracks_key)
            if tracks_name is None:
                tracks_name = f"vision-tracks-{len(copied_tracks) + 1}.json"
                _link_or_copy(tracks_source, project_dir / "assets" / tracks_name)
                copied_tracks[tracks_key] = tracks_name
            effect["params"]["tracks_asset_uri"] = f"./assets/{tracks_name}"
        if effect.get("adapter") == "matte_glow" or (
            effect.get("adapter") == "composition" and effect.get("params", {}).get("matte_resource_status")
        ):
            artifact_uri = str(effect.get("params", {}).get("matte_artifact_uri", "")).strip()
            if not artifact_uri or effect["params"].get("matte_resource_status") != "ready":
                raise CapabilityMissingError(
                    "OBJECT_SELECTION_GLOW@1 reached HyperFrames without a matte artifact",
                    phase="compiling",
                    details={"effect_id": effect.get("id")},
                )
            manifest_source = _asset(workspace, artifact_uri)
            expected_manifest_hash = str(effect["params"].get("matte_artifact_sha256", ""))
            actual_manifest_hash = sha256(manifest_source)
            if expected_manifest_hash.lower() != actual_manifest_hash.lower():
                raise AssetMismatchError(
                    "matte artifact manifest changed after preflight",
                    phase="compiling",
                    details={
                        "expected": expected_manifest_hash,
                        "actual": actual_manifest_hash,
                        "path": str(manifest_source),
                    },
                )
            matte_key = (artifact_uri, actual_manifest_hash)
            copied_manifest_uri = copied_mattes.get(matte_key)
            if copied_manifest_uri is None:
                matte_index = len(copied_mattes) + 1
                matte_root = project_dir / "assets" / f"matte-{matte_index}"
                manifest = json.loads(manifest_source.read_text(encoding="utf-8"))
                _link_or_copy(manifest_source, matte_root / "matte.json")
                for frame in manifest.get("frames", []):
                    frame_uri = str(frame.get("uri", ""))
                    source_frame = (manifest_source.parent / Path(frame_uri)).resolve()
                    try:
                        source_frame.relative_to(manifest_source.parent.resolve())
                    except ValueError:
                        raise WorkspacePathError(
                            "matte PNG escapes its artifact directory",
                            phase="compiling",
                            details={"uri": frame_uri},
                        ) from None
                    _link_or_copy(source_frame, matte_root / Path(frame_uri))
                copied_manifest_uri = f"./assets/matte-{matte_index}/matte.json"
                copied_mattes[matte_key] = copied_manifest_uri
            effect["params"]["matte_artifact_uri"] = copied_manifest_uri
        if effect.get("adapter") != "reference_scene":
            continue
        font_uri = str(effect.get("params", {}).get("font_asset_uri", "")).strip()
        if font_uri:
            font_source = _asset(workspace, font_uri)
            expected_font_hash = str(effect["params"].get("font_asset_sha256", ""))
            actual_font_hash = sha256(font_source)
            if expected_font_hash and expected_font_hash.lower() != actual_font_hash.lower():
                raise AssetMismatchError(
                    "reference-scene font asset changed after preflight",
                    phase="compiling",
                    details={
                        "expected": expected_font_hash,
                        "actual": actual_font_hash,
                        "path": str(font_source),
                    },
                )
            font_key = (font_uri, actual_font_hash)
            font_entry = copied_fonts.get(font_key)
            if font_entry is None:
                font_index = len(copied_fonts) + 1
                font_name = f"scene-font-{font_index}{font_source.suffix.lower()}"
                family = f"GQAI Scene Font {font_index}"
                _link_or_copy(font_source, project_dir / "assets" / font_name)
                font_entry = (font_name, family)
                copied_fonts[font_key] = font_entry
                font_faces.append(
                    f'@font-face {{ font-family: "{family}"; '
                    f'src: url("./assets/{font_name}"); font-style: normal; '
                    f'font-weight: 100 1000; font-display: block; }}'
                )
            effect["params"]["font_family"] = font_entry[1]
        subject_uri = str(effect.get("params", {}).get("subject_asset_uri", "")).strip()
        if not subject_uri:
            continue
        subject_source = _asset(workspace, subject_uri)
        expected_subject_hash = str(effect["params"].get("subject_asset_sha256", ""))
        actual_subject_hash = sha256(subject_source)
        if expected_subject_hash and expected_subject_hash.lower() != actual_subject_hash.lower():
            raise AssetMismatchError(
                "reference-scene subject asset changed after preflight",
                phase="compiling",
                details={
                    "expected": expected_subject_hash,
                    "actual": actual_subject_hash,
                    "path": str(subject_source),
                },
            )
        suffix = subject_source.suffix.lower() or ".webm"
        subject_name = f"subject-cutout{suffix}"
        _link_or_copy(subject_source, project_dir / "assets" / subject_name)
        start, end = effect["range"]
        subject_media = {
            "src": f"./assets/{subject_name}",
            "css_class": "gqai-subject-is-matte",
            "start_seconds": start / project_fps,
            "duration_seconds": (end - start) / project_fps,
        }
        break
    atomic_write_json(project_dir / "gqai-plan.json", plan)
    for target_name, relative_source in VENDOR_FILES.items():
        _copy_file(runtime_root / relative_source, project_dir / "vendor" / target_name)
    _copy_file(runtime_root / "gqai-runtime.js", project_dir / "gqai-runtime.js")
    if any(e.get('adapter') in {'composition', 'pixi', 'transitions', 'image_pipeline'} for e in plan.get('effects', [])):
        _copy_file(runtime_root / 'image-pipeline.js', project_dir / 'image-pipeline.js')
    if any(e.get("adapter") == "composition" for e in plan.get("effects", [])):
        _copy_file(runtime_root / "composition.js", project_dir / "composition.js")

    catalog_snippets: list[tuple[dict[str, Any], str]] = []
    catalog_logs = [remotion_log] if remotion_log else []
    for effect in plan.get("effects", []):
        if effect["adapter"] != "catalog" or not effect["params"].get("name"):
            continue
        snippet, log = _catalog_snippet(
            cli, project_dir, effect, int(plan["project"]["fps"])
        )
        catalog_snippets.append((effect, snippet))
        if log.strip():
            catalog_logs.append(log.strip())

    (project_dir / "index.html").write_text(
        _index_html(
            plan,
            catalog_snippets,
            video_audio_attribute,
            subject_media,
            font_faces,
        ),
        encoding="utf-8",
    )
    return {
        "project_dir": str(project_dir),
        "catalog_items": [effect["params"]["name"] for effect, _ in catalog_snippets],
        "catalog_log": "\n".join(catalog_logs),
    }
