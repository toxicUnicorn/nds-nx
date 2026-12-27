// A 3D for the headless host, which has none, so that display captures can be held to known pixels on the PC: the job's
// rectangles, untextured, one colour each, facing the eye (what tests/captures.py draws, and no more). It stands for
// the Switch's read3d: the picture must be of the job there is when it is asked for.
//
// It says "read3d SERIAL BEGUN" each time: the job read, and the one display_read3d_soon was last called for.
// NDS_3D_FAULT puts a fault in, to see that the test finds it: late (the picture before), alpha (one less), skip (nothing
// is written, as if it were there already).
#include "display.h"
#include "nds.h"
#include "render3d.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>

static uint64_t g_begun;

static void draw(const Render3dJob& J, uint32_t* out) {
    static float depth[256 * 192];
    auto c6 = [](uint32_t c) { return c ? c * 2 + 1 : 0; };
    const uint32_t c = J.clear_color;
    std::fill(out, out + 256 * 192, c6(c & 31) | c6(c >> 5 & 31) << 6 | c6(c >> 10 & 31) << 12 | (c >> 16 & 31) << 18);
    std::fill(depth, depth + 256 * 192, 1.0f);
    if (!J.valid) return;
    for (const GxPoly& p : J.polys) {
        const GxVertex* v = &J.verts[p.first];
        int x0 = 256, y0 = 192, x1 = 0, y1 = 0;
        for (uint32_t i = 0; i < p.n; ++i) {
            x0 = std::min<int>(x0, v[i].ix); x1 = std::max<int>(x1, v[i].ix);
            y0 = std::min<int>(y0, v[i].iy); y1 = std::max<int>(y1, v[i].iy);
        }
        const uint32_t a = p.attr >> 16 & 31, rgb[3] = {(uint32_t)(v->r * 2), (uint32_t)(v->g * 2), (uint32_t)(v->b * 2)};
        const float z = (float)v->z / (float)v->w;
        for (int y = std::max(y0, 0); y < std::min(y1, 192); ++y)
            for (int x = std::max(x0, 0); x < std::min(x1, 256); ++x) {
                const int at = y * 256 + x;
                if (z >= depth[at]) continue;
                const uint32_t was = out[at], wa = was >> 18;
                uint32_t to = std::max(a, wa) << 18;
                for (int k = 0; k < 3; ++k)
                    to |= (a == 31 || !wa ? rgb[k] : (rgb[k] * (a + 1) + (was >> 6 * k & 63) * (31 - a)) >> 5) << 6 * k;
                out[at] = to;
                if (a == 31) depth[at] = z;
            }
    }
}

void display_read3d_soon() { g_begun = gx_job().serial; }

bool display_read3d(uint32_t* out) {
    static uint32_t now[256 * 192], before[256 * 192];
    static uint64_t drawn = ~0ull;
    const char* fault = std::getenv("NDS_3D_FAULT");
    if (drawn != gx_job().serial) {
        std::memcpy(before, now, sizeof now);
        draw(gx_job(), now);
        drawn = gx_job().serial;
    }
    std::printf("read3d %llu %llu\n", (unsigned long long)gx_job().serial, (unsigned long long)g_begun);
    if (fault && !std::strcmp(fault, "skip")) return true;
    std::memcpy(out, fault && !std::strcmp(fault, "late") ? before : now, sizeof now);
    if (fault && !std::strcmp(fault, "alpha"))
        for (int i = 0; i < 256 * 192; ++i) if (out[i] >> 18) out[i] -= 1u << 18;
    return true;
}
