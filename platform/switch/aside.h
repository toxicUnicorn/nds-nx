// nds-nx — a frame's picture made by a thread of its own while the game goes on with the next frame: the game's thread asks
// for it (give) and waits only where it would write over what the other still reads, or needs what it makes.
//
// The stages of one picture, in their order: JOB, the 3D's job is read; PIXELS, the 2D's pixels are; DONE, all of it, given to
// the GPU. Whoever has waited for DONE has the display's state to itself until the next give. (Nothing of the console in
// here: tests/aside.cpp runs it on the PC.)
#pragma once
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <mutex>
#include <system_error>
#include <thread>

class Aside {
public:
    enum Stage { GIVEN, JOB, PIXELS, DONE };
    // work: a picture made, `reached` called on the way; begins: on the new thread, before all else. False: no thread to be had
    bool start(void (*work)(), void (*begins)()) {
        if (on()) return true;
        quit_ = false;
        work_ = work;
        try {
            t_ = std::thread([this, begins] { if (begins) begins(); run(); });
        } catch (const std::system_error&) { return false; }
        id_ = t_.get_id();
        return true;
    }
    bool on() const { return t_.joinable(); }
    bool mine() const { return on() && std::this_thread::get_id() == id_; }        // is this that thread?
    // The next picture, or the rest of one that needs less: so much of it is done already. (The one before is DONE.)
    void give(Stage from = GIVEN) {
        { std::lock_guard<std::mutex> l(m_); stage_.store(from, std::memory_order_relaxed); asked_ = true; }
        cv_.notify_all();
    }
    // On the thread: this much is done.
    void reached(Stage s) {
        { std::lock_guard<std::mutex> l(m_); stage_.store(s, std::memory_order_release); }
        cv_.notify_all();
    }
    bool is(Stage s) const { return stage_.load(std::memory_order_acquire) >= s; }
    // Until that much is done. False: not within so many milliseconds (0: however long it takes)
    bool wait(Stage s, int ms = 0) {
        if (is(s) || !on() || mine()) return true;
        std::unique_lock<std::mutex> l(m_);
        if (ms) return cv_.wait_for(l, std::chrono::milliseconds(ms), [&] { return is(s); });
        cv_.wait(l, [&] { return is(s); });
        return true;
    }
    // The picture begun is finished, and the thread ends. False: it does not (the GPU stands still), or it is the one that
    // asks (it crashed): then what it uses must stay.
    bool stop(int ms) {
        if (!on()) return true;
        if (mine()) return false;
        const bool done = wait(DONE, ms);
        { std::lock_guard<std::mutex> l(m_); quit_ = true; }
        cv_.notify_all();
        if (done) t_.join(); else t_.detach();        // (should it end after all, it goes: one that waited on here would keep the program from its end)
        return done;
    }

private:
    void run() {
        for (;;) {
            {
                std::unique_lock<std::mutex> l(m_);
                cv_.wait(l, [&] { return asked_ || quit_; });
                if (!asked_) return;
                asked_ = false;
            }
            work_();
            reached(DONE);
        }
    }
    std::thread t_;
    std::thread::id id_;
    std::mutex m_;
    std::condition_variable cv_;
    std::atomic<int> stage_{DONE};
    bool asked_ = false, quit_ = false;
    void (*work_)() = nullptr;
};
