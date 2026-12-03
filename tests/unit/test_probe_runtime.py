from enum import IntEnum
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from probes import probe_runtime as runtime


class Status(IntEnum):
    Success = 0
    InvalidLicense = 10


def options(root=None, version=None):
    return SimpleNamespace(alias_dir=root, product_key="966S1", product_version=version)


class ProbeRuntimeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.module = self.root / "bin/alias_api_om.pyd"
        self.module.parent.mkdir()
        self.module.touch()
        self.example = self.root / runtime.PYTHON_API_DIR / "examples/open_model.py"
        self.example.parent.mkdir(parents=True)

    def test_install_lookup_scopes_dlls_to_alias(self):
        (self.root / "bin/Python/DLLs").mkdir(parents=True)
        (self.root / "VRED/bin/WIN64").mkdir(parents=True)
        self.assertEqual(runtime.find_alias_root(options(self.root)), self.root.resolve())
        self.assertEqual(
            [path.relative_to(self.root).as_posix() for path in runtime.dll_directories(self.root)],
            ["bin", "bin/Python", "bin/Python/DLLs"],
        )
        with self.assertRaisesRegex(RuntimeError, "--alias-dir"):
            runtime.find_alias_root(options(self.root / "missing"))

    def test_sdk_inventory_uses_install_lib_and_sanitized_linker_basenames(self):
        include = self.root / "ODS/Common/include"
        include.mkdir(parents=True)
        (include / "AlTrimRegion.h").touch()
        lib = self.root / "lib"
        lib.mkdir()
        (lib / "libalias_api.lib").touch()
        (self.module.parent / "libapi_image.lib").touch()
        (self.module.parent / "libalias_api.dll").touch()
        examples = self.root / "ODS/OpenModel/examples/example"
        examples.mkdir(parents=True)
        (examples / "example.vcxproj").write_text(
            r"<AdditionalDependencies>C:\vendor-only\libapi_memory.lib;other.lib</AdditionalDependencies>",
            encoding="utf-8",
        )
        headers, projects = runtime._sdk_inventory(self.root)
        self.assertIn("headers=1/4", headers)
        self.assertIn("documented .lib 1/3", headers)
        self.assertIn("found in bin=libapi_image.lib", headers)
        self.assertIn("API DLL markers=libalias_api.dll", projects)
        self.assertIn("sample .lib=libapi_memory.lib,other.lib", projects)
        self.assertNotIn("vendor-only", projects)

    def test_toolchain_inventory_checks_installed_x64_link_inputs(self):
        program_files, x86 = self.root / "Program Files", self.root / "Program Files (x86)"
        vc = program_files / "Microsoft Visual Studio/2022/BuildTools/VC"
        native = vc / "Tools/MSVC/14.38.33130/bin/Hostx64/x64"
        native.mkdir(parents=True)
        (native / "cl.exe").touch()
        (native / "link.exe").touch()
        setup = vc / "Auxiliary/Build/vcvars64.bat"
        setup.parent.mkdir(parents=True)
        setup.touch()
        kit = x86 / "Windows Kits/10/Lib/10.0.22621.0"
        for filename in ("um/x64/kernel32.lib", "ucrt/x64/ucrt.lib"):
            library = kit / filename
            library.parent.mkdir(parents=True)
            library.touch()
        output = runtime._windows_toolchain_inventory(program_files, x86)
        self.assertIn("VS 2022 x64=14.38.33130", output)
        self.assertIn("Windows SDK x64=10.0.22621.0", output)

    def test_reads_license_example_without_executing_it(self):
        self.example.write_text(
            'raise RuntimeError("Example must not run")\n'
            'KEY = "966S1"\nVERSION: str = "2027.1.0.F"\n'
            'alias_api_om.set_license_information(KEY, product_version=VERSION)\n',
            encoding="utf-8",
        )
        calls = []
        api = SimpleNamespace(
            __file__=self.module,
            AlStatusCode=Status,
            set_license_information=lambda *arguments: calls.append(arguments),
            initialize_universe=lambda: Status.Success,
        )
        self.assertIn("2027.1.0.F", runtime.initialize(api, options())[0])
        runtime.initialize(api, options(version="2027.0.0.F"))
        self.assertEqual(calls, [("966S1", "2027.1.0.F"), ("966S1", "2027.0.0.F")])

    def test_reports_unverified_default_and_native_license_failure(self):
        api = SimpleNamespace(
            __file__=self.module,
            AlStatusCode=Status,
            set_license_information=lambda key, version: Status.Success,
            initialize_universe=lambda: Status.InvalidLicense,
        )
        with patch.object(runtime, "load_api", return_value=api):
            status, evidence = runtime.check_p02(options())
        self.assertEqual(status, "FAIL")
        self.assertIn(runtime.DOCUMENTED_LICENSE_VERSION, evidence[0])
        self.assertIn("InvalidLicense", evidence[0])
        with self.assertRaises(runtime.LicenseRejected):
            runtime.initialize(api, options())

    def test_annotation_unwraps_fixed_size_sequence_metadata(self):
        import ast

        annotation = "typing.Annotated[list[typing.Annotated[list[float], 'FixedSize(4)']], 'FixedSize(4)']"
        self.assertEqual(runtime._annotation(ast.parse(annotation, mode="eval").body), "list[list[float]]")

    def test_success_does_not_require_a_license_error_enum(self):
        api = SimpleNamespace(
            __file__=self.module,
            AlStatusCode=SimpleNamespace(Success=0),
            set_license_information=lambda key, version: None,
            initialize_universe=lambda: 0,
        )
        self.assertIn("返回 0", runtime.initialize(api, options())[1])

    def test_audit_reads_docstrings_and_stubs_for_all_overloads(self):
        class FakeSurface:
            def u_degree(self):
                pass

            def v_degree(self, extra) -> int:
                pass

        class FakeNode:
            def global_transformation_matrix(self, *args, **kwargs):
                """global_transformation_matrix(*args, **kwargs)

                1. global_transformation_matrix(self: alias_api_om.AlDagNode) -> tuple[int, alias_api_om.Matrix4]
                2. global_transformation_matrix(self: alias_api_om.AlDagNode, matrix: alias_api_om.AlTM) -> int
                """

        stub = self.root / runtime.PYTHON_API_DIR / "stubs/alias_api_om/__init__.pyi"
        stub.parent.mkdir(parents=True)
        stub.write_text("class AlSurface:\n    def u_degree(self) -> int: ...\n", encoding="utf-8")
        fake = SimpleNamespace(AlSurface=FakeSurface, AlDagNode=FakeNode)
        missing, changed, uncertain, parsed = runtime.audit_symbols(fake, self.root)
        self.assertIn("AlSurface.u_number_of_cvs", missing)
        self.assertTrue(any(item.startswith("AlSurface.v_degree ") for item in changed))
        for verified in ("AlSurface.u_degree", "AlDagNode.global_transformation_matrix"):
            self.assertNotIn(verified, uncertain)
            self.assertFalse(any(item.startswith(f"{verified} ") for item in changed))
        self.assertEqual(parsed, 1)
