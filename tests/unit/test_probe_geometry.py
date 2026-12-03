from math import hypot, sqrt
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "probes"))
from nurbs_ref import Axis, axis_options, evaluate
from setup_geometry import (
    CvGridError, _subdiv_cage, _subdiv_limits, check_p05, compare_cv_access, read_surface,
    reservoir, trim_contains,
)


def fake_point(u, v, *, world=False):
    return SimpleNamespace(x=10 * u + v + (3 if world else 0), y=u - v, z=u * v, w=1 + 0.25 * v)


class FakeSurface:
    def __init__(self, *, reported=(0, 0)):
        self.reported = reported
        self.indexed_reads = []

    def u_number_of_cvs(self):
        return 2

    def v_number_of_cvs(self):
        return 3

    def u_degree(self):
        return 1

    v_degree = u_degree

    def u_form(self):
        return SimpleNamespace(name="Open")

    v_form = u_form

    def u_knot_vector(self):
        return [0.0, 1.0]

    def v_knot_vector(self):
        return [0.0, 0.5, 1.0]

    real_u_knot_vector = u_knot_vector
    real_v_knot_vector = v_knot_vector

    def get_cv(self, u, v):
        index = (u, v) if self.reported is None else self.reported
        return SimpleNamespace(
            u_index=lambda: index[0], v_index=lambda: index[1],
            unaffected_position=lambda: (0, fake_point(u, v)),
            world_position=lambda: (0, fake_point(u, v, world=True)),
            multiplicity_in_u=lambda: 1 + u, multiplicity_in_v=lambda: 1,
        )

    def get_cv_pos(self, u, v):
        self.indexed_reads.append((u, v))
        return fake_point(u, v)

    def iter_cvs_v(self):
        return (self.get_cv(u, v) for u in range(2) for v in range(3))

    def iter_cvs_u(self):
        return (self.get_cv(u, v) for v in range(3) for u in range(2))


FAKE_API = SimpleNamespace(AlStatusCode=SimpleNamespace(Success=0))


class GeometryProbeTest(unittest.TestCase):
    def test_duplicate_cv_indices_use_corroborated_v_fast_grid_and_keep_weights(self):
        surface = FakeSurface()
        data = read_surface(FAKE_API, surface)
        self.assertEqual(data.cv_index_issue, "duplicate index")
        self.assertEqual(data.cv_access, "V-fast + indexed XYZ")
        self.assertEqual(surface.indexed_reads, [(u, v) for u in range(2) for v in range(3)])
        self.assertEqual(data.multiplicities, ((1, 2), (1, 1, 1)))
        self.assertEqual(data.points[1][2], (12, -1, 2, 1.5))
        world = read_surface(FAKE_API, surface, world=True)
        self.assertEqual(world.points[1][2], (15, -1, 2, 1.5))
        self.assertEqual(compare_cv_access(FAKE_API, surface, data), (True, True))

    def test_wrong_iterator_positions_use_corroborated_direct_grid(self):
        surface = FakeSurface(reported=(-1, -1))
        surface.iter_cvs_v = lambda: iter([surface.get_cv(0, 0)] * 6)
        data = read_surface(FAKE_API, surface)
        self.assertEqual(data.cv_index_issue, "index out of range")
        self.assertEqual(data.cv_access, "get_cv + indexed XYZ")
        self.assertEqual(data.points[0][2], (2, -2, 0, 1.5))

    def test_incomplete_v_iterator_uses_u_fast_transposed_grid(self):
        surface = FakeSurface()
        cv_accessor = surface.get_cv
        surface.iter_cvs_v = lambda: iter([cv_accessor(0, 0)])
        surface.iter_cvs_u = lambda: (cv_accessor(u, v) for v in range(3) for u in range(2))
        surface.get_cv = None
        data = read_surface(FAKE_API, surface)
        self.assertEqual(data.cv_index_issue, "V-iterator CV count 1/6")
        self.assertEqual(data.cv_access, "U-fast + indexed XYZ")
        self.assertEqual(data.points[1][2], (12, -1, 2, 1.5))

    def test_declared_order_is_rejected_when_indexed_positions_disagree(self):
        surface = FakeSurface()
        repeated = surface.get_cv(0, 0)
        surface.iter_cvs_v = lambda: iter([repeated] * 6)
        surface.iter_cvs_u = None
        surface.get_cv = None
        with self.assertRaisesRegex(CvGridError, "duplicate index"):
            read_surface(FAKE_API, surface)

    def test_trimmed_surface_reports_occupancy_without_claiming_loop_validation(self):
        surface = FakeSurface(reported=None)
        surface.trimmed = lambda: True
        surface.is_point_active = lambda u, v: u < 0.5
        surface.get_curves_on_surface = lambda: [object(), object()]
        with patch("setup_geometry.retrieve"), patch("setup_geometry.surfaces", return_value=[((0,), surface)]):
            status, lines = check_p05(FAKE_API, SimpleNamespace(real_wire=Path("example.wire")), None)
        self.assertEqual(status, "WARN")
        self.assertTrue(any("0/1 compared using UV loops" in line for line in lines))
        self.assertIn("Trim binding missing: first_trim_region=1", lines)
        self.assertTrue(any("active=45, inactive=36; COS inventory=1 surfaces/2 entries." in line for line in lines))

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
