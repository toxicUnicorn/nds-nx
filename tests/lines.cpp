// tests/lines.py's program: ndskit's 2D engines (gpu2d.cpp, whole, in here) and VRAM (video.cpp), given the same made-up frames
// twice: each line drawn at once, and on other threads while the game writes on. Every pixel of every frame, what a capture
// wrote and the captured pictures' places must be the same.
//   lines SEEDS [HOW]    SEEDS: A-B; exit 1 if something differs, 2 if something was never tried
//   HOW: held     the threads draw nothing: a frame's lines wait for its end, or for the write that must wait for them
//        one, two that many threads, as they come
// The last line has a checksum of what was seen, the same for the same seeds however it is drawn.
#include GPU2D_SOURCE
#include <cstdio>
#include <cstdlib>
#include <random>
#include <string>
#include <vector>

// ---- what the two want of the machine ---------------------------------------------------------------
uint8_t g_io[2][0x2000];
uint8_t g_palette[0x800], g_oam[0x800];
uint32_t g_palette_writes = 1;
bool g_perf = false;
int g_perf_part = PERF_HOST;
uint64_t g_perf_at, g_perf_ticks[PERF_N], g_perf_count[6];
static uint16_t& reg(uint32_t a) { return reinterpret_cast<uint16_t&>(g_io[0][a & 0x1FFE]); }
void io_set16(int, uint32_t a, uint16_t v) { reg(a) = v; }
void nds_irq_raise(int, int) {}
void nds_once(const char*, uint32_t, const char*, ...) {}
void nds_trail(int, const char*, uint32_t, uint32_t) {}
void nds_trace(const char*, ...) {}
void nds_event_set(int, void (*)(uint64_t)) {}
void nds_schedule(int, uint64_t) {}
void nds_count_vblank() {}
int g_worker_faulty;                                // (no thread breaks down in here: tests/workers.py)
void nds_worker_check_now() {}
void nds_guarded_fault() { throw; }
void dma_event(int, int) {}
void dma_line(int) {}
void gx_reset() {}
void gx_vblank() {}
void gx_render_start() {}
void gx_settle() {}
bool gx_pending() { return false; }
bool gx_work(bool) { return false; }
void gx_line() {}
const Render3dJob& gx_job() { static Render3dJob none; return none; }
uint64_t nds_now() { return 0; }
NdsConfig g_cfg;
void display_read3d_soon(bool) {}
bool display_read3d(uint32_t* px) {
    for (uint32_t i = 0; i < 256 * 192; ++i) px[i] = (i * 2654435761u >> 14 & 0x3FFFF) | 31u << 18;
    return true;
}

static std::atomic<bool> held{false};
static void hold(int) { while (held.load()) std::this_thread::sleep_for(std::chrono::microseconds(200)); }

// (mmio.cpp's)
static void vram_write(uint32_t a, const void* v, uint32_t n) {     // (within a page)
    const bool engines = (a & 0x00800000u) == 0;
    if (!engines && g_2d_lcdc) gpu2d_sync();
    for (int k = 0;; ++k) {
        uint8_t* p = vram_page(9, a, k);
        if (!p) break;
        if (engines && !gpu2d_vram(p, v, n, a >> 21 & 1)) continue;
        ++g_vram_writes[(p - g_vram) >> 14];
        std::memcpy(p, v, n);
        if (g_keep_any) gpu2d_keep_written(p, n);
    }
}
static void vram_write(uint32_t a, uint32_t v, int size) { vram_write(a, &v, (uint32_t)size); }

// ---- a game made up from a seed ----------------------------------------------------------------------
enum { WAITED, UNWAITED, HOT_OBJ, HOT_BOTH, SAME, REMAPPED, KEPT_SHOWN, NONE_FREE, SEEN };
static uint64_t made[SEEN];

static uint32_t sum(uint32_t h, const void* p, size_t n) {
    const uint8_t* b = (const uint8_t*)p;
    for (size_t k = 0; k < n; ++k) h = (h ^ b[k]) * 16777619u;
    return h;
}

struct Game {
    std::mt19937 r;
    std::vector<uint32_t> told;
    uint32_t busy[4];                               // where it writes most: 16 KB each
    bool one_by_one;                                // (the plain way has no writes of many at once either)
    int writes, taken = -1;                         // (the bank captured into last)
    uint32_t n(uint32_t below) { return r() % below; }

    void bank(int b) {
        // (A-D: an engine's backgrounds or sprites, or the LCDC's; the small ones so that two lie at one address at times)
        static const uint8_t ways[9][5] = {
            {0x81, 0x89, 0x80, 0x82, 0x91}, {0x81, 0x89, 0x80, 0x82, 0x99}, {0x84, 0x84, 0x80, 0x81, 0x89}, {0x84, 0x84, 0x80, 0x81, 0x89},
            {0x81, 0x82, 0x84, 0x80, 0x81}, {0x81, 0x82, 0x84, 0x80, 0x85}, {0x81, 0x82, 0x89, 0x80, 0x85}, {0x81, 0x82, 0x80, 0x81, 0x81}, {0x81, 0x82, 0x83, 0x80, 0x82}};
        const int banks_of_b = b == 3 && n(2) ? 0x84 : 0;       // D: engine B's sprites, for once
        vram_cnt_write(b, banks_of_b ? 0x84 : ways[b][n(5)]);
    }
    void dispcnt(int e) {
        static const uint32_t modes[] = {0, 1, 3, 4, 5, 5};
        uint32_t d = modes[n(6)] | (n(5) ? 0x10000u : e ? 0 : 0x20000u | n(4) << 18) | n(256) << 8 | 0x1000 | (n(2) ? 0x10u : 0) | (n(4) ? 0 : 0x40u) |
                     (n(4) ? 0 : 1u << 30) | (n(4) ? 0 : 1u << 31) | n(4) << 20;
        if (!n(3)) d &= ~0xE000u;
        reg(e * 0x1000) = (uint16_t)d;
        reg(e * 0x1000 + 2) = (uint16_t)(d >> 16);
        if (!e && (d >> 16 & 3) == 2 && n(4)) vram_cnt_write((int)(d >> 18 & 3), 0x80);
    }
    void other(int e) {                             // a register of a background, a window or the blending
        const uint32_t at = e * 0x1000u;
        switch (n(6)) {
        case 0: { const uint32_t k = n(4); reg(at + 8 + 2 * k) = (uint16_t)(n(4) | n(3) << 2 | n(2) << 7 | n(12) << 8 | n(4) << 13); break; }
        case 1: reg(at + 0x10 + 2 * n(8)) = (uint16_t)n(512); break;
        case 2: { const uint32_t k = n(2) * 0x10; reg(at + 0x20 + k) = n(2) ? 0x100 : (uint16_t)n(1024); reg(at + 0x24 + k) = n(2) ? 0 : (uint16_t)n(64); break; }
        case 3: reg(at + 0x40 + 2 * n(6)) = (uint16_t)r(); break;
        case 4: reg(at + 0x50) = (uint16_t)r(); reg(at + 0x52) = (uint16_t)(n(17) | n(17) << 8); break;
        case 5: { const uint32_t w = 0x28 + 4 * n(2) + 0x10 * n(2); reg(at + w) = (uint16_t)n(0x4000); reg(at + w + 2) = 0; gpu2d_written(at + w); break; }
        }
    }
    void write() {
        const int size = 1 << n(3);
        const uint32_t shown = reg(2);                  // (a bank shown as it is: there, half the time)
        uint32_t a = ((shown & 3) == 2 && n(2) ? 0x06800000u + (shown >> 2 & 3) * 0x20000 + n(192 * 512) : n(8) ? busy[n(4)] + (n(3) ? n(0x400) : n(0x4000)) : (n(4) ? 0x06000000u + (n(4) << 21) + n(0x20000) : 0x06800000u + n(0xA4000))) & ~(uint32_t)(size - 1);
        uint32_t v = r();
        if (!n(3)) {                                // what is there already
            v = 0;
            for (int k = 0; const uint8_t* p = vram_page(9, a, k); ++k) { uint32_t o = 0; std::memcpy(&o, p, (size_t)size); v |= o; }
        }
        if (n(24)) { vram_write(a, v, size); return; }
        uint32_t w[512];                            // many at once, as a DMA gives them
        const uint32_t many = 1 + n(std::min(512u, (0x4000 - ((a &= ~3u) & 0x3FFF)) / 4));
        for (uint32_t& x : w) x = r();
        if (const uint8_t* p = n(2) ? vram_page(9, a, 0) : nullptr) std::memcpy(w, p, 4 * many);
        if (!one_by_one) { vram_write(a, w, 4 * many); return; }
        for (uint32_t k = 0; k < many; ++k) vram_write(a + 4 * k, w[k], 4);
    }
    void start() {
        gpu2d_reset();
        gpu2d_keeps(true);
        std::memset(g_io, 0, sizeof g_io);
        reg(0x304) = 0x8203;
        for (uint32_t i = 0; i < 0xA4000; i += 4) { const uint32_t v = r(); std::memcpy(vram_bank(0) + i, &v, 4); }
        for (uint32_t i = 0; i < 0x800; i += 4) { uint32_t v = r(); std::memcpy(g_palette + i, &v, 4); v = r(); std::memcpy(g_oam + i, &v, 4); }
        ++g_palette_writes;
        for (int b = 0; b < 9; ++b) { vram_cnt_write(b, 0); bank(b); }
        for (int e = 0; e < 2; ++e) {
            dispcnt(e);
            for (uint32_t k = 0; k < 4; ++k) reg(e * 0x1000 + 8 + 2 * k) = (uint16_t)(k | n(3) << 2 | n(2) << 7 | n(12) << 8 | n(4) << 13);
            for (uint32_t k : {0x20u, 0x26u, 0x30u, 0x36u}) reg(e * 0x1000 + k) = 0x100;
        }
        gpu2d_vblank();
        for (uint32_t& b : busy) b = 0x06000000u + (n(4) << 21) + n(n(2) ? 8 : 2) * 0x4000;
        writes = n(4) ? 1 + (int)n(40) : 300;
    }
    void see() {
        for (const Hot& h : g_hot[0]) if (h.page >= 0) for (const Hot& o : g_hot[1]) if (o.page >= 0) { ++made[HOT_BOTH]; break; }
        for (int e = 0; e < 2; ++e)
            for (const Hot& h : g_hot[e])
                for (int i = 0; h.page >= 0 && i < g_vram_pages[VRAM_OBJA + e]; ++i)
                    if (g_vram_map[VRAM_OBJA + e][i].n && g_vram_map[VRAM_OBJA + e][i].p[0] == vram_bank(0) + h.page * 0x4000) { ++made[HOT_OBJ]; break; }
        int in_use = 0;
        for (const Version& v : g_versions) in_use += v.users.load() != 0;
        made[NONE_FREE] += in_use == kVersions;
    }
    void frame() {
        for (int y = 0; y < 192; ++y) {
            gpu2d_line(y);
            see();
            if (n(3)) for (int k = (int)n((uint32_t)writes + 1); k > 0; --k) write();
            if (!n(12)) other((int)n(2));
            if (!n(60)) dispcnt((int)n(2));
            if (!n(10)) { const uint32_t v = r(); std::memcpy(g_palette + (n(0x800) & ~3u), &v, 4); ++g_palette_writes; }
            if (!n(100)) { gpu2d_sync(); const uint32_t v = r(); std::memcpy(g_oam + (n(0x800) & ~3u), &v, 4); }
            if (!n(80)) { bank((int)n(9)); ++made[REMAPPED]; }
        }
        gpu2d_sync();
        gpu2d_capture();
        gpu2d_vblank();
        const int slot = gpu2d_keep();
        if (slot >= 0) gpu2d_kept(slot);
        for (auto& e : g_2d.px) for (auto& l : e) for (auto& p : l) made[KEPT_SHOWN] += (p[0] >> 24 & 3) == 3;
        told.push_back(sum(2166136261u, &g_2d, sizeof g_2d));
        told.push_back(sum(2166136261u, vram_bank(0), 0xA4000));
        // between the frames: another picture captured, writes, a bank shown that was captured into
        for (int k = 0; k < writes; ++k) write();
        if (taken < 0 || n(4) == 0) {
            const uint32_t b = n(2), c = 1u << 31 | 1u << 24 | 3u << 20 | b << 16 | 16;   // (the 3D alone: others are not kept)
            vram_cnt_write((int)b, 0x80);
            reg(0x64) = (uint16_t)c;
            reg(0x66) = (uint16_t)(c >> 16);
            taken = (int)b;
        } else if (n(4)) {                          // shown: a direct-colour background, neither turned nor stretched
            vram_cnt_write(taken ^ 1, 0x80);
            vram_cnt_write(taken, 0x81);
            for (int b = 4; b < 7; ++b) vram_cnt_write(b, 0x80);
            reg(0) = 5 | 0x0400;
            reg(2) = 1;
            reg(0xC) = 0x4084;
            reg(0x20) = reg(0x26) = 0x100;
            reg(0x22) = reg(0x24) = 0;
            busy[0] = 0x06000000u;                  // (written over as it is shown)
        }
    }
};

// captured() against gpu2d_compose, which the pictures shown are made with: every kind of word, of every factor.
static int rows() {
    std::mt19937 r(5);
    int bad = 0;
    for (int n = 0; n < 20000; ++n) {
        uint32_t w[256][2], px[256];
        uint16_t got[2][256];
        const uint32_t kinds = r() & r();           // (rows with few kinds of pixel too)
        uint32_t four = 0;
        for (int x = 0; x < 256; ++x) {
            w[x][0] = (r() & 0x3FFFF) | (r() & kinds & 3) << 24 | (r() & 1) << 26;
            w[x][1] = r() % 17 | (r() % 17) << 8 | (r() % 17) << 16 | (r() & kinds >> 2 & 3) << 21 | (r() & 3) << 24 | (r() % 17) << 26;
            px[x] = (r() & 0x3FFFF) | (r() % 3 ? r() & 31 : 0) << 18;
            if (r() % 16 == 0) { w[x][0] |= 0x3FFFF; px[x] |= 0x3FFFF; }
            // four in a row that take captured's short ways, and four that all but do
            if (x % 4 == 0) four = r() % 4;
            if (four == 1 && r() % 16) { w[x][0] = (w[x][0] & ~(3u << 24)) | 1u << 24; w[x][1] &= ~(2u << 21); px[x] |= 31u << 18; }
            if (four == 2 && r() % 16) px[x] &= 0x3FFFF;
        }
        captured(&w[0][0], px, false, 256, got[0]);
        captured(&w[0][0], px, true, 256, got[1]);
        for (int x = 0; x < 256; ++x) {
            const uint32_t own[2] = {w[x][0], w[x][1] & ~(3u << 24)}, c = gpu2d_compose(own, px[x]);
            const uint32_t whole = (c >> 19 & 31) | (c >> 11 & 31) << 5 | (c >> 3 & 31) << 10 | 0x8000;
            const uint32_t alone = (px[x] >> 1 & 31) | (px[x] >> 7 & 31) << 5 | (px[x] >> 13 & 31) << 10 | (px[x] >> 18 & 31 ? 0x8000 : 0);
            if (got[0][x] == whole && got[1][x] == alone) continue;
            if (!bad++) std::printf("a captured pixel differs: words %08X %08X, 3D %06X: %04X %04X, wanted %04X %04X\n", w[x][0], w[x][1], px[x], got[0][x], got[1][x], whole, alone);
        }
    }
    return bad;
}

// vram_sync, which looks only at the pages written or mapped otherwise, against all of the 3D's memory copied: after writes
// at every kind of address, banks given to textures and taken away, two at one address, and captures.
static int textures() {
    std::mt19937 r(9);
    static uint8_t have[2][0x80000], want[2][0x80000], was[2][0x80000];
    const int area[2] = {VRAM_TEX, VRAM_TEXPAL};
    const uint32_t size[2] = {0x80000, 0x18000};
    int bad = 0;
    uint64_t changed = 0, not_changed = 0;
    gpu2d_reset();
    std::memset(g_io, 0, sizeof g_io);
    reg(0x304) = 0x8203;
    reg(0) = 0;
    reg(2) = 1;
    uint8_t way[9];
    for (int b = 0; b < 9; ++b) vram_cnt_write(b, way[b] = 0x80);
    for (int n = 0; n < 4000; ++n) {
        const uint32_t what = r() % 8;
        if (what == 0) {
            const int b = (int)(r() % 7);
            vram_cnt_write(b, way[b] = (uint8_t)(r() % 2 ? 0x80 : 0x83 | (r() % 4) << 3));
        } else if (what < 5) {
            for (int k = (int)(r() % 6); k >= 0; --k) vram_write(r() % 2 ? 0x06800000u + (r() % 0xA4000 & ~3u) : 0x06000000u + (r() % 0x800000 & ~3u), r(), 4);
        } else if (what == 5) {
            // (a bank taken from the textures for it, and given back before they are looked at again)
            const uint32_t to = r() % 4, c = 1u << 31 | 1u << 24 | 3u << 20 | to << 16 | (r() % 4) << 18 | 16;
            reg(0x64) = (uint16_t)c;
            reg(0x66) = (uint16_t)(c >> 16);
            vram_cnt_write((int)to, 0x80);
            for (int y = 0; y < 192; ++y) gpu2d_line(y);
            gpu2d_sync();
            gpu2d_capture();
            vram_cnt_write((int)to, way[to]);
        }
        for (int k = 0; k < 2; ++k) {
            std::memcpy(was[k], have[k], size[k]);
            vram_copy(area[k], want[k], size[k]);
            const bool told = vram_sync(area[k], have[k], size[k], n == 0), did = std::memcmp(was[k], want[k], size[k]) != 0;
            ++(did ? changed : not_changed);
            if ((told != did || std::memcmp(have[k], want[k], size[k])) && !bad++) std::printf("the 3D's memory differs: step %d, area %d, told %d, did %d\n", n, k, told, did);
        }
    }
    if (changed < 100 || not_changed < 100) { std::printf("the 3D's memory: something was never tried\n"); ++bad; }
    return bad;
}

static std::vector<uint32_t> play(unsigned seed, const std::string& how) {
    gpu2d_threads(0);
    held = how == "held";
    g_thread_hook = hold;
    Game g{std::mt19937(seed), {}, {}, how.empty(), 0};
    g.start();
    gpu2d_threads(how.empty() ? 0 : how == "one" ? 1 : 2);
    g_perf_count[4] = g_perf_count[5] = 0;
    for (int f = 0; f < 6; ++f) g.frame();
    held = false;
    gpu2d_threads(0);
    if (!how.empty()) made[WAITED] += g_perf_count[5];
    return g.told;
}

int main(int argc, char** argv) {
    const std::string seeds = argc > 1 ? argv[1] : "1-20", how = argc > 2 ? argv[2] : "held";
    const unsigned a = (unsigned)std::stoul(seeds), b = (unsigned)std::stoul(seeds.substr(seeds.find('-') + 1));
    int bad = rows() + textures();
    uint32_t all = 2166136261u;
    for (unsigned s = a; s <= b; ++s) {
        const auto one = play(s, ""), two = play(s, how);
        all = sum(all, one.data(), one.size() * 4);
        for (size_t k = 0; k < one.size(); ++k)
            if (one[k] != two[k]) { std::printf("seed %u: frame %zu, %s: differs\n", s, k / 2, k & 1 ? "VRAM" : "the picture"); ++bad; break; }
    }
    std::printf("%u seeds of 6 frames, %d differ; waits %llu, lines with hot pages of both engines %llu, of sprites %llu, all buffers in use %llu, "
                "banks changed in a frame %llu, pixels of kept captures %llu\n", b - a + 1, bad, (unsigned long long)made[WAITED], (unsigned long long)made[HOT_BOTH],
                (unsigned long long)made[HOT_OBJ], (unsigned long long)made[NONE_FREE], (unsigned long long)made[REMAPPED], (unsigned long long)made[KEPT_SHOWN]);
    if (how == "held" && b - a >= 19 && !bad)
        for (int k : {WAITED, HOT_OBJ, HOT_BOTH, REMAPPED, KEPT_SHOWN, NONE_FREE}) if (!made[k]) { std::printf("something was never tried: %d\n", k); return 2; }
    std::printf("sum %08X\n", all);
    return bad ? 1 : 0;
}
