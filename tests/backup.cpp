// tests/backup.py's program: the cartridge's backup memory (cart.cpp, whole, in here) driven byte by byte as the SDK does it.
//   backup DIR CHIP WHAT...     DIR: where the save is, as it was left; CHIP: 512, 8k, 32k (FRAM), 64k, flash
//   WHAT, in order: probe (the SDK's first read, of one byte), read (512 bytes from 0, told as their sum), upper (16 from the
//   chip's second half), bits (what AUXSPICNT keeps of FFFF), write:N (N pages from 0, of the chip's own size), short (12 bytes), check:N (they are there), end
// Each line: what was done and what came of it; "FAILED" where a byte is not what was written.
#include CART_SOURCE
#include <cstdarg>
#include <cstdlib>

NdsConfig g_cfg;
int g_worker_faulty;
void nds_worker_check_now() {}
void nds_note(const char* f, ...) { va_list a; va_start(a, f); std::vprintf(f, a); va_end(a); std::puts(""); }
void nds_trace(const char*, ...) {}
void nds_once(const char*, uint32_t, const char* f, ...) { va_list a; va_start(a, f); std::vprintf(f, a); va_end(a); std::puts(""); }
bool nds_ended_elsewhere() { return false; }
bool nds_at_home() { return true; }
uint64_t nds_vblanks() { return 1; }
uint64_t nds_now() { return 0; }
void nds_schedule(int, uint64_t) {}
void nds_event_set(int, NdsEventFn) {}
void nds_irq_raise(int, int) {}
void dma_card(int) {}

static uint8_t byte(uint8_t v, bool last) {
    cart_write(7, 0x040001A0, last ? 0xA000 : 0xA040, 2);
    cart_write(7, 0x040001A2, v, 2);
    return (uint8_t)cart_read(7, 0x040001A2, 2);
}
struct Chip { const char* name; uint32_t size, page; int address; uint8_t write; };
static const Chip kChips[] = {{"512", 512, 16, 1, 2}, {"8k", 8192, 32, 2, 2}, {"32k", 32768, 32768, 2, 2}, {"64k", 65536, 128, 2, 2},
                              {"flash", 262144, 256, 3, 0x0A}};
static void begin(const Chip& c, uint8_t cmd, uint32_t at) {
    byte((uint8_t)(c.address == 1 && at >= 256 ? cmd | 8 : cmd), false);
    for (int k = c.address; k-- > 0;) byte((uint8_t)(at >> 8 * k), false);
}
static std::vector<uint8_t> read(const Chip& c, uint32_t at, uint32_t n) {
    std::vector<uint8_t> v(n);
    begin(c, 3, at);
    for (uint32_t k = 0; k < n; ++k) v[k] = byte(0, k + 1 == n);
    return v;
}
static uint8_t made(uint32_t at) { return (uint8_t)(at * 37 + (at >> 8) * 11 + 5); }

int main(int argc, char** argv) {
    const Chip* c = nullptr;
    for (const Chip& k : kChips) if (!std::strcmp(k.name, argv[2])) c = &k;
    if (!c) return 2;
    const std::string dir = argv[1], rom = dir + "/game.nds";
    if (FILE* f = std::fopen(rom.c_str(), "wb")) { std::fseek(f, 0x3FF, SEEK_SET); std::fputc(0, f); std::fclose(f); }
    g_cfg.out = dir;
    if (!cart_open(rom)) { std::puts("not started"); return 1; }
    for (int a = 3; a < argc; ++a) {
        const std::string w = argv[a];
        const size_t colon = w.find(':');
        const std::string what = w.substr(0, colon);
        const uint32_t n = colon == std::string::npos ? 0 : (uint32_t)std::atoi(w.c_str() + colon + 1), bytes = n * c->page;
        if (what == "probe") std::printf("first %02X\n", read(*c, 0, 1)[0]);
        else if (what == "bits") {
            cart_write(9, 0x040001A0, 0xFFFF, 2);
            std::printf("bits %04X\n", cart_read(9, 0x040001A0, 2));
            cart_write(9, 0x040001A0, 0, 2);
        } else if (what == "read" || what == "upper") {
            uint32_t s = 0;
            const bool upper = what == "upper";
            for (uint8_t v : read(*c, upper ? c->size / 2 : 0, upper ? 16 : 256)) s = s * 31 + v;
            std::printf("%s %08X\n", what.c_str(), s);
        } else if (what == "write") {
            for (uint32_t at = 0; at < bytes; at += c->page) {
                byte(6, true);
                begin(*c, c->write, at);
                for (uint32_t k = 0; k < c->page; ++k) byte(made(at + k), k + 1 == c->page);
            }
        } else if (what == "short") {               // 12 bytes at 14h, as the first write of some games, and read again
            byte(6, true);
            begin(*c, c->write, 0x14);
            for (uint32_t k = 0; k < 12; ++k) byte(made(0x14 + k), k == 11);
            uint32_t bad = 0;
            const auto v = read(*c, 0x14, 12);
            for (uint32_t k = 0; k < 12; ++k) bad += v[k] != made(0x14 + k);
            std::printf("%s: %u of 12 bytes wrong\n", bad ? "FAILED" : "ok", bad);
        } else if (what == "check") {
            uint32_t bad = 0;
            const uint32_t part = c->address == 1 ? 16 : 256;
            for (uint32_t at = 0; at < bytes; at += part) {
                const auto v = read(*c, at, std::min(part, bytes - at));
                for (uint32_t k = 0; k < v.size(); ++k) bad += v[k] != made(at + k);
            }
            std::printf("%s: %u of %u bytes wrong\n", bad ? "FAILED" : "ok", bad, bytes);
        } else if (what == "end") cart_save();
        else return 2;
    }
    return 0;
}
