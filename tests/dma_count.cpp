// The cases of tests/dma_count.py: ndskit's own system.cpp, with the memory and the registers it needs made here. A DMA
// is written to the registers as a game does it, from a word of main RAM to a place no array holds, where each unit is
// counted as it comes.
#include "system.cpp"
#include <cstdlib>

uint8_t g_mem[NDS_MEM], g_code_page[NDS_MEM >> 8];
uint32_t g_dtcm_base, g_dtcm_size, g_main_plain[3] = {0x400000u, 0x200000u, 0x100000u};
bool g_count_io;
bool g_perf;
int g_perf_part;
uint64_t g_perf_at, g_perf_ticks[PERF_N];
static uint8_t g_io[2][0x2000];
static uint64_t g_units, g_wrong;                   // units come; those of another width, place or value than the next
static uint32_t g_to;
static int g_width, g_irqs;

uint16_t io_reg16(int cpu, uint32_t a) { uint16_t v; std::memcpy(&v, &g_io[ci(cpu)][a & 0x1FFE], 2); return v; }
void io_set16(int cpu, uint32_t a, uint16_t v) { std::memcpy(&g_io[ci(cpu)][a & 0x1FFE], &v, 2); }
uint32_t io_reg(int cpu, uint32_t a) { return io_reg16(cpu, a) | (uint32_t)io_reg16(cpu, a + 2) << 16; }
void io_set(int cpu, uint32_t a, uint32_t v) { io_set16(cpu, a, (uint16_t)v); io_set16(cpu, a + 2, (uint16_t)(v >> 16)); }
uint32_t nds_io_read(int, uint32_t, int) { return 0; }
void nds_io_write(int, uint32_t a, uint32_t v, int size) {
    g_wrong += a != g_to + g_units * (uint32_t)size || size != g_width || v != (size == 4 ? 0x5A5A1234u : 0x1234u);
    ++g_units;
}
static uint64_t g_at_once;                          // units that came many at once (VRAM, OAM, the palettes)
bool nds_mmio_bytes(uint32_t a, const uint8_t* p, uint32_t n) {
    g_at_once += n / (uint32_t)g_width;
    g_wrong += n % (uint32_t)g_width;
    for (uint32_t k = 0; k < n; k += (uint32_t)g_width) {
        uint32_t v = 0;
        std::memcpy(&v, p + k, (size_t)g_width);
        nds_io_write(9, a + k, v, g_width);
    }
    return true;
}
void nds_code_written(uint32_t, uint32_t) {}
void nds_irq_raise(int, int) { ++g_irqs; }

// what the rest of system.cpp is made with, not reached by a DMA that starts at once
[[noreturn]] static void never(const char* what) { std::printf("%s: not a thing a DMA at once does\n", what); std::exit(1); }
uint64_t nds_now() { never("nds_now"); }
void nds_schedule(int, uint64_t) { never("nds_schedule"); }
void nds_cancel(int) { never("nds_cancel"); }
void nds_event_set(int, NdsEventFn) {}
void nds_once(const char* what, uint32_t, const char*, ...) { never(what); }
void nds_trace(const char*, ...) {}
void gx_fifo(uint32_t) { never("gx_fifo"); }
void gx_fifo_block(const uint32_t* w, uint32_t n) { for (uint32_t k = 0; k < n; ++k) gx_fifo(w[k]); }
void gpu2d_mmem_line(int) { never("gpu2d_mmem_line"); }
bool cart_word_ready(int) { never("cart_word_ready"); }
size_t cart_words_left() { never("cart_words_left"); }

struct Case { int cpu, ch; uint32_t control; uint64_t units; const char* what; };

// Whether the DMA of the case copied that many units, each in its place, and was then off, its interrupt asked for once.
static bool right(const Case& t, bool vram = false) {
    const uint32_t at = 0x040000B0u + 12 * (uint32_t)t.ch;
    system_reset();
    std::memset(g_io, 0, sizeof g_io);
    const uint32_t word = 0x5A5A1234u;
    std::memcpy(g_main + 0x100, &word, 4);
    g_units = g_wrong = 0; g_irqs = 0;
    g_to = t.cpu == 9 && !vram ? 0x08000000u : 0x06000000u;     // (outside g_mem on each CPU)
    g_at_once = 0;
    g_width = t.control & 0x04000000u ? 4 : 2;
    io_set(t.cpu, at, 0x02000100u);
    io_set(t.cpu, at + 4, g_to);
    io_set(t.cpu, at + 8, t.control | 0xC1000000u);  // on, its interrupt, the source fixed
    dma_write(t.cpu, t.ch);
    return g_units == t.units && !g_wrong && g_at_once == (vram ? t.units : 0) && g_irqs == 1 && !(io_reg16(t.cpu, at + 10) & 0x8000);
}

int main() {
    // GBATEK, DS DMA Transfers: the ARM9's count is 21 bits on every channel ("max 1..1FFFFFh units, or 0=200000h
    // units"), the ARM7's as the GBA's: 14 bits, 16 on channel 3 ("max 4000h or 10000h units"), 0 being the most
    static const Case cases[] = {
        {9, 0, 0, 0x200000, "ARM9 channel 0, 0"}, {9, 1, 0, 0x200000, "ARM9 channel 1, 0"},
        {9, 2, 0, 0x200000, "ARM9 channel 2, 0"}, {9, 3, 0, 0x200000, "ARM9 channel 3, 0"},
        {9, 0, 0x04000000, 0x200000, "ARM9 channel 0, 0 words"},
        {9, 0, 0x001FFFFF, 0x1FFFFF, "ARM9 1FFFFF"}, {9, 3, 0x00010000, 0x10000, "ARM9 10000: a bit of the control's half"},
        {9, 2, 0x0000FFFF, 0xFFFF, "ARM9 FFFF"}, {9, 1, 1, 1, "ARM9 1"},
        {7, 0, 0, 0x4000, "ARM7 channel 0, 0"}, {7, 1, 0, 0x4000, "ARM7 channel 1, 0"},
        {7, 2, 0, 0x4000, "ARM7 channel 2, 0"}, {7, 3, 0, 0x10000, "ARM7 channel 3, 0"},
        {7, 0, 0x3FFF, 0x3FFF, "ARM7 3FFF"}, {7, 0, 0x4001, 1, "ARM7 channel 0, 4001: 14 bits count"},
        {7, 3, 0x4001, 0x4001, "ARM7 channel 3, 4001"}, {7, 3, 0xFFFF, 0xFFFF, "ARM7 channel 3, FFFF"},
    };
    int run = 0, bad = 0;
    for (const Case& t : cases) for (int vram = 0; vram <= (t.cpu == 9); ++vram) {
        ++run;
        if (right(t, vram)) continue;
        ++bad;
        std::printf("%s%s: %llu units, not %llu; %llu out of place, %d interrupts\n", t.what, vram ? ", to VRAM" : "", (unsigned long long)g_units,
                    (unsigned long long)t.units, (unsigned long long)g_wrong, g_irqs);
    }
    // the control: one unit fewer expected must be seen
    ++run;
    if (right({9, 0, 0, 0x1FFFFF, ""})) { ++bad; std::printf("a count one off is not seen\n"); }
    std::printf("cases: %d run, %d failed (DMA counts)\n", run, bad);
    return bad != 0;
}
