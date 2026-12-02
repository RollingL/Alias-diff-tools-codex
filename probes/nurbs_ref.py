"""Small reference evaluator for the OpenModel geometry probes."""

from bisect import bisect_right
from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class Axis:
    degree: int
    knots: tuple[float, ...]
    indices: tuple[int, ...]
    description: str

    @property
    def domain(self):
        return self.knots[self.degree], self.knots[len(self.indices)]


def axis_options(degree, periodic, multiplicities, real_knots, short_knots):
    """Enumerate full knot and control-point encodings without altering the surface."""
    if degree < 1 or not multiplicities or any(value < 1 for value in multiplicities):
        raise ValueError("invalid degree or control point multiplicity")
    unique = tuple(range(len(multiplicities)))
    expanded = tuple(i for i, count in enumerate(multiplicities) for _ in range(count))
    representations = [("read CVs", unique)]
    if unique != expanded:
        representations.append(("CV multiplicities", expanded))
    if periodic:
        for label, values in representations[:]:
            for shift in range(min(len(values), degree + 1)):
                rotated = values[shift:] + values[:shift]
                representations.append((f"{label}, periodic wrap {shift}", rotated + rotated[:degree]))

    sources = [("real knots", real_knots), ("raw knots", short_knots)]
    if real_knots:
        sources.append(("restored two end knots", (real_knots[0],) + real_knots + (real_knots[-1],)))
    if short_knots:
        start, end = short_knots[0], short_knots[-1]
        if periodic and len(short_knots) > degree and end > start:
            period = end - start
            sources.append(("periodically extended knots", (
                tuple(knot - period for knot in short_knots[-degree - 1:-1])
                + short_knots + tuple(knot + period for knot in short_knots[1:degree + 1])
            )))
        if not periodic:
            sources.append(("end-padded knots", (start,) * degree + short_knots + (end,) * degree))

    seen = set()
    for source, knots in sources:
        for label, indices in representations:
            if len(indices) <= degree or len(knots) != len(indices) + degree + 1:
                continue
            if (not all(map(isfinite, knots)) or any(a > b for a, b in zip(knots, knots[1:]))
                    or knots[degree] >= knots[len(indices)]):
                continue
            key = knots, indices
            if key not in seen:
                seen.add(key)
                yield Axis(degree, knots, indices, f"{source}; {label}")


def _basis(axis, parameter):
    degree, knots, indices = axis.degree, axis.knots, axis.indices
    low, high = axis.domain
    if not low <= parameter <= high:
        raise ValueError("parameter is outside the B-spline domain")
    span = min(bisect_right(knots, parameter) - 1, len(indices) - 1)
    values = [1.0]
    for j in range(1, degree + 1):
        carry = 0.0
        for r in range(j):
            left = parameter - knots[span + 1 - j + r]
            right = knots[span + 1 + r] - parameter
            denominator = left + right
            scaled = values[r] / denominator if denominator else 0.0
            values[r] = carry + right * scaled
            carry = left * scaled
        values.append(carry)
    return zip(indices[span - degree:span + 1], values)


def evaluate(axes, control_points, u, v, *, homogeneous=False):
    """Evaluate a rational tensor-product B-spline using Cox–de Boor blending."""
    sums = [0.0, 0.0, 0.0]
    total = 0.0
    v_basis = tuple(_basis(axes[1], v))
    for i, bu in _basis(axes[0], u):
        for j, bv in v_basis:
            cv = control_points[i][j]
            blend = bu * bv
            weighted = blend * cv[3]
            for coord in range(3):
                sums[coord] += cv[coord] * (blend if homogeneous else weighted)
            total += weighted
    if not isfinite(total) or total == 0.0:
        raise ValueError("surface has invalid weight at sample")
    result = tuple(value / total for value in sums)
    if not all(map(isfinite, result)):
        raise ValueError("surface evaluated to a non-finite point")
    return result
