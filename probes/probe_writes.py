"""OpenModel write probes. Each reader runs in a fresh scene process."""

import hashlib
import json
import os
import shutil
from collections import Counter

from probe_runtime import require_success
from probe_scene import _layer_comparison, _type_label, retrieve, store, subdiv_geometry, surface_data, walk
from probe_texture import inspect_textures
from setup_geometry import TRIM_SAMPLE_FRACTIONS, _parameter_axes, read_surface, sample_parameters


SYNTHETIC_PRUNED_WIRE = "p09-synthetic-pruned.wire"
SYNTHETIC_SUBTREE_WIRE = "p09-synthetic-subtree.wire"
REAL_SUBTREE_WIRE = "p09-real-subtree.wire"
REAL_MERGED_WIRE = "p09-real-merged.wire"
TRIMMED_WIRE = "p19-real-trimmed.wire"
_SPLIT_WIRES = ("p09-split-first.wire", "p09-split-second.wire")
P09_ARTIFACTS = "p09-artifacts.json"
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


def _digest(data):
    return hashlib.sha256(json.dumps(
        data, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":"),
    ).encode("ascii")).digest()


def _sequence_digest(records):
    digest = hashlib.sha256()
    for value in records:
        digest.update(value)
    return digest.hexdigest()


def _cv_sample(api, node):
    surface = _surface(api, node)
    data = read_surface(api, surface, world=True)
    trimmed = bool(surface.trimmed())
    return [data.points, data.degrees, data.forms, data.multiplicities, data.real_knots, trimmed], trimmed


def _snapshot(api, omitted=(), included=None, *, omit_textures=False):
    # Keys index the traversal under test. Names and kind identify the content across traversals.
    paths = {(): ()}
    tree = []
    identity_counts = Counter()
    kinds = Counter()
    fields = {name: [] for name in ("transforms", "layers", "shaders", "attributes")}
    errors = Counter()
    surface_keys = {}
    omitted = set(omitted)

    for key, node in walk(api):
        path = paths[key[:-1]] + (node.name,)
        paths[key] = path
        if key in omitted or included is not None and key not in included:
            continue
        kind = node.type()
        label = "SubdivNode" if subdiv_geometry(api, node, kind) is not None else _type_label(kind)
        if omit_textures and label == "TextureNodeType":
            continue
        identity = _digest([path, label])
        tree.append(identity)
        identity_counts[identity] += 1
        kinds[label] += 1
        if kind == api.AlObjectType.SurfaceNodeType:
            surface_keys[identity] = key

        values = []
        for field, reader in (
            ("transforms", lambda: _transforms(api, node)),
            ("layers", lambda: _layer_name(node)),
            ("shaders", lambda: _shader_names(api, node, _surface(api, node))),
        ):
            try:
                value = _digest(reader())
            except Exception:
                errors[field] += 1
            else:
                values.append(value)
                fields[field].append(identity + value)
        if len(values) == 3:
            fields["attributes"].append(identity + b"".join(values))
        else:
            errors["attributes"] += 1

    # Pick by path and kind, so reversing the DAG cannot change the CV sample.
    wanted = sorted(identity for identity in surface_keys if identity_counts[identity] == 1)[:8]
    sample_keys = {surface_keys[identity]: identity.hex() for identity in wanted}
    samples = {}
    trimmed_samples = 0
    if sample_keys:
        for key, node in walk(api):
            identity = sample_keys.get(key)
            if identity is None:
                continue
            try:
                data, trimmed = _cv_sample(api, node)
                samples[identity] = _digest(data).hex()
                trimmed_samples += trimmed
            except Exception:
                errors["sampled CVs"] += 1
            if len(samples) + errors["sampled CVs"] == len(sample_keys):
                break
    return {
        "total": len(tree),
        "kinds": dict(sorted(kinds.items())),
        "duplicate_paths": sum(count > 1 for count in identity_counts.values()),
        "ordered_tree": _sequence_digest(tree),
        "tree": _sequence_digest(sorted(tree)),
        "fields": {name: _sequence_digest(sorted(values)) for name, values in fields.items()},
        "sample_targets": len(wanted),
        "cv_samples": samples,
        "trimmed_samples": trimmed_samples,
        "errors": dict(errors),
    }


def verify_pruned_scene(api, work=None):
    return _snapshot(api)


def _subtree_signature(api, included=None):
    core = _snapshot(api, included=included, omit_textures=True)
    surfaces = []
    texture_nodes = []
    paths = {(): ()}
    for key, node in walk(api):
        path = paths[key[:-1]] + (node.name,)
        paths[key] = path
        label = _type_label(node.type())
        if included is None and label == "TextureNodeType":
            texture_nodes.append(node)
        if label == "SurfaceNodeType" and (included is None or key in included):
            surfaces.append((_digest(path).hex(), _surface(api, node)))
    textures = inspect_textures(surfaces, texture_nodes, lambda node: _transforms(api, node))
    return {"core": core, "texture_nodes": len(texture_nodes), "textures": textures}


def verify_reloaded_subtree(api, work=None):
    return _subtree_signature(api)


def _subtree_keys(*keys):
    return {key[:depth] for key in keys for depth in range(1, len(key) + 1)}


def _store_file(api, output, node=None):
    if node is None:
        store(api, output)
    else:
        if os.path.lexists(output):
            raise FileExistsError("probe store destination must be new")
        require_success(api, api.store(str(output), node), "store(file, node)")
    if not output.is_file() or output.stat().st_size == 0:
        raise RuntimeError("store did not create the requested .wire file")


def _prune(api, removals, output):
    expected = _snapshot(api, (key for key, _ in removals))
    for _, node in reversed(removals):
        require_success(api, node.delete_object(), "delete_object")
    memory = _snapshot(api)
    result = {"expected": expected, "memory": memory, "deleted": len(removals)}
    try:
        _store_file(api, output)
    except Exception as exc:
        result["store_error"] = f"{type(exc).__name__}: {exc}"
    else:
        result["stored"] = _snapshot(api)
    return result


def verify_prune_synthetic(api, work=None):
    _, discard = _prune_fixture(api)
    removals = [(key, node) for key, node in walk(api) if node == discard]
    if len(removals) != 1:
        raise RuntimeError("did not identify the synthetic removal target")
    return _prune(api, removals, work / SYNTHETIC_PRUNED_WIRE)


def verify_store_synthetic_subtree(api, work=None):
    keep, _ = _prune_fixture(api)
    key = next(key for key, node in walk(api) if node == keep)
    return _store_leaf(api, key, keep, work / SYNTHETIC_SUBTREE_WIRE)


def _store_leaf(api, key, node, output, *, verify_textures=False):
    included = _subtree_keys(key)
    expected = (_subtree_signature(api, included) if verify_textures else _snapshot(api, included=included))
    result = {"expected": expected, "verify_textures": verify_textures}
    try:
        _store_file(api, output, node)
    except Exception as exc:
        result["store_error"] = f"{type(exc).__name__}: {exc}"
    return result


def _history_free_surfaces(api):
    for key, node in walk(api):
        surface = _surface(api, node)
        if surface is not None and not surface.is_construction_history_resulting_surface():
            yield key, node


def verify_store_real_subtree(api, work=None):
    root_leaf = None
    for key, node in _history_free_surfaces(api):
        if len(key) > 1:
            return _store_leaf(api, key, node, work / REAL_SUBTREE_WIRE, verify_textures=True)
        if root_leaf is None:
            root_leaf = (key, node)
    if root_leaf is not None:
        return _store_leaf(api, *root_leaf, work / REAL_SUBTREE_WIRE, verify_textures=True)
    return {"skip": "No history-free NURBS leaf was available for the real subtree store."}


def _trim_occupancy(api, surface):
    if not surface.trimmed():
        return {"trimmed": False}
    try:
        axes = _parameter_axes(read_surface(api, surface))
        points = [bool(surface.is_point_active(u, v))
                  for _, _, u, v in sample_parameters(axes, TRIM_SAMPLE_FRACTIONS)]
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        return {"trimmed": True, "gap": type(exc).__name__}
    return {"trimmed": True, "domain": [list(axis.domain) for axis in axes], "points": points}


def verify_store_trimmed_leaf(api, work=None):
    measured = 0
    selected = None
    for key, node in _history_free_surfaces(api):
        surface = _surface(api, node)
        if not surface.trimmed():
            continue
        occupancy = _trim_occupancy(api, surface)
        measured += 1
        points = occupancy.get("points", [])
        if selected is None or (points and "points" not in selected[2]):
            selected = (key, node, occupancy)
        if any(points) and not all(points):
            selected = (key, node, occupancy)
            break
        if measured == 12:
            break
    if selected is None:
        return {"skip": "No history-free trimmed NURBS leaf in the real model."}
    key, node, occupancy = selected
    return {**_store_leaf(api, key, node, work / TRIMMED_WIRE, verify_textures=True),
            "occupancy": occupancy}


def verify_reloaded_trimmed_leaf(api, work=None):
    surfaces = [_surface(api, node) for _, node in walk(api) if node.type() == api.AlObjectType.SurfaceNodeType]
    return {"subtree": _subtree_signature(api),
            "occupancy": _trim_occupancy(api, surfaces[0]) if len(surfaces) == 1 else {}}


def _compare_trim_occupancy(before, after):
    if not after.get("trimmed"):
        return "FAIL", "Reload lost the single trimmed surface."
    if "points" not in before or "points" not in after:
        return "WARN", f"Native UV occupancy unverified ({before.get('gap') or after.get('gap')})."
    if before["domain"] != after["domain"]:
        return "FAIL", "Reload changed the sampled UV domain."
    changed = sum(a != b for a, b in zip(before["points"], after["points"], strict=True))
    active, total = sum(before["points"]), len(before["points"])
    if changed:
        return "FAIL", f"Reload changed {changed}/{total} native UV occupancy samples."
    return "WARN", (f"Native UV occupancy agrees at {total} points ({active} active, "
                    f"{total - active} inactive). Exact trim loops remain unverified.")


def check_p19(api, options, work):
    stored = options.call_scene(options.real_wire, "verify_store_trimmed_leaf", work=work)
    if "skip" in stored:
        return "WARN", [stored["skip"]]
    if "store_error" in stored:
        return "FAIL", ["Trimmed leaf store failed: " + stored["store_error"]]
    reopened = options.call_scene(work / TRIMMED_WIRE, "verify_reloaded_trimmed_leaf")
    subtree, detail = _subtree_phase(stored["expected"], reopened["subtree"])
    occupancy, summary = _compare_trim_occupancy(stored["occupancy"], reopened["occupancy"])
    if subtree == "FAIL":
        return "FAIL", ["Trimmed leaf reload changed the subtree.", summary, *detail]
    return occupancy, [summary, *detail]


def verify_store_real_split(api, work=None):
    first_by_parent = {}
    for key, node in _history_free_surfaces(api):
        if len(key) < 2:
            continue
        previous = first_by_parent.setdefault(key[:-1], (key, node))
        if previous[0] == key:
            continue
        first_key, first_node = previous
        if first_node.name == node.name:
            continue
        expected = _subtree_signature(api, _subtree_keys(first_key, key))
        for filename, leaf in zip(_SPLIT_WIRES, (first_node, node), strict=True):
            _store_file(api, work / filename, leaf)
        return {"expected": expected}
    return {"skip": "No two history-free sibling surfaces were available."}


def verify_merge_real_split(api, work=None):
    retrieve(api, work / _SPLIT_WIRES[1])
    combined = _subtree_signature(api)
    _store_file(api, work / REAL_MERGED_WIRE)
    return combined


def _subtree_phase(before, after):
    status, core_detail = _phase(before["core"], after["core"])
    old, new = before["textures"], after["textures"]
    resources = after["texture_nodes"]
    if new["unreferenced"]:
        texture_status = "FAIL"
        texture_detail = f"{new['unreferenced']} texture DAG node(s) lack a retained shader reference"
    elif not old["complete"] or not new["complete"]:
        texture_status = "WARN"
        texture_detail = f"ownership/parameters unverified ({old.get('reason') or new.get('reason') or 'binding incomplete'})"
    elif old["digest"] != new["digest"]:
        texture_status = "FAIL"
        texture_detail = "shader texture bindings or parameters changed"
    elif resources != new["referenced"]:
        texture_status = "WARN"
        texture_detail = "bindings match, but the DAG count differs from the associated texture count"
    else:
        texture_status = "PASS"
        texture_detail = f"bindings match; {new['referenced']} referenced texture node(s)"
    final = max((status, texture_status), key=("PASS", "WARN", "FAIL").index)
    return final, [f"core {status}: {core_detail}", f"textures {texture_status}: DAG {resources}, {texture_detail}"]


def _phase(before, after):
    tree_changed = before["tree"] != after["tree"]
    changed = ["tree paths/kinds"] if tree_changed else []
    gaps = set(before["errors"]) | set(after["errors"])
    if not tree_changed:
        fields = [field for field in before["fields"] if field not in gaps
                  and before["fields"][field] != after["fields"][field]]
        if "attributes" in fields and len(fields) > 1:
            fields.remove("attributes")
        changed.extend(fields)
    old_samples, new_samples = before["cv_samples"], after["cv_samples"]
    shared = old_samples.keys() & new_samples.keys()
    if any(old_samples[key] != new_samples[key] for key in shared):
        changed.append("sampled world CVs")
    measured = f"nodes {before['total']}/{after['total']}, CVs {len(shared)}/{before['sample_targets']}"
    if changed:
        outcome = "changed " + ", ".join(changed)
        if tree_changed:
            kind_changes = [
                f"{name} {before['kinds'].get(name, 0)}/{after['kinds'].get(name, 0)}"
                for name in sorted(before["kinds"].keys() | after["kinds"].keys())
                if before["kinds"].get(name, 0) != after["kinds"].get(name, 0)
            ]
            if kind_changes:
                outcome += f" ({', '.join(kind_changes)})"
        return "FAIL", f"{measured}, {outcome}"

    if not shared or len(shared) != before["sample_targets"] or len(shared) != after["sample_targets"]:
        gaps.add("sampled CV coverage")
    if before["duplicate_paths"] or after["duplicate_paths"]:
        gaps.add(f"duplicate paths {before['duplicate_paths']}/{after['duplicate_paths']}")
    if before["trimmed_samples"] or after["trimmed_samples"]:
        gaps.add("sampled trim loops unverified")
    reordered = before["ordered_tree"] != after["ordered_tree"]
    detail = f"{measured}, traversal reordered" if reordered else f"{measured}, checked records match"
    if gaps:
        detail += ", incomplete " + ", ".join(sorted(gaps))
    return ("WARN" if reordered or gaps else "PASS"), detail


def _compare_pruned(options, work, name, result, artifacts):
    if "skip" in result:
        return "WARN", [result["skip"]]
    if result.get("deleted") == 0:
        return "WARN", ["No history-free NURBS surface was available to remove."]
    if result.get("verify_textures"):
        if "store_error" in result:
            return "FAIL", ["store failed: " + result["store_error"]]
        try:
            restored = options.call_scene(work / name, "verify_reloaded_subtree")
        except Exception as exc:
            artifacts[name] = "FAIL"
            return "FAIL", [f"reload failed: {type(exc).__name__}: {exc}"]
        status, details = _subtree_phase(result["expected"], restored)
        artifacts[name] = status
        return status, details
    previous = result["expected"]
    measured = f"removed={result['deleted']}" if "deleted" in result else "single leaf + ancestors"
    outcomes = []
    details = [measured]
    for phase, label in (("memory", "after delete"), ("stored", "after store")):
        if phase in result:
            current = result[phase]
            status, detail = _phase(previous, current)
            outcomes.append(status)
            details.append(f"{label} {status}: {detail}")
            previous = current
    if "store_error" in result:
        details.append("store failed: " + result["store_error"])
        return "FAIL", details
    try:
        reloaded = options.call_scene(work / name, "verify_pruned_scene")
    except Exception as exc:
        artifacts[name] = "FAIL"
        details.append(f"reload failed: {type(exc).__name__}: {exc}")
        return "FAIL", details

    status, detail = _phase(previous, reloaded)
    outcomes.append(status)
    details.append(f"reload {status}: {detail}")
    artifacts[name] = max(outcomes, key=("PASS", "WARN", "FAIL").index)
    return artifacts[name], details


def check_p09(api, options, work):
    outcomes = []
    artifacts = {}

    def run_case(label, source, reader, name):
        try:
            result = options.call_scene(source, reader, work=work)
            status, detail = _compare_pruned(options, work, name, result, artifacts)
        except Exception as exc:
            status, detail = "FAIL", [f"{type(exc).__name__}: {exc}"]
        outcomes.append((label, status, detail))
        return status

    synthetic = run_case("synthetic", None, "verify_prune_synthetic", SYNTHETIC_PRUNED_WIRE)
    if options.real_wire is None:
        outcomes.append(("real subtree", "WARN", ["Real subtree store awaits --real-wire."]))
    else:
        source_copy = work / "p09-input-copy.wire"
        try:
            shutil.copyfile(options.real_wire, source_copy)
            run_case("real subtree", source_copy, "verify_store_real_subtree", REAL_SUBTREE_WIRE)
            status, details = _check_real_merge(options, source_copy, work, artifacts)
            outcomes.append(("real merge", status, details))
        except Exception as exc:
            outcomes.append(("real subtree", "FAIL", [f"{type(exc).__name__}: {exc}"]))
        finally:
            source_copy.unlink(missing_ok=True)
    if synthetic != "PASS":
        run_case("synthetic subtree fallback", None, "verify_store_synthetic_subtree", SYNTHETIC_SUBTREE_WIRE)
    (work / P09_ARTIFACTS).write_text(json.dumps(artifacts, indent=2) + "\n", encoding="utf-8")
    status = max((status for _, status, _ in outcomes), key=("PASS", "WARN", "FAIL").index)
    summary = " | ".join(f"{label} {status}" for label, status, _ in outcomes)
    priority = sorted(outcomes, key=lambda item: not item[0].startswith("real"))
    details = [f"{label}: {line}" for label, _, lines in priority for line in lines]
    return status, [summary, *details]


def _check_real_merge(options, source, work, artifacts):
    try:
        split = options.call_scene(source, "verify_store_real_split", work=work)
        if "skip" in split:
            return "WARN", [split["skip"]]
        combined = options.call_scene(work / _SPLIT_WIRES[0], "verify_merge_real_split", work=work)
        memory_status, memory = _subtree_phase(split["expected"], combined)
        reloaded = options.call_scene(work / REAL_MERGED_WIRE, "verify_reloaded_subtree")
        reload_status, reload = _subtree_phase(split["expected"], reloaded)
    except Exception as exc:
        return "FAIL", [f"{type(exc).__name__}: {exc}"]
    status = max((memory_status, reload_status), key=("PASS", "WARN", "FAIL").index)
    artifacts[REAL_MERGED_WIRE] = status
    return status, [f"union in memory {memory_status}: {memory[0]}",
                    f"union after reload {reload_status}: {reload[0]}", reload[1]]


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
