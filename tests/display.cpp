// What the Switch's renderer does that needs no GPU (platform/switch/depth.h, edges.h, pace.h).
//
// edges.h: which pixels edge marking may touch. Every polygon is drawn as the renderer draws it (a
// fan, each corner carrying its distances, interpolated inside each triangle) and each pixel is held to the distance
// to all the polygon's sides, worked out for that pixel alone.
#include "../platform/switch/depth.h"
#include "../platform/switch/edges.h"
#include "../platform/switch/pace.h"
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

int main() {
    scale();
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
