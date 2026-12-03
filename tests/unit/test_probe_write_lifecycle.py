import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "probes"))

import probe_writes as writes


def scene_signature(*, order="ordered", tree="tree", transforms="transforms", layers="layers"):
    return {
        "total": 2, "kinds": {"GroupNodeType": 1, "SurfaceNodeType": 1}, "duplicate_paths": 0,
        "ordered_tree": order, "tree": tree, "trimmed_samples": 0, "sample_targets": 1,
        "fields": {"transforms": transforms, "layers": layers, "shaders": "shaders", "attributes": "attributes"},
        "cv_samples": {"surface-id": "sample"}, "errors": {},
    }


class ProbeWriteLifecycleTest(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.work = self.root / "work"
        self.work.mkdir()

    def test_p09_copies_the_source_and_separates_pruning_from_reloading(self):
        source = self.root / "real.wire"
        source.write_bytes(b"original")
        copied = self.work / "p09-input-copy.wire"
        calls = []
        fingerprint = scene_signature()

        def call_scene(path, reader, *, work=None):
            calls.append((path, reader, work))
            if reader == "verify_prune_real":
                self.assertEqual(path, copied)
                self.assertEqual(path.read_bytes(), b"original")
                path.write_bytes(b"modified copy")
            if reader == "verify_pruned_scene":
                return fingerprint
            return {"expected": fingerprint, "memory": fingerprint, "stored": fingerprint, "deleted": 1}

        options = SimpleNamespace(real_wire=source, call_scene=call_scene)
        status, _ = writes.check_p09(None, options, self.work)

        self.assertEqual(status, "PASS")
        self.assertEqual(source.read_bytes(), b"original")
        self.assertFalse(copied.exists())
        self.assertEqual(json.loads((self.work / writes.P09_ARTIFACTS).read_text(encoding="utf-8")), {
            writes.SYNTHETIC_PRUNED_WIRE: "PASS", writes.PRUNED_WIRE: "PASS",
        })
        self.assertEqual(calls, [
            (None, "verify_prune_synthetic", self.work),
            (self.work / writes.SYNTHETIC_PRUNED_WIRE, "verify_pruned_scene", None),
            (copied, "verify_prune_real", self.work),
            (self.work / writes.PRUNED_WIRE, "verify_pruned_scene", None),
        ])

    def test_reordering_does_not_hide_an_attribute_or_geometry_change(self):
        first = scene_signature()
        reordered = scene_signature(order="new-order")
        status, message = writes._phase(first, reordered)
        self.assertEqual(status, "WARN")
        self.assertIn("traversal reordered", message)

        changed = scene_signature(order="new-order", layers="different layer")
        changed["cv_samples"] = {"surface-id": "different shape"}
        status, message = writes._phase(first, changed)
        self.assertEqual(status, "FAIL")
        self.assertIn("layers", message)
        self.assertIn("sampled world CVs", message)

    def test_prune_diagnostic_identifies_the_first_changed_phase(self):
        expected = scene_signature()
        memory = scene_signature(transforms="changed transform")
        stored = scene_signature(transforms="changed transform")
        reloaded = scene_signature(transforms="changed transform", layers="changed layer")
        options = SimpleNamespace(call_scene=lambda *args: reloaded)
        artifacts = {}

        status, details = writes._compare_pruned(
            options, self.work, writes.PRUNED_WIRE, {
                "expected": expected, "memory": memory, "stored": stored, "deleted": 1,
            }, artifacts,
        )
        self.assertEqual(status, "FAIL")
        self.assertIn("after delete FAIL", details[1])
        self.assertIn("transforms", details[1])
        self.assertIn("after store PASS", details[2])
        self.assertIn("reload FAIL", details[3])
        self.assertIn("layers", details[3])
        self.assertEqual(artifacts, {writes.PRUNED_WIRE: "FAIL"})

    def test_failed_real_prune_verifies_a_real_subtree_independently(self):
        source = self.root / "model.wire"
        source.write_bytes(b"original")
        checks = []
        expected = scene_signature()

        def call_scene(path, reader, *, work=None):
            checks.append((path, reader))
            if reader == "verify_pruned_scene":
                if path.name == writes.PRUNED_WIRE:
                    return scene_signature(tree="different tree")
                return expected
            if reader == "verify_store_real_subtree":
                self.assertNotEqual(path, source)
                self.assertEqual(path.read_bytes(), b"original")
                return {"expected": expected}
            return {"expected": expected, "memory": expected, "stored": expected, "deleted": 1}

        status, lines = writes.check_p09(None, SimpleNamespace(real_wire=source, call_scene=call_scene), self.work)
        self.assertEqual(status, "FAIL")
        self.assertIn("real subtree fallback PASS", lines[0])
        self.assertEqual(checks[-1], (self.work / writes.REAL_SUBTREE_WIRE, "verify_pruned_scene"))
        self.assertEqual(json.loads((self.work / writes.P09_ARTIFACTS).read_text(encoding="utf-8")), {
            writes.SYNTHETIC_PRUNED_WIRE: "PASS", writes.PRUNED_WIRE: "FAIL", writes.REAL_SUBTREE_WIRE: "PASS",
        })
        self.assertEqual(source.read_bytes(), b"original")

    def test_p10_uses_separate_history_probes_without_a_live_coordinator(self):
        source = self.root / "real.wire"
        calls = []

        def call_scene(path, reader):
            calls.append((path, reader))
            if reader == "verify_history_strip":
                return "PASS", ["History stripped."]
            return {"target_retained": False}

        options = SimpleNamespace(real_wire=source, call_scene=call_scene)
        status, _ = writes.check_p10(None, options, self.work)

        self.assertEqual(status, "PASS")
        self.assertEqual(calls, [
            (source, "verify_history_strip"),
            (source, "verify_history_input_action"),
        ])

    def test_p11_can_retrieve_chinese_path_even_when_saving_it_fails(self):
        calls = []
        active_reader = None

        def store_file(api, path):
            self.assertEqual(active_reader, "verify_write_p11")
            if path.name == "路径探针-store.wire":
                raise RuntimeError("native store failed")
            path.write_bytes(b"synthetic")

        def call_scene(path, reader, *, work=None):
            nonlocal active_reader
            self.assertIsNone(active_reader)
            active_reader = reader
            calls.append((path.name if path is not None else None, reader))
            try:
                if reader == "verify_write_p11":
                    return writes.verify_write_p11(object(), work=work)
                self.assertEqual(path.read_bytes(), b"synthetic")
                return ["ProbePath"]
            finally:
                active_reader = None

        with patch.object(writes, "_sphere"), patch.object(writes, "_store_file", side_effect=store_file):
            options = SimpleNamespace(call_scene=call_scene)
            status, lines = writes.check_p11(None, options, self.work)

        self.assertEqual(status, "FAIL")
        self.assertIn("PASS: Chinese retrieve: verified.", lines)
        self.assertIn("FAIL: Chinese store: RuntimeError: native store failed", lines)
        self.assertEqual(calls, [
            (None, "verify_write_p11"),
            ("p11-reference.wire", "verify_p11"),
            ("probe path-retrieve.wire", "verify_p11"),
            ("verify-store-space.wire", "verify_p11"),
            ("路径探针-retrieve.wire", "verify_p11"),
        ])

    def test_p15_reloads_only_after_the_color_writer_returns(self):
        expected = {name: [list(color), None, []] for name, color in writes._COLORS.items()}
        calls = []

        def store_file(api, path):
            path.write_bytes(b"saved colors")

        def call_scene(path, reader, *, work=None):
            calls.append((path, reader, work))
            if reader == "verify_write_color":
                return writes.verify_write_color(object(), work=work)
            self.assertEqual(path.read_bytes(), b"saved colors")
            return expected

        with patch.object(writes, "_sphere", side_effect=lambda *args: SimpleNamespace()), \
             patch.object(writes, "_store_file", side_effect=store_file), \
             patch.object(writes, "verify_color", return_value=expected):
            status, _ = writes.check_p15(None, SimpleNamespace(call_scene=call_scene), self.work)

        self.assertEqual(status, "PASS")
        self.assertEqual(calls, [
            (None, "verify_write_color", self.work),
            (self.work / writes.COLOR_WIRE, "verify_color", None),
        ])
