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
};
layout(location = 0) out vec4 o_col;
uint c6(uint c5) { return c5 == 0u ? 0u : c5 * 2u + 1u; }
uint table(uint i) { return u_table[i >> 2][i & 3u]; }
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    vec4 c = texelFetch(u_col, p, 0);
    o_col = c;
    if ((u_disp & 0x80u) == 0u || texelFetch(u_attr, p, 0).r < 0.5) return;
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
