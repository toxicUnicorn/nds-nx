// The menu's picture (menu.cpp), laid over the screen with its alpha.
#version 460
layout(binding = 0) uniform sampler2D u_ovl;       // 1280x720 RGBA8, rows top first
layout(std140, binding = 0) uniform Params { vec2 u_size; };   // the picture's: the menu grows with it
layout(location = 0) out vec4 o_col;
void main() {
    o_col = texture(u_ovl, vec2(gl_FragCoord.x, u_size.y - gl_FragCoord.y) / u_size);
}
