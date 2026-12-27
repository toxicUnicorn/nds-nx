// ndskit's render_gl.cpp vertex shader, for deko3d (uam). The depth is the position's own z (straight across the screen:
// the DS's z, or 1 / w: depth.h), so the GPU tests it before the fragment shader. The viewport's depth range is -1..1:
// the depth buffer gets z / w as it is.
#version 460
layout(location = 0) in vec4 a_pos;     // screen x, y (pixels, y down), the depth, w (> 0)
layout(location = 1) in vec3 a_col;     // 0-31
layout(location = 2) in vec2 a_tc;      // texels
layout(location = 3) in float a_wraw;   // w as the DS keeps it (20.12, as an integer)
layout(location = 4) in uvec4 a_poly;   // POLYGON_ATTR, TEXIMAGE_PARAM, PLTT_BASE, flags
layout(location = 5) in vec4 a_side;    // edge marking: the distance to the polygon's own sides (edges.h) ...
layout(location = 6) in float a_side4;  // ... five of them; constant when the frame marks no edges
layout(location = 0) out vec3 v_col;
layout(location = 1) out vec2 v_tc;
layout(location = 2) out float v_wraw;
layout(location = 4) flat out uvec4 v_poly;
layout(location = 5) noperspective out vec4 v_side;
layout(location = 6) noperspective out float v_side4;
void main() {
    float w = a_pos.w;
    gl_Position = vec4((a_pos.x / 128.0 - 1.0) * w, (1.0 - a_pos.y / 96.0) * w, a_pos.z * w, w);
    v_col = a_col;
    v_tc = a_tc;
    v_wraw = a_wraw;
    v_poly = a_poly;
    v_side = a_side;
    v_side4 = a_side4;
}
