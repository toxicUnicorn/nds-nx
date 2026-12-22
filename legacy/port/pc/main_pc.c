/* PC frontend: runs a recompiled game headless, for testing the recompiler and the runtime on a PC.
 * Usage: nds_pc games/<name>
 * Video, audio and input come later (SDL2); for now this is the fastest way to see where a game stops. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "nds/recomp.h"

void nds_register_arm9(void);

static long load(const char *path, uint32_t addr) {
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); exit(1); }
    long n = 0; int ch;
    while ((ch = fgetc(f)) != EOF) WR8(addr + (uint32_t)n++, (uint32_t)ch);
    fclose(f);
    return n;
}

static uint32_t json_u32(const char *json, const char *section, const char *key) {
    const char *s = strstr(json, section);
    const char *k = s ? strstr(s, key) : NULL;
    return k ? (uint32_t)strtoul(strchr(k, ':') + 1, NULL, 10) : 0;
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: %s games/<name>\n", argv[0]); return 2; }
    if (!nds_mem_init()) { fprintf(stderr, "out of memory\n"); return 1; }
    char path[1024], json[65536] = {0};
    snprintf(path, sizeof path, "%s/info.json", argv[1]);
    FILE *f = fopen(path, "rb");
    if (!f) { perror(path); return 1; }
    if (fread(json, 1, sizeof json - 1, f) == 0) { fprintf(stderr, "%s is empty\n", path); return 1; }
    fclose(f);
    uint32_t ram = json_u32(json, "\"arm9\"", "\"ram\""), entry = json_u32(json, "\"arm9\"", "\"entry\"");
    snprintf(path, sizeof path, "%s/arm9.bin", argv[1]);
    load(path, ram);
    nds_register_arm9();

    static Cpu arm9;
    arm9.id = 9;
    arm9.mode = 0x1F;           /* system mode, as the SDK's startup leaves it */
    arm9.r[13] = 0x027FFD00;    /* top of the SDK's default stack in main RAM's mirror */
    nds_jump(&arm9, entry);
    nds_run(&arm9);
    return 0;
}
