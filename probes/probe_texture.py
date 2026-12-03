"""Read and fingerprint the texture references of retained OpenModel surfaces."""

import hashlib
import json


MAX_TEXTURE_VISITS = 512
MAX_TEXTURE_DEPTH = 32


class _Incomplete(Exception):
    pass


def _read(operation, callback):
    try:
        return callback()
    except _Incomplete:
        raise
    except Exception as exc:
        raise _Incomplete(f"{operation}: {type(exc).__name__}") from None


def _digest(value):
    try:
        data = json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise _Incomplete(f"texture data encoding: {type(exc).__name__}") from None
    return hashlib.sha256(data.encode("ascii")).hexdigest()


def _same_node(first, second):
    return _read("native object equality", lambda: bool(first == second))


def _contains(nodes, target):
    return any(_same_node(node, target) for node in nodes)


def _textures(owner, api_name):
    siblings = []
    texture = _read(f"{api_name}.first_texture", lambda: owner.first_texture())
    while texture is not None:
        if _contains(siblings, texture):
            raise _Incomplete(f"{api_name}.next_texture: cycle")
        siblings.append(texture)
        yield texture
        texture = _read(f"{api_name}.next_texture", lambda: owner.next_texture(texture))


def inspect_textures(surfaces, dag_texture_nodes, transforms):
    """Compare retained shader bindings without placing model names in a report."""
    referenced = []
    visits = 0

    def signature(texture, ancestors):
        nonlocal visits
        visits += 1
        if visits > MAX_TEXTURE_VISITS or len(ancestors) >= MAX_TEXTURE_DEPTH:
            raise _Incomplete("texture graph traversal limit")
        if _contains(ancestors, texture):
            raise _Incomplete("texture graph: ancestor cycle")

        name = _read("AlTexture.name", lambda: texture.name)
        kind = _read("AlTexture.texture_type", lambda: texture.texture_type())
        fields = _read("AlTexture.mapped_fields", lambda: list(texture.mapped_fields()))
        filename = _read("AlTexture.filename", lambda: texture.filename())
        if (
            not isinstance(name, str) or not isinstance(kind, str)
            or any(not isinstance(field, str) for field in fields)
            or (filename is not None and not isinstance(filename, str))
        ):
            raise _Incomplete("AlTexture metadata: TypeError")

        node = _read("AlTexture.texture_node", lambda: texture.texture_node())
        matrix = None
        if node is not None:
            if not _contains(referenced, node):
                referenced.append(node)
            matrix = _read("AlTextureNode transforms", lambda: transforms(node))
            if matrix is None:
                raise _Incomplete("AlTextureNode transforms unavailable")

        children = sorted(signature(child, (*ancestors, texture)) for child in _textures(texture, "AlTexture"))
        return _digest([name, kind, sorted(fields), filename, matrix, children])

    try:
        surface_digests = []
        values = _read("retained surface list", lambda: list(surfaces))
        for identity, surface in values:
            shaders = _read("AlSurface.get_shaders", lambda: list(surface.get_shaders()))
            shader_digests = []
            for shader in shaders:
                name = _read("AlShader.name", lambda: shader.name)
                if not isinstance(name, str):
                    raise _Incomplete("AlShader.name: TypeError")
                textures = sorted(signature(texture, ()) for texture in _textures(shader, "AlShader"))
                shader_digests.append(_digest([name, textures]))
            surface_digests.append(_digest([identity, shader_digests]))
        nodes = _read("texture DAG node list", lambda: list(dag_texture_nodes))
        unreferenced = sum(not _contains(referenced, node) for node in nodes)
    except _Incomplete as exc:
        return {
            "complete": False, "digest": None, "referenced": len(referenced),
            "unreferenced": None, "reason": str(exc),
        }
    return {
        "complete": True, "digest": _digest(sorted(surface_digests)), "referenced": len(referenced),
        "unreferenced": unreferenced, "reason": None,
    }
