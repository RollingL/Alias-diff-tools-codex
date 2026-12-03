"""Test native Subdiv subtree store and reload in independent OpenModel scenes."""

import shutil
from collections import Counter
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

from probe_scene import _subdiv_data, _type_label, subdiv_geometry, surface_data, walk
from probe_texture import inspect_textures
from probe_writes import _digest, _layer_name, _store_file, _subtree_keys, _transforms
from setup_geometry import _subdiv_cage, _subdiv_limits


SUBDIV_WIRE = "p18-real-subdiv.wire"
_LIMIT_FACES = 3


def _patch_signature(api, subdiv, faces, texture_nodes):
    count, types = _subdiv_limits(subdiv, faces)
    patches = [
        (f"{face_index}/{patch_index}", patch)
        for face_index, face in enumerate(islice(subdiv.faces(), faces))
        for patch_index, patch in enumerate(subdiv.limit_surfaces(face))
    ]
    if len(patches) != count:
        raise ValueError("limit surface sample count is not repeatable")
    signature = {"patches": [count, dict(types)], "faces": faces}
    try:
        signature["geometry"] = _digest([surface_data(api, patch) for _, patch in patches]).hex()
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        signature["geometry_gap"] = type(exc).__name__
    try:
        assignments = [
            [key, [shader.name for shader in patch.get_shaders()]] for key, patch in patches
        ]
        signature["shaders"] = _digest(assignments).hex()
    except Exception as exc:
        signature["shader_gap"] = type(exc).__name__
    signature["textures"] = inspect_textures(patches, texture_nodes, lambda node: _transforms(api, node))
    return signature


def _snapshot(api, nodes, subdiv, subdiv_key, *, reloaded):
    paths = {(): ()}
    tree = []
    kinds = Counter()
    transforms = []
    layers = []
    texture_nodes = []
    for key, node in nodes:
        label = "SubdivNode" if key == subdiv_key else _type_label(node.type())
        path = paths[key[:-1]] + (node.name,)
        paths[key] = path
        if label == "TextureNodeType":
            if reloaded:
                texture_nodes.append(node)
            continue
        kinds[label] += 1
        tree.append([path, label])
        transforms.append(_transforms(api, node))
        layers.append(_layer_name(node))

    vertex_count, face_count, weights = _subdiv_cage(subdiv)
    vertices, face_sizes, indices, creases = _subdiv_data(subdiv)
    core = {
        "DAG paths/types": tree,
        "local/world transforms": transforms,
        "layers": layers,
        "cage vertices": vertices,
        "cage face topology": [face_sizes, indices],
        "crease assignments": sorted(creases),
    }
    result = {
        "core": {name: _digest(data).hex() for name, data in core.items()},
        "kinds": dict(kinds),
        "vertices": vertex_count,
        "faces": face_count,
        "creases": len(weights),
        "texture_nodes": len(texture_nodes),
    }
    try:
        result["limit"] = _patch_signature(api, subdiv, min(face_count, _LIMIT_FACES), texture_nodes)
    except Exception as exc:
        result["limit_gap"] = type(exc).__name__
    return result


def subdiv_store_real(api, work=None):
    root = nested = None
    for key, node in walk(api):
        subdiv = subdiv_geometry(api, node)
        if subdiv is None:
            continue
        candidate = (key, node, subdiv)
        if len(key) > 1:
            if nested is None:
                nested = candidate
            if subdiv.read_creased_edges():
                nested = candidate
                break
        elif root is None:
            root = candidate
    selected = nested or root
    if selected is None:
        return {"skip": "No native Subdiv node in the real .wire."}

    key, node, subdiv = selected
    included = _subtree_keys(key)
    ancestors = [(index, entry) for index, entry in walk(api) if index in included]
    expected = _snapshot(api, ancestors, subdiv, key, reloaded=False)
    _store_file(api, work / SUBDIV_WIRE, node)
    return {"expected": expected, "depth": len(key)}


def subdiv_read_reopened(api, work=None):
    nodes = list(walk(api))
    found = [
        (key, subdiv) for key, node in nodes if (subdiv := subdiv_geometry(api, node)) is not None
    ]
    if len(found) != 1:
        return {"subdiv_count": len(found), "dag_nodes": len(nodes)}
    key, subdiv = found[0]
    return _snapshot(api, nodes, subdiv, key, reloaded=True)


def _compare(expected, actual, depth):
    if "subdiv_count" in actual:
        return "FAIL", [f"Reload contains {actual['subdiv_count']} native Subdiv nodes among "
                        f"{actual['dag_nodes']} DAG entries; expected one native Subdiv."]

    detail = (f"Native Subdiv with {depth - 1} ancestor group(s); cage vertices "
              f"{expected['vertices']}/{actual['vertices']}, faces {expected['faces']}/{actual['faces']}, "
              f"crease entries {expected['creases']}/{actual['creases']}.")
    differences = [name for name in expected["core"] if expected["core"][name] != actual["core"][name]]
    lines = [detail]
    gaps = []
    if depth == 1:
        gaps.append("sample had no ancestor group")
    if expected["creases"] == 0:
        gaps.append("sample had no crease entries")
    old, new = expected.get("limit"), actual.get("limit")
    if old is None or new is None:
        error = expected.get("limit_gap") or actual.get("limit_gap")
        gaps.append(f"limit patches, shader assignments and textures unverified ({error})")
    else:
        if old["patches"] != new["patches"]:
            differences.append("sampled limit patch count/types")
        if "geometry" not in old or "geometry" not in new:
            gaps.append(f"sampled limit patch geometry unverified ({old.get('geometry_gap') or new.get('geometry_gap')})")
        elif old["geometry"] != new["geometry"]:
            differences.append("sampled limit patch geometry")
        if "shaders" in old and "shaders" in new:
            if old["shaders"] != new["shaders"]:
                differences.append("sampled shader assignments")
        else:
            gaps.append(f"sampled shader assignments unverified ({old.get('shader_gap') or new.get('shader_gap')})")
        old_textures, new_textures = old["textures"], new["textures"]
        if not old_textures["complete"] or not new_textures["complete"]:
            gaps.append(f"sampled texture bindings unverified ({old_textures['reason'] or new_textures['reason']})")
        elif old_textures["digest"] != new_textures["digest"]:
            differences.append("sampled texture bindings")
        elif new_textures["unreferenced"]:
            gaps.append(f"{new_textures['unreferenced']} texture DAG node(s) lack a sampled shader reference")
        if old["faces"] < expected["faces"]:
            gaps.append("remaining limit patches, shader assignments and textures outside sample")
        lines.append(f"Limit and shader sample: {old['faces']} of {expected['faces']} cage faces, "
                     f"{old['patches'][0]}/{new['patches'][0]} patches; reload texture DAG nodes "
                     f"{actual['texture_nodes']}.")

    if gaps:
        lines.append("Coverage gaps: " + ", ".join(gaps) + ".")
    if differences:
        lines.insert(0, "Reload changed " + ", ".join(differences) + ".")
        if expected["kinds"] != actual["kinds"]:
            lines.append(f"DAG kinds before/after: {expected['kinds']}/{actual['kinds']}.")
        return "FAIL", lines
    lines.insert(0, "Reload preserved the native Subdiv, ancestor paths, transforms, layer and full cage.")
    return ("WARN" if gaps else "PASS"), lines


def check_p18(api, options, work):
    if options.real_wire is None:
        return "WARN", ["Native Subdiv export awaits --real-wire."]
    try:
        with TemporaryDirectory(prefix="p18-source-", dir=work) as temp:
            source = Path(temp) / "source.wire"
            shutil.copyfile(options.real_wire, source)
            stored = options.call_scene(source, "subdiv_store_real", work=work)
    except Exception as exc:
        return "FAIL", [f"Native Subdiv store/inspection failed ({type(exc).__name__}): {exc}"]
    if "skip" in stored:
        return "WARN", [stored["skip"]]
    try:
        reloaded = options.call_scene(work / SUBDIV_WIRE, "subdiv_read_reopened", work=work)
    except Exception as exc:
        return "FAIL", [f"Native Subdiv reload/inspection failed ({type(exc).__name__}): {exc}"]
    return _compare(stored["expected"], reloaded, stored["depth"])
