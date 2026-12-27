// nds-nx — what the console says when it stops the GPU's work: the kind of the fault, in words for log.txt. deko3d asks the
// console for it, keeps only that there was one, and its next call ends the program with nothing told (2359-0001); see
// display_dk.cpp, queue_check. No GPU in here: tests/display.cpp gives its own.
#pragma once
#include "gpu_time.h"
#include <cstdint>
#include <cstdio>
#include <string>
#include <vector>

struct GpuFault {
    bool told = false, known = false;                   // the console told of a fault; ... and gave its details
    uint32_t notice = 0;                                // the notice's number (libnx: NvNotificationType)
    uint32_t type = 0, info[5] = {};                    // the details (libnx: NvError)
};

// (the fields as deko3d's own debug build reads them, gpu_error.cpp)
inline std::string fault_words(const GpuFault& f) {
    if (!f.told) return "the console did not say why";
    char t[200], n[64];
    const char* name = f.notice == 8 ? "idle timeout" : f.notice == 13 ? "graphics error" : f.notice == 24 ? "semaphore timeout" :
                       f.notice == 25 ? "illegal method" : f.notice == 31 ? "memory fault" : f.notice == 32 ? "command fetch error" :
                       f.notice == 43 ? "channel reset" : f.notice == 80 ? "commands damaged" : "unknown";
    std::snprintf(n, sizeof n, "notice %u, %s", f.notice, name);
    if (!f.known) std::snprintf(t, sizeof t, "no details (%s)", n);
    else switch (f.type) {
        case 0: std::snprintf(t, sizeof t, "no details (%s)", n); break;
        case 1: std::snprintf(t, sizeof t, "page fault, a %s at %02X%08X, info %08X (%s)", f.info[3] == 2 ? "write" : "read", f.info[1], f.info[2], f.info[0], n); break;
        case 2: std::snprintf(t, sizeof t, "a command it does not take, %04X:%03X = %08X, irq %08X, data %08X %04X (%s)", f.info[4], (f.info[1] & 0xFFFF) / 4,
                              f.info[3], f.info[0], f.info[2], f.info[1] >> 16, n); break;
        case 3: std::snprintf(t, sizeof t, "a list of commands refused (%s)", n); break;
        case 4: std::snprintf(t, sizeof t, "timeout (%s)", n); break;
        default: std::snprintf(t, sizeof t, "kind %u, %08X %08X %08X %08X %08X (%s)", f.type, f.info[0], f.info[1], f.info[2], f.info[3], f.info[4], n);
    }
    return t;
}

// A list the GPU was given and was not seen to finish. ended: the passes whose end it wrote (-1: nothing was measured).
struct GpuLeft { GpuList list; int ended = -1; };
inline std::string left_words(std::vector<GpuLeft> left) {
    if (left.empty()) return "no picture was being drawn";
    std::sort(left.begin(), left.end(), [](const GpuLeft& a, const GpuLeft& b) { return a.list.sent < b.list.sent; });
    std::string s = "not done: ";
    for (const GpuLeft& l : left) {
        char t[160];
        std::snprintf(t, sizeof t, "%s%s of VBlank %llu at %dx", &l == &left[0] ? "" : "; ", l.list.capture ? "the 3D for a capture" : "the picture",
                      (unsigned long long)l.list.frame, l.list.scale);
        s += t;
        if (l.ended < 0) continue;
        s += l.ended ? std::string(" (its last pass done: ") + pass_name(l.list.pass[l.ended - 1]) + ")" : " (no pass of it done)";
    }
    return s;
}
