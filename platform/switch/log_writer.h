// nds-nx — the log's lines on their way to the card. One takes the card some two milliseconds, and a game that starts eighty
// threads at once, or meets much that is worth a word, has as many in one frame: so they are given to a thread that writes them
// as they come, and the game goes on. What was given is written, in its order, before the program goes on without it (end):
// each end of a run calls that first (g_log_hook's: nds.h). (Nothing of the console in here: tests/log_writer.cpp.)
#pragma once
#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstring>
#include <mutex>
#include <system_error>
#include <thread>
#include <unistd.h>

class LogWriter {
public:
    ssize_t (*writes)(int, const void*, size_t) = [](int f, const void* p, size_t n) -> ssize_t { return ::write(f, p, n); };   // (another in a test)
    int (*elsewhere)() = nullptr;                   // another file, for what is left where the thread stands in a write to the first; -1: none
    // to: where the lines go, past stdio (its lock would stay with a thread that broke down or stands in a write); what the
    // caller has given it before is out. begins: on the new thread, before all else. False: no thread to be had, the caller
    // writes itself
    bool start(int to, void (*begins)()) {
        to_ = to;
        on_ = true;                                 // (before it looks)
        over_ = false;
        try { t_ = std::thread([this, begins] { if (begins) begins(); run(); }); } catch (const std::system_error&) { on_ = false; }
        return on_;
    }
    // A line, or some. False: not taken (it has ended, or never began): the caller writes it. Full: waits for room, half a
    // second at most, then what was given is counted as lost and told.
    bool put(const char* line, size_t n) {
        if (!on_) return after(line, n);
        if (n > kRoom) return lose(line, n);
        std::unique_lock<std::mutex> l(m_, std::try_to_lock);
        for (int k = 0; !l && k < 500 && !l.try_lock(); ++k) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (!l) return on_ ? lose(line, n) : after(line, n); // (one that broke down as it gave a line never lets go)
        for (int k = 0; on_ && kRoom - (given_ - taken_) < n; ++k) {
            if (k == 100) return lose(line, n);
            l.unlock();
            std::this_thread::sleep_for(std::chrono::milliseconds(5));
            for (int m = 0; !l && m < 500 && !l.try_lock(); ++m) std::this_thread::sleep_for(std::chrono::milliseconds(1));
            if (!l) return on_ ? lose(line, n) : after(line, n);
        }
        if (!on_) { l.unlock(); return after(line, n); }
        const size_t at = given_ % kRoom, first = std::min(n, kRoom - at);
        std::memcpy(room_ + at, line, first);
        std::memcpy(room_, line + first, n - first);
        given_ += n;
        l.unlock();
        cv_.notify_one();
        return true;
    }
    // From here on the caller writes: all that was given is on its way before that. False: not all of it is on the card; or a
    // thread that does not come back from it in `ms` is left. Two at once in one file write over one another, so what it still had
    // then goes to another file (elsewhere), and all lines after that. (A card that stands still for good holds the caller too.)
    bool end(int ms = 3000) {
        if (!on_.exchange(false)) return !failed_;
        struct Over { std::atomic<bool>& o; ~Over() { o = true; } } over{over_};
        {   // (it is let go of here, or was never to be had: then the thread cannot go on either, and is left)
            std::unique_lock<std::mutex> l(m_, std::try_to_lock);
            for (int k = 0; !l && k < 500 && !l.try_lock(); ++k) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        }
        if (t_.get_id() == std::this_thread::get_id()) { own_ = true; t_.detach(); left_ = true; return false; }      // (it broke down itself)
        cv_.notify_one();
        for (int k = 0; !done_ && k < ms; ++k) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        const bool done = done_;                    // (given_ stays as it is: nobody gives any more)
        if (done) t_.join(); else {
            late_ = elsewhere ? elsewhere() : -1;
            t_.detach();
            left_ = true;
            if (late_ >= 0) out(late_, taken_, given_); else ++lost_;
        }
        if (lost_) {
            char s[96];
            const int n = std::snprintf(s, sizeof s, "[log: %u lines were lost: the card did not take them in time]\n", lost_.load());
            if (done) { if (writes(to_, s, (size_t)n) < 0) failed_ = true; }
            else straight(s, (size_t)n);
        }
        return done && !failed_;
    }

    bool left() const { return left_; }             // (after end) the thread is still there

private:
    static constexpr size_t kRoom = 1u << 18;
    // (never written by the caller while the thread is at work: two at once in one file write over one another)
    // (one given may be several lines: each is counted, and a last one without its end too)
    bool lose(const char* line, size_t n) {
        lost_ += (unsigned)std::count(line, line + n, '\n') + (n && line[n - 1] != '\n');
        return true;
    }
    // A line that comes as it ends, or later: not beside the thread's last write.
    bool after(const char* line, size_t n) {
        for (int ms = 0; !over_ && !on_ && ms < 5000; ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        return left_ && !own_ && straight(line, n);
    }
    bool straight(const char* line, size_t n) {      // (true: nobody else is to write it either)
        for (ssize_t w = 1; late_ >= 0 && n && w > 0; line += w, n -= (size_t)w)
            if ((w = writes(late_, line, n)) <= 0) { failed_ = true; break; }
        return true;
    }
    void out(int file, size_t from, size_t to) {
        while (from < to) {
            if (file == to_ && left_) return;       // (left as it stood in a write: the rest is not its own any more)
            const size_t at = from % kRoom;
            const auto n = writes(file, room_ + at, std::min(to - from, kRoom - at));
            if (n <= 0) { failed_ = true; return; } // (the card is full, or gone)
            from += (size_t)n;
        }
    }
    void run() {
        std::unique_lock<std::mutex> l(m_);
        for (;;) {
            cv_.wait(l, [&] { return given_ != taken_ || !on_; });
            if (given_ == taken_) break;
            const size_t from = taken_, to = given_;
            l.unlock();
            out(to_, from, to);                     // (nobody writes over it: it is not taken yet)
            l.lock();
            if (left_) return;                      // (not all of it, it may be: the other file has the rest)
            taken_ = to;
        }
        l.unlock();
        done_ = true;
    }
    int to_ = -1, late_ = -1;
    std::thread t_;
    std::mutex m_;
    std::condition_variable cv_;
    std::atomic<size_t> given_{0};                  // bytes, since the start
    std::atomic<size_t> taken_{0};                  // ... and written
    std::atomic<bool> on_{false}, failed_{false}, left_{false}, own_{false}, over_{true};
    std::atomic<bool> done_{false};
    std::atomic<unsigned> lost_{0};
    char room_[kRoom];
};
