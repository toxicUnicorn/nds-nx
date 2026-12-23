// nds-nx — two things the renderer does that need no GPU to be checked (tests/display.cpp): when "Lower it when slow"
// takes the 3D a step down, and the 3D's words for a display capture out of what the GPU wrote.
#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>

// Looked at once a second. The frames are late because of the GPU when the game waits for it: at the start of a frame
// (window_ms, of that second), or in a display capture, which reads the 3D back and waits until the GPU is through
// with the large picture before it (capture_ms). A game that captures every frame waits only there.
struct ScaleWatch {
    int slow = 0;                                   // seconds in a row the frames came late
    double capture_before = 0;                      // the capture's wait when a step down was last taken for it
    void reset() { slow = 0; capture_before = 0; }
    // the scale to draw at from now on (the same one: no change)
    int look(int fps, double window_ms, double capture_ms, int scale) {
        if (fps >= 57) { slow = 0; return scale; }
        const bool window = window_ms > 100;
        // (where a step down did not shorten the capture's wait by a fifth, another would not either: what is waited
        // for is then the small picture itself)
        const bool capture = capture_ms > 100 && (capture_before <= 0 || capture_ms < capture_before * 0.8);
        slow = scale > 1 && (window || capture) ? slow + 1 : 0;
        if (slow < 2) return scale;
        slow = 0;
        if (!window) capture_before = capture_ms;
        // the GPU's time goes as the pixels, the scale squared: as far down as the frames last seen say, with a margin
        // (at least a step)
        const int fit = (int)(scale * std::sqrt(std::max(fps, 1) / 60.0) * 0.9);
        return std::clamp(fit, 1, scale - 1);
    }
};

// ndskit's words of the 3D (6-bit colour, 5-bit alpha) from the GPU's RGBA8 picture of 256x192, rows bottom first.
// px is memory the CPU does not cache: read a byte at a time each pixel costs four trips to it, so a row is copied
// whole first.
inline void capture_words(const uint8_t* px, uint32_t* out) {
    struct Table {
        uint8_t c6[256], a5[256];
        Table() { for (int v = 0; v < 256; ++v) { c6[v] = (uint8_t)((v * 63 + 127) / 255); a5[v] = (uint8_t)((v * 31 + 127) / 255); } }
    };
    static const Table t;
    alignas(64) uint8_t row[256 * 4];
    for (int y = 0; y < 192; ++y) {
        std::memcpy(row, px + (size_t)(191 - y) * sizeof row, sizeof row);
        for (int x = 0; x < 256; ++x) {
            const uint8_t* q = &row[x * 4];
            out[y * 256 + x] = t.c6[q[0]] | (uint32_t)t.c6[q[1]] << 6 | (uint32_t)t.c6[q[2]] << 12 | (uint32_t)t.a5[q[3]] << 18;
        }
    }
}
