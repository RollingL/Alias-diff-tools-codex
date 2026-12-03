// Read-only OpenModel sample. Print aggregate trim coverage only.
#include <AlUniverse.h>
#include <AlGroupNode.h>
#include <AlSurfaceNode.h>
#include <AlSurface.h>
#include <AlTrimRegion.h>
#include <AlTrimBoundary.h>
#include <AlTrimCurve.h>

#include <cmath>
#include <cstdio>
#include <memory>
#include <vector>

namespace {
constexpr int maxSurfaces = 64;
constexpr int maxNodes = 250000;
constexpr int maxTraversalDepth = 128;
constexpr int maxTrimEntries = 4096;
constexpr int maxCurveSize = 65536;

using UV = double[3];
struct Counts {
    int nodes = 0;
    int surfaces = 0;
    int regions = 0;
    int boundaries = 0;
    int curves = 0;
    int read = 0;
    int gaps = 0;
};

bool readCurve(AlTrimCurve& curve) {
    const int cvCount = curve.numberOfCVs();
    const int knotCount = curve.numberOfKnots();
    const int realCount = curve.realNumberOfKnots();
    if (cvCount <= 0 || cvCount > maxCurveSize || knotCount <= 0 || knotCount > maxCurveSize ||
        realCount <= 0 || realCount > maxCurveSize) {
        return false;
    }
    auto cvs = std::make_unique<UV[]>(cvCount);
    std::vector<double> knots(knotCount);
    std::vector<double> fullKnots(realCount);
    if (curve.CVsUVPosition(knots.data(), cvs.get()) != sSuccess ||
        curve.realKnotVector(fullKnots.data()) != sSuccess) {
        return false;
    }
    for (int index = 0; index < cvCount; ++index) {
        for (const double coordinate : cvs[index]) {
            if (!std::isfinite(coordinate)) return false;
        }
    }
    for (const double knot : fullKnots) {
        if (!std::isfinite(knot)) return false;
    }
    return true;
}

void readSurface(AlSurface& surface, Counts& counts) {
    std::unique_ptr<AlTrimRegion> region(surface.firstTrimRegion());
    if (!region) return;
    ++counts.surfaces;
    for (int r = 0; region && r < maxTrimEntries; ++r, region.reset(region->nextRegion())) {
        ++counts.regions;
        std::unique_ptr<AlTrimBoundary> boundary(region->firstBoundary());
        if (!boundary) ++counts.gaps;
        for (int b = 0; boundary && b < maxTrimEntries; ++b, boundary.reset(boundary->nextBoundary())) {
            ++counts.boundaries;
            std::unique_ptr<AlTrimCurve> curve(boundary->firstCurve());
            if (!curve) ++counts.gaps;
            for (; curve && counts.curves < maxTrimEntries; curve.reset(curve->nextCurve())) {
                ++counts.curves;
                if (readCurve(*curve)) ++counts.read;
            }
            if (curve) {
                ++counts.gaps;
                return;
            }
        }
        if (boundary) ++counts.gaps;
    }
    if (region) ++counts.gaps;
}

void walk(AlDagNode* first, int depth, Counts& counts) {
    std::unique_ptr<AlDagNode> node(first);
    if (node && depth == maxTraversalDepth) {
        ++counts.gaps;
        return;
    }
    for (; node && counts.nodes < maxNodes && counts.surfaces < maxSurfaces &&
           counts.curves < maxTrimEntries; node.reset(node->nextNode())) {
        ++counts.nodes;
        if (auto* group = node->asGroupNodePtr()) {
            walk(group->childNode(), depth + 1, counts);
        } else if (auto* leaf = node->asSurfaceNodePtr()) {
            std::unique_ptr<AlSurface> surface(leaf->surface());
            if (surface) readSurface(*surface, counts);
        }
    }
}
}

int main(int argc, char** argv) {
    if (argc != 6) return 2;
    const auto license = AlUniverse::setLicenseInformation(argv[2], argv[3], argv[4], argv[5]);
    if (license != sSuccess) {
        std::printf("P16_STAGE license %d\n", static_cast<int>(license));
        return 3;
    }
    const auto initialized = AlUniverse::initialize();
    if (initialized != sSuccess) {
        std::printf("P16_STAGE initialize %d\n", static_cast<int>(initialized));
        return 4;
    }
    const auto retrieved = AlUniverse::retrieve(argv[1]);
    if (retrieved != sSuccess) {
        std::printf("P16_STAGE retrieve %d\n", static_cast<int>(retrieved));
        return 5;
    }
    Counts counts;
    walk(AlUniverse::firstDagNode(), 0, counts);
    std::printf("P16_COUNTS %d %d %d %d %d %d %d\n", counts.nodes, counts.surfaces,
                counts.regions, counts.boundaries, counts.curves, counts.read, counts.gaps);
}
