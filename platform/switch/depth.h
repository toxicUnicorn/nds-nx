// nds-nx — the DS's depth test "equal" (POLYGON_ATTR bit 14): a decal laid on what is drawn already, such as a
// figure's shadow on the ground. The DS lets it be off by 0x200 of its 24-bit depth, or by 0xFF when depth is W
// (melonDS's GPU3D_Soft: DepthTest_Equal_Z, _W), because two polygons in one plane never come to quite the same depth
// at a pixel. The GPU's test is "less or equal", without any such room: the polygon is brought nearer by it.
// Two differences from the DS stay:
//  - it also leaves out an "equal" polygon that is nearer than that, which this test draws;
//  - an "equal" polygon that writes its depth (an opaque one, or bit 11) leaves it nearer by the room, where the DS
//    leaves its own: something drawn later, behind it by less than that, is hidden.
#pragma once
#include <algorithm>

constexpr float kEqualZ = 0x200 / 16777216.0f;      // of a depth that goes from 0 to 1
constexpr float kEqualW = 0xFF;                     // of W as the DS keeps it (20.12, as an integer)

// z: a corner's depth, 0-1 (used when depth is Z); w: its W (when depth is W). Neither goes below 0: z is the vertex's
// position whichever of them is the depth, and a corner on the near plane must not come before it.
inline void equal_depth(float& z, float& w) {
    z = std::max(z - kEqualZ, 0.0f);
    w = std::max(w - kEqualW, 0.0f);
}
