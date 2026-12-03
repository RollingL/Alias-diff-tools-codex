from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "probes"))
import amd_probe
import probe_native_sdk
import probe_runtime
import probe_scene


class ProbeProcessTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.config = {"alias_dir": None, "real_wire": str(self.root / "source.wire")}

    def run_check(self, check):
        request = self.root / f"{check}.json"
        amd_probe._json_write(request, {
            "kind": "check", "check": check, "config": self.config,
            "work": str(self.root), "requests": str(self.root),
            "deadline": time.time() + 15,
        })
        amd_probe._worker(request)
        return amd_probe._json_read(request.with_suffix(".result.json"))

    def test_traversal_coordinator_leaves_the_license_to_sequential_workers(self):
        signature = {"node_count": 1, "keys_sha256": "1" * 64}
        with (
            patch.object(probe_runtime, "load_api", side_effect=AssertionError("coordinator acquired Alias")) as load,
            patch.object(amd_probe, "_run_job", return_value={"value": signature}) as jobs,
        ):
            outcome = self.run_check("P07")
        self.assertEqual(outcome["status"], "PASS")
        self.assertIn("111111111111/111111111111", outcome["lines"][0])
        load.assert_not_called()
        self.assertEqual(
            [(call.args[1]["kind"], call.args[1]["reader"], call.args[1]["mode"]) for call in jobs.call_args_list],
            [("scene", "signature", "keys"), ("scene", "signature", "keys")],
        )

    def test_symmetry_uses_separate_synthetic_and_real_workers(self):
        synthetic = {"off": [1, 1, 0], "on": [1, 2, 1]}
        with (
            patch.object(probe_runtime, "load_api", side_effect=AssertionError("coordinator acquired Alias")),
            patch.object(amd_probe, "_run_job", side_effect=[
                {"value": synthetic}, {"value": [1, 2, 1, 0, 0]},
            ]) as jobs,
        ):
            outcome = self.run_check("P14")
        self.assertEqual(outcome["status"], "PASS")
        self.assertEqual(
            [(call.args[1]["reader"], call.args[1]["wire"]) for call in jobs.call_args_list],
            [("verify_layer_symmetry", None), ("symmetry_signature", self.config["real_wire"])],
        )

    def test_one_scene_checks_still_initialize_alias(self):
        fake_api = object()
        with (
            patch.object(probe_runtime, "load_api", return_value=fake_api),
            patch.object(probe_runtime, "initialize") as initialize,
            patch.object(probe_scene, "check_p04", return_value=("PASS", [])) as check,
        ):
            outcome = self.run_check("P04")
        self.assertEqual(outcome["status"], "PASS")
        initialize.assert_called_once()
        self.assertIs(check.call_args.args[0], fake_api)

    def test_native_sdk_worker_does_not_initialize_the_python_api(self):
        with (
            patch.object(probe_runtime, "load_api", side_effect=AssertionError("P16 acquired the Python API")),
            patch.object(probe_native_sdk, "check_p16", return_value=("WARN", ["result"])) as native,
        ):
            outcome = self.run_check("P16")
        self.assertEqual(outcome, {"status": "WARN", "lines": ["result"]})
        self.assertEqual(native.call_args.args[0].real_wire, Path(self.config["real_wire"]))

    def test_native_trim_result_requires_complete_curve_reads_in_the_sample(self):
        for code, response, expected in (
            (0, "P16_COUNTS 11 2 2 2 5 5 0\n", "PASS"),
            (0, "P16_COUNTS 11 2 2 2 5 4 0\n", "WARN"),
            (4, "P16_STAGE initialize 10\n", "WARN"),
            (1, "P16_COUNTS 11 2 2 2 5 5 0\n", "WARN"),
        ):
            with self.subTest(code=code, response=response):
                self.assertEqual(probe_native_sdk._runtime_outcome(code, response)[0], expected)

    def test_subdiv_coordinator_store_and_reload_are_isolated(self):
        Path(self.config["real_wire"]).write_bytes(b"original")
        signature = {
            "core": {"cage face topology": "original"}, "kinds": {"SubdivNode": 1},
            "vertices": 8, "faces": 6, "creases": 3, "limit_gap": "unavailable",
        }
        with (
            patch.object(probe_runtime, "load_api", side_effect=AssertionError("coordinator acquired Alias")),
            patch.object(amd_probe, "_run_job", side_effect=[
                {"value": {"expected": signature, "depth": 2}},
                {"value": {**signature, "core": {"cage face topology": "changed"}}},
            ]) as jobs,
        ):
            outcome = self.run_check("P18")
        self.assertEqual(outcome["status"], "FAIL")
        self.assertIn("cage face topology", outcome["lines"][0])
        stored, reloaded = [call.args[1] for call in jobs.call_args_list]
        self.assertEqual(stored["reader"], "subdiv_store_real")
        self.assertFalse(Path(stored["wire"]).exists())
        self.assertEqual(reloaded["reader"], "subdiv_read_reopened")
        self.assertEqual(Path(reloaded["wire"]).name, "p18-real-subdiv.wire")

    def test_scene_worker_retries_only_license_rejection(self):
        with (
            patch.object(amd_probe, "_run_job", side_effect=[
                {"error": "license in use", "license_rejected": True}, {"value": "read"},
            ]) as jobs,
            patch.object(amd_probe.time, "sleep") as delay,
        ):
            result = amd_probe._scene_job(self.config, self.root, time.time() + 15, None, "signature")
        self.assertEqual(result, "read")
        self.assertEqual(jobs.call_count, 2)
        delay.assert_called_once_with(1)
        with patch.object(amd_probe, "_run_job", return_value={"error": "native store failed"}) as jobs:
            with self.assertRaisesRegex(RuntimeError, "native store failed"):
                amd_probe._scene_job(self.config, self.root, time.time() + 15, None, "signature")
        jobs.assert_called_once()
