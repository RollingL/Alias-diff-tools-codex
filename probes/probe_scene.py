"""Scene checks for the isolated OpenModel probe worker."""

from collections import Counter, defaultdict
import ctypes
import hashlib
import json
import math
import os
from pathlib import Path
import sys
import time

from probe_runtime import require_success


def retrieve(api, path):
    require_success(api, api.retrieve(os.fspath(path)), "retrieve")


def store(api, path):
    path = Path(path)
    if os.path.lexists(path):
        raise FileExistsError("probe store destination must be new")
    require_success(api, api.store(os.fspath(path)), "store")
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("store did not create a nonempty .wire file")


def subdiv_geometry(api, node, kind=None):
    """The C++ AlSubdivNode reports GroupNodeType, even when the wrapper is generic."""
    if kind is None:
        kind = node.type()
    if kind != api.AlObjectType.GroupNodeType and _type_label(kind) != "SubdivType":
        return None
    if hasattr(api, "AlSubdivNode") and isinstance(node, api.AlSubdivNode):
        return node.subdiv()
    if hasattr(node, "as_subdiv_ptr"):
        return node.as_subdiv_ptr()
    return None


def _type_label(kind):
    if hasattr(kind, "name"):
        return kind.name
    return str(kind).rsplit(".", 1)[-1]


def walk(api):
    """Yield (sibling-index path, native node wrapper) in depth-first pre-order."""
    first = api.first_dag_node()
    stack = [((), 0, first)] if first is not None else []
    while stack:
        parent, index, node = stack.pop()
        key = (*parent, index)
        following = node.next_node()
        if following is not None:
            if following == node:
                raise ValueError("DAG next_node loops to itself")
            stack.append((parent, index + 1, following))
        yield key, node
        if node.type() == api.AlObjectType.GroupNodeType and subdiv_geometry(api, node) is None:
            group = node.as_group_node_ptr()
            if group is None:
                raise ValueError("AlGroupNode cast failed on GroupNodeType")
            child = group.child_node()
            if child is not None:
                if child == node:
                    raise ValueError("DAG child_node loops to itself")
                stack.append((key, 0, child))


def surfaces(api):
    for key, node in walk(api):
        if node.type() == api.AlObjectType.SurfaceNodeType:
            yield key, _surface(node)


def _surface(node):
    surface = node.as_surface_node_ptr().surface()
    if surface is None:
        raise ValueError("AlSurfaceNode has no AlSurface")
    return surface


def _layers(api):
    layer = api.first_layer()
    while layer is not None:
        yield layer
        following = layer.next_layer()
        if following is not None and following == layer:
            raise ValueError("layer next_layer loops to itself")
        layer = following


def _layer_flag(layer, flag):
    value = layer.symmetric if flag == "symmetric" else layer.invisible
    return bool(value() if callable(value) else value)


def _counter_text(counts):
    return ", ".join(f"{key}={value}" for key, value in sorted(counts.items())) or "none"


def _history(api, node):
    if hasattr(api, "has_history"):
        return bool(api.has_history(node))
    return bool(node.has_history())


def _persistent_id(api, node):
    # has_persistent_id is a lookup. Calling persistent_id itself can create an ID.
    status = node.has_persistent_id()
    if isinstance(status, bool):
        return status
    if status == api.AlStatusCode.Failure:
        return False
    require_success(api, status, "has_persistent_id")
    return True


def check_p04(api, options, work):
    if options.real_wire is None:
        return "WARN", ["需要 --real-wire 才能统计真实文件结构。"]
    retrieve(api, options.real_wire)
    kinds = Counter()
    gaps = Counter()
    depth = 0
    history = 0
    persistent = 0
    for key, node in walk(api):
        kind = node.type()
        label = "SubdivNode" if subdiv_geometry(api, node, kind) is not None else _type_label(kind)
        kinds[label] += 1
        depth = max(depth, len(key))
        if "history_binding" not in gaps:
            try:
                history += _history(api, node)
            except (AttributeError, TypeError):
                gaps["history_binding"] += 1
            except Exception:
                gaps["history_read"] += 1
        if "persistent_id_binding" not in gaps:
            try:
                persistent += _persistent_id(api, node)
            except (AttributeError, TypeError):
                gaps["persistent_id_binding"] += 1
            except Exception:
                gaps["persistent_id_read"] += 1
    details = [f"DAG={kinds.total()}，深度={depth}，类型 {_counter_text(kinds)}。"]
    details += [f"节点类型：{label}={count}" for label, count in sorted(kinds.items())]
    try:
        symmetric = sum(_layer_flag(layer, "symmetric") for layer in _layers(api))
        details.insert(1, f"对称图层={symmetric}。")
    except (AttributeError, TypeError):
        gaps["symmetric_layers_binding"] += 1
    pid_label = str(persistent) if not any(key.startswith("persistent_id_") for key in gaps) else "无法完整统计"
    details.insert(1, f"已确认含构建历史={history}，已有持久 ID={pid_label}。")
    if gaps:
        details.insert(2, f"统计未覆盖：{_counter_text(gaps)}。")
    return ("WARN" if gaps or not kinds else "PASS"), details


def surface_data(api, surface, *, world=False):
    """Read raw NURBS parameters, CVs and weights without assuming Alias units."""
    nu, nv = surface.u_number_of_cvs(), surface.v_number_of_cvs()
    if nu < 1 or nv < 1:
        raise ValueError("surface reports no CVs")
    cvs = []
    for cv in _surface_cvs(surface):
        status, point = cv.world_position() if world else cv.unaffected_position()
        operation = "world_position" if world else "unaffected_position"
        require_success(api, status, operation)
        cvs.append([cv.u_index(), cv.v_index(), point.x, point.y, point.z, point.w])
        if len(cvs) > nu * nv:
            raise ValueError("surface CV iterator exceeded reported dimensions")
    if len(cvs) != nu * nv:
        raise ValueError("surface CV iterator did not cover reported dimensions")
    return [
        [surface.u_degree(), surface.v_degree()],
        [_type_label(surface.u_form()), _type_label(surface.v_form())],
        [surface.real_u_knot_vector(), surface.real_v_knot_vector()],
        [nu, nv],
        cvs,
    ]


def _surface_cvs(surface):
    if hasattr(surface, "iter_cvs_u"):
        yield from surface.iter_cvs_u()
        return
    column = surface.first_cv()
    while column is not None:
        cv = column
        while cv is not None:
            yield cv
            cv = cv.next_in_u()
        column = column.next_in_v()


def _memory_measurement():
    if sys.platform != "win32":
        return None
    from ctypes import wintypes

    # PROCESS_MEMORY_COUNTERS uses two DWORDs followed by eight pointer-sized SIZE_Ts.
    class Counters(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("page_faults", wintypes.DWORD),
            ("peak_working_set", ctypes.c_size_t),
            ("working_set", ctypes.c_size_t),
            ("peak_paged_pool", ctypes.c_size_t),
            ("paged_pool", ctypes.c_size_t),
            ("peak_nonpaged_pool", ctypes.c_size_t),
            ("nonpaged_pool", ctypes.c_size_t),
            ("commit", ctypes.c_size_t),
            ("peak_commit", ctypes.c_size_t),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    get_counters = kernel.K32GetProcessMemoryInfo
    get_counters.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
    get_counters.restype = wintypes.BOOL
    counters = Counters()
    counters.size = ctypes.sizeof(counters)
    if not get_counters(kernel.GetCurrentProcess(), ctypes.byref(counters), counters.size):
        raise ctypes.WinError(ctypes.get_last_error())
    return counters.peak_working_set, counters.peak_commit


def check_p06(api, options, work):
    if options.real_wire is None:
        return "WARN", ["需要 --real-wire 才能测量真实文件性能。"]
    size = options.real_wire.stat().st_size / 2**20
    started = time.perf_counter()
    retrieve(api, options.real_wire)
    opened = time.perf_counter()
    try:
        open_memory = _memory_measurement()
    except OSError:
        open_memory = None
    start_walk = time.perf_counter()
    nodes = sum(1 for _ in walk(api))
    walk_seconds = time.perf_counter() - start_walk
    timings = []
    gaps = Counter()
    start_extract = time.perf_counter()
    for _, node in walk(api):
        if node.type() != api.AlObjectType.SurfaceNodeType:
            continue
        start_surface = time.perf_counter()
        try:
            surface_data(api, _surface(node))
        except Exception as error:
            gaps[type(error).__name__] += 1
        else:
            timings.append(time.perf_counter() - start_surface)
    extract_seconds = time.perf_counter() - start_extract
    try:
        full_memory = _memory_measurement()
    except OSError:
        full_memory = None
    lines = [
        f"文件={size:.1f} MiB，打开={opened - started:.3f} s，遍历={walk_seconds:.3f} s / {nodes} 节点。",
        f"NURBS 曲面读取={extract_seconds:.3f} s，成功={len(timings)}，失败={gaps.total()}。",
    ]
    if timings:
        timings.sort()
        average = math.fsum(timings) / len(timings) * 1000
        p99 = timings[math.ceil(0.99 * len(timings)) - 1] * 1000
        lines[0] += f" 曲面平均/P99={average:.3f}/{p99:.3f} ms。"
        lines.append(f"单张曲面读取平均={average:.3f} ms，P99={p99:.3f} ms。")
    if gaps:
        lines.append(f"读取失败类型：{_counter_text(gaps)}。")
    for label, memory in (("打开后", open_memory), ("提取后", full_memory)):
        if memory is not None:
            lines.append(f"{label}进程峰值工作集={memory[0] / 2**30:.3f} GiB，峰值提交量={memory[1] / 2**30:.3f} GiB。")
    if open_memory is None or full_memory is None:
        lines.append("未取得 Windows 进程峰值内存。")
    else:
        lines[0] += f" 峰值工作集 {open_memory[0] / 2**30:.3f}/{full_memory[0] / 2**30:.3f} GiB。"
    return ("WARN" if not timings or gaps or open_memory is None or full_memory is None else "PASS"), lines


def _record(digest, value):
    digest.update(json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("ascii"))
    digest.update(b"\n")


def _node_metadata(api, node):
    layer = node.layer()
    layer_data = [layer.name, _layer_flag(layer, "symmetric"), _layer_flag(layer, "invisible")] if layer is not None else None
    status, local = node.local_transformation_matrix()
    require_success(api, status, "local_transformation_matrix")
    status, world = node.global_transformation_matrix()
    require_success(api, status, "global_transformation_matrix")
    return [layer_data, _matrix_values(local), _matrix_values(world)]


def _matrix_values(matrix):
    return [[matrix[row][col] for col in range(4)] for row in range(4)]


def _subdiv_data(subdiv):
    return [
        subdiv.read_vertices(),
        subdiv.read_face_vertex_counts(),
        subdiv.read_face_vertex_indices(),
        [[edge.face_id, edge.element_id, edge.crease_weight] for edge in subdiv.read_creased_edges()],
    ]


def _face_data(node):
    face_node = node.as_face_node_ptr()
    faces = []
    face = face_node.first_face()
    while face is not None:
        faces.append(face.name)
        following = face.next_face()
        if following is not None and following == face:
            raise ValueError("next_face loops to itself")
        face = following
    return faces


def _curve_data(api, curve):
    points = []
    for index in range(curve.number_of_control_points()):
        status, point = curve.control_point(index)
        require_success(api, status, "curve-on-surface control_point")
        points.append([point.u, point.v, point.w])
    return [curve.degree(), _type_label(curve.form()),
            [curve.knot_value(index) for index in range(curve.number_of_knots())], points]


def _try_record(digest, coverage, gaps, part, read):
    try:
        _record(digest, [part, read()])
    except Exception as error:
        gaps[f"{part}/{type(error).__name__}"] += 1
    else:
        coverage[part] += 1


def scene_signature(api, mode):
    if mode not in ("keys", "geometry"):
        raise ValueError("unknown scene signature mode")
    keys_digest = hashlib.sha256()
    geometry_digest = hashlib.sha256()
    counts = Counter()
    gaps = Counter()
    coverage = Counter()
    for key, node in walk(api):
        kind = node.type()
        subdiv = subdiv_geometry(api, node, kind)
        label = "SubdivNode" if subdiv is not None else _type_label(kind)
        counts[label] += 1
        _record(keys_digest, [key, label, node.name])
        if mode == "keys":
            continue
        _record(geometry_digest, [key, label])
        _try_record(geometry_digest, coverage, gaps, "node_metadata", lambda: _node_metadata(api, node))
        if kind == api.AlObjectType.SurfaceNodeType:
            try:
                surface = _surface(node)
            except Exception as error:
                gaps[f"surface/{type(error).__name__}"] += 1
                continue
            _try_record(geometry_digest, coverage, gaps, "surface_nurbs", lambda: surface_data(api, surface))
            _try_record(geometry_digest, coverage, gaps, "surface_shaders", lambda: [s.name for s in surface.get_shaders()])
            try:
                trimmed = bool(surface.trimmed())
            except Exception as error:
                gaps[f"surface_trim_flag/{type(error).__name__}"] += 1
            else:
                _record(geometry_digest, ["trimmed", trimmed])
                if trimmed:
                    # Curves on surface do not identify which curves bound active trim regions.
                    gaps["trim_region_topology"] += 1
                    _try_record(geometry_digest, coverage, gaps, "curves_on_surface", lambda: [
                        _curve_data(api, curve) for curve in surface.get_curves_on_surface()
                    ])
        elif subdiv is not None:
            _try_record(geometry_digest, coverage, gaps, "subdiv_cage", lambda: _subdiv_data(subdiv))
        elif label == "ShellNodeType":
            gaps["shell_geometry"] += 1
        elif label == "FaceNodeType":
            gaps["planar_face_geometry"] += 1
            _try_record(geometry_digest, coverage, gaps, "face_list", lambda: _face_data(node))
    result = {"keys_sha256": keys_digest.hexdigest(), "node_count": counts.total(), "types": dict(counts)}
    if mode == "geometry":
        result.update(geometry_sha256=geometry_digest.hexdigest(), coverage=dict(coverage), gaps=dict(gaps))
    return result


def check_p07(api, options, work):
    if options.real_wire is None:
        return "WARN", ["需要 --real-wire 才能复验两次加载的遍历顺序。"]
    first = options.read_scene(options.real_wire, "keys")
    second = options.read_scene(options.real_wire, "keys")
    lines = [f"两次独立加载：节点={first['node_count']}/{second['node_count']}，"
             f"NodeKey 序列 SHA-256 \x7bfirst['keys_sha256'][:12]\x7d/\x7bsecond['keys_sha256'][:12]\x7d。",
             f"NodeKey、类型、名称的序列 SHA-256={first['keys_sha256']}/{second['keys_sha256']}。"]
    if first != second:
        return "FAIL", lines + ["两次记录的遍历序列不同。"]
    return ("PASS" if first["node_count"] else "WARN"), lines


def check_p08(api, options, work):
    if options.real_wire is None:
        return "WARN", ["需要 --real-wire 才能测量真实文件的往返噪声。"]
    original = options.call_scene(options.real_wire, "roundtrip_store", work=work)
    saved_path = work / "roundtrip.wire"
    reloaded = options.read_scene(saved_path, "geometry")
    data_matches = original["geometry_sha256"] == reloaded["geometry_sha256"]
    keys_match = original["keys_sha256"] == reloaded["keys_sha256"]
    lines = [
        f"往返后 DAG 序列{'相同' if keys_match else '不同'}，已读取数据{'逐值一致' if data_matches else '不同'}。",
        f"已读取：{_counter_text(original['coverage'])}。",
    ]
    if original["gaps"] or reloaded["gaps"]:
        lines.append(f"原场景未覆盖：{_counter_text(original['gaps'])}。")
        lines.append(f"重载场景未覆盖：{_counter_text(reloaded['gaps'])}。")
    if not keys_match or not data_matches or original["coverage"] != reloaded["coverage"]:
        return "WARN", lines + ["需要进一步区分另存顺序、属性变化与几何噪声。"]
    has_geometry = original["coverage"].get("surface_nurbs", 0) or original["coverage"].get("subdiv_cage", 0)
    return ("WARN" if original["gaps"] or reloaded["gaps"] or not has_geometry else "PASS"), lines


def roundtrip_store(api, work):
    original = scene_signature(api, "geometry")
    store(api, work / "roundtrip.wire")
    return original


def _node_bucket(node):
    return _type_label(node.type()), node.name


def _layer_comparison(nodes, layer):
    assigned = layer.get_assigned_nodes()
    dag_members = defaultdict(list)
    for node in nodes:
        dag_members[_node_bucket(node)].append(node)
    assigned_members = defaultdict(list)
    assigned_only = 0
    repeated = 0
    for node in assigned:
        key = _node_bucket(node)
        assigned_only += not any(node == candidate for candidate in dag_members.get(key, ()))
        repeated += any(node == candidate for candidate in assigned_members[key])
        assigned_members[key].append(node)
    dag_only = sum(
        node.layer() == layer and not any(node == candidate for candidate in assigned_members.get(_node_bucket(node), ()))
        for node in nodes
    )
    return len(assigned), assigned_only, dag_only, repeated


def symmetry_signature(api):
    layers = [layer for layer in _layers(api) if _layer_flag(layer, "symmetric")]
    if not layers:
        return [0, 0, 0, 0, 0]
    leaves = [
        node for _, node in walk(api)
        if node.type() != api.AlObjectType.GroupNodeType or subdiv_geometry(api, node) is not None
    ]
    totals = [0, 0, 0, 0]
    for layer in layers:
        totals = [total + value for total, value in zip(totals, _layer_comparison(leaves, layer))]
    return [len(layers), *totals]


def check_p14(api, options, work):
    details = []
    synthetic_proven = False
    try:
        synthetic = options.call_scene(None, "verify_layer_symmetry")
        off, on = synthetic["off"], synthetic["on"]
        details.append(f"Synthetic layer off/on: DAG {off[0]}/{on[0]}, "
                       f"assigned {off[1]}/{on[1]}, layer-only {off[2]}/{on[2]}.")
        if off[:2] == [1, 1] and on[1] > off[1] and on[0] >= off[0]:
            synthetic_proven = True
            details.append("Synthetic mirror entries were exposed in the DAG."
                           if on[0] > off[0] else "Synthetic mirror entries were exposed only by the layer.")
        else:
            details.append("The fixture did not expose additional mirror entries.")
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        details.append(f"Synthetic symmetry unavailable: {type(exc).__name__}: {exc}")
    if options.real_wire is None:
        return "WARN", ["需要带对称图层的 --real-wire 才能比较图层列表与 DAG。", *details]
    try:
        layers, assigned, assigned_only, dag_only, repeated = options.call_scene(
            options.real_wire, "symmetry_signature",
        )
    except RuntimeError as exc:
        return "FAIL", [f"Real symmetry check did not complete: {exc}", *details]
    if not layers:
        return "WARN", ["真实文件没有对称图层。", *details]
    summary = (f"对称层={layers}，图层条目={assigned}，仅图层={assigned_only}，"
               f"仅 DAG={dag_only}，重复={repeated}。")
    if synthetic_proven:
        summary += " " + details[-1]
    details.append("真实模型比较使用原生对象相等关系，逐节点镜像标签未核实。")
    return ("PASS" if synthetic_proven else "WARN"), [summary, *details]
