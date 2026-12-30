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
#include "rt.h"
#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <sstream>
#include <vector>
#include <dirent.h>
#include <sys/stat.h>
#ifdef _WIN32
#include <direct.h>
#endif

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
static uint64_t g_session;

// The logs of the sessions before the last two: DIR/logs/0001.txt and on, by the order they were played, the last
// kLogs of them (a series of measurements is copied from the card once, at its end). With no such folder to be had:
// DIR/log-0001.txt and on. False: `from` is still where it was.
static const size_t kLogs = 50;
static bool keep_log_in(const std::string& folder, const char* before, const std::string& from) {
    std::vector<unsigned> have;
    DIR* d = opendir(folder.c_str());
    if (!d) return false;
    const size_t skip = std::strlen(before);
    while (const dirent* e = readdir(d)) {
        unsigned n;
        int end = 0;
        if (std::strncmp(e->d_name, before, skip)) continue;
        const char* s = e->d_name + skip;
        if (*s >= '0' && *s <= '9' && std::sscanf(s, "%u.txt%n", &n, &end) == 1 && end && !s[end] && n < 1000000) have.push_back(n);
    }
    closedir(d);
    std::sort(have.begin(), have.end());
    auto at = [&](unsigned n) { char s[24]; std::snprintf(s, sizeof s, "%04u.txt", n); return folder + "/" + before + s; };
    if (std::rename(from.c_str(), at(have.empty() ? 1 : have.back() + 1).c_str())) return false;
    for (size_t k = 0; k + kLogs < have.size() + 1; ++k) std::remove(at(have[k]).c_str());
    return true;
}

bool session_begin(const std::string& dir, uint64_t id) {
    g_session = id;
    const std::string old = dir + "/log.txt.prev", logs = dir + "/logs";
    bool kept = true;
    struct stat there;
    if (stat(old.c_str(), &there) == 0) {
#ifdef _WIN32
        _mkdir(logs.c_str());
#else
        mkdir(logs.c_str(), 0777);
#endif
        kept = keep_log_in(logs, "", old) || keep_log_in(dir, "log-", old);
    }
    for (const char* n : {"log.txt", "input.txt", "session.sav"}) {
        const std::string f = dir + "/" + n;
        std::remove((f + ".prev").c_str());         // (gone also when the session before has no such file)
        std::rename(f.c_str(), (f + ".prev").c_str());
    }
    return kept;
}

// A file's length and CRC; false when it cannot be read whole.
static bool file_sum(const std::string& path, size_t& len, uint32_t& crc) {
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    static uint8_t buf[4096];
    len = 0; crc = 0;
    for (size_t n; (n = std::fread(buf, 1, sizeof buf, f)) > 0; len += n) crc = nds_crc32(buf, n, crc);
    const bool ok = !std::ferror(f);
    std::fclose(f);
    return ok;
}

// What session.sav is, for the log. It is taken for the save the session starts with only when it is the same: the
// session before's may still lie there (it could not be set aside), a copy may have failed.
static std::string session_save(const std::string& dir, const std::string& save) {
    const std::string at = dir + "/session.sav";
    size_t n, m;
    uint32_t a, b;
    if (save.empty()) {
        std::remove(at.c_str());                    // (another session's, if any: this one has none)
        if (FILE* f = std::fopen(at.c_str(), "rb")) { std::fclose(f); return "session.sav not known (another session's could not be removed)"; }
        return "no session.sav";
    }
    if (!file_sum(save, n, a) || !file_sum(at, m, b) || n != m || a != b) return "session.sav not known (the save could not be copied)";
    char s[64];
    std::snprintf(s, sizeof s, "session.sav %zu bytes, crc32 %08X", m, b);
    return s;
}

void input_record(const std::string& dir, const std::string& save) {
    const std::string f = dir + "/input.txt";
    g_rec = std::fopen(f.c_str(), "w");
    if (!g_rec) { nds_note("recording: none (%s cannot be written)", f.c_str()); return; }
    static char buf[4096];
    std::setvbuf(g_rec, buf, _IOFBF, sizeof buf);
    std::fprintf(g_rec, "nds-input 1\n# session %016llx\n", (unsigned long long)g_session);
    nds_note("recording: input.txt; %s", session_save(dir, save).c_str());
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
    // its first line "nds-input 1", then a change a line, in the order of the frames ('#': a comment, the session's
    // number); anything else: not taken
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
        if (line[0] == '#') continue;
        ok = std::sscanf(line, "%llu %x %x %d %d %d%n", &v, &k, &e, &p, &x, &y, &end) == 6 && line[end] == 0 &&
             k <= 0x3FF && e <= 0x7F && (p == 0 || p == 1) && x >= 0 && x < 256 && y >= 0 && y < 192 &&
             (g_replay.empty() || v >= g_replay.back().vbl);
        if (ok) g_replay.push_back({v, (uint16_t)k, (uint16_t)e, p != 0, x, y});
        else std::fprintf(stderr, "input: %s, line %d: not a change of what is held\n", file.c_str(), n + 1);
    }
    if (std::ferror(f)) ok = false;                     // (a part of a session is not a session)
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
