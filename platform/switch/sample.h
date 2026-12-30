// nds-nx — where the game's own thread is, a thousand times a second, on the console itself (tools/build.py --sample; other
// builds have none of it). A PC has other caches and does not show what an A57 waits for.
//
// The log gets "sample: N of them" and then lines "sample PC LR COUNT ...": where in the program, and where the function it
// was in, if that calls no other, goes back to (else a call it made last). tools/samples.py says whose they are, by the
// game.elf of the same build.
#pragma once
#include <switch.h>
#include <algorithm>
#include <atomic>
#include <cstdint>
#include <cstdio>
#include "nds.h"

extern "C" __attribute__((visibility("hidden"))) char __start__;                         // (libnx's switch.ld: where the program is loaded)

struct Sampler {
#ifndef NDS_SAMPLE_LAST
#define NDS_SAMPLE_LAST 1200000                    // some twenty minutes
#endif
    static const uint32_t kMost = NDS_SAMPLE_LAST;     // the last so many only: a run may end where it is slow
    // From the thread to be looked at
    void begin() {
        at_ = new uint64_t[kMost];
        game_ = threadGetCurHandle();
        // (on the third core, before the 2D's thread there: it runs some 10 microseconds in each millisecond)
        if (R_FAILED(threadCreate(&t_, [](void* p) { ((Sampler*)p)->run(); }, this, nullptr, 0x4000, 0x2B, 2))) return;
        on_ = R_SUCCEEDED(threadStart(&t_));
        if (!on_) threadClose(&t_);
    }
    void end() {
        if (!on_) return;
        stop_ = true;
        threadWaitForExit(&t_);
        threadClose(&t_);
        n_ = std::min(n_, kMost);
        std::sort(at_, at_ + n_);
        nds_note("sample: %u of them, %u elsewhere (%llx, the program at %llx), %u not taken", n_, elsewhere_, (unsigned long long)odd_, (unsigned long long)&__start__, failed_);
        int on_line = 0;
        for (uint32_t i = 0, j; i < n_; i = j) {
            for (j = i; j < n_ && at_[j] == at_[i];) ++j;
            std::fprintf(stderr, "%s%x %x %u", on_line ? " " : "sample ", (uint32_t)(at_[i] >> 32), (uint32_t)at_[i], j - i);
            if (++on_line == 16) std::fputc('\n', stderr), on_line = 0;
        }
        if (on_line) std::fputc('\n', stderr);
    }

private:
    void run() {
        static ThreadContext c;
        while (!stop_) {
            svcSleepThread(1000000);
            if (R_FAILED(svcSetThreadActivity(game_, ThreadActivity_Paused))) { ++failed_; continue; }
            const bool ok = R_SUCCEEDED(svcGetThreadContext3(&c, game_));
            svcSetThreadActivity(game_, ThreadActivity_Runnable);
            const uint64_t a = c.pc.x - (uint64_t)&__start__;
            if (!ok) ++failed_;
            else if (a >= 1u << 30) { if (!elsewhere_++) odd_ = c.pc.x; }
            else at_[n_++ % kMost] = a << 32 | (uint32_t)std::min<uint64_t>(c.lr - (uint64_t)&__start__, 0xFFFFFFFFu);
        }
    }
    Thread t_{};
    Handle game_ = 0;
    uint64_t* at_ = nullptr;
    uint64_t odd_ = 0;
    uint32_t n_ = 0, elsewhere_ = 0, failed_ = 0;
    std::atomic<bool> stop_{false};
    bool on_ = false;
};
