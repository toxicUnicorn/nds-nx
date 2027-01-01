// The cases of tests/dma_count.py: ndskit's own system.cpp, with the memory and the registers it needs made here. A DMA
// is written to the registers as a game does it, from a word of main RAM to a place no array holds, where each unit is
// counted as it comes.
#include "system.cpp"
#include <cstdlib>
#include <random>

uint8_t g_mem[NDS_MEM], g_code_page[NDS_MEM >> 8];
uint32_t g_dtcm_base, g_dtcm_size, g_main_plain[3] = {0x400000u, 0x200000u, 0x100000u};
bool g_count_io;
uint8_t g_vram[0xA4000];
VramPage g_vram_map[VRAM_NAREAS][41];
#ifndef NDS_NO_DEBUG
uint32_t g_watch_lo, g_watch_len;
void nds_watch_hit(int, uint32_t, uint32_t, int) {}
#endif
bool g_perf;
int g_perf_part;
uint64_t g_perf_at, g_perf_ticks[PERF_N];
uint8_t g_io[2][0x2000];
static uint64_t g_units, g_wrong;                   // units come; those of another width, place or value than the next
static uint32_t g_to;
static int g_width, g_irqs;

void io_set16(int cpu, uint32_t a, uint16_t v) { std::memcpy(&g_io[ci(cpu)][a & 0x1FFE], &v, 2); }
void io_set(int cpu, uint32_t a, uint32_t v) { io_set16(cpu, a, (uint16_t)v); io_set16(cpu, a + 2, (uint16_t)(v >> 16)); }
static bool g_real;                                  // VRAM: memory, not the place that counts
uint32_t nds_io_read(int, uint32_t a, int size) {
    uint32_t v = 0;
    if (g_real) std::memcpy(&v, vram_page9(a).p[0] + (a & 0x3FFF), (size_t)size);
    return v;
}
void nds_io_write(int, uint32_t a, uint32_t v, int size) {
    if (g_real) { std::memcpy(vram_page9(a).p[0] + (a & 0x3FFF), &v, (size_t)size); return; }
    g_wrong += a != g_to + g_units * (uint32_t)size || size != g_width || v != (size == 4 ? 0x5A5A1234u : 0x1234u);
    ++g_units;
}
static uint64_t g_at_once;                          // units that came many at once (VRAM, OAM, the palettes)
bool nds_mmio_bytes(uint32_t a, const uint8_t* p, uint32_t n) {
    if (g_real) { std::memcpy(vram_page9(a).p[0] + (a & 0x3FFF), p, n); g_at_once += n; return true; }
    g_at_once += n / (uint32_t)g_width;
    g_wrong += n % (uint32_t)g_width;
    for (uint32_t k = 0; k < n; k += (uint32_t)g_width) {
        uint32_t v = 0;
        std::memcpy(&v, p + k, (size_t)g_width);
        nds_io_write(9, a + k, v, g_width);
    }
    return true;
}
static uint8_t g_told[0x400];                       // of main RAM's first pages, which bytes were told of as written over code
void nds_code_written(uint32_t at, uint32_t n) {
    for (at -= (uint32_t)(g_main - g_mem); n--; ++at) if (at < sizeof g_told) g_told[at] = 1;
}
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
bool gx_takes_dma() { never("gx_takes_dma"); }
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

// Between main RAM and VRAM, whole or over one another, against each unit copied by itself.
static int copies() {
    std::mt19937 r(3);
    g_real = true;
    for (int k = 0; k < 41; ++k) g_vram_map[VRAM_LCDC][k] = {{g_vram + 0x4000 * (k ^ 1)}, 1};       // (pages that do not lie in a row)
    std::memset(g_code_page + ((g_main - g_mem) >> 8), 1, 4);
    static uint8_t m[0x10000], v[0x10000];
    int bad = 0;
    uint64_t at_once = 0;
    for (int run = 0; run < 20000; ++run) {
        const uint32_t unit = r() & 1 ? 4 : 2, n = 1 + r() % (r() % 4 ? 200 : 6000), at = 0x040000B0u;
        const uint32_t near = r() % 0x3000 & ~3u;
        auto place = [&] {
            const uint32_t off = r() % 3 ? near + (r() % 65) * unit : r() % 0x8000 & ~(unit - 1);
            return (r() & 1 ? 0x02000000u : 0x06800000u) + off;
        };
        uint32_t s = place(), t = place();
        const int sctl = r() % 4 ? 0 : 2, dctl = r() % 8 ? 0 : 2;
        for (int k = 0; k < 0x10000; k += 4) { const uint32_t x = r(); std::memcpy(g_main + k, &x, 4); std::memcpy(g_vram + k, &x, 4); }
        std::memcpy(m, g_main, sizeof m); std::memcpy(v, g_vram, sizeof v);
        std::memset(g_told, 0, sizeof g_told);
        uint8_t told[sizeof g_told] = {};
        system_reset();
        std::memset(g_io, 0, sizeof g_io);
        io_set(9, at, s); io_set(9, at + 4, t);
        g_at_once = 0;
        const uint32_t s0 = s, t0 = t;
        io_set(9, at + 8, 0x80000000u | n | (unit == 4 ? 0x04000000u : 0) | (uint32_t)sctl << 23 | (uint32_t)dctl << 21);
        dma_write(9, 0);
        at_once += g_at_once;
        auto in = [&](uint32_t a) { return a >> 24 == 2 ? m + (a & 0xFFFF) : v + ((a & 0xFFFF) ^ 0x4000); };
        for (uint32_t k = 0; k < n; ++k) {
            uint8_t w[4];
            std::memcpy(w, in(s), unit);
            std::memcpy(in(t), w, unit);
            if (t >> 24 == 2 && t - 0x02000000u < sizeof told) std::memset(told + (t - 0x02000000u), 1, unit);
            if (!sctl) s += unit;
            if (!dctl) t += unit;
        }
        if (std::memcmp(m, g_main, sizeof m) || std::memcmp(v, g_vram, sizeof v) || std::memcmp(told, g_told, sizeof told))
            if (!bad++) std::printf("a copy of %u x %u differs: from %08X to %08X, control %d %d\n", n, unit, s0, t0, sctl, dctl);
    }
    g_real = false;
    if (!at_once) { ++bad; std::printf("nothing was copied many at once\n"); }
    return bad;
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
    ++run;
    if (const int n = copies()) { ++bad; std::printf("%d copies differ\n", n); }
    std::printf("cases: %d run, %d failed (DMA counts)\n", run, bad);
    return bad != 0;
}
