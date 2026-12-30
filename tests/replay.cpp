// tests/replay.py's: platform/switch/replay.h over a folder, with a game made up here.
//   replay TEST RUN [FRAMES [WRONG_AT WHICH [STOP_AT]]]   (WHICH: 1 the RAM, 2 the 2D, 3 both)
#include "../platform/switch/replay.h"
#include <cstdlib>

int main(int argc, char** argv) {
    auto arg = [&](int i) { return argc > i ? std::strtoull(argv[i], nullptr, 10) : 0ull; };
    Replay r;
    std::string why;
    if (!r.open(argv[1], argv[2], why)) { std::printf("no: %s\n", why.c_str()); return 1; }
    const uint64_t frames = arg(3) ? arg(3) : ~0ull, wrong = arg(4), which = arg(5), stop = arg(6);
    for (uint64_t v = 1; v <= frames; ++v) {
        if (stop && v == stop) r.stopped = true;
        if (!r.frame(v, [&](uint32_t& ram, uint32_t& pic) {
                ram = (uint32_t)v * 3 + (wrong && v >= wrong && which & 1);
                pic = (uint32_t)v * 5 + (wrong && v >= wrong && which & 2);
            })) break;
    }
    std::printf("%s\n", r.verdict().c_str());
}
