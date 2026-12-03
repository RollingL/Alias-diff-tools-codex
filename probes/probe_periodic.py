"""P17 checks actual Periodic NURBS axes against native OpenModel evaluation."""

from collections import Counter, defaultdict
from itertools import product
from math import dist, isfinite
from random import Random

from nurbs_ref import evaluate
from probe_runtime import require_success
from probe_scene import retrieve, surfaces
from setup_geometry import (
    MM_PER_CM, POSITION_EPSILON, make_point, named_enum, read_surface, sample_parameters, xyz,
)


SAMPLES_PER_FORM = 4
FRACTIONS = (0.0, 0.061, 0.227, 0.513, 0.823, 0.947, 1.0)
FORMS = ("U only", "V only", "U and V")
READ_ERRORS = (AttributeError, RuntimeError, TypeError, ValueError, OverflowError)


def _periodic(form):
    return form.name.lower().removeprefix("k") == "periodic"


def _stratify(api):
    totals, sample = Counter(), defaultdict(list)
    rng = Random(202701)
    for _, surface in surfaces(api):
        totals["scanned"] += 1
        try:
            u, v = _periodic(surface.u_form()), _periodic(surface.v_form())
        except READ_ERRORS:
            totals["unreadable forms"] += 1
            continue
        if not (u or v):
            continue
        kind = FORMS[int(v) + int(u and v)]
        totals[kind] += 1
        bucket = sample[kind]
        if len(bucket) < SAMPLES_PER_FORM:
            bucket.append(surface)
        else:
            index = rng.randrange(totals[kind])
            if index < SAMPLES_PER_FORM:
                bucket[index] = surface
    return totals, sample


class _PeriodicKnots:
    def __init__(self, surface):
        self.surface = surface
        self.missing = set()

    def __getattr__(self, name):
        return getattr(self.surface, name)

    def _raw_knots(self, axis):
        try:
            return tuple(getattr(self.surface, f"{axis}_knot_vector")())
        except READ_ERRORS:
            if not _periodic(getattr(self.surface, f"{axis}_form")()):
                raise
            # Autodesk recommends the real knot getter for unpiled ends.
            self.missing.add(axis)
            return ()

    def u_knot_vector(self):
        return self._raw_knots("u")

    def v_knot_vector(self):
        return self._raw_knots("v")


def _error_mm(first, second):
    return dist(first, second) * MM_PER_CM


def _native_samples(api, surface, axes, periodic_axes):
    native = {}
    for uf, vf, u, v in sample_parameters(axes, FRACTIONS):
        point = xyz(api.surface_eval_point(surface, api.UV(u, v)))
        if not all(map(isfinite, point)):
            raise ValueError("non-finite native point")
        native[uf, vf] = (u, v, point)
    seams = []
    if periodic_axes[0]:
        seams.extend((native[0.0, f][2], native[1.0, f][2]) for f in FRACTIONS)
    if periodic_axes[1]:
        seams.extend((native[f, 0.0][2], native[f, 1.0][2]) for f in FRACTIONS)
    return tuple(native.values()), max(_error_mm(a, b) for a, b in seams)


def _compare(api, surface):
    wrapped = _PeriodicKnots(surface)
    try:
        local = read_surface(api, wrapped)
        candidates = tuple(product(*local.axes()))
    except READ_ERRORS as exc:
        return "WARN", f"CV/knots unavailable ({type(exc).__name__})", False
    if not candidates:
        return "WARN", "no supported knot/CV candidate", False

    periodic_axes = tuple("periodic" in form.lower() for form in local.forms)
    if not any(periodic_axes):
        return "WARN", "Periodic form could not be repeated", False
    frames = [local.points]
    world_available = True
    try:
        world = read_surface(api, wrapped, world=True)
        if world != local:
            frames.append(world.points)
    except READ_ERRORS:
        world_available = False
    weighted = any(cv[3] != 1.0 for row in local.points for cv in row)
    native, fits, errors = {}, [], []
    for axes in candidates:
        domain = tuple(axis.domain for axis in axes)
        if domain not in native:
            try:
                native[domain] = _native_samples(api, surface, axes, periodic_axes)
            except READ_ERRORS:
                native[domain] = None
        observation = native[domain]
        if observation is None:
            continue
        points, seam_error = observation
        for homogeneous in (False, True) if weighted else (False,):
            for cvs in frames:
                try:
                    error = max(seam_error, *(_error_mm(
                        evaluate(axes, cvs, u, v, homogeneous=homogeneous), point,
                    ) for u, v, point in points))
                except (ValueError, OverflowError):
                    continue
                errors.append(error)
                if error < POSITION_EPSILON:
                    fits.append((domain, axes, homogeneous, error))
                    break

    raw_note = f" (raw knots unavailable in {', '.join(sorted(wrapped.missing)).upper()})" if wrapped.missing else ""
    unverified = sum(value is None for value in native.values())
    if len(fits) > 1:
        return "WARN", (f"{len(fits)} matching conventions across {len({fit[0] for fit in fits})} "
                        f"distinct UV domains{raw_note}"), False
    if unverified:
        return "WARN", f"native evaluation unavailable for {unverified}/{len(native)} candidate UV domains{raw_note}", False
    if fits:
        _, axes, homogeneous, error = fits[0]
        weight = ("homogeneous XYZ" if homogeneous else "XYZ + independent w") if weighted else "unit weights"
        return "PASS", (f"{error:.3g} mm including seam, {weight}, "
                        f"U {axes[0].description}, V {axes[1].description}{raw_note}"), weighted
    if errors and world_available:
        return "FAIL", f"best native disagreement {min(errors):.3g} mm including seam{raw_note}", False
    return "WARN", f"no usable native comparison in the available CV coordinates{raw_note}", False


def _synthetic(api):
    surface = api.AlSurface()
    periodic = named_enum(api.AlCurveFormType, "periodic")
    opened = named_enum(api.AlCurveFormType, "open")
    # The full-knot AlSurface.create overload requires the overlapping CV row.
    ring = ((3., 0.), (0., 4.), (-5., 0.), (0., -2.), (3., 0.))
    cvs = [[make_point(api.ControlPoint, x, y, z, 1. + abs(x) / 10.) for z in (0., 2.)]
           for x, y in ring]
    require_success(api, surface.create(1, 1, periodic, opened, [-1., 0., 1., 2., 3., 4., 5.],
                                        [0., 0., 1., 1.], 5, 2, cvs), "create Periodic sample")
    node = api.AlSurfaceNode()
    require_success(api, node.create(surface), "attach Periodic sample")
    return _compare(api, surface)


def check_p17(api, options, work):
    if options.real_wire is None:
        return "WARN", ["P17 requires --real-wire to check real Periodic NURBS."]
    retrieve(api, options.real_wire)
    totals, sample = _stratify(api)
    inventory = ", ".join(f"{kind} {totals[kind]}" for kind in FORMS)
    summary = f"Periodic NURBS: {inventory} / {totals['scanned']} surfaces"
    if totals["unreadable forms"]:
        summary += f", unreadable forms {totals['unreadable forms']}"
    if not callable(getattr(api, "surface_eval_point", None)) or not callable(getattr(api, "UV", None)):
        return "WARN", [f"{summary}. Native point evaluation unavailable."]
    if not sample:
        try:
            synthetic, detail, _ = _synthetic(api)
        except READ_ERRORS as exc:
            synthetic, detail = "WARN", f"Periodic U construction unavailable ({type(exc).__name__})"
        return "WARN", [f"{summary}. No real samples. Synthetic fixture {synthetic}.", f"Synthetic: {detail}."]

    counts, details = Counter(), []
    for kind in FORMS:
        for index, surface in enumerate(sample[kind], 1):
            status, detail, weighted = _compare(api, surface)
            counts[status] += 1
            counts["weighted"] += weighted
            details.append(f"{kind} sample {index}: {status}, {detail}.")
    status = "FAIL" if counts["FAIL"] else "WARN" if counts["WARN"] or totals["unreadable forms"] else "PASS"
    return status, [f"{summary}. Real samples: {counts['PASS']} unique ({counts['weighted']} weighted), "
                    f"{counts['WARN']} unverified, {counts['FAIL']} disagreed.", *details]
