/* The DS memory map (ARM9 view), GBATEK names:
 *   0x00000000 ITCM 32 KB (mirrored)      0x02000000 main RAM 4 MB (mirrored)
 *   0x027E0000 DTCM 16 KB (movable, CP15)  0x03000000 shared WRAM 32 KB
 *   0x04000000 I/O                         0x05000000 palettes 2 KB
 *   0x06000000 VRAM (banks A-I, mapped by VRAMCNT)  0x07000000 OAM 2 KB
 *   0xFFFF0000 BIOS (HLE: never read by recompiled code)
 * VRAM, palettes and OAM go through the slow path for now; once the 2D engine is in, mapped VRAM banks get direct
 * pointers too. */
#include <stdlib.h>
#include <stdio.h>
#include "nds/memory.h"

NdsRegion nds_map[256];

static uint8_t *main_ram, *itcm, *dtcm, *swram;

uint8_t *nds_mem_init(void) {
    main_ram = calloc(1, 4 << 20);
    itcm = calloc(1, 32 << 10);
    dtcm = calloc(1, 16 << 10);
    swram = calloc(1, 32 << 10);
    if (!main_ram || !itcm || !dtcm || !swram) return NULL;
    memset(nds_map, 0, sizeof nds_map);
    nds_map[0x00] = (NdsRegion){itcm, 0x7FFF};
    nds_map[0x01] = (NdsRegion){itcm, 0x7FFF};
    nds_map[0x02] = (NdsRegion){main_ram, 0x3FFFFF};
    nds_map[0x03] = (NdsRegion){swram, 0x7FFF};
    /* DTCM: the SDK puts it at 0x027E0000 by default, inside main RAM's mirror. A 16 MB region can't tell the two apart,
     * so for now DTCM writes land in main RAM; the CP15 handler will give it a finer map (TODO). */
    return main_ram;
}

/* I/O and everything unmapped. Unhandled accesses are logged once per address so they can be implemented. */
uint32_t nds_io_read(uint32_t a, int size) {
    switch (a) {
    case 0x04000130: return 0x03FF;     /* KEYINPUT: nothing pressed (the frontend overwrites this) */
    default: break;
    }
    fprintf(stderr, "[io] read%d %08X\n", size * 8, a);
    return 0;
}

void nds_io_write(uint32_t a, uint32_t v, int size) {
    fprintf(stderr, "[io] write%d %08X = %08X\n", size * 8, a, v);
}
