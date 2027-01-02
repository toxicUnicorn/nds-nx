// nds-nx — a host with no window, no GPU and no sound: the game's code and the
// machine alone, to time them and to compare builds. The 3D is not drawn.
//   headless GAME.nds FRAMES [INPUT] → the frames' time, and a checksum of the 2D and of main RAM
// In the environment: NDS_2D_THREADS=0..2, NDS_OUT=folder, NDS_SHOTS=60,120,... (pictures of the
// 2D into it as N.png), NDS_TRACE=1 (every event), NDS_REPORT=1 (where each CPU is at the end, and the save written),
// NDS_3D_SUM=1 (a checksum of all the 3D jobs, "3D jobs XXXXXXXX"),
// NDS_GX_DEFERRED=1 (the geometry's own part on the 2D's threads, on this one without them; another number: so many words may wait),
// NDS_PROFILE=FILE (built with PROFILE: the hot functions, the places interpreted, the calls through registers),
// NDS_PERF=1 (where the host's time went, by part, a frame: one line at the end),
// NDS_COVERAGE=FILE (the I/O registers, DMA modes and interrupts the game used, counted), NDS_PEEK=ADDR,... (the ARM9's words there at the end, as "peek ADDR VALUE"), NDS_INTERP=1 (no recompiled code: all of the game interpreted),
// NDS_CHECK=1 (built with CHECKED: each function's first calls, recompiled, against the interpreter; exit code 3 if some differ;
// those are kept in NDS_OUT as case-*.bin), NDS_REPLAY=FILE (no game: such a call alone, compared again),
// NDS_SERIALS=1 (after each frame "serial VBLANK N": its 3D job's number, another one when the 3D changed; tests/scenes.py),
// NDS_GX_TRACE=FROM-TO (built with GXTRACE, with NDS_INTERP=1: who gave the geometry engine what in those frames, into
// NDS_OUT/gx.trace: gxtrace.cpp),
// NDS_INPUT_FILE=FILE (a session's input.txt from the console, played again),
// NDS_TEST=DIR (a recorded run as the console's --replay builds play it, platform/switch/replay.h: DIR/input.txt to its end or
// FRAMES, the sums into NDS_OUT/sums.txt and held to DIR/sums.txt; the save is the caller's to put in NDS_OUT).
#include "rt.h"
#include "display.h"
#include "render3d.h"
#include "../switch/replay.h"
#include <algorithm>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <vector>
#ifdef NDS_CHECKED
extern std::string g_arm_cases;                 // (core.cpp)
#endif

bool display_open(bool) { return true; }
bool display_frame() { return true; }
#ifndef NDS_HOST_3D                                 // (tests/captures.cpp has a 3D of its own)
bool display_read3d(uint32_t*) { return false; }
void display_read3d_soon(bool) {}
#else
void host3d_frame(int n);                          // (after each frame)
#endif
void display_shot(const std::string&) {}

#ifdef NDS_GX_TRACE
bool gxt_frame(int n, const std::string& folder);  // (gxtrace.cpp)
void gxt_frame_end();
#endif

// NDS_FRAME_INFO=n,m...: what the picture of those frames is made of, for a fault of how it looks: each engine's
// display registers, the blending, the 3D's control and clear colour, and its polygons grouped by what tells
// them apart (mode, alpha, translucent, polygon ID, depth write)
static void frame_info(int n) {
    for (int e = 0; e < 2; ++e) {
        uint32_t io = e ? 0x04001000u : 0x04000000u;
        std::printf("frame %d engine %c: DISPCNT %08X BG0-3CNT %04X %04X %04X %04X BLDCNT %04X BLDALPHA %04X BLDY %04X WIN %04X/%04X MB %04X\n",
                    n, e ? 'B' : 'A', io_reg(9, io), io_reg16(9, io + 8), io_reg16(9, io + 10), io_reg16(9, io + 12), io_reg16(9, io + 14),
                    io_reg16(9, io + 0x50), io_reg16(9, io + 0x52), io_reg16(9, io + 0x54), io_reg16(9, io + 0x48), io_reg16(9, io + 0x4A),
                    io_reg16(9, io + 0x6C));
    }
    const Render3dJob& J = gx_job();
    std::printf("frame %d 3D: POWCNT1 %04X DISP3DCNT %04X clear %08X depth %04X alpha-ref %u wbuffer %d, %zu polygons\n", n,
                io_reg16(9, 0x04000304u), J.disp3dcnt, J.clear_color, J.clear_depth, J.alpha_ref, (int)J.wbuffer, J.polys.size());
    struct Group { uint32_t count = 0; int ymin = 999, ymax = -1, xmin = 999, xmax = -1; };
    std::map<std::string, Group> g;
    for (const GxPoly& p : J.polys) {
        char k[96];
        std::snprintf(k, sizeof k, "mode %u alpha %2u %s id %2u%s%s fmt %u", p.attr >> 4 & 3, p.attr >> 16 & 31, p.translucent ? "transl" : "opaque",
                      p.attr >> 24 & 63, (p.attr & 0x800) ? " dw" : "", (p.attr & 0x4000) ? " eq" : "", p.tex >> 26 & 7);
        Group& x = g[k];
        ++x.count;
        for (uint32_t i = 0; i < p.n; ++i) {
            const GxVertex& v = J.verts[p.first + i];
            x.xmin = std::min<int>(x.xmin, v.ix); x.xmax = std::max<int>(x.xmax, v.ix);
            x.ymin = std::min<int>(x.ymin, v.iy); x.ymax = std::max<int>(x.ymax, v.iy);
        }
    }
    for (auto& [k, x] : g) std::printf("  %-48s x%-4u at %d-%d, %d-%d\n", k.c_str(), x.count, x.xmin, x.xmax, x.ymin, x.ymax);
}

// NDS_3D_SUM=1: a checksum of every 3D job that differs from the one before, whole: vertices, polygons, registers, textures
static uint32_t job_sum(uint32_t crc) {
    const Render3dJob& J = gx_job();
    auto add = [&](const void* p, size_t n) { crc = nds_crc32((const uint8_t*)p, n, crc); };
    add(J.verts.data(), J.verts.size() * sizeof(GxVertex));
    for (const GxPoly& p : J.polys) {
        const uint32_t w[] = {p.first, p.n, p.attr, p.tex, p.pal, p.translucent, p.front};
        add(w, sizeof w);
    }
    const uint32_t regs[] = {J.wbuffer, J.disp3dcnt, J.clear_color, J.clear_depth, J.clrimage_offset, J.alpha_ref, J.fog_color, J.fog_offset};
    add(regs, sizeof regs);
    add(J.edge, sizeof J.edge);
    add(J.fog_table, sizeof J.fog_table);
    add(J.toon, sizeof J.toon);
    static uint64_t tex;                            // (the textures: when they change)
    if (tex != J.tex_serial) { tex = J.tex_serial; add(J.tex.data(), J.tex.size()); add(J.texpal.data(), J.texpal.size()); }
    return crc;
}

static void shot(const std::string& path) {
    static uint8_t rgb[256 * 384 * 3];
    bool atop = gpu2d_top_is_a();
    for (int y = 0; y < 384; ++y)
        for (int x = 0; x < 256; ++x) {
            uint32_t c = gpu2d_compose(g_2d.px[(y < 192) == atop ? 0 : 1][y % 192][x], 0);
            uint8_t* p = &rgb[(y * 256 + x) * 3];
            p[0] = (uint8_t)(c >> 16); p[1] = (uint8_t)(c >> 8); p[2] = (uint8_t)c;
        }
    write_png(path, 256, 384, rgb);
}

int main(int argc, char** argv) {
    if (argc < 3) { std::fprintf(stderr, "usage: %s GAME.nds FRAMES [INPUT]\n", argv[0]); return 2; }
    NdsConfig cfg;
    cfg.rom = argv[1];
    cfg.out = std::getenv("NDS_OUT") ? std::getenv("NDS_OUT") : "/tmp";
    cfg.dump = false;
    // (a switch is on when set to anything but nothing or 0: NDS_INTERP=0 does not interpret)
    auto on = [](const char* name) { const char* v = std::getenv(name); return v && *v && std::strcmp(v, "0") != 0; };
    cfg.trace = on("NDS_TRACE");
    if (argc > 3) cfg.input = argv[3];
    g_arm_interp_only = on("NDS_INTERP");
#ifdef NDS_CHECKED
    g_arm_checking = on("NDS_CHECK") ? std::strcmp(std::getenv("NDS_CHECK"), "all") ? 1 : 2 : 0;
#endif
    g_count_io = std::getenv("NDS_COVERAGE") != nullptr;   // before boot: the loader's own I/O counts too
    g_told_hook = [](const char* kind, bool saved) { std::fprintf(stderr, "told: %s, %s\n", kind, saved ? "saved" : "not saved"); };
    if (!nds_boot(cfg)) return 1;
#ifdef NDS_CHECKED
    if (const char* f = std::getenv("NDS_REPLAY")) {
        if (!arm_check_replay(f)) std::_Exit(1);
        int bad = arm_check_report();
        std::fflush(stdout);
        std::_Exit(bad ? 3 : 0);
    }
    if (std::getenv("NDS_OUT")) g_arm_cases = cfg.out;
#endif
    // NDS_INPUT_FILE: a session's input.txt from the console, played again (after each frame, as the console set it)
    if (const char* f = std::getenv("NDS_INPUT_FILE"))
        if (!input_replay(f)) { std::fprintf(stderr, "NDS_INPUT_FILE: %s is not a session's input\n", f); return 1; }
    Replay test;
    if (const char* d = std::getenv("NDS_TEST")) {
        std::string why;
        if (std::getenv("NDS_INPUT_FILE")) { std::fprintf(stderr, "NDS_TEST and NDS_INPUT_FILE: one of them\n"); return 1; }
        if (!test.open(d, cfg.out, why) || !input_replay(std::string(d) + "/input.txt")) { std::fprintf(stderr, "NDS_TEST: %s\n", why.empty() ? "input.txt is not a session's input" : why.c_str()); return 1; }
    }
    if (const char* t = std::getenv("NDS_2D_THREADS")) gpu2d_threads(std::atoi(t));
#ifndef NDS_GX_TRACE
    if (const char* w = std::getenv("NDS_GX_DEFERRED"); w && std::atoi(w) > 0) gx_deferred(true, std::atoi(w) > 1 ? (uint32_t)std::atoi(w) : 1u << 15);
#endif
    g_perf = on("NDS_PERF");
    std::string shots = std::string(",") + (std::getenv("NDS_SHOTS") ? std::getenv("NDS_SHOTS") : "") + ",";
    std::string info = std::string(",") + (std::getenv("NDS_FRAME_INFO") ? std::getenv("NDS_FRAME_INFO") : "") + ",";
    const bool serials = on("NDS_SERIALS");
    const int frames = std::atoi(argv[2]);
    int n = 0, moved = 0;
    std::vector<uint8_t> was(sizeof g_2d.px);
    uint32_t pic = 0, polys = 0, drawn = 0, jobs = 0;
    const bool sum3d = on("NDS_3D_SUM");
    uint64_t last = ~0ull;
    auto t0 = std::chrono::steady_clock::now();
#ifndef NDS_GX_TRACE
    if (const char* v = std::getenv("NDS_GX_TRACE"); v && *v) { std::fprintf(stderr, "NDS_GX_TRACE: this host is not built with GXTRACE\n"); return 1; }
#endif
    for (; n < frames; ++n) {
        g_2d_on = true;
#ifdef NDS_GX_TRACE
        if (!gxt_frame(n, cfg.out)) std::_Exit(1);
#endif
        if (!nds_run_frame()) break;
#ifdef NDS_GX_TRACE
        gxt_frame_end();
#endif
#ifdef NDS_HOST_3D
        host3d_frame(n);
#endif
        input_replay_frame();
        sound_samples().clear();
        cart_autosave();
        if (shots.find("," + std::to_string(n) + ",") != std::string::npos) {
            shot(cfg.out + "/" + std::to_string(n) + ".png");
            uint32_t vbl = 0;                       // the SDK's VBlank count: what tools/vsmelon.py matches melonDS's pictures by
            nds_mem_read(9, 0x027FFC3Cu, &vbl, 4);
            std::printf("shot %d vbl %u\n", n, vbl);
            // (and the frame's 3D job, for ref3d: NDS_DUMP_3D)
            if (on("NDS_DUMP_3D") && !gx_dump_job((cfg.out + "/" + std::to_string(n) + ".3d").c_str()))
                std::fprintf(stderr, "%s/%d.3d: cannot write\n", cfg.out.c_str(), n);
        }
        if (info.find("," + std::to_string(n) + ",") != std::string::npos) frame_info(n);
        if (n % 20 == 0) {
            pic = nds_crc32((const uint8_t*)&g_2d.px, sizeof g_2d.px, pic);
            if (std::memcmp(was.data(), &g_2d.px, sizeof g_2d.px)) { std::memcpy(was.data(), &g_2d.px, sizeof g_2d.px); moved = n; }
        }
        polys += (uint32_t)gx_job().polys.size();
        if (gx_job().serial != last) { last = gx_job().serial; ++drawn; moved = n; if (sum3d) jobs = job_sum(jobs); }
        if (test.on && !test.frame(nds_vblanks(), [](uint32_t& ram, uint32_t& pic2d) {
                ram = nds_crc32(g_main, 0x400000);
                pic2d = nds_crc32((const uint8_t*)&g_2d.px, sizeof g_2d.px);
            })) { ++n; break; }
        if (serials) std::printf("serial %llu %llu\n", (unsigned long long)nds_vblanks(), (unsigned long long)gx_job().serial);
    }
    double s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    std::printf("%d frames in %.2f s (%.0f a second), 2D %08X, RAM %08X, %u polygons, 3D pictures that differ: %u, last change at %d\n",
                n, s, n / s, pic, nds_crc32(g_main, 0x400000), polys, drawn, moved);
    if (test.on) std::printf("replay: %s\n", test.verdict().c_str());
    if (sum3d) std::printf("3D jobs %08X\n", jobs);
    if (g_perf) std::printf("%s\n", nds_perf_report().c_str());
    if (const char* p = std::getenv("NDS_COVERAGE")) nds_coverage(p);
    if (const char* p = std::getenv("NDS_PROFILE")) nds_profile_write(p);
    if (const char* p = std::getenv("NDS_PEEK"))
        for (char* e; *p; p = *e ? e + 1 : e) {
            const uint32_t a = (uint32_t)std::strtoul(p, &e, 16);
            uint32_t v = 0;
            if (e == p) break;
            nds_mem_read(9, a, &v, 4);
            std::printf("peek %08X %08X\n", a, v);
        }
    int bad = arm_check_report();
    std::fflush(stdout);
    if (on("NDS_REPORT")) nds_finish();
    std::_Exit(bad ? 3 : 0);
}
