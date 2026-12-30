// nds-nx — a recorded run of a game played again on the console, and whether it went the same way (tools/build.py --replay;
// other builds have none of it). Nothing of the console in here: tests/replay.cpp runs it on the PC.
//
// The PC puts into sdmc:/switch/nds-nx/<code>/test/:
//   input.txt      a session's, from the same build: another build's DS time may differ, and the same buttons lead elsewhere
//   session.sav    the save that session began with (none: a new game)
//   settings.ini   the settings of the run (none: as a game never set)
//   end.txt        the VBlank to stop at (none: a second after the last change in input.txt)
//   sums.txt       an earlier run's, which this one is to be the same as (none: nothing is compared)
// While input.txt is there the game plays it, each time in a folder of its own, test/run-0001 and on, with a copy of the
// save: the player's own save, log and recording are neither read nor written. The run's sums.txt: a line for every ten
// seconds of the game, "VBLANK RAM 2D", the CRC-32s of the main memory and of the 2D picture.
#pragma once
#include <cctype>
#include <cerrno>
#include <cinttypes>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <string>
#include <vector>

struct Replay {
    static const uint64_t kEvery = 600;
    struct Sum { uint64_t vbl; uint32_t ram, pic; };
    bool on = false, stopped = false;               // stopped: by the player
    uint64_t end = 0, now = 0;
    std::vector<Sum> want;
    size_t held = 0;                                // sums that were the same
    uint64_t parted = 0;                            // the first VBlank that was not (0: none), and what
    const char* what = "";

    // test/: false, and why, when it cannot be played as it stands
    bool open(const std::string& test, const std::string& run, std::string& why) {
        // each file whole, line by line, or none of it: a card that stops reading is not the end of a file
        unsigned long long v = 0;
        int n;
        std::vector<std::string> lines;
        if (!read(test + "/input.txt", lines, why)) return false;
        if (lines.empty()) { why = "no input.txt"; return false; }
        for (const std::string& l : lines)
            if (std::isdigit((unsigned char)l[0]) && std::sscanf(l.c_str(), "%18llu %*x %*x %*d", &v) == 1) end = v + 60;
        if (!read(test + "/end.txt", lines, why)) return false;
        if (!lines.empty()) {
            if (!std::isdigit((unsigned char)lines[0][0]) || std::sscanf(lines[0].c_str(), "%18llu%n", &v, &n) != 1 || lines[0][(size_t)n] || !v || lines.size() > 1) {
                why = "end.txt is not a number of VBlanks";
                return false;
            }
            end = v;
        }
        if (!end) { why = "input.txt has no change, and there is no end.txt"; return false; }
        bool there = false;
        if (!read(test + "/sums.txt", lines, why, &there)) return false;
        for (const std::string& l : lines) {
            unsigned r, p;
            if (!std::isdigit((unsigned char)l[0]) || std::sscanf(l.c_str(), "%18llu %8x %8x%n", &v, &r, &p, &n) != 3 || l[(size_t)n] ||
                v <= (want.empty() ? 0 : want.back().vbl)) { why = "sums.txt is not a run's sums"; return false; }
            want.push_back({v, r, p});
        }
        // (a file with nothing in it is not one that everything agrees with)
        if (there && want.empty()) { why = "sums.txt is not a run's sums"; return false; }
        if (FILE* f = std::fopen((run + "/sums.txt").c_str(), "r")) { std::fclose(f); why = "the run's folder has sums already"; return false; }
        out_ = std::fopen((run + "/sums.txt").c_str(), "w");
        if (!out_) { why = "the run's sums.txt cannot be written"; return false; }
        return on = true;
    }

    // After each frame. sum(ram, pic) works the two out, and is asked only when they are wanted. False: the run is over
    template <class F> bool frame(uint64_t vbl, F&& sum) {
        now = vbl;
        if (vbl / kEvery != last_ / kEvery) {
            uint32_t ram = 0, pic = 0;
            sum(ram, pic);
            if (out_ && (std::fprintf(out_, "%" PRIu64 " %08X %08X\n", vbl, ram, pic) < 0 || std::fflush(out_))) lost_ = true;
            if (next_ < want.size() && !parted) {
                const Sum& w = want[next_++];
                const char* no = w.vbl != vbl ? "the VBlank" : w.ram != ram && w.pic != pic ? "RAM and 2D" : w.ram != ram ? "RAM" : w.pic != pic ? "2D" : nullptr;
                if (no) { parted = vbl; what = no; } else ++held;
            }
        }
        last_ = vbl;
        return !stopped && vbl < end;
    }

    // The log's one line of it, and the file closed. The first word is for programs
    std::string verdict() {
        if (out_ && std::fclose(out_)) lost_ = true;
        out_ = nullptr;
        char s[200];
        const unsigned long long n = now, e = end, p = parted;
        if (parted) std::snprintf(s, sizeof s, "DIVERGED at VBlank %llu: %s; %zu sums before it the same", p, what, held);
        else if (stopped) std::snprintf(s, sizeof s, "STOPPED by the player at VBlank %llu of %llu; %zu of %zu sums the same", n, e, held, want.size());
        else if (now < end) std::snprintf(s, sizeof s, "ENDED EARLY at VBlank %llu of %llu; %zu of %zu sums the same", n, e, held, want.size());
        else if (lost_) std::snprintf(s, sizeof s, "NOT KEPT: sums.txt could not be written whole");
        else if (want.empty()) std::snprintf(s, sizeof s, "PLAYED to VBlank %llu; nothing to compare with", n);
        else if (held < want.size()) std::snprintf(s, sizeof s, "INCOMPLETE: only %zu of %zu sums were reached", held, want.size());
        else std::snprintf(s, sizeof s, "SAME: %zu of %zu sums, to VBlank %llu", held, want.size(), n);
        return s;
    }

private:
    // The lines of a file, empty ones left out; none when there is no such file (there: whether there is). False: it is there
    // and cannot be read
    static bool read(const std::string& path, std::vector<std::string>& lines, std::string& why, bool* there = nullptr) {
        lines.clear();
        errno = 0;
        FILE* f = std::fopen(path.c_str(), "r");
        if (there) *there = f;
        if (!f && errno == ENOENT) return true;
        char line[128];
        while (f && std::fgets(line, sizeof line, f)) {
            size_t n = std::strlen(line);
            while (n && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = 0;
            if (n) lines.push_back(line);
        }
        const bool ok = f && !std::ferror(f);
        if (f) std::fclose(f);
        if (!ok) why = path + " cannot be read";
        return ok;
    }

    FILE* out_ = nullptr;
    size_t next_ = 0;
    uint64_t last_ = 0;
    bool lost_ = false;
};
