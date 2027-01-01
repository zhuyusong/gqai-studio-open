from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gqai_core.errors import CapabilityMissingError, ContractError
from gqai_core.image_pipeline import (
    compile_pipeline, filter_catalog, pipeline_source_requirements, validate_pipeline,
)


def source(node_id="a", asset="base_video", **extra):
    return {"id": node_id, "op": "source", "source": asset, **extra}


class ImagePipelineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.runtime = Path(self.temporary.name)
        filters = self.runtime / "node_modules/pixi-filters/lib"
        filters.mkdir(parents=True)
        filters.joinpath("index.mjs").write_text("\n".join(
            f"export {{ {name} }} from './{name}.mjs';" for name in (
                "AdjustmentFilter", "PixelateFilter", "CRTFilter", "RGBSplitFilter",
                "HslAdjustmentFilter", "ColorMapFilter", "SimpleLightmapFilter", "TiltShiftAxisFilter",
            )), encoding="utf-8")
        transitions = self.runtime / "node_modules/gl-transitions"
        transitions.mkdir(parents=True)
        transitions.joinpath("gl-transitions.json").write_text(json.dumps([{
            "name": "fade", "glsl": "vec4 transition(vec2 p){return mix(getFromColor(p),getToColor(p),progress);}",
            "paramsTypes": {"strength": "float", "direction": "vec2", "count": "int", "enabled": "bool"},
            "defaultParams": {"strength": 1, "direction": [1, 0], "count": 2, "enabled": True},
            "license": "MIT", "author": "test",
        }]), encoding="utf-8")

    def validate(self, value, duration=30, **kwargs):
        return validate_pipeline(value, duration, runtime_root=self.runtime, **kwargs)

    def test_normalization_does_not_mutate_caller(self):
        pipeline = {"nodes": [source(), {"id": "p", "op": "pixel-reveal", "input": "a"}], "output": "p"}
        before = deepcopy(pipeline)
        result = self.validate(pipeline, available_sources={"base_video"})
        self.assertEqual(pipeline, before)
        self.assertEqual(result["nodes"][0]["source_mode"], "project")
        self.assertEqual(result["nodes"][1]["cell_size"], 8)
        self.assertEqual(result["nodes"][1]["seed"], 1)
        self.assertNotIn("progress", result["nodes"][1])
        self.assertEqual(self.validate(result), result)

    def test_installed_filter_exports_use_acronym_aware_names(self):
        catalog = filter_catalog(self.runtime)
        self.assertEqual(catalog["rgb-split"], "RGBSplitFilter")
        self.assertEqual(catalog["hsl-adjustment"], "HslAdjustmentFilter")
        self.assertIn("crt", catalog)
        self.assertNotIn("color-map", catalog)
        for name in ("color-map", "simple-lightmap", "tilt-shift-axis", "uninstalled"):
            with self.subTest(name=name), self.assertRaises(CapabilityMissingError):
                self.validate({"nodes": [source(), {"id": "f", "op": "filter", "input": "a", "filter": name}], "output": "f"})
        with self.assertRaises(CapabilityMissingError):
            filter_catalog(self.runtime / "missing")

    def test_filter_vector_and_scalar_keyframes(self):
        result = self.validate({"nodes": [source(), {"id": "f", "op": "filter", "input": "a",
            "filter": "rgb-split", "options": {"red": [2, 1], "enabled": False},
            "keyframes": {"red": [{"frame": 0, "value": [0, 0]},
                                    {"frame": 30, "value": [8, 4], "ease": "smooth"}]}}], "output": "f"})
        self.assertEqual(result["nodes"][1]["keyframes"]["red"][-1]["value"], [8, 4])

    def test_references_cannot_be_unknown_forward_or_cyclic(self):
        for nodes in (
            [source(), {"id": "f", "op": "filter", "input": "f", "filter": "adjustment"}],
            [{"id": "f", "op": "filter", "input": "a", "filter": "adjustment"}, source()],
            [source(), {"id": "f", "op": "mask", "input": "a", "mask": "unknown"}],
            [source(), source()],
        ):
            with self.subTest(nodes=nodes), self.assertRaises(ContractError):
                self.validate({"nodes": nodes, "output": nodes[-1]["id"]})

    def test_strict_fields_and_json_parameters(self):
        good = {"nodes": [source(), {"id": "f", "op": "filter", "input": "a", "filter": "adjustment"}], "output": "f"}
        for value in (float("nan"), float("inf"), 10 ** 1000, "fetch('remote')", None, {"constructor": 1}):
            bad = deepcopy(good)
            bad["nodes"][1]["options"] = {"saturation": value}
            with self.subTest(value=repr(value)[:50]), self.assertRaises(ContractError):
                self.validate(bad)
        for field in ("code", "glsl", "transition", "extra"):
            bad = deepcopy(good)
            bad["nodes"][1][field] = {}
            with self.subTest(field=field), self.assertRaises(ContractError):
                self.validate(bad)
        good["extra"] = True
        with self.assertRaises(ContractError):
            self.validate(good)

    def test_frame_requirements_preserve_absolute_and_local_offsets(self):
        pipeline = self.validate({"nodes": [
            source("a", "base_video", source_start_frame=7),
            source("b", "clip", source_start_frame=11),
            source("c", "clip", source_mode="project", source_start_frame=2),
            source("d", "mask", source_mode="effect", source_start_frame=3),
        ], "output": "c"}, available_sources={"base_video", "clip", "mask"})
        self.assertEqual(pipeline_source_requirements(pipeline, 100, 160),
                         {"base_video": 167, "clip": 162, "mask": 63})

    def test_invalid_source_and_source_clock(self):
        for extra in ({"source_mode": "loop"}, {"source_mode": []},
                      {"source_start_frame": -1}, {"source_start_frame": True},
                      {"source_start_frame": 0.5}):
            with self.subTest(extra=extra), self.assertRaises(ContractError):
                self.validate({"nodes": [source(**extra)], "output": "a"})
        with self.assertRaises(ContractError):
            self.validate({"nodes": [source(asset="undeclared")], "output": "a"}, available_sources={"base_video"})

    def test_keyframe_shape_order_ranges_and_easing(self):
        cases = (
            [{"frame": 1, "value": 0}],
            [{"frame": 0, "value": 0}, {"frame": 0, "value": 1}],
            [{"frame": 0, "value": 0}, {"frame": 31, "value": 1}],
            [{"frame": 0, "value": float("nan")}],
            [{"frame": 0, "value": 2}],
            [{"frame": 0, "value": True}],
            [{"frame": 0, "value": 0, "ease": []}],
            [{"frame": 0, "value": 0, "extra": True}],
            [{"frame": 0, "value": 0}, {"frame": 3, "value": [1]}],
        )
        for points in cases:
            with self.subTest(points=points), self.assertRaises(ContractError):
                self.validate({"nodes": [source(), {"id": "p", "op": "pixel-reveal", "input": "a",
                    "keyframes": {"progress": points}}], "output": "p"})

    def test_mask_blend_and_solid_validation(self):
        pipeline = {"nodes": [source(), {"id": "s", "op": "solid", "color": [1, 0.5, 0, 1]},
            {"id": "m", "op": "mask", "input": "a", "mask": "s", "channel": "alpha", "invert": True},
            {"id": "b", "op": "blend", "base": "a", "overlay": "m", "mode": "soft-light",
             "keyframes": {"opacity": [{"frame": 0, "value": 0}, {"frame": 29, "value": 1}]}}], "output": "b"}
        self.assertEqual(self.validate(pipeline)["nodes"][-1]["opacity"], 1)
        for index, key, value in ((1, "color", [255, 0, 0, 1]), (2, "channel", []),
                                  (2, "invert", 1), (3, "mode", []), (3, "opacity", 2)):
            bad = deepcopy(pipeline)
            bad["nodes"][index][key] = value
            with self.subTest(key=key, value=value), self.assertRaises(ContractError):
                self.validate(bad)

    def test_transition_compilation_binds_catalog_code_without_mutation(self):
        pipeline = self.validate({"nodes": [source(), source("b", "clip"),
            {"id": "t", "op": "transition", "from": "a", "to": "b", "name": "FADE",
             "params": {"direction": [-1, 0]},
             "keyframes": {"progress": [{"frame": 0, "value": 0}, {"frame": 30, "value": 1}]}}], "output": "t"})
        compiled = compile_pipeline(pipeline, self.runtime)
        self.assertNotIn("transition", pipeline["nodes"][-1])
        self.assertEqual(compiled["nodes"][-1]["transition"]["name"], "fade")
        self.assertEqual(compiled["nodes"][-1]["transition"]["params_types"]["direction"], "vec2")
        with self.assertRaises(ContractError):
            self.validate(compiled)

    def test_transition_catalog_types_and_unknown_parameters(self):
        for values in ({"unknown": 1}, {"direction": [1]}, {"count": 1.2}, {"enabled": 1}):
            with self.subTest(values=values), self.assertRaises(ContractError):
                self.validate({"nodes": [source(), source("b", "clip"), {"id": "t", "op": "transition",
                    "from": "a", "to": "b", "name": "fade", "params": values}], "output": "t"})
        with self.assertRaises(CapabilityMissingError):
            self.validate({"nodes": [source(), source("b", "clip"), {"id": "t", "op": "transition",
                "from": "a", "to": "b", "name": "missing"}], "output": "t"})

    def test_graph_limits_output_and_duration(self):
        for pipeline in ({"nodes": [], "output": "a"},
                         {"nodes": [source()], "output": "missing"},
                         {"nodes": [source(f"a{i}") for i in range(65)], "output": "a0"}):
            with self.subTest(pipeline=pipeline), self.assertRaises(ContractError):
                self.validate(pipeline)
        for duration in (0, -1, True, 2.5):
            with self.subTest(duration=duration), self.assertRaises(ContractError):
                self.validate({"nodes": [source()], "output": "a"}, duration)

    def test_capability_discovery_is_explicit_and_nonfatal_without_runtime(self):
        from gqai_core.backends.hyperframes.backend import HyperFramesBackend
        with patch.object(HyperFramesBackend, "_runtime_root", return_value=self.runtime):
            capability = HyperFramesBackend().capability()["image_pipeline"]
        self.assertEqual(capability["filter_catalog_status"], "available")
        self.assertEqual(capability["filters"]["rgb-split"], "RGBSplitFilter")
        self.assertIn("solid", capability["node_ops"])
        with patch.object(HyperFramesBackend, "_runtime_root", return_value=self.runtime / "missing"):
            capability = HyperFramesBackend().capability()["image_pipeline"]
        self.assertEqual(capability["filter_catalog_status"], "unavailable")
        self.assertEqual(capability["diagnostics"][0]["code"], "CAPABILITY_MISSING")


if __name__ == "__main__":
    unittest.main()
