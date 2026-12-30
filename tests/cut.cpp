// platform/switch/cut.h against every pixel looked up one by one: polygons with corners anywhere, not on whole pixels, that
// lean away, their textures repeated, turned over or neither; and a clear texture with a patch. What the box leaves out must
// show nothing. Run by tests/display.py.
#include "render3d.h"
#include "cut.h"
#include <cstdio>
#include <random>
#include <vector>

static int texel(double v, int size, bool repeats, bool turns) {       // (render_fsh.glsl)
    int64_t i = (int64_t)std::floor(v + 1.0 / 1024);
    if (!repeats) return (int)std::clamp<int64_t>(i, 0, size - 1);
    const int64_t k = i >> __builtin_ctz((unsigned)size);
    i &= size - 1;
    return (int)(turns && (k & 1) ? size - 1 - i : i);
}

int main() {
    std::mt19937 r(11);
    auto real = [&](double a, double b) { return a + (b - a) * (r() / 4294967296.0); };
    uint64_t looked = 0, left_out = 0, seen = 0, cut = 0;
    int bad = 0;
    for (int run = 0; run < 40000; ++run) {
        const int ls = (int)(r() % 4), lt = (int)(r() % 4), wide = 8 << ls, high = 8 << lt;
        const uint32_t tex = (uint32_t)ls << 20 | (uint32_t)lt << 23 | (r() & 15) << 16;
        std::vector<uint8_t> there((size_t)(wide * high));
        TexelBox box;
        const int s0 = (int)(r() % (unsigned)wide), t0 = (int)(r() % (unsigned)high), s1 = s0 + (int)(r() % (unsigned)(wide - s0)), t1 = t0 + (int)(r() % (unsigned)(high - t0));
        const bool round = r() & 1;
        for (int t = t0; t <= t1; ++t) {
            int first = -1, last = -1;
            for (int s = s0; s <= s1; ++s) {
                if (round && std::abs(2 * s - s0 - s1) * (t1 - t0 + 1) + std::abs(2 * t - t0 - t1) * (s1 - s0 + 1) > (s1 - s0 + 1) * (t1 - t0 + 1)) continue;
                if (first < 0) first = s;
                last = s;
                there[(size_t)(t * wide + s)] = 1;
            }
            if (first >= 0) box.row(t, first, last);
        }
        if (box.none()) continue;
        // (small ones, some of them slivers: each pixel is gone over)
        const double at_x = real(0, 230), at_y = real(0, 170), size = real(1, 24), of = real(0.2, 3) * wide / size;
        const bool steep = r() % 4 == 0;
        const uint32_t n = 3;
        GxVertex g[3] = {};
        const double turn = real(0, 6.3), from_s = real(-1.5, 1.5) * wide, from_t = real(-1.5, 1.5) * high;
        for (GxVertex& v : g) {
            const double x = real(0, size), y = real(0, size);
            v.sx = (float)(at_x + x); v.sy = (float)(at_y + y);
            v.w = steep ? 1 << (6 + r() % 9) : 0x1000 + (int)(r() % 0x3000);
            v.s = (float)(from_s + (x * std::cos(turn) - y * std::sin(turn)) * of * (steep ? 0.05 : 1));
            v.t = (float)(from_t + (x * std::sin(turn) + y * std::cos(turn)) * of * (steep ? 0.05 : 1));
        }
        const int scale = 2 + (int)(r() % 5);
        Cut c;
        const bool known = cut_of(g, n, tex, box, 0.5f / (float)scale, c);
        const double area = ((double)g[1].sx - g[0].sx) * ((double)g[2].sy - g[0].sy) - ((double)g[2].sx - g[0].sx) * ((double)g[1].sy - g[0].sy);
        if (std::fabs(area) < 1e-3) continue;
        for (int py = (int)(at_y * scale) - 1; py <= (int)((at_y + size) * scale) + 1; ++py)
            for (int px = (int)(at_x * scale) - 1; px <= (int)((at_x + size) * scale) + 1; ++px) {
                auto weights = [&](double x, double y, double* l) {
                    l[1] = ((x - g[0].sx) * ((double)g[2].sy - g[0].sy) - ((double)g[2].sx - g[0].sx) * (y - g[0].sy)) / area;
                    l[2] = (((double)g[1].sx - g[0].sx) * (y - g[0].sy) - (x - g[0].sx) * ((double)g[1].sy - g[0].sy)) / area;
                    l[0] = 1 - l[1] - l[2];
                };
                const double x = (px + 0.5) / scale, y = (py + 0.5) / scale;
                double l[3];
                weights(x, y, l);
                if (l[0] < 0 || l[1] < 0 || l[2] < 0) continue;
                weights((double)px / scale, (double)py / scale, l);
                double q = 0, s = 0, t = 0;
                for (int k = 0; k < 3; ++k) { const double w = l[k] / g[k].w; q += w; s += w * g[k].s; t += w * g[k].t; }
                if (q <= 0) continue;
                ++looked;
                const bool shows = there[(size_t)(texel(t / q, high, tex >> 17 & 1, tex >> 19 & 1) * wide + texel(s / q, wide, tex >> 16 & 1, tex >> 18 & 1))];
                seen += shows;
                if (!known || (x >= c.x0 && x <= c.x1 && y >= c.y0 && y <= c.y1)) continue;
                ++left_out;
                if (shows && !bad++) std::printf("run %d: pixel %d %d at %dx shows a texel and is left out (tex %08X, %.2f-%.2f, %.2f-%.2f)\n", run, px, py, scale, tex, c.x0, c.x1, c.y0, c.y1);
            }
        cut += known;
    }
    std::printf("cut: %llu pixels, %llu seen, %llu left out, %llu polygons known, %d wrong\n", (unsigned long long)looked, (unsigned long long)seen, (unsigned long long)left_out, (unsigned long long)cut, bad);
    return bad || left_out < looked / 5;
}
