// A 3D for the headless host, which has none, so that display captures can be held to known pixels on the PC: the job's
// rectangles, untextured, one colour each, facing the eye (what tests/captures.py draws, and no more). It stands for
// the Switch's read3d: the picture must be of the job there is when it is asked for.
//
// It says "read3d SERIAL BEGUN" each time: the job read, and the one display_read3d_soon was last called for.
// NDS_3D_FAULT puts a fault in, to see that the test finds it: late (the picture before), alpha (one less), skip (nothing
// is written, as if it were there already).
//
// NDS_KEEP=N (tests/keeps.py): a host that shows the 3D at N times the DS's size and keeps the captured pictures so
// (gpu2d_keep). After each frame: "nx FRAME UPPER LOWER OF-IT-KEPT-UPPER KEPT-LOWER 1X VRAM", the first two checksums of the
// screens as shown at that scale (5 bits a colour, all a capture has), then how many DS pixels came from a kept picture, then
// checksums of the screens at the DS's size and of VRAM. NDS_KEEP_OFF=1: at that scale too, but nothing kept. NDS_KEEP_SKIP=1:
// the frames that were captured are not drawn, and nothing asked for them.
#include "display.h"
#include "nds.h"
#include "render3d.h"
#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <utility>
#include <vector>

static uint64_t g_begun;
static bool g_read;                                 // the 3D was, in this frame

static void draw(const Render3dJob& J, uint32_t* out, int k = 1) {
    static std::vector<float> depth;
    const int W = 256 * k, H = 192 * k;
    auto c6 = [](uint32_t c) { return c ? c * 2 + 1 : 0; };
    const uint32_t c = J.clear_color;
    std::fill(out, out + W * H, c6(c & 31) | c6(c >> 5 & 31) << 6 | c6(c >> 10 & 31) << 12 | (c >> 16 & 31) << 18);
    depth.assign((size_t)W * H, 1.0f);
    if (!J.valid) return;
    for (const GxPoly& p : J.polys) {
        const GxVertex* v = &J.verts[p.first];
        int x0 = W, y0 = H, x1 = 0, y1 = 0;
        for (uint32_t i = 0; i < p.n; ++i) {        // (whole pixels at the DS's size, as the Switch's renderer has them)
            const int x = k == 1 ? v[i].ix : (int)std::lround(v[i].sx * (float)k), y = k == 1 ? v[i].iy : (int)std::lround(v[i].sy * (float)k);
            x0 = std::min(x0, x); x1 = std::max(x1, x);
            y0 = std::min(y0, y); y1 = std::max(y1, y);
        }
        const uint32_t a = p.attr >> 16 & 31, rgb[3] = {(uint32_t)(v->r * 2), (uint32_t)(v->g * 2), (uint32_t)(v->b * 2)};
        const float z = (float)v->z / (float)v->w;
        for (int y = std::max(y0, 0); y < std::min(y1, H); ++y)
            for (int x = std::max(x0, 0); x < std::min(x1, W); ++x) {
                const int at = y * W + x;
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

void display_read3d_soon(bool soon) { if (soon) g_begun = gx_job().serial; }

bool display_read3d(uint32_t* out) {
    static uint32_t now[256 * 192], before[256 * 192];
    static uint64_t drawn = ~0ull;
    const char* fault = std::getenv("NDS_3D_FAULT");
    if (drawn != gx_job().serial) {
        std::memcpy(before, now, sizeof now);
        draw(gx_job(), now);
        drawn = gx_job().serial;
    }
    g_read = true;
    std::printf("read3d %llu %llu\n", (unsigned long long)gx_job().serial, (unsigned long long)g_begun);
    if (fault && !std::strcmp(fault, "skip")) return true;
    std::memcpy(out, fault && !std::strcmp(fault, "late") ? before : now, sizeof now);
    if (fault && !std::strcmp(fault, "alpha"))
        for (int i = 0; i < 256 * 192; ++i) if (out[i] >> 18) out[i] -= 1u << 18;
    return true;
}

// ---- the screens at N times the size, as comp_fsh.glsl makes them -----------------------------------------
static struct { std::vector<uint32_t> px; std::vector<uint32_t> words; } g_kept[kKeeps];

void host3d_frame(int n) {
    static const int k = std::getenv("NDS_KEEP") ? std::atoi(std::getenv("NDS_KEEP")) : 0;
    static const bool off = std::getenv("NDS_KEEP_OFF") != nullptr;
    static const bool skip = std::getenv("NDS_KEEP_SKIP") != nullptr;
    if (!k) return;
    gpu2d_keeps(!off);
    if (std::exchange(g_read, false) && skip) return;
    static std::vector<uint32_t> live, screen[2];
    live.resize((size_t)256 * 192 * k * k);
    draw(gx_job(), live.data(), k);
    const bool atop = gpu2d_top_is_a();
    int from[2] = {};
    uint32_t one = 0;
    for (int s = 0; s < 2; ++s) {
        const int e = (s == 0) == atop ? 0 : 1;
        screen[s].resize(live.size());
        for (int y = 0; y < 192 * k; ++y)
            for (int x = 0; x < 256 * k; ++x) {
                const uint32_t* w = g_2d.px[e][y / k][x / k];
                uint32_t c;
                if ((w[0] >> 24 & 3) == 3) {
                    const uint32_t f = w[1];
                    const auto& K = g_kept[f >> 16 & 1];
                    const int sx = f & 255, sy = f >> 8 & 255;
                    const uint32_t p = K.px[(size_t)(sy * k + y % k) * 256 * k + (size_t)(sx * k + x % k)];
                    uint32_t own[2] = {w[0] & 0x3FFFF, 0};
                    if (f >> 17 & 1) { if (p >> 18) own[0] = p & 0x3FFFF; }
                    else { own[0] = K.words[(size_t)(sy * 256 + sx) * 2]; own[1] = K.words[(size_t)(sy * 256 + sx) * 2 + 1] & 0xFFFFFF; }
                    const uint32_t rgb = gpu2d_compose(own, p);
                    // (the capture's 5 bits a colour, then this screen's own brightness)
                    const uint32_t cut[2] = {(rgb >> 19 & 31) << 1 | (rgb >> 11 & 31) << 7 | (rgb >> 3 & 31) << 13, w[1] & 0x7F000000};
                    c = gpu2d_compose(cut, 0);
                    if (x % k == 0 && y % k == 0) ++from[s];
                } else {
                    c = gpu2d_compose(w, live[(size_t)y * 256 * k + x]);
                }
                screen[s][(size_t)y * 256 * k + x] = c & 0xF8F8F8;
            }
        for (int y = 0; y < 192; ++y)
            for (int x = 0; x < 256; ++x) { const uint32_t c = gpu2d_compose(g_2d.px[e][y][x], 0); one = nds_crc32((const uint8_t*)&c, 4, one); }
    }
    auto crc = [](const std::vector<uint32_t>& v) { return nds_crc32((const uint8_t*)v.data(), v.size() * 4, 0); };
    std::printf("nx %d %08X %08X %d %d %08X %08X\n", n, crc(screen[0]), crc(screen[1]), from[0], from[1], one, nds_crc32(vram_bank(0), 0xA4000, 0));
    if (int slot = gpu2d_keep(); slot >= 0) {
        const uint32_t* w = gpu2d_keep_words();
        if (!w) w = &g_2d.px[0][0][0][0];
        g_kept[slot].px = live;
        g_kept[slot].words.assign(w, w + 256 * 192 * 2);
        gpu2d_kept(slot);
    }
}
