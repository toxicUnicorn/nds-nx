// tests/log_writer.py's program: platform/switch/log_writer.h, given lines by three threads at once while each write takes as
// long as the console's card does; and a card that stands still.
#include "../platform/switch/log_writer.h"
#include <algorithm>
#include <cstdlib>
#include <string>
#include <vector>

static std::string g_card, g_late;                  // what is on it, and in the other file
static std::mutex g_m;
static std::atomic<int> g_writes{0}, g_ms{2};
static ssize_t card(int file, const void* p, size_t n) {
    ++g_writes;
    std::this_thread::sleep_for(std::chrono::milliseconds(g_ms.load()));
    std::lock_guard<std::mutex> l(g_m);
    (file == 2 ? g_late : g_card).append((const char*)p, n);
    return (ssize_t)n;
}
static int bad;
static void check(bool ok, const char* what) { if (!ok) { ++bad; std::printf("FAILED: %s\n", what); } }
static double ms_of(std::chrono::steady_clock::time_point t) { return std::chrono::duration<double>(std::chrono::steady_clock::now() - t).count() * 1000; }

int main() {
    {
        LogWriter& w = *new LogWriter;
        w.writes = card;
        check(!w.put("x\n", 2), "not begun: the caller writes itself");
        check(w.start(1, nullptr), "it begins");
        const int kLines = 150;
        auto t = std::chrono::steady_clock::now();
        std::vector<std::thread> all;
        for (int who = 0; who < 3; ++who)
            all.emplace_back([&, who] {
                for (int k = 0; k < kLines; ++k) {
                    std::string s = std::to_string(who) + " " + std::to_string(k) + std::string((size_t)(k * 7 % 90), '.') + "\n";
                    check(w.put(s.data(), s.size()), "a line is taken");
                }
            });
        for (auto& a : all) a.join();
        check(ms_of(t) < 100, "those that give do not wait for the card");
        // (one more as the thread is in a write, which is long, and the end at once behind it)
        g_ms = 60;
        for (int k = kLines; k < kLines + 2; ++k) {
            const std::string s = "0 " + std::to_string(k) + "\n";
            w.put(s.data(), s.size());
            std::this_thread::sleep_for(std::chrono::milliseconds(k == kLines ? 20 : 0));
        }
        std::string over((1u << 18) + 1, 'o');
        over[9] = over[99] = '\n';                  // (two lines, and one without its end)
        check(w.put(over.data(), over.size()), "a line longer than the room: not the caller's to write either");
        check(w.end(20000), "the end");
        g_ms = 2;
        card(1, "after\n", 6);
        check(!w.put("x\n", 2), "ended: the caller writes itself");
        int next[3] = {}, lines = 0;
        size_t at = 0;
        for (size_t e; (e = g_card.find('\n', at)) != std::string::npos; at = e + 1, ++lines) {
            const std::string s = g_card.substr(at, e - at);
            if (s == "after") { check(e + 1 == g_card.size(), "what the caller writes then comes last"); continue; }
            if (s.find("[log: 3 lines were lost") != std::string::npos) continue;
            int who = -1, k = -1;
            check(std::sscanf(s.c_str(), "%d %d", &who, &k) == 2 && who >= 0 && who < 3 && k == next[who]++, "each line whole, each thread's in their order");
        }
        check(lines == 3 * kLines + 4, "and every one, and that one was lost");
    }
    {   // a card that takes five seconds: the room is full, and the end does not wait for it for ever
        g_card.clear();
        g_ms = 5000;
        LogWriter& w = *new LogWriter;
        w.writes = card;
        w.elsewhere = [] { return 2; };
        w.start(1, nullptr);
        w.put("first\n", 6);
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
        g_ms = 0;                                   // (what is written after that goes at once)
        const std::string big(100000, 'b');
        auto t = std::chrono::steady_clock::now();
        w.put(big.data(), big.size());
        w.put(big.data(), big.size());
        check(ms_of(t) < 100, "there is room");
        w.put(big.data(), big.size());
        check(ms_of(t) > 400 && ms_of(t) < 3000, "none: half a second is waited, no more");
        t = std::chrono::steady_clock::now();
        check(!w.end(300), "a write that stands is not waited for for ever");
        check(ms_of(t) < 1500, "... and the end comes in time");
        size_t b = 0;
        { std::lock_guard<std::mutex> l(g_m); b = (size_t)std::count(g_late.begin(), g_late.end(), 'b'); }
        check(b == 200000 && g_late.find("1 lines were lost") != std::string::npos, "what it still had is in the other file, and what is lost is said");
        check(w.left(), "and that the thread is still there");
        check(w.put("after\n", 6) && g_late.size() > 6 && !g_late.compare(g_late.size() - 6, 6, "after\n"), "what comes then goes there too");
        std::this_thread::sleep_for(std::chrono::milliseconds(5300));
        std::lock_guard<std::mutex> l(g_m);
        check(g_card == "first\n", "the first file has the write it stood in, and no more");
    }
    std::printf("log: %d failed\n", bad);
    std::fflush(stdout);
    std::_Exit(bad != 0);
}
