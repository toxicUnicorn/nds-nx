// nds-nx — the start screen, the settings and the in-game menu (+ and − together),
// in the look of 3ds-nx: sections on the left, their options on the right with a few
// words about the chosen one below, buttons under the sections; the D-pad or a finger.
// The settings are kept per game in sdmc:/switch/nds-nx/<game code>/settings.ini.
#pragma once
#include <cstdint>
#include <string>

struct Settings {
    int layout = 0;          // the screens' layout (kLayoutNames)
    int res_handheld = 2;    // the 3D's scale, 1..5 times 256x192, in the hand
    int res_docked = 4;      // 1..6, in the dock, where the picture is 1920x1080
    bool auto_res = true;    // a lower scale while the GPU does not keep up
    bool show_fps = false;
    bool show_load = false;  // the CPU's load, the wait for the GPU and the clocks; the time by part in log.txt
    bool cpu_boost = false;  // the CPU at 1785 MHz
    bool gpu_boost = false;  // the GPU at 460 MHz in the hand, 768 MHz in the dock; the memory at 1600 MHz
    bool stick_pointer = true;   // the right stick moves the stylus pointer, ZR touches
    int zl_action = 0;       // 0: next layout, 1: swap the screens, 2: nothing
    bool swap = false;       // the lower screen where the upper is
    bool start_screen = true;    // the screen before the game
    bool gpu_time = false;   // the GPU's own time by pass, in log.txt (gpu_time.h)
    int gpu_test = 0;        // one thing left out of the 3D's picture, to see what it costs (kGpuTests); never saved
    bool gx_cores = true;    // the geometry's part that only the picture needs, on the 2D engines' cores (gx_deferred); test builds kept it off as "gx_threads"
    bool draw_aside = true;  // the picture made on another core while the game goes on (aside.h); in the file alone, for a comparison
#ifdef NDS_REPLAY
    int shots = 0;           // a recorded run (replay.h): the screen into the log at each so many VBlanks; 0: never. The time it takes is the run's
    bool squeezed = true;    // the 3D's images kept compressed by the GPU (display_dk.cpp, make_target), for a comparison
#endif
    int slot = 1;            // the save in use, 1..kSlotCount (read when the game starts)
};

extern Settings g_set;
extern const char* const kLayoutNames[];
extern const int kLayoutCount;
enum { TEST_NONE, TEST_NO_TEXTURES, TEST_NO_TRANSLUCENT, TEST_NO_FOG, TEST_NO_AHEAD, TEST_NO_SHORT, TEST_N };
extern const char* const kGpuTests[];
const int kSlotCount = 9;

void settings_load(const std::string& path);
void settings_save();
std::string slot_path(int slot);     // that slot's save file, beside the settings

// The cartridge's banner: its title and icon, for the start screen and the menu's head.
void menu_read_banner(const std::string& rom);

// An RGBA8 picture the size of the Switch's screen, drawn on by the CPU.
struct Canvas {
    static const int W = 1280, H = 720;
    uint32_t* px = nullptr;  // W*H, 0xAABBGGRR
    int x0 = W, y0 = H, x1 = 0, y1 = 0;   // what changed since the last upload
    void touch(int x, int y, int w, int h);
    void clear(int x, int y, int w, int h);
    void fill(int x, int y, int w, int h, uint32_t c);
};

bool font_open();                    // libnx's console font, 16x16
int text(Canvas& c, int x, int y, const std::string& s, int scale, uint32_t col);   // (x, y): the top left; returns the width
int text_width(const std::string& s, int scale);

struct MenuInput {
    uint64_t down;           // pressed now (the directions again and again while held)
    bool tap;                // a finger lifted after a short touch
    int tx, ty;              // where, on the 1280x720 screen
};

enum class MenuResult { Stay, Leave, CloseGame };    // Leave: play

void menu_begin(bool in_game);                       // the in-game menu, or (false) the start screen
MenuResult menu_step(const MenuInput& in);           // one frame of it
void menu_draw(Canvas& c);                           // when menu_dirty()
bool menu_dirty();
void menu_status(const std::string& corner, const std::string& line);   // the head's right corner and second line
void menu_loading(Canvas& c);                        // the start screen while the game loads
