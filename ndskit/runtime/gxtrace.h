// ndskit runtime — who gave the geometry engine each of its commands, for the headless host alone, built with
// GXTRACE (platform/headless/gxtrace.cpp) and run interpreted: only then is the guest's own pc known at every store.
// Without NDS_GX_TRACE none of this is compiled in; a game for the console never has it.
#pragma once
#include <cstdint>

#ifdef NDS_GX_TRACE
extern uint32_t g_gxt_pc[2];                        // the instruction being interpreted (bit 0: Thumb), ARM9 and ARM7; 0: none
void gxt_store(int cpu, uint32_t a, uint32_t v, int size);     // a store of the interpreted code, about to be done
void gxt_dma_set(int cpu, int ch);                  // a DMA's control word switched it on
void gxt_dma_at(int cpu, int ch, uint32_t src);     // a DMA to the geometry engine: its next word is from src
void gxt_dma_end();
void gxt_word(int port);                            // a word for the geometry engine: by GXFIFO (-1) or a command's port
uint32_t gxt_command(uint32_t cmd);                 // a command whole: its number in the trace
void gxt_ran(uint32_t id, const uint64_t before[], const uint64_t after[]);     // ... and what it made (g_gx_count)
void gxt_job(const uint32_t* owner, size_t n);      // the commands that made the picture's polygons, in the order drawn
#define GXT(x) x
#else
#define GXT(x)
#endif
