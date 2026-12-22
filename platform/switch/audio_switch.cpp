// nds-nx — the sound to the Switch (audout), in place of ndskit's
// audio.cpp (SDL3). The sound unit's frames (stereo, 16 bits, 32 728 Hz) are
// resampled to the console's 48 kHz, linearly, with a ratio nudged by at most
// 0.5% to keep about three frames queued (the picture keeps the pace, the
// audio device its own clock), as ndskit's audio.cpp does with SDL's stream.
#include "display.h"
#include <switch.h>
#include <algorithm>
#include <cstring>
#include <malloc.h>
#include <vector>

namespace {

const int kIn = 32728, kOut = 48000;
const int kBufs = 8;
const size_t kBufFrames = 2048;                     // at 48 kHz, more than one DS frame's 803
AudioOutBuffer bufs[kBufs];
int16_t* data[kBufs];
bool in_use[kBufs];
bool open_ok;
double pos;                                         // where we are in the input, in input frames
int16_t last[2];                                    // the previous input frame (interpolation across frames)

int queued() { int n = 0; for (bool b : in_use) n += b; return n; }

void reclaim() {
    AudioOutBuffer* released = nullptr;
    u32 count = 0;
    while (R_SUCCEEDED(audoutGetReleasedAudioOutBuffer(&released, &count)) && count) {
        for (int i = 0; i < kBufs; ++i)
            if (&bufs[i] == released) in_use[i] = false;
    }
}

}  // namespace

bool audio_open(bool device, const std::string& wav) {
    (void)wav;                                      // no WAV files on the console
    g_sound_keep = device;
    if (!device) return true;
    if (R_FAILED(audoutInitialize()) || R_FAILED(audoutStartAudioOut())) {
        nds_note("audio: audout does not start");
        g_sound_keep = false;
        return true;                                // play on without sound
    }
    size_t bytes = (kBufFrames * 4 + 0xFFF) & ~(size_t)0xFFF;
    for (int i = 0; i < kBufs; ++i) {
        data[i] = (int16_t*)memalign(0x1000, bytes);
        std::memset(data[i], 0, bytes);
        bufs[i].next = nullptr;
        bufs[i].buffer = data[i];
        bufs[i].buffer_size = bytes;
        bufs[i].data_size = 0;
        bufs[i].data_offset = 0;
    }
    open_ok = true;
    return true;
}

void audio_frame() {
    std::vector<int16_t>& s = sound_samples();
    if (!open_ok) { s.clear(); return; }
    reclaim();
    size_t n = s.size() / 2;
    int q = queued();
    if (q >= kBufs - 1 || n == 0) { s.clear(); return; }      // far ahead: drop a frame rather than lag
    int slot = 0;
    while (in_use[slot]) ++slot;
    // about three buffers queued: a little faster when more, slower when fewer
    double ratio = (double)kIn / kOut * (1.0 + std::clamp((q - 3) * 0.0025, -0.005, 0.005));
    int16_t* out = data[slot];
    size_t m = 0;
    while (m < kBufFrames) {
        size_t i = (size_t)pos;
        if (i >= n) break;
        double f = pos - (double)i;
        for (int ch = 0; ch < 2; ++ch) {
            int a = i == 0 ? last[ch] : s[(i - 1) * 2 + ch];
            int b = s[i * 2 + ch];
            out[m * 2 + ch] = (int16_t)(a + (b - a) * f);
        }
        ++m;
        pos += ratio;
    }
    pos -= (double)n;
    if (pos < 0) pos = 0;
    last[0] = s[(n - 1) * 2];
    last[1] = s[(n - 1) * 2 + 1];
    s.clear();
    if (!m) return;
    bufs[slot].data_size = m * 4;
    in_use[slot] = true;
    audoutAppendAudioOutBuffer(&bufs[slot]);
}

void audio_close() {
    if (!open_ok) return;
    audoutStopAudioOut();
    audoutExit();
    open_ok = false;
}
