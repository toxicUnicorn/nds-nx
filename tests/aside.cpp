// The thread that makes a frame's picture while the game goes on (platform/switch/aside.h), with a game and a picture made up:
// the job and the pixels are changed as the display's hooks allow, and each picture must be of one frame alone. Run under
// ThreadSanitizer too (tests/aside.py), which sees what is read and written at once without an order.
#include "../platform/switch/aside.h"
#include <cstdio>
#include <sys/syscall.h>
#include <unistd.h>
#include <vector>

static Aside& aside = *new Aside;                      // (never destroyed: the thread left behind at the end may still be in it)
static std::vector<int> job(2000), pixels(20000);
static int made, wrong, shared, slow;                   // shared: the display's own state, whoever has it

static std::atomic<bool> lost;                         // it is gone in the middle of a picture
static std::atomic<int> looked;

static void picture() {
    if (lost) { aside.gone(); syscall(SYS_exit, 0); }
    const int f = job[0];
    for (int v : job) wrong += v != f;
    if (slow) std::this_thread::sleep_for(std::chrono::microseconds(slow));
    aside.reached(Aside::JOB);
    for (int v : pixels) wrong += v != f;
    aside.reached(Aside::PIXELS);
    if (slow) std::this_thread::sleep_for(std::chrono::microseconds(slow));
    ++made;
    shared += f;
}

#if defined(__SANITIZE_THREAD__)
static const bool kGone = false;                       // (it does not know a thread that goes without a word)
#else
static const bool kGone = true;
#endif

int main() {
    int bad = 0;
    auto check = [&](bool ok, const char* what) { if (!ok) { ++bad; std::printf("FAILED: %s\n", what); } };
    check(aside.wait(Aside::DONE) && aside.is(Aside::DONE) && !aside.mine(), "with no thread nothing is waited for");
    static bool begun;
    check(aside.start(picture, [] { begun = true; }), "a thread");
    int sum = 0;
    const int frames = 600;
    for (int f = 1; f <= frames; ++f) {
        aside.wait(Aside::JOB);
        for (int& v : job) v = f;
        aside.wait(Aside::PIXELS);
        for (int& v : pixels) v = f;
        aside.wait(Aside::DONE);
        check(made == f - 1 && shared == sum, "the last picture is made, and its state is seen");
        slow = f % 97 ? 0 : 300;
        sum += f;
        aside.give();
    }
    aside.wait(Aside::DONE);
    check(begun, "what a thread begins with");
    check(made == frames && !wrong, "each picture of one frame alone");
    slow = 200000;
    aside.give(Aside::PIXELS);
    check(aside.wait(Aside::PIXELS, 1) && !aside.is(Aside::DONE), "the rest of a picture: what it does not read is not waited for");
    check(!aside.wait(Aside::DONE, 20), "a wait with an end ends");
    check(aside.stop(5000) && !aside.on() && made == frames + 1, "stopped once the picture is made");
    check(aside.stop(10), "none to stop");
    check(aside.start(picture, nullptr) && aside.on(), "begun again");
    slow = 0;
    aside.give();
    check(aside.stop(5000) && made == frames + 2, "and the picture asked for before the end is made");
    aside.start(picture, nullptr);
    slow = 300000;
    aside.give();
    check(!aside.stop(20), "one that does not end is left, and said to be");
    std::this_thread::sleep_for(std::chrono::milliseconds(900));
    check(aside.is(Aside::DONE) && made == frames + 3, "and once it does, its picture is whole");
    // it breaks down for good: those that wait are told, and what else has to be looked at meanwhile is
    if (kGone) {
        aside.between = [] { ++looked; };
        aside.start(picture, nullptr);
        slow = 200000;
        aside.give();
        check(aside.wait(Aside::DONE) && looked > 1, "looked at what else may have happened while it waits");
        lost = true;
        aside.give();
        check(!aside.wait(Aside::DONE) && !aside.wait(Aside::DONE, 5000), "a thread that is gone is not waited for");
        check(!aside.stop(5000), "nor as it is stopped, and that is said");
    }
    std::printf("aside: %d pictures, %d failed\n", made, bad);
    return bad != 0;
}
