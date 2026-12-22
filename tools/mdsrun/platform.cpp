// melonDS's core asks its host for files, threads, time and devices: here, plainly (no window, no network, no
// sound out). And PNG files as the runtime writes them (stored blocks), for both tools.
#include "Platform.h"
#include "GPU.h"
#include "GPU3D.h"
#include "common.h"
#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdarg>
#include <cstdio>
#include <cstdlib>
#include <mutex>
#include <thread>
#include <vector>

using namespace melonDS;

// ---- what the core asks of its host ---------------------------------------------------------
namespace melonDS::Platform {
struct FileHandle { FILE* f; };
void SignalStop(StopReason, void*) {}
std::string GetLocalFilePath(const std::string& n) { return n; }
FileHandle* OpenFile(const std::string& path, FileMode mode) {
    if ((mode & NoCreate) && !FileExists(path)) return nullptr;
    const char* m = (mode & ReadWrite) == ReadWrite ? ((mode & Preserve) ? "r+b" : "w+b")
                  : (mode & Write) ? ((mode & Append) ? "ab" : (mode & Preserve) ? "r+b" : "wb") : "rb";
    FILE* f = std::fopen(path.c_str(), m);
    return f ? new FileHandle{f} : nullptr;
}
FileHandle* OpenLocalFile(const std::string& path, FileMode mode) { return OpenFile(path, mode); }
bool FileExists(const std::string& n) { FILE* f = std::fopen(n.c_str(), "rb"); if (f) std::fclose(f); return f != nullptr; }
bool LocalFileExists(const std::string& n) { return FileExists(n); }
bool CheckFileWritable(const std::string&) { return false; }
bool CheckLocalFileWritable(const std::string&) { return false; }
bool CloseFile(FileHandle* h) { if (!h) return false; std::fclose(h->f); delete h; return true; }
bool IsEndOfFile(FileHandle* h) { return std::feof(h->f); }
bool FileReadLine(char* s, int n, FileHandle* h) { return std::fgets(s, n, h->f) != nullptr; }
u64 FilePosition(FileHandle* h) { return (u64)std::ftell(h->f); }
bool FileSeek(FileHandle* h, s64 o, FileSeekOrigin w) {
    return std::fseek(h->f, (long)o, w == FileSeekOrigin::Start ? SEEK_SET : w == FileSeekOrigin::Current ? SEEK_CUR : SEEK_END) == 0;
}
void FileRewind(FileHandle* h) { std::rewind(h->f); }
u64 FileRead(void* d, u64 s, u64 c, FileHandle* h) { return std::fread(d, s, c, h->f); }
bool FileFlush(FileHandle* h) { return std::fflush(h->f) == 0; }
u64 FileWrite(const void* d, u64 s, u64 c, FileHandle* h) { return std::fwrite(d, s, c, h->f); }
u64 FileWriteFormatted(FileHandle* h, const char* fmt, ...) { va_list a; va_start(a, fmt); int n = std::vfprintf(h->f, fmt, a); va_end(a); return n < 0 ? 0 : (u64)n; }
u64 FileLength(FileHandle* h) { long at = std::ftell(h->f); std::fseek(h->f, 0, SEEK_END); long n = std::ftell(h->f); std::fseek(h->f, at, SEEK_SET); return (u64)n; }
void Log(LogLevel l, const char* fmt, ...) {
    if (l < Warn || !std::getenv("MDS_LOG")) return;
    va_list a; va_start(a, fmt); std::vfprintf(stderr, fmt, a); va_end(a);
}
struct Thread { std::thread t; };
Thread* Thread_Create(std::function<void()> f) { return new Thread{std::thread(std::move(f))}; }
void Thread_Free(Thread* t) { if (t->t.joinable()) t->t.detach(); delete t; }
void Thread_Wait(Thread* t) { if (t->t.joinable()) t->t.join(); }
struct Semaphore { std::mutex m; std::condition_variable cv; int n = 0; };
Semaphore* Semaphore_Create() { return new Semaphore; }
void Semaphore_Free(Semaphore* s) { delete s; }
void Semaphore_Reset(Semaphore* s) { std::lock_guard<std::mutex> g(s->m); s->n = 0; }
void Semaphore_Wait(Semaphore* s) { std::unique_lock<std::mutex> g(s->m); s->cv.wait(g, [&] { return s->n > 0; }); --s->n; }
bool Semaphore_TryWait(Semaphore* s, int ms) {
    std::unique_lock<std::mutex> g(s->m);
    if (!s->cv.wait_for(g, std::chrono::milliseconds(ms), [&] { return s->n > 0; })) return false;
    --s->n;
    return true;
}
void Semaphore_Post(Semaphore* s, int c) { { std::lock_guard<std::mutex> g(s->m); s->n += c; } s->cv.notify_all(); }
struct Mutex { std::mutex m; };
Mutex* Mutex_Create() { return new Mutex; }
void Mutex_Free(Mutex* m) { delete m; }
void Mutex_Lock(Mutex* m) { m->m.lock(); }
void Mutex_Unlock(Mutex* m) { m->m.unlock(); }
bool Mutex_TryLock(Mutex* m) { return m->m.try_lock(); }
void Sleep(u64 us) { std::this_thread::sleep_for(std::chrono::microseconds(us)); }
u64 GetMSCount() { return (u64)std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
u64 GetUSCount() { return (u64)std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
void WriteNDSSave(const u8*, u32, u32, u32, void*) {}
void WriteGBASave(const u8*, u32, u32, u32, void*) {}
void WriteFirmware(const Firmware&, u32, u32, void*) {}
void WriteDateTime(int, int, int, int, int, int, void*) {}
void MP_Begin(void*) {}
void MP_End(void*) {}
int MP_SendPacket(u8*, int, u64, void*) { return 0; }
int MP_RecvPacket(u8*, u64*, void*) { return 0; }
int MP_SendCmd(u8*, int, u64, void*) { return 0; }
int MP_SendReply(u8*, int, u64, u16, void*) { return 0; }
int MP_SendAck(u8*, int, u64, void*) { return 0; }
int MP_RecvHostPacket(u8*, u64*, void*) { return 0; }
u16 MP_RecvReplies(u8*, u64, u16, void*) { return 0; }
int Net_SendPacket(u8*, int, void*) { return 0; }
int Net_RecvPacket(u8*, void*) { return 0; }
void Camera_Start(int, void*) {}
void Camera_Stop(int, void*) {}
void Camera_CaptureFrame(int, u32*, int, int, bool, void*) {}
void Mic_Start(void*) {}
void Mic_Stop(void*) {}
int Mic_ReadInput(s16*, int, void*) { return 0; }
AACDecoder* AAC_Init() { return nullptr; }
void AAC_DeInit(AACDecoder*) {}
bool AAC_Configure(AACDecoder*, int, int) { return false; }
bool AAC_DecodeFrame(AACDecoder*, const void*, int, void*, int) { return false; }
bool Addon_KeyDown(KeyType, void*) { return false; }
void Addon_RumbleStart(u32, void*) {}
void Addon_RumbleStop(void*) {}
float Addon_MotionQuery(MotionQueryType, void*) { return 0; }
DynamicLibrary* DynamicLibrary_Load(const char*) { return nullptr; }
void DynamicLibrary_Unload(DynamicLibrary*) {}
void* DynamicLibrary_LoadFunction(DynamicLibrary*, const char*) { return nullptr; }
}  // namespace melonDS::Platform

// ---- PNG, as the runtime writes it (stored blocks) -------------------------------------------
static uint32_t crc(const uint8_t* p, size_t n, uint32_t c = 0xFFFFFFFFu) {
    static uint32_t t[256];
    if (!t[1]) for (uint32_t i = 0; i < 256; ++i) { uint32_t v = i; for (int k = 0; k < 8; ++k) v = v & 1 ? 0xEDB88320u ^ (v >> 1) : v >> 1; t[i] = v; }
    for (size_t i = 0; i < n; ++i) c = t[(c ^ p[i]) & 0xFF] ^ (c >> 8);
    return c;
}
static void be32(std::vector<uint8_t>& o, uint32_t v) { for (int s = 24; s >= 0; s -= 8) o.push_back((uint8_t)(v >> s)); }
static void chunk(std::vector<uint8_t>& o, const char* type, const std::vector<uint8_t>& d) {
    be32(o, (uint32_t)d.size());
    size_t at = o.size();
    o.insert(o.end(), type, type + 4);
    o.insert(o.end(), d.begin(), d.end());
    be32(o, crc(&o[at], o.size() - at) ^ 0xFFFFFFFFu);
}
bool write_png(const std::string& path, int w, int h, const uint8_t* rgb) {
    std::vector<uint8_t> raw;
    for (int y = 0; y < h; ++y) { raw.push_back(0); raw.insert(raw.end(), rgb + (size_t)y * w * 3, rgb + (size_t)(y + 1) * w * 3); }
    std::vector<uint8_t> z = {0x78, 0x01};
    uint32_t a = 1, b = 0;
    for (uint8_t v : raw) { a = (a + v) % 65521; b = (b + a) % 65521; }
    for (size_t at = 0; at < raw.size();) {
        size_t n = std::min<size_t>(65535, raw.size() - at);
        z.push_back(at + n == raw.size() ? 1 : 0);
        z.push_back((uint8_t)n); z.push_back((uint8_t)(n >> 8)); z.push_back((uint8_t)~n); z.push_back((uint8_t)(~n >> 8));
        z.insert(z.end(), raw.begin() + (long)at, raw.begin() + (long)(at + n));
        at += n;
    }
    be32(z, b << 16 | a);
    std::vector<uint8_t> png = {0x89, 'P', 'N', 'G', 0x0D, 0x0A, 0x1A, 0x0A}, ihdr;
    be32(ihdr, (uint32_t)w); be32(ihdr, (uint32_t)h);
    ihdr.insert(ihdr.end(), {8, 2, 0, 0, 0});
    chunk(png, "IHDR", ihdr);
    chunk(png, "IDAT", z);
    chunk(png, "IEND", {});
    FILE* f = std::fopen(path.c_str(), "wb");
    if (!f) return false;
    bool ok = std::fwrite(png.data(), 1, png.size(), f) == png.size();
    return std::fclose(f) == 0 && ok;
}


// ---- melonDS's 3D, as a picture ----------------------------------------------------------------
// melonDS's renderer keeps its 3D renderer to itself: reached through a pointer to that member
struct Peek : Renderer {
    static Renderer3D& of(Renderer& r) { return *(r.*(&Peek::Rend3D)); }
};

// what the renderer reads of a 3D line: 6-bit colour, 5-bit alpha
void picture3d(Renderer& whole, uint8_t* rgb) {
    Renderer3D& r = Peek::of(whole);
    for (int y = 0; y < 192; ++y) {
        const u32* line = r.GetLine(y);
        for (int x = 0; x < 256; ++x) {
            u32 c = line[x];
            bool seen = (c >> 24 & 0x1F) != 0;
            for (int k = 0; k < 3; ++k) {
                u32 v = seen ? (c >> (8 * k) & 0x3F) : 0;
                rgb[(y * 256 + x) * 3 + k] = (uint8_t)(v << 2 | v >> 4);
            }
        }
    }
}

