// ndskit runtime — the two 2D engines, in software, a line at a time.
//
// Engine A's registers are at 0x04000000, engine B's at 0x04001000; their
// palettes at 0x05000000 and 0x05000400 (backgrounds, then sprites), OAM at
// 0x07000000 and 0x07000400, their VRAM through the bank areas. A line is
// drawn as it starts, with the registers as they are then (a write in the
// HBlank before it counts, as on the DS).
//
// The layers: backgrounds in text, affine, extended (affine with 16-bit
// entries, 256-colour and direct-colour bitmaps) and large-bitmap forms,
// with 16 or 256 colours and the extended palettes; sprites (OBJ) in tiles,
// 1D and 2D mapping, 16 and 256 colours, affine and double-size, bitmaps,
// semi-transparent and window sprites; mosaic; windows 0, 1 and the OBJ window;
// blending (alpha, brighter, darker); the master brightness; the display
// modes "off" (white), graphics and VRAM display. On engine A, BG0 can be
// the 3D layer: its pixels are left to the compositor (nds.h's two words),
// which has the 3D picture at the window's resolution.
//
// Threads: the two engines share nothing but what they read, so each may have
// a thread of its own (gpu2d_threads). A line is handed over with the registers
// as they are at its start, and the palettes' colours as they are then (a set
// of its own: colours()); so are the pages of VRAM that a game writes while they
// are drawn (Version). Whoever writes to other memory the engines read (OAM, the
// rest of their VRAM, the banks' mapping) calls gpu2d_sync first, which waits for
// the lines handed over so far: the picture is the same as without.
//
// Colours are kept as the DS keeps them inside, 6 bits a component: a
// palette's 5-bit component c is 2c.
#include "nds.h"
#include "render3d.h"
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <mutex>
#include <thread>
#ifdef __aarch64__
#include <arm_neon.h>
#endif

Gpu2dFrame g_2d;

static int32_t g_ref[2][2][2];                      // [engine][BG2, BG3][x, y]: the affine reference points

static uint32_t reg32(uint32_t a) { return io_reg(9, a); }
static uint16_t reg16(uint32_t a) { return io_reg16(9, a); }

static int32_t sext28(uint32_t v) { return (int32_t)(v << 4) >> 4; }

static void reload_refs(int e) {
    uint32_t io = e ? 0x04001000u : 0x04000000u;
    for (int k = 0; k < 2; ++k) {
        g_ref[e][k][0] = sext28(reg32(io + 0x28 + 0x10 * k));
        g_ref[e][k][1] = sext28(reg32(io + 0x2C + 0x10 * k));
    }
}

void gpu2d_reset() {
    std::memset(&g_2d, 0, sizeof g_2d);
    std::memset(g_ref, 0, sizeof g_ref);
    gpu2d_keeps_lost();
}

void gpu2d_written(uint32_t off) {
    int e = off >= 0x1000 ? 1 : 0;
    uint32_t r = off & 0xFFF;
    if (r >= 0x28 && r < 0x30) {
        int k = 0, xy = (r - 0x28) >> 2;
        g_ref[e][k][xy] = sext28(reg32((e ? 0x04001000u : 0x04000000u) + (r & ~3u)));
    } else if (r >= 0x38 && r < 0x40) {
        int k = 1, xy = (r - 0x38) >> 2;
        g_ref[e][k][xy] = sext28(reg32((e ? 0x04001000u : 0x04000000u) + (r & ~3u)));
    }
}

void gpu2d_vblank() {
    reload_refs(0);
    reload_refs(1);
}

bool gpu2d_top_is_a() { return io_reg16(9, 0x04000304u) & 0x8000; }

// ---- colours ---------------------------------------------------------------------------------
static inline uint32_t c666(uint16_t c) {
    return (uint32_t)(c & 0x1F) << 1 | (uint32_t)(c >> 5 & 0x1F) << 7 | (uint32_t)(c >> 10 & 0x1F) << 13;
}
static inline uint32_t blend(uint32_t a, uint32_t b, uint32_t eva, uint32_t evb) {
    uint32_t out = 0;
    for (int s = 0; s < 18; s += 6) {
        uint32_t v = ((a >> s & 63) * eva + (b >> s & 63) * evb + 8) >> 4;
        out |= (v > 63 ? 63 : v) << s;
    }
    return out;
}
static inline uint32_t brighter(uint32_t a, uint32_t evy) {
    uint32_t out = 0;
    for (int s = 0; s < 18; s += 6) {
        uint32_t c = a >> s & 63;
        out |= (c + ((63 - c) * evy >> 4)) << s;
    }
    return out;
}
static inline uint32_t darker(uint32_t a, uint32_t evy) {
    uint32_t out = 0;
    for (int s = 0; s < 18; s += 6) {
        uint32_t c = a >> s & 63;
        out |= (c - ((c * evy + 7) >> 4)) << s;
    }
    return out;
}

// ---- the captured pictures the host keeps (nds.h, gpu2d_keep) ----------------------------------
// The lines only read these; they change where no line is being drawn: at a capture (line 192), between frames, and as
// VRAM a line may read is written (gpu2d_sync comes first).
namespace {
struct Keep {
    bool live = false;                              // VRAM has some of it
    bool ready = false;                             // ... and the host all of it
    bool only3d = false;
    uint32_t at = 0, bank = 0;                      // where it begins: the offset in the bank, the bank's own in VRAM
    int shift = 8, h = 0;                           // its width (1 << shift) and height
    bool gone[192] = {};                            // the rows written over since
    uint16_t px[256 * 192];                         // what the capture wrote
};
Keep g_keep[kKeeps];
bool g_keeps_on;
int g_keep_now = -1;                                // this frame's capture, not yet taken by the host
bool g_keep_own;                                    // ... its words are g_keep_words
uint32_t g_keep_words[192][256][2];
std::atomic<uint32_t> g_keep_shown{0};              // the slots this frame's lines name (a bit each)

const uint32_t KEPT = 1u << 31, KEPT_3D = 1u << 18;      // (the slot: bits 16-17)
static_assert(kKeeps <= 4);
// Where in a kept picture the direct-colour pixel c at `off` of an area is; 0: in none.
inline uint32_t kept_at(int area, uint32_t off, uint16_t c) {
    const VramPage& P = g_vram_map[area][vram_pg(area, off)];
    if (P.n != 1) return 0;                         // (two banks at once: neither's pixel)
    const uint32_t in = (uint32_t)(P.p[0] - vram_bank(0)) + (off & 0x3FFEu);
    for (int k = 0; k < kKeeps; ++k) {
        const Keep& K = g_keep[k];
        if (!K.live || !K.ready || in - K.bank >= 0x20000u) continue;
        const uint32_t i = ((in - K.bank - K.at) & 0x1FFFFu) >> 1, y = i >> K.shift;
        if (y >= (uint32_t)K.h || K.gone[y] || K.px[i] != c) continue;
        return KEPT | (K.only3d ? KEPT_3D : 0) | (uint32_t)k << 16 | y << 8 | (i & ((1u << K.shift) - 1));
    }
    return 0;
}
void keep_any() {
    g_keep_any = false;
    for (const Keep& K : g_keep) g_keep_any = g_keep_any || K.live;
}
}  // namespace
bool g_keep_any;

void gpu2d_keep_written(const uint8_t* p, uint32_t n) {
    const uint32_t in = (uint32_t)(p - vram_bank(0));
    for (Keep& K : g_keep) {
        if (!K.live || in - K.bank >= 0x20000u) continue;
        for (uint32_t o = in, end = in + n - 1;; o = std::min(o + (2u << K.shift), end)) {      // (every row it meets)
            const uint32_t y = ((o - K.bank - K.at) & 0x1FFFFu) >> (K.shift + 1);
            if (y < (uint32_t)K.h) K.gone[y] = true;
            if (o == end) break;
        }
    }
}

// whether a kept picture may be there: a line looks at what is told of it (gone) too
static bool keep_there(const uint8_t* p) {
    if (!g_keep_any) return false;
    const uint32_t in = (uint32_t)(p - vram_bank(0));
    return std::any_of(g_keep, g_keep + kKeeps, [&](const Keep& K) { return K.live && in - K.bank < 0x20000u; });
}

void gpu2d_keeps_lost() {
    for (Keep& K : g_keep) K.live = false;
    g_keep_any = false;
    g_keep_now = -1;
}
void gpu2d_keeps(bool on) {
    g_keeps_on = on;
    if (!on) gpu2d_keeps_lost();
}
int gpu2d_keep() {
    const int k = g_keep_now;
    g_keep_now = -1;
    return k;
}
void gpu2d_kept(int slot) { g_keep[slot].ready = true; }
const uint32_t* gpu2d_keep_words() { return g_keep_own ? &g_keep_words[0][0][0] : nullptr; }

// ---- one engine's line ------------------------------------------------------------------------
// A layer's pixel: the colour (RGB666) and what it is.
enum : uint32_t {
    PX_OPAQUE = 1u << 31,
    PX_3D = 1u << 30,                               // the 3D layer: its colour is the compositor's
    PX_SEMI = 1u << 29,                             // a semi-transparent sprite
    PX_BMPA = 1u << 28,                             // a bitmap sprite: its alpha in bits 24-27
    PX_KEPT = 1u << 23,                             // of a kept capture: Line::from has where
};
static const int PX_LAYER = 18;                     // bits 18-20, once on the line: 0-3 BG, 4 OBJ, 5 backdrop

// A line to draw: the engine's registers (0x00-0x6F) and what else it depends on.
// An engine's 512 colours (BG, then OBJ) as c666 makes them, as they were when a line was handed over: a palette
// written while lines are being drawn makes a new set for the lines after it (the game does not wait for those
// before), the lines before keep theirs. `users`: the lines handed over with it not yet drawn.
struct Colours {
    uint32_t c[512];
    std::atomic<uint32_t> users{0};
};

// A page of VRAM (16 KB of a bank) as it was when a line was handed over. A game may write a page that is on the screen all
// through a frame (text drawn into the tiles shown), and a wait at each line's first write is the whole line's time: the
// game's thread and the two others then work by turns. So such a page is `hot` from its first wait on: the lines handed
// over after it read copies of it (Version), none the page itself, and it is written with no wait. A copy is made at a
// line, if the page was written since the last one, in a buffer that no line reads: of the pieces (256 bytes) written
// since that buffer was a copy. A page not written so for a frame is read as it is again.
const int kHot = 8, kVersions = 64;                 // hot pages of an engine; buffers of all of them (none free: a wait)
struct Version {
    alignas(64) uint8_t b[0x4000];
    uint64_t stale = 0;                             // the pieces that are not the page's any more
    int of = 0;                                     // the page it is of, + 1: its place in VRAM / 16 KB; 0: of none
    std::atomic<uint32_t> users{0};                 // the lines handed over with it not yet drawn
};
struct Hot {
    int page = -1;                                  // -1: none
    int now = -1;                                   // the last copy
    uint64_t written = 0;                           // the pieces written since
    bool needed = false;                            // ... with lines waiting to be drawn, this frame
};

struct LineJob {
    int nversions;
    Version* versions[kHot];                        // read in place of their pages
    Colours* colours;
    int e, y;                                       // the engine, the line
    uint32_t cap;                                   // g_cap
    int32_t ref[2][2];                              // the affine reference points
    uint16_t pow, io[0x38];                         // POWCNT1; the registers
};

struct Line {
    int e;
    const LineJob* job;
    uint16_t r16(uint32_t off) const { return job->io[off >> 1]; }
    uint32_t r32(uint32_t off) const { return r16(off) | (uint32_t)r16(off + 2) << 16; }
    uint32_t dispcnt;
    int abg, aobj, abgext, aobjext;
    const VramPage *mbg, *mobj;                     // the pages of the engine's BG and OBJ areas, as this line sees them
    const uint32_t* pal6;                           // the engine's BG palette, then its OBJ palette at +256, as c666
                                                    // makes them
    const uint8_t* oam;
    uint8_t win[256];                               // the layers each pixel's window lets through (bits 0-5)
    uint32_t obj[256];                              // the sprites' line: pixel, PX_OPAQUE if any
    uint8_t objprio[256];
    uint8_t objwin[256];
    bool objs;                                      // some sprite is on the line
    uint8_t objprios;                               // the priorities its pixels were drawn with (bits 0-3)
    uint32_t top[256], below[256];                  // the two uppermost pixels, each with its layer
    uint32_t from[3][256];                          // BG2's, BG3's and the sprites' pixels with PX_KEPT: kept_at's
};

// The colours a line handed over now draws with (the game's thread): the set made last, or a new one after the
// palettes were written, made of the last one and the colours changed since. A set is taken again once the lines
// it was handed with are drawn; should the next one still have lines to draw (64 changes an engine while lines
// wait), the game waits for them.
static const int kColours = 64;
static Colours g_colours[2][kColours];
static int g_colours_now[2] = {-1, -1};
static uint32_t g_colours_at[2];                    // g_palette_writes when the set now was made
static uint16_t g_colours_raw[2][512];              // the palette it was made of
void gpu2d_sync();
static Colours* colours(int e) {
    int& now = g_colours_now[e];
    if (now >= 0 && g_colours_at[e] == g_palette_writes) return &g_colours[e][now];
    const int last = now;
    now = (now + 1) % kColours;
    Colours& s = g_colours[e][now];
    if (s.users.load(std::memory_order_acquire)) gpu2d_sync();
    uint16_t raw[512];
    std::memcpy(raw, g_palette + (e ? 0x400 : 0), sizeof raw);
    if (last < 0) {
        for (uint32_t i = 0; i < 512; ++i) s.c[i] = c666(raw[i]);
    } else {
        std::memcpy(s.c, g_colours[e][last].c, sizeof s.c);
        for (uint32_t i = 0; i < 512; ++i)
            if (raw[i] != g_colours_raw[e][i]) s.c[i] = c666(raw[i]);
    }
    std::memcpy(g_colours_raw[e], raw, sizeof raw);
    g_colours_at[e] = g_palette_writes;
    return &s;
}

static void windows(Line& L, int y) {
    uint32_t d = L.dispcnt;
    if (!(d & 0xE000)) { std::memset(L.win, 0x3F, 256); return; }
    uint16_t winout = L.r16(0x4A), winin = L.r16(0x48);
    std::memset(L.win, winout & 0x3F, 256);
    if (d & 0x8000)
        for (int x = 0; x < 256; ++x)
            if (L.objwin[x]) L.win[x] = (uint8_t)(winout >> 8 & 0x3F);
    for (int w = 1; w >= 0; --w) {
        if (!(d & (0x2000 << w))) continue;
        uint16_t h = L.r16(0x40 + 2 * w), v = L.r16(0x44 + 2 * w);
        int x1 = h >> 8, x2 = h & 0xFF, y1 = v >> 8, y2 = v & 0xFF;
        bool iny = y1 <= y2 ? (y >= y1 && y < y2) : (y >= y1 || y < y2);
        if (!iny) continue;
        uint8_t m = (uint8_t)(winin >> (8 * w) & 0x3F);
        if (x1 <= x2) {
            std::memset(L.win + x1, m, (size_t)(x2 - x1));
        } else {
            std::memset(L.win + x1, m, (size_t)(256 - x1));
            std::memset(L.win, m, (size_t)x2);
        }
    }
}

// A text background's line.
static void bg_text(const Line& L, int bg, int y, uint32_t* out) {
    uint16_t cnt = L.r16(0x08 + 2 * bg);
    uint32_t hofs = L.r16(0x10 + 4 * bg) & 0x1FF, vofs = L.r16(0x12 + 4 * bg) & 0x1FF;
    int size = cnt >> 14;
    uint32_t w = (size & 1) ? 512 : 256, h = (size & 2) ? 512 : 256;
    uint32_t yy = (y + vofs) & (h - 1);
    uint32_t charbase = ((cnt >> 2) & 15) * 0x4000u, screenbase = ((cnt >> 8) & 31) * 0x800u;
    if (L.e == 0) { charbase += ((L.dispcnt >> 24) & 7) * 0x10000u; screenbase += ((L.dispcnt >> 27) & 7) * 0x10000u; }
    bool c256 = cnt & 0x80;
    bool ext = c256 && (L.dispcnt & 0x40000000u);
    uint32_t slot = (uint32_t)bg + ((bg < 2 && (cnt & 0x2000)) ? 2 : 0);
    uint32_t rowblock = (yy >> 8) * (w == 512 ? 2 : 1);
    for (int x = 0; x < 256;) {                     // tile by tile
        uint32_t xx = (x + hofs) & (w - 1);
        uint32_t se = screenbase + (rowblock + (xx >> 8)) * 0x800 + ((yy & 0xFF) >> 3) * 64 + ((xx & 0xFF) >> 3) * 2;
        uint16_t entry = vram_r16(L.mbg, L.abg, se);
        uint32_t tile = entry & 0x3FF, flip = (entry & 0x400) ? 7 : 0, py = (yy & 7) ^ ((entry & 0x800) ? 7 : 0);
        uint32_t pal = entry >> 12, at = xx & 7;
        int n = std::min<int>(8 - (int)at, 256 - x);
        uint64_t row = 0;                           // the tile's row: 8 bytes, or 8 halves of one
        if (c256) {
            uint32_t o = charbase + tile * 64 + py * 8;
            for (int k = 0; k < 4; ++k) row |= (uint64_t)vram_r16(L.mbg, L.abg, o + 2 * k) << (16 * k);
        } else {
            uint32_t o = charbase + tile * 32 + py * 4;
            row = vram_r16(L.mbg, L.abg, o) | (uint32_t)vram_r16(L.mbg, L.abg, o + 2) << 16;
        }
        if (!row) {
            for (int k = 0; k < n; ++k) out[x + k] = 0;
        } else if (c256) {
            for (int k = 0; k < n; ++k) {
                uint32_t idx = row >> (((at + k) ^ flip) * 8) & 255;
                out[x + k] = !idx ? 0 : (ext ? c666(vram_r16(g_vram_map[L.abgext], L.abgext, slot * 0x2000 + pal * 512 + idx * 2)) : L.pal6[idx]) | PX_OPAQUE;
            }
        } else {
            for (int k = 0; k < n; ++k) {
                uint32_t idx = (uint32_t)row >> (((at + k) ^ flip) * 4) & 15;
                out[x + k] = !idx ? 0 : L.pal6[pal * 16 + idx] | PX_OPAQUE;
            }
        }
        x += n;
    }
}

// An affine background's line (the reference point already in place); kind:
// 0 affine (8-bit entries), 1 extended with 16-bit entries, 2 256-colour
// bitmap, 3 direct-colour bitmap, 4 the large bitmap. back: so many lines above this one is the line shown (mosaic; -1: none).
static void bg_affine(Line& L, int bg, int kind, uint32_t* out, int back) {
    uint16_t cnt = L.r16(0x08 + 2 * bg);
    uint32_t pr = 0x20 + 0x10 * ((uint32_t)bg - 2);
    int32_t pa = (int16_t)L.r16(pr), pc = (int16_t)L.r16(pr + 4);
    int32_t rx = L.job->ref[bg - 2][0], ry = L.job->ref[bg - 2][1];
    if (back > 0) { rx -= back * (int16_t)L.r16(pr + 2); ry -= back * (int16_t)L.r16(pr + 6); }
    int size = cnt >> 14;
    bool wrap = cnt & 0x2000;
    uint32_t w, h;
    if (kind <= 1) w = h = 128u << size;
    else if (kind == 4) { w = (size & 1) ? 1024 : 512; h = (size & 1) ? 512 : 1024; }
    else {
        static const uint32_t bw[4] = {128, 256, 512, 512}, bh[4] = {128, 256, 256, 512};
        w = bw[size]; h = bh[size];
    }
    uint32_t charbase = ((cnt >> 2) & 15) * 0x4000u, screenbase = ((cnt >> 8) & 31) * 0x800u;
    if (L.e == 0 && kind <= 1) { charbase += ((L.dispcnt >> 24) & 7) * 0x10000u; screenbase += ((L.dispcnt >> 27) & 7) * 0x10000u; }
    uint32_t bmpbase = ((cnt >> 8) & 31) * 0x4000u;
    bool ext = L.dispcnt & 0x40000000u;
    if (kind <= 1 && pa == 0x100 && pc == 0) {      // neither turned nor scaled (most often): tile by tile
        int32_t ty = ry >> 8, tx = rx >> 8;
        if (wrap) ty &= (int32_t)h - 1;
        else if (ty < 0 || ty >= (int32_t)h) { std::memset(out, 0, 256 * 4); return; }
        for (int x = 0; x < 256;) {
            int32_t t = wrap ? (tx + x) & ((int32_t)w - 1) : tx + x;
            if (t < 0 || t >= (int32_t)w) { out[x++] = 0; continue; }
            uint32_t ux = (uint32_t)t, uy = (uint32_t)ty, at = ux & 7, flip = 0, py = uy & 7, tile, pal = 0;
            if (kind == 0) {
                tile = vram_r8(L.mbg, L.abg, screenbase + (uy >> 3) * (w >> 3) + (ux >> 3));
            } else {
                uint16_t entry = vram_r16(L.mbg, L.abg, screenbase + ((uy >> 3) * (w >> 3) + (ux >> 3)) * 2);
                tile = entry & 0x3FF;
                if (entry & 0x400) flip = 7;
                if (entry & 0x800) py ^= 7;
                pal = entry >> 12;
            }
            int n = std::min<int>(8 - (int)at, 256 - x);
            uint32_t o = charbase + tile * 64 + py * 8;
            uint64_t row = 0;
            for (uint32_t k = 0; k < 4; ++k) row |= (uint64_t)vram_r16(L.mbg, L.abg, o + 2 * k) << (16 * k);
            if (!row) {
                for (int k = 0; k < n; ++k) out[x + k] = 0;
            } else {
                for (int k = 0; k < n; ++k) {
                    uint32_t idx = row >> (((at + k) ^ flip) * 8) & 255;
                    out[x + k] = !idx ? 0 : (kind == 1 && ext ? c666(vram_r16(g_vram_map[L.abgext], L.abgext, (uint32_t)bg * 0x2000 + pal * 512u + idx * 2u))
                                                                  : L.pal6[idx]) | PX_OPAQUE;
                }
            }
            x += n;
        }
        return;
    }
    // (a captured picture neither turned nor stretched: pixel by pixel in a row, line by line under each other)
    const bool straight = kind == 3 && g_keep_any && back < 0 && pa == 0x100 && !pc && !L.r16(pr + 2) && L.r16(pr + 6) == 0x100;
    for (int x = 0; x < 256; ++x, rx += pa, ry += pc) {
        int32_t tx = rx >> 8, ty = ry >> 8;
        if (wrap) { tx &= (int32_t)w - 1; ty &= (int32_t)h - 1; }
        else if (tx < 0 || ty < 0 || tx >= (int32_t)w || ty >= (int32_t)h) { out[x] = 0; continue; }
        uint32_t ux = (uint32_t)tx, uy = (uint32_t)ty;
        switch (kind) {
        case 0: {
            uint8_t tile = vram_r8(L.mbg, L.abg, screenbase + (uy >> 3) * (w >> 3) + (ux >> 3));
            uint8_t idx = vram_r8(L.mbg, L.abg, charbase + tile * 64u + (uy & 7) * 8 + (ux & 7));
            out[x] = idx ? L.pal6[idx] | PX_OPAQUE : 0;
            break;
        }
        case 1: {
            uint16_t entry = vram_r16(L.mbg, L.abg, screenbase + ((uy >> 3) * (w >> 3) + (ux >> 3)) * 2);
            uint32_t px = (ux & 7) ^ ((entry & 0x400) ? 7 : 0), py = (uy & 7) ^ ((entry & 0x800) ? 7 : 0);
            uint8_t idx = vram_r8(L.mbg, L.abg, charbase + (entry & 0x3FFu) * 64 + py * 8 + px);
            if (!idx) { out[x] = 0; break; }
            out[x] = (ext ? c666(vram_r16(g_vram_map[L.abgext], L.abgext, (uint32_t)bg * 0x2000 + (entry >> 12) * 512u + idx * 2u)) : L.pal6[idx]) | PX_OPAQUE;
            break;
        }
        case 2: case 4: {
            uint8_t idx = vram_r8(L.mbg, L.abg, (kind == 2 ? bmpbase : 0) + uy * w + ux);
            out[x] = idx ? L.pal6[idx] | PX_OPAQUE : 0;
            break;
        }
        case 3: {
            const uint32_t o = bmpbase + (uy * w + ux) * 2;
            uint16_t c = vram_r16(L.mbg, L.abg, o);
            out[x] = (c & 0x8000) ? c666(c) | PX_OPAQUE : 0;
            if (straight && out[x] && (L.from[bg - 2][x] = kept_at(L.abg, o, c))) out[x] |= PX_KEPT;
            break;
        }
        }
    }
}

// The sprites' line.
static void sprites(Line& L, int y) {
    std::memset(L.obj, 0, sizeof L.obj);
    std::memset(L.objprio, 4, sizeof L.objprio);
    std::memset(L.objwin, 0, sizeof L.objwin);
    L.objs = false;
    L.objprios = 0;
    if (!(L.dispcnt & 0x1000)) return;
    static const uint8_t kW[3][4] = {{8, 16, 32, 64}, {16, 32, 32, 64}, {8, 8, 16, 32}};
    static const uint8_t kH[3][4] = {{8, 16, 32, 64}, {8, 8, 16, 32}, {16, 32, 32, 64}};
    uint32_t d = L.dispcnt;
    bool ext = d & 0x80000000u;
    // The sprites' mosaic: blocks of so many lines and pixels, each as its first line and leftmost pixel, one that is not
    // there too. blocks: what each pixel is of, its sprite's priority and 8 for a mosaic one (kept only when `some`)
    const int mw = (L.r16(0x4C) >> 8 & 15) + 1, mh = (L.r16(0x4C) >> 12) + 1;
    uint8_t blocks[256];
    bool some = false;
    for (int i = 0; i < 128; ++i) {
        uint16_t a0, a1, a2;
        std::memcpy(&a0, L.oam + i * 8, 2);
        std::memcpy(&a1, L.oam + i * 8 + 2, 2);
        std::memcpy(&a2, L.oam + i * 8 + 4, 2);
        bool affine = a0 & 0x100;
        if (!affine && (a0 & 0x200)) continue;
        int shape = a0 >> 14, sz = a1 >> 14;
        if (shape == 3) continue;
        int w = kW[shape][sz], h = kH[shape][sz];
        int bw = w, bh = h;
        if (affine && (a0 & 0x200)) { bw *= 2; bh *= 2; }
        int dy = (y - (a0 & 0xFF)) & 0xFF;
        if (dy >= bh) continue;
        int x0 = a1 & 0x1FF;
        if (x0 >= 256) x0 -= 512;
        int mode = (a0 >> 10) & 3;
        const bool mosaic = (a0 & 0x1000) && mode != 2 && (mw > 1 || mh > 1);
        if (mosaic) {
            dy = std::max(0, dy - y % mh);
            if (!some && mw > 1) { std::memset(blocks, 0, sizeof blocks); some = true; }
        }
        uint32_t prio = (a2 >> 10) & 3;
        const uint8_t block = (uint8_t)(prio | (mosaic ? 8 : 0));
        auto nothing = [&](int X) { if (some && mode != 2 && X >= 0 && X < 256 && !L.obj[X]) blocks[X] = block; };    // (a pixel it leaves open)
        bool c256 = a0 & 0x2000;
        uint32_t tile = a2 & 0x3FF;
        int32_t pa = 0x100, pb = 0, pc = 0, pd = 0x100;
        if (affine) {
            uint32_t g = ((a1 >> 9) & 31) * 32;
            int16_t v;
            std::memcpy(&v, L.oam + g + 6, 2); pa = v;
            std::memcpy(&v, L.oam + g + 14, 2); pb = v;
            std::memcpy(&v, L.oam + g + 22, 2); pc = v;
            std::memcpy(&v, L.oam + g + 30, 2); pd = v;
        }
        uint32_t alpha = a2 >> 12;
        if (mode == 3 && alpha == 0) continue;
        if (!affine && mode != 3) {                 // (most sprites) a tile's row at a time, as the loop below would
            int ty = (a1 & 0x2000) ? h - 1 - dy : dy;
            uint32_t tbytes = c256 ? 64 : 32;
            uint32_t base = (d & 0x10) ? tile * (32u << ((d >> 20) & 3)) + (uint32_t)((ty >> 3) * (w >> 3)) * tbytes
                                       : tile * 32 + (uint32_t)(ty >> 3) * 1024;
            base += (uint32_t)(ty & 7) * (c256 ? 8 : 4);
            bool hf = a1 & 0x1000;
            for (int ct = 0; ct < w / 8; ++ct) {
                int s0 = hf ? w - 8 - ct * 8 : ct * 8;  // the leftmost of its pixels on the line
                if (x0 + s0 + 7 < 0 || x0 + s0 > 255) continue;
                uint32_t o = base + (uint32_t)ct * tbytes;
                uint64_t row = 0;
                if (c256) for (int k = 0; k < 4; ++k) row |= (uint64_t)vram_r16(L.mobj, L.aobj, o + 2 * k) << (16 * k);
                else row = vram_r16(L.mobj, L.aobj, o) | (uint32_t)vram_r16(L.mobj, L.aobj, o + 2) << 16;
                if (!row && !some) continue;
                for (int k = 0; k < 8; ++k) {       // pixel ct * 8 + k of the picture
                    int X = x0 + (hf ? w - 1 - (ct * 8 + k) : ct * 8 + k);
                    if (X < 0 || X > 255) continue;
                    uint32_t idx = c256 ? (uint32_t)(row >> (8 * k)) & 255 : (uint32_t)(row >> (4 * k)) & 15;
                    if (!idx) { nothing(X); continue; }
                    if (mode == 2) { L.objwin[X] = 1; continue; }
                    if (prio >= L.objprio[X]) continue;
                    uint32_t c;
                    if (c256) c = ext ? c666(vram_r16(g_vram_map[L.aobjext], L.aobjext, (a2 >> 12) * 512u + idx * 2)) : L.pal6[0x100 + idx];
                    else c = L.pal6[0x100 + (a2 >> 12) * 16 + idx];
                    L.obj[X] = c | PX_OPAQUE | (mode == 1 ? PX_SEMI : 0);
                    L.objprio[X] = (uint8_t)prio;
                    L.objs = true;
                    L.objprios |= (uint8_t)(1u << prio);
                    if (some) blocks[X] = block;
                }
            }
            continue;
        }
        for (int sx = 0; sx < bw; ++sx) {
            int X = x0 + sx;
            if (X < 0 || X > 255) continue;
            int tx, ty;
            if (affine) {
                int cx = sx - bw / 2, cy = dy - bh / 2;
                tx = ((pa * cx + pb * cy) >> 8) + w / 2;
                ty = ((pc * cx + pd * cy) >> 8) + h / 2;
                if (tx < 0 || ty < 0 || tx >= w || ty >= h) continue;
            } else {
                tx = (a1 & 0x1000) ? w - 1 - sx : sx;
                ty = (a1 & 0x2000) ? h - 1 - dy : dy;
            }
            uint32_t px, from = 0;
            if (mode == 3) {
                uint32_t addr;
                if (d & 0x40) addr = tile * (128u << ((d >> 22) & 1)) + ((uint32_t)ty * w + tx) * 2;
                else {
                    bool wide = d & 0x20;
                    uint32_t mask = wide ? 0x1F : 0x0F;
                    addr = (tile & mask) * 0x10 + (tile & ~mask) * 0x80 + (uint32_t)ty * (wide ? 512 : 256) + tx * 2;
                }
                uint16_t c = vram_r16(L.mobj, L.aobj, addr);
                if (!(c & 0x8000)) { nothing(X); continue; }
                px = c666(c) | PX_OPAQUE | PX_BMPA | alpha << 24;
                if (g_keep_any && !affine && !mosaic && !(a1 & 0x3000) && (from = kept_at(L.aobj, addr, c))) px |= PX_KEPT;
            } else {
                uint32_t addr;
                uint32_t tbytes = c256 ? 64 : 32;
                if (d & 0x10) addr = tile * (32u << ((d >> 20) & 3)) + ((ty >> 3) * (w >> 3) + (tx >> 3)) * tbytes;
                else addr = tile * 32 + (ty >> 3) * 1024 + (tx >> 3) * tbytes;
                uint32_t idx;
                if (c256) idx = vram_r8(L.mobj, L.aobj, addr + (ty & 7) * 8 + (tx & 7));
                else {
                    uint8_t b = vram_r8(L.mobj, L.aobj, addr + (ty & 7) * 4 + (tx & 7) / 2);
                    idx = (tx & 1) ? b >> 4 : b & 15;
                }
                if (!idx) { nothing(X); continue; }
                uint32_t c;
                if (c256) c = ext ? c666(vram_r16(g_vram_map[L.aobjext], L.aobjext, (a2 >> 12) * 512u + idx * 2)) : L.pal6[0x100 + idx];
                else c = L.pal6[0x100 + (a2 >> 12) * 16 + idx];
                px = c | PX_OPAQUE | (mode == 1 ? PX_SEMI : 0);
            }
            if (mode == 2) { L.objwin[X] = 1; continue; }
            if (prio < L.objprio[X]) { L.obj[X] = px; L.from[2][X] = from; L.objprio[X] = (uint8_t)prio; L.objs = true; L.objprios |= (uint8_t)(1u << prio); if (some) blocks[X] = block; }
        }
    }
    if (some)
        for (int x = 1; x < 256; ++x)               // (a sprite before the last one's begins anew; none of these pixels is a kept picture's)
            if (x % mw && blocks[x] & 8 && blocks[x - 1] & 8 && blocks[x] >= blocks[x - 1]) {
                L.obj[x] = L.obj[x - 1]; L.objprio[x] = L.objprio[x - 1]; blocks[x] = blocks[x - 1];
            }
}

// A layer's line over what is there, where a pixel of it is opaque and its window lets it
// through (no branches: the compiler makes vectors of it).
static void push(Line& L, const uint32_t* px, uint32_t layer) {
    uint32_t bit = 1u << layer, tag = layer << PX_LAYER;
    for (int x = 0; x < 256; ++x) {
        uint32_t m = 0u - (px[x] >> 31 & (uint32_t)((L.win[x] & bit) != 0)), t = L.top[x];
        L.below[x] = (t & m) | (L.below[x] & ~m);
        L.top[x] = ((px[x] | tag) & m) | (t & ~m);
    }
}

static uint32_t g_cap;                              // DISPCAPCNT as the frame began with it enabled; 0: none
static bool g_cap_to[192];                          // ... and, line by line, whether its bank was the LCDC's
static int8_t g_cap_from[192];                      // ... and which bank source B was (-1: one that was not the LCDC's)
// The capture's source A is engine A's graphics (BGs, OBJs, 3D) whatever its display
// shows: on a line shown otherwise (VRAM or main memory display), they are composed here.
static uint32_t g_capline[192][256][2];
static bool g_cap_own[192];                         // line y of the capture comes from g_capline

static void layers(Line& L, int y, uint32_t* outw, uint32_t w1base);

// Main memory display (engine A, and a capture's source B): DISP_MMEM_FIFO takes two 15-bit pixels a
// word, DMA mode 4 sending it 4 words at a time (system.cpp, dma_line); kept by line, for the frame.
static uint16_t g_mmem[192][256];
static uint32_t g_mmem_at;
void gpu2d_mmem_line(int y) { g_mmem_at = (uint32_t)y * 256; }
void gpu2d_mmem_write(uint32_t v) {
    uint16_t* p = &g_mmem[0][0];
    p[g_mmem_at % (256 * 192)] = (uint16_t)v;
    p[(g_mmem_at + 1) % (256 * 192)] = (uint16_t)(v >> 16);
    g_mmem_at = (g_mmem_at + 2) % (256 * 192);
}

// The pages of an area with the line's own copies in their place.
static const VramPage* pages_of(const LineJob& job, int area, VramPage* own) {
    const VramPage* map = g_vram_map[area];
    if (!job.nversions) return map;
    const int n = g_vram_pages[area];
    std::memcpy(own, map, (size_t)n * sizeof *own);
    for (int i = 0; i < n; ++i)
        for (int k = 0; k < job.nversions && own[i].n == 1; ++k)
            if (own[i].p[0] == vram_bank(0) + (job.versions[k]->of - 1) * 0x4000) { own[i].p[0] = job.versions[k]->b; break; }
    return own;
}

static void draw_line(int e, const LineJob& job) {
    // On the stack of whichever thread draws it (some 4 KB; layers() fills what it reads). Not thread_local: Arm's
    // GCC, which the Windows program builds games with, takes the thread pointer from TPIDR_EL0, and libnx keeps
    // it elsewhere (devkitPro's own GCC knows, by -mtp=soft): every game crashed at its first line (tests/tls.py).
    Line L;
    int y = job.y;
    L.e = e;
    L.job = &job;
    L.dispcnt = L.r32(0);
    L.abg = e ? VRAM_BGB : VRAM_BGA;
    L.aobj = e ? VRAM_OBJB : VRAM_OBJA;
    L.abgext = e ? VRAM_BGEXTB : VRAM_BGEXTA;
    L.aobjext = e ? VRAM_OBJEXTB : VRAM_OBJEXTA;
    VramPage bg[32], obj[16];                       // (as many as the larger engine's areas have: g_vram_pages)
    L.mbg = pages_of(job, L.abg, bg);
    L.mobj = pages_of(job, L.aobj, obj);
    L.pal6 = job.colours->c;
    L.oam = g_oam + (e ? 0x400 : 0);
    uint32_t* outw = &g_2d.px[e][y][0][0];
    uint16_t mb = L.r16(0x6C);
    uint32_t mbmode = (mb >> 14) & 3, mbf = mb & 0x1F;
    if (mbf > 16) mbf = 16;
    uint32_t w1base = (mbmode == 1 || mbmode == 2) ? (mbmode << 24 | mbf << 26) : 0;
    uint32_t d = L.dispcnt;
    uint32_t dmode = (d >> 16) & (e ? 1 : 3);
    bool on = job.pow & (e ? 0x200 : 0x2);
    if (e == 0) g_cap_own[y] = false;
    if (!on || (d & 0x80)) {
        // the engine off or a forced blank: white
        for (int x = 0; x < 256; ++x) { outw[2 * x] = 0x3FFFF; outw[2 * x + 1] = w1base; }
        return;
    }
    if (dmode == 1) {
        layers(L, y, outw, w1base);
        return;
    }
    if (e == 0 && job.cap) {
        layers(L, y, &g_capline[y][0][0], w1base);
        g_cap_own[y] = true;
    }
    if (dmode == 0) {                               // the display off: white
        for (int x = 0; x < 256; ++x) { outw[2 * x] = 0x3FFFF; outw[2 * x + 1] = w1base; }
    } else if (dmode == 2) {                        // VRAM display: a bank in the LCDC area, direct colour
        uint32_t base = ((d >> 18) & 3) * 0x20000u + (uint32_t)y * 512, shown = 0;
        for (int x = 0; x < 256; ++x) {
            const uint16_t c = vram_r16(g_vram_map[VRAM_LCDC], VRAM_LCDC, base + 2 * x);
            outw[2 * x] = c666(c);
            outw[2 * x + 1] = w1base;
            if (!g_keep_any) continue;
            if (uint32_t k = kept_at(VRAM_LCDC, base + 2 * x, c)) {
                outw[2 * x] |= 3u << 24;
                outw[2 * x + 1] |= k & 0x7FFFF;
                shown |= 1u << (k >> 16 & 3);
            }
        }
        if (shown) g_keep_shown.fetch_or(shown, std::memory_order_relaxed);
    } else {                                        // main memory display: what the FIFO got for the line
        for (int x = 0; x < 256; ++x) {
            outw[2 * x] = c666(g_mmem[y][x]);
            outw[2 * x + 1] = w1base;
        }
    }
}

// An engine's graphics on line y: its BGs, OBJs (and engine A's 3D) through the
// windows and the blending, two words a pixel into outw.
static void layers(Line& L, int y, uint32_t* outw, uint32_t w1base) {
    int e = L.e;
    uint32_t d = L.dispcnt;
    sprites(L, y);
    windows(L, y);
    uint32_t backdrop = L.pal6[0];
    for (int x = 0; x < 256; ++x) {
        L.top[x] = L.below[x] = backdrop | 5u << PX_LAYER;
    }
    int bgmode = d & 7;
    bool is3d = e == 0 && (d & 8);
    // each BG's kind in this mode: -1 none, 0 text, 1 affine, 2 extended, 3 large bitmap
    static const int8_t kKind[8][4] = {
        {0, 0, 0, 0}, {0, 0, 0, 1}, {0, 0, 1, 1}, {0, 0, 0, 2},
        {0, 0, 1, 2}, {0, 0, 2, 2}, {0, -1, 3, -1}, {-1, -1, -1, -1}};
    uint32_t buf[256];
    for (int prio = 3; prio >= 0; --prio) {
        for (int bg = 3; bg >= 0; --bg) {
            if (!(d & (0x100u << bg))) continue;
            uint16_t cnt = L.r16(0x08 + 2 * bg);
            if ((int)(cnt & 3) != prio) continue;
            int kind = kKind[bgmode][bg];
            if (kind < 0) continue;
            if (bg == 0 && is3d) {
                for (int x = 0; x < 256; ++x) buf[x] = PX_OPAQUE | PX_3D;
                push(L, buf, 0);
                continue;
            }
            // (mosaic: each block of the screen as its first line and leftmost pixel)
            const int mw = (cnt & 0x40) ? (L.r16(0x4C) & 15) + 1 : 1, mh = (cnt & 0x40) ? (L.r16(0x4C) >> 4 & 15) + 1 : 1;
            const int back = mw > 1 || mh > 1 ? y % mh : -1;
            if (kind == 0) bg_text(L, bg, y - std::max(back, 0), buf);
            else if (kind == 1) bg_affine(L, bg, 0, buf, back);
            else if (kind == 3) bg_affine(L, bg, 4, buf, back);
            else {
                int k = !(cnt & 0x80) ? 1 : (cnt & 4) ? 3 : 2;
                bg_affine(L, bg, k, buf, back);
            }
            if (mw > 1)
                for (int x = 0; x < 256; ++x) buf[x] = buf[x - x % mw];
            push(L, buf, (uint32_t)bg);
        }
        if (!(L.objprios >> prio & 1)) continue;   // no sprite pixel of this priority
        for (int x = 0; x < 256; ++x) buf[x] = L.objprio[x] == prio ? L.obj[x] : 0;
        push(L, buf, 4);
    }
    // blending
    uint16_t bldcnt = L.r16(0x50), bldalpha = L.r16(0x52);
    uint32_t eva = bldalpha & 0x1F, evb = (bldalpha >> 8) & 0x1F, evy = L.r16(0x54) & 0x1F;
    if (eva > 16) eva = 16;
    if (evb > 16) evb = 16;
    if (evy > 16) evy = 16;
    uint32_t bmode = (bldcnt >> 6) & 3;
    uint32_t any = 0;
    for (int x = 0; x < 256; ++x) any |= L.top[x];
    if (!(any & (PX_3D | PX_SEMI | PX_BMPA | PX_KEPT)) && (bmode == 0 || !(bldcnt & 0x3F))) {   // nothing to blend: most lines
        for (int x = 0; x < 256; ++x) {
            outw[2 * x] = L.top[x] & 0x3FFFF;
            outw[2 * x + 1] = w1base;
        }
        return;
    }
    uint32_t shown = 0;
    for (int x = 0; x < 256; ++x) {
        uint32_t t = L.top[x], b = L.below[x];
        uint32_t tl = t >> PX_LAYER & 7, bl = b >> PX_LAYER & 7;
        bool fx = L.win[x] & 0x20;
        bool first = bldcnt & (1u << tl), second = (bldcnt >> 8) & (1u << bl);
        uint32_t w0 = 0, w1 = w1base;
        bool as_is = false;                         // the upper pixel's own colour
        if (t & PX_3D) {
            // the 3D on top: the compositor blends it with what lies under it
            w0 = (b & 0x3FFFF) | 1u << 24;
            if (second && !(b & PX_3D)) w0 |= 1u << 26;
            if (fx && first && (bmode == 2 || bmode == 3)) w1 |= evy << 16 | bmode << 21;
        } else if (fx && (t & (PX_SEMI | PX_BMPA)) && second) {
            uint32_t a = eva, bb = evb;
            if (t & PX_BMPA) { a = ((t >> 24) & 15) + 1; bb = 16 - a; }
            if (b & PX_3D) { w0 = (t & 0x3FFFF) | 2u << 24; w1 |= a | bb << 8; }
            else { w0 = blend(t, b, a, bb); as_is = a == 16 && !bb; }
        } else if (fx && first && bmode == 1 && second) {
            if (b & PX_3D) { w0 = (t & 0x3FFFF) | 2u << 24; w1 |= eva | evb << 8; }
            else w0 = blend(t, b, eva, evb);
        } else if (fx && first && bmode == 2) {
            w0 = brighter(t, evy);
            as_is = !evy;
        } else if (fx && first && bmode == 3) {
            w0 = darker(t, evy);
            as_is = !evy;
        } else {
            w0 = t & 0x3FFFF;
            as_is = true;
        }
        if (as_is && (t & PX_KEPT)) {
            const uint32_t k = L.from[tl == 4 ? 2 : tl - 2][x];
            w0 |= 3u << 24;
            w1 |= k & 0x7FFFF;
            shown |= 1u << (k >> 16 & 3);
        }
        outw[2 * x] = w0;
        outw[2 * x + 1] = w1;
    }
    if (shown) g_keep_shown.fetch_or(shown, std::memory_order_relaxed);
}

// ---- the threads ------------------------------------------------------------------------------
static inline void relax() {
#if defined(__aarch64__)
    __asm__ volatile("yield");
#elif defined(__x86_64__)
    __builtin_ia32_pause();
#endif
}

// One queue of lines, both engines', taken by whichever thread is free: the two threads of their own,
// and the game's own while it waits for them (gpu2d_sync). A line is drawn once taken (next), counted
// once drawn (done); the lines are independent of each other (each carries its registers).
namespace {
const uint32_t kRing = 512;                         // more than a frame's lines, both engines: never full (gpu2d_sync at line 192)
LineJob g_ring[kRing];
alignas(64) std::atomic<uint32_t> g_head{0};        // lines handed over
alignas(64) std::atomic<uint32_t> g_next{0};        // ... taken
alignas(64) std::atomic<uint32_t> g_done{0};        // ... drawn
std::atomic<int> g_asleep{0};
std::atomic<bool> g_quit{false};
std::mutex g_m;
std::condition_variable g_cv;
std::thread g_thr[2];
std::atomic<std::thread::id> g_id[2];               // (each writes its own)
std::atomic<bool> g_left[2];                       // it is at its end: a join returns at once
int g_nwork;
std::atomic<bool> g_abandoned{false};               // a crash: never waited for again (gpu2d_abandon)

// takes a line and draws it; false when none is left to take
bool draw_one() {
    // (acquire: a line taken by another thread was handed over, as it saw g_head, before this one looks at g_head)
    uint32_t k = g_next.load(std::memory_order_acquire);
    for (;;) {
        if (k == g_head.load(std::memory_order_acquire)) return false;
        if (g_next.compare_exchange_weak(k, k + 1, std::memory_order_acq_rel)) break;
    }
    const LineJob& job = g_ring[k % kRing];
    draw_line(job.e, job);
    job.colours->users.fetch_sub(1, std::memory_order_release);
    for (int k = 0; k < job.nversions; ++k) job.versions[k]->users.fetch_sub(1, std::memory_order_release);
    g_done.fetch_add(1, std::memory_order_release);
    return true;
}

std::atomic<bool> g_more{false};                    // they do the geometry too (gx_deferred)
bool work_left() { return g_next.load() != g_head.load() || (g_more.load(std::memory_order_relaxed) && gx_pending()); }

void wake() {
    if (!g_asleep.load()) return;
    std::lock_guard<std::mutex> l(g_m);
    g_cv.notify_all();
}

void run(int n) {
    if (g_thread_hook) g_thread_hook(1 + n);
    for (;;) {
        if (g_abandoned) return;
        if (draw_one()) continue;                   // (a line first: the game may wait for it before the geometry)
        if (g_more.load(std::memory_order_relaxed) && gx_work()) continue;
        for (int i = 0; i < 500 && !work_left(); ++i) relax();
        if (work_left()) continue;
        std::unique_lock<std::mutex> l(g_m);
        ++g_asleep;
        g_cv.wait(l, [] { return work_left() || g_quit.load(); });
        --g_asleep;
        if (g_quit.load() && !work_left()) return;
    }
}
void thread_of(int n) {
    g_id[n] = std::this_thread::get_id();
    nds_guarded([n] { run(n); });
    g_left[n] = true;
}
}  // namespace

void (*g_thread_hook)(int);
void (*g_lines_hook)();

// After a crash: each has let go of its work, or is given two seconds to. One that has not (or that is this one itself) is left.
bool g_left_behind;
static void let_go() {
    g_quit = true;
    {
        // (one that broke down with it in its hands never gives it back)
        std::unique_lock<std::mutex> l(g_m, std::try_to_lock);
        for (int ms = 0; !l && ms < 500 && !l.try_lock(); ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        g_cv.notify_all();
    }
    for (int i = 0; i < g_nwork; ++i) {
        if (!g_thr[i].joinable()) continue;
        for (int ms = 0; ms < 2000 && !g_left[i] && g_thr[i].get_id() != std::this_thread::get_id(); ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (g_left[i]) g_thr[i].join(); else { g_thr[i].detach(); g_left_behind = true; }
    }
    g_nwork = 0;
}
void gpu2d_gone() {
    for (int i = 0; i < 2; ++i) if (g_id[i].load() == std::this_thread::get_id()) g_left[i] = true;
}

void gpu2d_threads(int n) {
    gpu2d_sync();                                   // (nothing, after a crash)
    if (g_abandoned) { let_go(); return; }
    gx_settle();
    if (g_nwork) {
        { std::lock_guard<std::mutex> l(g_m); g_quit = true; g_cv.notify_all(); }
        for (int i = 0; i < g_nwork; ++i) g_thr[i].join();
        g_quit = false;
    }
    g_nwork = n < 0 ? 0 : n > 2 ? 2 : n;
    for (int i = 0; i < g_nwork && i < 2; ++i) { g_left[i] = false; g_thr[i] = std::thread([i] { thread_of(i); }); }
}

// After a crash: what they are at is not waited for (one may be the crashed one, its line never done).
void gpu2d_abandon() { g_abandoned = true; }
bool gpu2d_abandoned() { return g_abandoned; }
void gpu2d_more(bool on) { g_more = on; }
void gpu2d_wake() {
    if (!g_asleep.load()) return;
    { std::lock_guard<std::mutex> l(g_m); }
    g_cv.notify_one();                              // (one is enough: one at a time can be at the geometry)
}
void gpu2d_relax(int n) {
    if (n < 20000) relax();
    else std::this_thread::yield();
}

uint64_t g_2d_wait_ns;
bool g_2d_lcdc;
uint64_t g_capture_ns;

void gpu2d_sync() {
    if (g_abandoned) return;
    g_2d_lcdc = false;
    ++g_perf_count[4];
    const uint32_t head = g_head.load(std::memory_order_relaxed);
    if (g_done.load(std::memory_order_acquire) == head) return;
    ++g_perf_count[5];
    PerfIn perf(PERF_2D_WAIT);
    wake();
    auto t0 = std::chrono::steady_clock::now();
    for (int n = 0; g_done.load(std::memory_order_acquire) != head;) {
        if (draw_one()) continue;                   // a line not yet taken: drawn here
        nds_worker_check();                         // (one of them broke down: its line is never done)
        if (g_abandoned) return;
        gpu2d_relax(++n);
    }
    g_2d_wait_ns += (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - t0).count();
}

// ---- the pages written while lines are drawn (Version) -----------------------------------------
namespace {
Version g_versions[kVersions];
Hot g_hot[2][kHot];                                 // each engine's
int8_t g_hot_at[0xA4000 >> 14];                     // which of them a page of VRAM is, + 1; 0: none

bool undrawn() { return g_done.load(std::memory_order_acquire) != g_head.load(std::memory_order_relaxed); }

// (no line is being drawn)
void cool(Hot& h) {
    g_hot_at[h.page] = 0;
    for (Version& v : g_versions) if (v.of == h.page + 1) v.of = 0;
    h = Hot{};
}

// No line handed over is left to draw: those to come read copies of the page. false: they cannot.
bool heat(int page, int e) {
    const uint8_t* p = vram_bank(0) + page * 0x4000;
    for (int area : {VRAM_BGA, VRAM_BGB, VRAM_OBJA, VRAM_OBJB})
        for (int i = 0; i < g_vram_pages[area]; ++i) {
            const VramPage& P = g_vram_map[area][i];
            for (int k = 0; k < P.n; ++k)           // (two banks at one address; or the other engine's too)
                if (P.p[k] == p && (P.n != 1 || (area == VRAM_BGB || area == VRAM_OBJB) != (e == 1))) return false;
        }
    for (Hot& h : g_hot[e])
        if (h.page < 0) {
            h.page = page;
            h.needed = true;
            g_hot_at[page] = (int8_t)(&h - g_hot[e] + 1);
            return true;
        }
    return false;
}

// h's page as it is now, for a line being handed over.
Version* version(Hot& h) {
    if (h.now >= 0 && !h.written) return &g_versions[h.now];
    for (Version& v : g_versions) if (v.of == h.page + 1) v.stale |= h.written;
    h.written = 0;
    auto find = [&] {
        int best = -1, least = 65;                  // of its own, that with the least to copy; or one of no page
        for (int k = 0; k < kVersions; ++k) {
            const Version& v = g_versions[k];
            if ((v.of && v.of != h.page + 1) || v.users.load(std::memory_order_acquire)) continue;
            const int n = !v.of ? 64 : __builtin_popcountll(v.stale);
            if (n < least) { least = n; best = k; }
        }
        return best;
    };
    int k = find();
    if (k < 0) {                                    // the lines first, and all buffers but the last copies are free
        gpu2d_sync();
        uint64_t last = 0;
        for (const auto& of : g_hot) for (const Hot& o : of) if (o.now >= 0) last |= 1ull << o.now;
        for (int i = 0; i < kVersions; ++i) if (!(last >> i & 1)) g_versions[i].of = 0;
        k = find();
    }
    Version& v = g_versions[k];
    if (!v.of) { v.of = h.page + 1; v.stale = ~0ull; }
    const uint8_t* p = vram_bank(0) + h.page * 0x4000;
    if (v.stale == ~0ull) std::memcpy(v.b, p, sizeof v.b);
    else for (uint64_t s = v.stale; s; s &= s - 1) {
        const int at = __builtin_ctzll(s) * 256;
        std::memcpy(v.b + at, p + at, 256);
    }
    v.stale = 0;
    h.now = k;
    return &v;
}
}  // namespace

bool gpu2d_vram(const uint8_t* p, const void* v, uint32_t n, int e) {
    const uint32_t in = (uint32_t)(p - g_vram);
    const int page = (int)(in >> 14), at = g_hot_at[page];
    if (!at && !undrawn()) return true;
    const bool same = n == 4 ? !std::memcmp(p, v, 4) : n == 2 ? !std::memcmp(p, v, 2) : !std::memcmp(p, v, n);
    if (at) {
        if (same) return false;
        Hot& h = g_hot[e][at - 1];
        h.written |= ~0ull << (in >> 8 & 63) & ~0ull >> (63 - ((in + n - 1) >> 8 & 63));
        if (!h.needed) h.needed = undrawn();
        return true;
    }
    const bool keep = keep_there(p);
    if (!keep && same) return false;
    gpu2d_sync();
    if (!keep && g_nwork) heat(page, e);            // (the next line's copy is a whole one: nothing to mark)
    return true;
}

void gpu2d_remapped() {
    for (auto& of : g_hot)
        for (Hot& h : of) if (h.page >= 0) cool(h);
}

bool g_2d_on = true;

void gpu2d_line(int y) {
    static int last = 192;                          // (a VCOUNT written may leave line 0 out)
    if (y <= last && g_lines_hook) { PerfIn perf(PERF_2D_WAIT); g_lines_hook(); }
    last = y;
    PerfIn perf(PERF_2D);
    if (y == 0) {
        uint32_t cnt = io_reg(9, 0x04000064u);
        g_cap = cnt >> 31 ? cnt : 0;
        g_keep_shown.store(0, std::memory_order_relaxed);   // (the last frame's lines are all drawn)
        g_keep_now = -1;                            // (a capture the host has not taken by now: its 3D is gone)
        for (Keep& K : g_keep) K.live = K.live && K.ready;
        keep_any();
        if (!undrawn())
            for (auto& of : g_hot)
                for (Hot& h : of) {
                    if (h.page >= 0 && !h.needed) cool(h);
                    h.needed = false;
                }
    }
    if (!g_2d_on && !g_cap) return;                 // a capture needs the lines even when nothing is shown
    if (g_cap) {
        // (a line that VCOUNT, written, leaves out: as the first one was)
        const int b = reg32(0x04000000u) >> 18 & 3;
        std::fill(g_cap_to + y, g_cap_to + (y ? y + 1 : 192), vram_lcdc(g_cap >> 16 & 3));
        std::fill(g_cap_from + y, g_cap_from + (y ? y + 1 : 192), (int8_t)(vram_lcdc(b) ? b : -1));
    }
    for (int e = 0; e < 2; ++e) {
        Colours* colours_now = colours(e);          // made here, before any thread looks at them
        uint32_t head = g_head.load(std::memory_order_relaxed);
        LineJob& job = g_ring[head % kRing];
        job.colours = colours_now;
        uint32_t io = e ? 0x04001000u : 0x04000000u;
        job.e = e;
        job.y = y;
        job.cap = g_cap;
        job.pow = io_reg16(9, 0x04000304u);
        std::memcpy(job.ref, g_ref[e], sizeof job.ref);
        static_assert(sizeof job.io == 0x70);
        std::memcpy(job.io, &g_io[0][io & 0x1FFF], sizeof job.io);
        // the affine reference points move on a line where the engine draws its graphics
        uint32_t d = job.io[0] | (uint32_t)job.io[1] << 16;
        if ((job.pow & (e ? 0x200 : 0x2)) && !(d & 0x80) && (((d >> 16) & (e ? 1 : 3)) == 1 || (e == 0 && g_cap)))
            for (int k = 0; k < 2; ++k) {
                g_ref[e][k][0] += (int16_t)job.io[(0x22 + 0x10 * k) / 2];
                g_ref[e][k][1] += (int16_t)job.io[(0x26 + 0x10 * k) / 2];
            }
        job.nversions = 0;
        if (!g_nwork) { draw_line(e, job); continue; }
        for (Hot& h : g_hot[e]) if (h.page >= 0) {
            Version* v = version(h);
            v->users.fetch_add(1, std::memory_order_relaxed);
            job.versions[job.nversions++] = v;
        }
        colours_now->users.fetch_add(1, std::memory_order_relaxed);
        if (e == 0 && (d >> 16 & 3) == 2) g_2d_lcdc = true;     // (here: version() may have waited, which clears it)
        g_head.store(head + 1, std::memory_order_release);
    }
    if (g_nwork && ((y & 7) == 7 || y == 191)) wake();  // a few lines at a time: a wake costs more than a line
}

// ---- display capture --------------------------------------------------------------------------
// The frame after DISPCAPCNT's enable bit is set (latched at its line 0) is captured at its end
// into a VRAM bank (A-D), line by line only where the bank was the LCDC's at that line: given to the ARM7 or to an engine it
// keeps what it has. (The lines are written here, at the frame's end: a bank given away before it gets none, where the DS
// would have written those up to then.) From source A (engine A's
// graphics before the master brightness, whatever its display shows, or the 3D alone), source B (a VRAM bank, the one
// DISPCNT's display block names, from the read offset; nothing where it is not the LCDC's) or the two blended by EVA and EVB;
// 15-bit colour with the alpha bit, lines of the capture's width; then the enable bit clears.
// The 3D comes from the renderer at the DS's resolution. Source B is VRAM or the main memory
// display's FIFO (its pixels' bit 15 taken for alpha, as VRAM's).
// A row of a capture's source A: engine A's words with the 3D's (gpu2d_compose without the master brightness, in 15 bits),
// or the 3D alone. Four pixels at a time, each colour as red and blue (a twelve-bit field each) and green apart; four that are
// all the 3D's own colour, or all the graphics', are most of a picture and take a shorter way.
typedef uint32_t Four __attribute__((vector_size(16)));
static inline bool any_of(Four v) {
#ifdef __aarch64__
    return vmaxvq_u32((uint32x4_t)v) != 0;
#else
    return v[0] | v[1] | v[2] | v[3];
#endif
}
static inline void words_of(const uint32_t* w, Four& w0, Four& w1) {     // four pixels' first words, and their second
#ifdef __aarch64__
    const uint32x4x2_t both = vld2q_u32(w);
    w0 = (Four)both.val[0]; w1 = (Four)both.val[1];
#else
    for (int k = 0; k < 4; ++k) { w0[k] = w[2 * k]; w1[k] = w[2 * k + 1]; }
#endif
}
static inline void put_15(Four c, uint16_t* out) {
#ifdef __aarch64__
    vst1_u16(out, vmovn_u32((uint32x4_t)c));
#else
    for (int k = 0; k < 4; ++k) out[k] = (uint16_t)c[k];
#endif
}
static void captured(const uint32_t* w, const uint32_t* px3d, bool only3d, int n, uint16_t* out) {
    const uint32_t RB = 0x3F03F, G = 0x3F;
    auto pick = [](Four which, Four a, Four b) { return (a & which) | (b & ~which); };
    auto is = [](Four a, uint32_t b) { return (Four)(a == b); };
    auto least = [](Four a, uint32_t most) { const Four over = (Four)(a > most); return (over & most) | (a & ~over); };
    for (int x = 0; x < n; x += 4) {
        Four p, w0 = {}, w1 = {};
        std::memcpy(&p, px3d + x, sizeof p);
        auto six = [](Four v) { return (v >> 1 & 0x1Fu) | (v >> 2 & 0x3E0u) | (v >> 3 & 0x7C00u); };    // (6 bits a colour to 5)
        if (!only3d) {
            words_of(w + 2 * x, w0, w1);
            const Four whose = w0 & 3u << 24, clear = is(p & 31u << 18, 0);
            if (!any_of(~clear & (is(whose, 1u << 24) | is(whose, 2u << 24)))) { put_15(six(w0) | 0x8000u, out + x); continue; }
            // (on top, let through nowhere, and no brighter or darker)
            if (!any_of(~is(whose, 1u << 24) | ~is(p & 31u << 18, 31u << 18) | (w1 & 2u << 21))) { put_15(six(p) | 0x8000u, out + x); continue; }
        }
        const Four rb3 = p & RB, g3 = p >> 6 & G, a3 = p >> 18 & 31u, there = ~is(a3, 0);
        Four rb = rb3, g = g3, alpha = there;
        if (!only3d) {
            rb = w0 & RB;
            g = w0 >> 6 & G;
            alpha = ~Four{};
            const Four mode = w0 >> 24 & 3u, over = is(mode, 1) & there, under = is(mode, 2) & there;
            if (any_of(over | under)) {
                // the 3D on top: blended by its own alpha, or alone; then brighter or darker
                const Four a = a3 + 1u, b = 31u - a3, mixed = ~is(w0 & 1u << 26, 0);
                Four rbo = pick(mixed, (rb3 * a + rb * b) >> 5 & RB, rb3), go = pick(mixed, (g3 * a + g * b) >> 5, g3);
                const Four bm = w1 >> 21 & 3u, evy = w1 >> 16 & 31u, up = is(bm, 2), down = is(bm, 3);
                if (any_of((up | down) & over)) {
                    const Four rbu = rbo + ((RB - rbo) * evy >> 4 & RB), gu = go + ((G - go) * evy >> 4);
                    const Four rbd = rbo - ((rbo * evy + 0x7007u) >> 4 & RB), gd = go - ((go * evy + 7u) >> 4);
                    rbo = pick(up, rbu, pick(down, rbd, rbo));
                    go = pick(up, gu, pick(down, gd, go));
                }
                // the 3D under a colour that is blended with it: each field may pass 63
                const Four eva = w1 & 31u, evb = w1 >> 8 & 31u;
                const Four rs = ((rb & G) * eva + (rb3 & G) * evb + 8u) >> 4, bs = ((rb >> 12) * eva + (rb3 >> 12) * evb + 8u) >> 4;
                const Four gs = (g * eva + g3 * evb + 8u) >> 4;
                rb = pick(over, rbo, pick(under, least(rs, 63) | least(bs, 63) << 12, rb));
                g = pick(over, go, pick(under, least(gs, 63), g));
            }
        }
        put_15((rb >> 1 & 31u) | (g >> 1 & 31u) << 5 | (rb >> 13 & 31u) << 10 | (alpha & 0x8000u), out + x);
    }
}

static int g_cap3d_left;                            // frames for which a capture with the 3D is still expected

bool gpu2d_capture_soon() {
    uint32_t cnt = io_reg(9, 0x04000064u);
    if (g_cap3d_left > 0) --g_cap3d_left;
    return (cnt >> 29 & 3) != 1 && (cnt >> 31 || g_cap3d_left > 0);
}

void gpu2d_capture() {
    PerfIn perf(PERF_CAPTURE);
    uint32_t cnt = g_cap;
    g_cap = 0;
    if (!cnt) return;
    static const int kW[4] = {128, 256, 256, 256}, kH[4] = {128, 64, 128, 192};
    int size = cnt >> 20 & 3, w = kW[size], h = kH[size];
    uint32_t eva = cnt & 31, evb = cnt >> 8 & 31;
    if (eva > 16) eva = 16;
    if (evb > 16) evb = 16;
    int src = cnt >> 29 & 3;
    bool only3d = cnt >> 24 & 1, fifo = cnt >> 25 & 1;
    if (!vram_lcdc(cnt >> 16 & 3)) std::fill(g_cap_to, g_cap_to + 192, false);
    if (std::none_of(g_cap_to, g_cap_to + h, [](bool to) { return to; })) {
        io_set16(9, 0x04000066u, io_reg16(9, 0x04000066u) & 0x7FFF);
        return;
    }
    uint8_t* dst = vram_bank(cnt >> 16 & 3);
    uint32_t woff = (cnt >> 18 & 3) * 0x8000u;
    uint32_t roff = (cnt >> 26 & 3) * 0x8000u;
    // what a kept picture had there is gone; this one may be kept in a slot this frame's lines do not name
    const uint32_t bank = (uint32_t)(dst - vram_bank(0));
    for (Keep& K : g_keep)
        if (K.live && K.bank == bank)
            for (int y = 0; y < K.h; ++y) {         // (a row met by a line written, the bank's end going on at its start)
                const uint32_t a = (K.at + ((uint32_t)y << (K.shift + 1)) - woff) & 0x1FFFF, n = 2u << K.shift, one = (uint32_t)w * 2;
                for (uint32_t l = a / one; l <= (a + n - 1) / one; ++l) {
                    const uint32_t line = l % (0x20000 / one);
                    if (line < (uint32_t)h && g_cap_to[line]) K.gone[y] = true;
                }
            }
    Keep* keep = nullptr;
    g_keep_now = -1;
    if (g_keeps_on && src == 0) {
        const uint32_t shown = g_keep_shown.load(std::memory_order_relaxed);
        auto over = [](const Keep& K) { return !K.live || std::all_of(K.gone, K.gone + K.h, [](bool g) { return g; }); };
        int k = -1;
        for (int i = 0; i < kKeeps; ++i)
            if (!(shown >> i & 1) && (k < 0 || (over(g_keep[i]) && !over(g_keep[k])))) k = i;
        if (k >= 0) keep = &g_keep[k];
    }
    static uint32_t p3[256 * 192];
    bool have3d = false;
    if (src != 1) {
        g_cap3d_left = 3;                           // a game that captures does so frame after frame
        have3d = display_read3d(p3);
        if (!have3d) {
            nds_once("2d", 5, "2D: a display capture without the 3D (no OpenGL in this run)");
            std::memset(p3, 0, sizeof p3);
        }
    }
    if (g_cfg.trace)                                // (what a scene captures, and what its banks are for)
        nds_trace("capture: DISPCAPCNT %08X, 3D %llu, DISPCNT %08X, VRAMCNT %08X, POWCNT1 %04X", cnt, (unsigned long long)gx_job().serial,
                  reg32(0x04000000u), io_reg(9, 0x04000240u), io_reg16(9, 0x04000304u));
    auto t0 = std::chrono::steady_clock::now();
    for (int y = 0; y < h; ++y) {
        if (!g_cap_to[y]) continue;
        uint16_t row[256] = {};
        if (src != 1) captured(g_cap_own[y] ? &g_capline[y][0][0] : &g_2d.px[0][y][0][0], p3 + y * 256, only3d, w, row);
        uint8_t* to = dst + ((woff + (uint32_t)(y * w) * 2) & 0x1FFFF);     // (a row's bytes are not parted by the bank's end)
        if (src == 0) { std::memcpy(to, row, (size_t)w * 2); continue; }
        for (int x = 0; x < w; ++x) {
            uint16_t a = row[x], b = 0;
            if (src != 0 && fifo) {
                b = g_mmem[y][x];
            } else if (src != 0 && g_cap_from[y] >= 0) {
                const uint8_t* srcb = vram_bank(g_cap_from[y]);
                uint32_t o = (roff + (uint32_t)(y * 256 + x) * 2) & 0x1FFFF;
                b = (uint16_t)(srcb[o] | srcb[o + 1] << 8);
            }
            uint16_t out = a;
            if (src == 1) {
                out = b;
            } else if (src >= 2) {
                uint32_t aa = a >> 15, ab = b >> 15;
                out = (uint16_t)((eva && aa) || (evb && ab) ? 0x8000 : 0);
                for (int s = 0; s < 15; s += 5) {
                    uint32_t v = ((a >> s & 31) * eva * aa + (b >> s & 31) * evb * ab + 8) >> 4;
                    out |= (uint16_t)((v > 31 ? 31 : v) << s);
                }
            }
            std::memcpy(to + x * 2, &out, 2);
        }
    }
    g_capture_ns += (uint64_t)std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now() - t0).count();
    if (keep && have3d) {
        bool with3d = only3d, own = false;
        for (int y = 0; y < h; ++y) {
            own = own || (!only3d && g_cap_own[y]);
            const uint32_t* wd = g_cap_own[y] ? &g_capline[y][0][0] : &g_2d.px[0][y][0][0];
            for (int x = 0; x < w && !with3d; ++x) with3d = (uint32_t)((wd[2 * x] >> 24 & 3) - 1) < 2;
        }
        if (with3d) {                               // (the 2D alone is no better at another scale)
            // (what the slot held is given up only for one that is kept; from here on what is written over it counts, the
            // VBlank's own DMA too, before the host has it)
            keep->live = g_keep_any = true;
            keep->ready = false;
            keep->only3d = only3d;
            keep->bank = bank;
            keep->at = woff;
            keep->shift = w == 128 ? 7 : 8;
            keep->h = h;
            for (int y = 0; y < 192; ++y) keep->gone[y] = !g_cap_to[y];
            for (int y = 0; y < h; ++y) std::memcpy(&keep->px[y * w], dst + ((woff + (uint32_t)(y * w) * 2) & 0x1FFFF), (size_t)w * 2);
            if (own)
                for (int y = 0; y < 192; ++y) std::memcpy(g_keep_words[y], g_cap_own[y] ? g_capline[y] : g_2d.px[0][y], sizeof g_keep_words[y]);
            g_keep_own = own;
            g_keep_now = (int)(keep - g_keep);
        }
    }
    for (int i = 0; i < 0x20000 >> 14; ++i) ++g_vram_writes[(bank >> 14) + i];
    io_set16(9, 0x04000066u, io_reg16(9, 0x04000066u) & 0x7FFF);
}

// ---- the compositor, in software ----------------------------------------------------------------
uint32_t gpu2d_compose(const uint32_t* w, uint32_t px3d) {
    uint32_t w0 = w[0], w1 = w[1], c = w0 & 0x3FFFF;
    uint32_t mode = (w0 >> 24) & 3;
    uint32_t c3 = px3d & 0x3FFFF, a3 = (px3d >> 18) & 31;
    if (mode == 1) {
        if (a3 == 0) {
            // a transparent 3D pixel: what lies under it shows
        } else if (w0 & (1u << 26)) {
            uint32_t eva = a3 + 1, evb = 32 - eva, out = 0;
            for (int s = 0; s < 18; s += 6) out |= (((c3 >> s & 63) * eva + (c >> s & 63) * evb) >> 5) << s;
            c = out;
        } else {
            c = c3;
        }
        if (a3) {
            uint32_t bm = (w1 >> 21) & 3, evy = (w1 >> 16) & 31;
            if (bm == 2) c = brighter(c, evy);
            else if (bm == 3) c = darker(c, evy);
        }
    } else if (mode == 2 && a3) {
        c = blend(c, c3, w1 & 31, (w1 >> 8) & 31);
    }
    uint32_t mm = (w1 >> 24) & 3, mf = (w1 >> 26) & 31;
    if (mm == 1) c = brighter(c, mf);
    else if (mm == 2) c = darker(c, mf);
    uint32_t r = c & 63, g = c >> 6 & 63, b = c >> 12 & 63;
    r = r << 2 | r >> 4; g = g << 2 | g >> 4; b = b << 2 | b >> 4;
    return r << 16 | g << 8 | b;
}
