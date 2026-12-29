// The decoded textures (platform/switch/decoded.h) alone, with no GPU: random textures of every format, size and place, the
// memory changing under them, more of them than there is room for. For each job:
//   - what is there is what GBATEK says of the format, texel by texel (worked out here in another way: one texel at a time);
//   - nothing that a job of the last kInFlight ones was given has been written over: the GPU may be reading it still;
//   - a texture that did not change is not made again.
// usage: decoded SEED JOBS WORDS        (tests/render.py runs it)
#include "render3d.h"
#include "../platform/switch/decoded.h"
#include <cstdio>
#include <cstdlib>
#include <deque>
#include <random>

static Render3dJob J;
static uint32_t half(const std::vector<uint8_t>& m, uint32_t at) { return m[at % m.size()] | m[(at + 1) % m.size()] << 8; }
static uint32_t want(uint32_t param, uint32_t pal, uint32_t s, uint32_t t) {
    const uint32_t fmt = param >> 26 & 7, wide = 8u << (param >> 20 & 7), addr = (param & 0xFFFF) * 8, i = t * wide + s;
    const uint32_t base = (pal & 0x1FFF) * (fmt == 2 ? 8 : 16);
    auto rgb = [](uint32_t c, int k) { const int v = c >> 5 * k & 31; return v ? 2 * v + 1 : 0; };
    auto word = [&](uint32_t c, uint32_t a) { return (uint32_t)(rgb(c, 0) + 1) | (uint32_t)(rgb(c, 1) + 1) << 8 | (uint32_t)(rgb(c, 2) + 1) << 16 | a << 24; };
    if (fmt == 7) { const uint32_t c = half(J.tex, addr + 2 * i); return word(c, c & 0x8000 ? 31 : 0); }
    if (fmt == 5) {
        const uint32_t block = ((addr >> 2) + t / 4 * (wide / 4) + s / 4) % 0x20000, two = J.tex[block * 4 + t % 4] >> 2 * (s % 4) & 3;
        const uint32_t in = half(J.tex, 0x20000 + block % 0x8000 * 2 + (block / 0x8000 == 2 ? 0x10000 : 0)), mode = in >> 14, at = base + (in & 0x3FFF) * 4;
        if (two == 3 && mode < 2) return 0;
        if (two < 2 || !(mode & 1)) return word(half(J.texpal, at + 2 * two), 31);
        const int a = mode == 1 ? 4 : two == 2 ? 5 : 3;
        uint32_t w = 31u << 24;
        for (int k = 0; k < 3; ++k) w |= (uint32_t)((rgb(half(J.texpal, at), k) * a + rgb(half(J.texpal, at + 2), k) * (8 - a)) / 8 + 1) << 8 * k;
        return w;
    }
    const uint32_t bits = fmt == 2 ? 2 : fmt == 3 ? 4 : 8, x = J.tex[(addr + i * bits / 8) % J.tex.size()] >> i * bits % 8 & ((1u << bits) - 1);
    if (fmt == 1) return word(half(J.texpal, base + 2 * (x & 31)), (x >> 5) * 4 + (x >> 5) / 2);
    if (fmt == 6) return word(half(J.texpal, base + 2 * (x & 7)), x >> 3);
    return word(half(J.texpal, base + 2 * x), x || !(param >> 29 & 1) ? 31 : 0);
}
int main(int argc, char** argv) {
    if (argc != 4) return 2;
    std::mt19937 r((unsigned)std::atoi(argv[1]));
    const int jobs = std::atoi(argv[2]);
    const uint32_t words = (uint32_t)std::atoi(argv[3]);
    std::vector<uint32_t> mem(words + 64, 0xDEADBEEF);
    Decoded d;
    d.open(mem.data(), words);
    J.tex.resize(0x80000);
    J.texpal.resize(0x18000);
    for (auto& b : J.tex) b = (uint8_t)r();
    for (auto& b : J.texpal) b = (uint8_t)r();
    J.tex_serial = 1;
    struct Tex { uint32_t param, pal; };
    std::vector<Tex> all;
    for (int i = 0; i < 90; ++i) {
        const uint32_t fmt = 1 + r() % 7;
        all.push_back({(uint32_t)((r() % 3 ? r() & 0xFFFF : 0xFF80 + r() % 0x80) | r() % (i % 9 ? 5 : 7) << 20 | r() % (i % 9 ? 5 : 7) << 23 | fmt << 26 | (r() & 1) << 29 | (r() & 15) << 16), (uint32_t)(r() % 4 ? r() & 0x1FFF : 0x1FE0 | (r() & 31))});
    }
    struct Given { uint32_t at; std::vector<uint32_t> was; };
    std::deque<std::vector<Given>> lately;
    long bad = 0, over = 0, again = 0, seen = 0, none = 0;
    for (int k = 0; k < jobs; ++k) {
        const int what = (int)(r() % 4);
        if (what) ++J.tex_serial;                   // (1: the serial alone, as when something else in the memory changed)
        if (what == 2) for (int n = 0; n < 40; ++n) J.tex[r() % J.tex.size()] ^= (uint8_t)(1 + r() % 255);
        if (what == 3) for (int n = 0; n < 4; ++n) J.texpal[r() % J.texpal.size()] ^= (uint8_t)(1 + r() % 255);
        d.job();
        std::vector<Given> now;
        for (int n = 0; n < 12; ++n) {
            const Tex& t = all[(size_t)((k / 6 * 5 + (int)(r() % 25)) % (int)all.size())];
            const uint32_t at = d.at(J, t.param, t.pal), wide = 8u << (t.param >> 20 & 7), high = 8u << (t.param >> 23 & 7);
            if (at == Decoded::kNone) { ++none; continue; }
            if (at + wide * high > words) { std::printf("outside its memory\n"); return 1; }
            const uint32_t made = d.texels_made();
            again += d.at(J, t.param, t.pal) != at || d.texels_made() != made;
            ++seen;
            for (uint32_t y = 0; y < high; ++y) for (uint32_t x = 0; x < wide; ++x) {
                const uint32_t got = mem[at + y * wide + x], w = want(t.param, t.pal, x, y);
                bad += w >> 24 ? got != w : got >> 24 != 0;                   // (a clear texel's colour is not looked at)
            }
            now.push_back({at, {mem.begin() + at, mem.begin() + at + wide * high}});
        }
        for (const auto& job : lately) for (const Given& g : job) over += !std::equal(g.was.begin(), g.was.end(), mem.begin() + g.at);
        lately.push_back(std::move(now));
        if (lately.size() > Decoded::kInFlight) lately.pop_front();
    }
    for (size_t i = words; i < mem.size(); ++i) over += mem[i] != 0xDEADBEEF;
    std::printf("seen %ld, not there %ld, wrong %ld, written over %ld, made again %ld\n", seen, none, bad, over, again);
    return bad || over || again || !seen;
}
