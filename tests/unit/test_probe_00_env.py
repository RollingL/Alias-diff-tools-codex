import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest


PROBE = Path(__file__).resolve().parents[2] / "probes" / "probe_00_env.ps1"
POWERSHELL = shutil.which("powershell" if os.name == "nt" else "pwsh")


def write_pe_with_python_import(path, dll_name=b"python312.dll"):
    """Create a synthetic fixture with one standard PE32+ import."""
    pe = bytearray(1024)
    pe[0:2] = b"MZ"
    struct.pack_into("<I", pe, 0x3C, 0x80)
    pe[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", pe, 0x84, 0x8664, 1, 0, 0, 0, 240, 0x2022)
    optional = 0x98
    struct.pack_into("<H", pe, optional, 0x20B)
    struct.pack_into("<I", pe, optional + 60, 0x200)
    struct.pack_into("<III", pe, optional + 108, 16, 0, 0)
    struct.pack_into("<II", pe, optional + 120, 0x1000, 40)
    section = optional + 240
    pe[section : section + 8] = b".rdata\0\0"
    struct.pack_into("<IIII", pe, section + 8, 0x200, 0x1000, 0x200, 0x200)
    struct.pack_into("<IIIII", pe, 0x200, 0x1060, 0, 0, 0x1040, 0x1070)
    pe[0x240 : 0x240 + len(dll_name)] = dll_name
    path.write_bytes(pe)


@unittest.skipUnless(POWERSHELL, "PowerShell is required to execute the probe")
class EnvironmentProbeTest(unittest.TestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory(prefix="alias-m0a-")
        self.addCleanup(temp_dir.cleanup)
        self.work_dir = Path(temp_dir.name)
        self.root = self.work_dir / "Autodesk"
        self.install = self.root / "Alias AutoStudio 2027.1 中文"
        self.install.mkdir(parents=True)
        self.report_path = self.work_dir / "report.txt"

    def run_probe(self):
        options = ["-NoLogo", "-NoProfile", "-NonInteractive"]
        if os.name == "nt":
            options += ["-ExecutionPolicy", "Bypass"]
        result = subprocess.run(
            [POWERSHELL, *options, "-File", str(PROBE), "-SearchRoot", str(self.root),
             "-ReportPath", str(self.report_path)],
            capture_output=True,
            timeout=30,
        )
        self.assertTrue(self.report_path.is_file(), result.stdout + result.stderr)
        report = self.report_path.read_text(encoding="utf-8-sig")
        self.assertLessEqual(len(report.splitlines()), 40)
        return result, report

    def test_detects_imported_cpython_and_lists_support_files(self):
        module = self.install / "alias_api_om.pyd"
        write_pe_with_python_import(module)
        for name in ("python312.dll", "python.exe"):
            (self.install / name).touch()
        api_dir = self.install / "python_api"
        api_dir.mkdir()
        (api_dir / "open_model.py").touch()

        _, report = self.run_probe()
        self.assertIn("Alias installs [1]", report)
        self.assertIn(self.install.name, report)
        self.assertIn("alias_api_om.pyd", report)
        self.assertIn("arch=x64 | ABI=cp312 (PE import: python312.dll)", report)
        self.assertIn("python.exe", report)
        self.assertIn("open_model.py", report)
        self.assertIn("python_api", report)

    def test_reports_missing_openmodel(self):
        _, report = self.run_probe()
        self.assertRegex(report, r"(?im)OpenModel.*(?:\[0\]|\bmissing\b|\bno\b|\bnone\b)")

    def test_flags_conflicting_python_version_evidence(self):
        write_pe_with_python_import(self.install / "alias_api_om.cp311-win_amd64.pyd")
        _, report = self.run_probe()
        self.assertIn("ABI=conflict cp311, cp312", report)

    def test_stable_abi_import_does_not_confirm_python_minor(self):
        write_pe_with_python_import(self.install / "alias_api_om.pyd", b"python3.dll")
        _, report = self.run_probe()
        self.assertIn("ABI=unknown (PE import: python3.dll (stable ABI))", report)

    def test_limits_large_inventories_without_losing_openmodel(self):
        write_pe_with_python_import(self.install / "alias_api_om.pyd")
        for index in range(80):
            (self.install / f"python-support-{index:02}.exe").touch()

        _, report = self.run_probe()
        self.assertIn("alias_api_om.pyd", report)
        self.assertIn("cp312", report)
        self.assertIn("80", report)
        self.assertRegex(report, r"(?i)omitted|truncated|more")

    @unittest.skipUnless(os.name == "nt", "cmd.exe is required for the BAT test")
    def test_bat_uses_windows_powershell_and_saves_report(self):
        write_pe_with_python_import(self.install / "alias_api_om.pyd")
        bundle = self.work_dir / "离线探针 (M0a)"
        bundle.mkdir()
        shutil.copyfile(PROBE, bundle / PROBE.name)
        shutil.copyfile(PROBE.with_suffix(".bat"), bundle / "probe_00_env.bat")

        result = subprocess.run(
            [os.environ["ComSpec"], "/d", "/c", "probe_00_env.bat"],
            cwd=bundle,
            env={**os.environ, "ProgramW6432": str(self.work_dir)},
            input=b"\r\n",
            capture_output=True,
            timeout=30,
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = (bundle / "probe_00_env_report.txt").read_text(encoding="utf-8-sig")
        self.assertIn("cp312", report)
        self.assertRegex(report, r"(?m)^OS: .+\| build=\d+")
        self.assertRegex(report, r"(?m)^RAM: \d+[.,]\d GiB$")
        self.assertLessEqual(len(report.splitlines()), 40)
