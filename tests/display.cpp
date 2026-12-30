// What the Switch's renderer does that needs no GPU (platform/switch/depth.h, edges.h, pace.h, frames.h, gpu_time.h).
//
// edges.h: which pixels edge marking may touch. Every polygon is drawn as the renderer draws it (a
// fan, each corner carrying its distances, interpolated inside each triangle) and each pixel is held to the distance
// to all the polygon's sides, worked out for that pixel alone.
#include "../platform/switch/depth.h"
#include "../platform/switch/edges.h"
#include "../platform/switch/frames.h"
#include "../platform/switch/gpu_fault.h"
#include "../platform/switch/gpu_time.h"
#include "../platform/switch/pace.h"
#include "../ndskit/runtime/render3d.h"
#include "../platform/switch/texels.h"
#include <cstdio>
#include <random>
#include <string>
#include <vector>

static int bad, ran, skipped;
static void check(bool ok, const char* what) { ++ran; if (!ok) { std::printf("FAILED: %s\n", what); ++bad; } }
static void same(int got, int want, const std::string& what) {
    ++ran;
    if (got != want) { std::printf("FAILED: %s: %d, not %d\n", what.c_str(), got, want); ++bad; }
}
// What we draw otherwise than the DS, and know of (depth.h): no pass, and no failure either. Once the two agree it
// fails: this line and depth.h's are then out of date.
static void known(const char* what, const char* ds, const char* ours) {
    if (std::string(ds) != ours) { ++skipped; std::printf("KNOWN difference: %s: the DS %s, we %s\n", what, ds, ours); return; }
    ++ran;
    ++bad;
    std::printf("FAILED: %s: both %s now, it is no known difference any more\n", what, ds);
}

struct Seen { int inside = 0, marked = 0, wrong = 0, diagonal = 0; };

template <class Sides>
static Seen draw(const std::vector<float>& x, const std::vector<float>& y, float step, Sides sides) {
    const int n = (int)x.size();
    Seen s;
    for (float py = step / 2; py < 192; py += step)
        for (float px = step / 2; px < 256; px += step)
            for (int i = 1; i + 1 < n; ++i) {
                const float ax = x[0], ay = y[0], bx = x[i], by = y[i], cx = x[i + 1], cy = y[i + 1];
                const float den = (bx - ax) * (cy - ay) - (cx - ax) * (by - ay);
                if (den == 0) continue;
                const float v = ((px - ax) * (cy - ay) - (cx - ax) * (py - ay)) / den, w = ((bx - ax) * (py - ay) - (px - ax) * (by - ay)) / den, u = 1 - v - w;
                if (u < 0 || v < 0 || w < 0) continue;
                float d[3][kEdgeSides], got = kNoSide, want = kNoSide;
                sides(x.data(), y.data(), n, i, d);
                for (int k = 0; k < kEdgeSides; ++k) got = std::min(got, u * d[0][k] + v * d[1][k] + w * d[2][k]);
                for (int a = 0; a < n; ++a) {
                    const int b = (a + 1) % n;
                    const float ex = x[b] - x[a], ey = y[b] - y[a], len = std::max(std::fabs(ex), std::fabs(ey));
                    if (len > 0) want = std::min(want, std::fabs(ex * (py - y[a]) - ey * (px - x[a])) / len);
                }
                ++s.inside;
                s.marked += got < 1;
                if (std::fabs(want - 1) > 0.01f && (got < 1) != (want < 1)) ++s.wrong;
                if (std::min(std::min(u, v), w) < 0.02f && want > 1.5f && got < 1) ++s.diagonal;
                break;
            }
    return s;
}
static Seen draw(const std::vector<float>& x, const std::vector<float>& y, float step) { return draw(x, y, step, edge_distances); }

// pace.h, "Lower it when slow". The numbers are a console's (v1.0.1's code, docked, 1020/768 MHz): a frame's waits in
// ms, as its log gives them, times the frames of that second.
static void scale() {
    struct { const char* what; int fps; double window, capture; int from; bool down; } seen[] = {
        {"a race's start, the window waits", 38, 11.1, 0, 6, true},
        {"a course's preview, only its captures wait", 38, 0, 7.2, 6, true},
        {"an opening, only its captures wait", 32, 0, 12.9, 6, true},
        {"the same a moment later", 30, 0, 14.3, 6, true},
        {"full speed with a wait", 60, 6.0, 0, 6, false},
        {"slow, but not for the GPU", 45, 0, 0, 6, false},
        {"nothing smaller to go to", 30, 20, 0, 1, false},
    };
    for (auto& s : seen) {
        ScaleWatch w;
        const int one = w.look(s.fps, s.window * s.fps, s.capture * s.fps, s.from);
        const int two = w.look(s.fps, s.window * s.fps, s.capture * s.fps, s.from);
        check(one == s.from, "a single slow second changes nothing");
        check(s.down ? two < s.from && two >= 1 : two == s.from, s.what);
    }
    // a slow second between two good ones
    ScaleWatch w;
    w.look(40, 500, 0, 6);
    w.look(60, 0, 0, 6);
    check(w.look(40, 500, 0, 6) == 6, "slow seconds count only in a row");
    // the capture's wait that a smaller picture does not shorten: one step, not all the way down
    ScaleWatch c;
    int at = 6;
    for (int s = 0; s < 20; ++s) at = c.look(40, 0, 400, at);
    check(at == 4, "no more steps down for a wait they do not shorten");
    // ... and one that it does
    ScaleWatch d;
    at = 6;
    for (int s = 0; s < 20; ++s) at = d.look(at > 2 ? 40 : 60, 0, 40.0 * at * at / 3, at);
    check(at <= 2, "as many as it takes while they help");
}

// ScaleWatch's rules at their limits, as pace.h has them now: 57 frames a second, 100 ms of waits, a fifth less wait.
// They are no aims for a game's speed. A rule changed on purpose changes its rows here in the same commit.
struct Second { int fps; double window, capture; };

// the scale after each second; what was seen is printed whole when it is not what was wanted
static void steps(const std::string& what, ScaleWatch& w, int from, const std::vector<Second>& in, const std::vector<int>& want) {
    std::vector<int> got;
    int at = from;
    for (const Second& s : in) got.push_back(at = w.look(s.fps, s.window, s.capture, at));
    ran += (int)in.size();
    if (got == want) return;
    ++bad;
    std::printf("FAILED: %s, from %d\n", what.c_str(), from);
    for (size_t i = 0; i < in.size(); ++i)
        std::printf("    second %zu: %d fps, waits %.0f and %.0f ms: %d, not %d\n", i + 1, in[i].fps, in[i].window, in[i].capture, got[i], want[i]);
}

static void pace() {
    const int before = ran;
    // two seconds alike: nothing after the first
    const struct { int fps; double wait; int from, to; } rows[] = {
        {58, 500, 6, 6}, {57, 500, 6, 6}, {56, 99, 6, 6}, {56, 100, 6, 6}, {56, 101, 6, 5}, {30, 500, 6, 3}, {15, 500, 6, 2},
        {0, 500, 6, 1}, {45, 500, 5, 3}, {56, 500, 2, 1}, {30, 500, 1, 1},
    };
    for (auto& r : rows) {
        const std::string name = std::to_string(r.fps) + " fps, " + std::to_string((int)r.wait) + " ms";
        ScaleWatch w, c;
        steps("the window, " + name, w, r.from, {{r.fps, r.wait, 0}, {r.fps, r.wait, 0}}, {r.from, r.to});
        steps("a capture, " + name, c, r.from, {{r.fps, 0, r.wait}, {r.fps, 0, r.wait}}, {r.from, r.to});
    }
    { ScaleWatch w; steps("a good second between two slow ones", w, 6, {{30, 500, 0}, {60, 0, 0}, {30, 500, 0}}, {6, 6, 6}); }
    { ScaleWatch w; steps("slow, but not for the GPU", w, 6, {{45, 0, 0}, {45, 0, 0}}, {6, 6}); }
    const std::vector<Second> first = {{40, 0, 400}, {40, 0, 400}};
    for (double wait : {321.0, 320.0}) {                // (four fifths of 400: not yet less)
        ScaleWatch w;
        steps("a capture's wait, the first step", w, 6, first, {6, 4});
        steps("... which did not shorten it by a fifth", w, 4, {{40, 0, wait}, {40, 0, wait}}, {4, 4});
        w.reset();
        steps("... and after a reset", w, 4, first, {4, 2});
    }
    { ScaleWatch w; steps("a capture's wait that a step does shorten", w, 6, {{40, 0, 400}, {40, 0, 400}, {40, 0, 319}, {40, 0, 319}}, {6, 4, 4, 2}); }
    {
        ScaleWatch w;
        steps("slow, then full speed: no way back up", w, 6, {{30, 500, 0}, {30, 500, 0}}, {6, 3});
        steps("... for ten seconds", w, 3, std::vector<Second>(10, {60, 0, 0}), std::vector<int>(10, 3));
    }
    // whatever comes: never up, never below 1, nothing at 57 or more, nothing in the first slow second after a reset,
    // and the same again for the same seconds
    const unsigned seed = 359;
    std::mt19937 rng(seed);
    for (int round = 0; round < 500; ++round) {
        std::vector<Second> in;
        const int from = 1 + (int)(rng() % 6), n = 1 + (int)(rng() % 30), reset = (int)(rng() % 30);
        for (int i = 0; i < n; ++i) in.push_back({(int)(rng() % 61), (double)(rng() % 600), (double)(rng() % 600)});
        std::vector<int> got[2];
        const char* wrong = nullptr;
        for (auto& g : got) {
            ScaleWatch w;
            int at = from;
            for (int i = 0; i < n; ++i) {
                if (i == reset) w.reset();
                const int to = w.look(in[i].fps, in[i].window, in[i].capture, at);
                if (to < 1 || to > at) wrong = "out of 1 to the scale before";
                if (in[i].fps >= 57 && to != at) wrong = "changed at full speed";
                if ((i == 0 || i == reset) && to != at) wrong = "changed in the first second";
                g.push_back(at = to);
                ++ran;
            }
        }
        if (got[0] != got[1]) wrong = "not the same the second time";
        if (!wrong) continue;
        ++bad;
        std::printf("FAILED: seconds at random, %s (seed %u, sequence %d, from %d, reset before second %d)\n", wrong, seed, round, from, reset + 1);
        for (int i = 0; i < n; ++i) std::printf("    second %d: %d fps, waits %.0f and %.0f ms: %d\n", i + 1, in[i].fps, in[i].window, in[i].capture, got[0][i]);
    }
    std::printf("the 3D's resolution: %d seconds\n", ran - before);
}

// frames.h: a run's frame times, given here in ns. 33.4 ms is where its count of late frames starts, no aim for a game.
static FrameTimes times(const std::vector<uint64_t>& ns) {
    FrameTimes t;
    for (uint64_t v : ns) t.add(v);
    return t;
}
static std::string line(const FrameTimes& t) {
    char out[512] = "";
    return t.report(out, sizeof out) ? out : "nothing";
}
static void says(const FrameTimes& t, const char* want, const char* what) {
    ++ran;
    if (const std::string got = line(t); got != want) { ++bad; std::printf("FAILED: %s:\n    %s\nnot %s\n", what, got.c_str(), want); }
}

// Ten seconds as one: nine at 40 frames, the last at 60 (which alone would say 60 FPS).
static void ten_seconds() {
    TenSeconds t;
    auto told = [&](const char* want, const char* what) {
        char out[96] = "x";
        t.tell(out, sizeof out);
        ++ran;
        if (std::string(out) != want) { ++bad; std::printf("FAILED: %s: %s, not %s\n", what, out, want); }
    };
    told("", "no second yet");
    for (int i = 0; i < 9; ++i) t.add(40, 40.0, 9.0, 1.0);
    t.add(60, 60.0, 3.0, 0.0);
    told("; in 10 s: 42.00 FPS, game 8.14 ms, GPU 0.86 ms", "ten seconds, every frame counted");
    t.add(30, 30.0, 20.0, 5.0);
    t.add(0, 0.0, 1.0, 1.0);
    told("; in 1 s: 30.00 FPS, game 20.00 ms, GPU 5.00 ms", "begun anew, a second of no frames left out");
}

static void intervals() {
    ten_seconds();
    std::vector<uint64_t> even(100, 16700000), jump = even, uneven;
    jump[40] = 50000000;
    for (int i = 0; i < 50; ++i) { uneven.push_back(8300000); uneven.push_back(25100000); }
    // (1% low: the worst frame of a hundred, taken as its step's middle: 16.75, 50.05 and 25.15 ms)
    const FrameTimes e = times(even), j = times(jump), u = times(uneven);
    says(e, "session: 100 frames in 1.7 s: 59.88 FPS on average, 1% low 59.7 FPS (its frames 16.8 ms), "
            "99% of frames within 16.8 ms, 0 over 33.4 ms, the longest 16.7 ms", "an even pace");
    says(j, "session: 100 frames in 1.7 s: 58.71 FPS on average, 1% low 20.0 FPS (its frames 50.0 ms), "
            "99% of frames within 16.8 ms, 1 over 33.4 ms, the longest 50.0 ms", "one long frame");
    says(u, "session: 100 frames in 1.7 s: 59.88 FPS on average, 1% low 39.8 FPS (its frames 25.1 ms), "
            "99% of frames within 25.2 ms, 0 over 33.4 ms, the longest 25.1 ms", "short and long in turn");
    // the average alone cannot tell the even pace from the uneven one: what is looked at has to be more than that
    const FrameTimes::Summary a = e.summary(), b = u.summary();
    check(a.fps == b.fps && a.secs == b.secs, "even and uneven: one average");
    check(a.low_fps > b.low_fps + 15 && a.p99_ms + 8 < b.p99_ms, "even and uneven: another 1% low and 99%");
    // the limits
    for (auto [ns, late] : {std::pair<uint64_t, int>{33399999, 0}, {33400000, 0}, {33400001, 1}})
        same((int)times({ns}).late, late, "late, " + std::to_string(ns) + " ns");
    for (auto [ns, step] : {std::pair<uint64_t, int>{0, 0}, {99999, 0}, {100000, 1}, {199999999, 1999}, {200000000, 2000}, {200999999, 2000},
                            {201000000, 2001}, {4999999999, 6799}, {5000000000, 6800}, {7000000000, 6800}}) {
        const FrameTimes t = times({ns});
        same(FrameTimes::step(ns), step, "the step of " + std::to_string(ns) + " ns");
        same((int)t.hist[step], 1, "... counted there");
    }
    const FrameTimes slow = times({5000000000, 7000000000});
    check(slow.step_ms(6800) == 6000 && slow.longest == 7000000000, "the last step: its frames' mean, 6 s, and the longest, 7 s");
    says(slow, "session: 2 frames in 12.0 s: 0.17 FPS on average, 1% low 0.2 FPS (its frames 6000.0 ms), "
               "99% of frames within 7000.0 ms, 2 over 33.4 ms, the longest 7000.0 ms", "two very long frames");
    // none, and one
    says(FrameTimes{}, "nothing", "no frames, no line");
    says(times({300200000}), "session: 1 frames in 0.3 s: 3.33 FPS on average, 1% low 3.3 FPS (its frames 300.5 ms), "
                             "99% of frames within 301.0 ms, 1 over 33.4 ms, the longest 300.2 ms", "one frame");
    // The order is not kept: all the long frames together or one by one read the same. What says how evenly the
    // pictures come is a list of the times (tests/scenes.py, pace).
    std::vector<uint64_t> sorted = uneven;
    std::sort(sorted.begin(), sorted.end());
    const FrameTimes s = times(sorted);
    check(std::equal(s.hist, s.hist + FrameTimes::kHist, u.hist) && line(s) == line(u), "the same times in another order: the same line");
    // the menu's time is no frame's
    FrameClock c;
    uint64_t gap = 0;
    check(!c.frame(1000, gap), "the first frame has none before it");
    check(c.frame(17700, gap) && gap == 16700, "from a frame to the next");
    c.pause();
    check(!c.frame(9000000, gap), "none across the menu");
    check(c.frame(9016700, gap) && gap == 16700, "and on after it");
}

// Ten seconds of one scene: every frame's time, and whether anything changed meanwhile.
static void windows() {
    SceneWindow w;
    auto told = [&](const std::string& want, const char* what) {
        char out[384] = "nothing";
        w.tell(out, sizeof out);
        ++ran;
        if (out != want) { ++bad; std::printf("FAILED: %s:\n    %s\nnot %s\n", what, out, want.c_str()); }
    };
    const SceneWindow::Conditions stock{1020, 307, 1331, 5, false, 0};
    auto frames = [&] { for (int i = 0; i < 100; ++i) w.frame(i == 40 ? 20000000 : i == 7 ? 40000000 : 16000000); };
    // 98 of 16 ms, one of 20, one of 40: by hand, 1628 ms in all; the 95th of them 16 ms, the 99th 20 ms
    const std::string numbers = "window: 100 frames in 1.63 s: 61.43 FPS on average; from one to the next 16.280 ms, P95 16.000, P99 20.000, the longest 40.000, half within 16.000; ";
    told("nothing", "no frames, no line");
    frames();
    w.look(stock);
    w.look(stock);
    told(numbers + "nothing changed", "the first window");
    frames();
    SceneWindow::Conditions c = stock;
    c.gpu = 768;
    w.look(c);
    told(numbers + "changed: clocks", "other clocks than at the end of the window before");
    frames();
    w.look(c);
    told(numbers + "nothing changed", "the new clocks all along");
    frames();
    w.look(stock);
    w.look(c);
    told(numbers + "changed: clocks", "changed and changed back");
    frames();
    c.scale = 4; c.docked = true; c.test = 1;
    w.look(c);
    w.paused();
    told(numbers + "changed: the 3D's scale, the dock, the menu, the GPU test", "all the others");
    Samples s;
    for (uint64_t i = 1; i <= 200; ++i) s.add(201 - i);
    check(s.percentile(95) == 190 && s.percentile(99) == 198 && s.percentile(100) == 200 && s.percentile(0) == 1, "1 to 200: the percentiles");
    Samples one;
    one.add(7);
    check(one.percentile(95) == 7 && one.percentile(99) == 7 && Samples{}.percentile(95) == 0, "one number, and none");
}

// The GPU's times: made up here, in its ticks (384 of them are 625 ns).
static uint64_t us(uint64_t n) { return n * 1000 * 384 / 625; }
static GpuList list_of(std::initializer_list<GpuPass> passes, bool capture, int scale, uint64_t frame) {
    GpuList L;
    L.on = true; L.capture = capture; L.drew = true; L.scale = scale; L.frame = frame;
    for (GpuPass p : passes) L.pass[L.n++] = p;
    return L;
}
static void gpu_times() {
    auto lines = [](const std::vector<std::string>& v) { std::string t; for (auto& s : v) t += s + "\n"; return t; };
    auto told = [&](const std::string& got, const std::string& want, const char* what) {
        ++ran;
        if (got != want) { ++bad; std::printf("FAILED: %s:\n%s\nnot\n%s\n", what, got.c_str(), want.c_str()); }
    };
    GpuWindow w;
    told(lines(w.tell(0)), "", "nothing measured, nothing told");
    // two pictures at 2x (196608 pixels), the first with 3 ms for the screen's image, the second with fog; a capture
    const uint64_t px = 256 * 192 * 4;
    GpuMark a[GpuList::kMarks] = {{0, us(1000)}, {0, us(9000)}, {0, us(9200)}, {0, us(12200)}, {0, us(13000)}, {}, {}, {5, 1}, {5 + px, 1}, {9, 1}, {9 + px / 2, 1}};
    GpuMark b[GpuList::kMarks] = {{0, us(20000)}, {0, us(30000)}, {0, us(31000)}, {0, us(31200)}, {0, us(32000)}, {}, {}, {0, 1}, {3 * px, 1}, {0, 1}, {px, 1}};
    GpuMark c[GpuList::kMarks] = {{0, us(32000)}, {0, us(33000)}, {0, us(33100)}, {}, {}, {}, {}, {0, 1}, {0, 1}, {0, 1}, {0, 1}};
    const GpuList A = list_of({PASS_3D, PASS_2D, PASS_WAIT, PASS_SCREEN}, false, 2, 100), B = list_of({PASS_3D, PASS_FOG, PASS_2D, PASS_SCREEN}, false, 2, 101),
                  C = list_of({PASS_1X, PASS_COPY}, true, 1, 102);
    check(w.list(A, a) && w.list(B, b) && w.list(C, c), "three whole lists");
    // lists that are not whole: a pass with no time, an earlier time after a later one, no start, never sent
    GpuMark gap[GpuList::kMarks], back[GpuList::kMarks], none[GpuList::kMarks] = {};
    std::copy(a, a + GpuList::kMarks, gap);
    std::copy(a, a + GpuList::kMarks, back);
    gap[2].at = 0;
    back[3].at = us(9100);
    GpuList off = A;
    off.on = false;
    check(!w.list(A, gap) && !w.list(A, back) && !w.list(A, none) && !w.list(off, a), "a missing mark, one out of order, none, and a list with none asked for");
    const Span wait{gpu_ns(us(25000)), gpu_ns(us(33600))};
    const CaptureWait s = split_wait(wait, gpu_ns(c[0].at), gpu_ns(c[1].at), gpu_ns(c[2].at), {{gpu_ns(a[0].at), gpu_ns(a[4].at)}, {gpu_ns(b[0].at), gpu_ns(b[4].at)}});
    w.wait(wait, &s);
    w.wait({0, 9000000}, nullptr);                  // (one that cannot be split: counted, in no mean)
    ++w.same;
    told(lines(w.tell(2)),
         "gpu, 2 pictures: 11.050 ms a frame with the captures; a picture 10.500 ms on average, P95 12.000, P99 12.000; the slowest 12.000 (at VBlank 101: 3D 10.000, fog and edges 1.000, 2D up 0.200, screens 0.800)\n"
         "gpu passes, ms: 3D 9.000 (P95 10.000, 2 times); fog and edges 1.000 (P95 1.000, 1 times); 2D up 0.200 (P95 0.200, 2 times); screens 0.800 (P95 0.800, 2 times); "
         "1x 3D 1.000 (P95 1.000, 1 times); 1x fog and edges none; 1x copied 0.100 (P95 0.100, 1 times); captured kept none; waited for the screen 3.000 (P95 3.000, 1 times); 3 lists not whole, left out\n"
         "gpu fragments, pictures: 2.000 layers shaded, 0.750 passed (786432 and 294912 of 393216 pixels)\n"
         "gpu fragments, captures: no data for 1\n"
         "gpu captures: 2 waited for, 0 of a clear plane alone, 1 the same picture again; a wait 8.600 ms: the pictures before it 7.000, else before it 0.000, its 1x 3D 1.000, its copy 0.100, after 0.500; 1 not split\n",
         "two pictures and a capture");
    told(lines(w.tell(2)), "", "and begun anew");
    // ten seconds that end while two lists are still out: theirs, told when both are looked at, and none in the next
    GpuWindows ws;
    GpuList early = A, late1 = A, late2 = B, next = B, stray = A;
    early.window = late1.window = late2.window = ws.number;
    ws.list(early, a);
    ws.close(3);
    check(ws.wants(late1) && ws.wants(late2), "they wait for their own");
    next.window = ws.number;
    check(ws.settle(true).empty(), "not while a list of theirs is out");
    ws.list(next, b);
    ws.list(late1, a);
    ws.list(late2, b);
    const auto first = ws.settle(false);
    check(!first.empty() && first[0].rfind("gpu, 3 pictures: 10.000 ms a frame", 0) == 0, "all three of the first window, over its three frames");
    check(ws.settle(false).empty(), "told once");
    ws.close(1);
    const auto second = ws.settle(false);
    check(!second.empty() && second[0].rfind("gpu, 1 pictures: 12.000 ms a frame", 0) == 0, "the next one's own list alone");
    stray.window = ws.number;
    ws.reset();
    ws.list(stray, a);
    ws.close(1);
    check(!ws.wants(stray), "a list made before a new beginning keeps nobody waiting");
    check(ws.settle(false).empty(), "begun anew: a list made before is nobody's");
    // one window never told before the next one ends: left out, not told as the next
    GpuList mine = A;
    mine.window = ws.number;
    ws.list(mine, a);
    ws.close(1);
    ws.close(1);
    check(ws.settle(false).empty(), "a window never told is not taken for the next");
    check(ws.spans.size() <= 4, "the last pictures' times alone are kept");
    // the parts add up to the wait wherever it begins and ends; what the GPU did not do before it is told apart
    std::mt19937 rng(1);
    auto r = [&](uint64_t n) { return (uint64_t)rng() % n; };
    for (int k = 0; k < 2000; ++k) {
        std::vector<Span> before;
        uint64_t t = 1000;
        for (int i = 0; i < 3; ++i) { const uint64_t from = t + r(50), to = from + r(100); before.push_back({from, to}); t = to; }
        const uint64_t start = t + r(50), drawn = start + r(50), copied = drawn + r(20), from = 950 + r(600);
        const Span span{from, from + r(700)};
        const CaptureWait x = split_wait(span, start, drawn, copied, before);
        if (x.pictures + x.other + x.small + x.copy + x.after != span.b - span.a) { check(false, ("a wait's parts add up, case " + std::to_string(k)).c_str()); break; }
    }
    check(true, "a wait's parts add up, 2000 cases");
    const CaptureWait idle = split_wait({100, 500}, 300, 350, 360, {{0, 180}});
    check(idle.pictures == 80 && idle.other == 120 && idle.small == 50 && idle.copy == 10 && idle.after == 140, "the picture before, then the GPU waiting");
    const CaptureWait late = split_wait({400, 410}, 300, 350, 360, {{0, 180}});
    check(late.after == 10 && !late.pictures && !late.other && !late.small && !late.copy, "all done before it was waited for");
}

// capture_words against the formula written out, for every value of a byte in each place
static void words() {
    std::vector<uint8_t> px(256 * 192 * 4);
    std::mt19937 rng(2);
    for (uint8_t& b : px) b = (uint8_t)rng();
    for (int v = 0; v < 256; ++v) for (int k = 0; k < 4; ++k) px[(size_t)(v * 4 + k)] = (uint8_t)v;
    std::vector<uint32_t> out(256 * 192);
    capture_words(px.data(), out.data());
    bool same = true;
    auto u6 = [](uint8_t v) { return (uint32_t)((v * 63 + 127) / 255); };
    for (int y = 0; y < 192; ++y)
        for (int x = 0; x < 256; ++x) {
            const uint8_t* q = &px[((size_t)(191 - y) * 256 + x) * 4];
            same = same && out[y * 256 + x] == (u6(q[0]) | u6(q[1]) << 6 | u6(q[2]) << 12 | (uint32_t)((q[3] * 31 + 127) / 255) << 18);
        }
    check(same, "a capture's words");
}

// depth.h: a decal (a shadow) on the ground, in one plane with it, both as the GPU interpolates them. Where the decal is,
// the test must pass at every pixel; without the DS's room it fails at many.
static void decals() {
    std::mt19937 rng(3);
    std::uniform_real_distribution<float> at(-1, 1);
    struct P { float x, y, z, w; };                 // the picture's x and y, the depth 0-1, W as an integer
    int seen = 0, before = 0, after = 0, near = 0;
    for (int round = 0; round < 400; ++round) {
        // a camera over a flat ground (y = -h), looking down a little; coordinates rounded as the DS's 20.12 are
        const float h = 6 + 3 * at(rng), tilt = 0.6f + 0.3f * at(rng), sn = std::sin(tilt), cs = std::cos(tilt), cx = at(rng), cz = 14 + 3 * at(rng);
        auto corner = [&](float x, float z) {
            const float ey = -h * cs + z * sn, ez = h * sn + z * cs;        // (the eye's y and depth)
            const float cw = std::round(ez * 4096), cc = std::round((ez * 1.0066f - 1.0f) * 4096);
            const float X = std::round(x * 1.5f * 4096), Y = std::round(ey * 2.0f * 4096);
            return P{(X / cw + 1) * 128, (1 - Y / cw) * 96, cc / cw * 0.5f + 0.5f, cw};
        };
        const P g[3] = {corner(-9, 4), corner(0, 34), corner(9, 4)};
        const P q[3] = {corner(cx - 0.6f, cz - 0.6f), corner(cx, cz + 0.6f), corner(cx + 0.6f, cz - 0.6f)};
        auto depth = [](const P (&t)[3], float px, float py, float& z, float& w) {
            const float den = (t[1].x - t[0].x) * (t[2].y - t[0].y) - (t[2].x - t[0].x) * (t[1].y - t[0].y);
            const float b = ((px - t[0].x) * (t[2].y - t[0].y) - (t[2].x - t[0].x) * (py - t[0].y)) / den;
            const float c = ((t[1].x - t[0].x) * (py - t[0].y) - (px - t[0].x) * (t[1].y - t[0].y)) / den, a = 1 - b - c;
            z = a * t[0].z + b * t[1].z + c * t[2].z;                       // (linear over the picture)
            w = 1 / (a / t[0].w + b / t[1].w + c / t[2].w);
            return a >= 0 && b >= 0 && c >= 0;
        };
        P e[3] = {q[0], q[1], q[2]};
        for (P& v : e) equal_depth(v.z, v.w);
        for (float py = 0.5f; py < 192; py += 1)
            for (float px = 0.5f; px < 256; px += 1) {
                float z, w, gz, gw, ez, ew;
                if (!depth(q, px, py, z, w) || !depth(g, px, py, gz, gw)) continue;
                depth(e, px, py, ez, ew);
                ++seen;
                before += z > gz || w > gw;
                after += ez > gz || ew > gw;
                near += ew < gw - 2 * kEqualW || ez < gz - 2 * kEqualZ;      // no nearer than the room and its rounding
            }
    }
    std::printf("decals: %d pixels, %d lost by an exact test, %d with the DS's room\n", seen, before, after);
    check(seen > 1000 && before > seen / 10, "an exact test loses a decal's pixels");
    check(after == 0, "a decal on the ground is drawn whole");
    check(near == 0, "it comes no nearer than the DS allows");
    // the near plane: a corner on it, or nearer to it than the room, stays on it, in either kind of frame
    for (float z0 : {0.0f, kEqualZ / 2, kEqualZ, 0.5f, 1.0f})
        for (float w0 : {1.0f, 100.0f, kEqualW, 4096.0f, 16777215.0f}) {
            float z = z0, w = w0;
            equal_depth(z, w);
            check(z >= 0 && z <= z0 && z0 - z <= kEqualZ && w >= 0 && w <= w0 && w0 - w <= kEqualW, "a corner by the near plane");
            check((z * 2 - 1) * w0 >= -w0, "it is not cut by the near plane");      // (render_vsh.glsl's position)
        }
    float z = 0, w = 0;
    equal_depth(z, w);
    check(z == 0 && w == 0, "a depth of 0 stays 0");
}

// A pixel as the Switch's renderer draws it (display_dk.cpp): the test "less", or "less or equal" for an "equal"
// polygon brought nearer by equal_depth; what passes leaves its colour and its depth. Depth is Z (0-1) or W.
struct Pixel {
    bool w;
    float depth;
    const char* colour;
    void draw(const char* c, float d, bool equal) {
        float z = w ? 0.5f : d, ww = w ? d : 4096.0f;
        if (equal) equal_depth(z, ww);
        const float at = w ? ww : z;
        if (equal ? at > depth : at >= depth) return;
        depth = at;
        colour = c;
    }
};

// The room's limits (melonDS's DepthTest_Equal_Z and _W: 0x200 of 24 bits, 0xFF of W, both still equal)
static void room() {
    const float step = 1 / 16777216.0f;                 // (exact in a float at 0.5)
    const struct { bool w; float at, behind; bool seen; } rows[] = {
        {false, 0.5f, 0, true}, {false, 0.5f, 0x1FF * step, true}, {false, 0.5f, 0x200 * step, true}, {false, 0.5f, 0x201 * step, false},
        {true, 4096, 0, true}, {true, 4096, 254, true}, {true, 4096, 255, true}, {true, 4096, 256, false},
    };
    for (auto& r : rows) {
        Pixel p{r.w, r.at, "ground"};
        p.draw("decal", r.at + r.behind, true);
        same(p.colour[0] == 'd', r.seen, std::string("an equal polygon, by ") + (r.w ? "W" : "Z") + ", behind by " + std::to_string((int)(r.w ? r.behind : r.behind / step)));
        Pixel q{r.w, r.at, "ground"};
        q.draw("other", r.at + r.behind, false);
        same(q.colour[0] == 'o', false, "one that is not \"equal\", at the same depth or behind");
    }
    // The two differences depth.h names, in Z and in W. The DS's side of each is what melonDS draws of these scenes
    // (tests/scenes.py, "nearer than its room" and "what comes after").
    for (bool w : {false, true}) {
        const float at = w ? 4096.0f : 0.5f, one = w ? 255.0f : 0x200 * step;
        Pixel p{w, at, "ground"};
        p.draw("decal", at - 2 * one, true);
        known(w ? "an equal polygon nearer than its room, by W" : "an equal polygon nearer than its room, by Z", "keeps the ground", p.colour[0] == 'd' ? "draw the polygon" : "keeps the ground");
        Pixel q{w, at, "ground"};
        q.draw("decal", at, true);
        q.draw("other", at - (w ? 100 : one), false);
        known(w ? "what comes after an equal polygon, nearer by less than the room, by W" : "what comes after an equal polygon, nearer by the room, by Z", "draws it",
              q.colour[0] == 'o' ? "draws it" : "hide it");
    }
}

// Sides on the picture's border, both ways round, and one of no length.
static void borders() {
    const float at[][4] = {{0, 40, 16, 56}, {240, 40, 256, 56}, {100, 0, 116, 16}, {100, 176, 116, 192}, {0, 0, 256, 192}};
    for (auto& r : at) {
        const int w = (int)(r[2] - r[0]), h = (int)(r[3] - r[1]);
        for (bool back : {false, true}) {
            std::vector<float> x = {r[0], r[2], r[2], r[0]}, y = {r[1], r[1], r[3], r[3]};
            if (back) { std::reverse(x.begin(), x.end()); std::reverse(y.begin(), y.end()); }
            const Seen s = draw(x, y, 1);
            const std::string name = "a rectangle at " + std::to_string((int)r[0]) + ", " + std::to_string((int)r[1]) + (back ? ", back" : "");
            same(s.inside, w * h, name + ": drawn whole");
            same(s.marked, 2 * (w + h) - 4, name + ": its outer pixels");
            same(s.wrong + s.diagonal, 0, name + ": pixel by pixel");
        }
    }
    std::vector<float> tx = {128, 220, 30}, ty = {10, 180, 150}, dx, dy;
    for (int i = 0; i < 10; ++i) { dx.push_back(128 + 90 * std::cos(0.62831853f * (float)i + 0.1f)); dy.push_back(96 + 90 * std::sin(0.62831853f * (float)i + 0.1f)); }
    for (bool back : {false, true}) {
        for (auto [x, y, name] : {std::tuple{&tx, &ty, "a triangle"}, {&dx, &dy, "ten corners"}}) {
            const Seen s = draw(*x, *y, 0.5f);
            check(s.marked > 0 && s.marked < s.inside / 4, name);
            same(s.wrong + s.diagonal, 0, std::string(name) + (back ? ", back" : "") + ": its own sides alone");
        }
        for (auto* v : {&tx, &ty, &dx, &dy}) std::reverse(v->begin(), v->end());
    }
    // would a diagonal marked be seen? The fan's own (corners i and 0), in place of one of the sides
    const Seen wrong = draw(dx, dy, 0.5f, [](const float* px, const float* py, int n, int i, float (&d)[3][kEdgeSides]) {
        edge_distances(px, py, n, i, d);
        if (i > 1) d[0][3] = d[1][3] = 0, d[2][3] = 1000;
    });
    check(wrong.diagonal > 0 && wrong.wrong > 0, "a diagonal taken for a side is seen");
    // two corners in one place, each in turn
    for (int twice = 0; twice < 4; ++twice) {
        std::vector<float> x = {40, 90, 90, 40}, y = {30, 30, 80, 80};
        x.insert(x.begin() + twice, x[(size_t)twice]);
        y.insert(y.begin() + twice, y[(size_t)twice]);
        bool finite = true;
        for (int i = 1; i + 1 < 5; ++i) {
            float d[3][kEdgeSides];
            edge_distances(x.data(), y.data(), 5, i, d);
            for (auto& c : d) for (float v : c) finite = finite && std::isfinite(v);
        }
        check(finite, "a side of no length: its distances are numbers");
        const Seen s = draw(x, y, 1);
        same(s.inside == 2500 && s.marked == 196 && !s.wrong, true, "a side of no length: the square is as it was");
    }
}

// a new picture is counted by its 2D words: another colour, blend or brightness is one, where a captured pixel is kept is not
static void picture_hash() {
    const uint32_t c = 0x12345, bright = 1u << 24 | 8u << 26;
    auto h = [](uint32_t a, uint32_t b) { const uint32_t w[4] = {7, 0, a, b}; return words_hash(w, 4); };
    const uint64_t plain = h(c, bright);
    check(h(c | 3u << 24, bright | 5 | 9 << 8) == plain && h(c | 3u << 24, bright | 1u << 16 | 1u << 17) == plain, "a captured pixel, kept or from VRAM: the same picture");
    check(h(c + 1, bright) != plain && h((c + 1) | 3u << 24, bright) != plain && h(c | 3u << 24, 0) != plain, "another colour or brightness: another");
    check(h(c | 1u << 24, bright) != plain && h(c | 2u << 24, bright | 5) != h(c | 2u << 24, bright | 6), "the 3D over it, another blend: another");
}

// depth.h: 1 / w in the depth buffer, and w back for the fog; the GPU's division may be off by a step or two of a float
static void w_depths() {
    auto near = [](float d, int by) { for (; by > 0; --by) d = std::nextafter(d, 2.0f); for (; by < 0; ++by) d = std::nextafter(d, 0.0f); return d; };
    int bad = 0, order = 0;
    for (uint32_t w = 1; w <= 1u << 21; ++w)
        for (int by : {-1, 0, 1}) bad += w_back(near(w_depth((float)w), by)) != w;
    check(bad == 0, "every whole w up to 2^21 comes back");
    bad = 0;
    for (uint32_t k = 0; k < 0x8000; ++k)
        for (int by : {-1, 0, 1}) bad += w_back(near(clear_depth(k * 512.0 + 511.0, true), by)) != k * 512 + 511;
    check(bad == 0, "every clear depth comes back");
    for (uint32_t w = 1; w < 0xFFFFF0; w += 1 + w / 5000) order += !(w_depth((float)w) > w_depth((float)(w + 1 + (w >> 22))));
    check(order == 0, "the nearer, the greater: by 1 up to 2^22, by a few to the end");
}

// what the log says when the console stops the GPU
static void gpu_faults() {
    auto told = [](const std::string& got, const std::string& want) {
        ++ran;
        if (got != want) { ++bad; std::printf("FAILED: a GPU fault:\n%s\nnot\n%s\n", got.c_str(), want.c_str()); }
    };
    told(fault_words({}), "the console did not say why");
    told(fault_words({true, false, 8, 0, {}}), "no details (notice 8, idle timeout)");
    told(fault_words({true, true, 99, 0, {}}), "no details (notice 99, unknown)");
    told(fault_words({true, true, 31, 1, {5, 0x12, 0x3456789A, 0, 0}}), "page fault, a read at 123456789A, info 00000005 (notice 31, memory fault)");
    told(fault_words({true, true, 13, 2, {1, 0xBEEF0D00, 0xAB, 0xCD, 0xB197}}), "a command it does not take, B197:340 = 000000CD, irq 00000001, data 000000AB BEEF (notice 13, graphics error)");
    told(fault_words({true, true, 8, 3, {}}), "a list of commands refused (notice 8, idle timeout)");
    told(fault_words({true, true, 8, 4, {}}), "timeout (notice 8, idle timeout)");
    told(fault_words({true, true, 8, 7, {1, 2, 3, 4, 5}}), "kind 7, 00000001 00000002 00000003 00000004 00000005 (notice 8, idle timeout)");
    told(left_words({}), "no picture was being drawn");
    GpuList a = list_of({PASS_3D, PASS_FOG, PASS_2D, PASS_SCREEN}, false, 5, 1901), b = list_of({PASS_1X, PASS_COPY}, true, 1, 1902);
    a.sent = 8; b.sent = 7;
    told(left_words({{a, 1}, {b, 0}}), "not done: the 3D for a capture of VBlank 1902 at 1x (no pass of it done); the picture of VBlank 1901 at 5x (its last pass done: 3D)");
    told(left_words({{a, -1}}), "not done: the picture of VBlank 1901 at 5x");
}

// texels.h: when the pass over the whole picture (fog, edge marking) may be left out: only where no pixel can tell
static void pass_after() {
    auto job = [](uint32_t disp, uint32_t clear, int density, std::initializer_list<GxPoly> polys) {
        Render3dJob J{};
        J.valid = true;
        J.disp3dcnt = (uint16_t)disp;
        J.clear_color = clear;
        J.fog_table[31] = (uint8_t)density;
        J.polys = polys;
        return seen_after(J) & 0xA0;
    };
    GxPoly plain{}, foggy{}, glass{}, smoke{}, pane{};
    GxPoly wires{};
    foggy.attr = 0x8000;
    smoke.attr = 0x8000 | 15 << 16;
    glass.attr = 1 << 16;
    pane.attr = 31 << 16;
    glass.translucent = smoke.translucent = pane.translucent = wires.translucent = true;
    const uint32_t FOG = 0x80, EDGES = 0x20, FLAG = 0x8000, IMAGE = 0x4000;
    same((int)job(FOG | EDGES, 0, 5, {plain}), EDGES, "the pass after: no fog where nothing has its flag");
    same((int)job(FOG, 0, 5, {plain, foggy}), FOG, "... one polygon with it");
    same((int)job(FOG, 0, 5, {plain, smoke}), FOG, "... a translucent one with it");
    same((int)job(FOG, FLAG, 5, {}), FOG, "... the clear plane with it");
    same((int)job(FOG | IMAGE, 0, 5, {plain}), FOG, "... a clear image, which may have it");
    same((int)job(FOG, FLAG, 0, {foggy}), 0, "... a table with no fog in it");
    same((int)job(FOG, FLAG, 0x80, {foggy}), 0, "... bit 7 of the table is no fog");
    same((int)job(EDGES, 0, 5, {glass, plain}), EDGES, "the pass after: edges of an opaque polygon");
    same((int)job(EDGES, FLAG, 5, {glass, smoke}), 0, "... none where all are translucent");
    same((int)job(EDGES, 0, 5, {glass, pane}), EDGES, "... a translucent one of alpha 31 may have opaque pixels");
    same((int)job(EDGES, 0, 5, {glass, wires}), EDGES, "... a wireframe is all edges");
    same((int)job(0, FLAG, 5, {plain, foggy}), 0, "... nothing asked for");
    Render3dJob none{};
    none.disp3dcnt = (uint16_t)(FOG | EDGES);
    none.fog_table[0] = 9;
    none.polys = {foggy};
    same((int)(seen_after(none) & 0xA0), 0, "... no picture yet: its polygons are none");
}

int main() {
    pass_after();
    w_depths();
    gpu_faults();
    picture_hash();
    scale();
    pace();
    intervals();
    windows();
    gpu_times();
    words();
    decals();
    room();
    borders();
    // a letter's square, 16x16: its border alone, whatever holes the texture has inside it; the same at 6 times the size
    for (float step : {1.0f, 1.0f / 6}) {
        Seen s = draw({14, 30, 30, 14}, {154, 154, 170, 170}, step);
        const int k = (int)std::lround(1 / step);
        check(s.inside == 256 * k * k, "the square is drawn whole");
        check(s.marked == 60 * k * k, "a square's border is its 60 outer pixels, not its inside nor its diagonal");
        check(!s.wrong && !s.diagonal, "the square's pixels, one by one");
    }
    // a long thin one: its diagonal runs close to its sides
    Seen t = draw({4, 250, 250, 4}, {20, 20, 28, 28}, 0.25f);
    check(!t.wrong && !t.diagonal && t.marked > 0, "a strip");
    // convex polygons of 3 to 10 corners, both ways round
    std::mt19937 rng(1);
    int seen = 0;
    Seen all;
    for (int round = 0; round < 160; ++round) {
        const int n = 3 + round % 8;
        std::vector<float> a(n), x(n), y(n);
        std::uniform_real_distribution<float> at(0, 6.2831853f), size(12, 90), mid(95, 160);
        for (float& v : a) v = at(rng);
        std::sort(a.begin(), a.end());
        if (round & 8) std::reverse(a.begin(), a.end());
        const float rx = size(rng), ry = size(rng), mx = mid(rng), my = 96;
        for (int i = 0; i < n; ++i) { x[i] = mx + rx * std::cos(a[i]); y[i] = my + ry * std::sin(a[i]); }
        Seen s = draw(x, y, 0.5f);
        all.inside += s.inside; all.marked += s.marked; all.wrong += s.wrong; all.diagonal += s.diagonal;
        ++seen;
    }
    std::printf("%d polygons: %d pixels, %d on a side, %d wrong, %d on a diagonal\n", seen, all.inside, all.marked, all.wrong, all.diagonal);
    // (a corner cut by two sides shorter than a pixel can bring a sixth side near: rare, and a pixel wide)
    check(all.wrong * 1000 <= all.marked, "the pixels of the polygons of 3 to 10 corners");
    check(all.diagonal == 0, "no diagonal is taken for a side");
    std::printf("cases: %d run, %d failed, %d skipped (skipped: the known differences above)\n", ran, bad, skipped);
    std::puts(bad ? "display: FAILED" : "display: all as expected");
    return bad != 0;
}
