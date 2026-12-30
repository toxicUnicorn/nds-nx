// ndskit's fog pass (render_gl.cpp), for deko3d (uam): the picture of the 3D gone over once more. Built three times
// (tools/build.py): with FOG, with EDGES (edge marking), with both; and with CLEAR the clear image (DISP3DCNT bit 14)
// drawn before the polygons.
//
// Kept to what uam makes well: no return from the middle of main() (it becomes a jump by the GPU's own stack), what can be
// chosen is chosen without a branch, and a table is an array with one entry in each vec4, for uam reads t[i >> 2][i & 3]
// as t[i >> 2].x.
#version 460
layout(std140, binding = 0) uniform Params {
    uint u_disp;                                    // DISP3DCNT
    uint u_wbuf;
    uint u_fogcol;
    uint u_fogoff;                                  // ... and CLRIMAGE_OFFSET in the top half
    vec4 u_table[32];                               // the fog's densities, 0-127
    uvec4 u_edge[8];                                // the 8 edge colours
    uint u_clear_id;                                // the clear plane's polygon ID ...
    float u_clear_depth;                            // ... and depth: what lies beyond the picture's borders
    int u_scale;                                    // the picture's scale: a DS pixel's neighbour this far
    uint u_from;                                    // where the fog begins, in the depth's 24 bits
    vec4 u_fog;                                     // the fog's colour, 0-63, and alpha, 0-31
};
layout(location = 0) out vec4 o_col;
uint c6(uint c5) { return c5 * 2u + min(c5, 1u); }
uvec3 rgb6(uint c) { return uvec3(c6(c & 31u), c6(c >> 5 & 31u), c6(c >> 10 & 31u)); }

#ifdef CLEAR
layout(std430, binding = 0) readonly buffer TexSlots { uint tex_w[]; };   // the texture slots
layout(location = 1) out vec4 o_attr;
uint rd16(uint a) { a &= 0x7FFFFu; return tex_w[a >> 2] >> ((a & 2u) * 8u) & 0xFFFFu; }

// The clear image, as melonDS's software renderer reads it: colour from texture slot 2, depth and fog flag from
// slot 3, 256x256 each, scrolled by CLRIMAGE_OFFSET; the polygon ID the clear colour's
void main() {
    ivec2 q = ivec2(gl_FragCoord.xy / float(u_scale));     // (a pixel's middle: never at a whole number, so no rounding tells. uam makes a division of integers of floats, not exact)
    uint x = (uint(q.x) + (u_fogoff >> 16)) & 255u, y = (uint(191 - q.y) + (u_fogoff >> 24)) & 255u;
    uint a = (y << 9) + (x << 1);
    uint c = rd16(0x40000u + a), d = rd16(0x60000u + a);
    o_col = vec4(vec3(rgb6(c)) / 63.0, (c & 0x8000u) != 0u ? 1.0 : 0.0);
    o_attr = vec4((d & 0x8000u) != 0u ? 1.0 : 0.0, float(u_clear_id) / 63.0, 0.0, 1.0);
    float z24 = float(d & 0x7FFFu) * 512.0 + 511.0;
    gl_FragDepth = u_wbuf != 0u ? 1.0 / z24 : ((z24 / 512.0 - 16383.0) / 16384.0) * 0.5 + 0.5;
}
#else
layout(binding = 0) uniform sampler2D u_col;
layout(binding = 1) uniform sampler2D u_attr;
layout(binding = 2) uniform sampler2D u_depth;

#ifdef EDGES
// 1 where the pixel at q is of another ID than `id` and lies deeper than d (depth.h); past the borders lies the clear plane
int beyond(ivec2 q, uint id, float d) {
    ivec2 last = ivec2(256, 192) * u_scale - 1, in_it = clamp(q, ivec2(0), last);
    bool inside = q == in_it;
    float dn = inside ? texelFetch(u_depth, in_it, 0).r : u_clear_depth;
    uint n = inside ? uint(round(texelFetch(u_attr, in_it, 0).g * 63.0)) : u_clear_id;
    float deeper = u_wbuf != 0u ? 1.0 : -1.0;       // (the nearest is the greatest there, the least here)
    return int(n != id) & int(d * deeper > dn * deeper);
}
#endif
#ifdef FOG
// W back out of the depth buffer's 1 / w, whole (depth.h's w_back, which says how near and is tested)
uint w_back(float d) {
    float r = 1.0 / d, s = round((r - 511.0) / 512.0) * 512.0 + 511.0;
    float far = min(abs(floatBitsToInt(1.0 / s) - floatBitsToInt(d)) <= 1 ? s : r + 0.5, 16777215.0);
    return uint(r < 1048576.0 ? r + r * 4e-7 : far);
}
#endif

void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 c = texelFetch(u_col, p, 0);
    vec4 at = texelFetch(u_attr, p, 0);
#ifdef EDGES
    float d = texelFetch(u_depth, p, 0).r;
    // edge marking (GPU3D_Soft): an opaque polygon's pixel on one of its own sides (at.b, render_fsh) next to one of
    // another ID that lies deeper takes the edge colour of its ID's group of 8
    if (at.b > 0.5) {
        uint id = uint(round(at.g * 63.0));
        int n = beyond(p - ivec2(u_scale, 0), id, d) | beyond(p + ivec2(u_scale, 0), id, d) |
                beyond(p - ivec2(0, u_scale), id, d) | beyond(p + ivec2(0, u_scale), id, d);
        vec3 edge = vec3(rgb6(u_edge[id >> 3 & 7u].x)) / 63.0;
        c.rgb = n != 0 ? edge : c.rgb;
    }
#endif
#ifdef FOG
    if (at.r >= 0.5) {                                 // (where the fog flag is)
#ifndef EDGES
        float d = texelFetch(u_depth, p, 0).r;
#endif
        uint z = u_wbuf != 0u ? w_back(d) : uint(clamp(((d * 2.0 - 1.0) * 16384.0 + 16383.0) * 512.0, 0.0, 16777215.0));
        uint q = z >= u_from ? ((z - u_from) >> 2) << (u_disp >> 8 & 15u) : 0u;
        uint id = min(q >> 17, 32u);
        // Whole numbers in floats from here on, none past 24 bits (127 x 20000h): a multiplication is one instruction so, of
        // integers three
        float part = q >> 17 >= 32u ? 0.0 : float(q & 0x1FFFFu);
        float d0 = u_table[id - min(id, 1u)].x, d1 = u_table[min(id, 31u)].x;
        float den = floor((d0 * (131072.0 - part) + d1 * part) * 0.00000762939453125);
        den = den >= 127.0 ? 128.0 : den;
        vec4 v = vec4(round(c.rgb * 63.0), round(c.a * 31.0));
        vec4 with = floor((u_fog * den + v * (128.0 - den)) * 0.0078125);
        c = vec4(((u_disp & 0x40u) == 0u ? with.rgb : v.rgb) / 63.0, with.a / 31.0);
    }
#endif
    o_col = c;
}
#endif
