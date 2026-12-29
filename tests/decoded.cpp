// The decoded textures (platform/switch/decoded.h) alone, with no GPU, held to GBATEK's formats worked out here in another
// way (one texel at a time). In every case, whatever is asked:
//   - what is there is right, texel by texel, for the memory as it is in that job;
//   - nothing that a list the GPU may still have to do was given has been written over;
//   - no frame makes more than kFrameTexels, and the CPU's memory for it all stays under its bound.
// usage: decoded CASE [SEED]        (tests/render.py runs them all; decoded list: their names)
#include "render3d.h"
#include "../platform/switch/decoded.h"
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

static long failed;
static void check(bool is, const char* what) { if (!is) { ++failed; std::printf("FAILED: %s\n", what); } }

// The cache, the memory the GPU reads, and the lists it has not done.
struct Test {
    std::vector<uint32_t> mem;
    uint32_t words;
    Decoded d;
    uint64_t list = 0;
    size_t behind = 2;                              // lists the GPU is behind
    struct Given { uint32_t at; std::vector<uint32_t> was; };
    struct Out { uint64_t number; std::vector<Given> read; };
    std::deque<Out> out;
    long seen = 0, none = 0, wrong = 0, over = 0;
    std::mt19937 r{1};

    explicit Test(uint32_t w) : mem(w + 64, 0xDEADBEEF), words(w) {
        d.open(mem.data(), w);
        J = {};
        J.tex.resize(0x80000);
        J.texpal.resize(0x18000);
        for (auto& b : J.tex) b = (uint8_t)r();
        for (auto& b : J.texpal) b = (uint8_t)r();
        J.tex_serial = 1;
    }
    void intact() { for (const Out& o : out) for (const Given& g : o.read) over += !std::equal(g.was.begin(), g.was.end(), mem.begin() + g.at); }
    void job(bool shown = true) {
        intact();
        while (out.size() > behind) out.pop_front();
        if (shown) d.frame();
        ++list;
        d.job(list, out.empty() ? list : out.front().number);
        out.push_back({list, {}});
    }
    bool ask(uint32_t param, uint32_t pal, bool every = true, OlderWay* why = nullptr) {
        const uint32_t at = d.at(J, param, pal, why), wide = 8u << (param >> 20 & 7), high = 8u << (param >> 23 & 7);
        check(d.texels_made() <= Decoded::kFrameTexels, "no frame makes more than its share");
        if (at == Decoded::kNone) { ++none; return false; }
        check(at + wide * high <= words, "a texture inside the memory");
        ++seen;
        for (uint32_t i = 0; i < wide * high; i += every ? 1 : 1 + r() % 97) {
            const uint32_t got = mem[at + i], w = want(param, pal, i % wide, i / wide);
            wrong += w >> 24 ? got != w : got >> 24 != 0;                         // (a clear texel's colour is not looked at)
        }
        out.back().read.push_back({at, {mem.begin() + at, mem.begin() + at + wide * high}});
        return true;
    }
    size_t bound() const { return Decoded::kSourceBytes + words / 16 * 2 * sizeof(uint16_t); }
    void end() {
        intact();
        for (size_t i = words; i < mem.size(); ++i) over += mem[i] != 0xDEADBEEF;
        check(!wrong, "every texel right");
        check(!over, "nothing written over that the GPU may still read");
        check(seen > 0, "something looked at");
        check(d.source_peak() <= bound(), "the sources' memory under its bound");
        check(d.bytes_peak() <= (size_t)words * 4, "the decoded textures inside their memory");
        check(d.entries() <= Decoded::kEntries, "no more textures than are kept");
        std::printf("%ld there, %ld not, %llu new, %llu changed, %llu put out, sources at most %zu KB of %zu, decoded at most %zu KB\n", seen, none, (unsigned long long)d.count.fresh,
                    (unsigned long long)d.count.changed, (unsigned long long)d.count.evicted, d.source_peak() / 1024, bound() / 1024, d.bytes_peak() / 1024);
    }
};
static uint32_t param(uint32_t fmt, uint32_t addr, uint32_t w, uint32_t h, uint32_t clear0 = 0) { return addr >> 3 | w << 20 | h << 23 | fmt << 26 | clear0 << 29; }
static void flip(std::vector<uint8_t>& m, uint32_t at) { m[at] ^= 0x15; }

// random textures of every format, size and place, the memory changing under them, with more room and less
static void random_ones(uint32_t seed) {
    static const uint32_t rooms[] = {4194304, 200000, 60000, 400000, 20000};
    Test t(rooms[seed % 5]);
    auto& r = t.r;
    r.seed(seed);
    struct Tex { uint32_t param, pal; };
    std::vector<Tex> all;
    for (int i = 0; i < 90; ++i) {
        const uint32_t most = i % 9 ? 5 : 7;
        all.push_back({(uint32_t)((r() % 3 ? r() & 0xFFFF : 0xFF80 + r() % 0x80) | r() % most << 20 | r() % most << 23 | (1 + r() % 7) << 26 | (r() & 1) << 29 | (r() & 15) << 16),
                       (uint32_t)(r() % 4 ? r() & 0x1FFF : 0x1FE0 | (r() & 31))});
    }
    for (int k = 0; k < 400; ++k) {
        const int what = (int)(r() % 4);
        if (what) ++J.tex_serial;                   // (1: the serial alone, as when it was written with what was there)
        if (what == 2) for (int n = 0; n < 40; ++n) flip(J.tex, (uint32_t)(r() % J.tex.size()));
        if (what == 3) for (int n = 0; n < 4; ++n) flip(J.texpal, (uint32_t)(r() % J.texpal.size()));
        t.behind = r() % 4;
        t.job(r() % 3 != 0);
        for (int n = 0; n < 12; ++n) { const Tex& x = all[(size_t)((k / 6 * 5 + (int)(r() % 25)) % (int)all.size())]; t.ask(x.param, x.pal); }
    }
    t.end();
}
// many more textures than there is room for: the longest unused go, and what is drawn is there again
static void pressure(uint32_t) {
    Test t(16 * 1024);                              // (16 of 32x32)
    for (int k = 0; k < 600; ++k) {
        t.job();
        for (uint32_t i = 0; i < 4; ++i) t.ask(param(4, ((uint32_t)k * 4 + i) % 64 * 1024, 2, 2), 0);
    }
    check(t.none == 0, "room is made for what is drawn: four of sixteen at a time, three lists");
    check(t.d.count.evicted > 1000, "the longest unused are put out");
    // and what is all the time in use stays, more than there is room for or not
    const uint64_t fresh = t.d.count.fresh;
    for (int k = 0; k < 50; ++k) { t.job(); t.ask(param(4, 0, 2, 2), 0); }
    check(t.d.count.fresh <= fresh + 1, "a texture in use is not made again");
    t.end();
}
// thousands of the smallest 4x4 textures, each block naming palettes far from each other: once a copy of all between
static void sparse(uint32_t) {
    Test t(4u << 20);
    for (uint32_t b = 0; b < 0x8000; ++b) { const uint32_t v = (b & 1 ? 0x3FFE : 0) | (b >> 1 & 1) << 15; J.tex[0x20000 + 2 * b] = (uint8_t)v; J.tex[0x20001 + 2 * b] = (uint8_t)(v >> 8); }
    ++J.tex_serial;
    size_t copies = 0;
    for (uint32_t k = 0; k < 64; ++k) {
        t.job();
        for (uint32_t i = 0; i < 256; ++i) {
            const uint32_t n = k * 256 + i;                       // (8192 places, then the same with another palette)
            if (t.ask(param(5, n % 8192 * 16, 0, 0), n / 8192 * 8, true)) copies += 16 + 8 + 0x10000;
        }
    }
    std::printf("(copies of the bytes between: %zu MB)\n", copies >> 20);
    check(t.d.source_peak() < 2u << 20, "sparse palettes take no more than 2 MB");
    t.end();
}
// a palette changed in part, the texture not; both at once; a page beside it
static void palettes(uint32_t) {
    Test t(1 << 20);
    const uint32_t a = param(4, 0x1000, 2, 2), b = param(3, 0x9000, 2, 2), c = param(5, 0x200, 1, 1);
    for (uint32_t i = 0; i < 16; ++i) { J.tex[0x20100 + 2 * i] = (uint8_t)(i * 8); J.tex[0x20101 + 2 * i] = (uint8_t)(i % 4 << 6); }        // (c's: colours 0-0x1FF of its base)
    ++J.tex_serial;
    auto all = [&] { t.job(); check(t.ask(a, 0) && t.ask(b, 0x100) && t.ask(c, 0x800), "there at once"); };
    auto changed = [&](uint64_t n, const char* what) { const uint64_t was = t.d.count.changed; ++J.tex_serial; all(); check(t.d.count.changed == was + n, what); };
    all();
    changed(0, "nothing changed: none made again");
    flip(J.texpal, 2 * 77); changed(1, "one colour of 256: that texture alone");
    flip(J.texpal, 0x100 * 16 + 2 * 9); changed(1, "one colour of 16: that texture alone");
    flip(J.texpal, 0x800 * 16 + 2 * 0x51); changed(1, "a colour that a 4x4 block names: that texture alone");
    flip(J.texpal, 0x800 * 16 + 2 * 0x3FF); changed(0, "a colour that none of its blocks names: none");
    flip(J.texpal, 0x100 * 16 + 2 * 200); changed(0, "a colour beside a palette of 16: none");
    flip(J.tex, 0x1000 + 500); flip(J.texpal, 2 * 200); changed(1, "a texel and a colour at once: once");
    flip(J.tex, 0x20100 + 6); changed(1, "a 4x4 block's palette: that texture");
    for (int k = 0; k < 200; ++k) { flip(J.texpal, 2 * (uint32_t)(k % 256)); flip(J.tex, 0x9000 + (uint32_t)k); changed(2, "again and again"); }
    t.end();
}
// one address, two textures in turn, as a game that brings its pictures in one place; and three lists behind
static void in_turn(uint32_t) {
    Test t(40 * 1024);
    t.behind = 3;
    std::vector<uint8_t> two[2] = {std::vector<uint8_t>(J.tex.begin(), J.tex.begin() + 4096), std::vector<uint8_t>(J.tex.begin() + 4096, J.tex.begin() + 8192)};
    for (int k = 0; k < 400; ++k) {
        std::copy(two[k & 1].begin(), two[k & 1].end(), J.tex.begin() + 0x4000);
        ++J.tex_serial;
        t.job(k % 3 != 0);
        check(t.ask(param(k & 1 ? 4 : 3, 0x4000, 3, 3), k & 1 ? 0 : 0x20), "there at once");
        check(t.ask(param(4, 0x4000, 3, 3), 0x40), "there at once");
    }
    t.end();
}
// 1024x1024 of each format: a part a frame; changed half way; never the same for long; and the others beside it are served
static void largest(uint32_t fmt) {
    fmt = 1 + fmt % 7;
    Test t(4u << 20);
    const uint32_t big = param(fmt, 0, 7, 7), small = param(3, 0x100, 1, 1);
    int frames = 0;
    for (bool there = false; !there && frames < 40; ++frames) { t.job(); check(t.ask(small, 0x99), "a small one beside it at once"); there = t.ask(big, 3, false); }
    std::printf("format %u: %d frames\n", fmt, frames);
    check(frames >= 8 && frames <= 10, "there after some eight frames");
    flip(J.tex, 0x7000); ++J.tex_serial;
    for (int k = 0; k < 4; ++k) { t.job(); check(!t.ask(big, 3), "changed: made again, not there yet"); }
    flip(J.tex, 0x100); flip(J.texpal, 3 * 16); ++J.tex_serial;       // (half way, in its first rows)
    bool there = false;
    for (int k = 0; !there && k < 60; ++k) { t.job(); there = t.ask(big, 3, false); }
    check(there, "there at last");
    // it changes every fourth frame: it is given up for longer and longer, and does not take the others' time
    const uint64_t texels = t.d.count.texels;
    for (int k = 0; k < 400; ++k) {
        if (k % 4 == 0) { flip(J.tex, 0x40000 + (uint32_t)k); ++J.tex_serial; }
        t.job();
        t.ask(big, 3, false);
        check(t.ask(small, 0x99), "a small one all the time");
    }
    check(t.d.count.texels - texels < 40ull * Decoded::kFrameTexels, "little of the time is lost on it");
    t.end();
}
// a long session: levels that come and go, animations, the pool too small for some
static void churn(uint32_t seed) {
    Test t(300000);
    auto& r = t.r;
    r.seed(seed + 100);
    for (int k = 0; k < 12000; ++k) {
        if (k % 3 == 0) { const uint32_t n = (uint32_t)(r() % 0x7F000); for (int i = 0; i < 64; ++i) J.tex[n + (uint32_t)i * 8] = (uint8_t)r(); ++J.tex_serial; }
        if (k % 500 == 0) { for (auto& b : J.texpal) b = (uint8_t)r(); ++J.tex_serial; }
        t.behind = r() % 4;
        t.job(r() % 4 != 0);
        for (int n = 0; n < 3; ++n) {
            const uint32_t i = (uint32_t)(k / 200 * 7 + (int)(r() % 40)) * 2654435761u;
            t.ask(param(1 + i % 7, (i >> 4 & 0xFFFF) << 3, i >> 9 & 3, i >> 13 & 3, i >> 3 & 1), i >> 17 & 0x1FFF, k % 16 == 0);
        }
    }
    t.end();
}
// no more than kEntries, each still in use by the GPU or not
static void many(uint32_t) {
    Test t(4u << 20);
    for (uint32_t k = 0; k < 90; ++k) {
        t.job();
        for (uint32_t i = 0; i < 300; ++i) t.ask(param(2, (k * 300 + i) % 0x10000 * 8, 0, 0), k, i % 32 == 0);
    }
    check(t.none == 0, "all there: the longest unused are put out");
    t.behind = 1000;                                // (the GPU does nothing more: at last there is no place)
    for (uint32_t k = 0; k < 90; ++k) {
        t.job();
        for (uint32_t i = 0; i < 100; ++i) t.ask(param(2, (k * 100 + i) % 0x10000 * 8, 0, 0), 500 + k, i % 32 == 0);
    }
    check(t.none > 0, "none taken from the GPU");
    t.end();
}
// the reasons, the times and the line for the log
static uint64_t ticks;
static void counted(uint32_t) {
    Test t(5 * 1024);
    t.d.clock = [] { return ++ticks; };
    OlderWay why = OLDER_OFF;
    t.job();
    t.ask(param(4, 0, 2, 2), 0);
    t.ask(param(4, 0, 2, 2), 0);
    check(!t.ask(param(4, 0, 4, 4), 0, true, &why) && why == OLDER_ROOM, "no room: told so");
    ++J.tex_serial;
    t.job();
    t.ask(param(4, 0, 2, 2), 0);
    t.d.settle();
    const DecodedCount& c = t.d.count;
    check(c.asked == 4 && c.fresh == 1 && c.hits == 2 && c.texels == 1024 && !c.changed, "the counts");
    check(c.decode == 1 && c.compare >= 1 && c.most >= 1 && c.frames == 2 && c.most_texels == 1024, "the times");
    const std::string s = t.d.tell(1.0);
    std::printf("%s\n", s.c_str());
    check(s.find("4 asked for, 2 found, 1 new, 0 changed, 0 put out; 1024 texels") != std::string::npos && s.size() < 630, "the line");
    t.d.told();
    check(t.d.tell(1.0).empty(), "told once");
    ++J.tex_serial;
    flip(J.tex, 5);
    t.job();
    t.ask(param(4, 0, 2, 2), 0);                    // (the dearest frame is the last one of the ten seconds)
    t.d.settle();
    check(t.d.count.most == t.d.count.decode + t.d.count.compare && t.d.count.most_texels == 1024, "the last frame counts too");
    t.d.told();
    t.d.frame();
    check(!t.d.count.most_texels && !t.d.count.most, "... and not in the next ten seconds as well");
    Test big(4u << 20);
    big.job();
    check(!big.ask(param(4, 0, 7, 7), 0, true, &why) && why == OLDER_TIME, "no time: told so");
    big.ask(param(4, 0, 0, 0), 0);
    big.end();
    t.end();
}

int main(int argc, char** argv) {
    static const std::map<std::string, void (*)(uint32_t)> cases = {{"random", random_ones}, {"pressure", pressure}, {"sparse", sparse}, {"palettes", palettes},
        {"in_turn", in_turn}, {"largest", largest}, {"churn", churn}, {"many", many}, {"counted", counted}};
    if (argc < 2) return 2;
    if (std::string(argv[1]) == "list") { for (auto& [name, f] : cases) std::printf("%s\n", name.c_str()); return 0; }
    cases.at(argv[1])(argc > 2 ? (uint32_t)std::atoi(argv[2]) : 0);
    return failed != 0;
}
