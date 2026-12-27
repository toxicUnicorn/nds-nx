// What a frame's 3D job (gx_dump_job, NAME.3d) costs the Switch's renderer, counted and not timed: the job drawn here as
// platform/switch/display_dk.cpp's draw_polys and render_fsh.glsl draw it, at any scale, each fragment counted.
// tools/gxwork.py builds and runs it.
//
//     gxwork SCALE JOB.3d ...
//
// A line a polygon (tab apart), in the order drawn:
//   poly JOB INDEX RUN KIND ATTR TEX PAL COVERED SHADED DRAWN VISIBLE NEAR
//     RUN      the draw it is in (a shadow's two draws are one here); KIND as draw_polys numbers them
//     COVERED  pixels inside it; SHADED those the fragment shader runs for: past the depth and the stencil test, which the
//              GPU does before it, but all of them when the depth is w (the shader then writes it); a polygon drawn
//              twice (a translucent one of alpha 31, a shadow) counts twice
//     NEAR     those past both tests, whoever makes them: SHADED if the shader did not write the depth
//     DRAWN    those that change the picture (not discarded); VISIBLE those with nothing opaque drawn over them later
// then of the job: job JOB PIXELS RUNS DISP3DCNT WBUFFER POLYGONS. What the GPU really counts is in the console's log ("gpu
// fragments"); lines (wireframe) are not counted here, and pixels on an edge may fall otherwise there.
#include "../platform/switch/depth.h"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

struct Vertex { int32_t x, y, z, w; int16_t ix, iy; float r, g, b, s, t; float sx, sy; };
struct Poly { uint32_t first, n, attr, tex, pal; bool tr; };
struct Job {
    uint16_t disp = 0;
    bool wbuf = false;
    uint32_t clear = 0;
    uint16_t cdepth = 0;
    uint8_t aref = 0;
    std::vector<Vertex> v;
    std::vector<Poly> p;
    std::vector<uint8_t> tex, pal;
};

static bool load(const char* path, Job& J) {
    std::vector<uint8_t> b;
    FILE* f = std::fopen(path, "rb");
    if (!f) return false;
    uint8_t buf[65536];
    for (size_t n; (n = std::fread(buf, 1, sizeof buf, f)) > 0;) b.insert(b.end(), buf, buf + n);
    std::fclose(f);
    size_t at = 8;
    bool ok = b.size() > 8 && !std::memcmp(b.data(), "NDS3D2\0\0", 8);
    auto get = [&](auto& to) { if (at + sizeof to > b.size()) { ok = false; return; } std::memcpy(&to, &b[at], sizeof to); at += sizeof to; };
    uint32_t nv = 0, np = 0, u32 = 0;
    uint16_t u16 = 0;
    uint8_t u8 = 0;
    get(nv); get(np); get(J.disp); get(u8); J.wbuf = u8; get(J.clear); get(J.cdepth); get(u16); get(J.aref);
    for (int i = 0; i < 8; ++i) get(u16);
    get(u32); get(u16);
    for (int i = 0; i < 32; ++i) get(u8);
    for (int i = 0; i < 32; ++i) get(u16);
    if (!ok || nv > 100000 || np > 2048) return false;
    J.v.resize(nv);
    for (Vertex& v : J.v) { get(v.x); get(v.y); get(v.z); get(v.w); get(v.ix); get(v.iy); get(v.r); get(v.g); get(v.b); get(v.s); get(v.t); }
    J.p.resize(np);
    for (Poly& p : J.p) { get(p.first); get(p.n); get(p.attr); get(p.tex); get(p.pal); get(u8); p.tr = u8; get(u8); if (p.first + p.n > nv) ok = false; }
    if (!ok || b.size() - at != 0x80000 + 0x18000) return false;
    J.tex.assign(b.begin() + (long)at, b.begin() + (long)at + 0x80000);
    J.pal.assign(b.begin() + (long)at + 0x80000, b.end());
    return true;
}

// render_fsh.glsl's texel, its alpha alone (0-31)
static int wrap(int v, int size, bool rep, bool flip) {
    if (!rep) return std::clamp(v, 0, size - 1);
    if (flip) { const int m = v & (2 * size - 1); return m >= size ? 2 * size - 1 - m : m; }
    return v & (size - 1);
}
static uint32_t texel_alpha(const Job& J, uint32_t p, int s, int t) {
    const int w = 8 << (p >> 20 & 7), h = 8 << (p >> 23 & 7);
    s = wrap(s, w, p & 0x10000, p & 0x40000);
    t = wrap(t, h, p & 0x20000, p & 0x80000);
    const uint32_t fmt = p >> 26 & 7, addr = (p & 0xFFFF) << 3, i = (uint32_t)(t * w + s);
    const bool tr0 = p & 0x20000000;
    auto rd8 = [&](uint32_t a) { return (uint32_t)J.tex[a & 0x7FFFF]; };
    auto rd16 = [&](uint32_t a) { return rd8(a) | rd8(a + 1) << 8; };
    switch (fmt) {
    case 1: { const uint32_t a = rd8(addr + i) >> 5; return a * 4 + (a >> 1); }
    case 2: return tr0 && !(rd8(addr + i / 4) >> 2 * (i & 3) & 3) ? 0 : 31;
    case 3: return tr0 && !(rd8(addr + i / 2) >> 4 * (i & 1) & 15) ? 0 : 31;
    case 4: return tr0 && !rd8(addr + i) ? 0 : 31;
    case 5: {
        const uint32_t blk = addr + (uint32_t)((t >> 2) * (w >> 2) + (s >> 2)) * 4;
        const uint32_t x = rd8(blk + (uint32_t)(t & 3)) >> (s & 3) * 2 & 3;
        const uint32_t ia = 0x20000 + ((blk & 0x1FFFF) >> 1) + ((blk & 0x7FFFF) >> 17 == 2 ? 0x10000u : 0);
        return x == 3 && rd16(ia) >> 14 < 2 ? 0 : 31;
    }
    case 6: return rd8(addr + i) >> 3;
    default: return rd16(addr + i * 2) & 0x8000 ? 31 : 0;
    }
}

struct Count { uint64_t covered = 0, shaded = 0, drawn = 0, visible = 0, near = 0; };

int main(int argc, char** argv) {
    const int k = argc > 2 ? std::atoi(argv[1]) : 0;
    if (k < 1 || k > 6) { std::fprintf(stderr, "usage: %s SCALE(1-6) JOB.3d ...\n", argv[0]); return 2; }
    const int W = 256 * k, H = 192 * k;
    for (int a = 2; a < argc; ++a) {
        Job J;
        if (!load(argv[a], J)) { std::fprintf(stderr, "%s: not a 3D job\n", argv[a]); return 1; }
        for (Vertex& v : J.v) {                         // the exact place again, as gx.cpp has it for the whole screen...
            v.sx = v.w > 0 ? (float)((double)((int64_t)v.x + v.w) * 256 / (2.0 * v.w)) : 0;
            v.sy = v.w > 0 ? (float)((double)(-(int64_t)v.y + v.w) * 192 / (2.0 * v.w)) : 0;
            // (... the viewport is not in the file: where another was set, the DS's own place)
            if (k == 1 || std::fabs(v.sx - (float)v.ix) > 1.5f || std::fabs(v.sy - (float)v.iy) > 1.5f) { v.sx = v.ix; v.sy = v.iy; }
        }
        const double z24 = J.cdepth * 512.0 + 511.0;
        std::vector<float> depth((size_t)W * H, clear_depth(z24, J.wbuf));
        std::vector<uint8_t> st((size_t)W * H, (uint8_t)(J.clear >> 24 & 63));
        std::vector<std::vector<int>> on((size_t)W * H);        // the polygons a pixel shows, the opaque one first
        std::vector<Count> count(J.p.size());
        int run = -1, last_kind = -1, last_id = -2, stencil_kind = -1;
        bool last_eq = false, marks = false;
        std::vector<int> runs(J.p.size()), kinds(J.p.size());
        for (size_t pi = 0; pi < J.p.size(); ++pi) {
            const Poly& p = J.p[pi];
            const uint32_t mode = p.attr >> 4 & 3, alpha = p.attr >> 16 & 31;
            int kind = alpha == 0 ? 3 : !p.tr ? 0 : (p.attr & 0x800) ? 2 : 1;
            if (mode == 3 && alpha) kind = (p.attr >> 24 & 63) == 0 ? 4 : (p.attr & 0x800) ? 6 : 5;
            const bool split = (kind == 1 || kind == 2) && alpha == 31, eq = p.attr & 0x4000;
            const int id = kind == 4 ? -1 : (int)(p.attr >> 24 & 63);
            const bool alone = kind == 5 || kind == 6 || split;
            if (alone || kind != last_kind || eq != last_eq || id != last_id || run < 0) ++run;
            last_kind = alone ? -1 : kind; last_eq = eq; last_id = id;
            runs[pi] = run;
            kinds[pi] = kind;
            Count& C = count[pi];
            if (p.n < 3 || p.n > 10 || kind == 3) continue;
            if (kind == 4 && marks && stencil_kind != 4) for (uint8_t& s : st) s &= 0x7F;
            if (kind == 4) marks = true;
            const int parts = split || kind == 5 || kind == 6 ? 2 : 1;
            for (int part = 1; part <= parts; ++part) {
                stencil_kind = split && part == 1 ? 7 : kind;
                for (uint32_t f = 1; f + 1 < p.n; ++f) {
                    const Vertex* q[3] = {&J.v[p.first], &J.v[p.first + f], &J.v[p.first + f + 1]};
                    double x[3], y[3], z[3], iw[3], ww[3];
                    for (int i = 0; i < 3; ++i) {
                        x[i] = (double)q[i]->sx * k; y[i] = (double)q[i]->sy * k;
                        float zz = q[i]->w ? (float)((double)q[i]->z / q[i]->w * 0.5 + 0.5) : 0.5f, wr = (float)q[i]->w;
                        if (eq) equal_depth(zz, wr);
                        z[i] = zz; ww[i] = wr;
                        iw[i] = 4096.0 / std::max(q[i]->w, 1);
                    }
                    double area = (x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0]);
                    if (area == 0) continue;
                    if (area < 0) { std::swap(x[1], x[2]); std::swap(y[1], y[2]); std::swap(z[1], z[2]); std::swap(iw[1], iw[2]); std::swap(ww[1], ww[2]); std::swap(q[1], q[2]); area = -area; }
                    const int y0 = std::max(0, (int)std::floor(std::min({y[0], y[1], y[2]}))), y1 = std::min(H - 1, (int)std::ceil(std::max({y[0], y[1], y[2]})));
                    const int x0 = std::max(0, (int)std::floor(std::min({x[0], x[1], x[2]}))), x1 = std::min(W - 1, (int)std::ceil(std::max({x[0], x[1], x[2]})));
                    // the weight of corner i is the edge across from it; a pixel right on an edge belongs to one side of it
                    auto edge = [&](int i, double px, double py) { const int b = (i + 1) % 3, c = (i + 2) % 3; return (x[c] - x[b]) * (py - y[b]) - (y[c] - y[b]) * (px - x[b]); };
                    bool mine[3];
                    for (int i = 0; i < 3; ++i) { const int b = (i + 1) % 3, c = (i + 2) % 3; mine[i] = y[c] < y[b] || (y[c] == y[b] && x[c] > x[b]); }
                    for (int py = y0; py <= y1; ++py)
                        for (int px = x0; px <= x1; ++px) {
                            double e[3];
                            bool in = true;
                            for (int i = 0; i < 3 && in; ++i) { e[i] = edge(i, px + 0.5, py + 0.5); in = e[i] > 0 || (e[i] == 0 && mine[i]); }
                            if (!in) continue;
                            const size_t at = (size_t)py * W + px;
                            uint8_t& s = st[at];
                            ++C.covered;
                            double iwp = 0, zp = 0, wp = 0;
                            for (int i = 0; i < 3; ++i) { const double l = e[i] / area; zp += l * z[i]; iwp += l * iw[i]; wp += l * iw[i] * ww[i]; }
                            const float d = J.wbuf ? w_depth((float)(wp / iwp)) : (float)std::clamp(zp, 0.0, 1.0);
                            const bool near = J.wbuf ? (eq ? d >= depth[at] : d > depth[at]) : eq ? d <= depth[at] : d < depth[at];
                            // the stencil's test, then the depth's (draw_polys)
                            bool pass;
                            const bool shadow = kind == 5 || kind == 6;
                            if (shadow) pass = part == 1 ? (s & 0x3F) == id : (s & 0x80) != 0;
                            else if (stencil_kind == 1 || stencil_kind == 2) pass = (s & 0x7F) != (0x40 | id);
                            else pass = true;
                            if (pass && near) ++C.near;
                            // (depth.h: that one gives its depth in the shader; a shadow's mask marks where it is hidden, if the shader keeps it)
                            // (and the second part of a polygon drawn in two is shaded where its own first part has just hidden it, at
                            // the same depth: so the console counted for tests/gpu_loads.py's A3I5 and A5I3; why is not known.
                            // An approximation: another polygon of that ID and depth there would be taken for the first part)
                            if ((pass && near) || (J.wbuf && eq) || kind == 4 || (split && part == 2 && pass && d == depth[at])) ++C.shaded;
                            if (!pass || (!near && kind != 4)) continue;
                            // the shader: the texture's alpha and the polygon's, what it discards
                            uint32_t al = alpha;
                            if ((J.disp & 1) && (p.tex >> 26 & 7)) {
                                double q0 = 0, u = 0, v = 0;
                                for (int i = 0; i < 3; ++i) {
                                    const double l = edge(i, px, py) / area * iw[i];
                                    q0 += l; u += l * q[i]->s; v += l * q[i]->t;
                                }
                                const uint32_t ta = texel_alpha(J, p.tex, (int)std::floor(u / q0 + 1.0 / 1024), (int)std::floor(v / q0 + 1.0 / 1024));
                                al = mode == 1 ? alpha : ((ta + 1) * (alpha + 1) - 1) >> 5;
                            }
                            if (al == 0 || ((J.disp & 4) && al <= J.aref)) continue;
                            if (split && (part == 1 ? al < 31 : al >= 31)) continue;
                            if (kind == 4) { if (!near) s |= 0x80; continue; }
                            if (shadow && part == 1) { s &= 0x7F; continue; }
                            ++C.drawn;
                            const bool blended = stencil_kind == 1 || stencil_kind == 2 || shadow;
                            s = (uint8_t)((s & 0x80) | (blended ? 0x40 : 0) | id);
                            if (stencil_kind != 1 && stencil_kind != 5) depth[at] = d;
                            if (!blended || !(J.disp & 8)) on[at].clear();
                            on[at].push_back((int)pi);
                        }
                }
            }
        }
        for (auto& v : on) for (int pi : v) ++count[pi].visible;
        for (size_t pi = 0; pi < J.p.size(); ++pi)
            std::printf("poly\t%d\t%zu\t%d\t%d\t%08X\t%08X\t%04X\t%llu\t%llu\t%llu\t%llu\t%llu\n", a - 2, pi, runs[pi], kinds[pi], J.p[pi].attr, J.p[pi].tex, J.p[pi].pal,
                        (unsigned long long)count[pi].covered, (unsigned long long)count[pi].shaded, (unsigned long long)count[pi].drawn, (unsigned long long)count[pi].visible, (unsigned long long)count[pi].near);
        std::printf("job\t%d\t%d\t%d\t%04X\t%d\t%zu\n", a - 2, W * H, run + 1, J.disp, J.wbuf, J.p.size());
    }
}
