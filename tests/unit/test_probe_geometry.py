from math import hypot, sqrt
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "probes"))
from nurbs_ref import Axis, axis_options, evaluate
from setup_geometry import _subdiv_cage, _subdiv_limits, reservoir, trim_contains


class GeometryProbeTest(unittest.TestCase):
    def test_rational_quarter_cylinder(self):
        axes = (
            Axis(2, (0, 0, 0, 1, 1, 1), (0, 1, 2), "u"),
            Axis(1, (0, 0, 1, 1), (0, 1), "v"),
        )
        raw = tuple(
            ((x, y, 0, weight), (x, y, 2, weight))
            for x, y, weight in ((1, 0, 1), (1, 1, sqrt(0.5)), (0, 1, 1))
        )
        homogeneous = tuple(
            tuple((x * w, y * w, z * w, w) for x, y, z, w in column)
            for column in raw
        )
        for u in (0, 0.1, 0.5, 0.9, 1):
            point = evaluate(axes, raw, u, 0.3)
            equivalent = evaluate(axes, homogeneous, u, 0.3, homogeneous=True)
            self.assertAlmostEqual(hypot(*point[:2]), 1)
            self.assertAlmostEqual(point[2], 0.6)
            self.assertEqual(point, equivalent)

    def test_knot_reconstruction_and_boundary_classification(self):
        axes = list(axis_options(1, False, (1, 1), (), (0, 1)))
        self.assertEqual(len(axes), 1)
        self.assertEqual(axes[0].knots, (0, 0, 1, 1))
        boundary = [(-2, -2), (2, -2), (2, 2), (-2, 2)]
        hole = [(-1, -1), (1, -1), (1, 1), (-1, 1)]
        region = [[boundary, hole]]
        self.assertTrue(trim_contains((1.5, 0), region, 1e-6))
        self.assertFalse(trim_contains((0, 0), region, 1e-6))
        self.assertFalse(trim_contains((3, 0), region, 1e-6))
        self.assertIsNone(trim_contains((1, 0), region, 1e-6))

    def test_subdiv_cage_and_patch_validation(self):
        patch = SimpleNamespace(u_degree=lambda: 3, v_degree=lambda: 3)
        cage = SimpleNamespace(
            read_vertices=lambda: [0, 0, 0, 1, 0, 0, 1, 1, 0],
            read_face_vertex_counts=lambda: [3],
            read_face_vertex_indices=lambda: [0, 1, 2],
            read_creased_edges=lambda: [SimpleNamespace(crease_weight=0.625)],
            faces=lambda: iter([0]), limit_surface_count=lambda _: 1,
            limit_surfaces=lambda _: [patch],
        )
        self.assertEqual(_subdiv_cage(cage), (3, 1, [0.625]))
        self.assertEqual(_subdiv_limits(cage, 1), (1, {"SimpleNamespace": 1}))
        cage.limit_surface_count = lambda _: 2
        with self.assertRaises(ValueError):
            _subdiv_limits(cage, 1)

    def test_reservoir_is_bounded_and_repeatable(self):
        count, sample = reservoir(iter(range(500)), 20)
        self.assertEqual(count, 500)
        self.assertEqual(len(set(sample)), 20)
        self.assertEqual(reservoir(iter(range(500)), 20), (count, sample))
