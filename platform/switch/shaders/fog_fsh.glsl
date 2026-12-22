// ndskit's fog pass (render_gl.cpp), for deko3d (uam): uniforms in a block.
#version 460
layout(binding = 0) uniform sampler2D u_col;
layout(binding = 1) uniform sampler2D u_attr;
layout(binding = 2) uniform sampler2D u_depth;
layout(std140, binding = 0) uniform Params {
    uint u_disp;
    uint u_wbuf;
    uint u_fogcol;
    uint u_fogoff;
    uvec4 u_table[8];
    uvec4 u_edge[2];                                // the 8 edge colours
    uint u_clear_id;                                // the clear plane's polygon ID ...
    float u_clear_depth;                            // ... and depth: what lies beyond the picture's borders
    int u_scale;                                    // the picture's scale: a DS pixel's neighbour this far
    uint u_pad2;
};
layout(location = 0) out vec4 o_col;
uint c6(uint c5) { return c5 == 0u ? 0u : c5 * 2u + 1u; }
uint table(uint i) { return u_table[i >> 2][i & 3u]; }
uint id_at(ivec2 q, out float d) {
    ivec2 size = textureSize(u_attr, 0);
    if (q.x < 0 || q.y < 0 || q.x >= size.x || q.y >= size.y) { d = u_clear_depth; return u_clear_id; }
    d = texelFetch(u_depth, q, 0).r;
    return uint(round(texelFetch(u_attr, q, 0).g * 63.0));
}

void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 c = texelFetch(u_col, p, 0);
    vec4 at = texelFetch(u_attr, p, 0);
    // edge marking (GPU3D_Soft): an opaque polygon's pixel next to one of another ID that lies deeper takes the
    // edge colour of its ID's group of 8
    if ((u_disp & 0x20u) != 0u && at.b > 0.5) {
        float d, dn;
        uint id = id_at(p, d);
        bool edge = false;
        for (int k = 0; k < 4; ++k) {
            ivec2 o = k == 0 ? ivec2(-u_scale, 0) : k == 1 ? ivec2(u_scale, 0) : k == 2 ? ivec2(0, -u_scale) : ivec2(0, u_scale);
            uint n = id_at(p + o, dn);
            if (n != id && d < dn) edge = true;
        }
        if (edge) {
            uint e = u_edge[id >> 5][(id >> 3) & 3u];
            c.rgb = vec3(c6(e & 31u), c6(e >> 5 & 31u), c6(e >> 10 & 31u)) / 63.0;
        }
    }
    o_col = c;
    if ((u_disp & 0x80u) == 0u || at.r < 0.5) return;
    float d = texelFetch(u_depth, p, 0).r;
    uint z = u_wbuf != 0u ? uint(clamp(d * 16777215.0, 0.0, 16777215.0))
                          : uint(clamp(((d * 2.0 - 1.0) * 16384.0 + 16383.0) * 512.0, 0.0, 16777215.0));
    uint off = u_fogoff * 0x200u, id = 0u, frac = 0u;
    if (z >= off) {
        uint q = ((z - off) >> 2) << (u_disp >> 8 & 15u);
        id = q >> 17;
        frac = q & 0x1FFFFu;
        if (id >= 32u) { id = 32u; frac = 0u; }
    }
    uint d0 = table(id == 0u ? 0u : min(id - 1u, 31u)), d1 = table(min(id, 31u));
    uint den = (d0 * (0x20000u - frac) + d1 * frac) >> 17;
    if (den >= 127u) den = 128u;
    uvec3 rgb = uvec3(round(c.rgb * 63.0));
    uint a = uint(round(c.a * 31.0));
    uvec3 frgb = uvec3(c6(u_fogcol & 31u), c6(u_fogcol >> 5 & 31u), c6(u_fogcol >> 10 & 31u));
    uint fa = u_fogcol >> 16 & 31u;
    if ((u_disp & 0x40u) == 0u) rgb = (frgb * den + rgb * (128u - den)) >> 7;
    a = (fa * den + a * (128u - den)) >> 7;
    o_col = vec4(vec3(rgb) / 63.0, float(a) / 31.0);
}
