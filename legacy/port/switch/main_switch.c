/* Switch frontend (libnx). Not built or run yet: this is the shape it takes.
 *
 * Cores: the recompiled ARM9 on core 1, the ARM7 side (recompiled or HLE) and the 2D/3D renderers on core 2,
 * input, audio and presenting on core 0 (the same split 3ds-nx uses).
 * Screens: the DS's two 256x192 screens are drawn into a 1280x720 framebuffer by a layout (side by side, stacked,
 * one big and one small); the touch screen maps back through the same layout. */
#include <switch.h>
#include <string.h>
#include "nds/recomp.h"

void nds_register_arm9(void);
extern uint16_t nds_screen[2][192][256];   /* BGR555, written by the 2D/3D engines (gpu2d.c, gpu3d.c: TODO) */
uint16_t nds_screen[2][192][256];

static Cpu arm9;
static Thread arm9_thread;

static void arm9_main(void *arg) {
    (void)arg;
    nds_run(&arm9);
}

static inline uint32_t bgr555_to_rgba(uint16_t p) {
    uint32_t r = (p & 31) << 3, g = (p >> 5 & 31) << 3, b = (p >> 10 & 31) << 3;
    return r | g << 8 | b << 16 | 0xFF000000u;
}

/* Layout "side by side, 2x": each screen 512x384, centred. */
static void present(Framebuffer *fb) {
    u32 stride;
    u32 *px = (u32 *)framebufferBegin(fb, &stride);
    stride /= 4;
    memset(px, 0, stride * 720 * 4);
    for (int s = 0; s < 2; s++) {
        int ox = 64 + s * 640, oy = 168;
        for (int y = 0; y < 384; y++)
            for (int x = 0; x < 512; x++)
                px[(oy + y) * stride + ox + x] = bgr555_to_rgba(nds_screen[s][y / 2][x / 2]);
    }
    framebufferEnd(fb);
}

/* DS KEYINPUT bits: A B Select Start Right Left Up Down R L (0 = pressed). X/Y go through the ARM7 (EXTKEYIN). */
static uint16_t keyinput(u64 k) {
    static const u64 map[10] = {HidNpadButton_A, HidNpadButton_B, HidNpadButton_Minus, HidNpadButton_Plus,
                                HidNpadButton_AnyRight, HidNpadButton_AnyLeft, HidNpadButton_AnyUp,
                                HidNpadButton_AnyDown, HidNpadButton_R, HidNpadButton_L};
    uint16_t v = 0x3FF;
    for (int i = 0; i < 10; i++) if (k & map[i]) v &= ~(1u << i);
    return v;
}
uint16_t nds_keyinput = 0x3FF;

int main(int argc, char **argv) {
    (void)argc; (void)argv;
    padConfigureInput(1, HidNpadStyleSet_NpadStandard);
    PadState pad;
    padInitializeDefault(&pad);
    Framebuffer fb;
    framebufferCreate(&fb, nwindowGetDefault(), 1280, 720, PIXEL_FORMAT_RGBA_8888, 2);
    framebufferMakeLinear(&fb);

    if (!nds_mem_init()) return 1;
    /* romfs:/game/ holds what tools/extract_rom.py wrote: arm9.bin, overlays/, nitrofs/ (TODO: loader.c) */
    nds_register_arm9();
    arm9.id = 9;
    arm9.mode = 0x1F;
    arm9.r[13] = 0x027FFD00;
    threadCreate(&arm9_thread, arm9_main, NULL, NULL, 0x100000, 0x2C, 1);
    threadStart(&arm9_thread);

    while (appletMainLoop()) {
        padUpdate(&pad);
        u64 k = padGetButtons(&pad);
        if ((k & HidNpadButton_Plus) && (k & HidNpadButton_Minus)) break;   /* in-game menu goes here later */
        nds_keyinput = keyinput(k);
        present(&fb);
    }
    framebufferClose(&fb);
    return 0;
}
