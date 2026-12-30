// nds-nx — what the GPU's own time went to, pass by pass ("Measure the GPU" in the menu, off otherwise). The GPU writes
// the time into memory as each pass ends (deko3d's counters, display_dk.cpp); here is what is made of those times. No
// GPU and no clock in here: tests/display.cpp gives its own.
//
// Not the wait for a fence: that is the CPU's time, and has in it all the GPU had to do before. A pass's time is from
// the end of the one before it, in the same list of commands, to its own end, so the passes of a list always add up to
// the list's time. One of them is no work but a wait, for the screen to give its image back (PASS_WAIT): a picture's time is
// told without it. What a pass leaves to be written after its end counts for the next one.
#pragma once
#include <algorithm>
#include <cstdarg>
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

// What deko3d's dkCmdBufReportCounter writes: the counter, and the GPU's time then (0: not written).
struct GpuMark { uint64_t value, at; };
inline uint64_t gpu_ns(uint64_t ticks) { return ticks * 625 / 384; }    // (dkTimestampToNs)

enum GpuPass { PASS_3D, PASS_FOG, PASS_2D, PASS_SCREEN, PASS_1X, PASS_1X_FOG, PASS_COPY, PASS_KEEP, PASS_WAIT, PASS_N };
inline const char* pass_name(int p) {
    static const char* const n[PASS_N] = {"3D", "fog and edges", "2D up", "screens", "1x 3D", "1x fog and edges", "1x copied", "captured kept", "waited for the screen"};
    return n[p];
}

// One list of commands: mark 0 is its start (all before it done), mark i + 1 the end of pass[i]; then the fragments'.
struct GpuList {
    static constexpr int kPasses = 6, kShaded = 7, kPassed = 9, kMarks = 11;   // (a pair each: before the 3D, after it)
    bool on = false;                                    // it has marks
    bool capture = false;                               // the 3D at 1x, for a display capture
    bool drew = false;                                  // polygons: some fragments are wanted
    int n = 0, scale = 0;
    uint64_t frame = 0;                                 // the VBlank it was made at
    uint64_t window = 0;                                // the ten seconds it was made in (GpuWindows)
    uint64_t sent = 0;                                  // which list it is: the queue does them in this order
    GpuPass pass[kPasses] = {};
};

// Numbers, and how they lie. A percentile is one of the numbers: the least that P% of them do not go over.
struct Samples {
    std::vector<uint64_t> v;
    uint64_t sum = 0;
    void add(uint64_t x) { v.push_back(x); sum += x; }
    void clear() { v.clear(); sum = 0; }
    double mean() const { return v.empty() ? 0 : (double)sum / (double)v.size(); }
    uint64_t percentile(unsigned p) {
        if (v.empty()) return 0;
        const size_t at = std::max<size_t>((v.size() * p + 99) / 100, 1) - 1;
        std::nth_element(v.begin(), v.begin() + (long)at, v.end());
        return v[at];
    }
    uint64_t longest() const { return v.empty() ? 0 : *std::max_element(v.begin(), v.end()); }
};

struct Span { uint64_t a = 0, b = 0; };
inline uint64_t overlap(Span x, Span y) { const uint64_t a = std::max(x.a, y.a), b = std::min(x.b, y.b); return b > a ? b - a : 0; }

// What the CPU waited for while it waited for a capture: the large pictures that were before it in the queue; what else
// was before it (the GPU idle, or waiting for the display to give an image back); its own small 3D; its copy; and the rest,
// after the GPU was done. They add up to the wait.
struct CaptureWait { uint64_t pictures = 0, other = 0, small = 0, copy = 0, after = 0; };
inline CaptureWait split_wait(Span wait, uint64_t start, uint64_t drawn, uint64_t copied, const std::vector<Span>& pictures) {
    CaptureWait w;
    const Span before{wait.a, std::max(wait.a, std::min(wait.b, start))};
    for (const Span& p : pictures) w.pictures += overlap(before, p);
    w.other = before.b - before.a - w.pictures;         // (the queue does one list after another: the spans do not overlap)
    w.small = overlap(wait, {start, drawn});
    w.copy = overlap(wait, {drawn, copied});
    w.after = overlap(wait, {copied, ~0ull});
    return w;
}

// Ten seconds of lists: those made in them, whenever they are looked at.
struct GpuWindow {
    Samples pass[PASS_N], picture;                      // ns; picture: a frame's whole list, its wait for the screen left out
    uint64_t captures_ns = 0, lost = 0;                 // lost: lists with a mark missing or out of order
    uint64_t shaded[2] = {}, passed[2] = {}, pixels[2] = {}, uncounted[2] = {};    // [1]: the captures'
    uint64_t slow_ns = 0, slow_frame = 0;               // the slowest picture, and its passes (~0: none)
    uint64_t slow_pass[PASS_N] = {};
    uint64_t waits = 0, waited = 0, unsplit = 0, plain = 0, same = 0;      // waited: of the waits that were split
    CaptureWait parts;

    // a list that is done, as the GPU wrote it. False: not whole, nothing taken from it.
    bool list(const GpuList& L, const GpuMark* m) {
        if (!L.on) return false;
        bool whole = L.n > 0 && m[0].at;
        for (int i = 0; i < L.n; ++i) whole = whole && m[i + 1].at >= m[i].at;
        if (!whole) { ++lost; return false; }
        uint64_t all = gpu_ns(m[L.n].at) - gpu_ns(m[0].at);
        uint64_t each[PASS_N];
        std::fill(each, each + PASS_N, ~0ull);
        bool drawn = false;
        for (int i = 0; i < L.n; ++i) {
            each[L.pass[i]] = gpu_ns(m[i + 1].at) - gpu_ns(m[i].at);
            pass[L.pass[i]].add(each[L.pass[i]]);
            if (L.pass[i] == PASS_WAIT) all -= each[PASS_WAIT];
            drawn = drawn || L.pass[i] == PASS_3D || L.pass[i] == PASS_1X;
        }
        if (L.capture) captures_ns += all;
        else {
            picture.add(all);
            if (all >= slow_ns) { slow_ns = all; slow_frame = L.frame; std::copy(each, each + PASS_N, slow_pass); }
        }
        if (drawn) {
            const GpuMark *s = m + GpuList::kShaded, *p = m + GpuList::kPassed;
            const int k = L.capture;
            // (polygons, and not one fragment counted: the counter does not count)
            if (!s[0].at || !s[1].at || !p[0].at || !p[1].at || s[1].value < s[0].value || p[1].value < p[0].value ||
                (L.drew && s[1].value == s[0].value)) ++uncounted[k];
            else {
                shaded[k] += s[1].value - s[0].value;
                passed[k] += p[1].value - p[0].value;
                pixels[k] += 256ull * 192 * (uint64_t)(L.scale * L.scale);
            }
        }
        return true;
    }
    void wait(Span w, const CaptureWait* how) {
        ++waits;
        if (!how) { ++unsplit; return; }
        waited += w.b - w.a;
        parts.pictures += how->pictures; parts.other += how->other; parts.small += how->small;
        parts.copy += how->copy; parts.after += how->after;
    }

    // the log's lines; begins anew. frames: those shown in the window
    std::vector<std::string> tell(uint64_t frames) {
        std::vector<std::string> out;
        auto say = [](std::string& to, const char* f, auto... v) {
            char t[256];
            std::snprintf(t, sizeof t, f, v...);
            to += t;
        };
        auto ms = [](double ns) { return ns / 1e6; };
        if (!picture.v.empty() && frames) {
            std::string t;
            const uint64_t p95 = picture.percentile(95), p99 = picture.percentile(99);
            say(t, "gpu, %zu pictures: %.3f ms a frame with the captures; a picture %.3f ms on average, P95 %.3f, P99 %.3f; ", picture.v.size(),
                ms((double)(picture.sum + captures_ns) / (double)frames), ms(picture.mean()), ms((double)p95), ms((double)p99));
            say(t, "the slowest %.3f (at VBlank %llu:", ms((double)slow_ns), (unsigned long long)slow_frame);
            for (int p = PASS_3D; p <= PASS_SCREEN; ++p)
                if (slow_pass[p] == ~0ull) say(t, "%s %s none", p ? "," : "", pass_name(p));
                else say(t, "%s %s %.3f", p ? "," : "", pass_name(p), ms((double)slow_pass[p]));
            out.push_back(t + ")");
        }
        std::string t = "gpu passes, ms:";
        bool some = false;
        for (int p = 0; p < PASS_N; ++p) {
            Samples& s = pass[p];
            if (s.v.empty()) { say(t, "%s %s none", p ? ";" : "", pass_name(p)); continue; }
            some = true;
            const uint64_t p95 = s.percentile(95);
            say(t, "%s %s %.3f (P95 %.3f, %zu times)", p ? ";" : "", pass_name(p), ms(s.mean()), ms((double)p95), s.v.size());
        }
        if (lost) say(t, "; %llu lists not whole, left out", (unsigned long long)lost);
        if (some || lost) out.push_back(t);
        for (int k = 0; k < 2; ++k) {
            if (!pixels[k] && !uncounted[k]) continue;
            t = k ? "gpu fragments, captures:" : "gpu fragments, pictures:";
            if (pixels[k])
                say(t, " %.3f layers shaded, %.3f passed (%llu and %llu of %llu pixels)", (double)shaded[k] / (double)pixels[k], (double)passed[k] / (double)pixels[k],
                    (unsigned long long)shaded[k], (unsigned long long)passed[k], (unsigned long long)pixels[k]);
            if (uncounted[k]) say(t, "%s no data for %llu", pixels[k] ? ";" : "", (unsigned long long)uncounted[k]);
            out.push_back(t);
        }
        if (waits || plain || same) {
            t = "gpu captures:";
            say(t, " %llu waited for, %llu of a clear plane alone, %llu the same picture again", (unsigned long long)waits, (unsigned long long)plain, (unsigned long long)same);
            if (const uint64_t n = waits - unsplit) {
                auto each = [&](uint64_t ns) { return ms((double)ns / (double)n); };
                say(t, "; a wait %.3f ms: the pictures before it %.3f, else before it %.3f, its 1x 3D %.3f, its copy %.3f, after %.3f",
                    each(waited), each(parts.pictures), each(parts.other), each(parts.small), each(parts.copy), each(parts.after));
            }
            if (unsplit) say(t, "; %llu not split", (unsigned long long)unsplit);
            out.push_back(t);
        }
        *this = {};
        return out;
    }
};

// A list is looked at when its slot is used again, a picture or two after it was made: the ten seconds that have just
// ended wait for their last lists, and are told then. So a window's times are of the frames it counts, and no other's.
struct GpuWindows {
    GpuWindow now, before;
    uint64_t number = 1, shown = 0;                     // now's number; the frames of before
    bool waiting = false;                               // before is still to be told
    std::vector<Span> spans;                            // the last few pictures' own time

    GpuWindow* of(uint64_t n) { return n == number ? &now : waiting && n + 1 == number ? &before : nullptr; }
    void list(const GpuList& L, const GpuMark* m) {
        GpuWindow* w = L.on ? of(L.window) : nullptr;
        if (!w || !w->list(L, m) || L.capture) return;
        spans.push_back({gpu_ns(m[0].at), gpu_ns(m[L.n].at)});
        if (spans.size() > 4) spans.erase(spans.begin());
    }
    // the ten seconds are over. (Those before, if never told, are left out: told now they would be read as these.)
    void close(uint64_t frames) {
        before = std::move(now);
        now = {};
        shown = frames;
        waiting = true;
        ++number;
    }
    bool wants(const GpuList& L) const { return L.on && waiting && L.window + 1 == number; }
    // some: a list the window before wants is still out
    std::vector<std::string> settle(bool some) {
        if (!waiting || some) return {};
        waiting = false;
        return before.tell(shown);
    }
    void reset() { now = before = {}; waiting = false; number += 2; }      // (no list out there is anyone's now)
};
