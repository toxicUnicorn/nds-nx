// nds-nx — where on the screen a polygon has anything to show. A puff of smoke, a glow or a wave is a texture with an alpha
// of its own, most of it clear, and the GPU works out every pixel of the polygon before it throws the clear ones away; one of
// alpha 31 it goes over twice, for the opaque texels and for the others (display_dk.cpp). Here: the box on the screen that
// holds every pixel that can meet a texel of the box given, and a little more. Drawn with that box as the scissor the picture
// is the same.
// (render3d.h is included before it)
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>

// The least eight-sided stretch of texels, every end in it: s, t, s + t and s - t. (A puff is round, and is drawn turned: the
// box on the screen round a box turned by an eighth is twice as large.) None: s1 < s0.
struct TexelBox {
    int s0 = 1 << 20, t0 = 1 << 20, s1 = -1, t1 = -1, sum0 = 1 << 20, sum1 = -1, diff0 = 1 << 20, diff1 = -(1 << 20);
    bool none() const { return s1 < s0; }
    void add(const TexelBox& b) {
        s0 = std::min(s0, b.s0); t0 = std::min(t0, b.t0); s1 = std::max(s1, b.s1); t1 = std::max(t1, b.t1);
        sum0 = std::min(sum0, b.sum0); sum1 = std::max(sum1, b.sum1); diff0 = std::min(diff0, b.diff0); diff1 = std::max(diff1, b.diff1);
    }
    void row(int t, int first, int last) { add(TexelBox{first, t, last, t, first + t, last + t, first - t, last - t}); }
};
struct Cut { float x0 = 1e9f, y0 = 1e9f, x1 = -1e9f, y1 = -1e9f; bool none() const { return x1 < x0; } };    // in the DS's pixels

// A texture's coordinate as if it did not repeat: turn * u + from is where u lies in the texture itself, 0 to its size.
// lo..hi: where the polygon's coordinates go; a..b: the texels looked for (b after the last), let go to infinity where the
// texture's edge, one of them, goes on for ever. false: they are met more than once, or there is no telling.
struct Axis { float turn = 1, from = 0; bool alone = true; };      // alone: nothing of them is seen outside 0 to its size
inline bool axis_of(float lo, float hi, float size, bool repeats, bool turns, float& a, float& b, Axis& out) {
    if (!repeats) {
        out.alone = (a > 0 || lo >= 0) && (b < size || hi <= size);
        if (a <= 0) a = -1e9f;
        if (b >= size) b = 1e9f;
        return true;
    }
    const float k = std::floor((lo + hi) * 0.5f / size);
    const bool turned = turns && std::fmod(std::fabs(k), 2.0f) == 1.0f;
    out.turn = turned ? -1.0f : 1.0f;
    out.from = turned ? (k + 1) * size : -k * size;
    // (the texture before and after this one: the texels' place there, seen from here)
    const float l = turned ? out.from - hi : lo + out.from, h = turned ? out.from - lo : hi + out.from;
    const float before = turns ? -a : b - size, after = turns ? 2 * size - b : a + size;
    return l >= before && h <= after;
}

// g: the polygon's corners, drawn as a fan from the first; tex: TEXIMAGE_PARAM; half: half a pixel of the picture, in the DS's
// pixels. false: not known, all of it may show something.
// A pixel looks its texel up at its upper left corner, not in its middle, where the polygon may have ended: so what follows is
// worked out there. 1 / w, s / w and t / w are flat over the screen and go on past the polygon's sides as they are; that s is
// past some place a is then s / w - a / w >= 0, flat too, and a corner cut off where it is 0. No slope has to be guessed at.
inline bool cut_of(const GxVertex* g, uint32_t n, uint32_t tex, const TexelBox& box, float half, Cut& out) {
    struct P { double x, y, q, s, t; };             // a pixel's middle; 1 / w, s / w and t / w at its corner
    out = Cut{};
    if (box.none()) return true;
    const float wide = (float)(8u << (tex >> 20 & 7)), high = (float)(8u << (tex >> 23 & 7));
    for (uint32_t i = 1; i + 1 < n; ++i) {
        const GxVertex* v[3] = {&g[0], &g[i], &g[i + 1]};
        P in[12], to[12];
        int m = 3;
        for (int k = 0; k < 3; ++k) {
            const double q = 4096.0 / std::max(v[k]->w, 1);
            in[k] = {v[k]->sx, v[k]->sy, q, v[k]->s * q, v[k]->t * q};
        }
        const P &o = in[0], &e = in[1], &f = in[2];
        const double area = (e.x - o.x) * (f.y - o.y) - (f.x - o.x) * (e.y - o.y);
        if (std::fabs(area) < 1e-3) return false;
        auto corner = [&](double P::*of) {          // how much another it is there: half a pixel to the left and half a one up
            const double a = e.*of - o.*of, b = f.*of - o.*of;
            return -half * ((a * (f.y - o.y) - b * (e.y - o.y)) + (b * (e.x - o.x) - a * (f.x - o.x))) / area;
        };
        const double q = corner(&P::q), s = corner(&P::s), u = corner(&P::t);
        float s0 = 1e30f, s1 = -1e30f, t0 = 1e30f, t1 = -1e30f;
        for (int k = 0; k < 3; ++k) {
            const double was = in[k].q;
            in[k].q += q; in[k].s += s; in[k].t += u;
            if (in[k].q < was * 1e-3) return false; // (the eye is as good as in its plane there)
            s0 = std::min(s0, (float)(in[k].s / in[k].q)); s1 = std::max(s1, (float)(in[k].s / in[k].q));
            t0 = std::min(t0, (float)(in[k].t / in[k].q)); t1 = std::max(t1, (float)(in[k].t / in[k].q));
        }
        // (a texel more on each side: the GPU works in floats)
        float a = (float)box.s0, b = (float)box.s1 + 1, c = (float)box.t0, d = (float)box.t1 + 1;
        Axis across, down;
        const bool one_s = axis_of(s0 - 1, s1 + 1, wide, tex >> 16 & 1, tex >> 18 & 1, a, b, across);
        const bool one_t = axis_of(t0 - 1, t1 + 1, high, tex >> 17 & 1, tex >> 19 & 1, c, d, down);
        for (int k = 0; k < 3; ++k) {
            in[k].s = across.turn * in[k].s + across.from * in[k].q;
            in[k].t = down.turn * in[k].t + down.from * in[k].q;
        }
        // what is left where by_s * s + by_t * t is `least` or more
        auto side = [&](double by_s, double by_t, double least) {
            auto over = [&](const P& p) { return by_s * p.s + by_t * p.t - least * p.q; };
            int r = 0;
            for (int k = 0; k < m; ++k) {
                const P &p = in[k], &z = in[(k + 1) % m];
                const double e = over(p), f = over(z);
                if (e >= 0) to[r++] = p;
                if ((e >= 0) != (f >= 0)) { const double u = e / (e - f); to[r++] = {p.x + (z.x - p.x) * u, p.y + (z.y - p.y) * u, p.q + (z.q - p.q) * u, p.s + (z.s - p.s) * u, p.t + (z.t - p.t) * u}; }
            }
            std::copy(to, to + r, in);
            m = r;
        };
        if (one_s) { side(1, 0, a - 1); side(-1, 0, -(b + 1)); }
        if (one_t) { side(0, 1, c - 1); side(0, -1, -(d + 1)); }
        if (one_s && one_t && across.alone && down.alone) {
            side(1, 1, box.sum0 - 2); side(-1, -1, -(box.sum1 + 4));      // (a texel's own square: up to 2 more, and up to 1 less or more)
            side(1, -1, box.diff0 - 3); side(-1, 1, -(box.diff1 + 3));
        }
        for (int k = 0; k < m; ++k) {
            const float px = (float)in[k].x, py = (float)in[k].y;
            out.x0 = std::min(out.x0, px); out.y0 = std::min(out.y0, py); out.x1 = std::max(out.x1, px); out.y1 = std::max(out.y1, py);
        }
    }
    return true;
}
