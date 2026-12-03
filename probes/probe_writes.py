"""OpenModel write probes. Each reader runs in a fresh scene process."""

import hashlib
import json
import shutil

from probe_runtime import require_success
from probe_scene import _layer_comparison, store, surface_data, walk


PRUNED_WIRE = "p09-pruned.wire"
SYNTHETIC_PRUNED_WIRE = "p09-synthetic-pruned.wire"
COLOR_WIRE = "p15-diagnostic-colors.wire"
_COLORS = {"ProbeGreen": (28, 181, 95, 255), "ProbeOrange": (238, 119, 22, 255)}
_P11_REFERENCE = "p11-reference.wire"
_P11_PATHS = (("space", "probe path"), ("Chinese", "路径探针"))


def _vector(api, x, y, z):
    vector = api.Vec3()
    vector.x, vector.y, vector.z = x, y, z
    return vector


def _sphere(api, name, x):
    surface = api.AlSurface()
    require_success(api, surface.create_sphere(_vector(api, x, 0.0, 0.0), 2.0), "create_sphere")
    node = api.AlSurfaceNode()
    require_success(api, node.create(surface), "AlSurfaceNode.create")
    node.name = name
    return node


def _group(api, name):
    node = api.AlGroupNode()
    require_success(api, node.create(), "AlGroupNode.create")
    node.name = name
    return node


def _prune_fixture(api):
    root = _group(api, "ProbeAssembly")
    group = _group(api, "ProbePart")
    require_success(api, root.add_child_node(group), "root.add_child_node")
    require_success(api, group.set_translation(_vector(api, 8.0, 1.0, 2.0)), "set_translation")
    keep = _sphere(api, "ProbeKeep", 0.0)
    discard = _sphere(api, "ProbeRemove", 8.0)
    for node in (keep, discard):
        require_success(api, group.add_child_node(node), "group.add_child_node")
    layer = api.AlLayer()
    require_success(api, layer.create("ProbeLayer"), "AlLayer.create")
    require_success(api, keep.set_layer(layer), "set_layer")
    shader = api.AlShader()
    require_success(api, shader.create(), "AlShader.create")
    shader.name = "ProbeMaterial"
    require_success(api, keep.surface().assign_shader(shader), "assign_shader")
    return keep, discard


def _surface(api, node):
    if node.type() == api.AlObjectType.SurfaceNodeType:
        return node.as_surface_node_ptr().surface()
    return None


def _matrix(api, result, operation):
    status, matrix = result
    require_success(api, status, operation)
    return matrix.to_list()


def _transforms(api, node):
    return [
        _matrix(api, node.local_transformation_matrix(), "local_transformation_matrix"),
        _matrix(api, node.global_transformation_matrix(), "global_transformation_matrix"),
    ]


def _layer_name(node):
    layer = node.layer()
    return layer.name if layer is not None else None


def _shader_names(api, node, surface):
    if surface is not None:
        return sorted(shader.name for shader in surface.get_shaders())
    node_type = node.type()
    if node_type == api.AlObjectType.ShellNodeType:
        geometry = node.as_shell_node_ptr().shell()
    elif node_type == api.AlObjectType.FaceNodeType:
        geometry = node.as_face_node_ptr().first_face()
    else:
        return []
    names = []
    shader = geometry.first_shader()
    while shader is not None:
        names.append(shader.name)
        following = geometry.next_shader(shader)
        if following is not None and following == shader:
            raise RuntimeError("shader traversal did not advance")
        shader = following
    return sorted(names)


def _snapshot(api, omitted=()):
    digests = {label: hashlib.sha256() for label in ("tree", "transforms", "layers", "shaders", "geometry")}
    counts = {label: 0 for label in digests}
    errors = {label: 0 for label in digests}
    omitted = set(omitted)
    surface_attempts = 0

    def record(label, index, value):
        try:
            encoded = json.dumps([index, value()], ensure_ascii=True, sort_keys=True).encode("ascii")
        except Exception:
            errors[label] += 1
            return
        digests[label].update(encoded + b"\n")
        counts[label] += 1

    for key, node in walk(api):
        if key in omitted:
            continue
        index = counts["tree"]
        encoded = json.dumps([len(key), node.name, node.type().name], ensure_ascii=True).encode("ascii")
        digests["tree"].update(encoded + b"\n")
        counts["tree"] += 1
        record("transforms", index, lambda: _transforms(api, node))
        record("layers", index, lambda: _layer_name(node))
        record("shaders", index, lambda: _shader_names(api, node, _surface(api, node)))
        if surface_attempts < 8 and node.type() == api.AlObjectType.SurfaceNodeType:
            surface_attempts += 1
            record("geometry", index, lambda: surface_data(api, _surface(api, node), world=True))
    return {
        label: [digests[label].hexdigest(), counts[label], errors[label]]
        for label in digests
    }


def verify_pruned_scene(api, work=None):
    return _snapshot(api)


def _store_file(api, output):
    store(api, output)
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("store did not create the requested .wire file")


def _prune(api, removals, output):
    expected = _snapshot(api, (key for key, _ in removals))
    for _, node in reversed(removals):
        require_success(api, node.delete_object(), "delete_object")
    _store_file(api, output)
    return {"expected": expected, "deleted": len(removals)}


def verify_prune_real(api, work=None):
    removals = []
    for key, node in walk(api):
        surface = _surface(api, node)
        if surface is not None and not surface.is_construction_history_resulting_surface():
            removals.append((key, node))
        if len(removals) == 3:
            break
    if not removals:
        return {"deleted": 0}
    return _prune(api, removals, work / PRUNED_WIRE)


def verify_prune_synthetic(api, work=None):
    _, discard = _prune_fixture(api)
    removals = [(key, node) for key, node in walk(api) if node == discard]
    if len(removals) != 1:
        raise RuntimeError("did not identify the synthetic removal target")
    return _prune(api, removals, work / SYNTHETIC_PRUNED_WIRE)


def verify_store_synthetic_subtree(api, work=None):
    keep, discard = _prune_fixture(api)
    expected = _snapshot(api, (key for key, node in walk(api) if node == discard))
    output = work / "p09-synthetic-subtree.wire"
    require_success(api, api.store(str(output), keep), "store(file, node)")
    return {"expected": expected, "deleted": 1}


def _compare_pruned(options, work, name, result):
    if not result["deleted"]:
        return "WARN", "No history-free NURBS surface was available to remove."
    recorded = result["expected"]
    reloaded = options.call_scene(work / name, "verify_pruned_scene")
    changed = [field for field in recorded if recorded[field] != reloaded[field]]
    read_errors = [field for field, (_, _, errors) in recorded.items() if errors]
    measured = f"removed={result['deleted']}; retained={recorded['tree'][1]}; sampled NURBS={recorded['geometry'][1]}"
    if changed:
        return "FAIL", f"{measured}; changed after reload: {', '.join(changed)}."
    if read_errors or not recorded["geometry"][1]:
        missing = ", ".join(read_errors or ["geometry"])
        return "WARN", f"{measured}; reload matched available fields; incomplete: {missing}."
    return "PASS", f"{measured}; structure, transforms, layers, shader assignments and sampled NURBS match."


def check_p09(api, options, work):
    outcomes = []
    cases = [("synthetic", None, "verify_prune_synthetic", SYNTHETIC_PRUNED_WIRE)]
    if options.real_wire is not None:
        cases.append(("real copy", options.real_wire, "verify_prune_real", PRUNED_WIRE))
    for label, source, reader, name in cases:
        source_copy = work / "p09-input-copy.wire" if source is not None else None
        try:
            if source_copy is not None:
                shutil.copyfile(source, source_copy)
            result = options.call_scene(source_copy, reader, work=work)
            status, detail = _compare_pruned(options, work, name, result)
        except Exception as exc:
            status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
        finally:
            if source_copy is not None:
                source_copy.unlink(missing_ok=True)
        outcomes.append((status, f"{label}: {detail}"))
    if options.real_wire is None:
        outcomes.append(("WARN", "Real-file pruning awaits --real-wire."))
    if any(status == "FAIL" for status, _ in outcomes):
        try:
            result = options.call_scene(None, "verify_store_synthetic_subtree", work=work)
            status, detail = _compare_pruned(options, work, "p09-synthetic-subtree.wire", result)
        except Exception as exc:
            status, detail = "FAIL", f"{type(exc).__name__}: {exc}"
        outcomes.append((status, f"Subtree-store fallback (synthetic): {detail}"))
    return _combined(outcomes)


def _combined(outcomes):
    severity = {"PASS": 0, "WARN": 1, "FAIL": 2}
    status = max((item[0] for item in outcomes), key=severity.__getitem__)
    items = [f"{item_status}: {detail}" for item_status, detail in outcomes]
    first = " | ".join(f"{item_status} {detail.split(';', 1)[0]}"
                       for item_status, detail in outcomes)
    return status, [first, *items]


def _history_targets(api, nodes):
    return [
        (key, node)
        for key, node in nodes
        if node.type() == api.AlObjectType.SurfaceNodeType and api.has_history(node)
    ]


def _name_path(nodes, key):
    return tuple(nodes[key[:depth]].name for depth in range(1, len(key) + 1))


def _surface_state(api, node):
    return [surface_data(api, _surface(api, node), world=True), _transforms(api, node)]


def _find_history_pair(api, targets, nodes):
    try:
        fillet_tool = api.AlToolSurfaceFillet
    except AttributeError:
        return None
    for key, node in targets[:24]:
        tool = fillet_tool()
        if tool.load_from_history(node) != api.AlStatusCode.Success:
            continue
        for source in tool.nodes:
            if source == node:
                continue
            for source_key, source_node in nodes.items():
                if source_node == source:
                    return key, source_key
    return None


def verify_history_input_action(api, work=None):
    nodes = dict(walk(api))
    pair = _find_history_pair(api, _history_targets(api, nodes.items()), nodes)
    if pair is None:
        return None
    target_key, source_key = pair
    target_path = _name_path(nodes, target_key)
    if sum(_name_path(nodes, key) == target_path for key in nodes) != 1:
        return None
    before = _surface_state(api, nodes[target_key])
    require_success(api, nodes[source_key].delete_object(), "delete_object(history input)")
    nodes = dict(walk(api))
    targets = [node for key, node in nodes.items() if _name_path(nodes, key) == target_path]
    if not targets:
        return {"target_retained": False}
    if len(targets) != 1 or _surface(api, targets[0]) is None:
        return {"target_retained": True, "comparison_available": False}
    node = targets[0]
    return {
        "target_retained": True,
        "comparison_available": True,
        "geometry_unchanged": _surface_state(api, node) == before,
        "history_retained": api.has_history(node),
    }


def verify_history_strip(api, work=None):
    nodes = list(walk(api))
    targets = _history_targets(api, nodes)
    if not targets:
        return "WARN", ["No NURBS surface with construction history was found."]
    key, node = targets[0]
    before = _surface_state(api, node)
    api.delete_history(node)
    after = dict(walk(api)).get(key)
    if after is None or _surface(api, after) is None:
        return "FAIL", ["The historical output could not be located after delete_history."]
    if _surface_state(api, after) != before or api.has_history(after):
        return "FAIL", ["delete_history changed the sampled output geometry or left history attached."]
    return "PASS", [f"Historical NURBS surfaces={len(targets)}; delete_history preserved one sampled output."]


def check_p10(api, options, work):
    if options.real_wire is None:
        return "WARN", ["Real-file construction-history checks await --real-wire."]
    status, details = options.call_scene(options.real_wire, "verify_history_strip")
    if status != "PASS":
        return status, details
    try:
        result = options.call_scene(options.real_wire, "verify_history_input_action")
    except Exception as exc:
        return "WARN", details + [f"Confirmed-input deletion check did not complete: {type(exc).__name__}: {exc}"]
    if result is None:
        return "WARN", details + ["Could not map a fillet history input with a unique output path."]
    if not result["target_retained"]:
        return "PASS", [details[0] + " Fillet input deletion removed the dependent output."]
    if not result["comparison_available"]:
        return "WARN", details + ["The mapped fillet output changed type or became ambiguous."]
    return "PASS", [
        f"{details[0]} Fillet input deleted; output retained; geometry unchanged={result['geometry_unchanged']}; "
        f"history retained={result['history_retained']}."
    ]


def verify_p11(api, work=None):
    return sorted(node.name for _, node in walk(api) if node.name == "ProbePath")


def verify_write_p11(api, work=None):
    _sphere(api, "ProbePath", 0.0)
    failures = {}
    destinations = [("English", _P11_REFERENCE)]
    destinations.extend((label, f"{name}-store.wire") for label, name in _P11_PATHS)
    for label, filename in destinations:
        try:
            _store_file(api, work / filename)
        except Exception as exc:
            failures[label] = f"{type(exc).__name__}: {exc}"
    return failures


def check_p11(api, options, work):
    failures = options.call_scene(None, "verify_write_p11", work=work)
    base = work / _P11_REFERENCE
    outcomes = []

    def verify_saved(path, label):
        signature = options.call_scene(path, "verify_p11")
        matched = signature == ["ProbePath"]
        detail = "verified" if matched else "synthetic model was missing after reload"
        outcomes.append(("PASS" if matched else "FAIL", f"{label}: {detail}."))

    if "English" in failures:
        outcomes.append(("FAIL", f"English store: {failures['English']}"))
        outcomes.append(("WARN", "Retrieve probes need the English reference file."))
    else:
        try:
            verify_saved(base, "English store and retrieve")
        except Exception as exc:
            outcomes.append(("FAIL", f"English retrieve: {type(exc).__name__}: {exc}"))

    for label, base_name in _P11_PATHS:
        for operation in ("retrieve", "store"):
            if operation == "retrieve" and "English" in failures:
                continue
            if operation == "store" and label in failures:
                outcomes.append(("FAIL", f"{label} store: {failures[label]}"))
                continue
            output = work / f"{base_name}-{operation}.wire"
            try:
                if operation == "store":
                    # Isolate storing to this path from retrieving from this path.
                    verify_path = work / f"verify-store-{label}.wire"
                    shutil.copyfile(output, verify_path)
                else:
                    shutil.copyfile(base, output)
                    verify_path = output
                verify_saved(verify_path, f"{label} {operation}")
            except Exception as exc:
                outcomes.append(("FAIL", f"{label} {operation}: {type(exc).__name__}: {exc}"))
    return _combined(outcomes)


def verify_color(api, work=None):
    return {
        node.name: [list(node.diag_color), _layer_name(node), _shader_names(api, node, _surface(api, node))]
        for _, node in walk(api)
        if node.name in _COLORS
    }


def verify_layer_symmetry(api, work=None):
    layer = api.AlLayer()
    require_success(api, layer.create("ProbeSymmetry"), "AlLayer.create")
    node = _sphere(api, "ProbeSymmetrySource", 8.0)
    require_success(api, node.set_layer(layer), "set_layer")

    def counts():
        nodes = [item for _, item in walk(api) if item.type() == api.AlObjectType.SurfaceNodeType]
        assigned, layer_only, _, _ = _layer_comparison(nodes, layer)
        return [len(nodes), assigned, layer_only]

    off = counts()
    if callable(layer.symmetric):
        require_success(api, api.set_layer_symmetry([layer], True), "set_layer_symmetry")
    else:
        layer.symmetric = True
    symmetric = layer.symmetric
    if not (symmetric() if callable(symmetric) else symmetric):
        raise ValueError("synthetic layer did not enable symmetry")
    return {"off": off, "on": counts()}


def verify_write_color(api, work=None):
    for x, (name, color) in enumerate(_COLORS.items()):
        node = _sphere(api, name, 5.0 * x)
        node.diag_color = color
    expected = verify_color(api)
    if {name: entry[0] for name, entry in expected.items()} != {name: list(color) for name, color in _COLORS.items()}:
        raise ValueError("Diagnostic colors did not read back in the live synthetic scene.")
    _store_file(api, work / COLOR_WIRE)
    return expected


def check_p15(api, options, work):
    expected = options.call_scene(None, "verify_write_color", work=work)
    actual = options.call_scene(work / COLOR_WIRE, "verify_color")
    if actual != expected:
        return "FAIL", ["Reload changed diagnostic colors, layer membership or shader assignments."]
    return "PASS", ["Two diagnostic colors survived store and reload with the original layers and shader assignments."]
