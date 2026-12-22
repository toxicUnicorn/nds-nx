// What mdsrun and ref3d share (platform.cpp): melonDS's host functions, and PNG files as the runtime writes them.
#pragma once
#include <cstdint>
#include <string>

bool write_png(const std::string& path, int w, int h, const uint8_t* rgb);

namespace melonDS { class Renderer; }
// The 3D its renderer drew last, 256x192 RGB: each pixel's colour where the 3D has alpha, black where it has none.
void picture3d(melonDS::Renderer& r, uint8_t* rgb);
