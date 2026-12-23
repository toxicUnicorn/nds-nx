// nds-nx — where edge marking may act. The DS marks only pixels on a polygon's own borders (melonDS's
// GPU3D_Soft: `if (!(attr & 0xF)) continue;`), never the outline of a hole its texture leaves in it: a letter drawn
// as one textured polygon keeps its strokes. The GPU does not say how far a pixel is from its polygon's borders, so
// each vertex carries it: the distance to a side is linear over the picture, whichever triangle of the fan is drawn,
// and the diagonals between the triangles are no sides at all.
#pragma once
#include <algorithm>
#include <cmath>

// A triangle (0, i, i + 1) of a polygon's fan touches at most these of its n sides: its own (i, i + 1), the ones
// before and after it, and the two that meet at vertex 0 (some of them the same one, for a small n).
constexpr int kEdgeSides = 5;
constexpr float kNoSide = 1e6f;

// px, py: the polygon's corners on the DS's picture, in order (either way round). out[c][k]: how far corner c
// (0: vertex 0, 1: vertex i, 2: vertex i + 1) is from the k-th of those sides, along the axis the side is steepest
// across: below 1, the pixel is one the DS's rasterizer calls the side's.
inline void edge_distances(const float* px, const float* py, int n, int i, float out[3][kEdgeSides]) {
    const int corner[3] = {0, i, i + 1};
    const int side[kEdgeSides] = {i, i - 1, (i + 1) % n, 0, n - 1};   // side s: from corner s to corner s + 1
    float area = 0;
    for (int a = 0; a < n; ++a) {
        int b = (a + 1) % n;
        area += px[a] * py[b] - px[b] * py[a];
    }
    const float turn = area < 0 ? -1.0f : 1.0f;
    for (int k = 0; k < kEdgeSides; ++k) {
        const int a = side[k], b = (a + 1) % n;
        const float ex = px[b] - px[a], ey = py[b] - py[a], len = std::max(std::fabs(ex), std::fabs(ey));
        for (int c = 0; c < 3; ++c) {
            const int v = corner[c];
            out[c][k] = len <= 0 ? kNoSide : turn * (ex * (py[v] - py[a]) - ey * (px[v] - px[a])) / len;
        }
    }
}
