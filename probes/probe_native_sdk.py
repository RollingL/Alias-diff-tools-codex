"""Compile and run the read-only C++ trim check with the installed Alias SDK."""

import ctypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from probe_runtime import (
    DOCUMENTED_LICENSE_VERSION, OPENMODEL_IMPORT_LIBS, PYTHON_API_DIR,
    dll_directories, example_product_version, find_alias_root,
)


def _vcvars(program_dirs, work):
    for directory in program_dirs:
        vswhere = directory / "Microsoft Visual Studio/Installer/vswhere.exe"
        if not vswhere.is_file():
            continue
        try:
            result = subprocess.run([
                str(vswhere), "-latest", "-products", "*", "-requires",
                "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-utf8",
                "-find", r"VC\Auxiliary\Build\vcvars64.bat",
            ], cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=8)
        except (OSError, subprocess.TimeoutExpired):
            continue
        for line in result.stdout.decode("utf-8", errors="replace").splitlines():
            path = Path(line.strip())
            if path.is_absolute() and path.is_file():
                return path
    for directory in program_dirs:
        candidates = (directory / "Microsoft Visual Studio").glob("20*/*/VC/Auxiliary/Build/vcvars64.bat")
        for path in sorted(candidates, reverse=True):
            if path.is_file():
                return path
    return None


def _run(command, work, log_name, env, timeout):
    log = work / log_name
    with log.open("wb") as stream:
        result = subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, stdout=stream,
                                stderr=subprocess.STDOUT, env=env, timeout=timeout)
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 16384))
        tail = stream.read().decode("utf-8", errors="replace")
    return result.returncode, tail


def _runtime_outcome(code, tail):
    stage = re.search(r"^P16_STAGE (license|initialize|retrieve) (-?\d+)\s*$", tail, re.M)
    if stage:
        return "WARN", [f"C++ trim linked; {stage[1]} returned {stage[2]}. See local p16-native.log."]
    match = re.search(r"^P16_COUNTS (\d+) (\d+) (\d+) (\d+) (\d+) (\d+) (\d+)\s*$", tail, re.M)
    if code or not match:
        return "WARN", [f"C++ trim linked; native read did not complete (exit 0x{code & 0xffffffff:08X}). "
                        "See local p16-native.log."]
    nodes, surfaces, regions, boundaries, curves, read, gaps = map(int, match.groups())
    status = "PASS" if 0 < read == curves and gaps == 0 else "WARN"
    return status, [f"C++ read: {surfaces} real trimmed surfaces, {regions} regions, {boundaries} boundaries, "
                    f"UV CVs and knots {read}/{curves} curves, {gaps} traversal gaps ({nodes} DAG entries visited)."]


def check_p16(options, work):
    if sys.platform != "win32":
        return "WARN", ["C++ trim check requires Windows x64 and the local Alias SDK."]
    try:
        root = find_alias_root(options)
    except RuntimeError:
        return "WARN", ["C++ trim check awaits an installed Alias SDK."]
    include = root / "ODS/Common/include"
    headers = ("AlUniverse.h", "AlGroupNode.h", "AlSurfaceNode.h", "AlSurface.h",
               "AlTrimRegion.h", "AlTrimBoundary.h", "AlTrimCurve.h")
    missing = [header for header in headers if not (include / header).is_file()]
    lib_dirs = (root / "lib", root / "bin")
    libraries = [name for name in OPENMODEL_IMPORT_LIBS if any((path / name).is_file() for path in lib_dirs)]
    if missing or OPENMODEL_IMPORT_LIBS[0] not in libraries:
        return "WARN", ["C++ trim SDK files missing: " + ", ".join(missing or [OPENMODEL_IMPORT_LIBS[0]]) + "."]

    # PyInstaller's DLL search path is for its own Python workers.
    if getattr(sys, "frozen", False):
        ctypes.windll.kernel32.SetDllDirectoryW(None)
    program_dirs = (
        Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    )
    vcvars = _vcvars(program_dirs, work)
    if vcvars is None:
        return "WARN", ["C++ trim SDK files found; an installed Visual Studio x64 toolchain was not located."]

    shutil.copyfile(Path(__file__).with_name("native_trim_probe.cpp"), work / "native_trim_probe.cpp")
    (work / "p16-build.cmd").write_text(
        '@echo off\n'
        'call "%AMD_PROBE_VCVARS%"\n'
        'if errorlevel 1 exit /b 91\n'
        'cl /nologo /EHsc /MD /DWIN32 /I"%AMD_PROBE_ALIAS%\\ODS\\Common\\include" native_trim_probe.cpp '
        '/Fe:p16-trim.exe /link /machine:x64 /LIBPATH:"%AMD_PROBE_ALIAS%\\lib" '
        '/LIBPATH:"%AMD_PROBE_ALIAS%\\bin" ' + " ".join(libraries) + '\n',
        encoding="ascii",
    )
    env = {**os.environ, "AMD_PROBE_ALIAS": str(root), "AMD_PROBE_VCVARS": str(vcvars)}
    # Prevent a parent Developer Command Prompt from supplying conflicting flags.
    for key in ("CL", "_CL_", "LINK", "_LINK_"):
        env.pop(key, None)
    cmd = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32/cmd.exe"
    try:
        code, tail = _run([str(cmd), "/d", "/v:off", "/c", "p16-build.cmd"], work, "p16-build.log", env, 50)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "WARN", [f"C++ trim build could not complete ({type(exc).__name__}). See local p16-build.log."]
    exe = work / "p16-trim.exe"
    if code or not exe.is_file():
        details = ", ".join(dict.fromkeys(re.findall(r"\b(?:LNK\d{4}|C\d{4}|MSB\d{4})\b", tail)))
        return "WARN", [f"C++ trim compile/link unavailable ({details or f'exit {code}'}). See local p16-build.log."]
    if not options.real_wire:
        return "WARN", ["C++ trim compiled and linked; real .wire required for read verification."]

    env["PATH"] = os.pathsep.join([*(str(path) for path in dll_directories(root)), os.defpath])
    version = (options.product_version or
               example_product_version(root / PYTHON_API_DIR / "examples/open_model.py", options.product_key)
               or DOCUMENTED_LICENSE_VERSION)
    command = [str(exe), str(options.real_wire), options.product_key, version,
               options.license_type or "USER", str(root / "bin")]
    try:
        code, tail = _run(command, work, "p16-native.log", env, 35)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return "WARN", [f"C++ trim linked; native read could not complete ({type(exc).__name__}). "
                        "See local p16-native.log."]
    return _runtime_outcome(code, tail)
