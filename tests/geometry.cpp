// tests/geometry.py's program: ndskit's geometry engine (gx.cpp, whole, in here), given the same made-up commands twice: all
// of it at once, and with the drawing half left to other threads (gx_deferred). Everything a game can read, the interrupt's
// flag, and every picture's list must be the same.
//   geometry SEEDS [WORKERS WORDS DELAY]     SEEDS: A-B; exit 1 if something differs. The last line has a checksum of all that
//   was seen: the same for the same seeds on every machine and every way to do the sums (NEON or not)
#include GX_SOURCE
#include <chrono>
#include <cstdlib>
#include <mutex>
#include <random>
#include <tuple>
#include <string>
#include <thread>
#include <unistd.h>

// ---- what gx.cpp wants of the machine ---------------------------------------------------------------
NdsCpu g_cpus[2];
static NdsCpu& cpu9 = g_cpus[0];
uint8_t g_io[2][0x2000];
static std::vector<uint32_t> told;                  // what the run saw, in order
bool g_perf = true, g_2d_on = true;
int g_perf_part = PERF_HOST;
uint64_t g_perf_at, g_perf_ticks[PERF_N], g_perf_count[6];
void nds_irq_update(int) {}
void nds_irq_raise(int, int bit) { cpu9.iflags |= 1u << bit; told.push_back(0x1A000000u + (uint32_t)bit); }
void nds_once(const char*, uint32_t, const char*, ...) {}
void io_set16(int, uint32_t a, uint16_t v) { std::memcpy(&g_io[0][a & 0x1FFE], &v, 2); }
bool vram_sync(int, uint8_t*, uint32_t, bool) { return false; }
void display_read3d_soon(bool) {}
bool gpu2d_capture_soon() { return false; }
bool gpu2d_abandoned() { return false; }
int g_worker_faulty;                                // (no thread breaks down in here: tests/workers.py)
void nds_worker_check_now() {}
void nds_fatal(const char* fmt, ...) { std::fprintf(stderr, "%s\n", fmt); std::abort(); }
void dma_event(int, int) {}
void nds_stall(bool (*held)()) { while (held()) gx_vblank(); }       // (the CPU waits for room: the VBlank comes)

// ---- the other threads: they take work when there is some, late on purpose ---------------------------
static std::atomic<bool> quit{false};
static std::atomic<uint32_t> woken{0};
static int delay;
void gpu2d_wake() { woken.fetch_add(1); }
void gpu2d_more(bool) {}
void gpu2d_relax(int) { std::this_thread::yield(); }
static void worker(unsigned seed) {
    std::minstd_rand r(seed);
    while (!quit.load()) {
        if (delay && r() % 8 == 0) std::this_thread::sleep_for(std::chrono::microseconds(r() % (unsigned)delay));
        if (!gx_work()) std::this_thread::yield();
    }
}

// ---- a game made up from a seed ----------------------------------------------------------------------
static uint64_t made[5];                            // pictures with polygons, lists run over, stack errors, box tests passed, GXFIFO levels above 0

static uint32_t sum(uint32_t h, const void* p, size_t n) {
    const uint8_t* b = (const uint8_t*)p;
    for (size_t k = 0; k < n; ++k) h = (h ^ b[k]) * 16777619u;
    return h;
}

struct Game {
    std::mt19937 r;
    bool deferred;
    uint32_t words;
    int style;                                      // 0: sane scenes, 1: any bits at all, 2: more than the lists hold
    uint32_t any() { return r(); }
    uint32_t below(uint32_t n) { return r() % n; }
    uint32_t edge() {                               // numbers at the ends of their ranges, now and then
        static const uint32_t e[] = {0, 1, 0xFFFFFFFFu, 0x7FFFFFFFu, 0x80000000u, 0x80000001u, 0x1000, 0xFFFFF000u, 0x7FFF7FFFu, 0x80008000u};
        return below(4) ? any() : e[below(10)];
    }
    uint32_t fixed(int most) { return (uint32_t)((int)below(2u * (uint32_t)most + 1) - most); }     // a number of 20.12
    // by a command's port, or packed into GXFIFO
    void give(uint32_t cmd, const std::vector<uint32_t>& p) {
        if (below(2)) {
            if (p.empty()) gx_write(0x04000400u + cmd * 4, any(), 4);
            for (uint32_t v : p) gx_write(0x04000400u + cmd * 4, v, 4);
        } else {
            std::vector<uint32_t> w{cmd};
            w.insert(w.end(), p.begin(), p.end());
            gx_fifo_block(w.data(), (uint32_t)w.size());
        }
    }
    void command() {
        static const uint8_t any_of[] = {0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25,
                                         0x26, 0x27, 0x28, 0x29, 0x2A, 0x2B, 0x30, 0x31, 0x32, 0x33, 0x34, 0x40, 0x41, 0x60, 0x70, 0x71, 0x72};
        const uint32_t cmd = below(3) || style == 1 ? any_of[below(sizeof any_of)] : 0x23 + below(6);
        std::vector<uint32_t> p(kParams[cmd]);
        for (uint32_t& v : p) v = edge();
        if (style != 1) {
            if (cmd >= 0x16 && cmd <= 0x1A) {       // near the identity
                const int cols = cmd == 0x16 || cmd == 0x18 ? 4 : 3;
                for (size_t k = 0; k < p.size(); ++k) p[k] = fixed(0x300) + ((int)k / cols == (int)k % cols ? 0x1000 : 0);
            }
            if (cmd == 0x1B) for (uint32_t& v : p) v = 0x1000 + fixed(0x200);
            if (cmd == 0x1C) for (uint32_t& v : p) v = fixed(0x800);
            if (cmd == 0x13 || cmd == 0x14) p[0] = below(31);
            if (cmd >= 0x23 && cmd <= 0x27) for (uint32_t& v : p) v = (fixed(0x1400) & 0xFFFF) | fixed(0x1400) << 16;
            if (cmd == 0x29) p[0] = (p[0] | 0xC0) & ~0x30u;
            if (cmd == 0x60) p[0] = 0xBFFF0000u;
        }
        give(cmd, p);
    }
    void vertices(uint32_t n) {
        give(0x40, {below(4)});
        for (uint32_t k = 0; k < n; ++k) give(0x24, {any()});
    }
    void look() {
        uint32_t a = 0;
        switch (below(7)) {
        case 0: a = 0x04000600u; break;
        case 1: a = 0x04000604u; break;
        case 2: a = 0x04000620u + 4 * below(4); break;
        case 3: a = 0x04000630u + 4 * below(2); break;
        case 4: a = 0x04000640u + 4 * below(16); break;
        case 5: a = 0x04000680u + 4 * below(9); break;
        case 6:                                     // DISP3DCNT, read or written
            gx_disp3dcnt();
            if (below(3) == 0) io_set16(9, 0x04000060u, (uint16_t)(any() & 0x4FFF));
            told.push_back(io_reg16(9, 0x04000060u));
            made[1] += io_reg16(9, 0x04000060u) >> 13 & 1;
            return;
        }
        const uint32_t v = gx_read(a, 4);
        if (a == 0x04000600u) { made[2] += v >> 15 & 1; made[3] += v >> 1 & 1; made[4] += (v >> 16 & 0x1FF) != 0; }
        told.push_back(v);
    }
    void picture() {
        gx_render_start();
        const Render3dJob& J = gx_job();
        uint32_t h = sum(2166136261u, J.verts.data(), J.verts.size() * sizeof(GxVertex));
        for (const GxPoly& P : J.polys) {
            const uint32_t w[] = {P.first, P.n, P.attr, P.tex, P.pal, P.translucent, P.front, P.sortkey};
            h = sum(h, w, sizeof w);
        }
        made[0] += !J.polys.empty();
        for (uint32_t v : {h, (uint32_t)J.polys.size(), (uint32_t)J.serial, (uint32_t)J.disp3dcnt, (uint32_t)J.wbuffer, (uint32_t)J.frame}) told.push_back(v);
    }
    void frames(int n) {
        for (int f = 0; f < n; ++f) {
            const uint32_t before = below(style == 2 ? 500 : 250), after = below(3) ? 0 : below(300);
            for (uint32_t k = 0; k < before; ++k) { command(); if (below(12) == 0) look(); if (below(40) == 0) gx_line(); }
            if (style == 2) { vertices(500 + below(7000)); look(); }
            if (below(6)) give(0x50, {below(4)});
            for (uint32_t k = 0; k < after; ++k) { command(); if (below(12) == 0) look(); if (below(150) == 0) give(0x50, {below(4)}); }
            if (below(5) == 0) gx_write(0x04000600u, below(4) << 30 | below(2) << 15, 4);
            gx_vblank();
            for (uint32_t k = below(60); k; --k) { command(); if (below(12) == 0) look(); }
            if (below(8)) picture();
            if (deferred && below(16) == 0) { gx_deferred(false); if (below(2)) look(); gx_deferred(true, words); }
            else if (deferred && below(16) == 0) gx_counts();
            else if (!deferred) { if (below(16) == 0) { if (below(2)) look(); } else below(16); }       // (the same numbers drawn)
            if (below(40) == 0) gx_reset();
        }
    }
};

static std::vector<uint32_t> play(unsigned seed, bool deferred, uint32_t words) {
    gx_deferred(false);
    gx_reset();
    g_front = Matrices{};
    D = Drawing{};
    g_render_wbuf = g_render_manual = false;
    g_swap_param = 0;
    gx_reset();
    std::memset(g_io, 0, sizeof g_io);
    std::memset(g_gx_count, 0, sizeof g_gx_count);
    std::memset(g_made, 0, sizeof g_made);
    std::memset(g_port_params, 0, sizeof g_port_params);
    std::memset(g_pos_result, 0, sizeof g_pos_result);
    std::memset(g_vec_result, 0, sizeof g_vec_result);
    g_job.serial = g_swaps = 0;
    cpu9.iflags = 0;
    told.clear();
    if (deferred) gx_deferred(true, words);
    Game g{std::mt19937(seed), deferred, words, (int)(seed % 3)};
    g.frames(seed % 3 == 2 ? 6 : 24);
    gx_counts();
    for (uint64_t n : g_gx_count) told.push_back((uint32_t)n);
    return told;
}

// More than 2^31 words with no SWAP_BUFFERS among them, all but some of them by moving the journal's places on: the next picture
// must not be waited for as if it were still to come, whether the game was held up by a full ring in between or by its own reads
// of RAM_COUNT. Then the ring made another length again and again, as soon as it is empty.
static void long_ago() {
    alarm(60);
    gx_reset();
    gx_deferred(true, 64);
    auto normals = [](uint32_t n) { while (n--) gx_write(0x04000484u, n, 4); };
    for (int reads = 0; reads < 2; ++reads) {
        gx_write(0x04000540u, 0, 4);
        gx_vblank();
        for (int k = 0; k < 5; ++k) {
            gx_settle();
            while (g_taken.exchange(true)) std::this_thread::yield();
            for (uint32_t* at : {&g_given, &g_told, &g_seen}) *at += 0x20000000u;
            g_shown = g_given;
            g_drawn = g_given;
            g_taken = false;
            normals(reads ? 5 : 200);
            if (reads) gx_read(0x04000604u, 4);
        }
        gx_render_start();
    }
    for (int k = 0; k < 400; ++k) {
        normals(40);
        gx_deferred(true, k & 1 ? 64 : 256);
    }
    gx_deferred(false);
    alarm(0);
}

// A picture is another one when a bit it is made of is, and is the same when a bit that no picture is made of is: those of
// DISP3DCNT that a game acknowledges, and those that are not there.
static int serials() {
    gx_reset();
    int bad = 0;
    auto picture = [] { gx_render_start(); return gx_job().serial; };
    auto flip = [&](uint32_t a, uint32_t bits, bool another) {
        const bool io = a == 0x04000060u;
        auto put = [&](uint32_t v) { io ? io_set16(9, a, (uint16_t)v) : gx_write(a, v, 4); };
        for (int k = 0; k < (io ? 16 : 32); ++k) {
            if (!(bits >> k & 1)) continue;
            put(0);
            const uint64_t was = picture();
            put(1u << k);
            if ((picture() != was) == another) continue;
            std::printf("bit %d of %08X: %s\n", k, a, another ? "the same picture still" : "taken for another picture");
            ++bad;
        }
        put(0);
    };
    for (const auto& [a, bits, there] : {std::tuple{0x04000060u, 0x4FFFu, 0xFFFFu}, {0x04000350u, 0x3F1FFFFFu, ~0u}, {0x04000358u, 0x1F7FFFu, ~0u}, {0x0400035Cu, 0x7FFFu, 0xFFFFu},
                                         {0x04000330u, 0x7FFF7FFFu, ~0u}, {0x04000360u, 0x7F7F7F7Fu, ~0u}, {0x04000380u, 0x7FFF7FFFu, ~0u}}) {
        flip(a, bits, true);
        flip(a, there & ~bits, false);
    }
    return bad;
}

int main(int argc, char** argv) {
    const std::string seeds = argc > 1 ? argv[1] : "1-20";
    const unsigned a = (unsigned)std::stoul(seeds), b = (unsigned)std::stoul(seeds.substr(seeds.find('-') + 1));
    const int workers = argc > 2 ? std::atoi(argv[2]) : 2;
    const uint32_t words = argc > 3 ? (uint32_t)std::atoi(argv[3]) : 1u << 15;
    delay = argc > 4 ? std::atoi(argv[4]) : 0;
    std::vector<std::thread> t;
    for (int k = 0; k < workers; ++k) t.emplace_back(worker, 77u + (unsigned)k);
    long_ago();
    int bad = serials();
    size_t seen = 0;
    uint32_t all = 2166136261u;
    for (unsigned s = a; s <= b; ++s) {
        const auto one = play(s, false, 0), two = play(s, true, words);
        seen += one.size();
        all = sum(all, one.data(), one.size() * 4);
        if (one == two) continue;
        size_t k = 0;
        while (k < one.size() && k < two.size() && one[k] == two[k]) ++k;
        std::printf("seed %u: differs at %zu of %zu: %08X at once, %08X deferred\n", s, k, one.size(), k < one.size() ? one[k] : 0, k < two.size() ? two[k] : 0);
        ++bad;
    }
    quit = true;
    for (auto& x : t) x.join();
    std::printf("%u seeds, %zu values compared, %d differ; pictures %llu, lists run over %llu, stack errors %llu, boxes in view %llu, commands waiting %llu\n",
                b - a + 1, seen, bad, (unsigned long long)made[0], (unsigned long long)made[1], (unsigned long long)made[2],
                (unsigned long long)made[3], (unsigned long long)made[4]);
    for (uint64_t n : made) if (!n && b - a >= 11) { std::printf("something was never tried\n"); return 2; }
    std::printf("sum %08X\n", all);
    return bad ? 1 : 0;
}
