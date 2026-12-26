// The cases of tests/code_changes.py: write over code, call it, compare with what memory says now.
// (its own safe points, and otherwise the services of the tests that need no hardware)
#define nds_mmio_read stub_read
#define nds_mmio_write stub_write
#define arm_poll stub_poll
#define arm_code_changed stub_changed
#define arm_call_unknown stub_unknown
#include "services_stub.cpp"
#undef nds_mmio_read
#undef nds_mmio_write
#undef arm_poll
#undef arm_code_changed
#undef arm_call_unknown
#include <cstdio>
#include <cstring>
#include <fstream>
#include <iterator>
#include <string>
#include <vector>

static uint8_t g_vram[0x100];                    // at 0x06800000: a memory g_mem does not hold
uint32_t nds_mmio_read(int, uint32_t a, int size) {
    uint32_t v = 0;
    if (a >> 24 == 6) std::memcpy(&v, g_vram + (a & 0xFFu), (size_t)size);
    return v;
}
void nds_mmio_write(int, uint32_t a, uint32_t v, int size) { if (a >> 24 == 6) std::memcpy(g_vram + (a & 0xFFu), &v, (size_t)size); }

static ArmContext* g_c;
void arm_code_changed() { if (g_c) g_c->budget = 0; }
void arm_call_unknown(ArmContext& c, uint32_t key) { arm_interpret(c, key); }
void arm_poll(ArmContext& c) { c.budget = 1 << 20; }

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

int main(int argc, char** argv) {
    g_dir = argv[1];
    g_arm_interp_only = !std::strcmp(argv[2], "interpreted");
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
