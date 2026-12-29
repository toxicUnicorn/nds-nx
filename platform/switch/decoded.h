// nds-nx — the textures the 3D uses, as the shaders want them: a word a texel, its colour looked up already. The DS's seven
// formats are what costs the GPU the most: a texel of the 4x4 format is four reads and some 90 instructions of the shader,
// for every pixel of every layer, and nearly all of a picture is textured. Here the CPU does it, once for a texture.
//
// A word: red, green and blue, 6 bits each as the DS mixes them (0 is 0, c is 2 c + 1), each + 1, in a byte each; alpha
// (0-31) in the last. The rules are the shader's own (shaders/render_fsh.glsl, texel): the picture is the same.
//
// A texture is known by where it is (TEXIMAGE_PARAM's address, size, format, colour 0) and its palette's place. When the
// texture memory is another (render3d.h, tex_serial), the bytes it was made from are looked at: the same, it stays; others,
// it is made again at another place, for the GPU may be reading the old one still. What there is no room for, or no time
// in this frame, is not here, and the polygon is drawn by the shader that reads the DS's formats: the same picture, slower.
// (render3d.h is included before it)
#pragma once
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <map>
#include <unordered_map>
#include <unordered_set>
#include <vector>

class Decoded {
public:
    static constexpr uint32_t kNone = ~0u, kLeast = 64;        // the least texture, 8x8: places are whole ones of it
    static constexpr uint32_t kInFlight = 8;                    // jobs back that the GPU may still be at (3 slots, with room)
    static constexpr uint32_t kFrameTexels = 256 * 1024;       // no more made in one job: a new level comes in over a few frames

    void open(uint32_t* mem, uint32_t words) {
        *this = Decoded{};
        base = mem;
        free_[0] = words;
    }
    void job() {                                               // a job begins to be drawn
        ++now;
        made = 0;
        last_at = kNone;
        missed.clear();
        std::erase_if(old, [&](const Old& o) { if (past(o.used)) give(o.at, o.texels); return past(o.used); });
    }
    uint32_t texels_made() const { return made; }

    // The first word of the texture, for the job now drawn; kNone: not here. param's format is not 0.
    uint32_t at(const Render3dJob& J, uint32_t param, uint32_t pal) {
        const uint32_t fmt = param >> 26 & 7;
        const uint64_t key = (uint64_t)(fmt == 7 ? 0 : pal & 0x1FFF) << 32 | (param & (fmt >= 2 && fmt <= 4 ? 0x3FF0FFFF : 0x1FF0FFFF));
        if (key == last && last_at != kNone) return last_at;
        if (!base || J.tex.size() < kTex || J.texpal.size() < kPal) return kNone;
        if (missed.count(key)) return kNone;                   // (nor looked for again in this job)
        last = key;
        if ((last_at = find(J, key)) == kNone) missed.insert(key);
        return last_at;
    }

private:
    static constexpr uint32_t kTex = 0x80000, kPal = 0x18000;
    struct Entry {
        uint32_t at = kNone, texels = 0;
        uint64_t serial = 0, used = 0;                         // the memory it was last held to; the job that last drew it
        uint32_t low = 0, high = 0;                            // of the palettes, for 4x4: the bytes its blocks name
        std::vector<uint8_t> from;                             // the bytes it was made from
    };
    uint32_t* base = nullptr;
    std::unordered_map<uint64_t, Entry> known;
    std::unordered_set<uint64_t> missed;                       // not to be had in this job
    std::map<uint32_t, uint32_t> free_;                        // first word -> words: never two that touch
    uint64_t now = 0, last = 0;
    uint32_t made = 0, last_at = kNone;

    static uint32_t texels(uint64_t key) { return 64u << ((key >> 20 & 7) + (key >> 23 & 7)); }
    static uint32_t first_colour(uint64_t key) {               // (a colour's number: past the end, gone round once)
        const uint32_t fmt = key >> 26 & 7, b = (uint32_t)(key >> 32) << (fmt == 2 ? 2 : 3);
        return b >= kPal / 2 ? b - kPal / 2 : b;
    }
    // each stretch of the bytes a texture is made from, in order, until f says no; false: it said so
    template <class F> static bool sources(const Render3dJob& J, uint64_t key, uint32_t low, uint32_t high, F f) {
        const uint32_t fmt = key >> 26 & 7, n = texels(key), addr = ((uint32_t)key & 0xFFFF) << 3;
        static const uint8_t bits[8] = {0, 8, 2, 4, 8, 2, 8, 16}, log2_colours[8] = {0, 5, 2, 4, 8, 0, 3, 0};
        auto round = [&](const uint8_t* p, uint32_t size, uint32_t at, uint32_t count) {
            while (count) {
                const uint32_t part = std::min(count, size - at);
                if (!f(p + at, part)) return false;
                count -= part;
                at = 0;
            }
            return true;
        };
        if (!round(J.tex.data(), kTex, addr, n / 8 * bits[fmt])) return false;
        if (fmt == 7) return true;
        if (fmt != 5) return round(J.texpal.data(), kPal, first_colour(key) * 2, 2u << log2_colours[fmt]);
        for (uint32_t blk = addr >> 2, left = n / 16; left;) {  // (the blocks' halfwords: by the slot the block is in)
            blk &= 0x1FFFF;
            const uint32_t part = std::min(left, 0x8000 - (blk & 0x7FFF));
            if (!f(J.tex.data() + info(blk), part * 2)) return false;
            blk += part;
            left -= part;
        }
        return high <= low || round(J.texpal.data(), kPal, low % kPal, high - low);
    }
    static uint32_t info(uint32_t blk) { return 0x20000 + ((blk & 0x7FFF) << 1) + (blk >> 15 == 2 ? 0x10000 : 0); }

    uint32_t find(const Render3dJob& J, uint64_t key) {
        auto it = known.find(key);
        if (it != known.end()) {
            Entry& e = it->second;
            bool same = e.serial == J.tex_serial;
            if (!same) {
                const uint8_t* was = e.from.data();
                same = sources(J, key, e.low, e.high, [&](const uint8_t* p, uint32_t n) { const bool s = !std::memcmp(was, p, n); was += n; return s; });
            }
            if (same) {
                e.serial = J.tex_serial;
                e.used = now;
                return e.at;
            }
        }
        const uint32_t n = texels(key);
        if (made && made + n > kFrameTexels) return kNone;     // (one too large for any frame is made alone)
        if (it != known.end()) {                               // the old one: its place given back once the GPU is past it
            old.push_back({it->second.at, it->second.texels, it->second.used});
            known.erase(it);
        }
        const uint32_t place = room(n);
        if (place == kNone) return kNone;
        made += n;
        Entry& e = known[key];
        e.at = place;
        e.texels = n;
        e.serial = J.tex_serial;
        e.used = now;
        decode(J, key, base + place, e);
        sources(J, key, e.low, e.high, [&](const uint8_t* p, uint32_t c) { e.from.insert(e.from.end(), p, p + c); return true; });
        return place;
    }

    struct Old { uint32_t at, texels; uint64_t used; };
    std::vector<Old> old;
    bool past(uint64_t used) const { return used + kInFlight < now; }
    void give(uint32_t at, uint32_t n) {
        auto next = free_.lower_bound(at);
        if (next != free_.end() && at + n == next->first) { n += next->second; next = free_.erase(next); }
        if (next != free_.begin()) if (auto p = std::prev(next); p->first + p->second == at) { p->second += n; return; }
        free_[at] = n;
    }
    uint32_t take(uint32_t n) {                                // (the smallest stretch that holds it)
        auto best = free_.end();
        for (auto i = free_.begin(); i != free_.end(); ++i) if (i->second >= n && (best == free_.end() || i->second < best->second)) best = i;
        if (best == free_.end()) return kNone;
        const auto [at, size] = *best;
        free_.erase(best);
        if (size > n) free_[at + n] = size - n;
        return at;
    }
    uint32_t room(uint32_t n) {
        uint32_t at = take(n);
        if (at != kNone || full == now) return at;
        full = now;                                             // (looked through once in a job)
        std::vector<std::pair<uint64_t, uint64_t>> by_age;
        for (const auto& [key, e] : known) if (past(e.used)) by_age.push_back({e.used, key});
        std::sort(by_age.begin(), by_age.end());
        for (size_t i = 0; i < by_age.size(); ++i) {            // the longest unused half goes, or more until there is room
            if (i >= by_age.size() / 2 && (at = take(n)) != kNone) return at;
            const Entry& e = known[by_age[i].second];
            give(e.at, e.texels);
            known.erase(by_age[i].second);
        }
        return take(n);
    }
    uint64_t full = ~0ull;

    static uint32_t word(uint32_t c, uint32_t alpha) {
        auto six = [](uint32_t v) { return 2 * v + (v ? 2 : 1); };
        return six(c & 31) | six(c >> 5 & 31) << 8 | six(c >> 10 & 31) << 16 | alpha << 24;
    }
    static void decode(const Render3dJob& J, uint64_t key, uint32_t* out, Entry& e) {
        const uint8_t *tex = J.tex.data(), *texpal = J.texpal.data();
        const uint32_t fmt = key >> 26 & 7, n = texels(key), addr = ((uint32_t)key & 0xFFFF) << 3, first = first_colour(key);
        auto colour = [&](uint32_t i) { i = i >= kPal / 2 ? i - kPal / 2 : i; return (uint32_t)(texpal[2 * i] | texpal[2 * i + 1] << 8); };
        if (fmt == 5) {
            const uint32_t wide = 8u << (key >> 20 & 7), high = n / wide;
            uint32_t low = ~0u, top = 0;
            uint32_t rows[4][1024];                             // (the GPU's memory is written in order)
            for (uint32_t y = 0, blk = addr >> 2; y < high; y += 4) {
                for (uint32_t x = 0; x < wide; x += 4, ++blk) {
                    const uint8_t *t = tex + ((blk & 0x1FFFF) << 2), *h = tex + info(blk & 0x1FFFF);
                    const uint32_t pw = h[0] | h[1] << 8, mode = pw >> 14, at = first + ((pw & 0x3FFF) << 1), many = mode & 1 ? 2 : 4;
                    low = std::min(low, at * 2);
                    top = std::max(top, (at + many) * 2);
                    const uint32_t a = colour(at), b = colour(at + 1);
                    uint32_t c[4] = {word(a, 31), word(b, 31), word(0, 0), word(0, 0)};
                    if (!(mode & 1)) { c[2] = word(colour(at + 2), 31); if (mode) c[3] = word(colour(at + 3), 31); }
                    else {
                        // (the words' parts are the colours + 1: mixed in 8ths and rounded down, they still are)
                        auto mix = [&](uint32_t of_a) {
                            uint32_t w = 31u << 24;
                            for (int s = 0; s < 24; s += 8) w |= ((c[0] >> s & 255) * of_a + (c[1] >> s & 255) * (8 - of_a)) >> 3 << s;
                            return w;
                        };
                        c[2] = mix(mode == 1 ? 4 : 5);
                        if (mode == 3) c[3] = mix(3);
                    }
                    for (int j = 0; j < 4; ++j) for (int i = 0; i < 4; ++i) rows[j][x + (uint32_t)i] = c[t[j] >> 2 * i & 3];
                }
                for (int j = 0; j < 4; ++j) { std::memcpy(out, rows[j], wide * 4); out += wide; }
            }
            e.low = low;
            e.high = top;
            return;
        }
        if (fmt == 7) {
            for (uint32_t i = 0; i < n; ++i) { const uint8_t* p = tex + ((addr + 2 * i) & (kTex - 1)); const uint32_t c = p[0] | p[1] << 8; out[i] = word(c, c >> 15 ? 31 : 0); }
            return;
        }
        uint32_t is[256];                                       // what each byte, or each index, comes to
        const uint32_t bits = fmt == 2 ? 2 : fmt == 3 ? 4 : 8, all = 1u << bits;
        for (uint32_t x = 0; x < all; ++x) {
            const uint32_t i = fmt == 1 ? x & 31 : fmt == 6 ? x & 7 : x;
            const uint32_t alpha = fmt == 1 ? (x >> 5) * 4 + (x >> 6) : fmt == 6 ? x >> 3 : x || !(key >> 29 & 1) ? 31 : 0;
            is[x] = word(colour(first + i), alpha);
        }
        for (uint32_t i = 0, a = addr; i < n; ++a)
            for (uint32_t b = tex[a & (kTex - 1)], k = 0; k < 8; k += bits) out[i++] = is[b >> k & (all - 1)];
    }
};
