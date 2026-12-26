// The cases of tests/code_changes.py: write over code, call it, compare with what memory says now.
//   code_changes DIR MODE                 the cases below, on the first cartridge
//   code_changes DIR MODE SCRIPT LOG      those of a script (scripted(), below), on the second; MODE "interpreted": no
//                                         recompiled code runs. LOG: every step, with what was wanted and what came
// (its own safe points, and otherwise the services of the tests that need no hardware)
#define nds_mmio_read stub_read
#define nds_mmio_write stub_write
#define arm_poll stub_poll
#define arm_code_changed stub_changed
#define arm_call_unknown stub_unknown
#define arm_bad_return stub_bad_return
#include "services_stub.cpp"
#undef nds_mmio_read
#undef nds_mmio_write
#undef arm_poll
#undef arm_code_changed
#undef arm_call_unknown
#undef arm_bad_return
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iterator>
#include <sstream>
#include <string>
#include <vector>

static uint8_t g_vram[0x100];                    // at 0x06800000: a memory g_mem does not hold
uint32_t nds_mmio_read(int, uint32_t a, int size) {
    uint32_t v = 0;
    if (a >> 24 != 6) { std::printf("a read of %08X, where nothing is\n", a); std::exit(1); }   // (code run on into nowhere)
    std::memcpy(&v, g_vram + (a & 0xFFu), (size_t)size);
    return v;
}
void nds_mmio_write(int, uint32_t a, uint32_t v, int size) { if (a >> 24 == 6) std::memcpy(g_vram + (a & 0xFFu), &v, (size_t)size); }

static ArmContext* g_c;
static long g_signals;                           // how often the runtime said that code it held for good was written over
void arm_code_changed() { ++g_signals; if (g_c) g_c->budget = 0; }
void arm_call_unknown(ArmContext& c, uint32_t key) { arm_interpret(c, key); }
static int g_polls;                              // since the call began: one that never ends is told, not waited for
void arm_poll(ArmContext& c) {
    if (++g_polls > 200) { std::printf("a call never ends: ARM%d, lr %08X\n", c.cpu, c.r[14]); std::exit(1); }
    c.budget = 1 << 16;
}
// A jump to a place no analysis knew leaves it in pc, as if returned there: it is interpreted, as machine.cpp does.
void arm_bad_return(ArmContext& c, uint32_t expected) {
    arm_interpret_to(c, c.pc, expected);
    if (c.pc != expected) stub_bad_return(c, expected);
}

static std::string g_dir;
static int g_bad, g_run;
static const uint32_t B = 0x02000000u, OV = 0x02010000u, ITCM = 0x01FF8000u, END = 0xFFFFFFF0u;
static uint32_t ret(uint32_t n) { return 0xE3A00000u | n; }     // mov r0, #n

static void load(int cpu, const char* name, uint32_t at) {
    std::ifstream f(g_dir + "/" + name + ".bin", std::ios::binary);
    std::vector<char> d((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
    nds_mem_write(cpu, at, d.data(), d.size());
}

static void fresh() {
    load(9, "main", B);
    load(9, "itcm", ITCM);
    load(7, "main7", 0x03800000u);
}

static uint32_t call(int cpu, uint32_t key, uint32_t r1 = 0, uint32_t r2 = 0, uint32_t r3 = 0) {
    ArmContext c{};
    c.cpu = cpu; c.mode = 0x1F; c.budget = 1 << 20;
    c.r[1] = r1; c.r[2] = r2; c.r[3] = r3;
    c.r[13] = 0x023F0000u; c.r[14] = END;
    g_c = &c;
    g_polls = 0;
    if (g_arm_interp_only) arm_interpret(c, key); else arm_call(c, key);
    g_c = nullptr;
    if (c.pc != END) { std::printf("  returned to %08X\n", c.pc); return ~0u; }
    return c.r[0];
}

static void is(const char* what, uint32_t got, uint32_t want) {
    ++g_run;
    if (got != want) ++g_bad;
    std::printf("%-4s %-22s %u%s\n", got == want ? "ok" : "BAD", what, got, got == want ? "" : (", not " + std::to_string(want)).c_str());
}

// A script's lines (code_changes.py writes them, with what is to come of each):
//   case NAME                                 a new one: all of memory is nothing but the two programs again
//   put CPU ADDR SIZE NAME HEX [told=N]    the bytes stored by that CPU, SIZE at a time (1, 2, 4; 8: blocks of two
//                                             words, as stm; 0: nds_mem_write); told: how often the runtime must say so
//   call CPU KEY how=native|interp|any rN:HEX... rN=HEX...      registers before (:) and after (=). native: not one
//                                             instruction interpreted; interp: some
// r4-r11 and sp must come back as they were, but for those named after.
static int scripted(const char* path, const char* log) {
    std::ifstream f(path);
    FILE* out = std::fopen(log, "w");
    if (out) std::setvbuf(out, nullptr, _IOLBF, 1 << 16);      // (what a call that ends the run was, too)
    if (!f || !out) { std::printf("%s: cannot open\n", !f ? path : log); return 1; }
    std::string line, name, did;
    long calls[2] = {}, puts = 0, cases = 0, shown = 0;
    auto check = [&](const std::string& what, bool ok) {
        ++g_run;
        if (!ok) ++g_bad;
        std::fprintf(out, "%-4s %s\n", ok ? "ok" : "BAD", what.c_str());
        if (!ok && ++shown <= 20) std::printf("BAD  %s: %s\n     after:%s\n", name.c_str(), what.c_str(), did.c_str());
    };
    auto hex = [](uint32_t v) { char b[12]; std::snprintf(b, sizeof b, "%X", v); return std::string(b); };
    while (std::getline(f, line)) {
        std::istringstream in(line);
        std::string what, w;
        in >> what;
        if (what == "case") {
            in >> name;
            did.clear();
            ++cases;
            arm_all_unknown();
            std::memset(g_mem, 0, NDS_MEM);
            load(9, "main2", B);
            load(7, "main72", 0x03800000u);
            std::fprintf(out, "-- %s\n", name.c_str());
        } else if (what == "put") {
            int cpu, size;
            uint32_t at;
            std::string tag, bytes;
            in >> cpu >> std::hex >> at >> std::dec >> size >> tag >> bytes;
            std::vector<uint8_t> d;
            for (size_t k = 0; k + 1 < bytes.size(); k += 2) d.push_back((uint8_t)std::stoul(bytes.substr(k, 2), nullptr, 16));
            did += " " + tag + "@" + hex(at) + "/" + std::to_string(cpu) + "." + std::to_string(size);
            const long before = g_signals;
            if (size == 0) nds_mem_write(cpu, at, d.data(), d.size());
            else for (size_t k = 0; k + (size_t)size <= d.size(); k += (size_t)size) {
                uint32_t v[2] = {};
                std::memcpy(v, &d[k], (size_t)size);
                const uint32_t a = at + (uint32_t)k;
                if (cpu == 9) size == 1 ? nds9::st8(a, v[0]) : size == 2 ? nds9::st16(a, v[0]) : size == 4 ? nds9::st32(a, v[0]) : nds_stm<9>(a, v, 2);
                else size == 1 ? nds7::st8(a, v[0]) : size == 2 ? nds7::st16(a, v[0]) : size == 4 ? nds7::st32(a, v[0]) : nds_stm<7>(a, v, 2);
            }
            ++puts;
            if (in >> w) {
                const long want = std::atol(w.c_str() + w.find('=') + 1), got = g_signals - before;
                check("put " + tag + " " + std::to_string(size) + " at " + hex(at) + " by the ARM" + std::to_string(cpu) + ": told " +
                      std::to_string(got) + " times, " + std::to_string(want) + " wanted", got == want);
            } else {
                std::fprintf(out, "     put %s %d at %X by the ARM%d\n", tag.c_str(), size, at, cpu);
            }
        } else if (what == "call") {
            int cpu;
            uint32_t key;
            std::string how;
            in >> cpu >> std::hex >> key >> how;
            ArmContext c{};
            c.cpu = cpu; c.mode = 0x1F; c.budget = 1 << 20;
            for (uint32_t r = 4; r < 12; ++r) c.r[r] = 0x5A5A0000u + r;
            c.r[13] = 0x023F0000u; c.r[14] = END;
            std::vector<std::pair<int, uint32_t>> after;
            while (in >> w) {
                const size_t at = w.find_first_of(":=");
                const int r = std::atoi(w.c_str() + 1);
                const uint32_t v = (uint32_t)std::stoul(w.substr(at + 1), nullptr, 16);
                if (w[at] == ':') c.r[r] = v; else after.push_back({r, v});
            }
            ArmContext want = c;
            for (auto& [r, v] : after) want.r[r] = v;
            const uint64_t steps = g_arm_interpreted;
            g_c = &c;
            g_polls = 0;
            if (g_arm_interp_only) arm_interpret(c, key); else arm_call(c, key);
            if (c.pc != END) arm_bad_return(c, END);     // (a jump out of the function called: on from there)
            g_c = nullptr;
            const uint64_t ran = g_arm_interpreted - steps;
            ++calls[cpu == 7];
            std::string text = "call " + hex(key) + " by the ARM" + std::to_string(cpu) + ":";
            bool ok = c.pc == END;
            if (!ok) text += " returned to " + hex(c.pc);
            for (int r = 4; r < 14; ++r)
                if (r != 12 && c.r[r] != want.r[r]) { ok = false; text += " r" + std::to_string(r) + "=" + hex(c.r[r]) + ", not " + hex(want.r[r]); }
            for (auto& [r, v] : after) {
                if (c.r[r] != v) { ok = false; text += " r" + std::to_string(r) + "=" + hex(c.r[r]) + ", not " + hex(v); }
                else text += " r" + std::to_string(r) + "=" + hex(v);
            }
            text += ", " + std::to_string(ran) + " instructions interpreted";
            if ((how == "how=native" && ran) || (how == "how=interp" && !ran)) { ok = false; text += ", not " + how.substr(4); }
            check(text, ok);
        } else if (!what.empty()) {
            std::printf("not a line of a script: %s\n", line.c_str());
            std::fclose(out);
            return 1;
        }
    }
    std::fclose(out);
    std::printf("%ld cases, %ld writes, %ld calls of the ARM9's, %ld of the ARM7's\n%d bad of %d\n", cases, puts, calls[0], calls[1], g_bad, g_run);
    return g_bad != 0;
}

int main(int argc, char** argv) {
    g_dir = argv[1];
    g_arm_interp_only = !std::strcmp(argv[2], "interpreted");
    if (argc > 4) {
        std::printf("-- the script, %s\n", argv[2]);
        arm_activate(arm_module("ARM9"));
        arm_activate(arm_module("ARM7"));
        return scripted(argv[3], argv[4]);
    }
    std::printf("-- %s\n", argv[2]);
    fresh();
    arm_activate(arm_module("ARM9"));
    arm_activate(arm_module("ARM7"));
    auto ways = [&](const char* name, uint32_t want) {          // A by a call, a jump and a pointer
        is((std::string(name) + ": bl").c_str(), call(9, B + 0x120), want);
        is((std::string(name) + ": b").c_str(), call(9, B + 0x140), want);
        is((std::string(name) + ": blx").c_str(), call(9, B + 0x160), want);
    };
    ways("as built", 1);
    nds9::st32(B + 0x100, ret(2)); ways("self_modifying_arm", 2);
    nds9::st32(B + 0x100, ret(1)); ways("put back", 1);
    nds7::st32(B + 0x100, ret(3)); ways("arm7_writes_arm9", 3);
    nds9::st32(B + 0x400100, ret(4)); ways("ram_alias", 4);
    nds7::st8(B + 0xC00100, 5); ways("ram_alias, a byte", 5);
    fresh();
    for (uint32_t i = 0; i < 8; i += 4) nds9::st32(B + 0x100 + i, nds9::ld32(B + 0x260 + i));   // as a DMA does
    ways("dma_code_copy", 6);
    fresh();
    is("thumb", call(9, B + 0x210), 5);
    nds9::st16(B + 0x200, 0x2008); is("self_modifying_thumb", call(9, B + 0x210), 8);
    is("literal", call(9, B + 0x180), 0x1234);
    nds9::st32(B + 0x188, 0x777); is("literal_mutation", call(9, B + 0x180), 0x777);
    fresh();
    is("literal just written", call(9, B + 0x380, 42, B + 0x38C), 42);
    is("... another function's", call(9, B + 0x380, 43, B + 0x500), 42);
    fresh(); is("literal put back", call(9, B + 0x380, 43, B + 0x500), 7);
    is("literal in a loop", call(9, B + 0x3E0, 42, B + 0x3F4, 2), 42);
    is("literal unaligned", call(9, B + 0x3A0), 0x11443322);
    nds9::st32(B + 0x3A8, 0x88776655); is("... written", call(9, B + 0x3A0), 0x55887766);
    is("halfword unaligned", call(9, B + 0x3C0), 0x2211);
    is("... on the ARM7", call(7, 0x03800060u), 0x11000022);
    is("... signed", call(7, 0x03800080u), 0xFFFFFF80);
    is("callee written over", call(9, B + 0x240, ret(16), B + 0x260), 16);
    is("caller written over", call(9, B + 0x2C0, ret(17), B + 0x2C8), 17);
    is("jump_into_function", call(9, B + 0x344), 4);
    is("itcm", call(9, B + 0x300), 30);
    nds9::st32(0x20, ret(31)); is("itcm_replace", call(9, B + 0x300), 31);
    fresh(); is("itcm put back", call(9, B + 0x300), 30);
    for (int n : {1, 2, 3, 1}) {
        load(9, ("ov" + std::to_string(n)).c_str(), OV);
        is("overlay_swap", call(9, B + 0x320), 100 + n);
    }
    nds9::st32(OV, ret(50)); is("overlay_partial", call(9, B + 0x320), 150);
    load(9, "ov2", OV); is("overlay loaded again", call(9, B + 0x320), 102);
    is("arm7", call(7, 0x03800020u), 70);
    nds9::st32(B, 0); nds7::st32(0x03810000u, ret(71)); is("arm7, its RAM repeated", call(7, 0x03800020u), 71);
    nds9::st32(0x06800000u, ret(60)); nds9::st32(0x06800004u, 0xE12FFF1Eu);
    is("vram", call(9, B + 0x400), 60);
    nds9::st32(0x06800000u, ret(61)); is("vram_replace", call(9, B + 0x400), 61);
    nds9::st32(0x06800000u, ret(60)); is("vram put back", call(9, B + 0x400), 60);
    // a loop that changes itself: the store turns the add into add r0, r0, #2
    fresh();
    is("loop changes itself", call(9, B + 0x280, 0xE2800002u, B + 0x284, 10), 19);
    std::printf("%d bad of %d\n", g_bad, g_run);
    return g_bad != 0;
}
