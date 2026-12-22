// nds-nx — a host with no window, no GPU and no sound: the game's code and the
// machine alone, to time them and to compare builds. The 3D is not drawn.
//   headless GAME.nds FRAMES [INPUT] → the frames' time, and a checksum of the 2D and of main RAM
// In the environment: NDS_2D_THREADS=0..2, NDS_OUT=folder, NDS_SHOTS=60,120,... (pictures of the
// 2D into it as N.png), NDS_TRACE=1 (every event), NDS_REPORT=1 (where each CPU is at the end, and the save written),
// NDS_PROFILE=FILE (built with PROFILE: the hot functions, the places interpreted, the calls through registers),
// NDS_PERF=1 (where the host's time went, by part, a frame: one line at the end),
// NDS_COVERAGE=FILE (the I/O registers, DMA modes and interrupts the game used, counted), NDS_PEEK=ADDR,... (the ARM9's words there at the end, as "peek ADDR VALUE"), NDS_INTERP=1 (no recompiled code: all of the game interpreted),
// NDS_CHECK=1 (built with CHECKED: each function's first calls, recompiled, against the interpreter; exit code 3 if some differ;
// those are kept in NDS_OUT as case-*.bin), NDS_REPLAY=FILE (no game: such a call alone, compared again).
#include "arm.h"
#include "display.h"
#include "render3d.h"
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>
#ifdef NDS_CHECKED
extern std::string g_arm_cases;                 // (core.cpp)
#endif

bool display_open(bool) { return true; }
bool display_frame() { return true; }
bool display_read3d(uint32_t*) { return false; }
void display_read3d_soon() {}
void display_shot(const std::string&) {}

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
    cfg.trace = std::getenv("NDS_TRACE") != nullptr;
    if (argc > 3) cfg.input = argv[3];
    g_arm_interp_only = std::getenv("NDS_INTERP") != nullptr;
#ifdef NDS_CHECKED
    g_arm_checking = std::getenv("NDS_CHECK") != nullptr;
#endif
    g_count_io = std::getenv("NDS_COVERAGE") != nullptr;   // before boot: the loader's own I/O counts too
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
    if (const char* t = std::getenv("NDS_2D_THREADS")) gpu2d_threads(std::atoi(t));
    g_perf = std::getenv("NDS_PERF") != nullptr;
    std::string shots = std::string(",") + (std::getenv("NDS_SHOTS") ? std::getenv("NDS_SHOTS") : "") + ",";
    const int frames = std::atoi(argv[2]);
    int n = 0, moved = 0;
    std::vector<uint8_t> was(sizeof g_2d.px);
    uint32_t pic = 0, polys = 0, drawn = 0;
    uint64_t last = ~0ull;
    auto t0 = std::chrono::steady_clock::now();
    for (; n < frames; ++n) {
        g_2d_on = true;
        if (!nds_run_frame()) break;
        sound_samples().clear();
        cart_autosave();
        if (shots.find("," + std::to_string(n) + ",") != std::string::npos) shot(cfg.out + "/" + std::to_string(n) + ".png");
        if (n % 20 == 0) {
            pic = nds_crc32((const uint8_t*)&g_2d.px, sizeof g_2d.px, pic);
            if (std::memcmp(was.data(), &g_2d.px, sizeof g_2d.px)) { std::memcpy(was.data(), &g_2d.px, sizeof g_2d.px); moved = n; }
        }
        polys += (uint32_t)gx_job().polys.size();
        if (gx_job().serial != last) { last = gx_job().serial; ++drawn; moved = n; }
    }
    double s = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    std::printf("%d frames in %.2f s (%.0f a second), 2D %08X, RAM %08X, %u polygons, 3D pictures that differ: %u, last change at %d\n",
                n, s, n / s, pic, nds_crc32(g_main, 0x400000), polys, drawn, moved);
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
    if (std::getenv("NDS_REPORT")) nds_finish();
    std::_Exit(bad ? 3 : 0);
}
