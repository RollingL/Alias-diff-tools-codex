"""Locate and inspect the deployed OpenModel extension in a probe subprocess."""

import ast
from collections import defaultdict
import importlib.util
import inspect
from itertools import islice
import os
from pathlib import Path
import platform
import re
import struct
import sys
import tokenize

if __package__:
    from .api_manifest import CALLS, CANDIDATES, ENUMS, PROPERTIES, REQUIRED
else:
    from api_manifest import CALLS, CANDIDATES, ENUMS, PROPERTIES, REQUIRED


MODULE_NAME = "alias_api_om"
ALIAS_INSTALL_NAME = "AliasAutoStudio2027.1"
DOCUMENTED_LICENSE_VERSION = "2027.0.0.F"
PYTHON_API_DIR = Path("ODS/Common/python_api")
# Alias 2027 documents these link-time names under the install root's lib folder.
OPENMODEL_IMPORT_LIBS = ("libalias_api.lib", "libapi_memory.lib", "libapi_image.lib")
_SDK_LIBRARY_TOKEN = re.compile(r"(?<![\w.-])[a-z0-9_-][a-z0-9_.-]*\.lib(?![\w.-])", re.IGNORECASE)
_SDK_PROJECT_LIMIT = 8
_SDK_SAMPLE_BYTES = 128 * 1024
_dll_handles = []


class LicenseRejected(RuntimeError):
    """OpenModel reported a failed license checkout during initialization."""


def find_alias_root(options):
    if options.alias_dir is not None:
        root = Path(options.alias_dir).resolve()
    else:
        program_files = os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", r"C:\Program Files")
        root = Path(program_files) / "Autodesk" / ALIAS_INSTALL_NAME
    if not (root / "bin" / f"{MODULE_NAME}.pyd").is_file():
        raise RuntimeError(f"找不到 OpenModel 模块。请检查 --alias-dir 指向 Alias 安装根目录。当前目录 {root}")
    return root


def dll_directories(root):
    candidates = [root / "bin", root / "bin/Python", root / "bin/Python/DLLs", root / "lib"]
    return [path for path in candidates if path.is_dir()]


def load_api(options):
    if sys.platform != "win32":
        raise RuntimeError("OpenModel 探针需要 Windows 11 上安装的 Alias AutoStudio 2027.1。")
    if (
        platform.python_implementation() != "CPython"
        or sys.version_info[:2] != (3, 13)
        or struct.calcsize("P") != 8
        or "ARM64" in sys.version.upper()
        or "free-threading build" in sys.version.lower()
    ):
        raise RuntimeError("OpenModel 模块需要 Windows x64 的 CPython 3.13 (cp313)。")

    root = find_alias_root(options)
    module_path = root / "bin" / f"{MODULE_NAME}.pyd"
    existing = sys.modules.get(MODULE_NAME)
    if existing is not None:
        if Path(existing.__file__).resolve() != module_path.resolve():
            raise RuntimeError("当前进程已加载另一个 Alias 安装中的 OpenModel 模块。")
        return existing

    directories = dll_directories(root)
    handles = []
    try:
        for directory in directories:
            handles.append(os.add_dll_directory(str(directory)))
        spec = importlib.util.spec_from_file_location(MODULE_NAME, module_path)
        if spec is None or spec.loader is None:
            raise ImportError("CPython 无法识别此 .pyd。")
        module = importlib.util.module_from_spec(spec)
        sys.modules[MODULE_NAME] = module
        spec.loader.exec_module(module)
    except (ImportError, OSError, RuntimeError, SystemError) as exc:
        sys.modules.pop(MODULE_NAME, None)
        for handle in reversed(handles):
            handle.close()
        searched = ", ".join(str(path.relative_to(root)) for path in directories)
        raise RuntimeError(f"加载 {module_path} 失败。DLL 搜索目录 {searched}。{exc}") from exc
    _dll_handles.extend(handles)
    return module


def require_success(api, status, operation):
    if status != api.AlStatusCode.Success:
        raise RuntimeError(f"{operation} 返回 {status!r}")


def example_product_version(path, product_key):
    """Read literal arguments from the installed example without running it."""
    try:
        with tokenize.open(path) as source:
            tree = ast.parse(source.read())
    except (OSError, SyntaxError, UnicodeError):
        return None

    simple_values = {}
    duplicate_names = set()
    for assignment in tree.body:
        if isinstance(assignment, ast.Assign):
            targets = assignment.targets
        elif isinstance(assignment, ast.AnnAssign):
            targets = [assignment.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                if target.id in simple_values:
                    duplicate_names.add(target.id)
                simple_values[target.id] = assignment.value

    def literal_string(expression):
        if isinstance(expression, ast.Name) and expression.id not in duplicate_names:
            expression = simple_values.get(expression.id)
        if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
            return expression.value
        return None

    matches = set()
    for call in ast.walk(tree):
        if not isinstance(call, ast.Call):
            continue
        function = call.func
        name = function.attr if isinstance(function, ast.Attribute) else function.id if isinstance(function, ast.Name) else None
        if name != "set_license_information":
            continue
        keywords = {argument.arg: argument.value for argument in call.keywords}
        key_arg = call.args[0] if call.args else keywords.get("product_key")
        version_arg = call.args[1] if len(call.args) > 1 else keywords.get("product_version")
        key, version = literal_string(key_arg), literal_string(version_arg)
        if key == product_key and version and re.fullmatch(r"2027(?:\.\d+){1,3}(?:\.[A-Z])?", version):
            matches.add(version)
    return next(iter(matches)) if len(matches) == 1 else None


def _license_parameters(api, options):
    if options.product_version:
        return options.product_version, "命令行"
    example = Path(api.__file__).parent.parent / PYTHON_API_DIR / "examples/open_model.py"
    version = example_product_version(example, options.product_key)
    if version:
        return version, "安装自带 open_model.py 的静态参数"
    return DOCUMENTED_LICENSE_VERSION, "Autodesk 2027 授权文档示例"


def initialize(api, options):
    version, source = _license_parameters(api, options)
    license_args = [options.product_key, version]
    license_type = getattr(options, "license_type", None)
    license_path = getattr(options, "license_path", None)
    if license_type is not None:
        license_args.append(license_type)
    if license_path is not None:
        if license_type is None:
            raise RuntimeError("指定 --license-path 时也需要指定 --license-type。")
        license_args.append(license_path)
    details = f"产品 {options.product_key}，版本 {version}（{source}），Python 参数 {len(license_args)} 个"
    try:
        result = api.set_license_information(*license_args)
        if result is not None:
            require_success(api, result, "set_license_information")
        status = api.initialize_universe()
    except (AttributeError, TypeError, RuntimeError, ValueError) as exc:
        raise RuntimeError(f"{details}。{exc}") from exc
    if status == api.AlStatusCode.Success:
        return [details, f"initialize_universe 返回 {status!r}"]
    if hasattr(api.AlStatusCode, "InvalidLicense") and status == api.AlStatusCode.InvalidLicense:
        raise LicenseRejected(f"{details}。initialize_universe 返回 InvalidLicense ({status!r})")
    raise RuntimeError(f"{details}。initialize_universe 返回 {status!r}")


def check_p02(options):
    try:
        return "PASS", initialize(load_api(options), options)
    except RuntimeError as exc:
        return "FAIL", str(exc).splitlines()


def _annotation(expression):
    if expression is None:
        return ""
    if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
        try:
            expression = ast.parse(expression.value, mode="eval").body
        except SyntaxError:
            return expression.value

    class UnwrapAnnotated(ast.NodeTransformer):
        def visit_Subscript(self, node):
            node = self.generic_visit(node)
            if ast.unparse(node.value) in {"Annotated", "typing.Annotated"} and isinstance(node.slice, ast.Tuple):
                return node.slice.elts[0]
            return node

    value = ast.unparse(UnwrapAnnotated().visit(expression))
    return re.sub(r"(?:typing\.|collections\.abc\.|alias_api(?:_om)?\.|builtins\.|\s+)", "", value)


def _shape(definition):
    arguments = definition.args
    if arguments.vararg or arguments.kwarg or any(value is None for value in arguments.kw_defaults):
        return None
    positional = [*arguments.posonlyargs, *arguments.args]
    maximum = len(positional) - bool(positional and positional[0].arg in {"self", "cls"})
    minimum = maximum - len(arguments.defaults)
    return minimum, maximum, _annotation(definition.returns)


def _read_definition(text):
    # pybind11 prints enum defaults using a C++-oriented representation.
    text = re.sub(r"=\s*<[^>]+>", "=None", text)
    try:
        return ast.parse(text).body[0]
    except (SyntaxError, IndexError):
        return None


def _runtime_shapes(symbol, name):
    shapes = set()
    try:
        definition = _read_definition(f"def {name}{inspect.signature(symbol)}: pass")
        if isinstance(definition, ast.FunctionDef):
            shapes.add(_shape(definition))
    except (TypeError, ValueError):
        pass
    for line in (symbol.__doc__ or "").splitlines():
        candidate = re.sub(r"^\d+\.\s+", "", line.strip())
        if candidate.startswith(f"{name}("):
            definition = _read_definition(f"def {candidate}: pass")
        elif candidate.startswith("("):
            definition = _read_definition(f"def {name}{candidate}: pass")
        else:
            continue
        if isinstance(definition, ast.FunctionDef):
            shapes.add(_shape(definition))
    shapes.discard(None)
    # Older extension introspection can expose an unannotated copy of a documented signature.
    annotated = {shape[:2] for shape in shapes if shape[2]}
    return {shape for shape in shapes if shape[2] or shape[:2] not in annotated}


def _stub_shapes(root):
    package = root / PYTHON_API_DIR / "stubs"
    stubs = [package / f"{MODULE_NAME}.pyi", package / MODULE_NAME / "__init__.pyi"]
    signatures = defaultdict(set)
    annotations = defaultdict(set)
    parsed = 0

    def collect(nodes, owner=""):
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                collect(node.body, f"{owner}{node.name}.")
            elif isinstance(node, ast.FunctionDef):
                name = owner + node.name
                if any(isinstance(item, ast.Name) and item.id == "property" for item in node.decorator_list):
                    annotations[name].add(_annotation(node.returns))
                shape = _shape(node)
                if shape is not None:
                    signatures[name].add(shape)
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                annotations[owner + node.target.id].add(_annotation(node.annotation))

    for path in stubs:
        if not path.is_file():
            continue
        try:
            with tokenize.open(path) as file:
                tree = ast.parse(file.read())
        except (OSError, SyntaxError, UnicodeError):
            continue
        collect(tree.body)
        parsed += 1
    return signatures, annotations, parsed


def _symbol(api, path):
    value = api
    for name in path.split("."):
        value = getattr(value, name)
    return value


def _compare_shapes(expected, observed):
    if not observed:
        return "unverified"
    for minimum, maximum, return_type in expected:
        if maximum is None:
            matches = [result for low, high, result in observed if low <= minimum <= high]
        else:
            matches = [result for low, high, result in observed if (low, high) == (minimum, maximum)]
        if not matches:
            return "changed"
        if not return_type:
            continue
        types = set(matches) - {""}
        if not types:
            return "unverified"
        if return_type not in types:
            return "changed"
    return "match"


def audit_symbols(api, root):
    stub_signatures, stub_annotations, parsed = _stub_shapes(root)
    missing = []
    changed = []
    unverified = []
    for path in (*CALLS, *PROPERTIES, *ENUMS, *CANDIDATES):
        try:
            value = _symbol(api, path)
        except AttributeError:
            missing.append(path)
            continue
        name = path.rsplit(".", 1)[-1]
        if path in CALLS:
            if not callable(value):
                changed.append(f"{path} 不是可调用对象")
                continue
            runtime = _runtime_shapes(value, name)
            expected = CALLS[path]
            basis = runtime or stub_signatures[path]
            result = _compare_shapes(expected, basis)
            if result == "unverified" and runtime and stub_signatures[path]:
                basis = stub_signatures[path]
                result = _compare_shapes(expected, basis)
            if result == "unverified":
                unverified.append(path)
            elif result == "changed":
                changed.append(f"{path} 文档 {expected!r}，{'运行时' if basis is runtime else '存根'} {sorted(basis)!r}")
        elif path in PROPERTIES:
            getter = value.fget if isinstance(value, property) else None
            signature_types = {shape[2] for shape in _runtime_shapes(getter, name) if shape[2]} if getter else set()
            annotations = (signature_types or stub_annotations[path]) - {""}
            if not annotations:
                unverified.append(path)
            elif PROPERTIES[path] not in annotations:
                changed.append(f"{path} 文档 {PROPERTIES[path]}，实际 {', '.join(sorted(annotations))}")
    return missing, changed, unverified, parsed


def _trim_inventory(api):
    """Capture the actual binding names rather than infer from OpenAlias docs."""
    groups = []
    for name in ("AlSurface", "AlTrimRegion", "AlTrimBoundary", "AlTrimCurve", "AlCurveOnSurface"):
        try:
            owner = getattr(api, name)
        except AttributeError:
            groups.append(f"{name}=missing")
            continue
        names = [member for member in dir(owner) if (
            not member.startswith("_")
            and any(word in member.lower() for word in ("trim", "boundary", "region", "uv"))
        )]
        if names:
            groups.append(f"{name}={','.join(names[:8])}")
    return "运行时裁剪绑定 " + " | ".join(groups)


def _library_listing(directory):
    try:
        return "present", {
            path.name.casefold()
            for path in directory.iterdir()
            if path.suffix.casefold() in {".lib", ".dll"} and path.is_file()
        }
    except FileNotFoundError:
        return "missing", set()
    except OSError:
        return "unreadable", set()


def _project_library_hints(examples):
    """Read a bounded sample of build descriptions, retaining only .lib basenames."""
    try:
        children = list(islice(examples.iterdir(), 65))
    except FileNotFoundError:
        return "missing", set()
    except OSError:
        return "unreadable", set()
    limited = len(children) > 64
    projects = list(children[:64])
    for directory in children[:64]:
        if directory.is_symlink() or directory.is_junction() or not directory.is_dir():
            continue
        try:
            nested = list(islice(directory.iterdir(), 65))
        except OSError:
            limited = True
            continue
        limited |= len(nested) > 64
        projects.extend(nested[:64])
    projects = [
        path for path in projects
        if (
            path.name.casefold() in {"makefile", "cmakelists.txt"}
            or path.suffix.casefold() in {".mak", ".vcxproj"}
        )
        and not path.is_symlink()
        and path.is_file()
    ]
    projects.sort(key=lambda path: (
        path.parent != examples,
        path.name.casefold() != "makefile",
        path.name.casefold(),
        path.parent.name.casefold(),
    ))
    hints = set()
    processed = 0
    for path in projects[:_SDK_PROJECT_LIMIT]:
        try:
            with path.open("rb") as stream:
                data = stream.read(_SDK_SAMPLE_BYTES + 1)
        except OSError:
            limited = True
            continue
        limited |= len(data) > _SDK_SAMPLE_BYTES
        data = data[:_SDK_SAMPLE_BYTES]
        encoding = "utf-16" if data.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        text = data.decode(encoding, errors="replace")
        hints.update(match.group(0).casefold() for match in _SDK_LIBRARY_TOKEN.finditer(text))
        processed += 1
    scope = " (bounded)" if limited or len(projects) > _SDK_PROJECT_LIMIT else ""
    return f"read {processed}/{len(projects)}{scope}", hints


def _api_library_marker(name):
    return ("alias" in name or "openmodel" in name or name.startswith("libapi_"))


def _sdk_inventory(root):
    include = root / "ODS/Common/include"
    headers = [name for name in ("AlSurface.h", "AlTrimRegion.h", "AlTrimBoundary.h", "AlTrimCurve.h")
               if (include / name).is_file()]
    lib_status, lib_names = _library_listing(root / "lib")
    bin_status, bin_names = _library_listing(root / "bin")
    missing = [name for name in OPENMODEL_IMPORT_LIBS if name not in lib_names]
    found_in_bin = [name for name in missing if name in bin_names]
    bin_dlls = sorted(
        (name for name in bin_names if name.endswith(".dll") and _api_library_marker(name)),
        key=lambda name: (f"{Path(name).stem}.lib" not in OPENMODEL_IMPORT_LIBS, name),
    )
    project_status, hints = _project_library_hints(root / "ODS/OpenModel/examples")
    hint_names = sorted(hints, key=lambda name: (
        name not in OPENMODEL_IMPORT_LIBS, not _api_library_marker(name), name,
    ))
    return [
        f"C++ SDK headers={len(headers)}/4 | lib={lib_status} | documented .lib "
        f"{len(OPENMODEL_IMPORT_LIBS) - len(missing)}/3 in lib | absent from lib={','.join(missing) or 'none'}"
        + (f" | found in bin={','.join(found_in_bin)}" if found_in_bin else ""),
        f"C++ SDK bin={bin_status}, API DLL markers={','.join(bin_dlls[:3]) or 'none'} "
        f"({len(bin_dlls)}) | examples={project_status} | sample .lib={','.join(hint_names[:4]) or 'none'} "
        f"({len(hints)})",
    ]


def _windows_toolchain_inventory(program_files, program_files_x86):
    visual_studio = program_files / "Microsoft Visual Studio/2022"
    toolsets = sorted({
        path.parents[3].name for path in visual_studio.glob("*/VC/Tools/MSVC/*/bin/Hostx64/x64/cl.exe")
        if path.is_file() and path.with_name("link.exe").is_file()
        and (path.parents[6] / "Auxiliary/Build/vcvars64.bat").is_file()
    })
    kits = program_files_x86 / "Windows Kits/10/Lib"
    kit_versions = sorted({
        path.name for path in kits.glob("*")
        if (path / "um/x64/kernel32.lib").is_file() and (path / "ucrt/x64/ucrt.lib").is_file()
    })
    vswhere = program_files_x86 / "Microsoft Visual Studio/Installer/vswhere.exe"
    return (f"Build tools (default install paths): VS 2022 x64={','.join(toolsets[-3:]) or 'none'} | "
            f"Windows SDK x64={','.join(kit_versions[-3:]) or 'none'} | "
            f"vswhere={'present' if vswhere.is_file() else 'missing'}")


def _status_enum_value(enum_type, status):
    members = getattr(enum_type, "__members__", {})
    return next((name for name, member in members.items()
                 if getattr(member, "value", member) == status), "unknown")


def check_p01(options):
    evidence = [f"运行时 {platform.python_implementation()} {platform.python_version()} {struct.calcsize('P') * 8} 位"]
    try:
        api = load_api(options)
    except RuntimeError as exc:
        return "FAIL", evidence + [str(exc)]
    module_path = Path(api.__file__)
    root = module_path.parent.parent
    evidence.append(f"已加载 {module_path}")
    evidence.append("DLL 搜索目录（以安装根目录为基准） " + ", ".join(str(path.relative_to(root)) for path in dll_directories(root)))
    missing, changed, unverified, parsed = audit_symbols(api, root)
    missing = sorted(missing, key=lambda name: (name not in REQUIRED, name in CANDIDATES, name))
    checked = len(CALLS) + len(PROPERTIES) + len(ENUMS) + len(CANDIDATES)
    evidence.append(f"检查 {checked} 个符号，缺失 {len(missing)}，签名差异 {len(changed)}，签名未确认 {len(unverified)}，存根 {parsed} 份")
    capability_symbols = (
        ("indexed CV", "AlSurface.get_cv"),
        ("trim regions", "AlSurface.first_trim_region"),
        ("trim UV outline", "AlTrimBoundary.convert_to_uv_polyline"),
        ("persistent ID query", "AlDagNode.has_persistent_id"),
        ("history", "has_history"),
    )
    evidence.append("关键接口 " + "，".join(
        f"{label}={'缺失' if symbol in missing else '存在'}" for label, symbol in capability_symbols
    ))
    evidence.append(_trim_inventory(api))
    status_enum = getattr(api, "AlStatusCode", None)
    invalid_license = getattr(status_enum, "InvalidLicense", None)
    invalid_license_value = getattr(invalid_license, "value", invalid_license)
    evidence.append(f"运行时状态 InvalidLicense={invalid_license_value}，31={_status_enum_value(status_enum, 31)}")
    evidence.extend(_sdk_inventory(root))
    evidence.append(_windows_toolchain_inventory(
        Path(os.environ.get("ProgramW6432") or os.environ.get("ProgramFiles", r"C:\Program Files")),
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")),
    ))
    if missing:
        evidence.append("缺失 " + "、".join(missing[:8]))
    if changed:
        evidence.append("有差异 " + "、".join(change.split()[0] for change in changed[:8]))
    if unverified:
        evidence.append("未确认 " + "、".join(unverified[:8]))
    evidence.extend(f"缺失 {name}" for name in missing)
    evidence.extend(f"签名差异 {change}" for change in changed)
    evidence.extend(f"签名未确认 {name}" for name in unverified)
    if REQUIRED.intersection(missing):
        return "FAIL", evidence
    return ("WARN" if missing or changed or unverified else "PASS"), evidence
