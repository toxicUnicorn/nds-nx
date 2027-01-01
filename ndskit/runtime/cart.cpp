// ndskit runtime — the cartridge: the ROM's commands over the .nds file, and
// the backup memory on AUXSPI over a save file.
//
// ROMCTRL's start bit runs the command in CARD_COMMAND at once: its data (a
// block of 0x200 bytes for the main-data read 0xB7, the chip ID for 0xB8)
// is ready word by word at 0x04100010, read by the CPU or by a DMA channel
// in the card's start mode; when the last word is taken the transfer ends
// and, if AUXSPICNT enables it, the card interrupt is raised. A cartridge
// past its secure area is in KEY2 mode; the commands arrive here plain.
//
// The backup memory is an EEPROM (64 Kbit and up: commands with a 2-byte
// address) or a flash chip (3-byte addresses), its type taken from the
// save file's size, or --save-size. With neither, it is found out from the
// game's writes (guess_type): until the first one every byte reads 0xFF
// whatever the type, so nothing before it matters.
#include "nds.h"
#include <sys/stat.h>
#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <thread>
#include <vector>

static std::vector<uint8_t> g_rom;
static uint32_t g_chip_id;
static uint16_t g_auxcnt;
static uint32_t g_romctrl;
static uint8_t g_cmd[8];
static std::vector<uint32_t> g_data;
static size_t g_pos;
static int g_owner = 9;                             // the CPU that started the transfer

const std::vector<uint8_t>& cart_rom() { return g_rom; }
uint32_t cart_chip_id() { return g_chip_id; }

static std::vector<uint8_t> g_save;
static std::string g_save_path;
static bool g_guess;                                // the chip's type is not known yet, or may turn out larger
static bool g_loaded;                               // there was a file
static bool g_mirror;                               // the file is one that an earlier version made
static bool g_save_dirty;
static std::vector<uint8_t> g_unkept;               // a file of 8 KiB that a smaller save takes the place of, not kept elsewhere yet
static std::string keep_beside(const std::vector<uint8_t>& save);
static uint64_t g_save_at;                          // the VBlank of the last write to it

bool cart_open(const std::string& path) {
    FILE* f = std::fopen(path.c_str(), "rb");
    if (!f) return false;
    std::fseek(f, 0, SEEK_END);
    long n = std::ftell(f);
    std::fseek(f, 0, SEEK_SET);
    g_rom.resize((size_t)n);
    size_t got = std::fread(g_rom.data(), 1, (size_t)n, f);
    std::fclose(f);
    if (got != (size_t)n || n < 0x200) return false;
    uint32_t mb = (uint32_t)((g_rom.size() + 0xFFFFF) >> 20);
    g_chip_id = 0xC2u | ((mb ? mb - 1 : 0) & 0xFF) << 8;   // as melonDS makes it
    // the save
    g_save_path = g_cfg.save;
    if (g_save_path.empty()) {
        size_t s = path.find_last_of("/\\");
        std::string name = path.substr(s == std::string::npos ? 0 : s + 1);
        size_t d = name.find_last_of('.');
        g_save_path = g_cfg.out + "/" + name.substr(0, d) + ".sav";
    }
    g_save.assign(g_cfg.save_size ? g_cfg.save_size : 8192, 0xFF);
    g_guess = !g_cfg.save_size;
    if (g_guess && g_rom.size() > 16 && g_rom[12] == 'I') { g_save.assign(0x80000, 0xFF); g_guess = false; }   // the infrared ones: 512 KiB
    {   // cart_save was cut short after .new was whole (it removes the old save only then): .new is the newer.
        // Only of the old one's size: a part of a save an earlier version left there is not taken for it.
        FILE* n2 = std::fopen((g_save_path + ".new").c_str(), "rb");
        FILE* o = std::fopen(g_save_path.c_str(), "rb");
        long m = -1, was = -1;
        if (n2) { std::fseek(n2, 0, SEEK_END); m = std::ftell(n2); std::fclose(n2); }
        if (o) { std::fseek(o, 0, SEEK_END); was = std::ftell(o); std::fclose(o); }
        if (n2 && o) {
            if (m > 0 && m == was) {
                std::remove(g_save_path.c_str());        // FAT's rename does not replace
                if (std::rename((g_save_path + ".new").c_str(), g_save_path.c_str()))
                    nds_note("backup memory: %s.new cannot be taken back", g_save_path.c_str());
            }
        }
    }
    FILE* s = std::fopen(g_save_path.c_str(), "rb");
    struct stat there;
    if (!s && !::stat(g_save_path.c_str(), &there)) { // it is there: a new one must not take its place
        nds_note("backup memory: %s cannot be opened: not started, so that it is not lost", g_save_path.c_str());
        return false;
    }
    if (!s) {                                        // cart_save was cut short between its two last steps: finished now
        FILE* n2 = std::fopen((g_save_path + ".new").c_str(), "rb");
        if (n2) {
            std::fseek(n2, 0, SEEK_END);
            long m = std::ftell(n2);
            std::fclose(n2);
            // (an earlier version could leave a part of the first save there)
            if (m >= 512 && m <= 0x800000 && !(m & (m - 1))) {
                std::rename((g_save_path + ".new").c_str(), g_save_path.c_str());
                s = std::fopen(g_save_path.c_str(), "rb");
                if (!s) { nds_note("backup memory: %s.new cannot be taken back", g_save_path.c_str()); return false; }
            }
        }
    }
    g_loaded = false;
    if (s) {
        std::fseek(s, 0, SEEK_END);
        long m = std::ftell(s);
        std::fseek(s, 0, SEEK_SET);
        if (m > 0) {
            g_save.resize((size_t)m);
            // It may still turn out larger (never smaller); earlier versions made every new file 8 KiB.
            g_loaded = true;
            g_guess = !g_cfg.save_size;
            g_mirror = m == 8192;
            if (std::fread(g_save.data(), 1, (size_t)m, s) != (size_t)m) {
                std::fclose(s);                      // the game would start new, and write that over it
                nds_note("backup memory: %s cannot be read: not started, so that it is not lost", g_save_path.c_str());
                return false;
            }
        }
        std::fclose(s);
    }
    return true;
}

// Beside the old one first: a console that goes off meanwhile leaves one of them whole.
// (whose the writing is: another thread comes here only as it ends the run for the game's, which does not answer, and may wake up)
static std::atomic<std::thread::id> g_saver;
// The game's thread is at g_save now. Another that ends the run for it looks at this after it has said so, and the game's looks for
// that after it has set this: one of the two sees the other.
static std::atomic<bool> g_writing{false};
static bool g_torn;                                 // ... and stayed there: what there is, is half written
struct Writing {
    Writing() {
        g_writing = true;
        if (!nds_ended_elsewhere()) return;
        g_writing = false;
        for (;;) std::this_thread::sleep_for(std::chrono::seconds(1));
    }
    ~Writing() { g_writing = false; }
};
bool cart_saving() { return g_saver.load() != std::thread::id(); }
void cart_save() {
    if (!nds_at_home()) {
        for (int ms = 0; g_writing && ms < 2000; ++ms) std::this_thread::sleep_for(std::chrono::milliseconds(1));
        if (g_writing) {
            g_torn = true;
            nds_note("backup memory: not written, the game was in the middle of a write to it");
            return;
        }
    }
    if (!g_save_dirty) return;
    std::thread::id was;
    if (!g_saver.compare_exchange_strong(was, std::this_thread::get_id()) && was != std::this_thread::get_id()) return;
    if (!g_unkept.empty()) {
        if (keep_beside(g_unkept).empty()) {
            g_saver = std::thread::id();
            nds_note("backup memory: %s.8k cannot be written: not saved, so that the save of 8 KiB is not lost", g_save_path.c_str());
            return;
        }
        g_unkept.clear();
    }
    std::string part = g_save_path + ".part", fresh = g_save_path + ".new";
    FILE* s = std::fopen(part.c_str(), "wb");
    bool ok = s && std::fwrite(g_save.data(), 1, g_save.size(), s) == g_save.size();
    if (s && std::fclose(s)) ok = false;
    if (ok) {                                        // .new is always whole
        std::remove(fresh.c_str());                  // FAT's rename does not replace
        ok = !std::rename(part.c_str(), fresh.c_str());
    }
    if (ok) {
        std::remove(g_save_path.c_str());
        ok = !std::rename(fresh.c_str(), g_save_path.c_str());
    }
    if (ok) g_save_dirty = false;
    g_saver = std::thread::id();
    nds_note(ok ? "backup memory written to %s" : "backup memory: %s cannot be written", g_save_path.c_str());
}

bool cart_saved() { return !g_save_dirty && !g_torn; }

// Each frame: the save written once the game has left the backup memory alone for a second.
void cart_autosave() {
    static uint64_t failed;                          // the card may be busy or full: again in five seconds
    if (!g_save_dirty || nds_vblanks() - g_save_at < 60 || (failed && nds_vblanks() - failed < 300)) return;
    cart_save();
    failed = g_save_dirty ? nds_vblanks() : 0;
}

// ---- ROM commands ---------------------------------------------------------------------------
static void finish() {
    g_romctrl &= ~0x80800000u;
    if (g_auxcnt & 0x4000) nds_irq_raise(g_owner, 19);
}

static void start(int cpu) {
    g_owner = cpu;
    uint32_t bs = (g_romctrl >> 24) & 7;
    uint32_t len = bs == 0 ? 0 : bs == 7 ? 4 : 0x100u << bs;
    g_data.assign(len / 4, 0xFFFFFFFFu);
    g_pos = 0;
    uint8_t op = g_cmd[0];
    if (op == 0xB7) {
        uint32_t addr = (uint32_t)g_cmd[1] << 24 | g_cmd[2] << 16 | g_cmd[3] << 8 | g_cmd[4];
        addr &= (uint32_t)(g_rom.size() - 1) | 0;
        if (addr < 0x8000) addr = 0x8000 + (addr & 0x1FF);
        for (uint32_t i = 0; i < len / 4; ++i) {
            uint32_t a = addr + 4 * i, w = 0xFFFFFFFFu;
            if (a + 4 <= g_rom.size()) std::memcpy(&w, &g_rom[a], 4);
            g_data[i] = w;
        }
        nds_trace("card: read %08X, %u bytes", addr, len);
    } else if (op == 0xB8) {
        for (auto& w : g_data) w = g_chip_id;
    } else {
        nds_once("card cmd", op, "card: command %02X %02X%02X%02X%02X %02X%02X%02X not done (0xFF)", op, g_cmd[1],
                 g_cmd[2], g_cmd[3], g_cmd[4], g_cmd[5], g_cmd[6], g_cmd[7]);
    }
    if (g_data.empty()) { finish(); return; }
    g_romctrl |= 0x80800000u;
    // The words are ready at once (a CPU reading them waits for nothing), but the card's DMA and its interrupt
    // come by an event, at the end of the CPUs' slice of time at the earliest: never inside the write that started
    // it, before the code that waits for them is waiting (melonDS times them by the card's clock; loads here stay
    // faster than a card's).
    static bool set;
    if (!set) { nds_event_set(EV_CARD, [](uint64_t) { if (g_pos < g_data.size()) dma_card(g_owner); }); set = true; }
    nds_schedule(EV_CARD, nds_now() + 256);
}

size_t cart_words_left() { return g_data.size() - g_pos; }
bool cart_word_ready(int cpu) { return cpu == g_owner && g_pos < g_data.size(); }

uint32_t cart_data_word(int cpu) {
    if (cpu != g_owner || g_pos >= g_data.size()) return 0xFFFFFFFFu;   // (the card is the other CPU's: nothing taken)
    uint32_t w = g_data[g_pos++];
    if (g_pos == g_data.size()) finish();
    return w;
}

// ---- the backup memory ------------------------------------------------------------------------
static uint8_t g_bk_cmd, g_bk_status, g_bk_out;
static uint32_t g_bk_addr, g_bk_n;
static bool g_bk_sel;

static int addr_bytes() { return g_save.size() >= 0x40000 ? 3 : g_save.size() > 512 ? 2 : 1; }

// The write commands' bytes after the command (address, data), carried out when the chip is released.
static std::vector<uint8_t> g_bk_buf;
// The writes since the start while the type is a guess: done again when the chip turns out to be a flash
// one, whose addresses have a byte more than was thought.
static std::vector<std::pair<uint8_t, std::vector<uint8_t>>> g_bk_past;

// The type, from a write: the SDK writes at most a page at a time, 16 bytes on a 512-byte
// EEPROM, 32 on an 8 KiB one, 128 on 64 KiB, 256 on 128 KiB, 256 on a flash chip (3 bytes of
// address; only it knows 0x0A with more than 16 bytes, and the erases). A smaller write leaves
// room for a larger chip: it grows when a longer write or a farther address comes.
static void guess_type(uint8_t cmd) {
    size_t n = g_bk_buf.size(), was = g_save.size(), size = was;
    bool flash = was >= 0x40000 || cmd == 0xDB || cmd == 0xD8 || cmd == 0x20 || (cmd == 0x0A && n > 17) || (cmd == 0x02 && n == 259);
    if (flash) {
        size = std::max<size_t>(size, 0x40000);
        if (n >= 3) {
            uint32_t a = (uint32_t)g_bk_buf[0] << 16 | g_bk_buf[1] << 8 | g_bk_buf[2];
            while (a >= size && size < 0x800000) size *= 2;
        }
    } else if (!g_save_dirty && !g_loaded && n == 17) {
        size = 512;
    } else if (was > 512) {
        uint32_t a = n >= 2 ? (uint32_t)(g_bk_buf[0] << 8 | g_bk_buf[1]) : 0;
        if (n > 259) size = std::max<size_t>(size, 0x8000);          // FRAM: no pages
        else if (n > 130) size = std::max<size_t>(size, 0x20000);
        else if (n > 34 || a >= size) size = std::max<size_t>(size, 0x10000);
    }
    if (size == was) return;
    if (flash && was < 0x40000 && !g_loaded) {
        g_save.assign(size, 0xFF);
        for (auto& [c, b] : g_bk_past) {
            if (b.size() < 3) continue;
            uint32_t a = (uint32_t)b[0] << 16 | b[1] << 8 | b[2];
            for (size_t i = 3; i < b.size(); ++i) g_save[a++ % size] = b[i];
        }
        g_bk_past.clear();
    }
    g_save.resize(size, 0xFF);
    // What was written into a file that was too small wrapped round: the game goes on reading the same.
    if (g_mirror) for (size_t i = was; i < size; ++i) g_save[i] = g_save[i - was];
    if (size == 512) nds_note("backup: a chip of 512 bytes, by the game's writes");
    else nds_note("backup: a %s of %u KiB, by the game's writes", size >= 0x40000 ? "flash chip" : "chip", (unsigned)(size >> 10));
}

// The smallest chip, known by a read before any write: the SDK first reads one byte, and with one byte of address that is two
// after the command. On any larger chip those two are its address, and the read would take nothing: no game does that.
// (Until this was looked at, games that read first had what they wrote taken with an address too long, and their own checks
// failed: "the save data is corrupted".)
//
// A file of 8 KiB for such a game. From elsewhere: the chip's 512 bytes and nothing after them, or they again and again;
// those are taken. From an earlier version: bytes at places that were never theirs; the game begins anew, as it had to.
// Either way the file is kept beside the save, and stands as it is until the game writes.
static bool holds_small() {
    bool blank = true, again = true;
    for (size_t i = 512; i < g_save.size() && (blank || again); ++i) {
        blank = blank && (g_save[i] == 0xFF || g_save[i] == 0);
        again = again && g_save[i] == g_save[i - 512];
    }
    return blank || again;
}
// The save as it is, in a file of its own beside it: one that is there already is another save, unless it is the same.
static std::string keep_beside(const std::vector<uint8_t>& save) {
    std::string at;                                 // the first name that nothing has
    for (int k = 1; k < 10; ++k) {
        const std::string name = g_save_path + ".8k" + (k > 1 ? "." + std::to_string(k) : "");
        struct stat there;
        if (::stat(name.c_str(), &there)) {
            if (at.empty() && errno == ENOENT) at = name;
        } else if (FILE* f = std::fopen(name.c_str(), "rb")) {
            std::vector<uint8_t> is(save.size() + 1);
            is.resize(std::fread(is.data(), 1, is.size(), f));
            std::fclose(f);
            if (is == save) return name;
        }
    }
    FILE* f = at.empty() ? nullptr : std::fopen(at.c_str(), "wb");
    if (!f) return {};
    const bool ok = std::fwrite(save.data(), 1, save.size(), f) == save.size();
    if (std::fclose(f) == 0 && ok) return at;
    std::remove(at.c_str());                        // (this one's own, begun just now)
    return {};
}
static void guess_small() {
    if (g_save.size() != 8192 || g_save_dirty) return;
    std::vector<uint8_t> small(512, 0xFF);
    if (g_loaded) {
        const std::string kept = keep_beside(g_save);
        if (kept.empty()) g_unkept = g_save;        // (tried again before the save is written: cart_save)
        const bool taken = holds_small();
        if (taken) std::copy(g_save.begin(), g_save.begin() + 512, small.begin());
        nds_note("backup: a file of 8 KiB for a chip of 512 bytes: %s; the file %s%s", taken ? "its first 512 are taken" : "the game begins with none",
                 kept.empty() ? "cannot be kept beside it, and nothing is saved until it can" : "is kept as ", kept.c_str());
    }
    g_save = std::move(small);
    g_guess = g_mirror = false;
    nds_note("backup: a chip of 512 bytes, by the game's first read");
}

static void backup_write(uint8_t cmd) {
    nds_worker_check();
    const Writing writing;
    if (g_guess) {
        guess_type(cmd);
        if (g_save.size() < 0x40000 && g_bk_past.size() < 4096) g_bk_past.push_back({cmd, g_bk_buf});
    }
    size_t ab = (size_t)addr_bytes();
    if (g_bk_buf.size() < ab) return;
    uint32_t a = 0;
    for (size_t i = 0; i < ab; ++i) a = a << 8 | g_bk_buf[i];
    if (ab == 1) a |= (uint32_t)(cmd & 8) << 5;
    if (cmd == 0xDB || cmd == 0xD8 || cmd == 0x20) {                 // a page of 256 bytes, a sector, a subsector: erased
        uint32_t n = cmd == 0xDB ? 0x100 : cmd == 0xD8 ? 0x10000 : 0x1000;
        for (uint32_t i = 0; i < n; ++i) g_save[((a & ~(n - 1)) + i) % g_save.size()] = 0xFF;
    } else {
        for (size_t i = ab; i < g_bk_buf.size(); ++i) g_save[a++ % g_save.size()] = g_bk_buf[i];
    }
    g_save_dirty = true;
    g_save_at = nds_vblanks();
}

// A cartridge with an infrared port (its code begins with I: Pokemon HeartGold, Black, White...)
// has a controller before the chip: a byte 00 first says that the rest is for the chip; 08 asks
// for the controller itself, which answers AA.
static int g_ir;                                    // 0: nothing yet, 1: passed on to the chip, 2: the controller's
static uint8_t g_ir_cmd;

static uint8_t backup_xfer(uint8_t v) {
    if (g_rom.size() > 16 && g_rom[12] == 'I' && g_ir != 1) {
        if (g_ir == 0) { g_ir = v == 0 ? 1 : 2; g_ir_cmd = v; return 0xFF; }
        return g_ir_cmd == 0x08 ? 0xAA : 0x00;
    }
    if (!g_bk_sel) { g_bk_sel = true; g_bk_cmd = v; g_bk_n = 0; g_bk_addr = 0; g_bk_buf.clear(); }
    else ++g_bk_n;
    uint8_t out = 0xFF;
    int ab = addr_bytes();
    uint8_t cmd = ab == 1 ? (g_bk_cmd & 0xF7) : g_bk_cmd;
    switch (cmd) {
    case 0x06: g_bk_status |= 2; break;             // WREN
    case 0x04: g_bk_status &= ~2; break;            // WRDI
    case 0x05: if (g_bk_n) out = g_bk_status; break;   // RDSR
    case 0x01: if (g_bk_n == 1) g_bk_status = (g_bk_status & 3) | (v & 0x0C); break;
    case 0x02: case 0x0A: case 0xDB: case 0xD8: case 0x20:   // WRITE (page program, flash page write), the flash's erases
        if (g_bk_n) g_bk_buf.push_back(v);
        break;
    case 0x03: {                                    // READ
        if (g_bk_n == 0) {
            if (ab == 1 && (g_bk_cmd & 8)) g_bk_addr = 0x100;
            break;
        }
        // (the second byte of the address, or the first one read of the smallest chip, which answers then: guess_small. A larger
        // one says nothing yet, and no game looks)
        if (ab == 2 && g_bk_n == 2 && g_guess && g_loaded && g_save.size() == 8192 && holds_small()) out = g_save[g_bk_addr & 0xFF];
        if (g_bk_n <= (uint32_t)ab) { g_bk_addr = g_bk_addr << 8 | v; if (ab == 1) g_bk_addr |= (g_bk_cmd & 8) << 5; break; }
        uint32_t a = g_bk_addr % g_save.size();
        out = g_save[a];
        ++g_bk_addr;
        break;
    }
    case 0x9F: break;                               // ID: none
    default: nds_once("backup cmd", cmd, "backup: command %02X not done", cmd);
    }
    return out;
}

static void backup_deselect() {
    if (g_bk_sel && g_guess && g_bk_cmd == 0x03 && g_bk_n == 2) guess_small();
    if (g_bk_sel && (g_bk_cmd == 0x02 || g_bk_cmd == 0x0A || g_bk_cmd == 0xDB || g_bk_cmd == 0xD8 || g_bk_cmd == 0x20)) {
        if (g_bk_status & 2) backup_write(g_bk_cmd);
        g_bk_status &= ~2;                          // a write ends: the latch clears
    }
    g_bk_sel = false;
    g_ir = 0;
}

// ---- registers --------------------------------------------------------------------------------
void cart_write(int cpu, uint32_t a, uint32_t v, int size) {
    uint32_t off = a & 0xFF;
    if (size == 4) {
        cart_write(cpu, a, v & 0xFFFF, 2);
        cart_write(cpu, a + 2, v >> 16, 2);
        return;
    }
    switch (off) {
    case 0xA0:                                      // the chip is released after a byte sent without hold,
        if ((g_auxcnt & 0x2040) == 0x2040 && !(v & 0x2000)) backup_deselect();   // or when serial mode ends
        g_auxcnt = v & 0xE043;                      // (the others are not there, and "busy", bit 7, is only read)
        return;
    case 0xA2:
        if (g_auxcnt & 0x2000) {
            g_bk_out = backup_xfer((uint8_t)v);
            nds_trace("backup: %02X -> %02X%s", v & 0xFF, g_bk_out, (g_auxcnt & 0x40) ? "" : " (end)");
            if (!(g_auxcnt & 0x40)) backup_deselect();
        }
        return;
    case 0xA4: g_romctrl = (g_romctrl & 0xFFFF0000u) | v; return;
    case 0xA6:
        g_romctrl = (g_romctrl & 0x0080FFFFu) | ((v & 0xFF7F) << 16) | (g_romctrl & 0x20000000u);
        if (v & 0x8000) start(cpu);
        return;
    }
    if (off >= 0xA8 && off < 0xB0) { g_cmd[off - 0xA8] = (uint8_t)v; g_cmd[off - 0xA8 + 1] = (uint8_t)(v >> 8); return; }
    // the KEY2 seeds (0x1B0-0x1BB): nothing to do with plain commands
}

uint32_t cart_read(int cpu, uint32_t a, int size) {
    (void)cpu; (void)size;
    switch (a & 0xFF) {
    case 0xA0: return g_auxcnt;
    case 0xA2: return g_bk_out;
    case 0xA4: return g_romctrl & 0xFFFF;
    case 0xA6: return g_romctrl >> 16;
    }
    uint32_t off = a & 0xFF;
    if (off >= 0xA8 && off < 0xB0) return g_cmd[off - 0xA8] | g_cmd[off - 0xA8 + 1] << 8;
    return 0;
}
