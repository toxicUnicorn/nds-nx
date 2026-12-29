// nds-nx — how evenly a run's frames came, for the log's last line (display_dk.cpp's session report). No GPU and no
// clock in here: the times are given, so that tests/display.cpp can give its own.
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include "gpu_time.h"

// Whether a picture is another one: a number of the 2D's words, two a pixel (ndskit's Gpu2dFrame). A captured pixel is the
// same one whether the host shows it from VRAM or from a picture it keeps, and whichever slot that is in.
inline uint64_t words_hash(const uint32_t* w, size_t n) {
    uint64_t h = 0x9E3779B97F4A7C15ull;
    for (size_t i = 0; i < n; i += 2) {
        uint64_t v = w[i] | (uint64_t)w[i + 1] << 32;
        if ((w[i] >> 24 & 3) == 3) v &= ~(0x3FFFFull << 32 | 3u << 24);
        h = (h ^ v) * 0x100000001B3ull;
    }
    return h;
}

// Every frame's time since the one before, for the run: 0.1 ms steps up to 200 ms, 1 ms steps up to 5 s, then one more
// (those kept as they were: their sum and the longest).
struct FrameTimes {
    static constexpr int kFine = 2000, kHist = kFine + 4800 + 1;
    uint32_t hist[kHist] = {};
    uint64_t all = 0, ns_all = 0, longest = 0, over_ns = 0, late = 0;   // (late: over two frames of the DS, 33.4 ms)

    static int step(uint64_t ns) {
        if (ns < 200000000ull) return (int)(ns / 100000);
        if (ns < 5000000000ull) return kFine + (int)((ns - 200000000ull) / 1000000);
        return kHist - 1;
    }
    double step_ms(int b) const {                     // a step's middle, in ms; the last: its frames' mean
        if (b < kFine) return (b + 0.5) / 10.0;
        if (b < kHist - 1) return 200.0 + (b - kFine) + 0.5;
        return hist[b] ? over_ns / 1e6 / hist[b] : 5000.0;
    }
    void add(uint64_t ns) {
        const int b = step(ns);
        ++hist[b];
        if (b == kHist - 1) over_ns += ns;
        late += ns > 33400000ull;
        ++all;
        ns_all += ns;
        longest = std::max(longest, ns);
    }

    struct Summary { double secs, fps, low_fps, worst_ms, p99_ms, longest_ms; };
    // of the frames so far (at least one)
    Summary summary() const {
        const double secs = ns_all / 1e9;
        // 1% low: the frame rate of the worst 1% of frame times, on average (from the slowest down)
        uint64_t want = std::max<uint64_t>(1, all / 100), got = 0;
        double worst_ms = 0;
        for (int b = kHist - 1; b >= 0 && got < want; --b) {
            uint64_t take = std::min<uint64_t>(hist[b], want - got);
            worst_ms += take * step_ms(b);
            got += take;
        }
        worst_ms /= (double)got;
        uint64_t seen = 0;
        double p99_ms = -1;
        for (int b = 0; b < kHist; ++b) {
            seen += hist[b];
            if (p99_ms < 0 && seen * 100 >= all * 99)          // (a step's top; the last: the longest)
                p99_ms = b < kFine ? (b + 1) / 10.0 : b < kHist - 1 ? 200.0 + (b - kFine) + 1 : longest / 1e6;
        }
        return {secs, all / secs, 1000.0 / worst_ms, worst_ms, p99_ms, longest / 1e6};
    }
    // the log's line; false: no frames, nothing to say
    bool report(char* out, size_t size) const {
        if (!all) return false;
        const Summary s = summary();
        std::snprintf(out, size, "session: %llu frames in %.1f s: %.2f FPS on average, 1%% low %.1f FPS (its frames %.1f ms), "
                      "99%% of frames within %.1f ms, %llu over 33.4 ms, the longest %.1f ms", (unsigned long long)all, s.secs,
                      s.fps, s.low_fps, s.worst_ms, s.p99_ms, (unsigned long long)late, s.longest_ms);
        return true;
    }
};

// Ten of the load's seconds as one, for the log: every frame of them counted (a line's other numbers are of its last
// second alone). add() a second: its frames, their rate, and a frame's times on average in it.
struct TenSeconds {
    double frames = 0, secs = 0, game = 0, wait = 0;
    void add(int n, double fps, double game_ms, double wait_ms) {
        if (n <= 0 || fps <= 0) return;
        frames += n;
        secs += n / fps;
        game += game_ms * n;
        wait += wait_ms * n;
    }
    // the end of the "speed:" line; begins anew
    void tell(char* out, size_t size) {
        if (frames > 0) std::snprintf(out, size, "; in %.0f s: %.2f FPS, game %.2f ms, GPU %.2f ms", secs, frames / secs, game / frames, wait / frames);
        else if (size) *out = 0;
        *this = {};
    }
};

// The same ten seconds, for one scene to be compared with another: how the frames' times lie, and whether what they
// depend on stayed as it was. (FrameTimes is of the whole run, in steps; here each time is kept.) The mean of its frame
// rate is over the ten seconds; the "speed:" line's first number is of its last second alone.
struct SceneWindow {
    struct Conditions {
        uint32_t cpu, gpu, mem;                       // MHz
        int scale;
        bool docked;
        int test;                                     // the GPU test chosen (menu.h)
    };
    Samples ns;
    Conditions was{};
    bool some = false, clocks = false, scale = false, dock = false, menu = false, test = false;
    void frame(uint64_t t) { ns.add(t); }
    void paused() { menu = true; }
    // once a second. A change since the last look, the one of the window before included, is this window's.
    void look(const Conditions& c) {
        if (some) {
            clocks = clocks || c.cpu != was.cpu || c.gpu != was.gpu || c.mem != was.mem;
            scale = scale || c.scale != was.scale;
            dock = dock || c.docked != was.docked;
            test = test || c.test != was.test;
        }
        was = c;
        some = true;
    }
    // the log's line, false: no frames; begins anew
    bool tell(char* out, size_t size) {
        const bool any = !ns.v.empty();
        if (any) {
            const uint64_t p95 = ns.percentile(95), p99 = ns.percentile(99);
            std::string how;
            for (auto [on, what] : {std::pair{clocks, "clocks"}, {scale, "the 3D's scale"}, {dock, "the dock"}, {menu, "the menu"}, {test, "the GPU test"}})
                if (on) how += (how.empty() ? "" : ", ") + std::string(what);
            std::snprintf(out, size, "window: %zu frames in %.2f s: %.2f FPS on average; from one to the next %.3f ms, P95 %.3f, P99 %.3f, the longest %.3f, half within %.3f; %s%s",
                          ns.v.size(), (double)ns.sum / 1e9, (double)ns.v.size() * 1e9 / (double)ns.sum, ns.mean() / 1e6, (double)p95 / 1e6,
                          (double)p99 / 1e6, (double)ns.longest() / 1e6, (double)ns.percentile(50) / 1e6, how.empty() ? "nothing changed" : "changed: ", how.c_str());
        }
        ns.clear();
        clocks = scale = dock = menu = test = false;
        return any;
    }
};

// From one frame to the next, in whatever the clock counts. After a pause (the menu) the next frame has none before it.
struct FrameClock {
    uint64_t at = 0;                                  // the frame before; 0: none
    void pause() { at = 0; }
    bool frame(uint64_t now, uint64_t& gap) {
        const bool some = at != 0;
        if (some) gap = now - at;
        at = now;
        return some;
    }
};
