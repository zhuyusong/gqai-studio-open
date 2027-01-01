import base64
import io
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zlib

from gqai_core.backends.hyperframes.adapter import (
    INTEGRATIONS,
    MIMOTYPE_ANIMATIONS,
    to_hyperframes_plan,
)
from gqai_core.backends.hyperframes.backend import HyperFramesBackend, query_catalog
from gqai_core.backends.hyperframes.project import build_project
from gqai_core.backends.hyperframes.scenes import reference_scenes
from gqai_core.backends.hyperframes.typography import typography_sources
from gqai_core.contracts import atomic_write_json, sha256
from gqai_core.errors import (
    CapabilityMissingError,
    InvalidCatalogQueryError,
    RenderFailedError,
)
from gqai_core.executor import ExecutionService
from gqai_core.backends.registry import BackendRegistry


def hyperframes_table(video: Path, *, include_catalog: bool = False) -> dict:
    table = {
        "schema": "gqai-execution-table-1.0",
        "project": {
            "width": 320,
            "height": 180,
            "fps": 12,
            "duration_frames": 24,
            "frame_contract": "zero-based half-open [start, end)",
        },
        "assets": {
            "base_video": {"uri": video.name, "sha256": sha256(video)},
        },
        "effects": [
            {
                "effect_id": "ANIME_TEXT@1",
                "range": [0, 12],
                "params": {"text": "HyperFrames", "position_norm": [0.5, 0.5]},
            },
            {
                "effect_id": "PIXI_FILTER@1",
                "range": [0, 24],
                "params": {"filter": "crt"},
            },
            {
                "effect_id": "TSPARTICLES_OVERLAY@1",
                "range": [0, 24],
                "params": {"preset": "sparkle", "count": 12, "seed": 7},
            },
            {
                "effect_id": "MIMOTYPE_TEXT@1",
                "range": [0, 24],
                "params": {
                    "text": "MiMoType",
                    "animation": "bounce",
                    "duration_ms": 700,
                    "stagger_ms": 45,
                    "font_size": 42,
                    "color": "#c8ff00",
                    "position_norm": [0.5, 0.28],
                },
            },
            {
                "effect_id": "GL_TRANSITION@1",
                "range": [6, 12],
                "params": {"name": "fade"},
            },
            {
                "effect_id": "LOTTIE_STICKER@1",
                "range": [12, 24],
                "params": {},
            },
        ],
        "subtitles": [{"range": [0, 24], "text": "执行层集成测试"}],
        "audio": {"sfx_events": []},
    }
    if include_catalog:
        table["effects"].append({
            "effect_id": "HYPERFRAMES_CATALOG@1",
            "range": [0, 24],
            "params": {"name": "editorial-flash-overlay"},
        })
        table["effects"].sort(key=lambda effect: effect["range"][0])
    return table


def vision_tracks(video: Path, *, frame_count: int = 24) -> dict:
    geometry = {
        "bbox_norm": [0.3, 0.2, 0.24, 0.38],
        "landmarks_norm": {
            name: [0.42, 0.24, -0.01]
            for name in (
                "forehead", "chin", "nose_tip", "right_eye_outer", "right_eye_inner",
                "left_eye_inner", "left_eye_outer", "mouth_right", "mouth_left",
            )
        },
        "head_rotation_deg": {"yaw": 3.0, "pitch": -2.0, "roll": 5.0},
    }
    return {
        "schema": "aperture-vision-tracks-1.0",
        "video": {
            "source_sha256": sha256(video), "width": 320, "height": 180,
            "fps": {"numerator": 12, "denominator": 1},
            "frame_count": frame_count,
            "frame_contract": "zero-based half-open [start, end)",
        },
        "coordinate_system": {"origin": "top-left", "units": "normalized-image"},
        "runtime": {"name": "test", "version": "1.0.0"},
        "policy": {
            "measurement_only": True, "selects_effects": False,
            "low_confidence_threshold": 0.55,
            "max_interpolation_gap_frames": 4,
        },
        "tracks": [{
            "track_id": "face-0001", "frame_range": [0, frame_count],
            "samples": [{
                "frame_index": frame, "timestamp_ms": round(frame * 1000 / 12),
                "measurement": {"status": "detected", "confidence": 0.9, "geometry": geometry},
                "trajectory": {"status": "measured", "confidence": 0.9, "geometry": geometry},
            } for frame in range(frame_count)],
        }],
    }


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)


def write_gray_png(path: Path, width: int, height: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = b"".join(
        b"\x00" + bytes(255 if width // 3 <= x < width * 2 // 3 else 0 for x in range(width))
        for _ in range(height)
    )
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
        + _png_chunk(b"IDAT", zlib.compress(rows))
        + _png_chunk(b"IEND", b"")
    )


def matte_artifact(root: Path, video: Path, *, frame_count: int = 24) -> Path:
    artifact_root = root / "matte"
    frames = []
    for frame_index in range(frame_count):
        uri = f"masks/frame-{frame_index:06d}.png"
        mask = artifact_root / uri
        write_gray_png(mask, 320, 180)
        frames.append({
            "frame_index": frame_index,
            "timestamp_ms": round(frame_index * 1000 / 12),
            "uri": uri,
            "sha256": sha256(mask),
            "status": "measured",
            "confidence": 0.9,
        })
    manifest = {
        "schema": "aperture-matte-artifact-0.1",
        "source_video": {
            "sha256": sha256(video), "width": 320, "height": 180,
            "fps": {"numerator": 12, "denominator": 1},
            "frame_count": frame_count,
            "frame_contract": "zero-based half-open [start, end)",
        },
        "target": {
            "type": "first_frame_bbox", "frame_index": 0,
            "bbox_norm": [0.2, 0.1, 0.4, 0.7],
        },
        "format": {
            "container": "png_sequence", "pixel_format": "gray8",
            "semantics": "0=background,255=target",
            "filename_pattern": "masks/frame-%06d.png",
        },
        "producer": {
            "runtime": "gqai-matte", "version": "0.1.0",
            "provider": "test", "provider_version": "1",
        },
        "policy": {"measurement_only": True, "selects_effects": False},
        "frames": frames,
    }
    path = artifact_root / "matte.json"
    atomic_write_json(path, manifest)
    return path


class HyperFramesBackendTests(unittest.TestCase):
    def test_delayed_lottie_and_colored_particles_survive_random_seeks(self):
        runtime = HyperFramesBackend._runtime_root()
        browser = os.environ.get('GQAI_TEST_BROWSER', '')
        node = shutil.which('node')
        if not node or not browser or not (runtime / 'node_modules/puppeteer-core').is_dir():
            self.skipTest('Set GQAI_TEST_BROWSER and install the HyperFrames runtime')
        script = r'''
const path = require('node:path');
const runtime = process.argv[1];
const puppeteer = require(path.join(runtime, 'node_modules/puppeteer-core'));
(async () => {
  const browser = await puppeteer.launch({executablePath: process.argv[2], userDataDir: process.argv[3], headless: true,
    args: ['--no-sandbox', '--disable-gpu']});
  async function scene() {
    const page = await browser.newPage();
    await page.setViewport({width: 640, height: 360});
    const plan = {project: {width: 640, height: 360, fps: 30}, integrations: {}, effects: [
      {id: 'sticker', adapter: 'lottie', range: [300, 360], params: {}},
      {id: 'confetti', adapter: 'particles', range: [1200, 1290],
        params: {preset: 'confetti', count: 50, seed: 12345}}]};
    await page.setContent('<style>body{margin:0}#gqai-lottie-layer,#gqai-particles-layer' +
      '{position:absolute;inset:0}</style><div id="gqai-dom-layer"></div>' +
      '<div id="gqai-lottie-layer"></div><div id="gqai-particles-layer"></div>' +
      '<script id="gqai-plan" type="application/json">' + JSON.stringify(plan) + '</script>');
    await page.evaluate(() => {window.anime = {animate(){}}});
    await page.addScriptTag({path: path.join(runtime, 'node_modules/lottie-web/build/player/lottie.min.js')});
    await page.addScriptTag({path: path.join(runtime, 'node_modules/tsparticles/tsparticles.bundle.min.js')});
    await page.addScriptTag({path: path.join(runtime, 'gqai-runtime.js')});
    await page.evaluate(() => window.__hf.buildReady.gqai);
    async function seek(time) {
      return page.evaluate(async time => {
        // Match the raw adapter seek that HyperFrames performs first.
        for (const animation of window.lottie.getRegisteredAnimations()) animation.goToAndStop(time * 1000, false);
        const waits = [];
        window.dispatchEvent(new CustomEvent('hf-seek', {detail: {time, waitUntil(p){waits.push(p)}}}));
        await Promise.all(waits);
        const animation = window.lottie.getRegisteredAnimations()[0];
        const c = window.tsParticles.items[0];
        const pixels = c.canvas.render.draw(ctx => {
          const d = ctx.getImageData(0, 0, 640, 360).data;
          let colored = 0, hash = 2166136261;
          for (let i = 0; i < d.length; i += 4) {
            if (d[i + 3] && Math.max(d[i], d[i + 1], d[i + 2]) - Math.min(d[i], d[i + 1], d[i + 2]) > 30) colored++;
            for (let k = 0; k < 4; k++) hash = Math.imul(hash ^ d[i + k], 16777619) >>> 0;
          }
          return {colored, hash};
        });
        return {frame: animation.currentFrame, transform: Array.from(document.querySelectorAll('#sticker svg g')).map(g => g.getAttribute('transform')),
          stickerVisible: getComputedStyle(document.getElementById('sticker')).visibility,
          particlesVisible: getComputedStyle(document.getElementById('confetti')).visibility,
          canvas: [c.canvas.size.width, c.canvas.size.height], pixels,
          particles: c.particles.filter(() => true).map(p => ({x: p.position.x, y: p.position.y,
            radius: p.getRadius(), color: p.getFillColor()}))};
      }, time);
    }
    const initial = await seek(0);
    const sticker = await seek(10.25);
    const rotated = await seek(10.75);
    const stickerAgain = await seek(10.25);
    const confetti = await seek(41);
    const moved = await seek(41.5);
    await seek(0);
    const confettiAgain = await seek(41);
    await page.close();
    return {initial, sticker, rotated, stickerAgain, confetti, moved, confettiAgain};
  }
  try {process.stdout.write(JSON.stringify({first: await scene(), second: await scene()}));}
  finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
        with tempfile.TemporaryDirectory(prefix='gqai-motion-test-') as profile:
            result = subprocess.run([node, '-e', script, str(runtime), browser, profile],
                                    capture_output=True, text=True, timeout=50)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        first = data['first']
        self.assertEqual(first['initial']['canvas'], [640, 360])
        self.assertEqual(first['initial']['particlesVisible'], 'hidden')
        self.assertEqual(first['sticker']['stickerVisible'], 'visible')
        self.assertAlmostEqual(first['sticker']['frame'], 7.5)
        self.assertNotEqual(first['sticker']['transform'], first['rotated']['transform'])
        self.assertEqual(first['sticker']['transform'], first['stickerAgain']['transform'])
        self.assertEqual(first['confetti']['particlesVisible'], 'visible')
        self.assertGreater(first['confetti']['pixels']['colored'], 100)
        self.assertNotEqual(first['confetti']['pixels'], first['moved']['pixels'])
        self.assertEqual(first['confetti'], first['confettiAgain'])
        self.assertEqual(first['confetti'], data['second']['confetti'], 'Seeded frames must repeat across browser scenes')

    def test_gradient_glyph_interiors_remain_bright_in_real_browser(self):
        runtime = HyperFramesBackend._runtime_root()
        browser = os.environ.get('GQAI_TEST_BROWSER', '')
        if not browser:
            browser = next((str(p) for p in (
                Path('C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'),
                Path('C:/Program Files/Google/Chrome/Application/chrome.exe'),
            ) if p.is_file()), '')
        if not shutil.which('node') or not browser or not (runtime / 'node_modules/puppeteer-core').is_dir():
            self.skipTest('Real Chromium and the installed HyperFrames runtime are required')
        from PIL import Image
        script = r'''
const path = require('node:path');
const runtime = process.argv[1];
const puppeteer = require(path.join(runtime, 'node_modules/puppeteer-core'));
(async () => {
  const browser = await puppeteer.launch({executablePath: process.argv[2], userDataDir: process.argv[3], headless: true,
    args: ['--no-sandbox', '--disable-gpu']});
  try {
    const page = await browser.newPage();
    await page.setViewport({width: 640, height: 180, deviceScaleFactor: 1});
    const plan = {project: {width: 640, height: 180, fps: 30}, integrations: {}, effects: [{
      id: 'gradient', adapter: 'reference_text', range: [0, 90], params: {
        bbox_norm: [.05,.1,.95,.9], font_size: 80, animation: 'static', duration_ms: 500,
        text_animation_preset: 'bounce-in',
        runs: [{text: 'MMMM', fill: '#FFD83D', stroke_color: '#101010', stroke_width_px: 9}],
        gradient: {colors: ['#FFF6B0', '#FFD83D', '#FF9828'], angle_deg: 180},
        glow: {color: '#FFD83D', blur_px: 6},
      }}]};
    await page.setContent('<style>body{margin:0;background:#222}</style><div id="gqai-dom-layer"></div>' +
      '<script id="gqai-plan" type="application/json">' + JSON.stringify(plan) + '</script>');
    await page.addStyleTag({path: path.join(runtime, 'mimotype.css')});
    // Other adapters have no effects in this focused test.
    await page.evaluate(() => {
      window.anime = {animate(){}}; window.tsParticles = {load(){}}; window.lottie = {loadAnimation(){}};
    });
    await page.addScriptTag({path: path.join(runtime, 'gqai-runtime.js')});
    await page.evaluate(() => window.__hf.buildReady.gqai);
    async function seek(time) {
      return await page.evaluate(async time => {
        const waits = [];
        window.dispatchEvent(new CustomEvent('hf-seek', {detail: {time, waitUntil(p){waits.push(p)}}}));
        await Promise.all(waits);
        return Array.from(document.querySelector('#gradient').children).map(node =>
          ({opacity: node.style.opacity, transform: node.style.transform}));
      }, time);
    }
    const early = await seek(.1);
    const settled = await seek(.5);
    const earlyAgain = await seek(.1);
    await seek(.5);
    const style = await page.evaluate(() => {
      const fill = document.querySelector('.gqai-reference-gradient-fill');
      return fill && {stroke: getComputedStyle(fill).webkitTextStrokeWidth,
        shadow: getComputedStyle(fill).textShadow};
    });
    const png = await page.screenshot({type: 'png'});
    process.stdout.write(JSON.stringify({style, early, settled, earlyAgain, png: Buffer.from(png).toString('base64')}));
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
'''
        with tempfile.TemporaryDirectory(prefix='gqai-gradient-test-') as profile:
            result = subprocess.run([shutil.which('node'), '-e', script, str(runtime), browser, profile],
                                    capture_output=True, text=True, timeout=40)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(result.stdout)
        self.assertEqual(data['style'], {'stroke': '0px', 'shadow': 'none'})
        self.assertEqual(len(data['early']), 4)
        self.assertEqual(data['early'], data['earlyAgain'], 'Random-access seeks must not depend on prior frames')
        self.assertNotEqual(data['early'], data['settled'])
        self.assertTrue(all(float(item['opacity']) == 1 for item in data['settled']))
        self.assertGreater(float(data['early'][0]['opacity']), float(data['early'][-1]['opacity']))
        with Image.open(io.BytesIO(base64.b64decode(data['png']))) as image:
            pixels = image.convert('RGB').tobytes()
            bright = sum(r > 190 and g > 130 and b < 190
                         for r, g, b in zip(pixels[0::3], pixels[1::3], pixels[2::3]))
        self.assertGreater(bright, 5000, 'Gradient fill must remain visible inside thick black outlines')

    def test_reference_decorations_use_native_frame_driven_motion(self):
        runtime_js = (
            Path(__file__).parents[1]
            / "src/gqai_core/backends/hyperframes/runtime/gqai-runtime.js"
        ).read_text(encoding="utf-8")
        self.assertIn("svg.dataset.decorationKind = item.kind", runtime_js)
        self.assertIn('decoration.kind === "rays"', runtime_js)
        self.assertIn('decoration.kind === "speed-lines"', runtime_js)
        self.assertIn('decoration.kind === "sparkles"', runtime_js)
        self.assertIn('decoration.kind === "flame"', runtime_js)
        self.assertIn("Math.sin(elapsed / 62)", runtime_js)

    def test_manifest_and_capability_lock_the_integrations(self):
        backend = HyperFramesBackend()
        root = backend._runtime_root()
        manifest = backend._manifest(root)
        dependencies = manifest["dependencies"]
        for integration in INTEGRATIONS.values():
            if "package" not in integration:
                continue
            self.assertEqual(
                dependencies[integration["package"]], integration["version"]
            )
        capability = backend.capability()
        self.assertEqual(capability["status"], "primary_ready")
        self.assertIn("HYPERFRAMES_CATALOG@1", capability["effect_ids"])
        self.assertIn("MIMOTYPE_TEXT@1", capability["effect_ids"])
        self.assertEqual(
            capability["integrations"]["mimotype"]["revision"],
            "8ee4346933cc701bb6f7920f1c69e1e2fe7852c2",
        )
        self.assertEqual(BackendRegistry().active[0].name, "hyperframes")
        css = (root / "mimotype.css").read_text(encoding="utf-8")
        for animation in set(MIMOTYPE_ANIMATIONS.values()):
            self.assertIn(f"@keyframes gqai-mimo-{animation}", css)

    def test_adapter_compiles_real_transition_and_materializes_project(self):
        if not shutil.which('ffmpeg'):
            self.skipTest('FFmpeg is required to materialize real Pixi source frames')
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            subprocess.run([shutil.which('ffmpeg'), '-v', 'error', '-f', 'lavfi', '-i',
                            'color=c=blue:s=320x180:r=12', '-frames:v', '24', str(video)],
                           check=True, capture_output=True,
                           creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            backend = HyperFramesBackend()
            runtime_root = backend._runtime_root()
            plan = to_hyperframes_plan(
                hyperframes_table(video), video, workspace, runtime_root
            )
            transition = next(
                item for item in plan["effects"] if item["adapter"] == "transitions"
            )
            self.assertIn("vec4 transition", transition["params"]["transition"]["glsl"])
            mimotype = next(
                item for item in plan["effects"] if item["adapter"] == "mimotype"
            )
            self.assertEqual(mimotype["params"]["animation"], "bounce")
            project_dir = workspace / "project"
            with patch(
                "gqai_core.backends.hyperframes.project._video_audio_attribute",
                return_value="muted",
            ):
                result = build_project(
                    plan,
                    project_dir,
                    workspace,
                    runtime_root,
                    backend._cli(runtime_root),
                )
            self.assertEqual(result["catalog_items"], [])
            html = (project_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("gqai-runtime.js", html)
            self.assertIn(".clip { position: absolute; }", html)
            self.assertNotIn(".clip { position: absolute; inset: 0; }", html)
            self.assertIn('class="clip gqai-fill-frame"', html)
            self.assertTrue((project_dir / "vendor/pixi.min.js").is_file())
            self.assertTrue((project_dir / "vendor/mimotype.css").is_file())
            runtime_js = (project_dir / "gqai-runtime.js").read_text(encoding="utf-8")
            mimotype_runtime = runtime_js.split("function initMimotype()", 1)[1].split(
                "function initReferenceScenes()", 1
            )[0]
            self.assertIn('element.style.display = "block";', mimotype_runtime)
            self.assertIn('element.style.visibility = "hidden";', mimotype_runtime)
            self.assertIn("effectDurationMs * 0.5", mimotype_runtime)
            self.assertIn("animationDurationMs * 0.35", mimotype_runtime)
            self.assertIn(
                'element.style.visibility = active ? "visible" : "hidden";',
                mimotype_runtime,
            )
            self.assertIn(
                "const localMs = active ? Math.max(visibleFloorMs, elapsedMs) : 0;",
                mimotype_runtime,
            )
            self.assertNotIn(
                'element.style.display = isActive(effect, time) ? "block" : "none";',
                mimotype_runtime,
            )

    def test_face_tracked_heart_consumes_a_versioned_measurement_track(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            tracks_path = workspace / "face-tracks.json"
            atomic_write_json(tracks_path, vision_tracks(video))
            table = hyperframes_table(video)
            table["effects"] = [{
                "effect_id": "FACE_TRACKED_HEART@1",
                "range": [0, 24],
                "params": {
                    "tracks_asset_uri": tracks_path.name,
                    "track_id": "face-0001",
                    "anchor_landmark": "forehead",
                },
            }]
            table["subtitles"] = []
            backend = HyperFramesBackend()
            runtime_root = backend._runtime_root()
            plan = to_hyperframes_plan(table, video, workspace, runtime_root)
            effect = plan["effects"][0]
            self.assertEqual(effect["adapter"], "vision_track")
            self.assertEqual(effect["params"]["track_id"], "face-0001")
            self.assertEqual(
                plan["integrations"]["vision_tracks"]["schema"],
                "aperture-vision-tracks-1.0",
            )
            project_dir = workspace / "project"
            with patch(
                "gqai_core.backends.hyperframes.project._video_audio_attribute",
                return_value="muted",
            ):
                build_project(
                    plan, project_dir, workspace, runtime_root, backend._cli(runtime_root)
                )
            built_plan = json.loads((project_dir / "gqai-plan.json").read_text(encoding="utf-8"))
            copied_uri = built_plan["effects"][0]["params"]["tracks_asset_uri"]
            self.assertTrue((project_dir / copied_uri.removeprefix("./")).is_file())
            runtime_js = (project_dir / "gqai-runtime.js").read_text(encoding="utf-8")
            self.assertIn("initFaceTrackedHearts", runtime_js)

    def test_face_tracked_heart_rejects_unknown_track_id(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            tracks_path = workspace / "face-tracks.json"
            atomic_write_json(tracks_path, vision_tracks(video))
            table = hyperframes_table(video)
            table["effects"] = [{
                "effect_id": "FACE_TRACKED_HEART@1", "range": [0, 24],
                "params": {"tracks_asset_uri": tracks_path.name, "track_id": "face-9999"},
            }]
            table["subtitles"] = []
            with self.assertRaises(CapabilityMissingError):
                to_hyperframes_plan(
                    table, video, workspace, HyperFramesBackend()._runtime_root()
                )

    def test_object_glow_is_pending_without_a_matte_during_read_only_compile(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = hyperframes_table(video)
            table["effects"] = [{
                "effect_id": "OBJECT_SELECTION_GLOW@1",
                "range": [0, 24],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]},
                },
            }]
            table["subtitles"] = []
            plan = to_hyperframes_plan(
                table, video, workspace, HyperFramesBackend()._runtime_root()
            )
            self.assertEqual(plan["effects"][0]["adapter"], "matte_glow")
            self.assertEqual(plan["effects"][0]["params"]["matte_resource_status"], "pending")
            self.assertFalse((workspace / ".gqai-resources").exists())

    def test_object_glow_copies_frame_complete_matte_and_declares_pipeline(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            artifact = matte_artifact(workspace, video)
            table = hyperframes_table(video)
            table["effects"] = [{
                "effect_id": "OBJECT_SELECTION_GLOW@1",
                "range": [0, 24],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]},
                    "matte_artifact_uri": artifact.relative_to(workspace).as_posix(),
                    "background_mode": "transparent",
                    "color": "#66e7ff", "rim_width_px": 4,
                    "glow_radius_px": 12, "glow_strength": 1.5,
                },
            }]
            table["subtitles"] = []
            backend = HyperFramesBackend()
            runtime_root = backend._runtime_root()
            plan = to_hyperframes_plan(table, video, workspace, runtime_root)
            self.assertEqual(plan["effects"][0]["params"]["matte_resource_status"], "ready")
            self.assertEqual(plan["effects"][0]["params"]["background_mode"], "transparent")
            project_dir = workspace / "project"
            with patch(
                "gqai_core.backends.hyperframes.project._video_audio_attribute",
                return_value="muted",
            ):
                build_project(plan, project_dir, workspace, runtime_root, backend._cli(runtime_root))
            copied = project_dir / "assets" / "matte-1"
            self.assertTrue((copied / "matte.json").is_file())
            self.assertEqual(len(list((copied / "masks").glob("*.png"))), 24)
            runtime_js = (project_dir / "gqai-runtime.js").read_text(encoding="utf-8")
            index_html = (project_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("Mask dilation -> outer contour -> Gaussian blur -> tint -> composite", runtime_js)
            self.assertIn("initObjectSelectionGlow", runtime_js)
            self.assertIn('globalCompositeOperation = "destination-in"', runtime_js)
            self.assertIn("background: transparent", index_html)
            self.assertIn('style="opacity: 0"', index_html)

    def test_catalog_query_rejects_unbounded_inputs(self):
        with self.assertRaises(InvalidCatalogQueryError):
            query_catalog(item_type="template")
        with self.assertRaises(InvalidCatalogQueryError):
            query_catalog(limit=101)

    def test_mimotype_rejects_unknown_animation(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = hyperframes_table(video)
            effect = next(
                item for item in table["effects"]
                if item["effect_id"] == "MIMOTYPE_TEXT@1"
            )
            effect["params"]["animation"] = "not-real"
            with self.assertRaises(CapabilityMissingError):
                to_hyperframes_plan(
                    table,
                    video,
                    workspace,
                    HyperFramesBackend()._runtime_root(),
                )

    def test_typography_sources_keep_catalog_first(self):
        fake_catalog = {
            "status": "ok",
            "results": [{
                "name": "caption-block",
                "type": "block",
                "title": "Caption Block",
                "description": "Caption typography",
            }],
            "diagnostics": {},
        }
        with patch(
            "gqai_core.backends.hyperframes.typography.query_catalog",
            return_value=fake_catalog,
        ):
            result = typography_sources(limit=2)
        self.assertEqual(
            [source["source"] for source in result["sources"]],
            ["hyperframes_catalog", "mimotype"],
        )
        self.assertEqual(
            result["sources"][0]["results"][0]["effect_id"],
            "HYPERFRAMES_CATALOG@1",
        )
        self.assertEqual(
            result["sources"][1]["results"][0]["effect_id"],
            "MIMOTYPE_TEXT@1",
        )

    def test_typography_sources_fall_back_when_catalog_is_unavailable(self):
        with patch(
            "gqai_core.backends.hyperframes.typography.query_catalog",
            side_effect=RenderFailedError("catalog offline", phase="catalog"),
        ):
            result = typography_sources(limit=1)
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["sources"][0]["count"], 0)
        self.assertEqual(result["sources"][1]["count"], 1)
        self.assertEqual(
            result["sources"][1]["results"][0]["effect_id"],
            "MIMOTYPE_TEXT@1",
        )

    def test_sfx_is_rejected_instead_of_silently_dropped(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = hyperframes_table(video)
            table["audio"]["sfx_events"] = [{
                "trigger_frame": 4,
                "duration_frames": 4,
                "volume": 0.8,
            }]
            with self.assertRaises(CapabilityMissingError):
                to_hyperframes_plan(
                    table,
                    video,
                    workspace,
                    HyperFramesBackend()._runtime_root(),
                )

    def test_reference_scenes_are_exactly_five_seconds_without_audio(self):
        listing = reference_scenes()
        self.assertEqual(len(listing["presets"]), 3)
        self.assertIn("font_asset_uri", listing["optional_assets"])
        self.assertEqual(
            reference_scenes("solid-lip-gloss")["effect"]["params"]["animation"],
            "snow-drift",
        )
        self.assertEqual(
            listing["presets"][0]["reference"]["text_animation"],
            "冰雪飘动",
        )
        for index, preset in enumerate(listing["presets"]):
            built = reference_scenes(
                preset["name"], start_frame=index * 150, fps=30
            )
            effect = built["effect"]
            self.assertEqual(effect["range"][1] - effect["range"][0], 150)
            self.assertNotIn("audio_cue", effect["params"])
            self.assertNotIn("audio_delay_seconds", effect["params"])

    def test_reference_scene_accepts_a_workspace_font(self):
        built = reference_scenes(
            "solid-lip-gloss", fps=30, font_asset_uri="assets/new-youth.woff2"
        )
        self.assertEqual(
            built["effect"]["params"]["font_asset_uri"],
            "assets/new-youth.woff2",
        )

    def test_reference_scene_adapter_rejects_non_five_second_range(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            video.write_bytes(b"media-placeholder")
            table = hyperframes_table(video)
            table["project"]["duration_frames"] = 120
            table["effects"] = [{
                "effect_id": "GQAI_REFERENCE_SCENE@1",
                "range": [0, 59],
                "params": {"preset": "solid-lip-gloss"},
            }]
            table["subtitles"] = []
            with self.assertRaises(CapabilityMissingError):
                to_hyperframes_plan(
                    table,
                    video,
                    workspace,
                    HyperFramesBackend()._runtime_root(),
                )

    @unittest.skipUnless(
        os.environ.get("GQAI_RUN_HYPERFRAMES_INTEGRATION") == "1",
        "set GQAI_RUN_HYPERFRAMES_INTEGRATION=1 for the real render smoke test",
    )
    def test_real_catalog_and_render_smoke(self):
        sources = typography_sources(limit=1)
        self.assertEqual(sources["status"], "ok")
        self.assertEqual(sources["sources"][0]["source"], "hyperframes_catalog")
        self.assertEqual(sources["sources"][0]["count"], 1)
        self.assertEqual(sources["sources"][1]["source"], "mimotype")
        self.assertEqual(sources["sources"][1]["count"], 1)

        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            generated = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=12",
                    "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(video),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)
            table_path = workspace / "execution.json"
            atomic_write_json(
                table_path, hyperframes_table(video, include_catalog=True)
            )
            output = workspace / "output.mp4"
            service = ExecutionService(BackendRegistry([HyperFramesBackend()]))
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(workspace)}):
                preflight = service.preflight(
                    table_path, video, output, backend="hyperframes"
                )
                self.assertEqual(preflight["status"], "ready")
                try:
                    report = service.execute(
                        table_path, video, output, backend="hyperframes"
                    )
                except RenderFailedError as exc:
                    log_path = Path(exc.details["artifacts_directory"]) / "renderer.log"
                    self.fail(log_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "completed")
            self.assertGreater(output.stat().st_size, 0)
            probed = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(probed.returncode, 0, probed.stderr)
            self.assertAlmostEqual(float(probed.stdout.strip()), 2.0, delta=0.15)

    @unittest.skipUnless(
        os.environ.get("GQAI_RUN_HYPERFRAMES_INTEGRATION") == "1",
        "set GQAI_RUN_HYPERFRAMES_INTEGRATION=1 for the real scene render",
    )
    def test_three_reference_scenes_render_five_seconds_each(self):
        with tempfile.TemporaryDirectory() as directory:
            workspace = Path(directory)
            video = workspace / "base.mp4"
            generated = subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=240x426:rate=6",
                    "-t", "15", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    str(video),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(generated.returncode, 0, generated.stderr)
            effects = [
                reference_scenes(name, start_frame=index * 30, fps=6)["effect"]
                for index, name in enumerate(
                    ("solid-lip-gloss", "autumn-milk-tea", "diet-cutout")
                )
            ]
            table = {
                "schema": "gqai-execution-table-1.0",
                "project": {
                    "width": 240,
                    "height": 426,
                    "fps": 6,
                    "duration_frames": 90,
                    "frame_contract": "zero-based half-open [start, end)",
                },
                "assets": {
                    "base_video": {"uri": video.name, "sha256": sha256(video)},
                },
                "effects": effects,
                "subtitles": [],
                "audio": {"sfx_events": []},
            }
            table_path = workspace / "three-scenes.json"
            atomic_write_json(table_path, table)
            output = workspace / "three-scenes.mp4"
            service = ExecutionService(BackendRegistry([HyperFramesBackend()]))
            with patch.dict(os.environ, {"GQAI_WORKSPACE_ROOT": str(workspace)}):
                try:
                    report = service.execute(
                        table_path, video, output, backend="hyperframes"
                    )
                except RenderFailedError as exc:
                    log_path = Path(exc.details["artifacts_directory"]) / "renderer.log"
                    self.fail(log_path.read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "completed")
            probed = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(output),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(probed.returncode, 0, probed.stderr)
            self.assertAlmostEqual(float(probed.stdout.strip()), 15.0, delta=0.2)
            artifact_setting = os.environ.get("GQAI_KEEP_HYPERFRAMES_ARTIFACTS", "").strip()
            if artifact_setting:
                artifact_dir = Path(artifact_setting).resolve()
                artifact_dir.mkdir(parents=True, exist_ok=False)
                shutil.copy2(output, artifact_dir / "three-scenes.mp4")
                for index, timestamp in enumerate((2.5, 7.5, 12.5), start=1):
                    captured = subprocess.run(
                        [
                            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                            "-ss", str(timestamp), "-i", str(output), "-frames:v", "1",
                            str(artifact_dir / f"scene-{index}.png"),
                        ],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(captured.returncode, 0, captured.stderr)


if __name__ == "__main__":
    unittest.main()
