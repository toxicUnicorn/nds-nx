// ndskit runtime — how much of a coroutine's stack was ever used: words of a known pattern laid through it when it is made, and
// the lowest of them that is gone. (A frame that does not write to all of its room may step over one, so they are close
// together where every thread is, in the top MiB: 256 bytes. Below that, where the memory is taken anyway, 4 KiB.)
#pragma once
#include <cstddef>
#include <cstdint>

namespace coro_depth_ {
const uint64_t kMark = 0x5AC3A55A3CC3965Aull;
const size_t kClose = 1u << 20, kNear = 256, kFar = 4096;
template <class F> void each(uint8_t* base, size_t size, F&& f) {       // from the top down, f(how deep, the word); till it says so
    for (size_t d = kNear; d + 64 < size; d += d < kClose ? kNear : kFar)
        if (f(d, (uint64_t*)(base + size - d))) return;
}
}  // namespace coro_depth_

// all: below the top MiB as well (it touches those pages)
inline void coro_depth_lay(void* base, size_t size, bool all) {
    coro_depth_::each((uint8_t*)base, size, [&](size_t d, uint64_t* w) { *w = coro_depth_::kMark; return !all && d >= coro_depth_::kClose; });
}
// The bytes used at the most, within what is laid out (its last mark gone: all of it, or more).
inline size_t coro_depth_seen(void* base, size_t size, bool all) {
    size_t most = 0;
    coro_depth_::each((uint8_t*)base, size, [&](size_t d, uint64_t* w) { if (*w != coro_depth_::kMark) most = d; return !all && d >= coro_depth_::kClose; });
    return most;
}
// Whether it was ever used as deep as `at` (a few marks looked at: one may have been stepped over).
inline bool coro_depth_past(void* base, size_t size, size_t at) {
    const size_t step = at <= coro_depth_::kClose ? coro_depth_::kNear : coro_depth_::kFar;
    at -= at % step;
    for (size_t d = at; d < at + 8 * step && d + 64 < size && (d == at || d <= coro_depth_::kClose || step == coro_depth_::kFar); d += step)
        if (*(uint64_t*)((uint8_t*)base + size - d) != coro_depth_::kMark) return true;
    return false;
}
