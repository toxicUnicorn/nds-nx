// ndskit runtime — input from a script, for headless runs: buttons and the
// stylus at given VBlanks.
//
//     --input "VBL:BUTTONS[:FRAMES],VBL:tap:X:Y[:FRAMES],..."
//
// BUTTONS are DS names joined by '+' (A B X Y L R START SELECT UP DOWN LEFT
// RIGHT); a tap holds the stylus at (X, Y) of the lower screen; VBL:drag:X:Y:X2:Y2[:FRAMES]
// moves it from one point to the other (a stroke: a signature, a swipe). Each lasts
// FRAMES VBlanks (9 by default, about the oracle's 0.15 s press).
#include "nds.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <vector>

void spi_set_pen(bool down, int x, int y);

struct Press { uint64_t from, to; uint32_t keys; bool tap; int x, y, x2, y2; };
static std::vector<Press> g_script;

static uint32_t key_bit(const std::string& k) {
    static const char* names[] = {"A", "B", "SELECT", "START", "RIGHT", "LEFT", "UP", "DOWN", "R", "L", "X", "Y"};
    for (int i = 0; i < 12; ++i)
        if (k == names[i]) return 1u << i;              // bits 10, 11: X and Y (EXTKEYIN 0, 1)
    nds_fatal("input: no button %s", k.c_str());
}

void input_parse(const std::string& s) {
    std::stringstream ss(s);
    std::string item;
    while (std::getline(ss, item, ',')) {
        if (item.empty()) continue;
        std::vector<std::string> f;
        std::stringstream is(item);
        std::string x;
        while (std::getline(is, x, ':')) f.push_back(x);
        if (f.size() < 2) nds_fatal("input: %s is not VBL:WHAT", item.c_str());
        Press p{};
        p.from = std::strtoull(f[0].c_str(), nullptr, 10);
        size_t dur = 2;
        if (f[1] == "tap") {
            if (f.size() < 4) nds_fatal("input: %s: tap:X:Y", item.c_str());
            p.tap = true; p.x = std::atoi(f[2].c_str()); p.y = std::atoi(f[3].c_str());
            p.x2 = p.x; p.y2 = p.y;
            dur = 4;
        } else if (f[1] == "drag") {
            if (f.size() < 6) nds_fatal("input: %s: drag:X:Y:X2:Y2", item.c_str());
            p.tap = true; p.x = std::atoi(f[2].c_str()); p.y = std::atoi(f[3].c_str());
            p.x2 = std::atoi(f[4].c_str()); p.y2 = std::atoi(f[5].c_str());
            dur = 6;
        } else {
            std::stringstream ks(f[1]);
            std::string k;
            while (std::getline(ks, k, '+')) p.keys |= key_bit(k);
        }
        p.to = p.from + (f.size() > dur ? std::strtoull(f[dur].c_str(), nullptr, 10) : 9);
        g_script.push_back(p);
    }
}

static uint64_t g_vbl;                              // the VBlanks so far
static FILE* g_rec;
static bool g_rec_dirty;

// At each VBlank: what is held now.
void input_vblank(uint64_t vbl) {
    g_vbl = vbl;
    if (g_rec_dirty && vbl % 60 == 0) input_record_flush();   // (to the card once a second, not at each change)
    if (g_script.empty()) return;
    uint32_t keys = 0;
    bool pen = false;
    int x = 0, y = 0;
    for (const Press& p : g_script) {
        if (vbl < p.from || vbl >= p.to) continue;
        keys |= p.keys;
        if (p.tap) {
            const int64_t at = (int64_t)(vbl - p.from), n = (int64_t)std::max<uint64_t>(p.to - p.from - 1, 1);
            pen = true;
            x = (int)(p.x + (p.x2 - p.x) * at / n);
            y = (int)(p.y + (p.y2 - p.y) * at / n);
        }
    }
    uint16_t k = (uint16_t)(~keys & 0x3FF);
    uint16_t ext = (uint16_t)(0x7F & ~((keys >> 10) & 3) & ~(pen ? 0x40 : 0));
    mmio_set_keys(k, ext);
    spi_set_pen(pen, x, y);
}

// ---- a session's input, kept and played again ------------------------------------------------
void input_record(const std::string& dir) {
    const std::string f = dir + "/input.txt";
    std::remove((f + ".prev").c_str());
    std::rename(f.c_str(), (f + ".prev").c_str());
    g_rec = std::fopen(f.c_str(), "w");
    if (!g_rec) { nds_note("input: %s cannot be written: this session's input is not kept", f.c_str()); return; }
    static char buf[4096];
    std::setvbuf(g_rec, buf, _IOFBF, sizeof buf);
    std::fprintf(g_rec, "nds-input 1\n");
    g_rec_dirty = true;
}

void input_record_flush() {
    if (g_rec && std::fflush(g_rec) != 0) {        // (the card full, or gone: said once, the rest not kept)
        nds_note("input: input.txt cannot be written: this session's input is not kept whole");
        std::fclose(g_rec);
        g_rec = nullptr;
    }
    g_rec_dirty = false;
}

void input_host(uint16_t keys, uint16_t ext, bool pen, int x, int y) {
    static uint16_t was_keys = 0x3FF, was_ext = 0x7F;
    static bool was_pen;
    static int was_x = -1, was_y = -1;
    mmio_set_keys(keys, ext);
    spi_set_pen(pen, x, y);
    if (!pen) x = y = 0;
    if (!g_rec || (keys == was_keys && ext == was_ext && pen == was_pen && x == was_x && y == was_y)) return;
    was_keys = keys; was_ext = ext; was_pen = pen; was_x = x; was_y = y;
    std::fprintf(g_rec, "%llu %03X %02X %d %d %d\n", (unsigned long long)g_vbl, keys, ext, pen ? 1 : 0, x, y);
    g_rec_dirty = true;
}

struct Held { uint64_t vbl; uint16_t keys, ext; bool pen; int x, y; };
static std::vector<Held> g_replay;
static size_t g_replay_next;

bool input_replay(const std::string& file) {
    FILE* f = std::fopen(file.c_str(), "r");
    if (!f) return false;
    // its first line "nds-input 1", then a change a line, in the order of the frames; anything else: not taken
    char line[128];
    auto chomp = [](char* l) { size_t n = std::strlen(l); while (n && (l[n - 1] == '\n' || l[n - 1] == '\r')) l[--n] = 0; };
    bool ok = std::fgets(line, sizeof line, f) && (chomp(line), !std::strcmp(line, "nds-input 1"));
    int n = 0;
    while (ok && std::fgets(line, sizeof line, f)) {
        unsigned long long v;
        unsigned k, e;
        int p, x, y, end = 0;
        ++n;
        chomp(line);                                    // (a copy made on Windows: CR LF)
        ok = std::sscanf(line, "%llu %x %x %d %d %d%n", &v, &k, &e, &p, &x, &y, &end) == 6 && line[end] == 0 &&
             k <= 0x3FF && e <= 0x7F && (p == 0 || p == 1) && x >= 0 && x < 256 && y >= 0 && y < 192 &&
             (g_replay.empty() || v >= g_replay.back().vbl);
        if (ok) g_replay.push_back({v, (uint16_t)k, (uint16_t)e, p != 0, x, y});
        else std::fprintf(stderr, "input: %s, line %d: not a change of what is held\n", file.c_str(), n + 1);
    }
    std::fclose(f);
    return ok;
}

void input_replay_frame() {
    for (; g_replay_next < g_replay.size() && g_replay[g_replay_next].vbl <= g_vbl; ++g_replay_next) {
        const Held& h = g_replay[g_replay_next];
        mmio_set_keys(h.keys, h.ext);
        spi_set_pen(h.pen, h.x, h.y);
    }
}
