from pathlib import Path
import sys
import tempfile
import unittest


PROBES = Path(__file__).resolve().parents[2] / "probes"
sys.path.insert(0, str(PROBES))
from amd_probe import _atomic_write, _json_write, _manual_vred, _redact, _report, _stage_wire, main
from probe_report import MAX_BYTES, MAX_LINES, pages


def record(checks, manual=None):
    return {
        "run_id": "TEST", "version": "M0b-test", "commit": "local", "built": "today",
        "config": "test", "runtime": "CPython 3.13 x64", "os": "Windows",
        "ram": "127 GiB", "checks": checks, "manual": manual or [],
    }


class ProbeReportTest(unittest.TestCase):
    def test_large_utf8_report_keeps_summaries_and_paginates_details(self):
        checks = [
            {"id": f"P{index:02}", "status": "WARN", "lines": ["summary"] + [
                f"细分曲面 {index}.{detail}: " + "安装路径 " * 80
                for detail in range(20)
            ]}
            for index in range(1, 16)
        ]
        rendered = pages(record(checks, ["VRED check"]))
        self.assertGreater(len(rendered), 2)
        text = rendered[0].decode("utf-8")
        for index in range(1, 16):
            self.assertIn(f"P{index:02} WARN", text)
        self.assertIn("VRED check", text)
        self.assertIn("probe_report_part2.txt", text)
        for page in rendered:
            self.assertLessEqual(len(page), MAX_BYTES)
            self.assertLessEqual(len(page.decode("utf-8").splitlines()), MAX_LINES)
        self.assertIn("15.19", b"\n".join(rendered).decode("utf-8"))
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            _report(out, 1, record(checks, ["VRED check"]))
            self.assertEqual((out / "probe_report_part2.txt").read_bytes(), rendered[1])

    def test_reports_only_nonempty_vred_probe_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / "runs" / "M0b"
            p09, p15 = run / "P09", run / "P15"
            p09.mkdir(parents=True)
            p15.mkdir()
            (p09 / "p09-pruned.wire").write_bytes(b"result")
            (p09 / "p09-real-subtree.wire").write_bytes(b"result")
            _json_write(p09 / "p09-artifacts.json", {
                "p09-pruned.wire": "FAIL", "p09-real-subtree.wire": "PASS",
            })
            (p15 / "p15-diagnostic-colors.wire").touch()
            (p15 / "other.wire").write_bytes(b"unrelated")
            (run / "P18").mkdir()
            (run / "P19").mkdir()
            (run / "P18/p18-real-subdiv.wire").write_bytes(b"subdiv")
            (run / "P19/p19-real-trimmed.wire").write_bytes(b"trimmed")
            manual = _manual_vred(run, {"P09": "FAIL", "P15": "WARN", "P18": "WARN", "P19": "FAIL"})
            self.assertIn(str(Path("runs/M0b/P09/p09-real-subtree.wire")), manual)
            self.assertTrue(any("p18-real-subdiv.wire" in line and "部分" in line for line in manual))
            self.assertTrue(any("Subdiv 外观" in line for line in manual))
            self.assertFalse(any("p19-real-trimmed.wire" in line for line in manual))
            self.assertFalse(any("p09-pruned.wire" in line for line in manual))
            self.assertFalse(any("p15-diagnostic-colors.wire" in line for line in manual))
            self.assertFalse(any("other.wire" in line for line in manual))

    def test_report_replaces_output_without_changing_hardlinked_source(self):
        import os

        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / "original.wire"
            report = Path(temporary) / "probe_report.txt"
            source.write_bytes(b"original")
            os.link(source, report)
            _atomic_write(report, b"summary")
            self.assertEqual(source.read_bytes(), b"original")
            self.assertEqual(report.read_bytes(), b"summary")

    def test_skip_real_checks_without_source_and_render_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            out = Path(temporary)
            self.assertEqual(main(["--out", str(out), "--checks", "P04", "P12"]), 0)
            report = out / "probe_report.txt"
            text = report.read_text(encoding="utf-8")
            self.assertIn("P04 WARN | Skipped", text)
            self.assertIn("P12 WARN", text)
            report.unlink()
            self.assertEqual(main(["--out", str(out), "--part", "1"]), 0)
            self.assertEqual(report.read_text(encoding="utf-8"), text)

    def test_real_path_redacted_from_report(self):
        source = Path("private") / "test.wire"
        self.assertEqual(_redact([f"Error on {source}"], source), ["Error on <real-wire>"])

    def test_unicode_model_is_staged_and_cleaned_after_failure(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary).resolve()
            if not str(work).isascii():
                self.skipTest("ASCII temporary directory is needed for this test")
            source = work / "模型.wire"
            source.write_bytes(b"original")
            with self.assertRaisesRegex(RuntimeError, "native failure"):
                with _stage_wire(source, work) as staged:
                    self.assertTrue(str(staged).isascii())
                    self.assertEqual(staged.read_bytes(), b"original")
                    staged.write_bytes(b"changed")
                    raise RuntimeError("native failure")
            self.assertFalse(staged.exists())
            self.assertEqual(source.read_bytes(), b"original")
