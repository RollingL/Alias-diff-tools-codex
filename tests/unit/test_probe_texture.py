import sys
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "probes"))
import probe_texture


@dataclass(eq=True)
class NativeNode:
    native_id: int


class Owner:
    def __init__(self, name, textures=()):
        self.name = name
        self.children = list(textures)

    def first_texture(self):
        return self.children[0] if self.children else None

    def next_texture(self, current):
        index = self.children.index(current) + 1
        return self.children[index] if index < len(self.children) else None


class Texture(Owner):
    def __init__(self, name, node=None, *, filename=None, fields=("color",), textures=()):
        super().__init__(name, textures)
        self.node = node
        self._filename = filename
        self.fields = fields

    def texture_type(self):
        return "file" if self._filename is not None else "solid"

    def mapped_fields(self):
        return list(self.fields)

    def filename(self):
        return self._filename

    def texture_node(self):
        return self.node


def surface(*shaders):
    return SimpleNamespace(get_shaders=lambda: shaders)


def inspect(surfaces, nodes=(), transforms=lambda node: [node.native_id]):
    return probe_texture.inspect_textures(enumerate(surfaces), nodes, transforms)


class TextureProbeTest(unittest.TestCase):
    def test_texture_digest_binds_shader_to_the_surface_identity(self):
        first = surface(Owner("shader", [Texture("red", filename="red.jpg")]))
        second = surface(Owner("shader", [Texture("blue", filename="blue.jpg")]))
        before = inspect([first, second])
        after = inspect([second, first])
        self.assertTrue(before["complete"])
        self.assertNotEqual(before["digest"], after["digest"])

    def test_texture_node_reference_uses_native_equality(self):
        node = NativeNode(1)
        data = surface(Owner("shader", [Texture("texture", node)]))
        result = inspect([data], [NativeNode(1), NativeNode(2)])

        self.assertEqual(result["referenced"], 1)
        self.assertEqual(result["unreferenced"], 1)
        self.assertTrue(result["complete"])
        self.assertEqual(len(result["digest"]), 64)

    def test_nested_records_are_stable_under_order_and_detect_changes(self):
        leaf = Texture("file", filename="confidential/path.jpg")
        nested = Texture("solid", NativeNode(1), fields=("color", "normal"), textures=[leaf])
        peer = Texture("peer", filename="another/file.jpg")
        shader = Owner("shader", [nested, peer])
        data = surface(shader)
        initial = inspect([data], [NativeNode(1)])
        shader.children.reverse()
        nested.fields = tuple(reversed(nested.fields))
        self.assertEqual(inspect([data], [NativeNode(1)]), initial)

        for changed in ("filename", "owner", "transform"):
            with self.subTest(changed=changed):
                if changed == "filename":
                    leaf._filename = "confidential/changed.jpg"
                    actual = inspect([data])
                    leaf._filename = "confidential/path.jpg"
                elif changed == "owner":
                    nested.children = []
                    peer.children = [leaf]
                    actual = inspect([data])
                    peer.children = []
                    nested.children = [leaf]
                else:
                    actual = inspect([data], transforms=lambda node: [node.native_id + 1])
                self.assertTrue(actual["complete"])
                self.assertNotEqual(initial["digest"], actual["digest"])

    def test_shared_references_are_allowed_across_shaders(self):
        shared = Texture("shared", NativeNode(1))
        result = inspect(
            [surface(Owner("a", [shared]), Owner("b", [shared]))],
            [NativeNode(1)],
        )
        self.assertTrue(result["complete"])
        self.assertEqual(result["referenced"], 1)
        self.assertEqual(result["unreferenced"], 0)

    def test_missing_bindings_and_private_errors_are_incomplete(self):
        missing = inspect([surface(SimpleNamespace(name="private"))], [NativeNode(1)])
        self.assertEqual(missing["reason"], "AlShader.first_texture: AttributeError")
        self.assertFalse(missing["complete"])
        self.assertIsNone(missing["unreferenced"])
        self.assertIsNone(missing["digest"])

        def bad_transform(node):
            raise RuntimeError("Temporary file in a private directory")

        result = inspect(
            [surface(Owner("shader", [Texture("texture", NativeNode(1))]))],
            transforms=bad_transform,
        )
        self.assertEqual(result["reason"], "AlTextureNode transforms: RuntimeError")
        self.assertFalse(result["complete"])

    def test_cycles_and_traversal_limits_are_incomplete(self):
        root = Texture("root")
        root.children = [root]
        shader = Owner("shader", [root])
        self.assertEqual(inspect([surface(shader)])["reason"], "texture graph: ancestor cycle")

        root.children = []
        shader.next_texture = lambda current: current
        self.assertEqual(inspect([surface(shader)])["reason"], "AlShader.next_texture: cycle")

        root.children = [Texture("child")]
        with patch.object(probe_texture, "MAX_TEXTURE_VISITS", 1):
            self.assertEqual(inspect([surface(shader)])["reason"], "texture graph traversal limit")
