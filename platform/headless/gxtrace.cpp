// nds-nx — the geometry engine's commands and who gave them (gxtrace.h): NDS_GX_TRACE=FROM-TO, frames as the host counts
// them, into NDS_OUT/gx.trace; built with GXTRACE, run with NDS_INTERP=1. tools/gxwork.py reads it. The trace has a
// game's addresses in it: it stays on the machine it was made on.
//
//   frame N
//   k N HEX                         64 bytes of code round an instruction; an instruction below is PC@N: its address
//                                   (bit 0: Thumb) and what lay there as it ran, for overlays take turns at one address
//   c ID HOW PC CMD WORDS MIXED     a command: HOW fifo or port, the instruction that gave its last word,
//                                   how many words it took, 1 when they came from different instructions
//   c ID dma CH PC CMD WORDS MIXED SRC AUTHOR      by DMA: PC switched the channel on; SRC the last word's place, AUTHOR
//                                   the instruction that wrote that word there, 0 when it is not known (the word there
//                                   is not the one seen written: a copy by DMA or the BIOS, the cartridge)
//   x ID VERTICES POLYGONS KEPT     what the command made as it ran (behind a SWAP_BUFFERS, later)
//   j ID ID ...                     the picture's polygons as they are drawn: the commands that finished them
//   end WORDS LEFT                  the frame's words as the geometry engine counts them, and those of no command yet
#include "rt.h"
#include "nds.h"
#include "gxtrace.h"
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <array>
#include <string>
#include <vector>

uint32_t g_gxt_pc[2];

namespace {
struct Written { uint32_t pc, value, code; };
std::vector<Written> g_written(0x400000 / 4);           // main RAM, by words
FILE* g_out;
bool g_on;
uint32_t g_from = 1, g_to = 0, g_id;
uint64_t g_words_at;                                    // the engine's count as the frame began
struct From { int ch; uint32_t pc, src, author; int port; uint32_t code, author_code; };     // ch -1: no DMA
// The words of a command not whole yet: GXFIFO's, and each port's of its own, as the engine gathers them (gx.cpp)
struct Pending { From last{}; uint32_t n = 0; bool mixed = false; };
Pending g_pending[0x81];                                // by port + 1; 0: GXFIFO
Pending* g_at = g_pending;                              // the last word's: a command is whole with its last word
int g_dma = -1;
uint32_t g_dma_src, g_dma_pc[2][4];
int g_dma_cpu;
uint32_t g_dma_code[2][4];

// The code round an instruction of the ARM9, by a number: the same bytes at the same place, the same number. Asked at
// every store, so the last answer for a place is kept, and only its bytes are looked at again.
using Bytes = std::array<uint8_t, 64>;
std::map<std::pair<uint32_t, Bytes>, uint32_t> g_codes;
std::vector<std::pair<Bytes, bool>> g_told(1);         // by number: the bytes, and whether the trace has them; 0: none
uint32_t code_of(uint32_t pc) {
    const uint32_t a = pc & ~63u;
    const uint8_t* p = a >> 24 == 2 ? g_main + (a & 0x3FFFFFu) : a < 0x02000000u ? g_itcm + (a & 0x7FFFu) : nullptr;
    if (!pc || !p) return 0;
    static struct { uint32_t at, n; } last[4096];
    auto& l = last[(a >> 6) & 4095];
    if (l.n && l.at == a && !std::memcmp(g_told[l.n].first.data(), p, 64)) return l.n;
    Bytes b;
    std::memcpy(b.data(), p, 64);
    auto [it, fresh] = g_codes.try_emplace({a, b}, (uint32_t)g_told.size());
    if (fresh) g_told.push_back({b, false});
    l = {a, it->second};
    return it->second;
}
void tell(uint32_t n) {
    if (g_told[n].second || !n) return;
    g_told[n].second = true;
    std::fprintf(g_out, "k %u ", n);
    for (uint8_t x : g_told[n].first) std::fprintf(g_out, "%02X", x);
    std::fputc('\n', g_out);
}
}  // namespace

void gxt_store(int cpu, uint32_t a, uint32_t v, int size) {
    if (a >> 24 != 2) return;
    Written& w = g_written[(a & 0x3FFFFFu) >> 2];
    uint32_t now;                                       // the word as it will be
    std::memcpy(&now, g_main + (a & 0x3FFFFCu), 4);
    const uint32_t at = size == 4 ? 0 : (a & (size == 2 ? 2u : 3u)) * 8, mask = size == 4 ? ~0u : size == 2 ? 0xFFFFu : 0xFFu;
    w.value = (now & ~(mask << at)) | (v & mask) << at;
    w.pc = cpu == 9 ? g_gxt_pc[0] : 0;                  // (the ARM7's functions are another list's: not told apart here)
    w.code = code_of(w.pc);
}

void gxt_dma_set(int cpu, int ch) {
    g_dma_pc[cpu == 7][ch] = g_gxt_pc[cpu == 7];
    g_dma_code[cpu == 7][ch] = cpu == 9 ? code_of(g_gxt_pc[0]) : 0;
}
void gxt_dma_at(int cpu, int ch, uint32_t src) { g_dma = ch; g_dma_cpu = cpu; g_dma_src = src; }
void gxt_dma_end() { g_dma = -1; }

void gxt_word(int port) {
    if (!g_on) return;
    From f{g_dma, g_gxt_pc[0], 0, 0, port, code_of(g_gxt_pc[0]), 0};
    if (g_dma >= 0) {
        f.pc = g_dma_pc[g_dma_cpu == 7][g_dma];
        f.code = g_dma_code[g_dma_cpu == 7][g_dma];
        f.src = g_dma_src;
        if (f.src >> 24 == 2) {
            const Written& w = g_written[(f.src & 0x3FFFFFu) >> 2];
            uint32_t is;
            std::memcpy(&is, g_main + (f.src & 0x3FFFFCu), 4);
            if (w.pc && w.value == is) f.author = w.pc, f.author_code = w.code;
        }
    }
    Pending& p = *(g_at = &g_pending[port + 1]);
    if (p.n && (f.ch != p.last.ch || f.pc != p.last.pc || f.author != p.last.author || f.code != p.last.code)) p.mixed = true;
    p.last = f;
    ++p.n;
}

uint32_t gxt_command(uint32_t cmd) {
    if (!g_on) return 0;
    Pending& p = *g_at;
    const From& f = p.last;
    ++g_id;
    tell(f.code);
    if (f.ch >= 0) {
        tell(f.author_code);
        std::fprintf(g_out, "c %u dma %d %08X@%u %02X %u %d %08X %08X@%u\n", g_id, f.ch, f.pc, f.code, cmd, p.n, p.mixed, f.src, f.author, f.author_code);
    } else std::fprintf(g_out, "c %u %s %08X@%u %02X %u %d\n", g_id, f.port < 0 ? "fifo" : "port", f.pc, f.code, cmd, p.n, p.mixed);
    p.n = 0;
    p.mixed = false;
    return g_id;
}

void gxt_ran(uint32_t id, const uint64_t a[], const uint64_t b[]) {
    if (!g_on || !id || (a[GX_VERTICES] == b[GX_VERTICES] && a[GX_POLYS] == b[GX_POLYS])) return;
    std::fprintf(g_out, "x %u %u %u %u\n", id, (unsigned)(b[GX_VERTICES] - a[GX_VERTICES]), (unsigned)(b[GX_POLYS] - a[GX_POLYS]), (unsigned)(b[GX_KEPT] - a[GX_KEPT]));
}

void gxt_job(const uint32_t* owner, size_t n) {
    if (!g_on) return;
    std::fputc('j', g_out);
    for (size_t i = 0; i < n; ++i) std::fprintf(g_out, " %u", owner[i]);
    std::fputc('\n', g_out);
}

// the host's: before a frame, and after it. False: asked for, and not to be had
bool gxt_frame(int n, const std::string& folder) {
    static bool read;
    if (!read) {
        read = true;
        const char* v = std::getenv("NDS_GX_TRACE");
        if (!v || !*v) return true;
        if (std::sscanf(v, "%u-%u", &g_from, &g_to) != 2 || g_to < g_from) { std::fprintf(stderr, "NDS_GX_TRACE: FROM-TO\n"); return false; }
        if (!g_arm_interp_only) { std::fprintf(stderr, "NDS_GX_TRACE needs NDS_INTERP=1: recompiled code does not say where it is\n"); return false; }
        if (!(g_out = std::fopen((folder + "/gx.trace").c_str(), "w"))) return false;
    }
    if (!g_out || n < 0) return true;
    g_on = (uint32_t)n >= g_from && (uint32_t)n <= g_to;
    if (!g_on) return true;
    g_words_at = g_gx_count[GX_WORDS];
    std::fprintf(g_out, "frame %d\n", n);
    return true;
}
void gxt_frame_end() {
    if (!g_on) return;
    uint32_t left = 0;
    for (const Pending& p : g_pending) left += p.n;
    std::fprintf(g_out, "end %llu %u\n", (unsigned long long)(g_gx_count[GX_WORDS] - g_words_at), left);
    std::fflush(g_out);
}
