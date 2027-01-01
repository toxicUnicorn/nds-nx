// ndskit runtime — the geometry engine, in software.
//
// Commands come packed through GXFIFO (0x04000400: a word of up to four
// command bytes, then their parameters) or one at a time through the
// command ports (0x04000440-0x040005CC: each write a parameter). They run at
// once, in fixed point as the DS computes: the matrix stacks (projection,
// position and direction, texture), vertices in their five forms, texture
// coordinates and their transforms, lighting at NORMAL, polygons from
// triangles, quads and their strips, face culling, clipping against the
// view volume (the far plane by POLYGON_ATTR bit 12), the screen position
// through the viewport, BOX_TEST, POS_TEST and VEC_TEST with their results.
//
// SWAP_BUFFERS waits for the VBlank: the commands that follow it wait in a
// queue (GXSTAT shows the engine busy and the FIFO filling), then the
// polygon and vertex lists go to the rendering engine and the queue runs.
// The queue holds what the DS's does, 256 entries and the 4 ahead of them: a
// CPU that gives more waits until there is room, as on the DS (nds_stall),
// and a DMA in the FIFO's mode gives no more until it is below half full.
// The rendering engine takes its lists, the 3D registers and the texture
// memory at line 215 (render3d.h): what it draws is shown in the next frame.
//
// Two halves. What the game can ask for (the FIFO and its level, the queue behind a swap, the matrices and their
// stacks, the tests' results) is worked out at once, where the command is given. What only the picture is made from (vertices,
// light, polygons) goes on from there: at once too, or, with gx_deferred, into a journal that the 2D engines' threads work
// through (gx_work) while the game goes on. The game's thread waits for them only where the lists are wanted: at line 215,
// for RAM_COUNT, for DISP3DCNT when a list may have run over; and while it waits it does what is left itself. So nothing
// the game sees, nor the picture, depends on how fast those threads are.
//
// Not done: the 1-dot polygons' depth test, the lists' limits beyond the
// DS's own (2 048 polygons, 6 144 vertices: past them a polygon is dropped,
// as on the DS, and DISP3DCNT's overflow bit set).
#include "nds.h"
#include "render3d.h"
#include "gxtrace.h"
#if defined(__aarch64__) && !defined(GX_PORTABLE)
#include <arm_neon.h>
#endif
#include <algorithm>
#include <atomic>
#include <cstdio>
#include <cstring>

static uint8_t g_regs[0x400];                       // 0x04000320-0x0400071F, as written

// The matrices and their stacks. Two sets when the drawing half has a journal: the game's thread runs the matrix commands
// on its own, to answer for them at once, and they are run again, in their place among the vertices, on the drawing half's.
struct Matrices {
    int32_t proj[16], pos[16], vec[16], tex[16], clip[16];
    int32_t stk_proj[16], stk_tex[16], stk_pos[32][16], stk_vec[32][16];
    uint32_t sp_proj, sp_tex, sp_pos;
    int mode;
    bool clip_dirty;
    bool error;                                     // a stack over or under its end (GXSTAT bit 15)
};
alignas(64) static Matrices g_front, g_back;
static uint32_t g_stat;                             // GXSTAT's own bits: the test result (1), IRQ mode (30-31)

// the drawing half's state
struct V { int32_t p[4]; int32_t c[3]; int32_t t[2]; };     // a vertex: clip coordinates + attributes
struct Drawing {
    Matrices* m = &g_front;
    int16_t vtx[3];                                 // the last vertex given
    int16_t raw_tc[2], tc[2];                       // texture coordinates as given, as transformed (1.11.4)
    int16_t normal[3];
    uint8_t vcolor[3];                              // 5-bit
    uint32_t attr_pending, attr, tex_param, pltt_base;
    int prim = -1;                                  // BEGIN_VTXS's type, -1 outside
    uint8_t viewport[4];                            // x1, y1 (top), x2, y2 (bottom), as the screen counts
    // lighting
    int32_t light_vec[4][3];
    uint8_t light_col[4][3];
    uint8_t diffuse[3], ambient[3], specular[3], emission[3];
    bool shine_table_on;
    uint8_t shine_table[128];
    V strip[4];                                     // a strip's or quad's vertices so far
    int nstrip, strip_count;
    bool full;                                      // a list ran over its end (DISP3DCNT bit 13), not yet told
};
alignas(64) static Drawing D;

// the lists being built, and the rendering engine's
struct Lists { std::vector<GxVertex> verts; std::vector<GxPoly> polys; uint32_t nverts_ds = 0; GXT(std::vector<uint32_t> owner;) };
alignas(64) static Lists g_build, g_render;           // (the drawing half's; g_render the game's thread's from a swap done to the next)
static bool g_render_wbuf, g_render_manual;
static uint64_t g_swaps;
static bool g_swap_pending;
static uint32_t g_swap_param;
static Render3dJob g_job;

// the FIFO's decoder and the queue behind a swap
static uint32_t g_cmds;                             // the packed command bytes left
static int g_ncmds;
static int g_cur = -1, g_need, g_got;
static uint32_t g_params[32];
GXT(static uint32_t g_running;)                     // the command being run, by its number in the trace
// the commands behind a swap: each a word (the command, its parameters' number << 8), in a trace its number there, then
// its parameters; from g_queue_at to g_queue_end
static std::vector<uint32_t> g_queue;
static size_t g_queue_at, g_queue_end;
static uint32_t g_queued;                           // how many commands that is
// ... and as the DS counts them: an entry a parameter, one for a command without any; 4 of them are ahead of the FIFO
static uint32_t g_entries;
static constexpr uint32_t kPipe = 4, kFifo = 256;
static uint32_t entries(uint32_t params) { return params ? params : 1; }
static uint32_t fifo_level() { return g_entries > kPipe ? g_entries - kPipe : 0; }

static constexpr uint8_t kParams[256] = {
    // 0x00
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    // 0x10: MTX_MODE PUSH POP STORE RESTORE IDENTITY LOAD44 LOAD43 MULT44 MULT43 MULT33 SCALE TRANS
    1, 0, 1, 1, 1, 0, 16, 12, 16, 12, 9, 3, 3, 0, 0, 0,
    // 0x20: COLOR NORMAL TEXCOORD VTX16 VTX10 XY XZ YZ DIFF POLYGON_ATTR TEXIMAGE_PARAM PLTT_BASE
    1, 1, 1, 2, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0,
    // 0x30: DIF_AMB SPE_EMI LIGHT_VECTOR LIGHT_COLOR SHININESS
    1, 1, 1, 1, 32, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    // 0x40: BEGIN_VTXS END_VTXS
    1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    // 0x50: SWAP_BUFFERS
    1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    // 0x60: VIEWPORT
    1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    // 0x70: BOX_TEST POS_TEST VEC_TEST
    3, 2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
};
// ... and who has to do with each: the picture alone, the matrices, the game's half in a way of its own; or no such command
enum : uint8_t { TO_PICTURE, TO_VERTEX, TO_MATRIX, TO_GAME, TO_NOBODY };
static const struct Whose {
    uint8_t of[256] = {};
    constexpr Whose() {
        for (int c = 0; c < 256; ++c) of[c] = c < 0x80 && kParams[c] ? TO_PICTURE : TO_NOBODY;
        for (int c = 0x10; c <= 0x1C; ++c) of[c] = TO_MATRIX;
        for (int c = 0x23; c <= 0x28; ++c) of[c] = TO_VERTEX;
        for (int c : {0x00, 0x41, 0x50, 0x70, 0x71, 0x72}) of[c] = TO_GAME;
    }
} kWhose;
static bool known(uint32_t cmd) { return kWhose.of[cmd & 0xFF] != TO_NOBODY; }

// n words, one most often, none now and then (there is room for one, and one to read, all the same)
static inline void put_words(uint32_t* to, const uint32_t* p, uint32_t n) {
    to[0] = p[0];
    if (n > 1) std::memcpy(to + 1, p + 1, (n - 1) * 4);
}

// ---- matrices -----------------------------------------------------------------------------------
static void identity(int32_t* m) {
    std::memset(m, 0, 64);
    m[0] = m[5] = m[10] = m[15] = 0x1000;
}

// a, b, c, d x the four rows of m: 64 bits added up, going round past their end, then 12 taken off and the low 32 kept, no
// more held back at the ends of a number than the DS does. (NEON's shrn keeps the low half too; tests/geometry.py holds the
// two ways to each other.)
#if defined(__aarch64__) && !defined(GX_PORTABLE)
static inline void by_rows(int32_t* to, const int32_t* m, int32_t a, int32_t b, int32_t c, int32_t d) {
    const int32x4_t r0 = vld1q_s32(m), r1 = vld1q_s32(m + 4), r2 = vld1q_s32(m + 8), r3 = vld1q_s32(m + 12);
    int64x2_t lo = vmull_n_s32(vget_low_s32(r0), a), hi = vmull_n_s32(vget_high_s32(r0), a);
    lo = vmlal_n_s32(lo, vget_low_s32(r1), b); hi = vmlal_n_s32(hi, vget_high_s32(r1), b);
    lo = vmlal_n_s32(lo, vget_low_s32(r2), c); hi = vmlal_n_s32(hi, vget_high_s32(r2), c);
    lo = vmlal_n_s32(lo, vget_low_s32(r3), d); hi = vmlal_n_s32(hi, vget_high_s32(r3), d);
    vst1q_s32(to, vcombine_s32(vshrn_n_s64(lo, 12), vshrn_n_s64(hi, 12)));
}
#else
static inline void by_rows(int32_t* to, const int32_t* m, int32_t a, int32_t b, int32_t c, int32_t d) {
    auto at = [=](int i) {
        return (int32_t)(((uint64_t)((int64_t)a * m[i]) + (uint64_t)((int64_t)b * m[4 + i]) + (uint64_t)((int64_t)c * m[8 + i]) +
                          (uint64_t)((int64_t)d * m[12 + i])) >> 12);
    };
    const int32_t t0 = at(0), t1 = at(1), t2 = at(2), t3 = at(3);       // (`to` may be a row of m)
    to[0] = t0; to[1] = t1; to[2] = t2; to[3] = t3;
}
#endif

// m = n x m (n given, row-major, rows of four)
static void mult44(int32_t* m, const int32_t* n) {
    int32_t t[16];
    std::memcpy(t, m, 64);
    for (int r = 0; r < 4; ++r) by_rows(m + r * 4, t, n[r * 4], n[r * 4 + 1], n[r * 4 + 2], n[r * 4 + 3]);
}
static void mult43(int32_t* m, const int32_t* n) {
    int32_t t[16];
    std::memcpy(t, m, 64);
    for (int r = 0; r < 4; ++r) by_rows(m + r * 4, t, n[r * 3], n[r * 3 + 1], n[r * 3 + 2], r == 3 ? 0x1000 : 0);
}
static void mult33(int32_t* m, const int32_t* n) {
    int32_t t[16];
    std::memcpy(t, m, 64);
    for (int r = 0; r < 3; ++r) by_rows(m + r * 4, t, n[r * 3], n[r * 3 + 1], n[r * 3 + 2], 0);
}
static void scale(int32_t* m, const int32_t* s) {
    for (int r = 0; r < 3; ++r)
        for (int c = 0; c < 4; ++c) m[r * 4 + c] = (int32_t)(((int64_t)m[r * 4 + c] * s[r]) >> 12);
}
static void translate(int32_t* m, const int32_t* v) { by_rows(m + 12, m, v[0], v[1], v[2], 0x1000); }

static void update_clip(Matrices& M) {
    if (!M.clip_dirty) return;
    std::memcpy(M.clip, M.proj, 64);
    mult44(M.clip, M.pos);
    M.clip_dirty = false;
}

// the current matrix (or matrices) of the mode, for loads and multiplies
template <typename F> static void on_current(Matrices& M, F f, bool both_in_mode2) {
    switch (M.mode) {
    case 0: f(M.proj); M.clip_dirty = true; break;
    case 1: f(M.pos); M.clip_dirty = true; break;
    case 2: f(M.pos); if (both_in_mode2) f(M.vec); M.clip_dirty = true; break;
    case 3: f(M.tex); break;
    }
}

// MTX_MODE ... MTX_TRANS (10-1C)
static void matrix(Matrices& M, uint32_t cmd, const uint32_t* p) {
    switch (cmd) {
    case 0x10: M.mode = p[0] & 3; break;
    case 0x11:                                      // MTX_PUSH
        if (M.mode == 0) { if (M.sp_proj) M.error = true; std::memcpy(M.stk_proj, M.proj, 64); M.sp_proj = 1; }
        else if (M.mode == 3) { if (M.sp_tex) M.error = true; std::memcpy(M.stk_tex, M.tex, 64); M.sp_tex = 1; }
        else {
            if (M.sp_pos > 30) M.error = true;
            std::memcpy(M.stk_pos[M.sp_pos & 31], M.pos, 64);
            std::memcpy(M.stk_vec[M.sp_pos & 31], M.vec, 64);
            M.sp_pos = (M.sp_pos + 1) & 0x3F;
        }
        break;
    case 0x12:                                      // MTX_POP
        if (M.mode == 0) { if (!M.sp_proj) M.error = true; M.sp_proj = 0; std::memcpy(M.proj, M.stk_proj, 64); M.clip_dirty = true; }
        else if (M.mode == 3) { if (!M.sp_tex) M.error = true; M.sp_tex = 0; std::memcpy(M.tex, M.stk_tex, 64); }
        else {
            int32_t off = (int32_t)(p[0] << 26) >> 26;
            M.sp_pos = (uint32_t)(M.sp_pos - off) & 0x3F;
            if (M.sp_pos > 30) M.error = true;
            std::memcpy(M.pos, M.stk_pos[M.sp_pos & 31], 64);
            std::memcpy(M.vec, M.stk_vec[M.sp_pos & 31], 64);
            M.clip_dirty = true;
        }
        break;
    case 0x13: {                                    // MTX_STORE
        if (M.mode == 0) std::memcpy(M.stk_proj, M.proj, 64);
        else if (M.mode == 3) std::memcpy(M.stk_tex, M.tex, 64);
        else {
            uint32_t a = p[0] & 31;
            if (a == 31) M.error = true;
            std::memcpy(M.stk_pos[a], M.pos, 64);
            std::memcpy(M.stk_vec[a], M.vec, 64);
        }
        break;
    }
    case 0x14: {                                    // MTX_RESTORE
        if (M.mode == 0) { std::memcpy(M.proj, M.stk_proj, 64); M.clip_dirty = true; }
        else if (M.mode == 3) std::memcpy(M.tex, M.stk_tex, 64);
        else {
            uint32_t a = p[0] & 31;
            if (a == 31) M.error = true;
            std::memcpy(M.pos, M.stk_pos[a], 64);
            std::memcpy(M.vec, M.stk_vec[a], 64);
            M.clip_dirty = true;
        }
        break;
    }
    case 0x15: on_current(M, [](int32_t* m) { identity(m); }, true); break;
    case 0x16: on_current(M, [&](int32_t* m) { for (int i = 0; i < 16; ++i) m[i] = (int32_t)p[i]; }, true); break;
    case 0x17: on_current(M, [&](int32_t* m) {
                   for (int r = 0; r < 4; ++r) {
                       for (int c = 0; c < 3; ++c) m[r * 4 + c] = (int32_t)p[r * 3 + c];
                       m[r * 4 + 3] = r == 3 ? 0x1000 : 0;
                   }
               }, true);
        break;
    case 0x18: on_current(M, [&](int32_t* m) { mult44(m, (const int32_t*)p); }, true); break;
    case 0x19: on_current(M, [&](int32_t* m) { mult43(m, (const int32_t*)p); }, true); break;
    case 0x1A: on_current(M, [&](int32_t* m) { mult33(m, (const int32_t*)p); }, true); break;
    case 0x1B: on_current(M, [&](int32_t* m) { scale(m, (const int32_t*)p); }, false); break;
    case 0x1C: on_current(M, [&](int32_t* m) { translate(m, (const int32_t*)p); }, true); break;
    }
}

// ---- lighting -----------------------------------------------------------------------------------
static void lighting() {
    const Matrices& M = *D.m;
    int32_t n[3];
    for (int i = 0; i < 3; ++i)
        n[i] = (int32_t)(((int64_t)D.normal[0] * M.vec[i] + (int64_t)D.normal[1] * M.vec[4 + i] +
                          (int64_t)D.normal[2] * M.vec[8 + i]) >> 12);
    int32_t c[3] = {D.emission[0], D.emission[1], D.emission[2]};
    for (int l = 0; l < 4; ++l) {
        if (!(D.attr & (1u << l))) continue;
        int32_t dl = -(int32_t)(((int64_t)D.light_vec[l][0] * n[0] + (int64_t)D.light_vec[l][1] * n[1] +
                                 (int64_t)D.light_vec[l][2] * n[2]) >> 10);
        dl = std::clamp(dl, 0, 255);
        int32_t sl = -(int32_t)(((int64_t)(D.light_vec[l][0] >> 1) * n[0] + (int64_t)(D.light_vec[l][1] >> 1) * n[1] +
                                 (int64_t)((D.light_vec[l][2] - 0x200) >> 1) * n[2]) >> 10);
        if (sl < 0) sl = 0;
        else if (sl > 255) sl = (0x100 - sl) & 0xFF;
        sl = ((sl * sl) >> 7) - 0x100;
        if (sl < 0) sl = 0;
        if (D.shine_table_on) sl = D.shine_table[sl >> 1];
        for (int i = 0; i < 3; ++i) {
            c[i] += (D.specular[i] * D.light_col[l][i] * sl) >> 13;
            c[i] += (D.diffuse[i] * D.light_col[l][i] * dl) >> 13;
            c[i] += (D.ambient[i] * D.light_col[l][i]) >> 5;
        }
    }
    for (int i = 0; i < 3; ++i) D.vcolor[i] = (uint8_t)std::min(c[i], 31);
}

// a - b of 32 bits, going round past their ends
static inline int32_t less(int32_t a, int32_t b) { return (int32_t)((uint32_t)a - (uint32_t)b); }

// ---- polygons -----------------------------------------------------------------------------------
template <int comp, int plane>
static V clip_point(const V& in, const V& out) {
    int64_t num = (int64_t)in.p[3] - (int64_t)plane * in.p[comp];
    int64_t den = num - ((int64_t)out.p[3] - (int64_t)plane * out.p[comp]);
    V m;
    auto lerp = [&](int32_t a, int32_t b) { return den ? (int32_t)(a + ((int64_t)less(b, a) * num) / den) : a; };
    for (int i = 0; i < 4; ++i) m.p[i] = i == comp ? 0 : lerp(in.p[i], out.p[i]);
    m.p[comp] = plane * m.p[3];
    for (int i = 0; i < 3; ++i) m.c[i] = lerp(in.c[i], out.c[i]);
    for (int i = 0; i < 2; ++i) m.t[i] = lerp(in.t[i], out.t[i]);
    return m;
}

// Sutherland-Hodgman against comp <= w (plane +1) then comp >= -w (plane -1)
template <int comp> static int clip_axis(V* v, int n) {
    V tmp[10];
    int m = 0;
    for (int i = 0; i < n; ++i) {
        const V& a = v[i];
        const V& b = v[(i + 1) % n];
        bool ain = a.p[comp] <= a.p[3], bin = b.p[comp] <= b.p[3];
        if (ain) { if (m < 10) tmp[m++] = a; }
        if (ain != bin && m < 10) tmp[m++] = ain ? clip_point<comp, 1>(a, b) : clip_point<comp, 1>(b, a);
    }
    n = 0;
    for (int i = 0; i < m; ++i) {
        const V& a = tmp[i];
        const V& b = tmp[(i + 1) % m];
        bool ain = a.p[comp] >= -a.p[3], bin = b.p[comp] >= -b.p[3];
        if (ain) { if (n < 10) v[n++] = a; }
        if (ain != bin && n < 10) v[n++] = ain ? clip_point<comp, -1>(a, b) : clip_point<comp, -1>(b, a);
    }
    return n;
}

uint64_t g_gx_count[GX_N];
#ifdef NDS_GX_TRACE
#define g_made g_gx_count
#else
alignas(64) static uint64_t g_made[GX_N];           // what the drawing half counts, until gx_counts adds it to the others
#endif

static void submit_poly(const V* in, int n) {
    ++g_made[GX_POLYS];
    // face culling, on the clip coordinates (melonDS's form: the normal of the
    // triangle (x, y, w) of the first three vertices, against the eye)
    const V &v0 = in[0], &v1 = in[1], &v2 = in[2];
    const int32_t ax = less(v0.p[0], v1.p[0]), ay = less(v0.p[1], v1.p[1]), aw = less(v0.p[3], v1.p[3]);
    const int32_t bx = less(v2.p[0], v1.p[0]), by = less(v2.p[1], v1.p[1]), bw = less(v2.p[3], v1.p[3]);
    int64_t nx = (int64_t)ay * bw - (int64_t)aw * by;
    int64_t ny = (int64_t)aw * bx - (int64_t)ax * bw;
    int64_t nz = (int64_t)ax * by - (int64_t)ay * bx;
    while ((nx >> 31) ^ (nx >> 63) || (ny >> 31) ^ (ny >> 63) || (nz >> 31) ^ (nz >> 63)) { nx >>= 4; ny >>= 4; nz >>= 4; }
    int64_t dot = (int64_t)v1.p[0] * nx + (int64_t)v1.p[1] * ny + (int64_t)v1.p[3] * nz;
    bool front = dot < 0;
    if (front ? !(D.attr & 0x80) : dot > 0 ? !(D.attr & 0x40) : !(D.attr & 0xC0)) return;

    V v[10];
    for (int i = 0; i < n; ++i) v[i] = in[i];
    if (!(D.attr & 0x1000))
        for (int i = 0; i < n; ++i)
            if (v[i].p[2] > v[i].p[3]) return;      // past the far plane, and not to be drawn cut
    // Most polygons are whole inside or whole beyond one plane: those are not cut to be told so. Only what the cuts would
    // find, in their order: an axis is looked at once those before it have left the corners as they were.
    static const int order[3] = {2, 0, 1};
    int axis = 0;
    for (; axis < 3; ++axis) {
        int beyond = 0, before = 0;                 // how many corners are past the one plane, past the other
        for (int i = 0; i < n; ++i) {
            const int32_t at = v[i].p[order[axis]], w = v[i].p[3], minus = (int32_t)(0u - (uint32_t)w);
            beyond += at > w;
            before += at < minus;
        }
        if (beyond == n || (before == n && !beyond)) return;
        if (beyond | before) break;
    }
    if (axis == 0) n = clip_axis<2>(v, n);
    if (axis <= 1 && n) n = clip_axis<0>(v, n);
    if (axis <= 2 && n) n = clip_axis<1>(v, n);
    if (n < 3) return;

    if (g_build.polys.size() >= 2048 || g_build.nverts_ds + (uint32_t)n > 6144) {
        D.full = true;                              // (told by gx_disp3dcnt)
        return;
    }
    GxPoly P{};
    P.first = (uint32_t)g_build.verts.size();
    P.n = (uint32_t)n;
    P.attr = D.attr;
    P.tex = D.tex_param;
    P.pal = D.pltt_base;
    uint32_t fmt = (D.tex_param >> 26) & 7, alpha = (D.attr >> 16) & 31;
    P.translucent = (alpha > 0 && alpha < 31) || fmt == 1 || fmt == 6;
    P.front = dot <= 0;                 // melonDS's FacingView (edge-on counts as facing)
    int vx = D.viewport[0], vy = D.viewport[1];
    int vw = (D.viewport[2] - D.viewport[0] + 1) & 0x1FF, vh = (D.viewport[3] - D.viewport[1] + 1) & 0xFF;
    int ytop = 192, ybot = 0;
    for (int i = 0; i < n; ++i) {
        GxVertex g;
        g.x = v[i].p[0]; g.y = v[i].p[1]; g.z = v[i].p[2]; g.w = v[i].p[3];
        int64_t w = g.w;
        if (w > 0) {
            g.ix = (int16_t)(((int64_t)(g.x + w) * vw) / (w * 2) + vx);
            g.iy = (int16_t)(((int64_t)(-g.y + w) * vh) / (w * 2) + vy);
            g.sx = (float)((double)(g.x + w) * vw / (double)(w * 2) + vx);
            g.sy = (float)((double)(-g.y + w) * vh / (double)(w * 2) + vy);
        } else {
            g.ix = (int16_t)vx; g.iy = (int16_t)vy; g.sx = (float)vx; g.sy = (float)vy;
        }
        g.r = v[i].c[0] / 16.0f; g.g = v[i].c[1] / 16.0f; g.b = v[i].c[2] / 16.0f;
        g.s = v[i].t[0] / 16.0f; g.t = v[i].t[1] / 16.0f;
        ytop = std::min(ytop, (int)g.iy);
        ybot = std::max(ybot, (int)g.iy);
        g_build.verts.push_back(g);
    }
    ytop = std::clamp(ytop, 0, 255);
    ybot = std::clamp(ybot, 0, 255);
    P.sortkey = (uint32_t)ybot << 8 | (uint32_t)ytop;
    g_build.polys.push_back(P);
    GXT(g_build.owner.push_back(g_running);)
    ++g_made[GX_KEPT];
    g_build.nverts_ds += (uint32_t)n;
}

static void add_vertex() {
    if (D.prim < 0) return;
    Matrices& M = *D.m;
    ++g_made[GX_VERTICES];
    if (D.tex_param >> 30 == 3) {                     // texture coordinates from the vertex
        for (int i = 0; i < 2; ++i)
            D.tc[i] = (int16_t)(((int64_t)D.vtx[0] * M.tex[i] + (int64_t)D.vtx[1] * M.tex[4 + i] +
                               (int64_t)D.vtx[2] * M.tex[8 + i] + ((int64_t)D.raw_tc[i] << 24)) >> 24);
    }
    update_clip(M);
    V nv;
    by_rows(nv.p, M.clip, D.vtx[0], D.vtx[1], D.vtx[2], 0x1000);
    for (int i = 0; i < 3; ++i) nv.c[i] = D.vcolor[i] << 4 | (D.vcolor[i] ? 0xF : 0);   // 9 bits, as the DS keeps them
    nv.t[0] = D.tc[0]; nv.t[1] = D.tc[1];
    ++D.strip_count;
    switch (D.prim) {
    case 0:                                         // triangles
        D.strip[D.nstrip++] = nv;
        if (D.nstrip == 3) { submit_poly(D.strip, 3); D.nstrip = 0; }
        break;
    case 1:                                         // quads
        D.strip[D.nstrip++] = nv;
        if (D.nstrip == 4) { submit_poly(D.strip, 4); D.nstrip = 0; }
        break;
    case 2:                                         // triangle strip: every other one turned round
        if (D.nstrip < 2) { D.strip[D.nstrip++] = nv; break; }
        D.strip[2] = nv;
        if (D.strip_count & 1) submit_poly(D.strip, 3);
        else { V t[3] = {D.strip[1], D.strip[0], D.strip[2]}; submit_poly(t, 3); }
        D.strip[0] = D.strip[1];
        D.strip[1] = D.strip[2];
        break;
    case 3:                                         // quad strip: 0 1 3 2, then on in pairs
        if (D.nstrip < 3) { D.strip[D.nstrip++] = nv; break; }
        D.strip[3] = nv;
        { V q[4] = {D.strip[0], D.strip[1], D.strip[3], D.strip[2]}; submit_poly(q, 4); }
        D.strip[0] = D.strip[2];
        D.strip[1] = D.strip[3];
        D.nstrip = 2;
        break;
    }
}

// ---- the tests ----------------------------------------------------------------------------------
static void box_test(const uint32_t* p) {
    int16_t x = (int16_t)p[0], y = (int16_t)(p[0] >> 16), z = (int16_t)p[1];
    int16_t w = (int16_t)(p[1] >> 16), h = (int16_t)p[2], d = (int16_t)(p[2] >> 16);
    update_clip(g_front);
    V c[8];
    for (int i = 0; i < 8; ++i) {
        int32_t px = x + ((i & 1) ? w : 0), py = y + ((i & 2) ? h : 0), pz = z + ((i & 4) ? d : 0);
        by_rows(c[i].p, g_front.clip, px, py, pz, 0x1000);
        std::memset(c[i].c, 0, sizeof c[i].c);
        std::memset(c[i].t, 0, sizeof c[i].t);
    }
    static const int faces[6][4] = {{0, 1, 3, 2}, {4, 5, 7, 6}, {0, 1, 5, 4}, {2, 3, 7, 6}, {0, 2, 6, 4}, {1, 3, 7, 5}};
    bool in = false;
    for (int f = 0; f < 6 && !in; ++f) {
        V v[10];
        for (int k = 0; k < 4; ++k) v[k] = c[faces[f][k]];
        int n = clip_axis<2>(v, 4);
        if (n) n = clip_axis<0>(v, n);
        if (n) n = clip_axis<1>(v, n);
        in = n > 0;
    }
    g_stat = (g_stat & ~2u) | (in ? 2u : 0);
}

static int32_t g_pos_result[4];
static int16_t g_vec_result[3];

// ---- the commands -------------------------------------------------------------------------------
// The drawing half of a command (whichever thread runs it: one at a time, in their order).
static void draw_command(uint32_t cmd, const uint32_t* p) {
    if (cmd - 0x10u < 0x0Du) { matrix(*D.m, cmd, p); return; }
    const Matrices& M = *D.m;
    switch (cmd) {
    case 0x20:                                      // COLOR
        D.vcolor[0] = p[0] & 31; D.vcolor[1] = (p[0] >> 5) & 31; D.vcolor[2] = (p[0] >> 10) & 31;
        break;
    case 0x21:                                      // NORMAL
        for (int i = 0; i < 3; ++i) D.normal[i] = (int16_t)((int32_t)(p[0] >> (10 * i) << 22) >> 22);
        if (D.tex_param >> 30 == 2)
            for (int i = 0; i < 2; ++i)
                D.tc[i] = (int16_t)(((int64_t)(D.normal[0] << 3) * M.tex[i] + (int64_t)(D.normal[1] << 3) * M.tex[4 + i] +
                                   (int64_t)(D.normal[2] << 3) * M.tex[8 + i] + ((int64_t)D.raw_tc[i] << 24)) >> 24);
        lighting();
        break;
    case 0x22:                                      // TEXCOORD
        D.raw_tc[0] = (int16_t)p[0]; D.raw_tc[1] = (int16_t)(p[0] >> 16);
        if (D.tex_param >> 30 == 1) {
            for (int i = 0; i < 2; ++i)
                D.tc[i] = (int16_t)(((int64_t)D.raw_tc[0] * M.tex[i] + (int64_t)D.raw_tc[1] * M.tex[4 + i] +
                                   (int64_t)M.tex[8 + i] + (int64_t)M.tex[12 + i]) >> 12);
        } else {
            D.tc[0] = D.raw_tc[0]; D.tc[1] = D.raw_tc[1];
        }
        break;
    case 0x23: D.vtx[0] = (int16_t)p[0]; D.vtx[1] = (int16_t)(p[0] >> 16); D.vtx[2] = (int16_t)p[1]; add_vertex(); break;
    case 0x24:
        for (int i = 0; i < 3; ++i) D.vtx[i] = (int16_t)(((p[0] >> (10 * i)) & 0x3FF) << 6);
        add_vertex();
        break;
    case 0x25: D.vtx[0] = (int16_t)p[0]; D.vtx[1] = (int16_t)(p[0] >> 16); add_vertex(); break;
    case 0x26: D.vtx[0] = (int16_t)p[0]; D.vtx[2] = (int16_t)(p[0] >> 16); add_vertex(); break;
    case 0x27: D.vtx[1] = (int16_t)p[0]; D.vtx[2] = (int16_t)(p[0] >> 16); add_vertex(); break;
    case 0x28:
        for (int i = 0; i < 3; ++i) D.vtx[i] = (int16_t)(D.vtx[i] + ((int32_t)(p[0] >> (10 * i) << 22) >> 22));
        add_vertex();
        break;
    case 0x29: D.attr_pending = p[0]; break;
    case 0x2A: D.tex_param = p[0]; break;
    case 0x2B: D.pltt_base = p[0] & 0x1FFF; break;
    case 0x30:                                      // DIF_AMB
        D.diffuse[0] = p[0] & 31; D.diffuse[1] = (p[0] >> 5) & 31; D.diffuse[2] = (p[0] >> 10) & 31;
        D.ambient[0] = (p[0] >> 16) & 31; D.ambient[1] = (p[0] >> 21) & 31; D.ambient[2] = (p[0] >> 26) & 31;
        if (p[0] & 0x8000) std::memcpy(D.vcolor, D.diffuse, 3);
        break;
    case 0x31:                                      // SPE_EMI
        D.specular[0] = p[0] & 31; D.specular[1] = (p[0] >> 5) & 31; D.specular[2] = (p[0] >> 10) & 31;
        D.emission[0] = (p[0] >> 16) & 31; D.emission[1] = (p[0] >> 21) & 31; D.emission[2] = (p[0] >> 26) & 31;
        D.shine_table_on = p[0] & 0x8000;
        break;
    case 0x32: {                                    // LIGHT_VECTOR
        int l = p[0] >> 30;
        int32_t d[3];
        for (int i = 0; i < 3; ++i) d[i] = (int32_t)(p[0] >> (10 * i) << 22) >> 22;
        for (int i = 0; i < 3; ++i)
            D.light_vec[l][i] = (int32_t)(((int64_t)d[0] * M.vec[i] + (int64_t)d[1] * M.vec[4 + i] +
                                         (int64_t)d[2] * M.vec[8 + i]) >> 12);
        break;
    }
    case 0x33: {
        int l = p[0] >> 30;
        D.light_col[l][0] = p[0] & 31; D.light_col[l][1] = (p[0] >> 5) & 31; D.light_col[l][2] = (p[0] >> 10) & 31;
        break;
    }
    case 0x34:
        for (int i = 0; i < 32; ++i)
            for (int k = 0; k < 4; ++k) D.shine_table[i * 4 + k] = (uint8_t)(p[i] >> (8 * k));
        break;
    case 0x40:                                      // BEGIN_VTXS
        D.prim = (int)(p[0] & 3);
        D.attr = D.attr_pending;
        D.nstrip = 0;
        D.strip_count = 0;
        break;
    case 0x60: {                                    // VIEWPORT (y counted from the bottom)
        uint8_t x1 = (uint8_t)p[0], y1 = (uint8_t)(p[0] >> 8), x2 = (uint8_t)(p[0] >> 16), y2 = (uint8_t)(p[0] >> 24);
        D.viewport[0] = x1;
        D.viewport[1] = (uint8_t)(191 - y2);
        D.viewport[2] = x2;
        D.viewport[3] = (uint8_t)(191 - y1);
        break;
    }
    case 0x71:                                      // POS_TEST: its vertex is the last one given too
        D.vtx[0] = (int16_t)p[0]; D.vtx[1] = (int16_t)(p[0] >> 16); D.vtx[2] = (int16_t)p[1];
        break;
    }
}

// ---- the journal ---------------------------------------------------------------------------------
// One writer, the game's thread; read by one thread at a time, whichever takes g_taken: a 2D engine's when it has no line to
// draw, or the game's own while it waits. Places in it count words and go on for ever; the array is one command longer than
// what they are taken modulo of, so that a command is always whole in it.
static const uint32_t kNone[1] = {0};
enum : uint32_t { kSwap = 0xF0, kAcknowledge = 0xF1 };  // beside the commands: the lists change hands; GXSTAT bit 15 written
static const uint32_t kLongest = 33;                // the words of the longest command, with its first
static const uint32_t kAtOnce = 2048;               // ... that at most, and read at a time
static std::vector<uint32_t> g_journal;
static uint32_t* g_first;                           // ... its words
static uint32_t g_words;                            // its length, a power of two
static uint32_t g_at_once;                          // words shown to the readers at a time (each time may wake a thread)
static bool g_deferred;
static uint32_t g_given, g_told, g_seen;            // the writer's: written up to here; shown up to here; read up to here, when last asked
static uint32_t g_swap_at;                          // ... the end of the last swap
static uint64_t g_since;                            // vertices given since the last swap
static bool g_may_be_full;                          // ... before it, so many that a list may have run over, and that not looked at yet
GxWork g_gx_work;
alignas(64) static std::atomic<uint32_t> g_shown{0};
alignas(64) static std::atomic<uint32_t> g_drawn{0};
static std::atomic<bool> g_taken{false}, g_timed{false};
static std::atomic<uint64_t> g_work_ticks{0};

static inline void draw_one(uint32_t cmd, const uint32_t* p) {
    if (cmd < 0x80) { draw_command(cmd, p); return; }
    if (cmd == kAcknowledge) { D.m->sp_proj = D.m->sp_tex = 0; return; }
    std::swap(g_render, g_build);
    g_build.verts.clear();
    g_build.polys.clear();
    g_build.nverts_ds = 0;
    GXT(g_build.owner.clear();)
}

bool gx_pending() { return g_drawn.load() != g_shown.load() && !g_taken.load(); }

bool gx_work(bool own) {
    if (g_drawn.load(std::memory_order_relaxed) == g_shown.load(std::memory_order_acquire)) return false;
    if (g_taken.exchange(true, std::memory_order_acquire)) return false;
    const uint32_t from = g_drawn.load(std::memory_order_relaxed), end = g_shown.load(std::memory_order_acquire);
    if (from == end) {                              // (done meanwhile: and then the array may be on its way to another length)
        g_taken.store(false, std::memory_order_release);
        return false;
    }
    const uint64_t t = !own && g_timed.load(std::memory_order_relaxed) ? perf_now() : 0;
    const uint32_t *const first = g_first, mask = g_words - 1;
    uint32_t at = from;
    while (at != end && at - from < kAtOnce) {
        const uint32_t* w = first + (at & mask);
        const uint32_t cmd = w[0] & 0xFF;
        draw_one(cmd, w + 1);
        at += 1 + (w[0] >> 8);
        if (cmd == kSwap) break;                    // (someone may wait for just this)
    }
    if (t) g_work_ticks.fetch_add(perf_now() - t, std::memory_order_relaxed);
    g_drawn.store(at, std::memory_order_release);
    g_taken.store(false, std::memory_order_release);
    return at != from;
}

static void show() {
    if (g_told == g_given) return;
    g_told = g_given;
    g_shown.store(g_given);
    gpu2d_wake();
}

// Up to where the journal is read. A swap behind that is moved up to it: places are compared by their difference, and none may
// be left 2^31 words behind (a game may well give no swap for so long).
static void look() {
    g_seen = g_drawn.load(std::memory_order_acquire);
    if ((int32_t)(g_seen - g_swap_at) > 0) g_swap_at = g_seen;
}

// Until the journal is read up to `at`; what no other thread has taken is done here.
static void wait_until(uint32_t at) {
    if (!g_deferred) return;
    show();
    auto there = [&] { look(); return (int32_t)(g_seen - at) >= 0; };
    if (there()) return;
    PerfIn perf(PERF_3D_WAIT);
    ++g_gx_work.waits;
    for (int n = 0; !there();) {
        nds_worker_check();
        if (gpu2d_abandoned()) return;
        { PerfIn mine(PERF_3D); if (gx_work(true)) continue; }
        gpu2d_relax(n++);
    }
    if (gx_pending()) gpu2d_wake();                 // (left by this thread, with the others asleep)
}

void gx_settle() { wait_until(g_given); }

__attribute__((noinline)) static void make_room() {
    look();
    if (g_given + kLongest - g_seen <= g_words) return;
    ++g_gx_work.full;
    wait_until(g_given - std::min(g_words / 2, g_words - kLongest));
}
__attribute__((noinline)) static void show_some() {
    g_gx_work.most = std::max(g_gx_work.most, g_given - g_drawn.load(std::memory_order_relaxed));
    show();
}

static inline void journal(uint32_t cmd, uint32_t n, const uint32_t* p) {
    if (!g_deferred) { draw_one(cmd, p); return; }
    if (__builtin_expect(g_given + kLongest - g_seen > g_words, 0)) make_room();
    uint32_t* w = g_first + (g_given & (g_words - 1));
    w[0] = cmd | n << 8;
    put_words(w + 1, p, n);
    g_given += 1 + n;
    if (__builtin_expect(g_given - g_told >= g_at_once, 0)) show_some();
}

void gx_deferred(bool on, uint32_t words) {
    gx_settle();
    if (on) {
        uint32_t n = 64;                            // (room for a command, whatever is asked)
        while (n < words) n *= 2;
        if (n != g_words) {
            try { std::vector<uint32_t>(n + kLongest).swap(g_journal); } catch (const std::bad_alloc&) { return; }
            g_words = n;
            g_first = g_journal.data();
            g_at_once = std::min(kAtOnce, n / 4);
        }
        if (!g_deferred) g_back = g_front;
    }
    D.m = on ? &g_back : &g_front;
    g_deferred = on;
    gpu2d_more(on);
}
bool gx_is_deferred() { return g_deferred; }

// DISP3DCNT is about to be read or written: its overflow bit, if a list has run over. A vertex ends at most one polygon,
// of at most 10 corners once cut: with fewer than so many vertices given nothing can have run over, and nothing is waited for.
void gx_disp3dcnt() {
    if (!g_may_be_full && g_since <= 6144 / 10) return;
    gx_settle();
    g_may_be_full = false;
    if (!D.full) return;
    D.full = false;
    io_set16(9, 0x04000060u, (uint16_t)(io_reg16(9, 0x04000060u) | 0x2000));
    nds_once("gx", 1, "3D: the polygon or vertex list is full (DS limits): polygons dropped");
}

// The drawing half's counts, added to the others.
void gx_counts() {
    gx_settle();
#ifndef NDS_GX_TRACE
    for (int k = 0; k < GX_N; ++k) { g_gx_count[k] += g_made[k]; g_made[k] = 0; }
#endif
    g_gx_work.ticks = g_work_ticks.exchange(0);
}

// A command of the game's half: a swap, the tests.
static void game_command(uint32_t cmd, const uint32_t* p) {
    switch (cmd) {
    case 0x50:                                      // SWAP_BUFFERS: at the VBlank
        g_swap_pending = true;
        g_swap_param = p[0];
        if (g_deferred) show();                     // (nothing more comes until then)
        break;
    case 0x70: box_test(p); break;
    case 0x71: {                                    // POS_TEST
        const int16_t vtx[3] = {(int16_t)p[0], (int16_t)(p[0] >> 16), (int16_t)p[1]};
        update_clip(g_front);
        by_rows(g_pos_result, g_front.clip, vtx[0], vtx[1], vtx[2], 0x1000);
        break;
    }
    case 0x72: {                                    // VEC_TEST
        int32_t n[3];
        for (int i = 0; i < 3; ++i) n[i] = (int32_t)(p[0] >> (10 * i) << 22) >> 22;
        for (int i = 0; i < 3; ++i) {
            int32_t r = (int32_t)(((int64_t)n[0] * g_front.vec[i] + (int64_t)n[1] * g_front.vec[4 + i] + (int64_t)n[2] * g_front.vec[8 + i]) >> 9);
            g_vec_result[i] = (int16_t)((r & 0x1000) ? (r | 0xF000) : (r & 0x0FFF));
        }
        break;
    }
    default: break;                                 // NOP; END_VTXS: nothing on the DS either
    }
    if (cmd == 0x71) journal(cmd, kParams[cmd], p); // (its vertex is the last one given, for the next that gives a part of one)
}

// A command, where it is given: what the game may ask about now, the rest to the drawing half.
static void exec(uint32_t cmd, const uint32_t* p) {
    const uint32_t whose = kWhose.of[cmd & 0xFF];
    if (whose <= TO_VERTEX) {
        g_since += whose;                           // (a vertex: one more)
    } else if (whose == TO_MATRIX) {
        ++g_gx_count[GX_MATRIX];
        if (g_deferred) matrix(g_front, cmd, p);
    } else {
        if (whose == TO_GAME) game_command(cmd, p);
        else nds_once("gx cmd", cmd, "3D: command %02X not known", cmd);
        return;
    }
    journal(cmd, kParams[cmd], p);
}

static void fifo_irq();
static constexpr size_t kMostQueued = 4u << 20;     // words

static void run(uint32_t cmd, const uint32_t* p, uint32_t id) {
    (void)id;
    GXT(uint64_t before[GX_N];)
    GXT(std::copy(g_gx_count, g_gx_count + GX_N, before);)
    GXT(g_running = id;)
    exec(cmd, p);
    GXT(gxt_ran(id, before, g_gx_count);)
}

static uint32_t g_wanted;                           // the entries of the command that waits for room
static bool g_waits;                                // ... its CPU, maybe in the middle of a DMA, or of a word of packed commands
static bool g_dma_later;                            // the FIFO's DMA was to be started meanwhile
static bool no_room() { return g_swap_pending && g_entries + g_wanted > kFifo + kPipe; }

// A whole command: now, or behind a swap.
static void command(uint32_t cmd, const uint32_t* p) {
    uint32_t id = 0;
    GXT(id = gxt_command(cmd);)
    if (g_swap_pending) {
        g_wanted = entries(kParams[cmd & 0xFF]);
        if (__builtin_expect(no_room(), 0)) { g_waits = true; nds_stall(no_room); g_waits = false; }
    }
    if (g_swap_pending) {
        const uint32_t n = kParams[cmd & 0xFF];
        // (only a DMA started by the display gives more than there is room for: it has no CPU to keep waiting)
        if (__builtin_expect(g_queue_end > kMostQueued, 0)) nds_fatal("3D: %u commands wait for a swap", g_queued);
        if (__builtin_expect(g_queue_end + 2 + kLongest > g_queue.size(), 0)) g_queue.resize(std::max<size_t>(1024, 2 * g_queue.size()));
        uint32_t* w = &g_queue[g_queue_end];
        *w++ = (cmd & 0xFF) | n << 8;
        GXT(*w++ = id; ++g_queue_end;)
        put_words(w, p, n);
        g_queue_end += 1 + n;
        ++g_queued;
        g_entries += entries(n);
        fifo_irq();                                 // (no longer below half, or empty: its request may go)
        return;
    }
    run(cmd, p, id);
}

// The commands packed in the last word that need no parameters run now; the next one with parameters waits for them.
static inline void unpack() {
    while (g_ncmds > 0) {
        const uint32_t c = g_cmds & 0xFF;
        g_cmds >>= 8;
        --g_ncmds;
        if (!known(c)) nds_once("gx cmd", c, "3D: packed command %02X not known", c);
        const int need = kParams[c];
        if (need == 0) {
            if (c) command(c, g_params);
            if (!g_cmds) g_ncmds = 0;               // only NOPs left in the word
            continue;
        }
        g_cur = (int)c; g_need = need; g_got = 0;
        return;
    }
}

#ifndef NDS_GX_TRACE
// What a command is to the way below: the number of its words, 0 for one that does nothing here (NOP, END_VTXS), kVertex beside
// a vertex's; kOther: not the drawing half's alone, or no command.
enum : uint8_t { kVertex = 0x40, kOther = 0x80 };
static const struct Straight {
    uint8_t of[256] = {};
    constexpr Straight() {
        for (int c = 0; c < 256; ++c) of[c] = kWhose.of[c] == TO_PICTURE ? kParams[c] : kWhose.of[c] == TO_VERTEX ? kParams[c] | kVertex : kOther;
        of[0x00] = of[0x41] = 0;
    }
} kStraight;

// The words that are the drawing half's alone, straight into its journal: nearly all that a game gives. With a journal, no swap
// pending, and at a command's first parameter or at a word of commands. Up to the first command of another kind (a matrix, a
// swap), which is run as any other, or one whose words are not all here; what comes after what it returns.
static const uint32_t* straight(const uint32_t* w, const uint32_t* const end) {
    uint32_t *const first = g_first, mask = g_words - 1;
    uint32_t given = g_given, vertices = 0, cmds = g_cmds;
    int ncmds = g_ncmds, cur = g_cur;
    bool other = false;
    while (!other) {
        if (cur < 0) {
            if (w == end) break;
            cmds = *w++;
            ncmds = 4;
        } else {
            const uint32_t kind = kStraight.of[cur], n = kind & 63;
            if (kind & kOther || end - w < (ptrdiff_t)n) break;
            if (__builtin_expect(given + kLongest - g_seen > g_words, 0)) { g_given = given; make_room(); }
            uint32_t* const to = first + (given & mask);
            to[0] = (uint32_t)cur | n << 8;
            put_words(to + 1, w, n);
            w += n;
            given += 1 + n;
            vertices += kind >> 6;
            if (__builtin_expect(given - g_told >= g_at_once, 0)) { g_given = given; show_some(); }
        }
        for (cur = -1; cmds; ) {
            const uint32_t c = cmds & 0xFF, kind = kStraight.of[c];
            if ((other = kind & kOther)) break;
            cmds >>= 8;
            --ncmds;
            if (kind) { cur = (int)c; break; }
        }
    }
    g_given = given;
    g_since += vertices;
    g_cmds = cmds;
    g_ncmds = cmds ? ncmds : 0;
    g_cur = cur;
    if (cur >= 0) { g_need = kParams[cur]; g_got = 0; }
    if (other) unpack();
    return w;
}
#endif

static void fifo_words(const uint32_t* w, uint32_t n) {
    g_gx_count[GX_WORDS] += n;
    for (const uint32_t* const end = w + n; w != end;) {
#ifndef NDS_GX_TRACE
        if (g_deferred && !g_swap_pending && (g_cur < 0 || !g_got)) {
            const uint32_t* const from = w;
            if ((w = straight(w, end)) != from) continue;
        }
#endif
        GXT(gxt_word(-1);)
        if (g_cur >= 0) {                           // a parameter of the command being gathered
            const uint32_t c = (uint32_t)g_cur;
#ifndef NDS_GX_TRACE
            if (!g_got && end - w >= g_need) {      // all of them here: from where they lie
                const uint32_t* p = w;
                w += g_need;
                g_cur = -1;
                command(c, p);
                unpack();
                continue;
            }
#endif
            g_params[g_got++] = *w++;
            if (g_got < g_need) continue;
            g_cur = -1;
            command(c, g_params);
        } else {
            g_cmds = *w++;
            g_ncmds = 4;
        }
        unpack();
    }
}
static void fifo_word(uint32_t v) { fifo_words(&v, 1); }

// GXFIFO's words from a DMA or an stm, straight (gx_write's way for an address of the FIFO, without the I/O dispatch on the way)
void gx_fifo(uint32_t v) {
    PerfIn perf(PERF_3D);
    fifo_word(v);
}
void gx_fifo_block(const uint32_t* w, uint32_t n) {
    PerfIn perf(PERF_3D);
    fifo_words(w, n);
}

static int g_port_got[0x80];
static uint32_t g_port_params[0x80][32];

static void port_write(uint32_t cmd, uint32_t v) {
    ++g_gx_count[GX_WORDS];
    GXT(gxt_word((int)cmd);)
    int need = kParams[cmd];
    if (need == 0) { command(cmd, g_port_params[cmd]); return; }
    if (need == 1) { command(cmd, &v); return; }
    g_port_params[cmd][g_port_got[cmd]++] = v;
    if (g_port_got[cmd] < need) return;
    g_port_got[cmd] = 0;
    command(cmd, g_port_params[cmd]);
}

// ---- the registers ------------------------------------------------------------------------------
static uint32_t gxstat() {
    uint32_t v = g_stat & 0xC0000002u;
    v |= (g_front.sp_pos & 31) << 8 | (g_front.sp_proj & 1) << 13 | (uint32_t)g_front.error << 15;
    uint32_t n = std::min(fifo_level(), kFifo);
    v |= n << 16;
    if (n < 128) v |= 1u << 25;
    if (n == 0) v |= 1u << 26;
    if (g_swap_pending) v |= 1u << 27;
    return v;
}

static void fifo_irq() {
    uint32_t m = g_stat >> 30, n = fifo_level();
    bool set = nds_cpu(9).iflags & (1u << 21);
    if ((m == 1 && n < 128) || (m == 2 && n == 0)) { if (!set) nds_irq_raise(9, 21); }   // (counted once a rise)
    else if (set) {     // its request is a level: gone with its cause (melonDS)
        nds_cpu(9).iflags &= ~(1u << 21);
        nds_irq_update(9);
    }
}

void gx_write(uint32_t a, uint32_t v, int size) {
    PerfIn perf(PERF_3D);
    uint32_t off = a - 0x04000320u;
    if (a >= 0x04000400u && a < 0x04000440u) {
        if (size != 4) nds_once("gx", 2, "3D: a %d-byte write to GXFIFO", size);
        fifo_word(v);
        return;
    }
    if (a >= 0x04000440u && a < 0x04000600u) {
        if (size != 4) nds_once("gx", 3, "3D: a %d-byte write to a command port", size);
        port_write((a - 0x04000400u) >> 2, v);
        return;
    }
    if (a == 0x04000600u || a == 0x04000602u) {     // GXSTAT: the FIFO interrupt's mode, the error bit acknowledged
        uint32_t w = (a == 0x04000602u && size == 2) ? v << 16 : v;
        if (size == 4 || a == 0x04000602u) g_stat = (g_stat & ~0xC0000000u) | (w & 0xC0000000u);
        if ((size == 4 || a == 0x04000600u) && (w & 0x8000)) { g_front.error = false; g_front.sp_proj = 0; g_front.sp_tex = 0; journal(kAcknowledge, 0, kNone); }
        fifo_irq();
        return;
    }
    if (off + size <= sizeof g_regs) std::memcpy(&g_regs[off], &v, size);
}

uint32_t gx_read(uint32_t a, int size) {
    (void)size;
    uint32_t off = a & ~3u;
    if (off == 0x04000600u) return gxstat();
    if (off == 0x04000604u) { gx_settle(); return (uint32_t)g_build.polys.size() | g_build.nverts_ds << 16; }
    if (off >= 0x04000620u && off < 0x04000630u) return (uint32_t)g_pos_result[(off - 0x04000620u) >> 2];
    if (off >= 0x04000630u && off < 0x04000636u) {
        uint32_t i = (off - 0x04000630u) >> 1;
        return (uint16_t)g_vec_result[i] | (i < 2 ? (uint32_t)(uint16_t)g_vec_result[i + 1] << 16 : 0);
    }
    if (off >= 0x04000640u && off < 0x04000680u) { update_clip(g_front); return (uint32_t)g_front.clip[(off - 0x04000640u) >> 2]; }
    if (off >= 0x04000680u && off < 0x040006A4u) {
        uint32_t i = (off - 0x04000680u) >> 2;
        return (uint32_t)g_front.vec[(i / 3) * 4 + i % 3];
    }
    uint32_t o = off - 0x04000320u, v = 0;
    if (o + 4 <= sizeof g_regs) std::memcpy(&v, &g_regs[o], 4);
    return v;
}

// ---- the swap, and the rendering engine's job -----------------------------------------------------
void gx_vblank() {
    if (!g_swap_pending) return;
    PerfIn perf(PERF_3D);
    g_timed.store(g_perf, std::memory_order_relaxed);
    g_swap_pending = false;
    journal(kSwap, 0, kNone);
    g_swap_at = g_given;
    g_may_be_full |= g_since > 6144 / 10;
    g_since = 0;
    g_render_manual = g_swap_param & 1;
    g_render_wbuf = g_swap_param & 2;
    ++g_swaps;
    while (g_queued && !g_swap_pending) {
        const uint32_t *w = &g_queue[g_queue_at], cmd = w[0] & 0xFF, n = w[0] >> 8;
        uint32_t id = 0;
        GXT(id = *++w; ++g_queue_at;)
        --g_queued;
        g_entries -= entries(n);
        g_queue_at += 1 + n;
        run(cmd, w + 1, id);                        // (which adds nothing to the queue)
    }
    // (another swap among them: what is behind it to the front, or the queue would only ever grow)
    std::copy(g_queue.begin() + (long)g_queue_at, g_queue.begin() + (long)g_queue_end, g_queue.begin());
    g_queue_end -= g_queue_at;
    g_queue_at = 0;
    if (g_deferred) show();
    // (one that waited for the FIFO to be below half full; not inside of a DMA or a word that is not over: that goes on first)
    if (g_waits) g_dma_later = true;
    else dma_event(9, 7);
    fifo_irq();
}

bool gx_takes_dma() { return !g_swap_pending || fifo_level() < kFifo / 2; }

void gx_line() {
    if (g_dma_later && !g_waits) { g_dma_later = false; dma_event(9, 7); }
    fifo_irq();
}
void gx_fifo_irq() { fifo_irq(); }

static uint16_t r16(uint32_t a) { uint16_t v; std::memcpy(&v, &g_regs[a - 0x04000320u], 2); return v; }

void (*g_job_hook)();
void gx_render_start() {
    if (!g_2d_on) return;                           // a headless run with no picture of the next frame
    if (g_job_hook) { PerfIn perf(PERF_2D_WAIT); g_job_hook(); }
    PerfIn perf(PERF_3D);
    gx_disp3dcnt();
    wait_until(g_swap_at);                          // the last swap's lists are whole, and this thread's until the next one
    Render3dJob& J = g_job;
    bool changed = !J.valid;
    auto set = [&](auto& to, auto v) { if (to != v) { to = v; changed = true; } };
    J.valid = true;
    J.frame = g_swaps;
    static_assert(sizeof(GxVertex) == 48, "compared as bytes: no padding");
    if (J.verts.size() != g_render.verts.size() ||
        (!J.verts.empty() && std::memcmp(J.verts.data(), g_render.verts.data(), J.verts.size() * sizeof(GxVertex)))) {
        J.verts = g_render.verts;
        changed = true;
    }
    // the order of drawing: opaque polygons, then translucent ones; each sorted by y
    // unless SWAP_BUFFERS asked for the translucent ones in their own order
    static std::vector<GxPoly> polys;
    polys.clear();
    for (const GxPoly& p : g_render.polys) if (!p.translucent) polys.push_back(p);
    size_t nopaque = polys.size();
    for (const GxPoly& p : g_render.polys) if (p.translucent) polys.push_back(p);
    auto by_y = [](const GxPoly& a, const GxPoly& b) { return a.sortkey < b.sortkey; };
    std::stable_sort(polys.begin(), polys.begin() + (long)nopaque, by_y);
    if (!g_render_manual) std::stable_sort(polys.begin() + (long)nopaque, polys.end(), by_y);
    if (!std::equal(polys.begin(), polys.end(), J.polys.begin(), J.polys.end(), [](const GxPoly& a, const GxPoly& b) {
            return a.first == b.first && a.n == b.n && a.attr == b.attr && a.tex == b.tex && a.pal == b.pal &&
                   a.translucent == b.translucent && a.front == b.front; })) {
        J.polys.swap(polys);
        changed = true;
    }
#ifdef NDS_GX_TRACE
    std::vector<uint32_t> of(J.verts.size()), owner;
    for (size_t i = 0; i < g_render.polys.size(); ++i) of[g_render.polys[i].first] = g_render.owner[i];
    for (const GxPoly& p : J.polys) owner.push_back(of[p.first]);
    gxt_job(owner.data(), owner.size());
#endif
    // The registers without their bits that no picture is made of: a game that acknowledges DISP3DCNT's bits 12 and 13 (a line
    // not done in time, a list run over) at each VBlank would else have every scene drawn again, one that it changes 30 times
    // a second twice over.
    set(J.wbuffer, g_render_wbuf);
    set(J.disp3dcnt, (uint16_t)(io_reg16(9, 0x04000060u) & 0x4FFF));
    uint32_t w;
    std::memcpy(&w, &g_regs[0x350 - 0x320], 4);
    set(J.clear_color, w & 0x3F1FFFFFu);
    set(J.clear_depth, (uint16_t)(r16(0x04000354u) & 0x7FFF));
    set(J.clrimage_offset, r16(0x04000356u));
    set(J.alpha_ref, (uint8_t)(g_regs[0x340 - 0x320] & 31));
    for (int i = 0; i < 8; ++i) set(J.edge[i], (uint16_t)(r16(0x04000330u + 2 * i) & 0x7FFF));
    std::memcpy(&w, &g_regs[0x358 - 0x320], 4);
    set(J.fog_color, w & 0x1F7FFFu);
    set(J.fog_offset, (uint16_t)(r16(0x0400035Cu) & 0x7FFF));
    for (int i = 0; i < 32; ++i) set(J.fog_table[i], (uint8_t)(g_regs[0x360 - 0x320 + i] & 0x7F));
    for (int i = 0; i < 32; ++i) set(J.toon[i], (uint16_t)(r16(0x04000380u + 2 * i) & 0x7FFF));
    const bool all = J.tex.empty();                 // (none before: the first, or after a reset)
    J.tex.resize(0x80000);
    J.texpal.resize(0x18000);
    bool tex = vram_sync(VRAM_TEX, J.tex.data(), 0x80000, all);
    if (vram_sync(VRAM_TEXPAL, J.texpal.data(), 0x18000, all)) tex = true;
    if (tex || !J.tex_serial) { ++J.tex_serial; changed = true; }
    if (changed) ++J.serial;
    display_read3d_soon(gpu2d_capture_soon());
}

const Render3dJob& gx_job() { return g_job; }

// The job as a file, for tools/mdsrun's ref3d to draw with melonDS's software renderer (a picture to compare with):
// "NDS3D2", then little-endian: the vertex and polygon counts, the registers, the vertices, the polygons, the
// texture and texture-palette slots. (Not the picture: what was asked of the rendering engine.)
bool gx_dump_job(const char* path) {
    const Render3dJob& J = g_job;
    FILE* f = std::fopen(path, "wb");
    if (!f) return false;
    auto put = [&](const void* p, size_t n) { std::fwrite(p, 1, n, f); };
    auto u8 = [&](uint32_t v) { uint8_t b = (uint8_t)v; put(&b, 1); };
    auto u16 = [&](uint32_t v) { uint16_t b = (uint16_t)v; put(&b, 2); };
    auto u32 = [&](uint32_t v) { put(&v, 4); };
    auto f32 = [&](float v) { put(&v, 4); };
    put("NDS3D2\0\0", 8);
    u32((uint32_t)J.verts.size());
    u32(J.valid ? (uint32_t)J.polys.size() : 0);
    u16(J.disp3dcnt); u8(J.wbuffer); u32(J.clear_color); u16(J.clear_depth); u16(J.clrimage_offset); u8(J.alpha_ref);
    for (uint16_t e : J.edge) u16(e);
    u32(J.fog_color); u16(J.fog_offset);
    for (uint8_t t : J.fog_table) u8(t);
    for (uint16_t t : J.toon) u16(t);
    for (const GxVertex& v : J.verts) {
        u32((uint32_t)v.x); u32((uint32_t)v.y); u32((uint32_t)v.z); u32((uint32_t)v.w);
        u16((uint16_t)v.ix); u16((uint16_t)v.iy);
        f32(v.r); f32(v.g); f32(v.b); f32(v.s); f32(v.t);
    }
    if (J.valid)
        for (const GxPoly& p : J.polys) { u32(p.first); u32(p.n); u32(p.attr); u32(p.tex); u32(p.pal); u8(p.translucent); u8(p.front); }
    std::vector<uint8_t> tex(J.tex), pal(J.texpal);
    tex.resize(0x80000);
    pal.resize(0x18000);
    put(tex.data(), tex.size());
    put(pal.data(), pal.size());
    bool ok = !std::ferror(f);
    return std::fclose(f) == 0 && ok;
}

void gx_reset() {
    gx_settle();
    if (g_job_hook) g_job_hook();
    std::memset(g_regs, 0, sizeof g_regs);
    Matrices& M = g_front;
    identity(M.proj); identity(M.pos); identity(M.vec); identity(M.tex);
    M.clip_dirty = true;
    M.sp_proj = M.sp_tex = M.sp_pos = 0;
    M.mode = 0;
    M.error = false;
    if (g_deferred) g_back = g_front;
    g_stat = 0;
    g_waits = g_dma_later = false;
    D.viewport[0] = 0; D.viewport[1] = 0; D.viewport[2] = 255; D.viewport[3] = 191;
    D.prim = -1;
    D.full = false;
    g_since = 0;
    g_may_be_full = false;
    g_build = Lists{};
    g_render = Lists{};
    uint64_t serial = g_job.serial, tex_serial = g_job.tex_serial;
    g_job = Render3dJob{};
    g_job.serial = serial + 1;                      // never a serial seen before
    g_job.tex_serial = tex_serial + 1;              // (its textures are gone too: a renderer's copy is not them)
    g_swap_pending = false;
    g_queue.clear();
    g_queue_at = g_queue_end = 0;
    g_queued = g_entries = 0;
    g_cur = -1; g_ncmds = 0;
    std::memset(g_port_got, 0, sizeof g_port_got);
}
