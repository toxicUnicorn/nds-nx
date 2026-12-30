// nds-nx — the textures the 3D uses, as the shaders want them: a word a texel, its colour looked up already. The DS's seven
// formats are what costs the GPU the most: a texel of the 4x4 format is four reads and some 90 instructions of the shader,
// for every pixel of every layer, and nearly all of a picture is textured. Here the CPU does it, once for a texture.
//
// A word: red, green and blue, 6 bits each as the DS mixes them (0 is 0, c is 2 c + 1), each + 1, in a byte each; alpha
// (0-31) in the last. The rules are the shader's own (shaders/render_fsh.glsl, texel): the picture is the same.
//
// A texture is known by where it is (TEXIMAGE_PARAM's address, size, format, colour 0) and its palette's place. What is not
// here (no room, or no time left in this frame) is drawn by the shader that reads the DS's formats: the same picture, slower.
//
// Is it still the same? One copy of the texture memory is kept (Shadow), in pages of 64 bytes with a number each that grows
// when the page is found changed. A page is looked at when a texture that lies on it is wanted and the memory is another
// than at the last look (render3d.h, tex_serial): so only what is drawn is compared, once, however many textures share it.
//
// The CPU's memory, whatever a game does: the shadow and its numbers (kSourceBytes), and for each of kEntries textures at
// most its entry, its place given back later (Old) and the palette pages that a 4x4 one uses, no more than its blocks can
// name (two each: kPageNumbers in all, for no texel of the GPU's memory is two textures').
//
// The GPU may still be reading a texture that is no longer wanted. Each list of commands has a number, in the order they are
// written (display_dk.cpp, Slot::number); a texture keeps the last one that draws it. Its place is used again only when that
// number is below all those the GPU may have still to do, which the renderer knows by the fences it waits for anyway.
// (render3d.h is included before it)
#pragma once
#include <algorithm>
#include <bitset>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <unordered_map>
#include <vector>
#include "cut.h"

// Why a polygon was drawn by the older shaders: a measurement's; a wireframe; a decal, or a shadow with a
// texture; the texture has no room; it is not made yet
enum OlderWay { OLDER_OFF, OLDER_LINES, OLDER_DECAL, OLDER_ROOM, OLDER_TIME, OLDER_N };

// What the cache did, for the log ("Measure the GPU"); counted always, timed only with a clock.
struct DecodedCount {
    uint64_t asked = 0, hits = 0, fresh = 0, changed = 0, evicted = 0, texels = 0;     // asked: polygons; hits: found as they are
    uint64_t older[OLDER_N] = {};                               // polygons
    uint64_t switches = 0, frames = 0;                          // the shader's; the frames shown
    uint64_t decode = 0, compare = 0, most = 0, most_texels = 0;       // the clock's ticks; the most in one frame (both, together)
};

class Decoded {
public:
    static constexpr uint32_t kNone = ~0u, kLeast = 64;        // the least texture, 8x8: places are whole ones of it
    static constexpr uint32_t kFrameTexels = 256 * 1024;       // no more are made in one frame shown, its captures with it
    static constexpr uint32_t kEntries = 8192;
    static constexpr uint32_t kTex = 0x80000, kPal = 0x18000, kPage = 64, kTexPages = kTex / kPage, kPages = (kTex + kPal) / kPage;
    static constexpr size_t kSourceBytes = kTex + kPal + kPages * 2 * sizeof(uint64_t);

    DecodedCount count;                                        // (read and cleared by who tells it)
    uint64_t (*clock)() = nullptr;                             // none: nothing is timed

    void open(uint32_t* mem, uint32_t words) {
        *this = Decoded{};
        base = mem;
        all_words = words;
        if (words) free_[0] = words;
        shadow.assign(mem ? kTex + kPal : 0, 0);
        version.assign(mem ? kPages : 0, 0);
        looked.assign(mem ? kPages : 0, 0);
    }
    // a frame to be shown begins
    void frame() {
        settle();
        ++count.frames;
        ticks_before = count.decode + count.compare;
        made = made_told = 0;
    }
    // the frame that is not over yet counted among the most; before the counts are read
    void settle() {
        count.most = std::max(count.most, count.decode + count.compare - ticks_before);
        count.most_texels = std::max<uint64_t>(count.most_texels, made - made_told);
    }
    void told() { count = {}; ticks_before = 0; made_told = made; }
    // A job begins to be drawn, by the list of this number; the GPU is done with every list of a number below `needed`.
    void job(uint64_t list, uint64_t needed) {
        ++jobs;
        now = list;
        oldest = std::min(list, needed);
        last_at = kNone;
        for (size_t i = 0; i < old.size();)                    // (what is given back is let go of: its order is nothing)
            if (past(old[i].used)) { give(old[i].at, old[i].texels); old[i] = old.back(); old.pop_back(); }
            else ++i;
    }
    uint32_t texels_made() const { return made; }
    size_t source_bytes() const { return kSourceBytes + page_numbers * sizeof(uint16_t); }
    size_t source_peak() const { return kSourceBytes + page_numbers_most * sizeof(uint16_t); }
    size_t bytes() const { return (size_t)taken * 4; }
    size_t bytes_peak() const { return (size_t)taken_most * 4; }
    size_t entries() const { return known.size(); }
    // the log's line of what was counted, times in ms (tick: a tick's); empty: nothing was asked for
    std::string tell(double tick) const {
        if (!count.asked && !std::any_of(count.older, count.older + OLDER_N, [](uint64_t n) { return n; })) return {};
        const double frames = (double)std::max<uint64_t>(count.frames, 1);
        char t[640];
        std::snprintf(t, sizeof t, "textures: a frame's decoding %.3f ms, comparing %.3f ms, the most in one %.3f ms (%llu texels at most); "
                      "%llu asked for, %llu found, %llu new, %llu changed, %llu put out; %llu texels made; decoded %zu KB, at most %zu KB, "
                      "sources %zu KB, at most %zu KB, %zu textures; polygons by the older shaders: %llu switched off, %llu lines, %llu decal, "
                      "%llu no room, %llu not made yet; %.1f shaders bound a frame",
                      (double)count.decode * tick / frames, (double)count.compare * tick / frames, (double)count.most * tick, (unsigned long long)count.most_texels,
                      (unsigned long long)count.asked, (unsigned long long)count.hits, (unsigned long long)count.fresh, (unsigned long long)count.changed,
                      (unsigned long long)count.evicted, (unsigned long long)count.texels, bytes() / 1024, bytes_peak() / 1024, source_bytes() / 1024, source_peak() / 1024,
                      entries(), (unsigned long long)count.older[OLDER_OFF], (unsigned long long)count.older[OLDER_LINES],
                      (unsigned long long)count.older[OLDER_DECAL], (unsigned long long)count.older[OLDER_ROOM], (unsigned long long)count.older[OLDER_TIME],
                      (double)count.switches / frames);
        return t;
    }

    // The first word of the texture, for the job now drawn; kNone: not here, and why. param's format is not 0.
    uint32_t at(const Render3dJob& J, uint32_t param, uint32_t pal, OlderWay* why = nullptr) {
        const uint32_t fmt = param >> 26 & 7;
        const uint64_t key = (uint64_t)(fmt == 7 ? 0 : pal & 0x1FFF) << 32 | (param & (fmt >= 2 && fmt <= 4 ? 0x3FF0FFFF : 0x1FF0FFFF));
        ++count.asked;
        if (key == last && last_at != kNone) { ++count.hits; return last_at; }
        missing = OLDER_ROOM;
        last_at = !base || J.tex.size() < kTex || J.texpal.size() < kPal ? kNone : find(J, key);
        last = key;
        if (last_at == kNone && why) *why = missing;
        return last_at;
    }
    // where the texture last asked for has texels of alpha 31 and of 1-30, if it is of a format with an alpha of its own (A3I5, A5I3)
    const TexelBox& opaque_texels() const { return last_full; }
    const TexelBox& other_texels() const { return last_part; }
    // f(first word, how many) for each texture that the list of this number draws, as far as is known now
    template <class F> void drawn_by(uint64_t list, F f) const {
        for (const auto& [key, e] : known) if (e.used == list && e.whole()) f(e.at, e.texels);
    }

private:
    struct Entry {
        uint32_t at = kNone, texels = 0, done = 0;             // done: texels made, from its top
        uint64_t serial = 0, version = 0, used = 0;            // the memory it was last held to, and how new its pages were
        uint64_t missed = 0, until = 0;                        // not to be had in this job; not begun again before this one
        uint32_t upset = 0;                                    // how often in turn it changed before it was made to its end
        std::vector<uint16_t> pages;                           // 4x4: the palettes' pages its blocks name
        TexelBox full, part;                                   // A3I5, A5I3: the texels of alpha 31, and of 1-30
        bool whole() const { return done == texels; }
    };
    struct Old { uint32_t at, texels; uint64_t used; };
    uint32_t* base = nullptr;
    uint32_t all_words = 0, taken = 0, taken_most = 0, made = 0, made_told = 0, last_at = kNone;
    size_t page_numbers = 0, page_numbers_most = 0;
    uint64_t now = 0, oldest = 0, jobs = 0, last = 0, newest = 0, full = 0, crowded = 0, ticks_before = 0;
    OlderWay missing = OLDER_ROOM;
    TexelBox last_full, last_part;
    std::vector<uint8_t> shadow;
    std::vector<uint64_t> version, looked;                     // by page: its number; the memory (tex_serial) it was looked at in
    std::unordered_map<uint64_t, Entry> known;
    std::vector<Old> old;
    std::map<uint32_t, uint32_t> free_;                        // first word -> words: never two that touch

    static uint32_t texels(uint64_t key) { return 64u << ((key >> 20 & 7) + (key >> 23 & 7)); }
    static uint32_t first_colour(uint64_t key) {               // (a colour's number: past the end, gone round once)
        const uint32_t fmt = key >> 26 & 7, b = (uint32_t)(key >> 32) << (fmt == 2 ? 2 : 3);
        return b >= kPal / 2 ? b - kPal / 2 : b;
    }
    static uint32_t info(uint32_t blk) { return 0x20000 + ((blk & 0x7FFF) << 1) + (blk >> 15 == 2 ? 0x10000 : 0); }

    // ---- the memory it is made from ----
    // the page as it is now, in the shadow; its number
    uint64_t look(const Render3dJob& J, uint32_t page) {
        if (looked[page] == J.tex_serial) return version[page];
        looked[page] = J.tex_serial;
        const uint8_t* is = page < kTexPages ? J.tex.data() + page * kPage : J.texpal.data() + (page - kTexPages) * kPage;
        uint8_t* was = shadow.data() + page * kPage;
        if (std::memcmp(was, is, kPage)) { std::memcpy(was, is, kPage); version[page] = ++newest; }
        return version[page];
    }
    // f(page) for each page the texture lies on, until f says no; false: it said so
    template <class F> static bool pages(uint64_t key, const Entry& e, F f) {
        const uint32_t fmt = key >> 26 & 7, n = e.texels, addr = ((uint32_t)key & 0xFFFF) << 3;
        static const uint8_t bits[8] = {0, 8, 2, 4, 8, 2, 8, 16}, log2_colours[8] = {0, 5, 2, 4, 8, 0, 3, 0};
        auto round = [&](uint32_t first, uint32_t size, uint32_t at, uint32_t count) {     // (bytes, in a memory that goes round)
            count = std::min(count, size);
            while (count) {
                const uint32_t part = std::min(count, size - at);
                for (uint32_t p = at / kPage; p <= (at + part - 1) / kPage; ++p) if (!f(first + p)) return false;
                count -= part;
                at = 0;
            }
            return true;
        };
        if (!round(0, kTex, addr, n / 8 * bits[fmt])) return false;
        if (fmt == 7) return true;
        if (fmt != 5) return round(kTexPages, kPal, first_colour(key) * 2, 2u << log2_colours[fmt]);
        for (uint32_t blk = addr >> 2, left = n / 16; left;) {  // (the blocks' halfwords: by the slot the block is in)
            blk &= 0x1FFFF;
            const uint32_t part = std::min(left, 0x8000 - (blk & 0x7FFF));
            if (!round(0, kTex, info(blk), part * 2)) return false;
            blk += part;
            left -= part;
        }
        for (uint16_t p : e.pages) if (!f(kTexPages + p)) return false;
        return true;
    }
    bool same(const Render3dJob& J, uint64_t key, const Entry& e) {
        return pages(key, e, [&](uint32_t p) { return look(J, p) <= e.version; });
    }

    // ---- a texture ----
    uint32_t find(const Render3dJob& J, uint64_t key) {
        auto it = known.find(key);
        if (it != known.end()) {
            Entry& e = it->second;
            if (e.missed == jobs) { missing = OLDER_TIME; return kNone; }
            if (e.done) {                                       // (nothing of it made yet: nothing to hold to the memory)
                const uint64_t t = clock ? clock() : 0;
                const bool still = e.serial == J.tex_serial || same(J, key, e);
                if (clock) count.compare += clock() - t;
                if (still) {
                    e.serial = J.tex_serial;
                    e.version = newest;                         // (all its pages are looked at: none is newer than now)
                    if (e.whole()) { ++count.hits; return drawn(e); }
                } else {
                    ++count.changed;
                    // (one that changes again and again before it is done would take the others' time: left for longer and longer)
                    if (!e.whole()) e.until = jobs + (1u << std::min(e.upset++, 6u));
                    e.done = 0;
                    forget_pages(e);
                }
            }
            if (!e.done && e.used && !past(e.used)) {           // (the GPU may still be at the old one: another place)
                if (made >= kFrameTexels) { missing = OLDER_TIME; return kNone; }
                if (known.size() + old.size() >= kEntries) return kNone;
                old.push_back({e.at, e.texels, e.used});
                e.used = 0;
                if ((e.at = room(e.texels, key)) == kNone) { known.erase(key); return kNone; }
            }
            return go_on(J, key, e);
        }
        if (made >= kFrameTexels) { missing = OLDER_TIME; return kNone; }
        if (known.size() + old.size() >= kEntries) {
            if (crowded == jobs) return kNone;                  // (looked through once in a job)
            crowded = jobs;
            evict(kEntries / 8, 0, key);
            if (known.size() + old.size() >= kEntries) return kNone;
        }
        const uint32_t place = room(texels(key), key);
        if (place == kNone) return kNone;
        ++count.fresh;
        Entry& e = known[key];
        e.at = place;
        e.texels = texels(key);
        return go_on(J, key, e);
    }
    // as much more of it as this frame has time for; one that is larger than a frame's whole takes half of it a job
    uint32_t go_on(const Render3dJob& J, uint64_t key, Entry& e) {
        uint32_t may = made < kFrameTexels ? kFrameTexels - made : 0;
        if (e.texels > kFrameTexels) may = std::min(may, kFrameTexels / 2);
        if (e.until > jobs) may = 0;
        const uint32_t step = 32u << (key >> 20 & 7);           // (four rows: a row of blocks)
        const uint32_t n = std::min(e.texels - e.done, may / step * step);
        if (n) {
            const uint64_t t = clock ? clock() : 0;
            decode(J, key, e, n);
            made += n;
            count.texels += n;
            e.serial = J.tex_serial;
            e.version = newest;
            if (clock) count.decode += clock() - t;
        }
        if (!e.whole()) { e.missed = jobs; missing = OLDER_TIME; return kNone; }
        e.upset = 0;
        return drawn(e);
    }
    uint32_t drawn(Entry& e) {
        e.used = now;
        last_full = e.full;
        last_part = e.part;
        return e.at;
    }
    void forget_pages(Entry& e) { page_numbers -= e.pages.capacity(); std::vector<uint16_t>().swap(e.pages); }

    // ---- the GPU's memory ----
    bool past(uint64_t used) const { return used < oldest; }
    void give(uint32_t at, uint32_t n) {
        taken -= n;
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
        taken_most = std::max(taken_most, taken += n);
        return at;
    }
    uint32_t room(uint32_t n, uint64_t but) {
        const uint32_t at = take(n);
        if (at != kNone || full == jobs) return at;
        full = jobs;                                            // (looked through once in a job)
        return evict(0, n, but);
    }
    // The longest unused go, a half of those the GPU is done with or `least`, and more until n words are free; not `but`.
    uint32_t evict(size_t least, uint32_t n, uint64_t but) {
        std::vector<std::pair<uint64_t, uint64_t>> by_age;
        for (const auto& [key, e] : known) if (past(e.used) && key != but && e.missed != jobs) by_age.push_back({e.used, key});
        std::sort(by_age.begin(), by_age.end());
        const size_t some = least ? least : by_age.size() / 2;
        for (size_t i = 0; i < by_age.size(); ++i) {
            if (i >= some) {
                if (!n) return kNone;
                if (const uint32_t at = take(n); at != kNone) return at;
            }
            Entry& e = known[by_age[i].second];
            give(e.at, e.texels);
            forget_pages(e);
            known.erase(by_age[i].second);
            ++count.evicted;
        }
        return n ? take(n) : kNone;
    }

    // The rows from texel `from` on, n texels: a byte each, seen from `some` on and of alpha 31 from `all` on.
    static void boxes(const uint8_t* tex, uint32_t addr, int wide, int from, int n, uint8_t some, uint8_t all, Entry& e) {
        uint8_t row[1024];
        for (int y = from / wide; n > 0; ++y, n -= wide, addr += (uint32_t)wide) {
            const uint32_t a = addr & (kTex - 1), first = std::min((uint32_t)wide, kTex - a);
            std::memcpy(row, tex + a, first);
            std::memcpy(row + first, tex, (uint32_t)wide - first);
            auto ends = [&](TexelBox& b, auto is) {
                int l = 0, r = wide - 1;
                while (l < wide && !is(row[l])) ++l;
                if (l == wide) return;
                while (!is(row[r])) --r;
                b.row(y, l, r);
            };
            ends(e.full, [&](uint8_t v) { return v >= all; });
            ends(e.part, [&](uint8_t v) { return v >= some && v < all; });
        }
    }

    // ---- the formats ----
    static uint32_t word(uint32_t c, uint32_t alpha) {
        auto six = [](uint32_t v) { return 2 * v + (v ? 2 : 1); };
        return six(c & 31) | six(c >> 5 & 31) << 8 | six(c >> 10 & 31) << 16 | alpha << 24;
    }
    // the next n texels of it, whole rows (4x4: of blocks); its pages are looked at first, as they are read
    void decode(const Render3dJob& J, uint64_t key, Entry& e, uint32_t n) {
        if (!e.done) pages(key, e, [&](uint32_t p) { look(J, p); return true; });
        const uint8_t *tex = J.tex.data(), *texpal = J.texpal.data();
        const uint32_t fmt = key >> 26 & 7, addr = ((uint32_t)key & 0xFFFF) << 3, first = first_colour(key), from = e.done;
        uint32_t* out = base + e.at + from;
        if (!e.done) e.full = e.part = TexelBox{};
        e.done += n;
        auto colour = [&](uint32_t i) { i = i >= kPal / 2 ? i - kPal / 2 : i; return (uint32_t)(texpal[2 * i] | texpal[2 * i + 1] << 8); };
        if (fmt == 5) {
            const uint32_t wide = 8u << (key >> 20 & 7);
            std::bitset<kPages - kTexPages> named;
            for (uint16_t p : e.pages) named[p] = true;
            const size_t before = named.count();
            uint32_t rows[4][1024];                             // (the GPU's memory is written in order)
            for (uint32_t left = n / wide, blk = (addr >> 2) + from / 16; left; left -= 4) {
                for (uint32_t x = 0; x < wide; x += 4, ++blk) {
                    const uint8_t *t = tex + ((blk & 0x1FFFF) << 2), *h = tex + info(blk & 0x1FFFF);
                    const uint32_t pw = h[0] | h[1] << 8, mode = pw >> 14, at = first + ((pw & 0x3FFF) << 1), many = mode & 1 ? 2 : 4;
                    named[at * 2 % kPal / kPage] = named[(at + many - 1) * 2 % kPal / kPage] = true;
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
            if (const size_t all = named.count(); all != before) {
                forget_pages(e);
                e.pages.reserve(all);
                for (uint32_t p = 0; p < named.size(); ++p) if (named[p]) { e.pages.push_back((uint16_t)p); look(J, kTexPages + p); }
                page_numbers_most = std::max(page_numbers_most, page_numbers += e.pages.capacity());
            }
            return;
        }
        if (fmt == 7) {
            for (uint32_t i = 0; i < n; ++i) { const uint8_t* p = tex + ((addr + 2 * (from + i)) & (kTex - 1)); const uint32_t c = p[0] | p[1] << 8; out[i] = word(c, c >> 15 ? 31 : 0); }
            return;
        }
        if (fmt == 1 || fmt == 6) boxes(tex, addr + from, (int)(8u << (key >> 20 & 7)), (int)from, (int)n, fmt == 1 ? 0x20 : 0x08, fmt == 1 ? 0xE0 : 0xF8, e);
        uint32_t is[256];                                       // what each byte, or each index, comes to
        const uint32_t bits = fmt == 2 ? 2 : fmt == 3 ? 4 : 8, all = 1u << bits;
        for (uint32_t x = 0; x < all; ++x) {
            const uint32_t i = fmt == 1 ? x & 31 : fmt == 6 ? x & 7 : x;
            const uint32_t alpha = fmt == 1 ? (x >> 5) * 4 + (x >> 6) : fmt == 6 ? x >> 3 : x || !(key >> 29 & 1) ? 31 : 0;
            is[x] = word(colour(first + i), alpha);
        }
        for (uint32_t i = 0, a = addr + from / 8 * bits; i < n; ++a)
            for (uint32_t b = tex[a & (kTex - 1)], k = 0; k < 8; k += bits) out[i++] = is[b >> k & (all - 1)];
    }
};
