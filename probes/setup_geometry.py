"""P03, P05 and P13 geometry checks for an initialized OpenModel process."""

from collections import Counter
from dataclasses import dataclass
from itertools import islice, product
from math import dist, hypot, isfinite
from random import Random

from nurbs_ref import axis_options, evaluate
from probe_runtime import require_success
from probe_scene import retrieve, subdiv_geometry, surfaces, walk


MM_PER_CM = 10.0  # Internal geometry units documented by AlUnits.
SPHERE_CENTER = (2.0, -1.0, 4.0)
RADIUS = 5.0
POSITION_EPSILON = 1e-9


@dataclass
class SurfaceData:
    points: tuple
    degrees: tuple
    forms: tuple
    multiplicities: tuple
    real_knots: tuple
    raw_knots: tuple

    def axes(self):
        return tuple(tuple(axis_options(
            degree, "periodic" in form.lower(), multiples, real, raw,
        )) for degree, form, multiples, real, raw in zip(
            self.degrees, self.forms, self.multiplicities, self.real_knots, self.raw_knots,
        ))


def xyz(point):
    return point.x, point.y, point.z


def make_point(point_type, *values):
    try:
        return point_type(*values)
    except TypeError:
        point = point_type()
        for name, value in zip("xyzw", values):
            setattr(point, name, value)
        return point


def named_enum(enum, word):
    member = next((member for name, member in enum.__members__.items()
                   if word in name.lower()), None)
    if member is None:
        raise ValueError(f"{enum.__name__} lacks the {word} member")
    return member


def read_cv(api, cv, *, world=False):
    if world:
        status, position = cv.world_position()
    else:
        status, position = cv.unaffected_position()
    require_success(api, status, "CV position")
    values = (*xyz(position), position.w)
    if not all(map(isfinite, values)) or values[3] == 0.0:
        raise ValueError("invalid CV coordinates or weight")
    return values


def read_surface(api, surface):
    u_count, v_count = surface.u_number_of_cvs(), surface.v_number_of_cvs()
    if u_count < 1 or v_count < 1:
        raise ValueError("invalid surface CV counts")
    points = [[None] * v_count for _ in range(u_count)]
    u_multiples, v_multiples = [None] * u_count, [None] * v_count
    for cv in surface.iter_cvs_v():
        u, v = cv.u_index(), cv.v_index()
        if not (0 <= u < u_count and 0 <= v < v_count) or points[u][v] is not None:
            raise ValueError("CV iterator returned a duplicate or invalid index")
        points[u][v] = read_cv(api, cv)
        for offset, values, getter in ((u, u_multiples, cv.multiplicity_in_u),
                                       (v, v_multiples, cv.multiplicity_in_v)):
            if values[offset] is None:
                values[offset] = getter()

    if any(cv is None for row in points for cv in row):
        raise ValueError("CV iterator did not cover the declared grid")
    return SurfaceData(
        tuple(map(tuple, points)),
        (surface.u_degree(), surface.v_degree()),
        (surface.u_form().name, surface.v_form().name),
        (tuple(u_multiples), tuple(v_multiples)),
        (tuple(surface.real_u_knot_vector()), tuple(surface.real_v_knot_vector())),
        (tuple(surface.u_knot_vector()), tuple(surface.v_knot_vector())),
    )


def make_surface(api, shape):
    surface = api.AlSurface()
    if shape == "sphere":
        status = surface.create_sphere(make_point(api.Vec3, *SPHERE_CENTER), RADIUS)
    elif shape == "cylinder":
        status = surface.create_cylinder(
            make_point(api.Vec3, 2.0, -1.0, 0.0), make_point(api.Vec3, 2.0, -1.0, 6.0), RADIUS,
        )
    else:
        form = named_enum(api.AlCurveFormType, "open")
        cvs = [[make_point(api.ControlPoint, 2.0 + 3 * u, -1.0 + 5 * v, 4.0 + u * v, 1.0)
                for v in range(2)] for u in range(2)]
        knots = [0.0, 0.0, 1.0, 1.0]
        status = surface.create(1, 1, form, form, knots, knots, 2, 2, cvs)
    require_success(api, status, f"create {shape}")
    node = api.AlSurfaceNode()
    require_success(api, node.create(surface), f"attach {shape} to a DAG node")
    return surface, node


def sample_parameters(axes, fractions):
    for a, b in product(fractions, repeat=2):
        uv = tuple(low + fraction * (high - low)
                   for (low, high), fraction in zip((axis.domain for axis in axes), (a, b)))
        yield a, b, *uv


def analytic_error(shape, point, u_fraction, v_fraction):
    if shape == "sphere":
        return abs(dist(point, SPHERE_CENTER) - RADIUS)
    if shape == "cylinder":
        radial = hypot(point[0] - 2.0, point[1] + 1.0)
        return max(abs(radial - RADIUS), -point[2], point[2] - 6.0)
    expected = (2.0 + 3 * u_fraction, -1.0 + 5 * v_fraction, 4.0 + u_fraction * v_fraction)
    return dist(point, expected)


def try_conventions(api, surface, data, shape):
    outcomes = []
    weighted = any(abs(cv[3] - 1.0) > 1e-12 for row in data.points for cv in row)
    fractions = (0.0, 0.079, 0.215, 0.407, 0.593, 0.785, 0.921, 1.0)
    can_compare = hasattr(api, "surface_eval_point") and hasattr(api, "UV")
    for axes, homogeneous in product(product(*data.axes()), (False, True) if weighted else (False,)):
        error, eval_error = 0.0, None
        samples = []
        try:
            for uf, vf, u, v in sample_parameters(axes, fractions):
                point = evaluate(axes, data.points, u, v, homogeneous=homogeneous)
                samples.append((u, v, point))
                error = max(error, analytic_error(shape, point, uf, vf) * MM_PER_CM)
        except (ValueError, OverflowError):
            continue
        extents = [max(point[i] for _, _, point in samples) - min(point[i] for _, _, point in samples)
                   for i in range(3)]
        if shape != "plain" and min(extents) < min(RADIUS, 6.0) / 2:
            continue
        if can_compare and error < POSITION_EPSILON:
            try:
                distances = [dist(point, xyz(api.surface_eval_point(surface, api.UV(u, v))))
                             for u, v, point in samples[::7]]
                if all(map(isfinite, distances)):
                    eval_error = max(distances) * MM_PER_CM
            except Exception:
                pass  # Native evaluation is corroborating evidence only.
        outcomes.append((error, eval_error, homogeneous, axes))
    return outcomes


def translation_check(api, surface, node, homogeneous):
    delta = (2.0, -3.0, 4.0)
    require_success(api, node.set_translation(make_point(api.Vec3, *delta)), "set synthetic translation")
    error = 0.0
    for cv in surface.iter_cvs_v():
        local, world = read_cv(api, cv), read_cv(api, cv, world=True)
        weight = local[3]
        expected = [local[i] + delta[i] * (weight if homogeneous else 1.0) for i in range(3)]
        error = max(error, dist(world[:3], expected) * MM_PER_CM, abs(world[3] - weight))
    return error


def check_p03(api, options, work):
    details = ["U3: Autodesk AlUnits specifies cm for internal geometry (10 mm/cm). "
               "This probe checks dimensional agreement with the synthetic inputs."]
    try:
        display_unit = named_enum(api.Type, "unit")
        details.append(f"Display unit: {api.linear_units(display_unit)}; scale={api.linear_scale(display_unit):.6g}")
    except (AttributeError, ValueError, TypeError):
        pass

    failed = warned = False
    summary = []
    for shape in ("sphere", "cylinder", "plain"):
        try:
            surface, node = make_surface(api, shape)
            data = read_surface(api, surface)
            outcomes = try_conventions(api, surface, data, shape)
            if not outcomes:
                raise ValueError("no valid NURBS encoding from the exposed arrays")
            delta = [len(knots) - count - degree - 1 for knots, count, degree in
                     zip(data.real_knots, map(len, data.multiplicities), data.degrees)]
            valid = [item for item in outcomes if item[0] < POSITION_EPSILON]
            corroborated = [item for item in valid if item[1] is not None and item[1] < POSITION_EPSILON]
            best = min(corroborated or valid or outcomes, key=lambda v: v[0])
            error, eval_error, homogeneous, axes = best
            fit_count = len(corroborated or valid)
            weight = "XYZw" if homogeneous else "XYZ+w"
            summary.append(f"{shape} {error:.2g}mm ΔK={delta} {weight} ({fit_count} fits)")
            eval_text = f"; eval={eval_error:.3g} mm" if eval_error is not None else ""
            details.append(f"{shape}: {'/'.join(data.forms)}; real Δknots={delta}; analytical={error:.3g} mm; "
                           f"fits={fit_count}/{len(outcomes)}{eval_text}")
            details.append(f"{shape}: {'homogeneous' if homogeneous else 'XYZ + weight'}, "
                           f"U {axes[0].description}, V {axes[1].description}")
            failed |= not valid
            warned |= fit_count != 1 or (eval_error is not None and eval_error >= POSITION_EPSILON)
            if valid:
                try:
                    translation_error = translation_check(api, surface, node, homogeneous)
                    details.append(f"{shape}: local-to-world CV translation err={translation_error:.3g} mm")
                    warned |= translation_error >= POSITION_EPSILON
                except Exception as exc:
                    details.append(f"{shape}: world CV validation unavailable ({type(exc).__name__})")
                    warned = True
        except Exception as exc:
            summary.append(f"{shape} {type(exc).__name__}")
            details.append(f"{shape}: {type(exc).__name__}: {exc}")
            failed = True
    return ("FAIL" if failed else "WARN" if warned else "PASS"), [
        "cm API; " + "; ".join(summary), *details,
    ]


def reservoir(items, limit):
    rng = Random(202701)
    sample = []
    count = 0
    for count, value in enumerate(items, 1):
        if count <= limit:
            sample.append(value)
        else:
            index = rng.randrange(count)
            if index < limit:
                sample[index] = value
    return count, sample


def node_chain(start, next_name):
    node = start
    for _ in range(10000):
        if node is None:
            return
        yield node
        node = getattr(node, next_name)()
    raise ValueError("trim topology traversal limit exceeded")


def uv_polygon(api, boundary):
    # This is the optional binding corresponding to AlTrimBoundary::convertToUVPolyline.
    payload = boundary.convert_to_uv_polyline()
    if (isinstance(payload, tuple) and len(payload) == 2
            and isinstance(payload[1], (tuple, list)) and isinstance(payload[0], int)):
        indicator, coords = payload
        if indicator != api.AlStatusCode.Success and indicator not in (len(coords), len(coords) // 2):
            raise ValueError("trim polyline conversion failed")
        payload = coords
    if not isinstance(payload, (list, tuple)) or not payload:
        raise ValueError("trim polyline format unavailable")
    if isinstance(payload[0], (float, int)):
        if len(payload) % 2:
            raise ValueError("invalid flat trim polyline length")
        payload = list(zip(payload[::2], payload[1::2]))
    vertices = [(vertex.u, vertex.v) if hasattr(vertex, "u") else tuple(vertex) for vertex in payload]
    if len(vertices) < 3 or any(len(vertex) != 2 or not all(map(isfinite, vertex)) for vertex in vertices):
        raise ValueError("invalid trim polyline vertices")
    return vertices


def trim_regions(api, surface):
    regions = []
    for region in node_chain(surface.first_trim_region(), "next_region"):
        boundaries = [uv_polygon(api, boundary)
                      for boundary in node_chain(region.first_boundary(), "next_boundary")]
        if not boundaries:
            raise ValueError("trim region is missing its UV boundaries")
        regions.append(boundaries)
    if not regions:
        raise ValueError("trimmed surface has no exposed UV regions")
    return regions


def polygon_contains(position, polygon, epsilon):
    x, y = position
    inside = False
    previous = polygon[-1]
    for current in polygon:
        x1, y1 = previous
        x2, y2 = current
        dx, dy = x2 - x1, y2 - y1
        denominator = dx * dx + dy * dy
        if denominator:
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / denominator))
            if hypot(x - x1 - t * dx, y - y1 - t * dy) <= epsilon:
                return None
        if (y1 > y) != (y2 > y) and x < x1 + dx * (y - y1) / dy:
            inside = not inside
        previous = current
    return inside


def trim_contains(position, regions, epsilon):
    accepted = False
    for exterior, *holes in regions:
        flags = [polygon_contains(position, polygon, epsilon) for polygon in (exterior, *holes)]
        if None in flags:
            return None
        accepted |= flags[0] and not any(flags[1:])
    return accepted


def compare_trim(api, surface, data, trimmed):
    u_axes, v_axes = data.axes()
    if not u_axes or not v_axes:
        raise ValueError("could not establish surface parameter domain")
    if any(len({axis.domain for axis in axes}) > 1 for axes in (u_axes, v_axes)):
        raise ValueError("ambiguous surface parameter domain")
    axes = u_axes[0], v_axes[0]
    regions = trim_regions(api, surface) if trimmed else []
    epsilon = 1e-6 * max(axis.domain[1] - axis.domain[0] for axis in axes)
    compared = disagree = near_boundary = active = 0
    fractions = (0.067, 0.173, 0.281, 0.389, 0.499, 0.601, 0.719, 0.827, 0.933)
    for _, _, u, v in sample_parameters(axes, fractions):
        expected = trim_contains((u, v), regions, epsilon) if regions else True
        if expected is None:
            near_boundary += 1
            continue
        actual = bool(surface.is_point_active(u, v))
        compared += 1
        active += actual
        disagree += actual != expected
    return compared, disagree, near_boundary, active


def compare_cv_access(api, surface, first_read):
    second_read = read_surface(api, surface)
    if first_read != second_read:
        return False, False
    u_count, v_count = map(len, first_read.multiplicities)
    indices = {(0, 0), (u_count // 2, v_count // 2), (u_count - 1, v_count - 1)}
    modes = {"XYZ", "homogeneous"}
    for u, v in indices:
        raw = first_read.points[u][v]
        indexed = xyz(surface.get_cv_pos(u, v))
        if dist(raw[:3], indexed) * MM_PER_CM >= POSITION_EPSILON:
            modes.discard("XYZ")
        if dist(tuple(value / raw[3] for value in raw[:3]), indexed) * MM_PER_CM >= POSITION_EPSILON:
            modes.discard("homogeneous")
    return True, bool(modes)


def check_p05(api, options, work):
    if options.real_wire is None:
        return "WARN", ["P05 requires --real-wire for real-surface sampling."]
    retrieve(api, options.real_wire)
    total, sample = reservoir((surface for _, surface in surfaces(api)), 200)
    if not sample:
        return "WARN", ["No NURBS surface nodes were exposed by DAG traversal."]

    counts = Counter()
    reasons = Counter()
    for surface in sample:
        try:
            first_read = read_surface(api, surface)
            counts["cv_read"] += 1
            stable, corroborated = compare_cv_access(api, surface, first_read)
            counts["cv_stable"] += stable
            counts["cv_corroborated"] += corroborated
        except Exception as exc:
            reasons[f"CV {type(exc).__name__}"] += 1
            continue
        try:
            trimmed = bool(surface.trimmed())
            counts["trimmed_seen"] += trimmed
            compared, disagree, near_boundary, active = compare_trim(api, surface, first_read, trimmed)
            kind = "trimmed" if trimmed else "untrimmed"
            counts[f"{kind}_surfaces"] += 1
            counts[f"{kind}_samples"] += compared
            counts[f"{kind}_mismatches"] += disagree
            counts[f"{kind}_active"] += active
            counts["near_boundary"] += near_boundary
        except Exception as exc:
            reasons[f"trim {type(exc).__name__}"] += 1

    details = [
        f"NURBS {len(sample)}/{total}; repeatable CVs {counts['cv_stable']}; "
        f"trimmed UV {counts['trimmed_samples']} samples, {counts['trimmed_mismatches']} mismatches.",
        f"CV reading: {counts['cv_read']} valid, {counts['cv_stable']} repeatable, "
        f"{counts['cv_corroborated']} corroborated by indexed CV reads.",
        f"Trimmed surfaces: {counts['trimmed_surfaces']}/{counts['trimmed_seen']} compared using UV loops, "
        f"{counts['trimmed_samples']} UV samples, {counts['trimmed_mismatches']} mismatches, "
        f"{counts['trimmed_active']} active.",
        f"Untrimmed: {counts['untrimmed_surfaces']} surfaces, {counts['untrimmed_samples']} UV samples, "
        f"{counts['untrimmed_mismatches']} mismatches; {counts['near_boundary']} near-boundary points excluded.",
    ]
    if reasons:
        details.append("Unverified: " + ", ".join(f"{key}={value}" for key, value in sorted(reasons.items())))
    if counts["trimmed_surfaces"] < counts["trimmed_seen"]:
        details.append("Trim validation needs complete first_trim_region/UV-boundary binding; "
                       "curves-on-surface alone do not identify active boundary topology.")
    if not counts["trimmed_seen"]:
        details.append("No trimmed surface had comparable evidence in the sample.")
    if (counts["trimmed_mismatches"] or counts["untrimmed_mismatches"]
            or counts["cv_stable"] < counts["cv_read"] and not reasons):
        return "FAIL", details
    if (reasons or counts["cv_corroborated"] != len(sample) or not counts["trimmed_samples"]
            or counts["trimmed_samples"] == counts["trimmed_active"]):
        return "WARN", details
    return "PASS", details


_CUBE_VERTICES = [
    0, 0, 0, 2, 0, 0, 2, 2, 0, 0, 2, 0,
    0, 0, 2, 2, 0, 2, 2, 2, 2, 0, 2, 2,
]
_CUBE_FACES = [
    [0, 3, 2, 1], [4, 5, 6, 7], [0, 1, 5, 4],
    [1, 2, 6, 5], [2, 3, 7, 6], [3, 0, 4, 7],
]
_CREASE_WEIGHT = 0.625


def _make_subdiv(api):
    creases = [(0, 0, _CREASE_WEIGHT)]
    if hasattr(api.AlSubdiv, "create_from_face_topology"):
        subdiv = api.AlSubdiv()
        status = subdiv.create_from_face_topology(
            _CUBE_VERTICES, [4] * len(_CUBE_FACES), sum(_CUBE_FACES, []), creases,
        )
        require_success(api, status, "AlSubdiv.create_from_face_topology")
    else:
        subdiv = api.AlSubdiv.create(_CUBE_VERTICES, _CUBE_FACES, creases)
    if subdiv is None:
        raise ValueError("AlSubdiv creation returned no object")
    return subdiv


def _subdiv_cage(subdiv):
    vertices = subdiv.read_vertices()
    counts = subdiv.read_face_vertex_counts()
    indices = subdiv.read_face_vertex_indices()
    if not vertices or len(vertices) % 3 or not all(map(isfinite, vertices)):
        raise ValueError("invalid flat cage vertex data")
    size = len(vertices) // 3
    if not counts or sum(counts) != len(indices) or any(n < 3 for n in counts):
        raise ValueError("invalid cage face counts")
    if any(not 0 <= index < size for index in indices):
        raise ValueError("cage vertex index is out of range")
    weights = [edge.crease_weight for edge in subdiv.read_creased_edges()]
    if any(not 0 <= weight <= 1 for weight in weights):
        raise ValueError("cage crease weight is outside [0, 1]")
    return size, len(counts), weights


def _subdiv_limits(subdiv, face_limit):
    count, types = 0, Counter()
    for face in islice(subdiv.faces(), face_limit):
        expected = subdiv.limit_surface_count(face)
        patches = subdiv.limit_surfaces(face)
        if not patches or len(patches) != expected:
            raise ValueError("limit-surface count does not match returned patches")
        for patch in patches:
            if patch.u_degree() < 1 or patch.v_degree() < 1:
                raise ValueError("limit surface is missing NURBS degrees")
            types[type(patch).__name__] += 1
        count += len(patches)
    if not count:
        raise ValueError("no limit patches found")
    return count, types


def check_p13(api, options, work):
    details = []
    failed = warned = False
    synthetic = None
    try:
        synthetic = _make_subdiv(api)
        vertices, faces, weights = _subdiv_cage(synthetic)
        weight_matches = any(abs(w - _CREASE_WEIGHT) < 1e-6 for w in weights)
        if (vertices, faces) != (8, 6) or not weight_matches:
            raise ValueError(f"expected 8 vertices, 6 faces and a {_CREASE_WEIGHT:g} crease, "
                             f"got {vertices}, {faces}, {len(weights)} crease records")
        details.append(f"Synthetic cage: {vertices} vertices, {faces} faces, weight {_CREASE_WEIGHT:g} retained.")
        try:
            count, types = _subdiv_limits(synthetic, faces)
            details.append(f"Synthetic limit patches: {count}; types={','.join(sorted(types))}.")
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            warned = True
            details.append(f"Synthetic limit patches unavailable: {type(exc).__name__}: {exc}")
    except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
        failed = True
        details.append(f"Synthetic Subdiv: {type(exc).__name__}: {exc}")
    if synthetic is not None:
        try:
            require_success(api, synthetic.delete_object(), "remove synthetic Subdiv")
        except (AttributeError, RuntimeError) as exc:
            return "FAIL", details + [f"Cannot remove fixture before independent real observations: {exc}"]

    if options.real_wire is None:
        return ("FAIL" if failed else "WARN"), details + ["Real Subdiv sampling needs --real-wire."]
    retrieve(api, options.real_wire)
    candidates = (item for _, node in walk(api) if (item := subdiv_geometry(api, node)) is not None)
    total, sample = reservoir(candidates, 20)
    counts, types, gaps = Counter(), Counter(), Counter()
    for subdiv in sample:
        try:
            vertices, faces, weights = _subdiv_cage(subdiv)
            counts["cages"] += 1
            counts["creases"] += len(weights)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            gaps[f"cage {type(exc).__name__}"] += 1
            continue
        try:
            count, patch_types = _subdiv_limits(subdiv, min(faces, 3))
            counts["patches"] += count
            types.update(patch_types)
        except (AttributeError, RuntimeError, TypeError, ValueError) as exc:
            gaps[f"limit {type(exc).__name__}"] += 1
    summary = (f"Real Subdiv {len(sample)}/{total}; cages={counts['cages']}; creases={counts['creases']}; "
               f"patches={counts['patches']} ({','.join(sorted(types)) or 'none'}).")
    if gaps:
        details.append("Real read gaps: " + ", ".join(f"{name}={count}" for name, count in sorted(gaps.items())))
    if not sample:
        details.append("No Subdiv was exposed as a readable DAG leaf in this file.")
    return ("FAIL" if failed else "WARN" if warned or gaps or not sample else "PASS"), [summary, *details]
