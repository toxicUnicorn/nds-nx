// nds-nx — the DS's depth test "equal" (POLYGON_ATTR bit 14): a decal laid on what is drawn already, such as a
// figure's shadow on the ground. The DS lets it be off by 0x200 of its 24-bit depth, or by 0xFF when depth is W
// (melonDS's GPU3D_Soft: DepthTest_Equal_Z, _W), because two polygons in one plane never come to quite the same depth
// at a pixel. The GPU's test is "less or equal", without any such room: the polygon is brought nearer by it.
// Two differences from the DS stay:
//  - it also leaves out an "equal" polygon that is nearer than that, which this test draws;
//  - an "equal" polygon that writes its depth (an opaque one, or bit 11) leaves it nearer by the room, where the DS
//    leaves its own: something drawn later, behind it by less than that, is hidden.
//
// What the depth buffer holds. Z: 0-1, the nearest 0. W: 1 / W, the nearest the greatest. W itself does not go straight
// across the screen, 1 / W does, so the vertices alone give it, and the GPU leaves what is hidden before it is shaded, as
// with Z; a float keeps it to one part in 8 million, far away as near. A polygon with the test "equal" in a W frame gives its depth in the
// shader still: its room is in W, and 1 / (W - room) is not straight.
#pragma once
#include <algorithm>
#include <bit>
#include <cmath>
#include <cstdint>

constexpr float kEqualZ = 0x200 / 16777216.0f;      // of a depth that goes from 0 to 1
constexpr float kEqualW = 0xFF;                     // of W as the DS keeps it (20.12, as an integer)

// z: a corner's depth, 0-1 (used when depth is Z); w: its W (when depth is W). Neither goes below 0: z is the vertex's
// position whichever of them is the depth, and a corner on the near plane must not come before it.
inline void equal_depth(float& z, float& w) {
    z = std::max(z - kEqualZ, 0.0f);
    w = std::max(w - kEqualW, 0.0f);
}

// the depth buffer's for a corner, whose W is `w` (20.12, as an integer), and for the clear depth (24 bits)
inline float w_depth(float w) { return 1.0f / std::max(w, 1.0f); }
inline float clear_depth(double z24, bool wbuffer) {
    return (float)(wbuffer ? 1.0 / std::max(z24, 1.0) : ((z24 / 512.0 - 0x3FFF) / 16384.0) * 0.5 + 0.5);
}
// W back out of it, for the fog (fog_fsh.glsl has the same): a whole w up to 2^21 comes back as it was, the division a
// float's last place off or not. A clear depth, plane or image, is always k * 200h + 1FFh, and comes back however far: a
// depth within a last place of one of those is taken for it. Another w past 2^21 may be off by that last place, 1 or 2.
inline uint32_t w_back(float d) {
    const float r = 1.0f / d;
    if (r < 1048576.0f) return (uint32_t)(r + r * 4e-7f);
    const float s = std::round((r - 511.0f) / 512.0f) * 512.0f + 511.0f;
    const int32_t apart = std::bit_cast<int32_t>(1.0f / s) - std::bit_cast<int32_t>(d);
    return (uint32_t)std::min(apart >= -1 && apart <= 1 ? s : r + 0.5f, 16777215.0f);
}
