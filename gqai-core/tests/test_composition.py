from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from gqai_core.composition_cli import validate_request
from gqai_core.composition_contract import composition_source_requirements, validate_composition
from gqai_core.contracts import sha256
from gqai_core.errors import ContractError
from gqai_core.resources import MatteResourceProvider
from gqai_core.backends.hyperframes.adapter import to_hyperframes_plan
from gqai_core.backends.hyperframes.backend import HyperFramesBackend
from test_hyperframes_backend import hyperframes_table, matte_artifact

ROOT = Path(__file__).resolve().parents[1]


class CompositionTests(unittest.TestCase):
    def setUp(self):
        self.request = json.loads((ROOT / "examples/three-effects-15s.json").read_text(encoding="utf-8"))

    def test_real_request_has_three_five_second_segments_and_two_matte_consumers(self):
        table = validate_request(self.request)
        self.assertEqual([e["range"] for e in table["effects"]], [[0, 150], [150, 300], [300, 450]])
        requests = MatteResourceProvider._requests(table)
        self.assertEqual([index for index, _, _ in requests], [0, 2])
        self.assertEqual(table["project"]["duration_frames"], 450)

    def test_rejects_unexecutable_or_ambiguous_keyframes(self):
        params = self.request["effects"][0]["params"]
        for points in (
            [{"frame": 10, "value": 0}],
            [{"frame": 0, "value": 0}, {"frame": 0, "value": 1}],
            [{"frame": 0, "value": 0}, {"frame": 151, "value": 1}],
            [{"frame": 0, "value": float("nan")}],
            [{"frame": 0, "value": 0, "ease": "unknown"}],
        ):
            changed = deepcopy(params)
            changed["layers"][1]["keyframes"]["x"] = points
            with self.subTest(points=points), self.assertRaises(ContractError):
                validate_composition(changed, 150)

    def test_rejects_duplicate_layer_ids_and_missing_person_target(self):
        params = deepcopy(self.request["effects"][0]["params"])
        params["layers"][1]["id"] = params["layers"][0]["id"]
        with self.assertRaises(ContractError):
            validate_composition(params, 150)

        params = deepcopy(self.request["effects"][2]["params"])
        del params["target"]
        with self.assertRaises(ContractError):
            validate_composition(params, 150)

    def test_axis_scaling_and_local_clip_are_validated(self):
        params = {"layers": [{"id": "fold", "type": "group",
                              "clip_rect": [0.2, 0.3, 0.6, 0.2],
                              "keyframes": {"scale_x": [{"frame": 0, "value": 0.01},
                                                         {"frame": 12, "value": 1}]},
                              "children": [{"id": "word", "type": "text", "text": "折叠"}]}]}
        self.assertEqual(validate_composition(params, 90)["layers"][0]["clip_rect"],
                         [0.2, 0.3, 0.6, 0.2])
        for field, value in (("scale_x", 0), ("scale_y", float("nan")),
                             ("clip_rect", [0, 0, 0, 1]), ("clip_rect", [0, 0, 1])):
            bad = deepcopy(params)
            bad["layers"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ContractError):
                validate_composition(bad, 90)

    def test_accepts_declared_secondary_source_and_rejects_unknown_or_overlapping(self):
        request = deepcopy(self.request)
        request["assets"] = {"material_video": {"uri": "material.mp4", "start_seconds": 1.5}}
        request["effects"][1]["params"]["layers"][0]["source"] = "other_video"
        with self.assertRaises(ContractError):
            validate_request(request)
        request["effects"][1]["params"]["layers"][0].update(
            source="material_video", source_mode="effect", source_start_frame=12)
        table = validate_request(request)
        self.assertIn("material_video", table["assets"])
        self.assertEqual(
            table["effects"][1]["params"]["layers"][0]["source"], "material_video")
        request["effects"][2]["params"]["layers"][2]["children"][0]["source"] = "material_video"
        with self.assertRaises(ContractError):
            validate_request(request)
        request = deepcopy(self.request)
        request["effects"][1]["range"][0] = 149
        with self.assertRaises(ContractError):
            validate_request(request)

    def test_pipeline_layer_validates_assets_and_preserves_caller_input(self):
        params = {"layers": [{"id": "graded", "type": "pipeline", "pipeline": {
            "nodes": [{"id": "frame", "op": "source", "source": "material_video"}],
            "output": "frame",
        }}]}
        original = deepcopy(params)
        result = validate_composition(params, 30, available_sources={"base_video", "material_video"})
        self.assertEqual(result["layers"][0]["pipeline"]["output"], "frame")
        self.assertEqual(params, original)
        with self.assertRaises(ContractError):
            validate_composition(params, 30, available_sources={"base_video"})
        for pipeline in (None, {"nodes": [], "output": "frame"},
                         {"nodes": [{"id": "frame", "op": "source", "source": "base_video"}], "output": "missing"},
                         {"nodes": [{"id": "frame", "op": "execute", "code": "alert(1)"}], "output": "frame"}):
            bad = deepcopy(params)
            bad["layers"][0]["pipeline"] = pipeline
            with self.subTest(pipeline=pipeline), self.assertRaises(ContractError):
                validate_composition(bad, 30, available_sources={"base_video"})

    def test_layer_color_animation_and_static_blend_are_validated(self):
        params = {"layers": [{"id": "image", "type": "video", "saturation": 0,
                              "contrast": 1.2, "blend_mode": "soft-light",
                              "keyframes": {"saturation": [{"frame": 0, "value": 0},
                                                            {"frame": 30, "value": 1}],
                                            "contrast": [{"frame": 0, "value": 1},
                                                         {"frame": 30, "value": 2}]}}]}
        self.assertEqual(validate_composition(params, 30)["layers"][0]["blend_mode"], "soft-light")
        for field, value in (("saturation", -1), ("saturation", 4.1), ("contrast", float("inf")),
                             ("contrast", True), ("blend_mode", "destination-in"), ("blend_mode", [])):
            bad = deepcopy(params)
            bad["layers"][0][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ContractError):
                validate_composition(bad, 30)
        bad = deepcopy(params)
        bad["layers"][0]["keyframes"]["blend_mode"] = [{"frame": 0, "value": "screen"}]
        with self.assertRaises(ContractError):
            validate_composition(bad, 30)

    def test_nested_pipeline_sources_join_video_frame_requirements(self):
        effects = [{"effect_id": "LAYER_COMPOSITION@1", "range": [50, 80], "params": {
            "layers": [{"id": "plain", "type": "video", "source": "material_video",
                        "source_start_frame": 10},
                       {"id": "group", "type": "group", "children": [
                           {"id": "composite", "type": "pipeline", "pipeline": {
                               "nodes": [
                                   {"id": "base", "op": "source", "source": "base_video", "source_start_frame": 2},
                                   {"id": "local", "op": "source", "source": "material_video", "source_start_frame": 5},
                                   {"id": "project", "op": "source", "source": "other_video",
                                    "source_mode": "project", "source_start_frame": 3},
                               ], "output": "base",
                           }},
                       ]}],
        }}]
        self.assertEqual(composition_source_requirements(effects), {
            "base_video": 82, "material_video": 40, "other_video": 83,
        })

    def test_normal_execution_adapter_resolves_real_matte_contract(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            video.write_bytes(b"adapter-unit-test-video-identity")
            manifest = matte_artifact(root, video)
            table = hyperframes_table(video)
            table["effects"] = [{
                "effect_id": "LAYER_COMPOSITION@1", "range": [0, 24],
                "params": {
                    "target": {"type": "first_frame_bbox", "bbox_norm": [0.2, 0.1, 0.4, 0.7]},
                    "matte_artifact_uri": manifest.relative_to(root).as_posix(),
                    "layers": [{"id": "person", "type": "person"}],
                },
            }]
            plan = to_hyperframes_plan(table, video, root, HyperFramesBackend._runtime_root())
            effect = plan["effects"][0]
            self.assertEqual(effect["adapter"], "composition")
            self.assertEqual(effect["params"]["matte_resource_status"], "ready")
            self.assertEqual(effect["params"]["layers"], [{"id": "person", "type": "person"}])
            self.assertEqual(len(effect["params"]["matte_artifact_sha256"]), 64)

    def test_adapter_binds_secondary_video_by_hash(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video = root / "base.mp4"
            material = root / "material.mp4"
            video.write_bytes(b"base-video")
            material.write_bytes(b"material-video")
            table = hyperframes_table(video)
            table["assets"]["material_video"] = {
                "uri": material.name,
                "sha256": sha256(material),
            }
            table["effects"] = [{
                "effect_id": "LAYER_COMPOSITION@1", "range": [0, 24],
                "params": {"layers": [{"id": "material", "type": "video",
                                          "source": "material_video", "source_mode": "effect"}]},
            }]
            plan = to_hyperframes_plan(table, video, root, HyperFramesBackend._runtime_root())
            self.assertEqual(plan["assets"]["material_video"]["uri"], "material.mp4")
            self.assertEqual(plan["effects"][0]["params"]["layers"][0]["source"], "material_video")
    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_keyframe_random_seek_and_nested_transform_state(self):
        runtime = ROOT / "src/gqai_core/backends/hyperframes/runtime/composition.js"
        script = '''
          await import(process.argv[1]);
          const { sample, state } = globalThis.GQAIComposition;
          const points = [{frame: 0, value: 0}, {frame: 30, value: 1, ease: "smooth"}];
          const values = [30, 0, 15, 0].map(f => sample(points, f, 99));
          if (JSON.stringify(values) !== "[1,0,0.5,0]") throw new Error(JSON.stringify(values));
          const held = [{frame: 0, value: 2}, {frame: 30, value: 8, ease: "hold"}];
          if (sample(held, 29, 0) !== 2 || sample(held, 30, 0) !== 8) throw new Error("hold boundary");
          const s = state({x: 0.2, keyframes: {scale: [{frame: 0, value: 1}, {frame: 30, value: 0.5}]}}, 15);
          if (s.x !== 0.2 || s.scale !== 0.75 || s.opacity !== 1) throw new Error("transform state");
          const axes = state({scale_y: 0.6, keyframes: {scale_x: [{frame: 0, value: 0.1}, {frame: 12, value: 1}]}}, 6);
          if (Math.abs(axes.scale_x - 0.55) > 1e-9 || axes.scale_y !== 0.6 || axes.scale !== 1) throw new Error("axis scaling state");
          const color = state({keyframes: {saturation: [{frame: 0, value: 0}, {frame: 30, value: 2}]}}, 15);
          if (color.saturation !== 1 || color.contrast !== 1) throw new Error("color animation state");
        '''
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, runtime.as_uri()], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_pipeline_layer_uses_source_clock_and_retains_canvas_compositing(self):
        runtime = ROOT / "src/gqai_core/backends/hyperframes/runtime/composition.js"
        script = r'''
          const draws = [], sourceUrls = [], renders = [];
          let releases = 0, pipelineBusy = false;
          let active;
          function surface() {
            const stack = [];
            const ctx = {globalAlpha: 1, globalCompositeOperation: "source-over", filter: "none",
              save() { stack.push([this.globalAlpha, this.globalCompositeOperation, this.filter]); },
              restore() { [this.globalAlpha, this.globalCompositeOperation, this.filter] = stack.pop(); },
              translate() {}, rotate() {}, scale() {}, beginPath() {}, rect() {}, roundRect() {}, clip() {},
              clearRect() {}, fillRect() {},
              drawImage(image) { draws.push({image, blend: this.globalCompositeOperation,
                                             filter: this.filter, alpha: this.globalAlpha}); }};
            return {style: {}, dataset: {}, getContext: () => ctx};
          }
          globalThis.document = {baseURI: "https://render.test/", fonts: {ready: Promise.resolve()},
            createElement: () => surface(), getElementById: () => ({appendChild(canvas) {active = canvas;}})};
          const params = {nodes: [{id: "image", op: "source", source: "asset",
                                  source_mode: "effect", source_start_frame: 3}], output: "image"};
          globalThis.GQAIImagePipeline = {async create(p, options) {
            if (p !== params || options.width !== 320 || options.duration_frames !== 20) throw new Error("create context");
            const canvas = {};
            return {async render(abs, local) {
              if (pipelineBusy) throw new Error("render overlapped lifecycle operation");
              pipelineBusy = true;
              renders.push([abs, local]); await options.loadSource(p.nodes[0], abs, local);
              pipelineBusy = false; return canvas;
            }, async release() {
              if (pipelineBusy) throw new Error("release overlapped render");
              pipelineBusy = true; await Promise.resolve(); releases++; pipelineBusy = false;
            }, destroy() {}};
          }};
          await import(process.argv[1]);
          const plan = {project: {width: 320, height: 180, fps: 10, duration_frames: 50},
            composition_frames: {asset: {frame_count: 30, template: "asset/frame-{frame}.png"},
                                 photo: {frame_count: 1, static: true, template: "photo/frame-{frame}.png"}},
            effects: [{id: "effect", adapter: "composition", range: [10, 30],
              params: {background: "#000000", layers: [{id: "image", type: "pipeline", pipeline: params,
                opacity: .75, blend_mode: "screen", clip_rect: [0, 0, .5, 1],
                keyframes: {saturation: [{frame: 0, value: 0}, {frame: 20, value: 2}]}},
                {id: "still", type: "video", source: "photo", source_mode: "project"}]}}]};
          const seekers = await globalThis.GQAIComposition.initialize(plan, {
            async loadMaskImage(url) {sourceUrls.push(url); return {};}, dilateGrayMask() {throw new Error("unused");}});
          await seekers[0](2); await seekers[0](1); await seekers[0](2);
          if (JSON.stringify(renders) !== "[[20,10],[10,0],[20,10]]") throw new Error(JSON.stringify(renders));
          const movingUrls = sourceUrls.filter(url => url.includes("/asset/"));
          const stillUrls = sourceUrls.filter(url => url.includes("/photo/"));
          if (!movingUrls[0].endsWith("asset/frame-000013.png") || !movingUrls[1].endsWith("asset/frame-000003.png")) throw new Error(JSON.stringify(sourceUrls));
          if (stillUrls.length !== 3 || stillUrls.some(url => !url.endsWith("photo/frame-000000.png"))) throw new Error("static source clock");
          if (draws.length !== 6 || draws.some(item => !item.image) || draws[0].blend !== "screen" || draws[0].alpha !== .75 || !draws[0].filter.includes("saturate(1)")) throw new Error(JSON.stringify(draws));
          if (!draws[2].filter.includes("saturate(0)")) throw new Error("local keyframe state");
          if (active.dataset.sourceFrame !== "20" || active.dataset.localFrame !== "10") throw new Error("frame metadata");
          await Promise.all([seekers[0](0), seekers[0](2)]);
          if (releases !== 1 || renders.length !== 4 || renders[3][0] !== 20) throw new Error("released frame must render again");
          await seekers[0](0); await seekers[0](0);
          if (releases !== 2) throw new Error("only release on active-to-inactive transition");
        '''
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, runtime.as_uri()],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_pipeline_initialization_failure_destroys_previously_created_runners(self):
        runtime = ROOT / "src/gqai_core/backends/hyperframes/runtime/composition.js"
        script = r'''
          let creates = 0, destroys = 0;
          globalThis.document = {baseURI: "https://render.test/", fonts: {ready: Promise.resolve()},
            createElement: () => ({style: {}, dataset: {}, getContext: () => ({})}),
            getElementById: () => ({appendChild() {}})};
          globalThis.GQAIImagePipeline = {async create() {
            if (++creates === 2) throw new Error("deliberate initialization failure");
            return {destroy() {destroys++;}};
          }};
          await import(process.argv[1]);
          const pipeline = {nodes: [{id: "input", op: "source", source: "base_video"}], output: "input"};
          const plan = {project: {width: 64, height: 48, fps: 10, duration_frames: 10}, composition_frames: {},
            effects: [{id: "composition", adapter: "composition", range: [0, 10], params: {
              layers: [{id: "first", type: "pipeline", pipeline}, {id: "second", type: "pipeline", pipeline}]}}]};
          let failure;
          try { await globalThis.GQAIComposition.initialize(plan, {}); } catch (error) {failure = error;}
          if (failure?.message !== "deliberate initialization failure" || destroys !== 1) throw new Error("runner leaked on initialization failure");
        '''
        result = subprocess.run([shutil.which("node"), "--input-type=module", "-e", script, runtime.as_uri()],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
