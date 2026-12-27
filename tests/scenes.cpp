// The compositor's own words (nds.h): a 3D pixel over a 2D one, and the other way round, as gpu2d_compose makes them.
// tests/scenes.py builds it with the runtime and runs it; `off` shifts what is wanted, to see that the test can fail.
#include "nds.h"
#include "display.h"
#include "render3d.h"
#include <cstdio>
#include <cstdlib>

bool display_open(bool) { return true; }
bool display_frame() { return true; }
bool display_read3d(uint32_t*) { return false; }
void display_read3d_soon(bool) {}
void display_shot(const std::string&) {}

int main(int argc, char** argv) {
    const int off = argc > 1 ? std::atoi(argv[1]) : 0;
    const uint32_t red = 62, blue = 62u << 12;             // 5-bit 31 as the DS keeps it inside, 6 bits a component
    const uint32_t over = 1u << 24, second = 1u << 26, under = 2u << 24;
    const uint32_t brighter = 2u << 21, darker = 3u << 21;
    // 6 bits to 8 (GBATEK's own widening, the top bits again below): 0, 31, 62 are 0x00, 0x7D, 0xFB
    const struct { const char* what; uint32_t w0, w1, alpha; int r, b; } rows[] = {
        // the 3D (alpha n is n + 1 of 32: GBATEK, "3D Final 2D Output") over blue
        {"3D alpha 0, blue a second target", blue | over | second, 0, 0, 0x00, 0xFB},
        {"3D alpha 15, blue a second target", blue | over | second, 0, 15, 0x7D, 0x7D},
        {"3D alpha 31, blue a second target", blue | over | second, 0, 31, 0xFB, 0x00},
        {"3D alpha 15, blue no second target", blue | over, 0, 15, 0xFB, 0x00},
        {"3D alpha 0, blue no second target", blue | over, 0, 0, 0x00, 0xFB},
        // a 2D pixel over the 3D, 8/16 and 8/16; nothing to blend with where the 3D has nothing
        {"blue 8/8 over the 3D", blue | under, 8 | 8 << 8, 31, 0x7D, 0x7D},
        {"blue 8/8 over no 3D", blue | under, 8 | 8 << 8, 0, 0x00, 0xFB},
        // the 3D made darker and brighter by 16: black, and red with all of the others (63 is 0xFF)
        {"3D darker by 16", blue | over, darker | 16u << 16, 31, 0x00, 0x00},
        {"3D brighter by 16", blue | over, brighter | 16u << 16, 31, 0xFF, 0xFF},
        {"no 3D there, darker by 16: not touched", blue | over, darker | 16u << 16, 0, 0x00, 0xFB},
    };
    int ran = 0, bad = 0;
    for (auto& r : rows) {
        const uint32_t w[2] = {r.w0, r.w1}, c = gpu2d_compose(w, red | r.alpha << 18);
        const int gr = (int)(c >> 16 & 255), gb = (int)(c & 255);
        ++ran;
        if (gr == r.r + off && gb == r.b) continue;
        ++bad;
        std::printf("FAILED: %s: red %02X blue %02X, not %02X and %02X\n", r.what, gr, gb, r.r + off, r.b);
    }
    // Known: the master brightness downwards. We round as BLDY's darker does (+ 7), melonDS another way (+ 15,
    // GPU_Soft.cpp: ColorBrightnessDown(dst, factor, 0xF)): 2 of 63, darker by 1 of 16, is 2 here and 1 there.
    const uint32_t w[2] = {2, 2u << 24 | 1u << 26};
    const int ours = (int)(gpu2d_compose(w, 0) >> 16 & 255), theirs = 1 << 2 | 1 >> 4, was = 2 << 2 | 2 >> 4;
    const bool known = ours == was;
    if (known) std::printf("KNOWN difference: the master brightness, darker by 1: melonDS %02X, we %02X\n", theirs, ours);
    else { ++ran; ++bad; std::printf("FAILED: the master brightness, darker by 1: %02X, no longer the known %02X (melonDS: %02X)\n", ours, was, theirs); }
    // a reset takes the texture memory away: no renderer may go by its copy of the old one
    const uint64_t serial = gx_job().serial + (uint64_t)off, textures = gx_job().tex_serial + (uint64_t)off;
    gx_reset();
    ++ran;
    if (gx_job().serial <= serial || gx_job().tex_serial <= textures) { ++bad; std::printf("FAILED: after a reset the job or its textures are told as the ones before\n"); }
    std::printf("composed: %d run, %d failed, %d known\n", ran, bad, known);
    std::fflush(stdout);
    std::_Exit(bad != 0);
}
